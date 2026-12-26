/**
 * 麦克风录音 store：V 键影子跟读流程 + 系统端点状态检测 + 设置中心独立麦克风测试。
 *
 * 本轮诊断根因与修复：
 * 1. Windows Core Audio 系统级静音（IAudioEndpointVolume mute=true）时，WebView2 getUserMedia 依然成功，
 *    但采集到的 PCM 是 -70dB 纯数字底噪。修复：倒计时结束进入视频播放录音前检查系统端点 mute 状态，
 *    被系统静音时明确中止并给出可一键取消静音的提示；录制中实时测量线性峰值/峰值 dBFS，录完如实报告峰值与是否静音。
 * 2. 旧代码把 'default' 作为 exact deviceId 传入存在 OverconstrainedError 风险：现通过 micModel 约束构造 + 失败自动回退默认设备。
 * 3. 旧代码 AudioContext 双重创建/提前 close 竞争：现 V 流程与测试流程各自独立单实例 AudioContext，精准释放 track/source/context。
 */

import { create } from 'zustand';
import { convertFileSrc } from '@tauri-apps/api/core';
import { api, errorText } from '../api';
import { useAppStore } from '../store';
import { getVideo } from './playerController';
import { mediaTimeToProject } from './mediaTimeMap';
import { audioEngine } from './audioEngine';
import { buildClipSessionFromClip } from './playModeModel';
import {
  buildMicAudioConstraints,
  buildMicFallbackConstraints,
  computeTimeDomainPeakRms,
  describeMicError,
  evaluateMicSignalQuality,
  isDeviceConstraintError,
  micPeakToDb,
  micPeakToMeterPercent,
  normalizeMicDeviceList,
  resolveDeviceLabel,
  type MicAudioProcessingOpts,
} from './micModel';
import type { MicOsStatus, MicTestRecordingInfo } from '../types';

export type RecordingPhase = 'idle' | 'countdown' | 'recording' | 'saving';
export type MicTestPhase = 'idle' | 'starting' | 'recording' | 'saving';

export interface MicDeviceOption {
  deviceId: string;
  label: string;
  isDefault?: boolean;
}

interface RecordingStore {
  phase: RecordingPhase;
  countdownLeft: number;
  countdownRatio: number;
  /** 0..1 对数刻度电平（用于进度条宽度） */
  level: number;
  /** 当前瞬时输入峰值 dBFS（-120~0） */
  levelDb: number;
  peakAbs: number;
  elapsedSec: number;
  clipId: string | null;
  errorMessage: string | null;
  lastSavedRecordingId: string | null;
  lastRecordingPeakAbs: number | null;
  lastRecordingPeakDb: number | null;
  lastRecordingSilent: boolean | null;
  devices: MicDeviceOption[];
  selectedDeviceId: string;
  rawMicMode: boolean;
  osStatus: MicOsStatus | null;
  osStatusBusy: boolean;

  // 设置中心独立麦克风测试状态
  testPhase: MicTestPhase;
  testLevelPercent: number;
  testLevelDb: number;
  testPeakAbs: number;
  testElapsedSec: number;
  testMaxPeakAbs: number;
  testWeak: boolean;
  testMessage: string | null;
  testError: string | null;
  testResult: MicTestRecordingInfo | null;
  testUrl: string | null;
  testPlaybackSec: number;

  refreshDevices: () => Promise<void>;
  refreshOsStatus: () => Promise<MicOsStatus | null>;
  unmuteSystemMic: () => Promise<boolean>;
  setSystemMicVolume: (scalar: number) => Promise<void>;
  setSelectedDeviceId: (deviceId: string) => void;
  setRawMicMode: (v: boolean) => void;
  clearError: () => void;

  startOrToggleByV: () => void;
  cancelCountdown: () => void;

  startMicTest: () => Promise<boolean>;
  stopMicTest: () => void;
  cancelMicTest: () => void;
}

// ---------------- V 键录音模块句柄 ----------------
let stream: MediaStream | null = null;
let streamPromise: Promise<MediaStream> | null = null;
let recorder: MediaRecorder | null = null;
let chunks: Blob[] = [];
let audioCtx: AudioContext | null = null;
let sourceNode: MediaStreamAudioSourceNode | null = null;
let analyser: AnalyserNode | null = null;
let rafId: number | null = null;
let monitorTimer: number | null = null;
let cdMeterTimer: number | null = null;
let recStartPerf = 0;
let stopping = false;
let lastAnnouncedSecond = -1;
let stopReason = 'auto-end';
let vMaxPeak = 0;
let vRmsSumSq = 0;
let vFrameCount = 0;
let vVoicedFrames = 0;
let osStatusPromise: Promise<MicOsStatus | null> | null = null;
/** 触发“系统静音”报错的那个目标端点 label，供错误横幅一键取消静音精确复用。 */
let lastMuteTargetLabel: string | null = null;

// ---------------- 设置中心测试录音模块句柄 ----------------
let tStream: MediaStream | null = null;
let tRecorder: MediaRecorder | null = null;
let tChunks: Blob[] = [];
let tAudioCtx: AudioContext | null = null;
let tSourceNode: MediaStreamAudioSourceNode | null = null;
let tAnalyser: AnalyserNode | null = null;
let tMonitorTimer: number | null = null;
let tRecStartPerf = 0;
let tStopping = false;
let tMaxPeak = 0;
let tRmsSumSq = 0;
let tFrameCount = 0;
let tVoicedFrames = 0;
let tDiscard = false;

function readAnalyserStats(a: AnalyserNode | null): { peak: number; rms: number } {
  if (!a) return { peak: 0, rms: 0 };
  const buf = new Float32Array(a.fftSize);
  a.getFloatTimeDomainData(buf);
  return computeTimeDomainPeakRms(buf);
}

function rmsDbFromAccum(sqSum: number, frames: number): number {
  const rms = frames > 0 ? Math.sqrt(sqSum / frames) : 0;
  return 20 * Math.log10(Math.max(rms, 1e-7));
}

function currentProcessingMode(fallbackRaw: boolean): 'standard' | 'raw' {
  return (
    useAppStore.getState().settings.audioRecording?.processingMode ??
    (fallbackRaw ? 'raw' : 'standard')
  );
}

function clearTimers(): void {
  if (rafId !== null) {
    cancelAnimationFrame(rafId);
    rafId = null;
  }
  if (monitorTimer !== null) {
    window.clearInterval(monitorTimer);
    monitorTimer = null;
  }
  if (cdMeterTimer !== null) {
    window.clearInterval(cdMeterTimer);
    cdMeterTimer = null;
  }
}

function closeAudioGraph(
  ctxRef: { ctx: AudioContext | null; src: MediaStreamAudioSourceNode | null },
): void {
  try {
    ctxRef.src?.disconnect();
  } catch {
    // 忽略重复断开
  }
  ctxRef.src = null;
  const c = ctxRef.ctx;
  ctxRef.ctx = null;
  if (c && c.state !== 'closed') {
    void c.close().catch(() => undefined);
  }
}

function stopTracks(s: MediaStream | null): void {
  if (!s) return;
  for (const t of s.getTracks()) {
    try {
      t.stop();
    } catch {
      // 忽略
    }
  }
}

function stopMicResources(): void {
  clearTimers();
  if (recorder && recorder.state !== 'inactive') {
    try {
      recorder.stop();
    } catch {
      // 忽略已停止的 recorder
    }
  }
  stopTracks(stream);
  stream = null;
  closeAudioGraph({ ctx: audioCtx, src: sourceNode });
  audioCtx = null;
  sourceNode = null;
  analyser = null;
}

function stopTestResources(): void {
  if (tMonitorTimer !== null) {
    window.clearInterval(tMonitorTimer);
    tMonitorTimer = null;
  }
  if (tRecorder && tRecorder.state !== 'inactive') {
    try {
      tRecorder.stop();
    } catch {
      // 忽略
    }
  }
  stopTracks(tStream);
  tStream = null;
  closeAudioGraph({ ctx: tAudioCtx, src: tSourceNode });
  tAudioCtx = null;
  tSourceNode = null;
  tAnalyser = null;
}

/** WebAudio 合成柔和提示音（显式传入 AudioContext；遵循持久化提示音开关与音量比例）。 */
function playChime(ctx: AudioContext | null, freq: number, durationSec: number, gainPeak = 0.12): void {
  if (!ctx || ctx.state === 'closed') return;
  const prefs = useAppStore.getState().settings.audioRecording;
  if (prefs?.chimeEnabled === false) return;
  const volRatio = Math.max(0, (prefs?.chimeVolume ?? 0.12) / 0.12);
  const scaledPeak = gainPeak * volRatio;
  if (scaledPeak <= 0) return;
  gainPeak = Math.min(0.6, Math.max(0.0001, scaledPeak));
  try {
    if (ctx.state === 'suspended') void ctx.resume();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = 'sine';
    osc.frequency.value = freq;
    const t0 = ctx.currentTime;
    gain.gain.setValueAtTime(0.0001, t0);
    gain.gain.exponentialRampToValueAtTime(gainPeak, t0 + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, t0 + durationSec);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start(t0);
    osc.stop(t0 + durationSec + 0.03);
  } catch {
    // 音频提示失败不阻断录音流程
  }
}

function blobToBase64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onload = () => {
      const s = String(fr.result ?? '');
      const idx = s.indexOf(',');
      resolve(idx >= 0 ? s.slice(idx + 1) : s);
    };
    fr.onerror = () => reject(new Error('读取录音数据失败'));
    fr.readAsDataURL(blob);
  });
}

function pickMimeType(): { mime: string; ext: string } {
  const candidates = [
    { mime: 'audio/webm;codecs=opus', ext: 'webm' },
    { mime: 'audio/webm', ext: 'webm' },
    { mime: 'audio/mp4', ext: 'mp4' },
    { mime: 'audio/ogg;codecs=opus', ext: 'ogg' },
  ];
  if (typeof MediaRecorder === 'undefined') return { mime: '', ext: 'webm' };
  for (const c of candidates) {
    if (MediaRecorder.isTypeSupported(c.mime)) return c;
  }
  return { mime: '', ext: 'webm' };
}

function createMediaRecorder(streamObj: MediaStream): { rec: MediaRecorder; mime: string; ext: string } {
  const { mime, ext } = pickMimeType();
  try {
    const rec = mime ? new MediaRecorder(streamObj, { mimeType: mime }) : new MediaRecorder(streamObj);
    return { rec, mime: rec.mimeType || mime, ext };
  } catch {
    // 某些 WebView2 版本对指定 mimeType 构造抛错，回退浏览器默认编码
    const rec = new MediaRecorder(streamObj);
    return { rec, mime: rec.mimeType || 'audio/webm', ext: 'webm' };
  }
}

/** 请求麦克风：先按所选真实设备约束请求；设备约束类错误自动回退到系统默认设备。 */
async function acquireMicStream(
  deviceId?: string | null,
  audioOpts?: MicAudioProcessingOpts,
): Promise<MediaStream> {
  if (!navigator.mediaDevices?.getUserMedia) {
    throw new DOMException('navigator.mediaDevices unavailable', 'SecurityError');
  }
  try {
    return await navigator.mediaDevices.getUserMedia(buildMicAudioConstraints(deviceId, audioOpts));
  } catch (err) {
    const realRequested = (deviceId ?? '').trim();
    if (realRequested && realRequested !== 'default' && isDeviceConstraintError(err)) {
      void api.logEvent('WARN', `mic 设备 ${realRequested.slice(0, 12)}... 约束失败，回退系统默认麦克风重试`);
      return navigator.mediaDevices.getUserMedia(buildMicFallbackConstraints(audioOpts));
    }
    throw err;
  }
}

let deviceChangeBound = false;

export const useRecordingStore = create<RecordingStore>((set, get) => {
  function readMeterPeak(): number {
    return readAnalyserStats(analyser).peak;
  }

  async function targetLabelFor(deviceId: string): Promise<string | null> {
    if (!deviceId || deviceId === 'default' || deviceId === 'communications') return null;
    const fromList = resolveDeviceLabel(get().devices, deviceId);
    if (fromList) return fromList;
    if (navigator.mediaDevices?.enumerateDevices) {
      try {
        const all = await navigator.mediaDevices.enumerateDevices();
        return resolveDeviceLabel(all, deviceId);
      } catch {
        return null;
      }
    }
    return null;
  }

  async function persistFinishedRecording(
    clipId: string,
    blob: Blob,
    ext: string,
    hintDur: number,
    recordedMaxPeak: number,
    rmsDb: number,
    voicedRatio: number,
  ) {
    set({ phase: 'saving' });
    const peakDb = micPeakToDb(recordedMaxPeak);
    const quality = evaluateMicSignalQuality(recordedMaxPeak, rmsDb, voicedRatio);
    const silent = quality.silent;
    try {
      const audioBase64 = await blobToBase64(blob);
      const delayMs = useAppStore.getState().settings.audioRecording?.delayMs ?? 0;
      const projectId = useAppStore.getState().project?.projectId;
      if (!projectId) throw new Error('项目已切换，录音未保存到当前项目');
      const updated = await api.saveRecording(projectId, {
        clipId,
        audioBase64,
        formatExt: ext,
        delayMs,
        durationHintSec: hintDur,
      });
      const clip = updated.clips.find((c) => c.clipId === clipId);
      const newRecId =
        clip?.recordings.filter((r) => !r.deletedAt).slice(-1)[0]?.recordingId ?? null;

      await useAppStore.getState().preloadRecordingUrls(updated);
      useAppStore.getState().applyServerProjectPreservingPlayback(updated);
      useAppStore.setState({
        voiceSource: newRecId ?? useAppStore.getState().voiceSource,
        selectedClipId: clipId,
        selectedTrackId:
          updated.tracks.find(
            (t) => t.kind === 'recording' && t.recordingId === newRecId && !t.deletedAt,
          )?.trackId ?? null,
      });

      const dur = clip?.recordings.find((r) => r.recordingId === newRecId)?.durationSec ?? 0;
      const warnMsg = silent
        ? `本次录音已保存为独立版本，但有效人声信号过低（平均能量 ${rmsDb.toFixed(1)} dB、有效片段占比 ${(voicedRatio * 100).toFixed(1)}%、峰值 ${peakDb.toFixed(1)} dB），疑似接近静音，请检查输入设备选择/回声消除设置或到「设置 → 麦克风」测试`
        : null;

      set({
        phase: 'idle',
        lastSavedRecordingId: newRecId,
        lastRecordingPeakAbs: recordedMaxPeak,
        lastRecordingPeakDb: peakDb,
        lastRecordingSilent: silent,
        errorMessage: warnMsg,
        level: 0,
        peakAbs: 0,
      });
      useAppStore
        .getState()
        .pushToast(
          silent ? 'error' : 'info',
          silent
            ? warnMsg!
            : `录音已保存为独立版本（时长 ${dur.toFixed(1)}s，输入峰值 ${peakDb.toFixed(1)} dB）。点击录音音轨即可与原声对比`,
        );
      void api.logEvent(
        silent ? 'WARN' : 'INFO',
        `record 版本入库完成 clipId=${clipId} recordingId=${newRecId} dur=${dur.toFixed(3)} reason=${stopReason} peakAbs=${recordedMaxPeak.toFixed(5)} peakDb=${peakDb.toFixed(1)} rmsDb=${rmsDb.toFixed(1)} voicedRatio=${voicedRatio.toFixed(3)} silent=${silent} reason=${quality.reason}`,
      );
    } catch (err) {
      set({ phase: 'idle', errorMessage: errorText(err), level: 0 });
      useAppStore.getState().pushToast('error', `录音保存失败：${errorText(err)}`);
    }
  }

  function beginRecordingWithStream(
    mediaStream: MediaStream,
    clipId: string,
    clipStart: number,
    clipEnd: number,
  ) {
    const main = useAppStore.getState();
    const p = main.project;
    if (!p || !stream || stream.id !== mediaStream.id) return;

    const clip = p.clips.find((c) => c.clipId === clipId);
    if (!clip) {
      stopMicResources();
      set({ phase: 'idle', errorMessage: '学习片段已不存在，录音未开始' });
      return;
    }
    // 采集会话固定 voiceSource='original'，配合 applyRecordingCapturePlan 只播背景声与画面时序，
    // 绝不把上一版个人录音或演员原声外放录入新麦克风音轨。
    const session = buildClipSessionFromClip(clip, 'original');
    session.startSec = clipStart;
    session.endSec = clipEnd;
    audioEngine.enterClip(session, null, true);
    audioEngine.setRecordingCapture(true);
    audioEngine.refreshAudioState();

    let recObj: MediaRecorder;
    let mime = '';
    let ext = 'webm';
    try {
      const created = createMediaRecorder(mediaStream);
      recObj = created.rec;
      mime = created.mime;
      ext = created.ext;
    } catch (err) {
      audioEngine.setRecordingCapture(false);
      audioEngine.pauseManual();
      stopMicResources();
      set({ phase: 'idle', errorMessage: `无法启动录音编码器：${errorText(err)}` });
      return;
    }
    recorder = recObj;
    chunks = [];
    stopReason = 'auto-end';
    stopping = false;
    vMaxPeak = 0;
    vRmsSumSq = 0;
    vFrameCount = 0;
    vVoicedFrames = 0;
    recStartPerf = performance.now();

    recorder.ondataavailable = (ev) => {
      if (ev.data && ev.data.size > 0) chunks.push(ev.data);
    };
    recorder.onerror = (ev) => {
      void api.logEvent('ERROR', `record MediaRecorder 错误：${String(ev)}`);
    };
    recorder.onstop = () => {
      const recMime = recorder?.mimeType || mime || 'audio/webm';
      const finalBlob = new Blob(chunks, { type: recMime });
      const recordedMaxPeak = vMaxPeak;
      const recordedRmsDb = vFrameCount > 0 ? rmsDbFromAccum(vRmsSumSq, vFrameCount) : micPeakToDb(recordedMaxPeak);
      const recordedVoicedRatio =
        vFrameCount > 0 ? vVoicedFrames / vFrameCount : micPeakToDb(recordedMaxPeak) >= -50 ? 1 : 0;
      audioEngine.pauseManual();
      audioEngine.setRecordingCapture(false);
      const video = getVideo();
      const clipNow = useAppStore.getState().project?.clips.find((c) => c.clipId === clipId);
      const hintDur =
        video && clipNow
          ? Math.max(0.1, mediaTimeToProject(video.currentTime) - clipNow.startSec)
          : hintFallback(clipStart, clipEnd);
      const durHint = Math.max(hintDur, (performance.now() - recStartPerf) / 1000);
      stopTracks(stream);
      stream = null;
      closeAudioGraph({ ctx: audioCtx, src: sourceNode });
      audioCtx = null;
      sourceNode = null;
      analyser = null;
      clearTimers();
      recorder = null;

      if (finalBlob.size === 0) {
        const msg = '未采集到有效录音数据（请检查麦克风是否被系统静音、物理静音键开启或被占用）';
        set({ phase: 'idle', errorMessage: msg });
        main.pushToast('error', msg);
        return;
      }
      void persistFinishedRecording(
        clipId,
        finalBlob,
        ext,
        durHint,
        recordedMaxPeak,
        recordedRmsDb,
        recordedVoicedRatio,
      );
    };

    recorder.start(200);
    playChime(audioCtx, 1318, 0.24, 0.13);
    set({ phase: 'recording', countdownRatio: 0, elapsedSec: 0, errorMessage: null, levelDb: -120 });
    void api.logEvent(
      'INFO',
      (() => {
        const trk = mediaStream.getAudioTracks()[0];
        const ts = (trk?.getSettings?.() ?? {}) as MediaTrackSettings;
        return `record 开始录音 clipId=${clipId} start=${clipStart.toFixed(2)} end=${clipEnd.toFixed(2)} mime=${mime} label=${trk?.label ?? ""} appliedAec=${ts.echoCancellation} appliedNs=${ts.noiseSuppression} appliedAgc=${ts.autoGainControl}`;
      })(),
    );

    monitorTimer = window.setInterval(() => {
      if (get().phase !== 'recording' || stopping) return;
      const video = getVideo();
      const elapsed = (performance.now() - recStartPerf) / 1000;
      const stats = readAnalyserStats(analyser);
      const peak = stats.peak;
      vMaxPeak = Math.max(vMaxPeak, peak);
      vRmsSumSq += stats.rms * stats.rms;
      vFrameCount += 1;
      if (micPeakToDb(peak) >= -50) vVoicedFrames += 1;
      const level = micPeakToMeterPercent(peak) / 100;
      const levelDb = micPeakToDb(peak);
      set({ level, levelDb, peakAbs: peak, elapsedSec: elapsed });

      if (video && (video.paused || video.currentTime >= clipEnd - 0.04)) {
        finishRecording(video.paused && video.currentTime < clipEnd - 0.08 ? 'manual-pause' : 'auto-end');
      }
    }, 100);
  }

  function hintFallback(start: number, end: number): number {
    return Math.max(0.1, end - start);
  }

  function finishRecording(reason: string) {
    if (stopping || get().phase !== 'recording') return;
    stopping = true;
    stopReason = reason;
    if (monitorTimer !== null) {
      window.clearInterval(monitorTimer);
      monitorTimer = null;
    }
    void api.logEvent('INFO', `record 停止录音 reason=${reason}`);
    if (recorder && recorder.state !== 'inactive') {
      try {
        recorder.stop();
      } catch (err) {
        stopMicResources();
        audioEngine.setRecordingCapture(false);
        set({ phase: 'idle', errorMessage: errorText(err) });
      }
    } else {
      stopMicResources();
      audioEngine.setRecordingCapture(false);
      set({ phase: 'idle' });
    }
  }

  return {
    phase: 'idle',
    countdownLeft: 5,
    countdownRatio: 1,
    level: 0,
    levelDb: -120,
    peakAbs: 0,
    elapsedSec: 0,
    clipId: null,
    errorMessage: null,
    lastSavedRecordingId: null,
    lastRecordingPeakAbs: null,
    lastRecordingPeakDb: null,
    lastRecordingSilent: null,
    devices: [],
    selectedDeviceId: useAppStore.getState().settings.audioRecording?.deviceId || 'default',
    rawMicMode: useAppStore.getState().settings.audioRecording?.processingMode === 'raw',
    osStatus: null,
    osStatusBusy: false,

    testPhase: 'idle',
    testLevelPercent: 0,
    testLevelDb: -120,
    testPeakAbs: 0,
    testElapsedSec: 0,
    testMaxPeakAbs: 0,
    testWeak: false,
    testMessage: null,
    testError: null,
    testResult: null,
    testUrl: null,
    testPlaybackSec: 0,

    refreshDevices: async () => {
      try {
        if (!navigator.mediaDevices?.enumerateDevices) return;
        const all = await navigator.mediaDevices.enumerateDevices();
        const list = normalizeMicDeviceList(all);
        const curSelected = get().selectedDeviceId;
        const stillThere =
          curSelected === 'default' || curSelected === '' || list.some((d) => d.deviceId === curSelected);
        set({
          devices: list,
          selectedDeviceId: stillThere ? curSelected : 'default',
        });
      } catch {
        // 忽略枚举失败
      }
    },

    refreshOsStatus: async () => {
      const requestedDeviceId = get().selectedDeviceId;
      set({ osStatusBusy: true });
      try {
        const targetLabel = await targetLabelFor(requestedDeviceId);
        if (get().selectedDeviceId !== requestedDeviceId) {
          set({ osStatusBusy: false });
          return get().osStatus;
        }
        const st = await api.getMicOsStatus(targetLabel);
        if (get().selectedDeviceId !== requestedDeviceId) {
          set({ osStatusBusy: false });
          return get().osStatus;
        }
        set({ osStatus: st, osStatusBusy: false });
        return st;
      } catch (err) {
        set({ osStatusBusy: false });
        void api.logEvent('WARN', `mic 读取系统状态失败：${errorText(err)}`);
        return null;
      }
    },

    unmuteSystemMic: async () => {
      try {
        const targetLabel = lastMuteTargetLabel ?? (await targetLabelFor(get().selectedDeviceId));
        const cur = await api.getMicOsStatus(targetLabel);
        if (cur.matchedBy === 'fallback-default') {
          const msg = `未匹配到目标麦克风端点「${targetLabel ?? '所选设备'}」，为避免误改其它设备，未执行取消静音`;
          set({ errorMessage: msg, osStatus: cur });
          useAppStore.getState().pushToast('error', msg);
          return false;
        }
        const targetVol = cur.volumeScalar < 0.6 ? 0.75 : cur.volumeScalar;
        const next = await api.setMicOsState({
          muted: false,
          volumeScalar: targetVol,
          deviceName: targetLabel,
        });
        lastMuteTargetLabel = null;
        set({ osStatus: next, errorMessage: next.muted ? get().errorMessage : null });
        useAppStore
          .getState()
          .pushToast('info', `已取消「${next.name || '目标麦克风'}」的 Windows 系统静音，输入音量设为 ${Math.round(next.volumeScalar * 100)}%`);
        void api.logEvent(
          'INFO',
          `mic 用户主动取消系统静音成功 name=${next.name} matchedBy=${next.matchedBy ?? '-'} volumeScalar=${next.volumeScalar.toFixed(3)}`,
        );
        return true;
      } catch (err) {
        const msg = `取消系统静音失败：${errorText(err)}`;
        set({ errorMessage: msg });
        useAppStore.getState().pushToast('error', msg);
        return false;
      }
    },

    setSystemMicVolume: async (scalar) => {
      try {
        const targetLabel = await targetLabelFor(get().selectedDeviceId);
        const next = await api.setMicOsState({ volumeScalar: scalar, deviceName: targetLabel });
        set({ osStatus: next });
      } catch (err) {
        useAppStore.getState().pushToast('error', `调节系统输入音量失败：${errorText(err)}`);
      }
    },

    setRawMicMode: (v) => {
      set({ rawMicMode: v });
      useAppStore.getState().setRecordingPrefs({ processingMode: v ? 'raw' : 'standard' });
    },

    setSelectedDeviceId: (deviceId) => {
      lastMuteTargetLabel = null;
      set({ selectedDeviceId: deviceId });
      useAppStore.getState().setRecordingPrefs({ deviceId: deviceId || 'default' });
      void get().refreshOsStatus();
    },

    clearError: () => {
      lastMuteTargetLabel = null;
      set({ errorMessage: null });
    },

    startOrToggleByV: () => {
      const phase = get().phase;
      if (phase === 'countdown') {
        get().cancelCountdown();
        return;
      }
      if (phase === 'recording') {
        finishRecording('v-early-stop');
        return;
      }
      if (phase === 'saving') {
        useAppStore.getState().pushToast('info', '正在保存上一次录音，请稍候…');
        return;
      }

      const main = useAppStore.getState();
      const p = main.project;
      if (!p) {
        main.pushToast('info', '请先打开一个视频项目');
        return;
      }
      if (get().testPhase !== 'idle') {
        main.pushToast('info', '请先完成或取消设置中心的麦克风测试录音');
        return;
      }
      const clipId =
        (main.playMode === 'clip' && main.activeClipId ? main.activeClipId : null) ??
        main.selectedClipId ??
        p.clips[0]?.clipId ??
        null;
      const clip = p.clips.find((c) => c.clipId === clipId);
      if (!clip) {
        main.pushToast('info', '请先用 C 键（第一次起点、第二次终点）选择学习片段，再按 V 录音');
        return;
      }
      if (!navigator.mediaDevices?.getUserMedia) {
        const msg = '当前环境不支持麦克风采集（navigator.mediaDevices 不可用）';
        set({ errorMessage: msg });
        main.pushToast('error', msg);
        return;
      }

      const chosenDeviceId =
        main.settings.audioRecording?.deviceId || get().selectedDeviceId || 'default';
      lastMuteTargetLabel = null;
      main.selectClip(clip.clipId);
      set({
        phase: 'countdown',
        countdownLeft: 5,
        countdownRatio: 1,
        clipId: clip.clipId,
        selectedDeviceId: chosenDeviceId,
        level: 0,
        levelDb: -120,
        peakAbs: 0,
        errorMessage: null,
      });
      void api.logEvent(
        'INFO',
        `record 启动5秒倒计时 clipId=${clip.clipId} range=${clip.startSec.toFixed(2)}-${clip.endSec.toFixed(2)} deviceId=${chosenDeviceId}`,
      );

      // 倒计时开始时并行针对所选目标端点检查 Windows Core Audio 静音/音量状态
      osStatusPromise = targetLabelFor(chosenDeviceId)
        .then((label) =>
          api.getMicOsStatus(label).then((st) => ({ st, label })),
        )
        .then(({ st, label }) => {
          set({ osStatus: st });
          if (st.matchedBy === 'fallback-default') {
            void api.logEvent(
              'WARN',
              `record 目标端点「${label ?? chosenDeviceId}」未匹配，系统状态回退默认端点：${st.errorMessage ?? ''}`,
            );
          }
          return st;
        })
        .catch(() => null);

      // 倒计时期间预热麦克风（统一只创建/复用一个 AudioContext，绝不随后关闭重建）
      if (!audioCtx || audioCtx.state === 'closed') {
        audioCtx = new AudioContext();
      }
      if (audioCtx.state === 'suspended') void audioCtx.resume();
      playChime(audioCtx, 880, 0.14, 0.11);
      lastAnnouncedSecond = 5;

      const vProcMode = currentProcessingMode(get().rawMicMode);
      // 声学对照实验实证（docs/stage56-evidence/headphone-ab-webview-pcm.json）：背景外放时开启 AEC 会将有效人声帧占比压到 0.077（-60.8dB），
      // 而 V 录制已主动屏蔽原声轨、无需 AEC 抵消演员原声；关闭 AEC 保留 NS+AGC 后恢复 0.569 有效帧占比（与不播背景一致）。
      const vAec = useAppStore.getState().settings.audioRecording?.vEchoCancellation === true;
      streamPromise = acquireMicStream(
        chosenDeviceId,
        vProcMode === 'raw' ? { processingMode: 'raw' } : { processingMode: 'standard', echoCancellation: vAec },
      );
      streamPromise
        .then((s) => {
          if (get().phase !== 'countdown') {
            stopTracks(s);
            return;
          }
          stream = s;
          const ctx = audioCtx && audioCtx.state !== 'closed' ? audioCtx : (audioCtx = new AudioContext());
          try {
            sourceNode?.disconnect();
          } catch {
            // ignore
          }
          sourceNode = ctx.createMediaStreamSource(s);
          analyser = ctx.createAnalyser();
          analyser.fftSize = 1024;
          sourceNode.connect(analyser);
          void get().refreshDevices();
          // 倒计时阶段即显示实时电平，让用户立刻知道麦克风是否有信号
          cdMeterTimer = window.setInterval(() => {
            if (get().phase !== 'countdown') return;
            const pk = readMeterPeak();
            set({ level: micPeakToMeterPercent(pk) / 100, levelDb: micPeakToDb(pk), peakAbs: pk });
          }, 100);
        })
        .catch((err) => {
          if (get().phase !== 'countdown') return;
          const info = describeMicError(err);
          stopMicResources();
          set({ phase: 'idle', errorMessage: info.message });
          main.pushToast('error', info.message);
          void api.logEvent('ERROR', `record 麦克风打开失败 ${info.name} ${info.message}`);
        });

      const startPerf = performance.now();
      const step = () => {
        if (get().phase !== 'countdown') {
          rafId = null;
          return;
        }
        const elapsedSec = (performance.now() - startPerf) / 1000;
        const remaining = Math.max(0, 5 - elapsedSec);
        const ceilSec = Math.max(1, Math.ceil(remaining));
        set({ countdownLeft: ceilSec, countdownRatio: remaining / 5 });

        if (ceilSec !== lastAnnouncedSecond && remaining > 0) {
          lastAnnouncedSecond = ceilSec;
          playChime(audioCtx, ceilSec === 1 ? 1046 : 880, 0.13, 0.1);
        }

        if (remaining <= 0) {
          rafId = null;
          if (cdMeterTimer !== null) {
            window.clearInterval(cdMeterTimer);
            cdMeterTimer = null;
          }
          const deadline = performance.now() + 8000;
          let freshOsChecked = false;
          let freshOsSt: MicOsStatus | null = null;
          const tryStart = () => {
            if (get().phase !== 'countdown') return;
            // 确认目标系统端点静音状态：若 mute=true，视频开播前明确中止，绝不录一段无声视频
            const proceed = async () => {
              if (!freshOsChecked) {
                const targetLabel = await targetLabelFor(chosenDeviceId);
                lastMuteTargetLabel = targetLabel;
                const queried = await Promise.race([
                  api.getMicOsStatus(targetLabel).catch(() => null),
                  new Promise<MicOsStatus | null>((res) => setTimeout(() => res(null), 1000)),
                ]);
                freshOsSt =
                  queried ??
                  (await Promise.race([
                    osStatusPromise ?? Promise.resolve(get().osStatus),
                    new Promise<MicOsStatus | null>((res) => setTimeout(() => res(get().osStatus), 300)),
                  ]));
                freshOsChecked = true;
                if (freshOsSt?.matchedBy === 'fallback-default') {
                  void api.logEvent(
                    'WARN',
                    `record 倒计时结束检查端点回退默认端点 target=${targetLabel ?? chosenDeviceId} name=${freshOsSt.name}`,
                  );
                }
              }
              const osSt = freshOsSt;
              if (get().phase !== 'countdown') return;
              if (osSt?.available && osSt.muted) {
                stopMicResources();
                const msg = `检测到目标 Windows 麦克风端点处于「静音」状态（设备：${osSt.name || '默认录音设备'}${osSt.matchedBy === 'fallback-default' ? '，当前为回退默认端点状态' : ''}）。已在视频开播前中止录音。请点击下方「取消系统静音」或按笔记本麦克风静音键解除后重按 V`;
                set({ phase: 'idle', errorMessage: msg, level: 0, osStatus: osSt });
                main.pushToast('error', '目标系统麦克风端点处于静音状态，已中止录音（详见画面下方提示）');
                void api.logEvent(
                  'WARN',
                  `record 因系统麦克风静音中止 muted=true name=${osSt.name} endpointId=${osSt.endpointId} matchedBy=${osSt.matchedBy ?? '-'}`,
                );
                return;
              }
              if (stream) {
                beginRecordingWithStream(stream, clip.clipId, clip.startSec, clip.endSec);
              } else if (performance.now() < deadline) {
                setTimeout(tryStart, 120);
              } else {
                stopMicResources();
                const msg = '等待麦克风就绪超时，请检查麦克风权限、连接与系统静音设置';
                set({ phase: 'idle', errorMessage: msg });
                main.pushToast('error', msg);
              }
            };
            void proceed();
          };
          tryStart();
          return;
        }
        rafId = requestAnimationFrame(step);
      };
      rafId = requestAnimationFrame(step);
    },

    cancelCountdown: () => {
      if (get().phase !== 'countdown') return;
      stopMicResources();
      set({ phase: 'idle', countdownRatio: 1, countdownLeft: 5, level: 0, levelDb: -120 });
      useAppStore.getState().pushToast('info', '已取消本次录音准备（倒计时取消）');
      void api.logEvent('INFO', 'record 倒计时已取消（V 键或按钮取消）');
    },

    startMicTest: async () => {
      const cur = get();
      if (cur.testPhase === 'recording') {
        get().stopMicTest();
        return true;
      }
      if (cur.testPhase !== 'idle') return false;
      if (cur.phase !== 'idle') {
        useAppStore.getState().pushToast('info', '请先结束或取消片段录音，再进行麦克风测试');
        return false;
      }
      if (!navigator.mediaDevices?.getUserMedia) {
        set({ testError: '当前环境不支持麦克风采集（navigator.mediaDevices 不可用）' });
        return false;
      }

      // 先查系统静音：若系统静音开启则明确提示并提供取消静音入口，不进入“录完无声”的假成功
      const osSt = await get().refreshOsStatus();
      if (osSt?.available && osSt.muted) {
        const msg = `当前系统麦克风「${osSt.name || '默认设备'}」处于 Windows 静音状态。请点击下方「取消系统静音」，再点击「开始测试录音」。`;
        set({ testError: msg, testMessage: null });
        useAppStore.getState().pushToast('error', 'Windows 系统麦克风当前处于静音状态，请先取消静音');
        void api.logEvent('WARN', `mic 测试录音前检出系统静音 name=${osSt.name}`);
        return false;
      }

      set({
        testPhase: 'starting',
        testError: null,
        testMessage: null,
        testLevelPercent: 0,
        testLevelDb: -120,
        testPeakAbs: 0,
        testMaxPeakAbs: 0,
        testWeak: false,
        testElapsedSec: 0,
        testResult: null,
        testUrl: null,
        testPlaybackSec: 0,
      });

      try {
        const processingMode = currentProcessingMode(get().rawMicMode);
        if (get().rawMicMode !== (processingMode === 'raw')) {
          set({ rawMicMode: processingMode === 'raw' });
        }
        const s = await acquireMicStream(get().selectedDeviceId, { processingMode });
        if (get().testPhase !== 'starting') {
          stopTracks(s);
          return false;
        }
        tStream = s;
        tDiscard = false;
        tStopping = false;
        tMaxPeak = 0;
        tRmsSumSq = 0;
        tFrameCount = 0;
        tVoicedFrames = 0;
        tChunks = [];
        tAudioCtx = new AudioContext();
        if (tAudioCtx.state === 'suspended') await tAudioCtx.resume();
        tAnalyser = tAudioCtx.createAnalyser();
        tAnalyser.fftSize = 1024;
        tSourceNode = tAudioCtx.createMediaStreamSource(s);
        tSourceNode.connect(tAnalyser);

        await get().refreshDevices();
        // 把实际打开的设备同步到下拉框选中项
        const trackDevId = s.getAudioTracks()[0]?.getSettings().deviceId;
        if (trackDevId && get().selectedDeviceId !== trackDevId) {
          const exists = get().devices.some((d) => d.deviceId === trackDevId);
          if (exists) set({ selectedDeviceId: trackDevId });
        }

        const { rec, ext } = createMediaRecorder(s);
        tRecorder = rec;
        tRecStartPerf = performance.now();

        rec.ondataavailable = (ev) => {
          if (ev.data && ev.data.size > 0) tChunks.push(ev.data);
        };
        rec.onstop = () => {
          const finalBlob = new Blob(tChunks, { type: rec.mimeType || 'audio/webm' });
          const discard = tDiscard;
          const durReal = (performance.now() - tRecStartPerf) / 1000;
          const monitoredRmsDb = rmsDbFromAccum(tRmsSumSq, tFrameCount);
          const monitoredFrames = tFrameCount;
          const monitoredVoicedRatio =
            monitoredFrames > 0 ? tVoicedFrames / monitoredFrames : tMaxPeak >= 0.00316 ? 1 : 0;
          stopTestResources();
          tRecorder = null;

          if (discard) {
            set({ testPhase: 'idle', testLevelPercent: 0, testMessage: '已取消本次测试录音' });
            void api.logEvent('INFO', 'mic 测试录音已取消（释放麦克风资源）');
            return;
          }
          if (finalBlob.size === 0) {
            set({
              testPhase: 'idle',
              testError: '未录制到有效音频字节（录音数据为空），请检查麦克风静音或连接状态',
            });
            return;
          }
          void (async () => {
            set({ testPhase: 'saving' });
            try {
              const b64 = await blobToBase64(finalBlob);
              const info = await api.saveMicTestRecording(b64, ext);
              const backendRmsDb = 20 * Math.log10(Math.max(info.rms, 1e-7));
              const avgRmsDb = monitoredFrames > 0 ? monitoredRmsDb : backendRmsDb;
              const quality = evaluateMicSignalQuality(info.peakAbs, avgRmsDb, monitoredVoicedRatio);
              const weak = quality.silent;
              const url = convertFileSrc(info.wavPath);
              set({
                testPhase: 'idle',
                testResult: info,
                testWeak: weak,
                testUrl: url,
                testLevelPercent: 0,
                testPeakAbs: 0,
                testMessage: weak
                  ? `已生成 WAV 文件（${info.durationSec.toFixed(2)}s），但有效人声信号过低（平均能量 ${avgRmsDb.toFixed(1)} dB、有效片段占比 ${(monitoredVoicedRatio * 100).toFixed(1)}%、峰值 ${info.peakDb.toFixed(1)} dB），接近静音。请检查所选输入设备、系统静音或物理静音键后重试`
                  : `真实录音已生成并校验：WAV 48kHz 单声道，时长 ${info.durationSec.toFixed(2)}s，峰值 ${info.peakDb.toFixed(1)} dB，平均能量 ${backendRmsDb.toFixed(1)} dB`,
              });
              void api.logEvent(
                weak ? 'WARN' : 'INFO',
                `mic 测试录音落盘完成 peakAbs=${info.peakAbs.toFixed(5)} peakDb=${info.peakDb.toFixed(1)} rmsDb=${avgRmsDb.toFixed(1)} voicedRatio=${monitoredVoicedRatio.toFixed(3)} dur=${info.durationSec.toFixed(3)} weak=${weak} elapsedMs=${Math.round(durReal * 1000)}`,
              );
            } catch (err) {
              set({ testPhase: 'idle', testError: `测试录音保存失败：${errorText(err)}` });
            }
          })();
        };

        rec.start(200);
        set({ testPhase: 'recording' });
        void api.logEvent('INFO', `mic 测试录音开始 device=${trackDevId ?? 'default'} mime=${rec.mimeType}`);

        tMonitorTimer = window.setInterval(() => {
          if (get().testPhase !== 'recording') return;
          const stats = readAnalyserStats(tAnalyser);
          const pk = stats.peak;
          tMaxPeak = Math.max(tMaxPeak, pk);
          tRmsSumSq += stats.rms * stats.rms;
          tFrameCount += 1;
          if (micPeakToDb(pk) >= -50) tVoicedFrames += 1;
          set({
            testPeakAbs: pk,
            testLevelPercent: micPeakToMeterPercent(pk),
            testLevelDb: micPeakToDb(pk),
            testMaxPeakAbs: tMaxPeak,
            testElapsedSec: (performance.now() - tRecStartPerf) / 1000,
          });
          if (performance.now() - tRecStartPerf > 60000) {
            get().stopMicTest();
          }
        }, 100);
        return true;
      } catch (err) {
        stopTestResources();
        const info = describeMicError(err);
        set({ testPhase: 'idle', testError: info.message });
        void api.logEvent('ERROR', `mic 测试录音打开失败 ${info.name} ${info.message}`);
        return false;
      }
    },

    stopMicTest: () => {
      if (get().testPhase !== 'recording' || tStopping) return;
      tStopping = true;
      tDiscard = false;
      if (tMonitorTimer !== null) {
        window.clearInterval(tMonitorTimer);
        tMonitorTimer = null;
      }
      if (tRecorder && tRecorder.state !== 'inactive') {
        try {
          tRecorder.stop();
        } catch {
          stopTestResources();
          set({ testPhase: 'idle' });
        }
      }
    },

    cancelMicTest: () => {
      if (get().testPhase === 'idle') return;
      tDiscard = true;
      tStopping = true;
      if (tMonitorTimer !== null) {
        window.clearInterval(tMonitorTimer);
        tMonitorTimer = null;
      }
      stopTestResources();
      tRecorder = null;
      set({
        testPhase: 'idle',
        testLevelPercent: 0,
        testPeakAbs: 0,
        testLevelDb: -120,
      });
    },
  };
});

// 设备热插拔监听：只绑定一次全局事件，避免多次进入设置页重复监听
if (!deviceChangeBound && typeof navigator !== 'undefined' && navigator.mediaDevices?.addEventListener) {
  deviceChangeBound = true;
  navigator.mediaDevices.addEventListener('devicechange', () => {
    void useRecordingStore
      .getState()
      .refreshDevices()
      .then(() => useRecordingStore.getState().refreshOsStatus());
  });
}
