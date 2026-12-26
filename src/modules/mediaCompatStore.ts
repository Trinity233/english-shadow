/**
 * MP4 兼容播放编排（前端）：
 * - 与 `store.ts` 通过 Host 回调解耦（无循环 import）；
 * - 原生播放优先：canPlayType 仅记录提示，真实判据来自独立隐藏 `<video>` 的加载、非 0 画面尺寸、
 *   解码帧推进与 seek 后解码验证；
 * - 不兼容时自动调用后端 `media_proxy` 任务生成代理，完成后按项目时间基准恢复位置与播放状态；
 * - 所有代理源只改 store.videoUrl（供 `<video>` 播放），绝不改 `project.source.video` 或后端导出/分离路径；
 * - 项目切换/来源切换递增 flowGen，所有异步续作均校验 generation 与当前打开 projectId，杜绝跨项目串写。
 */

import { create } from 'zustand';
import { convertFileSrc } from '@tauri-apps/api/core';
import { listen } from '@tauri-apps/api/event';
import { api } from '../api';
import type { BackgroundTaskInfo, ProjectData } from '../types';
import {
  IDENTITY_TIME_MAP,
  buildProxyTimeMap,
  calibrateActiveTimeMapAtMetadata,
  getActivePlaybackTimeContext,
  mediaTimeToProject,
  projectDurationFromMedia,
  projectTimeToMedia,
  setActivePlaybackTimeContext,
} from './mediaTimeMap';
import {
  codecSummaryLine,
  decidePlaybackStrategy,
  mediaErrorCodeText,
  type MediaInspection,
  type PlaybackProxyResult,
} from './mediaCompatModel';
import { probeNativePlayback, type NativeProbeResult } from './nativePlaybackProbe';
import { libmpvSession } from './libmpvTransport';
import { mpvClient } from './libmpvClient';
import { playbackClock } from './playbackClock';

/** 正式启用 libmpv 主播放引擎：默认原片直放、零隐藏 <video> 探测、零自动整片转码。 */
export const USE_LIBMPV_ENGINE = true;

export type MediaCompatPhase =
  | 'idle'
  | 'probing_meta'
  | 'testing_native'
  | 'native_ready'
  | 'converting'
  | 'proxy_ready'
  | 'cancelled'
  | 'failed';

export interface ProxyProgressView {
  taskId: string;
  status: string;
  percent: number;
  processedSec: number;
  totalSec: number;
  etaSec?: number | null;
  stage: string;
  message?: string | null;
  errorCode?: string | null;
}

export interface MediaPlaybackErrorView {
  stage: 'inspect' | 'native' | 'proxy_convert' | 'proxy_playback' | 'source_missing';
  title: string;
  detail: string;
  errorCode?: string | number | null;
  suggestions: string[];
  codecLine?: string;
}

export interface MainVideoErrorSnapshot {
  code: number | null;
  message: string | null;
  networkState: number;
  readyState: number;
  videoWidth: number;
  videoHeight: number;
  currentTime: number;
  duration: number;
  currentSrc: string;
  urlAtEvent: string | null;
  syntheticKind?: string;
}

export interface MediaCompatHost {
  getProjectId(): string | null;
  getProjectDurationSec(): number;
  getProjectInitialPlayheadSec(): number;
  getCurrentTimeSec(): number;
  getPendingSeekSec(): number | null;
  getPlayModeInfo(): { mode: string; activeClipId: string | null; isPlaying: boolean };
  getVideoUrl(): string | null;
  getVideoElement(): HTMLVideoElement | null;
  patchStore(patch: {
    videoUrl?: string | null;
    playing?: boolean;
    currentTime?: number;
    duration?: number;
    pendingSeekSec?: number | null;
  }): void;
  pauseEngineForTransition(): void;
  resumeEngineAfterLoad(): void;
  configureEngineAfterLoad(): void;
  pushToast(kind: 'info' | 'error', message: string): void;
}

export interface MediaCompatStoreState {
  phase: MediaCompatPhase;
  projectId: string | null;
  flowGeneration: number;
  /** `<video>` 当前实际指向的源文件类型（只有完成换源才改变，区分于工作流状态）。 */
  sourceKind: 'original' | 'proxy';
  nativeVerified: boolean;
  usingProxy: boolean;
  originalVideoUrl: string | null;
  inspection: MediaInspection | null;
  nativeProbe: NativeProbeResult | null;
  proxyInfo: PlaybackProxyResult | null;
  proxyTaskId: string | null;
  proxyProgress: ProxyProgressView | null;
  proxyReason: string | null;
  proxyModeRequested: string;
  preferredAudioStreamIndex: number | null;
  preferHardware: boolean;
  error: MediaPlaybackErrorView | null;
  lastMainVideoError: MainVideoErrorSnapshot | null;
  notice: string | null;
  reopenUsedProxyCacheFastPath: boolean;
  lastResumeMapping: {
    projectTimeSec: number;
    mediaTimeSec: number;
    scale: number;
    at: string;
  } | null;

  startForProject: (
    projectId: string,
    opts?: {
      forceNativeTest?: boolean;
      preferredAudioStreamIndex?: number | null;
    },
  ) => Promise<void>;
  cancelCurrentProxy: () => Promise<void>;
  handleMainVideoError: (snapshot: MainVideoErrorSnapshot) => void;
  handleMainVideoLoadedMetadata: (element: HTMLVideoElement) => void;
  retryNativePlayback: () => Promise<void>;
  regenerateProxy: (clearCacheFirst?: boolean) => Promise<void>;
  selectAudioStream: (streamIndex: number | null) => Promise<void>;
  resetForProjectSwitch: () => void;
  /** 内部：接收统一 task://state 事件。 */
  _onProxyTaskUpdate: (info: BackgroundTaskInfo) => void;
}

let host: MediaCompatHost | null = null;

export function registerMediaCompatHost(h: MediaCompatHost): void {
  host = h;
}

function requireHost(): MediaCompatHost | null {
  return host;
}

function clamp(v: number, lo: number, hi: number): number {
  return Math.min(Math.max(v, lo), hi);
}

function errorText(err: unknown): string {
  if (typeof err === 'string') return err;
  if (err && typeof err === 'object') {
    const o = err as Record<string, unknown>;
    if (typeof o.message === 'string') return o.message;
  }
  return String(err);
}

function webviewVersionString(): string {
  if (typeof navigator === 'undefined') return 'unknown';
  const m = navigator.userAgent.match(/Edg\/([\d.]+)/i);
  return m ? m[1] : navigator.userAgent.slice(0, 120);
}

function isTerminalStatus(s: string): boolean {
  return s === 'completed' || s === 'failed' || s === 'cancelled';
}

let flowGen = 0;
let activeProbeAbort: AbortController | null = null;
let activeContextToken = 'idle';
let lastHandledProjectId: string | null = null;
let pendingResume: { token: string; projectTimeSec: number; shouldPlay: boolean } | null = null;
let resumeDescriptorForProxy: { token: string; projectTimeSec: number; shouldPlay: boolean } | null = null;
let previousModeBeforeConvert: 'original' | 'proxy' = 'original';
let previousPhaseBeforeConvert: MediaCompatPhase = 'idle';
let taskListenerStarted = false;
let finishingTaskId: string | null = null;

function isFlowCurrent(gen: number, projectId: string): boolean {
  if (gen !== flowGen) return false;
  return host?.getProjectId() === projectId;
}

function ensureTaskListener(): void {
  if (taskListenerStarted) return;
  taskListenerStarted = true;
  void listen<BackgroundTaskInfo>('task://state', (ev) => {
    const info = ev.payload;
    if (!info || info.kind !== 'media_proxy') return;
    useMediaCompatStore.getState()._onProxyTaskUpdate(info);
  }).catch(() => {
    taskListenerStarted = false;
  });
}

function progressViewOf(info: BackgroundTaskInfo): ProxyProgressView {
  return {
    taskId: info.taskId,
    status: info.status,
    percent: Number.isFinite(info.percent) ? info.percent : 0,
    processedSec: info.processedSec ?? 0,
    totalSec: info.totalSec ?? 0,
    etaSec: info.etaSec ?? null,
    stage: info.stage ?? '',
    message: info.message ?? null,
    errorCode: info.errorCode ?? null,
  };
}

function failureSuggestions(stage: string): string[] {
  const base = [
    '确认原始 MP4 文件未被外部移动、删除或仍在写入（如刚下载完成可稍后重试）。',
    '在「播放源 / 编码详情」中查看 FFprobe 读取到的实际视频/音频编码，不要仅凭 .mp4 扩展名判断兼容性。',
  ];
  if (stage.includes('proxy') || stage === 'proxy_convert') {
    base.push('确认系统磁盘（应用缓存所在盘）有足够剩余空间，且杀毒软件未拦截 ffmpeg.exe。');
    base.push('可点击「重新生成兼容代理」重试；软件会自动先尝试可用硬件编码并在失败时降级软件编码。');
  } else {
    base.push('如文件已损坏或缺少 moov/视频流，可用 FFmpeg 重新封装修复后再导入。');
  }
  return base;
}

async function beginProxyInternal(
  projectId: string,
  gen: number,
  ins: MediaInspection,
  mode: 'full' | 'audio_remux',
  force: boolean,
  reason: string,
  preferHardware?: boolean,
): Promise<void> {
  const h = requireHost();
  if (!h || !isFlowCurrent(gen, projectId)) return;

  const curState = useMediaCompatStore.getState();
  previousModeBeforeConvert = curState.sourceKind === 'proxy' ? 'proxy' : 'original';
  previousPhaseBeforeConvert = curState.phase;

  const proxyToken = `${projectId}:proxy:${gen}`;
  const durBound = ins.probe?.durationSec && ins.probe.durationSec > 0 ? ins.probe.durationSec : h.getProjectDurationSec();
  const posProject = clamp(h.getCurrentTimeSec(), 0, durBound > 0 ? durBound : Number.MAX_SAFE_INTEGER);
  const videoEl = h.getVideoElement();
  const wasPlaying = videoEl ? !videoEl.paused && !videoEl.ended : hostIsPlaying(h);
  resumeDescriptorForProxy = { token: proxyToken, projectTimeSec: posProject, shouldPlay: wasPlaying };

  // 原生失败/即将重转码时暂停当前画面，避免黑屏有声或重复发声；原位置已记录到 resumeDescriptor
  if (curState.sourceKind === 'original') {
    h.pauseEngineForTransition();
    h.patchStore({ playing: false, currentTime: posProject });
  }

  const aid = ins.selectedAudio.streamIndex ?? null;
  let res;
  try {
    res = await api.startMediaProxyConversion(projectId, {
      audioStreamIndex: aid,
      force,
      proxyMode: mode,
      preferHardware: preferHardware ?? useMediaCompatStore.getState().preferHardware,
    });
  } catch (err) {
    if (!isFlowCurrent(gen, projectId)) return;
    const msg = errorText(err);
    setPhaseFailedOrRestored('proxy_convert', '无法启动兼容代理任务', msg, null);
    return;
  }
  if (!isFlowCurrent(gen, projectId)) return;

  useMediaCompatStore.setState({
    phase: 'converting',
    flowGeneration: gen,
    proxyTaskId: res.taskId,
    proxyReason: reason,
    proxyModeRequested: mode,
    proxyProgress: {
      taskId: res.taskId,
      status: res.alreadyRunning ? 'running' : 'queued',
      percent: 0,
      processedSec: 0,
      totalSec: durBound,
      etaSec: null,
      stage: 'queued',
      message: res.alreadyRunning ? '已复用正在进行的兼容转换任务…' : '任务已排队，准备生成兼容播放文件…',
    },
    error: null,
  });

  void api.logEvent(
    'INFO',
    `media_proxy UI 启动/接入 project=${projectId} task=${res.taskId} alreadyRunning=${res.alreadyRunning} mode=${mode} force=${force} reason=${reason}`,
  );

  // 立即拉取一次任务快照，覆盖「极速缓存命中在监听/响应前已完成」的竞态
  try {
    const list = await api.listBackgroundTasks(projectId);
    if (!isFlowCurrent(gen, projectId)) return;
    const found = list.find((t) => t.taskId === res.taskId);
    if (found) {
      useMediaCompatStore.getState()._onProxyTaskUpdate(found);
    }
  } catch {
    // 后续 task://state 事件仍会驱动
  }
}

function hostIsPlaying(h: MediaCompatHost): boolean {
  return h.getPlayModeInfo().isPlaying;
}

function setPhaseFailedOrRestored(
  stage: MediaPlaybackErrorView['stage'],
  title: string,
  detail: string,
  code: string | number | null,
): void {
  const st = useMediaCompatStore.getState();
  const proxyStillAlive = previousModeBeforeConvert === 'proxy' && st.sourceKind === 'proxy';
  useMediaCompatStore.setState({
    phase: proxyStillAlive ? 'proxy_ready' : 'failed',
    proxyTaskId: null,
    error: {
      stage,
      title,
      detail,
      errorCode: code,
      suggestions: failureSuggestions(stage),
      codecLine: codecSummaryLine(st.inspection),
    },
  });
}

async function finishProxyAndSwap(projectId: string, gen: number, taskId: string): Promise<void> {
  const h = requireHost();
  if (!h || !isFlowCurrent(gen, projectId)) return;
  const st = useMediaCompatStore.getState();
  const aid = st.inspection?.selectedAudio.streamIndex ?? st.preferredAudioStreamIndex ?? null;
  let proxy: PlaybackProxyResult;
  try {
    proxy = await api.getPlaybackProxyInfo(projectId, aid);
  } catch (err) {
    if (!isFlowCurrent(gen, projectId)) return;
    setPhaseFailedOrRestored('proxy_convert', '代理任务报告完成但读取结果失败', errorText(err), null);
    return;
  }
  if (!isFlowCurrent(gen, projectId) || useMediaCompatStore.getState().proxyTaskId !== taskId) {
    void api.logEvent('WARN', `media_proxy finishProxyAndSwap 跳过（代次或任务已切换）project=${projectId} task=${taskId} gen=${gen} curGen=${useMediaCompatStore.getState().flowGeneration}`);
    return;
  }

  const projectDur =
    proxy.projectDurationSec > 0 ? proxy.projectDurationSec : st.inspection?.probe?.durationSec || h.getProjectDurationSec();
  const saved = resumeDescriptorForProxy && resumeDescriptorForProxy.token.startsWith(`${projectId}:proxy:`)
    ? resumeDescriptorForProxy
    : null;
  // 用户在转码期间拖动进度条产生的最新位置优先（原视频暂停时 seek 只改变 currentTime）
  const latestPos = clamp(h.getCurrentTimeSec(), 0, projectDur > 0 ? projectDur : Number.MAX_SAFE_INTEGER);
  const targetProject = saved ? clamp(saved.projectTimeSec, 0, projectDur || saved.projectTimeSec) : latestPos;
  const shouldPlay = saved ? saved.shouldPlay : false;

  const proxyToken = `${projectId}:proxy:${gen}`;
  const initialScaleMap = buildProxyTimeMap(projectDur, 0, proxy.proxyDurationSec);
  setActivePlaybackTimeContext({
    token: proxyToken,
    sourceMode: 'proxy',
    timeMap: initialScaleMap,
    projectDurationSec: projectDur,
  });
  activeContextToken = proxyToken;
  pendingResume = { token: proxyToken, projectTimeSec: targetProject, shouldPlay };

  const proxyUrl = convertFileSrc(proxy.absPath);
  h.pauseEngineForTransition();
  h.patchStore({
    videoUrl: proxyUrl,
    playing: false,
    currentTime: targetProject,
    duration: projectDur,
  });

  const modeLabel = proxy.proxyMode === 'audio_remux' ? '轻量音轨代理' : 'H.264 完整代理';
  const hitNote = proxy.manifest && proxy.elapsedMs < 1500 ? '（复用有效缓存）' : `（转换耗时 ${(proxy.manifest?.elapsedMs ?? proxy.elapsedMs) / 1000}s）`;
  useMediaCompatStore.setState({
    phase: 'proxy_ready',
    sourceKind: 'proxy',
    usingProxy: true,
    proxyInfo: proxy,
    proxyProgress: {
      taskId,
      status: 'completed',
      percent: 100,
      processedSec: proxy.projectDurationSec,
      totalSec: proxy.projectDurationSec,
      etaSec: 0,
      stage: 'done',
      message: '兼容代理已就绪',
    },
    proxyTaskId: null,
    error: null,
    notice: `当前使用兼容代理播放（${modeLabel}${hitNote}）：${proxy.videoCodec} / ${proxy.pixelFormat}。原始视频未改动，导出与分离仍使用原文件。`,
  });

  if (USE_LIBMPV_ENGINE) {
    try {
      const startMedia = projectTimeToMedia(targetProject);
      const snap = await libmpvSession.openFile({
        nativePath: proxy.absPath,
        startMediaSec: startMedia,
        preferredStreamIndex: null,
        autoplay: shouldPlay,
        initialMute: false,
        audioChannels: 'stereo',
      });
      if (!isFlowCurrent(gen, projectId)) return;
      pendingResume = null;
      const projNow = mediaTimeToProject(snap.timePos);
      h.patchStore({ currentTime: projNow, playing: shouldPlay, duration: projectDur, pendingSeekSec: null });
      h.configureEngineAfterLoad();
      if (shouldPlay) {
        void libmpvSession.facade.play();
      }
    } catch (err) {
      if (!isFlowCurrent(gen, projectId)) return;
      setPhaseFailedOrRestored('proxy_playback', '兼容代理已生成，但播放失败', errorText(err), null);
      return;
    }
  }

  void api.logEvent(
    'INFO',
    `media_proxy 切换播放源完成 project=${projectId} proxy=${proxy.absPath} mode=${proxy.proxyMode} encoder=${proxy.videoEncoder} targetProjectSec=${targetProject.toFixed(3)} shouldResumePlay=${shouldPlay} suggestedOffset=${proxy.suggestedOffsetSec.toFixed(4)}`,
  );
}

export const useMediaCompatStore = create<MediaCompatStoreState>((set, get) => ({
  phase: 'idle',
  projectId: null,
  flowGeneration: 0,
  sourceKind: 'original',
  nativeVerified: false,
  usingProxy: false,
  originalVideoUrl: null,
  inspection: null,
  nativeProbe: null,
  proxyInfo: null,
  proxyTaskId: null,
  proxyProgress: null,
  proxyReason: null,
  proxyModeRequested: 'full',
  preferredAudioStreamIndex: null,
  preferHardware: false,
  error: null,
  lastMainVideoError: null,
  notice: null,
  reopenUsedProxyCacheFastPath: false,
  lastResumeMapping: null,

  startForProject: async (projectId, opts) => {
    const h = requireHost();
    if (!h) return;
    ensureTaskListener();
    const gen = ++flowGen;
    activeProbeAbort?.abort();
    const abort = new AbortController();
    activeProbeAbort = abort;

    const preferred =
      opts?.preferredAudioStreamIndex !== undefined ? opts.preferredAudioStreamIndex : null;
    const tokenNative = `${projectId}:native:${gen}`;
    activeContextToken = tokenNative;
    pendingResume = null;
    resumeDescriptorForProxy = null;
    const projectDur = h.getProjectDurationSec();
    setActivePlaybackTimeContext({
      token: tokenNative,
      sourceMode: 'native',
      timeMap: IDENTITY_TIME_MAP,
      projectDurationSec: projectDur,
    });

    set({
      phase: 'probing_meta',
      projectId,
      flowGeneration: gen,
      sourceKind: 'original',
      nativeVerified: false,
      usingProxy: false,
      originalVideoUrl: convertFileSrcPathSafe(h, null),
      inspection: null,
      nativeProbe: null,
      proxyInfo: null,
      proxyTaskId: null,
      proxyProgress: null,
      proxyReason: null,
      error: null,
      lastMainVideoError: null,
      notice: null,
      preferredAudioStreamIndex: preferred,
      reopenUsedProxyCacheFastPath: false,
    });

    let ins: MediaInspection;
    try {
      ins = await api.inspectMediaCompatibility(projectId, false, preferred);
    } catch (err) {
      if (!isFlowCurrent(gen, projectId)) return;
      const msg = errorText(err);
      set({
        phase: 'failed',
        error: {
          stage: 'inspect',
          title: 'MP4 媒体检测失败（无法读取原始视频）',
          detail: msg,
          suggestions: failureSuggestions('inspect'),
        },
      });
      void api.logEvent('ERROR', `media_compat inspect failed project=${projectId} err=${msg}`);
      return;
    }
    if (!isFlowCurrent(gen, projectId)) return;

    const origUrl = convertFileSrc(ins.sourceAbsPath);
    set({
      inspection: ins,
      originalVideoUrl: origUrl,
      reopenUsedProxyCacheFastPath: false,
    });

    const probe = ins.probe;
    const nbAudio = probe?.audioStreams.length ?? 0;
    let noticeText: string | null = null;
    if (nbAudio > 1) {
      noticeText = `检测到 ${nbAudio} 条音轨：当前${ins.selectedAudio.reason}，${ins.selectedAudio.codec?.toUpperCase() ?? '?'} / ${ins.selectedAudio.channels ?? '?'}声道。如需其他音轨可打开「编码详情」面板切换。`;
      void api.logEvent(
        'INFO',
        `media_compat 多音轨提示 project=${projectId} count=${nbAudio} selectedStream=${ins.selectedAudio.streamIndex} defaultStream=${ins.selectedAudio.defaultStreamIndex}`,
      );
    }

    // ---- libmpv 正式主链路：FFprobe 仅作元数据/音轨列表读取，随后直接加载原片绝对路径 ----
    // 不读缓存代理、不创建隐藏 <video> 探测、不自动启动全片转码；失败时仅提示用户手动选择代理备用。
    if (USE_LIBMPV_ENGINE) {
      const durHint = (probe?.durationSec && probe.durationSec > 0 ? probe.durationSec : projectDur) || 0;
      const pending = h.getPendingSeekSec();
      const rawStart = pending !== null && Number.isFinite(pending) ? pending : h.getCurrentTimeSec();
      const startProject = clamp(rawStart, 0, durHint > 0.2 ? durHint - 0.05 : Math.max(0, durHint));
      setActivePlaybackTimeContext({
        token: tokenNative,
        sourceMode: 'native',
        timeMap: IDENTITY_TIME_MAP,
        projectDurationSec: durHint || projectDur,
      });
      activeContextToken = tokenNative;
      try {
        const snap = await libmpvSession.openFile({
          nativePath: ins.sourceAbsPath,
          startMediaSec: startProject,
          preferredStreamIndex: preferred ?? ins.selectedAudio.streamIndex ?? null,
          autoplay: false,
          initialMute: false,
          audioChannels: 'stereo',
        });
        if (!isFlowCurrent(gen, projectId)) return;
        const actualProject = mediaTimeToProject(snap.timePos);
        const finalDur = snap.duration > 0 ? snap.duration : durHint;
        lastHandledProjectId = projectId;
        pendingResume = null;
        h.patchStore({
          videoUrl: origUrl,
          playing: false,
          currentTime: actualProject,
          duration: finalDur || projectDur,
          pendingSeekSec: null,
        });
        set({
          phase: 'native_ready',
          sourceKind: 'original',
          nativeVerified: true,
          usingProxy: false,
          proxyInfo: null,
          proxyProgress: null,
          proxyTaskId: null,
          proxyReason: null,
          error: null,
          notice: noticeText,
          lastResumeMapping: {
            projectTimeSec: actualProject,
            mediaTimeSec: snap.timePos,
            scale: 1,
            at: new Date().toISOString(),
          },
        });
        h.configureEngineAfterLoad();
        void api.logEvent(
          'INFO',
          `libmpv 原片直开成功（零转码零代理） project=${projectId} path=${ins.sourceAbsPath} hwdec=${snap.hwdecCurrent} pixFmt=${snap.videoPixFmt} aid=${snap.aid} startProjectSec=${actualProject.toFixed(3)}`,
        );
      } catch (err) {
        if (!isFlowCurrent(gen, projectId)) return;
        const msg = errorText(err);
        libmpvSession.lastLoadError = msg;
        try { await libmpvSession.stopAndRelease(); } catch { /* ignore */ }
        set({
          phase: 'failed',
          sourceKind: 'original',
          nativeVerified: false,
          error: {
            stage: 'native',
            title: 'libmpv 原生直放失败（硬解与软解均未成功）',
            detail: msg,
            suggestions: [
              '如确需旧兼容代理，请点击下方按钮手动确认生成（将启动 FFmpeg 转码，不会自动执行）',
              '请确认原视频文件完整、未被占用或加密',
              '原视频不会被修改；导出与分离仍使用原始素材',
            ],
            codecLine: codecSummaryLine(ins),
          },
        });
        void api.logEvent('ERROR', `libmpv 原片直开失败 project=${projectId} err=${msg}（未自动转码，等待用户确认）`);
      }
      return;
    }

    if (ins.probeError || !probe || !probe.video) {
      set({
        phase: 'failed',
        error: {
          stage: 'inspect',
          title: '无法解析 MP4 内部媒体流',
          detail:
            ins.probeError ||
            'FFprobe 未在容器中找到有效视频流（codec_type=video 且非封面流）。',
          suggestions: failureSuggestions('inspect'),
        },
      });
      void api.logEvent('ERROR', `media_compat ffprobe failed project=${projectId} err=${ins.probeError ?? 'no video'}`);
      return;
    }

    const wv = webviewVersionString();
    const rec = ins.recordedNative;
    const knownNativeBad =
      Boolean(rec && !rec.supported && rec.webviewVersion === wv);
    const selectedAid = ins.selectedAudio.streamIndex ?? -1;
    const cachedAid = ins.proxyCache.manifest?.audioStreamIndex;
    const cachedMatchesAudio = cachedAid === undefined || cachedAid === selectedAid;

    // 再次打开同一项目：已有「同版本 WebView2 原生失败」记录或确定性音频策略，且缓存代理校验有效 → 直接使用有效代理，不重复转码/白等失败
    if (
      !opts?.forceNativeTest &&
      ins.proxyCache.valid &&
      ins.proxyCache.manifest &&
      cachedMatchesAudio &&
      (knownNativeBad || ins.timestampNeedsNormalization || (ins.audioPolicy.needsProxy && !preferred))
    ) {
      set({ phase: 'proxy_ready', proxyReason: '复用已验证的兼容代理缓存（原编码此前原生实测不兼容或音轨需转码）', notice: noticeText });
      try {
        const proxy = await api.getPlaybackProxyInfo(projectId, selectedAid);
        if (!isFlowCurrent(gen, projectId)) return;
        const targetPos = clamp(h.getCurrentTimeSec(), 0, proxy.projectDurationSec);
        const proxyToken = `${projectId}:proxy:${gen}`;
        setActivePlaybackTimeContext({
          token: proxyToken,
          sourceMode: 'proxy',
          timeMap: buildProxyTimeMap(proxy.projectDurationSec, 0, proxy.proxyDurationSec),
          projectDurationSec: proxy.projectDurationSec,
        });
        activeContextToken = proxyToken;
        pendingResume = { token: proxyToken, projectTimeSec: targetPos, shouldPlay: false };
        h.patchStore({
          videoUrl: convertFileSrc(proxy.absPath),
          playing: false,
          currentTime: targetPos,
          duration: proxy.projectDurationSec,
        });
        set({
          phase: 'proxy_ready',
          sourceKind: 'proxy',
          usingProxy: true,
          proxyInfo: proxy,
          reopenUsedProxyCacheFastPath: true,
          notice:
            noticeText ||
            '已直接加载上次生成的有效兼容代理（原编码此前已验证原生不兼容，未重复转码）；点击编码详情可「重试原生播放」。',
        });
        void api.logEvent(
          'INFO',
          `media_proxy 重开命中缓存跳过原生重试 project=${projectId} proxy=${proxy.proxyFileName} mode=${proxy.proxyMode}`,
        );
      } catch (err) {
        if (!isFlowCurrent(gen, projectId)) return;
        void api.logEvent('WARN', `缓存代理读取失败回退原生探测 project=${projectId} err=${errorText(err)}`);
        // 落入下方原生探测流程
      }
      if (get().phase === 'proxy_ready' && get().sourceKind === 'proxy') return;
    }

    // ---- 原生播放实测（独立隐藏 video） ----
    set({ phase: 'testing_native', notice: noticeText });
    const nativeRes = await probeNativePlayback(origUrl, {
      mimeHint: ins.mimeCodecHint,
      hasAudioTrack: (probe.audioStreams?.length ?? 0) > 0,
      signal: abort.signal,
    });
    if (!isFlowCurrent(gen, projectId)) return;
    set({ nativeProbe: nativeRes });

    const v = probe.video;
    void api.logEvent(
      nativeRes.supported ? 'INFO' : 'WARN',
      `native_playback_probe project=${projectId} path=${ins.sourceRelPath} size=${probe.sizeBytes} vCodec=${v.codecName} profile=${v.profile ?? '-'} level=${v.level ?? '-'} pixFmt=${v.pixFmt ?? '-'} bitDepth=${v.bitDepth ?? '-'} wh=${v.width}x${v.height} fps=${v.avgFrameRate ?? v.rFrameRate} rot=${probe.rotationDeg} vfr=${probe.variableFrameRate} moovAtEnd=${probe.moovAtEnd} aCodec=${ins.selectedAudio.codec ?? 'none'} sr=${ins.selectedAudio.sampleRate ?? '-'} ch=${ins.selectedAudio.channels ?? '-'} canPlayType="${nativeRes.canPlayTypeCodecHint}" audioMeasured=${nativeRes.audioMeasured} audioMaxAbs=${nativeRes.audioMaxAbs} audioSignal=${nativeRes.audioDecodedSignalDetected} outcome=${nativeRes.outcome} errCode=${nativeRes.errorCode ?? '-'} errMsg=${nativeRes.errorMessage ?? '-'} framesDelta=${nativeRes.framesDecodedDelta} cbFrames=${nativeRes.frameCallbacksFired} advance=${nativeRes.currentTimeAdvanceSec.toFixed(3)} seekOk=${nativeRes.seekTestOk} elapsedMs=${nativeRes.elapsedMs} detail=${nativeRes.diagnostics}`,
    );

    const decision = decidePlaybackStrategy(ins, nativeRes);
    if (decision.action === 'native') {
      const durProj = nativeRes.durationSec && nativeRes.durationSec > 0 ? nativeRes.durationSec : probe.durationSec;
      setActivePlaybackTimeContext({
        token: tokenNative,
        sourceMode: 'native',
        timeMap: IDENTITY_TIME_MAP,
        projectDurationSec: durProj,
      });
      activeContextToken = tokenNative;
      if (h.getVideoUrl() !== origUrl) {
        // 若先前在代理上，重试原生成功后切回原视频并保留项目位置
        pendingResume = {
          token: tokenNative,
          projectTimeSec: clamp(h.getCurrentTimeSec(), 0, durProj),
          shouldPlay: false,
        };
        h.patchStore({ videoUrl: origUrl, playing: false });
      }
      set({
        phase: 'native_ready',
        sourceKind: 'original',
        nativeVerified: true,
        usingProxy: false,
        proxyInfo: null,
        proxyProgress: null,
        proxyTaskId: null,
        proxyReason: null,
        error: null,
      });
      void api
        .recordNativePlaybackResult(
          projectId,
          wv,
          true,
          nativeRes.outcome,
          nativeRes as unknown as Record<string, unknown>,
        )
        .catch(() => undefined);
      return;
    }

    void api
      .recordNativePlaybackResult(
        projectId,
        wv,
        false,
        nativeRes.outcome,
        nativeRes as unknown as Record<string, unknown>,
      )
      .catch(() => undefined);

    await beginProxyInternal(projectId, gen, ins, decision.proxyMode, false, decision.reason);
  },

  cancelCurrentProxy: async () => {
    const st = get();
    if (!st.proxyTaskId) return;
    const tid = st.proxyTaskId;
    // 取消后放弃原计划的自动恢复播放
    resumeDescriptorForProxy = null;
    pendingResume = null;
    set((s) => ({
      proxyProgress: s.proxyProgress
        ? { ...s.proxyProgress, status: 'cancelling', stage: 'cancelling', message: '正在取消兼容代理生成…' }
        : {
            taskId: tid,
            status: 'cancelling',
            percent: 0,
            processedSec: 0,
            totalSec: 0,
            stage: 'cancelling',
            message: '正在取消兼容代理生成…',
          },
    }));
    try {
      await api.cancelTask(tid);
    } catch (err) {
      void api.logEvent('WARN', `media_proxy cancel request failed task=${tid} err=${errorText(err)}`);
    }
  },

  handleMainVideoError: (snapshot) => {
    const h = requireHost();
    if (!h) return;
    const pid = h.getProjectId();
    if (!pid) return;
    // 换源/暂停清理时的主动中止错误不当作编码不兼容
    if (snapshot.code === 1) {
      void api.logEvent('INFO', `main video MEDIA_ERR_ABORTED（忽略自动中止） url=${snapshot.urlAtEvent ?? '-'}`);
      return;
    }
    const currentStoreUrl = h.getVideoUrl() || '';
    if (snapshot.urlAtEvent && currentStoreUrl && snapshot.urlAtEvent !== currentStoreUrl) {
      return; // 旧 src 的迟到 error 事件
    }

    const st = get();
    if (st.projectId !== pid) return;
    set({ lastMainVideoError: snapshot });
    const line = codecSummaryLine(st.inspection);
    void api.logEvent(
      'ERROR',
      `main video 播放错误 project=${pid} srcType=${st.sourceKind} phase=${st.phase} code=${snapshot.code ?? '-'} message=${snapshot.message ?? '-'} networkState=${snapshot.networkState} readyState=${snapshot.readyState} video=${snapshot.videoWidth}x${snapshot.videoHeight} t=${snapshot.currentTime.toFixed(3)}/${snapshot.duration} kind=${snapshot.syntheticKind ?? '-'} codecs=${line}`,
    );

    if (st.sourceKind === 'proxy' || st.usingProxy) {
      // 代理自身播放出错：不无限循环转码，明确报错供用户重试
      set({
        phase: 'failed',
        error: {
          stage: 'proxy_playback',
          title: '兼容代理文件在播放器中加载失败',
          detail: `${mediaErrorCodeText(snapshot.code)}${snapshot.message ? `：${snapshot.message}` : ''}（尺寸 ${snapshot.videoWidth}×${snapshot.videoHeight}，readyState=${snapshot.readyState}）。代理文件路径：${st.proxyInfo?.absPath ?? snapshot.currentSrc}`,
          errorCode: snapshot.code,
          suggestions: [
            '点击「重新生成兼容代理」强制重建代理文件（若代理曾被外部清理或损坏）。',
            '若代理文件正被其他软件占用，请关闭后重试。',
            '也可点击「重试原生播放」重新验证原视频。',
          ],
          codecLine: line,
        },
      });
      return;
    }

    // 若已有正在进行的原生检测或转换，但主播放器实测已报错：直接进入代理流程（gen 递增终止旧测试续作）
    const gen = ++flowGen;
    activeProbeAbort?.abort();
    const tokenNative = `${pid}:native:${gen}`;
    activeContextToken = tokenNative;
    setActivePlaybackTimeContext({
      token: tokenNative,
      sourceMode: 'native',
      timeMap: IDENTITY_TIME_MAP,
      projectDurationSec: h.getProjectDurationSec(),
    });
    set({
      phase: 'probing_meta',
      flowGeneration: gen,
      nativeVerified: false,
      usingProxy: false,
      sourceKind: 'original',
      error: null,
    });

    void api
      .recordNativePlaybackResult(pid, webviewVersionString(), false, snapshot.syntheticKind || 'main_video_error', {
        code: snapshot.code ?? 0,
        message: snapshot.message ?? '',
        syntheticKind: snapshot.syntheticKind ?? '',
        width: snapshot.videoWidth,
        height: snapshot.videoHeight,
      })
      .catch(() => undefined);

    const fallbackReason = `主播放器原生加载/解码报错自动兜底：${
      snapshot.syntheticKind === 'zero_video_dimensions_loadedmetadata'
        ? `loadedmetadata 后画面尺寸为 0（${snapshot.videoWidth}×${snapshot.videoHeight}，视频流未解码）`
        : mediaErrorCodeText(snapshot.code)
    }`;
    const ins = st.inspection;
    if (ins && ins.probe) {
      void beginProxyInternal(pid, gen, ins, 'full', false, fallbackReason);
    } else {
      // inspection 尚未返回时先做一次轻量检查再开始代理
      void api
        .inspectMediaCompatibility(pid, false, st.preferredAudioStreamIndex)
        .then((fresh) => {
          if (!isFlowCurrent(gen, pid)) return;
          set({ inspection: fresh });
          if (fresh.probe) {
            void beginProxyInternal(pid, gen, fresh, 'full', false, fallbackReason);
          } else {
            setPhaseFailedOrRestored('inspect', '原生播放失败且 FFprobe 无法解析视频流', fresh.probeError || fallbackReason, snapshot.code);
          }
        })
        .catch((err) => {
          if (!isFlowCurrent(gen, pid)) return;
          setPhaseFailedOrRestored('inspect', '原生播放失败，媒体预检失败', errorText(err), snapshot.code);
        });
    }
  },

  handleMainVideoLoadedMetadata: (element) => {
    const h = requireHost();
    if (!h) return;
    const pid = h.getProjectId();
    let ctx = getActivePlaybackTimeContext();
    if (ctx.sourceMode === 'proxy') {
      ctx = calibrateActiveTimeMapAtMetadata(ctx.token, element.currentTime, element.duration);
    }
    const projDur = projectDurationFromMedia(element.duration, h.getProjectDurationSec());

    let targetProject: number | null = null;
    let shouldPlay = false;
    if (pendingResume && pendingResume.token === ctx.token) {
      const pmInfo = h.getPlayModeInfo();
      if (pmInfo.mode === 'clip') {
        // 用户在代理加载完成前已进入学习片段：不套用兼容性恢复的旧跳点，保持音频引擎设定的片段位置
        targetProject = mediaTimeToProject(element.currentTime);
        shouldPlay = pmInfo.isPlaying || !element.paused || pendingResume.shouldPlay;
      } else {
        targetProject = pendingResume.projectTimeSec;
        shouldPlay = pendingResume.shouldPlay;
      }
      pendingResume = null;
    } else {
      const pendingExternal = h.getPendingSeekSec();
      if (pendingExternal !== null && Number.isFinite(pendingExternal)) {
        targetProject = pendingExternal;
      } else if (pid !== lastHandledProjectId) {
        targetProject = h.getProjectInitialPlayheadSec();
      } else {
        targetProject = mediaTimeToProject(element.currentTime);
        if (get().sourceKind === 'original') {
          // 原生同项目重载（例如重命名）保留 store 当前时间
          targetProject = h.getCurrentTimeSec();
        }
      }
    }
    if (pid) lastHandledProjectId = pid;

    const safeProjDur = projDur > 0 ? projDur : element.duration || 0;
    const clampedProject = clamp(targetProject ?? 0, 0, safeProjDur > 0.05 ? safeProjDur - 0.01 : 0);
    const targetMedia = projectTimeToMedia(clampedProject);
    const maxMedia = Number.isFinite(element.duration) && element.duration > 0 ? Math.max(0, element.duration - 0.02) : targetMedia;
    const clampedMedia = clamp(targetMedia, 0, maxMedia);
    if (clampedProject > 0 || get().sourceKind === 'proxy' || Math.abs(element.currentTime - clampedMedia) > 0.005) {
      try {
        element.currentTime = clampedMedia;
      } catch {
        // ignore seek exception before seekable ready
      }
    }

    setActivePlaybackTimeContext(ctx);
    h.patchStore({
      duration: projDur,
      currentTime: mediaTimeToProject(element.currentTime),
      pendingSeekSec: null,
    });
    h.configureEngineAfterLoad();

    const mappingInfo = {
      projectTimeSec: clampedProject,
      mediaTimeSec: clampedMedia,
      scale: ctx.timeMap.scale,
      at: new Date().toISOString(),
    };
    set({ lastResumeMapping: mappingInfo });
    void api.logEvent(
      'INFO',
      `video loadedmetadata mapped srcKind=${get().sourceKind} elementDuration=${element.duration.toFixed(3)} projectDuration=${projDur.toFixed(3)} initialMediaT=${element.currentTime.toFixed(3)} targetProject=${clampedProject.toFixed(3)} targetMedia=${clampedMedia.toFixed(3)} video=${element.videoWidth}x${element.videoHeight} scale=${ctx.timeMap.scale.toFixed(6)}`,
    );

    if (shouldPlay) {
      const expectedToken = ctx.token;
      let done = false;
      const runPlay = () => {
        if (done) return;
        done = true;
        if (requireHost() !== h) return;
        if (getActivePlaybackTimeContext().token !== expectedToken) return;
        if (h.getVideoElement() !== element) return;
        void h.resumeEngineAfterLoad();
      };
      if (Math.abs(element.currentTime - clampedMedia) > 0.04) {
        const t = window.setTimeout(runPlay, 1200);
        element.addEventListener(
          'seeked',
          () => {
            window.clearTimeout(t);
            window.setTimeout(runPlay, 30);
          },
          { once: true },
        );
      } else {
        window.setTimeout(runPlay, 40);
      }
    }

    if ((element.videoWidth === 0 || element.videoHeight === 0) && ctx.sourceMode !== 'proxy') {
      window.setTimeout(() => {
        if (requireHost() !== h || h.getVideoElement() !== element) return;
        get().handleMainVideoError({
          code: element.error?.code ?? 0,
          message: element.error?.message ?? 'loadedmetadata 后 videoWidth/videoHeight 为 0',
          networkState: element.networkState,
          readyState: element.readyState,
          videoWidth: element.videoWidth,
          videoHeight: element.videoHeight,
          currentTime: element.currentTime,
          duration: element.duration,
          currentSrc: element.currentSrc,
          urlAtEvent: h.getVideoUrl(),
          syntheticKind: 'zero_video_dimensions_loadedmetadata',
        });
      }, 0);
    }
  },

  retryNativePlayback: async () => {
    const pid = get().projectId ?? requireHost()?.getProjectId();
    if (!pid) return;
    await get().startForProject(pid, {
      forceNativeTest: true,
      preferredAudioStreamIndex: get().preferredAudioStreamIndex,
    });
  },

  regenerateProxy: async (clearCacheFirst = false) => {
    const h = requireHost();
    const pid = get().projectId ?? h?.getProjectId();
    if (!pid || !h) return;
    if (clearCacheFirst) {
      try {
        await api.clearMediaProxyCache(pid, false);
      } catch {
        // 继续走 force=true 原子覆盖生成
      }
    }
    const gen = ++flowGen;
    activeProbeAbort?.abort();
    ensureTaskListener();
    let ins = get().inspection;
    try {
      ins = await api.inspectMediaCompatibility(pid, false, get().preferredAudioStreamIndex);
    } catch (err) {
      if (!isFlowCurrent(gen, pid)) return;
      setPhaseFailedOrRestored('inspect', '重新生成代理前预检失败', errorText(err), null);
      return;
    }
    if (!isFlowCurrent(gen, pid)) return;
    set({ inspection: ins });
    if (!ins.probe) {
      setPhaseFailedOrRestored('inspect', '无法解析原始视频流，不能生成代理', ins.probeError || '无有效视频流', null);
      return;
    }
    const mode: 'full' | 'audio_remux' =
      get().proxyModeRequested === 'audio_remux' || get().proxyInfo?.proxyMode === 'audio_remux'
        ? 'audio_remux'
        : 'full';
    await beginProxyInternal(pid, gen, ins, mode, true, clearCacheFirst ? '用户要求清除缓存后重新生成兼容代理' : '用户手动重新生成兼容代理');
  },

  selectAudioStream: async (streamIndex) => {
    const pid = get().projectId ?? requireHost()?.getProjectId();
    if (!pid) return;
    set({ preferredAudioStreamIndex: streamIndex });
    if (USE_LIBMPV_ENGINE && get().sourceKind === 'original' && get().phase === 'native_ready') {
      try {
        const aid = await mpvClient.setAidByFfIndex(streamIndex);
        void api.logEvent('INFO', `libmpv 切换音轨 streamIndex=${streamIndex ?? 'auto'} -> aid=${aid}（不重载文件）`);
      } catch (err) {
        void api.logEvent('WARN', `libmpv 切换音轨失败 err=${errorText(err)}`);
      }
      return;
    }
    await get().startForProject(pid, {
      forceNativeTest: false,
      preferredAudioStreamIndex: streamIndex,
    });
  },

  resetForProjectSwitch: () => {
    if (USE_LIBMPV_ENGINE) {
      void libmpvSession.stopAndRelease();
    }
    flowGen += 1;
    activeProbeAbort?.abort();
    activeProbeAbort = null;
    pendingResume = null;
    resumeDescriptorForProxy = null;
    finishingTaskId = null;
    lastHandledProjectId = null;
    const st = get();
    if (st.proxyTaskId && (st.phase === 'converting' || st.proxyProgress?.status === 'cancelling')) {
      // 切换项目时取消旧项目的代理转码，避免后台白跑占用 CPU
      void api.cancelTask(st.proxyTaskId).catch(() => undefined);
    }
    setActivePlaybackTimeContext({
      token: `reset:${flowGen}`,
      sourceMode: 'none',
      timeMap: IDENTITY_TIME_MAP,
      projectDurationSec: 0,
    });
    activeContextToken = `reset:${flowGen}`;
    set({
      phase: 'idle',
      projectId: null,
      flowGeneration: flowGen,
      sourceKind: 'original',
      nativeVerified: false,
      usingProxy: false,
      originalVideoUrl: null,
      inspection: null,
      nativeProbe: null,
      proxyInfo: null,
      proxyTaskId: null,
      proxyProgress: null,
      proxyReason: null,
      preferredAudioStreamIndex: null,
      preferHardware: get().preferHardware,
      error: null,
      lastMainVideoError: null,
      notice: null,
      reopenUsedProxyCacheFastPath: false,
      lastResumeMapping: null,
    });
  },

  _onProxyTaskUpdate: (info) => {
    const st = get();
    if (info.taskId !== st.proxyTaskId) return;
    // 已进入终态后忽略迟到的非终态/其他终态（合并保护与 taskStore 一致）
    const prevStatus = st.proxyProgress?.status ?? '';
    if (isTerminalStatus(prevStatus)) return;

    if (info.status === 'completed') {
      if (finishingTaskId === info.taskId) return;
      finishingTaskId = info.taskId;
      const pid = st.projectId;
      if (!pid) return;
      const gen = st.flowGeneration;
      void finishProxyAndSwap(pid, gen, info.taskId).finally(() => {
        if (finishingTaskId === info.taskId) finishingTaskId = null;
      });
      return;
    }

    if (info.status === 'cancelled') {
      resumeDescriptorForProxy = null;
      pendingResume = null;
      const restoreProxy = previousModeBeforeConvert === 'proxy' && st.sourceKind === 'proxy';
      set({
        phase: restoreProxy ? 'proxy_ready' : 'cancelled',
        proxyTaskId: null,
        proxyProgress: progressViewOf(info),
        error: restoreProxy
          ? null
          : {
              stage: 'proxy_convert',
              title: '兼容代理生成已取消',
              detail:
                info.message ||
                '用户取消了兼容代理生成。原始视频未被修改；由于当前原视频编码无法被本机原生解码，需重新生成代理后才能正常观看画面。',
              suggestions: [
                '点击「重新生成兼容代理」可随时重新执行转换。',
                '转换过程中可随时查看实时进度与预计剩余时间，或切换其他项目（切换会自动取消后台转码）。',
              ],
              codecLine: codecSummaryLine(st.inspection),
            },
      });
      useMediaCompatStore.getState().projectId && requireHost()?.pushToast('info', '兼容代理生成已取消（原始视频未改动）');
      return;
    }

    if (info.status === 'failed') {
      resumeDescriptorForProxy = null;
      pendingResume = null;
      setPhaseFailedOrRestored(
        'proxy_convert',
        '当前编码不兼容，且兼容代理生成失败',
        info.message || '后台兼容转换任务失败',
        info.errorCode ?? info.exitCode ?? null,
      );
      return;
    }

    set({
      proxyProgress: {
        taskId: info.taskId,
        status: info.status,
        percent: Number.isFinite(info.percent) ? info.percent : st.proxyProgress?.percent ?? 0,
        processedSec: info.processedSec ?? st.proxyProgress?.processedSec ?? 0,
        totalSec: info.totalSec ?? st.proxyProgress?.totalSec ?? 0,
        etaSec: info.etaSec ?? null,
        stage: info.stage || st.proxyProgress?.stage || 'running',
        message: info.message ?? st.proxyProgress?.message ?? null,
      },
    });
  },
}));

function convertFileSrcPathSafe(h: MediaCompatHost, override: string | null): string | null {
  if (override) return override;
  return h.getVideoUrl();
}

/** 供 App 挂载时安装 Host，确保 store.openProject 调 startForProject 时 Host 已就绪。 */
export function buildDefaultMediaCompatHost(deps: {
  useAppStoreGetState: () => {
    project: ProjectData | null;
    currentTime: number;
    pendingSeekSec: number | null;
    videoUrl: string | null;
    configureEngineTracks: () => void;
    pushToast: (kind: 'info' | 'error', message: string) => void;
  };
  useAppStoreSetState: (patch: Record<string, unknown>) => void;
  getVideoElement: () => HTMLVideoElement | null;
  pauseAudioEngine: () => void;
  resumeAudioEngine: () => Promise<void>;
}): MediaCompatHost {
  return {
    getProjectId: () => deps.useAppStoreGetState().project?.projectId ?? null,
    getProjectDurationSec: () => deps.useAppStoreGetState().project?.source.video.durationSec || 0,
    getProjectInitialPlayheadSec: () => deps.useAppStoreGetState().project?.ui.lastPlayheadSec ?? 0,
    getCurrentTimeSec: () => deps.useAppStoreGetState().currentTime,
    getPendingSeekSec: () => deps.useAppStoreGetState().pendingSeekSec,
    getPlayModeInfo: () => {
      const s = deps.useAppStoreGetState() as unknown as { playMode?: string; activeClipId?: string | null; playing?: boolean };
      return { mode: s.playMode ?? 'full', activeClipId: s.activeClipId ?? null, isPlaying: Boolean(s.playing) };
    },
    getVideoUrl: () => deps.useAppStoreGetState().videoUrl,
    getVideoElement: () => deps.getVideoElement(),
    patchStore: (patch) => deps.useAppStoreSetState(patch as Record<string, unknown>),
    pauseEngineForTransition: () => deps.pauseAudioEngine(),
    resumeEngineAfterLoad: async () => {
      await deps.resumeAudioEngine();
    },
    configureEngineAfterLoad: () => deps.useAppStoreGetState().configureEngineTracks(),
    pushToast: (kind, message) => deps.useAppStoreGetState().pushToast(kind, message),
  };
}

/** 读取当前 `<video>` 的项目时间（供测试与外部诊断只读调用）。 */
export function currentMainVideoProjectTime(): number | null {
  const el = host?.getVideoElement();
  return el ? mediaTimeToProject(el.currentTime) : null;
}

/** 诊断全局接口：E2E 与用户问题排查可直接读取「原生/代理/无法播放」明确分类和全部编码/映射字段。 */
if (typeof window !== 'undefined') {
  const w = window as unknown as Record<string, unknown>;
  w.__esMediaCompatDiagnostics = () => {
    const s = useMediaCompatStore.getState();
    const el = host?.getVideoElement() ?? null;
    const ctx = getActivePlaybackTimeContext();
    const playerSourceClass =
      s.phase === 'converting' || s.phase === 'probing_meta' || s.phase === 'testing_native'
        ? s.phase
        : s.phase === 'failed' || s.phase === 'cancelled'
          ? 'unplayable'
          : s.sourceKind === 'proxy'
            ? 'proxy'
            : s.nativeVerified
              ? 'native'
              : 'probing';
    return {
      phase: s.phase,
      playerSourceClass,
      projectId: s.projectId,
      sourceKind: s.sourceKind,
      nativeVerified: s.nativeVerified,
      usingProxy: s.usingProxy,
      reopenUsedProxyCacheFastPath: s.reopenUsedProxyCacheFastPath,
      preferredAudioStreamIndex: s.preferredAudioStreamIndex,
      proxyModeRequested: s.proxyModeRequested,
      proxyReason: s.proxyReason,
      proxyTaskId: s.proxyTaskId,
      proxyProgress: s.proxyProgress,
      proxyInfo: s.proxyInfo
        ? {
            absPath: s.proxyInfo.absPath,
            relPath: s.proxyInfo.relPath,
            proxyFileName: s.proxyInfo.proxyFileName,
            projectDurationSec: s.proxyInfo.projectDurationSec,
            proxyDurationSec: s.proxyInfo.proxyDurationSec,
            suggestedOffsetSec: s.proxyInfo.suggestedOffsetSec,
            proxyMode: s.proxyInfo.proxyMode,
            videoEncoder: s.proxyInfo.videoEncoder,
            videoCodec: s.proxyInfo.videoCodec,
            pixelFormat: s.proxyInfo.pixelFormat,
            manifest: s.proxyInfo.manifest,
          }
        : null,
      nativeProbe: s.nativeProbe,
      lastMainVideoError: s.lastMainVideoError,
      error: s.error,
      notice: s.notice,
      lastResumeMapping: s.lastResumeMapping,
      timeContext: ctx,
      inspection: s.inspection
        ? {
            ...s.inspection,
            probe: s.inspection.probe
              ? { ...s.inspection.probe, rawStreams: undefined }
              : s.inspection.probe,
          }
        : null,
      storeState: {
        currentTime: currentStoreTimeSafe(),
        videoUrl: hSafeVideoUrl(),
        playing: currentMainVideoPlaying(),
      },
      mainVideo: el
        ? {
            currentTime: el.currentTime,
            projectTime: mediaTimeToProject(el.currentTime),
            duration: el.duration,
            paused: el.paused,
            ended: el.ended,
            muted: el.muted,
            readyState: el.readyState,
            networkState: el.networkState,
            videoWidth: el.videoWidth,
            videoHeight: el.videoHeight,
            errorCode: el.error?.code ?? null,
            errorMessage: el.error?.message ?? null,
            currentSrc: el.currentSrc,
            srcAttr: el.getAttribute('src'),
          }
        : null,
    };
  };
}

function currentStoreTimeSafe(): number | null {
  return host ? host.getCurrentTimeSec() : null;
}
function hSafeVideoUrl(): string | null {
  return host ? host.getVideoUrl() : null;
}
function currentMainVideoPlaying(): boolean {
  return host?.getVideoElement() ? !host.getVideoElement()!.paused : false;
}

export function getProjectTimeFromMediaElement(el: HTMLVideoElement): number {
  return mediaTimeToProject(el.currentTime);
}

export function getActiveMediaContextToken(): string {
  return activeContextToken;
}
