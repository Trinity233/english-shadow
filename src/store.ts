import { create } from 'zustand';
import { convertFileSrc } from '@tauri-apps/api/core';
import { api, errorText } from './api';
import { getVideo, seekTo, togglePlay } from './modules/playerController';
import { mediaTimeToProject } from './modules/mediaTimeMap';
import { useMediaCompatStore } from './modules/mediaCompatStore';
import { commandBridge } from './modules/historyBridge';
import { audioEngine } from './modules/audioEngine';
import {
  hasPlayableSeparation,
  type SeparationAudioSources,
} from './modules/separationModel';
import {
  buildClipSessionFromClip,
  computeVoiceChoices,
  cycleVoiceChoice,
  hasActiveTrack,
  type PlayMode,
} from './modules/playModeModel';
import type {
  AppearanceSettings,
  AudioRecordingPrefs,
  AudioSeparationPrefs,
  ProjectData,
  ProjectListSyncResult,
  ProjectSummary,
  Settings,
  Toast,
} from './types';
import {
  applyTheme,
  findTheme,
  layoutDiffers,
  layoutSuggestion,
  resolveThemeId,
  systemPrefersDark,
  validateTheme,
} from './theme/themeEngine';

export { DEFAULT_LAYOUT, normalizeLayout } from './modules/layoutModel';
import type { LayoutState } from './types';
import { DEFAULT_LAYOUT, normalizeLayout } from './modules/layoutModel';

export interface PendingLayout {
  themeId: string;
  themeName: string;
  suggestion: Partial<LayoutState>;
}

interface AppStore {
  ready: boolean;
  initError: string | null;
  libraryRoot: string;
  settings: Settings;
  appearance: AppearanceSettings;
  projects: ProjectSummary[];
  /** 左侧资料库列表当前选中项（右键/点击高亮；可与当前打开项不同） */
  selectedProjectId: string | null;
  project: ProjectData | null;
  videoUrl: string | null;
  layout: LayoutState;
  pendingLayout: PendingLayout | null;
  settingsOpen: boolean;
  searchQuery: string;
  playing: boolean;
  fullscreen: boolean;
  currentTime: number;
  duration: number;
  selectedTrackId: string | null;

  /** 顶层播放模式：full = 全视频播放（默认），clip = 片段跟读 */
  playMode: PlayMode;
  /** 当前处于片段跟读模式的片段 ID（full 模式下为 null） */
  activeClipId: string | null;
  /** 当前人声来源：'original' 或某个 recordingId（背景不参与切换） */
  voiceSource: string;
  /** 片段列表当前选中的学习片段 */
  selectedClipId: string | null;
  /** recordingId -> asset URL 缓存，保证点轨时同步手势内即可 play() */
  recordingUrls: Record<string, string>;

  audioSources: SeparationAudioSources | null;
  busy: string | null;
  toasts: Toast[];
  /** 最近一次编辑域（字幕 or 片段/音轨），供 Ctrl+Z/Y 路由到对应撤销栈 */
  lastEditDomain: 'subtitle' | 'clip' | null;

  noteEditDomain: (domain: 'subtitle' | 'clip') => void;
  setSeparationPrefs: (patch: Partial<AudioSeparationPrefs>) => void;
  setRecordingPrefs: (patch: Partial<AudioRecordingPrefs>) => void;
  setProjectFromServer: (project: ProjectData) => void;
  /** 仅更新字幕轨道元数据（切换轨道/时间偏移），绝不触碰播放器时间或音频引擎。 */
  applySubtitleMetaUpdate: (project: ProjectData) => void;
  applyServerProjectPreservingPlayback: (project: ProjectData) => void;
  updateTrackGainLocal: (trackId: string, gainDb: number) => void;
  refreshAudioSources: () => Promise<void>;
  configureEngineTracks: (sourcesOverride?: SeparationAudioSources | null) => void;
  preloadRecordingUrls: (project: ProjectData) => Promise<void>;

  enterClipFollow: (clipId: string, voiceSource?: string, restartFromStart?: boolean) => boolean;
  switchVoiceByStep: (dir: 1 | -1) => void;
  exitClipMode: () => void;
  syncPlayModeFromEngine: (mode: PlayMode) => void;
  selectClip: (clipId: string | null) => void;

  init: () => Promise<void>;
  refreshProjects: () => Promise<void>;
  syncProjectsFromDisk: () => Promise<ProjectListSyncResult | null>;
  deleteProject: (projectId: string) => Promise<boolean>;
  setSelectedProjectId: (id: string | null) => void;
  importVideo: (srcPath?: string) => Promise<void>;
  openProject: (projectId: string) => Promise<void>;
  reloadProject: () => Promise<void>;
  renameProject: (projectId: string, newName: string) => Promise<boolean>;
  renameProjectInner: (projectId: string, newName: string) => Promise<boolean>;
  revealProject: (projectId: string) => Promise<void>;
  updateLayout: (patch: Partial<LayoutState>, persist?: boolean) => void;
  resetLayout: () => void;
  setAppearance: (patch: Partial<AppearanceSettings>) => Promise<void>;
  applyPendingLayout: () => void;
  dismissPendingLayout: () => void;
  setPlaying: (playing: boolean) => void;
  setFullscreenState: (value: boolean) => void;
  setCurrentTime: (seconds: number) => void;
  setDuration: (seconds: number) => void;
  seekTo: (seconds: number) => void;
  selectTrack: (trackId: string | null) => void;
  setSettingsOpen: (open: boolean) => void;
  themeStudioOpen: boolean;
  openThemeStudio: () => void;
  closeThemeStudio: () => void;
  reapplyCommittedAppearance: () => void;
  leftTab: 'library' | 'clips';
  setLeftTab: (tab: 'library' | 'clips') => void;
  applyLibraryRootSwitch: (libraryRoot: string, projects: ProjectSummary[]) => Promise<void>;
  openClipList: () => void;
  pendingSeekSec: number | null;
  auditionKind: 'background' | 'voice' | null;
  enterStemAudition: (kind: 'background' | 'voice') => boolean;
  setSearchQuery: (query: string) => void;
  pushToast: (kind: Toast['kind'], text: string) => void;
  dismissToast: (id: number) => void;
  persistProjectUi: (immediate?: boolean) => void;
}

let uiTimer: number | null = null;
let toastSeq = 1;
/** 打开/重命名/导入/删除/切换资料库进行中计数：>0 时暂停后台自动对账，防止目录改名/卸载窗口期误判为外部删除 */
let projectOpInFlight = 0;
let syncInFlight = false;
let lastSyncWarnAt = 0;

const EMPTY_OPEN_PROJECT_PATCH = {
  project: null,
  videoUrl: null as string | null,
  playing: false,
  currentTime: 0,
  duration: 0,
  selectedTrackId: null as string | null,
  selectedClipId: null as string | null,
  activeClipId: null as string | null,
  playMode: 'full' as PlayMode,
  voiceSource: 'original',
  recordingUrls: {} as Record<string, string>,
  audioSources: null as SeparationAudioSources | null,
  auditionKind: null as 'background' | 'voice' | null,
  pendingSeekSec: null as number | null,
};

function clearUiPersistTimer(): void {
  if (uiTimer !== null) {
    window.clearTimeout(uiTimer);
    uiTimer = null;
  }
}

/** 删除选中项后从剩余列表中就近挑选继任选中项（先向后找最近存活项，再向前找，最后兜底首项）。 */
function pickNeighborSummary(
  oldList: ProjectSummary[],
  removedId: string,
  remaining: ProjectSummary[],
): ProjectSummary | null {
  if (remaining.length === 0) return null;
  const oldIdx = oldList.findIndex((p) => p.projectId === removedId);
  if (oldIdx < 0) return remaining[0];
  for (let i = oldIdx; i < oldList.length; i += 1) {
    const hit = remaining.find((p) => p.projectId === oldList[i].projectId);
    if (hit) return hit;
  }
  for (let i = oldIdx - 1; i >= 0; i -= 1) {
    const hit = remaining.find((p) => p.projectId === oldList[i].projectId);
    if (hit) return hit;
  }
  return remaining[0];
}

function applyAppearance(appearance: AppearanceSettings): void {
  const themeId = resolveThemeId(appearance, systemPrefersDark());
  const theme =
    appearance.customTheme && appearance.customTheme.themeId === themeId && !appearance.followSystem
      ? appearance.customTheme
      : findTheme(themeId);
  if (!theme) {
    void api.logEvent('WARN', `找不到主题：${themeId}`);
    return;
  }
  const check = validateTheme(theme);
  if (!check.ok) {
    void api.logEvent('ERROR', `主题校验失败 ${themeId}：${check.errors.join('; ')}`);
    return;
  }
  applyTheme(theme);
}

const DEFAULT_APPEARANCE: AppearanceSettings = {
  themeId: 'default-light',
  themeFamily: 'default',
  followSystem: true,
};

const DEFAULT_SETTINGS: Settings = {
  schemaVersion: 1,
  libraryRoot: null,
  lastProjectId: null,
  appearance: DEFAULT_APPEARANCE,
  shortcuts: {},
};

export const useAppStore = create<AppStore>((set, get) => ({
  ready: false,
  initError: null,
  libraryRoot: '',
  settings: DEFAULT_SETTINGS,
  appearance: DEFAULT_APPEARANCE,
  projects: [],
  selectedProjectId: null,
  project: null,
  videoUrl: null,
  layout: DEFAULT_LAYOUT,
  pendingLayout: null,
  settingsOpen: false,
  themeStudioOpen: false,
  leftTab: 'library',
  pendingSeekSec: null,
  auditionKind: null,
  searchQuery: '',
  playing: false,
  fullscreen: false,
  currentTime: 0,
  duration: 0,
  selectedTrackId: null,

  playMode: 'full',
  activeClipId: null,
  voiceSource: 'original',
  selectedClipId: null,
  recordingUrls: {},
  audioSources: null,
  busy: null,
  toasts: [],
  lastEditDomain: null,

  noteEditDomain: (domain) => set({ lastEditDomain: domain }),

  setSeparationPrefs: (patch) => {
    const next: AudioSeparationPrefs = {
      provider: get().settings.audioSeparation?.provider ?? 'auto',
      hopSec: get().settings.audioSeparation?.hopSec ?? 4,
      ...patch,
    };
    const settings = { ...get().settings, audioSeparation: next };
    set({ settings });
    void api.saveSettings(settings).catch((err) =>
      get().pushToast('error', `保存分离设置失败：${errorText(err)}`),
    );
  },

  setRecordingPrefs: (patch) => {
    const next: AudioRecordingPrefs = {
      ...get().settings.audioRecording,
      delayMs: get().settings.audioRecording?.delayMs ?? 0,
      deviceId: get().settings.audioRecording?.deviceId,
      ...patch,
    };
    const settings = { ...get().settings, audioRecording: next };
    set({ settings });
    void api.saveSettings(settings).catch((err) =>
      get().pushToast('error', `保存录音设置失败：${errorText(err)}`),
    );
  },

  setProjectFromServer: (project) => {
    set({ project });
    get().configureEngineTracks();
  },
  applySubtitleMetaUpdate: (project) => {
    set({ project });
  },

  /**
   * 片段/录音/音轨变更后的统一状态收敛（单次原子 set）：
   * - 同步清理 project、selectedTrackId、selectedClipId、voiceSource、recordingUrls 缓存；
   * - 若被删除片段正是当前跟读片段，立即在同一帧内退出片段跟读并清理 audioEngine 录音引用，不留半删除态。
   */
  applyServerProjectPreservingPlayback: (project) => {
    const prev = get();
    const validClipIds = new Set(project.clips.map((c) => c.clipId));
    const validRecIds = new Set(
      project.clips.flatMap((c) => c.recordings.filter((r) => !r.deletedAt).map((r) => r.recordingId)),
    );
    const activeTracks = project.tracks.filter((t) => !t.deletedAt);
    const validTrackIds = new Set(activeTracks.map((t) => t.trackId));

    const nextSelectedTrackId =
      prev.selectedTrackId && validTrackIds.has(prev.selectedTrackId)
        ? prev.selectedTrackId
        : null;

    const nextSelectedClipId =
      (project.ui.selectedClipId && validClipIds.has(project.ui.selectedClipId)
        ? project.ui.selectedClipId
        : prev.selectedClipId && validClipIds.has(prev.selectedClipId)
          ? prev.selectedClipId
          : null) ?? project.clips[0]?.clipId ?? null;

    const deletedVoiceSource = prev.voiceSource !== 'original' && !validRecIds.has(prev.voiceSource);
    let nextVoiceSource = prev.voiceSource || 'original';
    if (deletedVoiceSource) {
      const serverVoice = project.ui.activeVoice;
      const fallbackClip = project.clips.find((c) => c.clipId === nextSelectedClipId) ?? project.clips[0];
      nextVoiceSource =
        (serverVoice && serverVoice !== 'original' && validRecIds.has(serverVoice)
          ? serverVoice
          : fallbackClip?.activeRecordingId && validRecIds.has(fallbackClip.activeRecordingId)
            ? fallbackClip.activeRecordingId
            : null) ?? 'original';
    }

    // 清理已不属于活跃片段的录音 URL 缓存
    let recordingUrlsChanged = false;
    const recordingUrls: Record<string, string> = {};
    for (const [k, v] of Object.entries(prev.recordingUrls)) {
      const recId = k.startsWith('rel:') ? k.slice(4) : k;
      if (validRecIds.has(recId)) {
        recordingUrls[k] = v;
      } else {
        recordingUrlsChanged = true;
      }
    }

    const activeClipDeleted =
      prev.playMode === 'clip' &&
      Boolean(prev.activeClipId) &&
      !validClipIds.has(prev.activeClipId as string);

    if (activeClipDeleted) {
      // 先让音频引擎立即退出片段（停止旧 rec 音频、恢复全视频混音），再与状态合并提交
      audioEngine.exitClip();
    } else if (deletedVoiceSource && prev.voiceSource !== 'original') {
      // 删除的录音虽非当前播放片段，但占用了引擎 rec 音源引用：立即释放
      audioEngine.releaseRecordingSource();
    }

    // 分离区间变更（含删除片段级联清理分离区间）立即同步到 audioSources，不再等下一次分离才刷新
    const sepChanged =
      JSON.stringify(prev.project?.separation ?? null) !== JSON.stringify(project.separation ?? null);
    let nextAudioSources = prev.audioSources;
    if (sepChanged) {
      // 分离激活区间或状态变化（含切换到剩余片段分离/清理孤儿分离）时，先立即清空旧 stem URL，
      // 避免异步 refreshAudioSources 返回前短暂播放/显示已删除片段的旧 stem；随后立即拉取权威新 URL。
      nextAudioSources = prev.audioSources
        ? {
            ...prev.audioSources,
            background: null,
            voice: null,
            rangeStartSec:
              project.separation.status === 'done' ? (project.separation.rangeStartSec ?? 0) : 0,
            rangeEndSec:
              project.separation.status === 'done' ? (project.separation.rangeEndSec ?? 0) : 0,
          }
        : null;
    }

    set({
      project,
      audioSources: nextAudioSources,
      recordingUrls: recordingUrlsChanged ? recordingUrls : prev.recordingUrls,
      selectedTrackId: nextSelectedTrackId,
      selectedClipId: nextSelectedClipId,
      voiceSource: nextVoiceSource,
      ...(activeClipDeleted ? { playMode: 'full' as PlayMode, activeClipId: null, auditionKind: null } : {}),
    });
    get().configureEngineTracks(nextAudioSources);
    if (sepChanged) {
      // 异步校准最新 stem 的绝对 URL（区间已同步更新，URL 随后对齐）
      void get().refreshAudioSources();
    }

    if (activeClipDeleted) {
      get().persistProjectUi(true);
    }

    // 预载新出现的录音 URL（保存录音后立即可点击试听），并对存活跟读会话做非破坏对齐
    void get().preloadRecordingUrls(project).then(() => {
      const s = get();
      if (s.project?.projectId !== project.projectId || s.playMode !== 'clip' || !s.activeClipId) return;
      const clip = project.clips.find((c) => c.clipId === s.activeClipId);
      if (!clip) {
        s.exitClipMode();
        return;
      }
      let vs = s.voiceSource;
      const originalVoiceUsable =
        Boolean(s.audioSources?.background && s.audioSources?.voice) &&
        hasActiveTrack(project.tracks, 'originalVoice');
      const choices = computeVoiceChoices(clip, originalVoiceUsable, project.tracks);
      if (choices.length === 0) {
        s.exitClipMode();
        return;
      }
      if (!choices.includes(vs)) vs = choices[0];
      const session = buildClipSessionFromClip(clip, vs);
      const recUrl = session.voiceSource !== 'original' ? (get().recordingUrls[session.voiceSource] ?? null) : null;
      audioEngine.updateClipSession(session, recUrl);
      if (vs !== s.voiceSource) set({ voiceSource: vs });
    });
  },

  updateTrackGainLocal: (trackId, gainDb) => {
    const p = get().project;
    if (!p) return;
    const nextTracks = p.tracks.map((t) => (t.trackId === trackId ? { ...t, gainDb } : t));
    set({ project: { ...p, tracks: nextTracks } });
    audioEngine.refreshAudioState();
  },

  refreshAudioSources: async () => {
    const p = get().project;
    if (!p) {
      set({ audioSources: null });
      audioEngine.configureBase({
        separatedReady: false,
        tracks: [],
        bgUrl: null,
        voiceUrl: null,
        rangeStart: 0,
        rangeEnd: 0,
      });
      return;
    }
    try {
      const sources = await api.resolveSeparationAudio(p.projectId);
      set({ audioSources: sources });
      get().configureEngineTracks(sources);
    } catch (err) {
      void api.logEvent('WARN', `解析分离音频路径失败：${errorText(err)}`);
    }
  },

  configureEngineTracks: (sourcesOverride?: SeparationAudioSources | null) => {
    const p = get().project;
    if (!p) return;
    const sources = sourcesOverride ?? get().audioSources;
    const bgAbs = sources?.background ?? null;
    const voiceAbs = sources?.voice ?? null;
    const ready = hasPlayableSeparation(p.separation) && Boolean(bgAbs && voiceAbs);
    const rangeStart = sources?.rangeStartSec ?? p.separation.rangeStartSec ?? 0;
    const rangeEnd = sources?.rangeEndSec ?? p.separation.rangeEndSec ?? 0;
    audioEngine.configureBase({
      tracks: p.tracks.filter((t) => !t.deletedAt),
      bgUrl: ready && bgAbs ? convertFileSrc(bgAbs) : null,
      voiceUrl: ready && voiceAbs ? convertFileSrc(voiceAbs) : null,
      rangeStart,
      rangeEnd,
      separatedReady: ready,
    });
  },

  preloadRecordingUrls: async (project) => {
    const pairs = new Map<string, string>();
    for (const c of project.clips) {
      for (const r of c.recordings) {
        pairs.set(r.recordingId, r.relPath);
      }
    }
    const missing = [...pairs.entries()].filter(
      ([id, rel]) => !get().recordingUrls[id] || !get().recordingUrls[`rel:${id}`] || get().recordingUrls[`rel:${id}`] !== rel,
    );
    if (missing.length === 0) return;
    const results = await Promise.all(
      missing.map(async ([id, rel]) => {
        try {
          const abs = await api.resolveProjectMediaAbs(project.projectId, rel);
          return { id, rel, url: convertFileSrc(abs) };
        } catch {
          return null;
        }
      }),
    );
    set((prev) => {
      const next = { ...prev.recordingUrls };
      for (const item of results) {
        if (!item) continue;
        next[item.id] = item.url;
        next[`rel:${item.id}`] = item.rel;
      }
      return { recordingUrls: next };
    });
  },

  enterClipFollow: (clipId, voiceSource, restartFromStart = true) => {
    const s = get();
    const p = s.project;
    if (!p) {
      s.pushToast('info', '请先打开一个视频项目');
      return false;
    }
    const clip = p.clips.find((c) => c.clipId === clipId);
    if (!clip) {
      s.pushToast('error', '找不到所选学习片段');
      return false;
    }

    const choices = computeVoiceChoices(
      clip,
      Boolean(s.audioSources?.background && s.audioSources?.voice),
      p.tracks,
    );
    if (choices.length === 0) {
      s.pushToast('info', '当前片段没有可播放的人声或录音轨（原始人声轨可能已被移除），无法进入片段跟读');
      return false;
    }
    let vs = voiceSource ?? clip.activeRecordingId ?? s.voiceSource ?? 'original';
    if (!choices.includes(vs)) vs = choices[0];

    const session = buildClipSessionFromClip(clip, vs);
    const recUrl = session.voiceSource !== 'original' ? (s.recordingUrls[session.voiceSource] ?? null) : null;
    if (session.voiceSource !== 'original' && !recUrl) {
      // 录音 URL 尚未就绪时先解析再播放，并明确提示（不静默放成原声）
      s.pushToast('info', '正在加载录音文件…');
      void api
        .resolveProjectMediaAbs(p.projectId, session.recordingRelPath!)
        .then((abs) => {
          const url = convertFileSrc(abs);
          set((prev) => ({ recordingUrls: { ...prev.recordingUrls, [session.voiceSource]: url } }));
          audioEngine.enterClip(session, url, true);
        })
        .catch((err) => s.pushToast('error', `录音文件读取失败：${errorText(err)}`));
      set({ playMode: 'clip', activeClipId: clipId, auditionKind: null, voiceSource: session.voiceSource, selectedClipId: clipId });
      return true;
    }

    // 立即同步更新本地 activeRecordingId，记忆用户对当前片段的人声偏好
    const nextClips = p.clips.map((c) =>
      c.clipId === clipId ? { ...c, activeRecordingId: session.voiceSource === 'original' ? null : session.voiceSource } : c,
    );
    set({
      project: { ...p, clips: nextClips },
      playMode: 'clip',
      activeClipId: clipId,
      auditionKind: null,
      voiceSource: session.voiceSource,
      selectedClipId: clipId,
    });

    audioEngine.enterClip(session, recUrl, restartFromStart);
    void api.setClipVoice(p.projectId, clipId, session.voiceSource).catch((err) =>
      void api.logEvent('WARN', `保存人声选择失败：${errorText(err)}`),
    );
    s.persistProjectUi(false);
    void api.logEvent(
      'INFO',
      `playback 进入片段跟读 clipId=${clipId} voiceSource=${session.voiceSource} start=${session.startSec.toFixed(3)} end=${session.endSec.toFixed(3)}`,
    );
    return true;
  },

  switchVoiceByStep: (dir) => {
    const s = get();
    const p = s.project;
    if (!p) return;
    const clipId = s.playMode === 'clip' && s.activeClipId ? s.activeClipId : s.selectedClipId ?? p.clips[0]?.clipId ?? null;
    if (!clipId) {
      s.pushToast('info', '请先按 C 建立学习片段，或点击时间轴上的片段音轨');
      return;
    }
    const clip = p.clips.find((c) => c.clipId === clipId);
    if (!clip) return;
    const sepReady = Boolean(s.audioSources?.background && s.audioSources?.voice);
    const choices = computeVoiceChoices(clip, sepReady, p.tracks);
    if (choices.length === 0) {
      s.pushToast('info', '当前片段没有可切换的有效人声音轨（背景声不参与切换）');
      return;
    }
    const cur = s.playMode === 'clip' && s.activeClipId === clipId ? s.voiceSource : clip.activeRecordingId ?? 'original';
    const next = cycleVoiceChoice(cur, choices, dir);
    // 键盘切换与鼠标点轨调用同一个 enterClipFollow 播放逻辑
    s.enterClipFollow(clipId, next, true);
  },

  exitClipMode: () => {
    const s = get();
    audioEngine.exitClip();
    const t = s.currentTime;
    set({ playMode: 'full', activeClipId: null, auditionKind: null, currentTime: t });
    s.persistProjectUi(true);
    void api.logEvent('INFO', `playback 退出片段恢复全视频位置保留 pos=${t.toFixed(3)}`);
  },

  syncPlayModeFromEngine: (mode) => {
    set((prev) => ({
      playMode: mode,
      activeClipId: mode === 'clip' ? prev.activeClipId : null,
      auditionKind: mode === 'clip' ? prev.auditionKind : null,
    }));
  },

  enterStemAudition: (kind) => {
    const s = get();
    const p = s.project;
    if (!p) {
      s.pushToast('info', '请先打开一个视频项目');
      return false;
    }
    const sources = s.audioSources;
    const sepStart = sources?.rangeStartSec ?? p.separation.rangeStartSec ?? 0;
    const sepEnd = sources?.rangeEndSec ?? p.separation.rangeEndSec ?? 0;
    const trackKind = kind === 'background' ? 'background' : 'originalVoice';
    const separatedOk =
      hasPlayableSeparation(p.separation) &&
      Boolean(sources?.background && sources?.voice) &&
      sepEnd > sepStart;
    if (!separatedOk || !hasActiveTrack(p.tracks, trackKind)) {
      s.pushToast('error', kind === 'background' ? '背景声音轨尚未就绪或不存在' : '原始人声音轨已被移除或尚未分离，无法单独播放');
      return false;
    }
    const now = s.currentTime;
    const startSec = now >= sepStart && now < sepEnd - 0.5 ? now : sepStart;
    audioEngine.enterStemAudition(kind, startSec, sepEnd);
    set({ playMode: 'clip', activeClipId: null, auditionKind: kind });
    void api.logEvent(
      'INFO',
      `playback 进入独立分离试听 kind=${kind} start=${startSec.toFixed(2)} end=${sepEnd.toFixed(2)}`,
    );
    return true;
  },

  selectClip: (clipId) => {
    set({ selectedClipId: clipId });
    get().persistProjectUi(true);
  },

  init: async () => {
    try {
      const info = await api.appInit();
      const appearance = info.settings?.appearance ?? DEFAULT_APPEARANCE;
      const layout = normalizeLayout(info.layout);
      set({
        ready: true,
        initError: null,
        libraryRoot: info.libraryRoot,
        settings: info.settings ?? DEFAULT_SETTINGS,
        appearance,
        layout,
        projects: info.projects,
      });
      applyAppearance(appearance);
      void api.logEvent(
        'INFO',
        `init ok version=${info.appVersion} projects=${info.projects.length} ffprobe=${info.ffprobePath ?? '缺失'}`,
      );

      if (info.cliImport) {
        await get().importVideo(info.cliImport);
        return;
      }
      const last = info.settings?.lastProjectId;
      if (last && info.projects.some((p) => p.projectId === last && !p.broken)) {
        await get().openProject(last);
      }
    } catch (err) {
      set({ ready: true, initError: errorText(err) });
    }
  },

  refreshProjects: async () => {
    try {
      const list = await api.listProjects();
      const curSel = get().selectedProjectId;
      const selValid = Boolean(curSel && list.some((p) => p.projectId === curSel));
      const openId = get().project?.projectId ?? null;
      set({
        projects: list,
        selectedProjectId: selValid
          ? curSel
          : openId && list.some((p) => p.projectId === openId)
            ? openId
            : (list.find((p) => !p.broken)?.projectId ?? null),
      });
    } catch (err) {
      get().pushToast('error', `读取项目列表失败：${errorText(err)}`);
    }
  },

  setSelectedProjectId: (id) => set({ selectedProjectId: id }),

  syncProjectsFromDisk: async () => {
    if (!get().ready || syncInFlight || projectOpInFlight > 0) return null;
    syncInFlight = true;
    try {
      const res = await api.syncProjects();
      if (projectOpInFlight > 0) return null; // 等待期间开始了重命名/删除/打开操作，放弃本次结果避免竞态

      const prevProjects = get().projects;
      const prevSel = get().selectedProjectId;
      const openId = get().project?.projectId ?? null;
      const listChanged = JSON.stringify(prevProjects) !== JSON.stringify(res.projects);
      if (listChanged) {
        set({ projects: res.projects });
      }

      const openStillUsable = openId
        ? res.projects.some((p) => p.projectId === openId && !p.broken)
        : true;

      if (openId && !openStillUsable) {
        // 当前打开的项目被外部删除（文件夹/project.json 消失）或源视频被删导致损坏：立即清理选中与播放状态
        const removedExplicitly = res.removedProjectIds.includes(openId);
        const nextSelected =
          pickNeighborSummary(
            prevProjects,
            openId,
            res.projects.filter((p) => !p.broken),
          ) ?? pickNeighborSummary(prevProjects, openId, res.projects);

        clearUiPersistTimer();
        audioEngine.pauseManual();
        audioEngine.resetToFull();
        (commandBridge as unknown as { resetProjectHistory?: (() => void) | null }).resetProjectHistory?.();

        set({
          ...EMPTY_OPEN_PROJECT_PATCH,
          projects: res.projects,
          selectedProjectId: nextSelected?.projectId ?? null,
          leftTab: nextSelected ? get().leftTab : 'library',
        });

        void api.logEvent(
          'WARN',
          `sync_projects 检测到当前打开项目已在外部不可用（removedExplicitly=${removedExplicitly}），已卸载并同步列表 open=${openId}`,
        );

        if (nextSelected && !nextSelected.broken) {
          await get().openProject(nextSelected.projectId);
          get().pushToast('info', `当前项目文件已被移除，已切换至「${nextSelected.displayName}」`);
        } else {
          audioEngine.configureBase({
            separatedReady: false,
            tracks: [],
            bgUrl: null,
            voiceUrl: null,
            rangeStart: 0,
            rangeEnd: 0,
          });
          get().pushToast('info', '当前项目已从磁盘移除，已同步清理列表与选中状态');
        }
        return res;
      }

      // 当前打开项所在文件夹被用户在资源管理器中重命名：projectId 不变但文件夹路径变化，重新解析视频绝对路径
      if (openId && prevSel !== undefined) {
        const prevSum = prevProjects.find((p) => p.projectId === openId);
        const nextSum = res.projects.find((p) => p.projectId === openId);
        if (prevSum && nextSum && prevSum.folderName !== nextSum.folderName) {
          void api.logEvent('INFO', `sync_projects 检测到当前项目文件夹外部重命名 ${prevSum.folderName} -> ${nextSum.folderName}，重新解析视频路径`);
          await get().openProject(openId);
        }
      }

      // 当前未打开或打开项仍有效：同步列表选中项（右键选中的非打开项被外部删除时清除/就近迁移选中）
      if (prevSel && !res.projects.some((p) => p.projectId === prevSel)) {
        const neighbor = pickNeighborSummary(prevProjects, prevSel, res.projects);
        set({ selectedProjectId: neighbor?.projectId ?? openId ?? null });
      } else if (!prevSel && openId && res.projects.some((p) => p.projectId === openId)) {
        set({ selectedProjectId: openId });
      }
      return res;
    } catch (err) {
      const now = Date.now();
      if (now - lastSyncWarnAt > 30_000) {
        lastSyncWarnAt = now;
        void api.logEvent('WARN', `资料库自动同步暂时失败（保留当前列表）：${errorText(err)}`);
      }
      return null;
    } finally {
      syncInFlight = false;
    }
  },

  deleteProject: async (projectId) => {
    const prevProjects = get().projects;
    const target = prevProjects.find((p) => p.projectId === projectId) ?? null;
    if (!target) {
      // 列表里已无该项，仍触发一次后端对账清理可能残留的 library.json 索引
      const res = await api.deleteProject(projectId, true).catch(() => null);
      if (res) set({ projects: res.projects });
      return false;
    }
    if (projectOpInFlight > 0) {
      get().pushToast('info', '请等待当前项目操作完成后再执行删除');
      return false;
    }
    if (
      document.getElementById('es-countdown-overlay') ||
      document.getElementById('es-recording-indicator')
    ) {
      get().pushToast('error', '麦克风录音或倒计时进行中，请先结束录音再删除项目');
      return false;
    }

    projectOpInFlight += 1;
    const openId = get().project?.projectId ?? null;
    const isOpenTarget = openId === projectId;
    const savedTime = get().currentTime;
    const oldVideoUrl = get().videoUrl;

    if (isOpenTarget) {
      useMediaCompatStore.getState().resetForProjectSwitch();
      // 先暂停引擎并卸载 <video>，释放 Windows 下打开中的 MP4 文件句柄，确保文件夹可移入回收站
      audioEngine.pauseManual();
      audioEngine.resetToFull();
      set({ videoUrl: '', playing: false });
      await new Promise((r) => window.setTimeout(r, 350));
    }

    try {
      const res = await api.deleteProject(projectId, true);
      const stillPresent = res.projects.some((p) => p.projectId === projectId);
      if (stillPresent) {
        throw new Error('后端返回后该项目仍在列表中，已拒绝移除选中状态');
      }

      const nextValid = res.projects.filter((p) => !p.broken);
      const neighbor =
        pickNeighborSummary(prevProjects, projectId, nextValid) ??
        pickNeighborSummary(prevProjects, projectId, res.projects);

      clearUiPersistTimer();
      if (isOpenTarget) {
        (commandBridge as unknown as { resetProjectHistory?: (() => void) | null }).resetProjectHistory?.();
        set({
          ...EMPTY_OPEN_PROJECT_PATCH,
          projects: res.projects,
          selectedProjectId: neighbor?.projectId ?? null,
          settings: { ...get().settings, lastProjectId: neighbor?.projectId ?? null },
        });
        if (neighbor && !neighbor.broken) {
          await get().openProject(neighbor.projectId);
        } else {
          audioEngine.configureBase({
            separatedReady: false,
            tracks: [],
            bgUrl: null,
            voiceUrl: null,
            rangeStart: 0,
            rangeEnd: 0,
          });
        }
      } else {
        const prevSel = get().selectedProjectId;
        const nextSel =
          prevSel === projectId || !prevSel || !res.projects.some((p) => p.projectId === prevSel)
            ? (neighbor?.projectId ?? null)
            : prevSel;
        set({ projects: res.projects, selectedProjectId: nextSel });
      }

      void api.logEvent(
        'INFO',
        `delete_project 前端状态同步完成 project=${projectId} wasOpen=${isOpenTarget} remain=${res.projects.length} nextSel=${get().selectedProjectId ?? '-'}`,
      );
      get().pushToast(
        'info',
        `已删除「${target.displayName}」（项目文件夹已移入 Windows 系统回收站，可还原）`,
      );
      return true;
    } catch (err) {
      if (isOpenTarget) {
        set({
          videoUrl: oldVideoUrl,
          currentTime: savedTime,
          pendingSeekSec: savedTime,
          playing: false,
        });
        get().configureEngineTracks();
      }
      get().pushToast('error', `删除项目失败：${errorText(err)}`);
      void api.logEvent('ERROR', `删除项目失败 project=${projectId} err=${errorText(err)}`);
      return false;
    } finally {
      projectOpInFlight -= 1;
    }
  },

  importVideo: async (srcPath) => {
    set({ busy: '正在导入视频并读取媒体信息…' });
    projectOpInFlight += 1;
    try {
      const path = srcPath ?? (await api.pickVideoFile());
      if (!path) {
        return;
      }
      const project = await api.importVideo(path);
      await get().refreshProjects();
      await get().openProject(project.projectId);
      get().pushToast('info', `已创建项目 ${project.displayName}`);
      const isMkv = project.source.video.relPath.toLowerCase().endsWith('.mkv') ||
        (project.source.video.container ?? '').toLowerCase() === 'mkv';
      if (isMkv && typeof window !== 'undefined') {
        window.dispatchEvent(new CustomEvent('es:mkv-imported', {
          detail: {
            projectId: project.projectId,
            isMkv: true,
            hasActiveTrack: Boolean(project.activeSubtitleTrackId),
          },
        }));
      }
    } catch (err) {
      get().pushToast('error', `导入失败：${errorText(err)}`);
      void api.logEvent('ERROR', `导入失败：${errorText(err)}`);
    } finally {
      projectOpInFlight -= 1;
      set({ busy: null });
    }
  },

  openProject: async (projectId) => {
    projectOpInFlight += 1;
    // 先保存旧项目播放位置，再彻底复位多轨引擎与撤销历史，防止跨项目串音与撤销到上一项目快照
    get().persistProjectUi(true);
    useMediaCompatStore.getState().resetForProjectSwitch();
    audioEngine.resetToFull();
    (commandBridge as unknown as { resetProjectHistory?: (() => void) | null }).resetProjectHistory?.();
    try {
      const project = await api.loadProject(projectId);
      const absolute = await api.resolveProjectVideo(projectId);
      const url = convertFileSrc(absolute);
      const validClipIds = new Set(project.clips.map((c) => c.clipId));
      const validRecIds = new Set(
        project.clips.flatMap((c) => c.recordings.filter((r) => !r.deletedAt).map((r) => r.recordingId)),
      );
      set({
        project,
        selectedProjectId: projectId,
        videoUrl: url,
        playing: false,
        currentTime: project.ui.lastPlayheadSec ?? 0,
        duration: project.source.video.durationSec,
        selectedTrackId:
          project.ui.selectedTrackId &&
          project.tracks.some((t) => t.trackId === project.ui.selectedTrackId && !t.deletedAt)
            ? project.ui.selectedTrackId
            : null,
        // 每次打开项目默认进入「全视频播放模式」，绝不因已分离而劫持为试听区间播放
        playMode: 'full',
        activeClipId: null,
        auditionKind: null,
        pendingSeekSec: null,
        voiceSource:
          project.ui.activeVoice &&
          (project.ui.activeVoice === 'original' || validRecIds.has(project.ui.activeVoice))
            ? project.ui.activeVoice
            : 'original',
        selectedClipId:
          project.ui.selectedClipId && validClipIds.has(project.ui.selectedClipId)
            ? project.ui.selectedClipId
            : project.clips[0]?.clipId ?? null,
        recordingUrls: {},
      });
      get().configureEngineTracks();
      await get().preloadRecordingUrls(project);
      await get().refreshAudioSources();
      void useMediaCompatStore.getState().startForProject(projectId);
      void api.logEvent(
        'INFO',
        `open_project ${projectId} name=${project.displayName} duration=${project.source.video.durationSec.toFixed(2)} playMode=full`,
      );
    } catch (err) {
      // 若因资源管理器外部删除导致打开失败，立即刷新资料库列表，不残留不存在的条目
      await get().refreshProjects().catch(() => undefined);
      get().pushToast('error', `打开项目失败：${errorText(err)}`);
      void api.logEvent('ERROR', `打开项目失败：${errorText(err)}`);
    } finally {
      projectOpInFlight -= 1;
    }
  },

  renameProject: async (projectId, newName) => {
    projectOpInFlight += 1;
    try {
      return await get().renameProjectInner(projectId, newName);
    } finally {
      projectOpInFlight -= 1;
    }
  },

  renameProjectInner: async (projectId, newName) => {
    const isCurrentOpen = get().project?.projectId === projectId && Boolean(get().videoUrl);
    if (!isCurrentOpen) {
      try {
        const summary = await api.renameProject(projectId, newName);
        await get().refreshProjects();
        get().pushToast('info', `已重命名为 ${summary.displayName}（内部素材关联未变）`);
        return true;
      } catch (err) {
        get().pushToast('error', `重命名失败：${errorText(err)}`);
        return false;
      }
    }

    // 重命名当前打开项目：Windows 下打开中的 MP4 文件句柄会阻止父目录重命名或令旧绝对路径失效。
    // 先释放 <video> 与多轨引擎引用并卸载 <video> 元素，再改文件夹名，最后从新绝对路径重载并恢复原播放位置与模式。
    if (
      document.getElementById('es-countdown-overlay') ||
      document.getElementById('es-recording-indicator')
    ) {
      get().pushToast('error', '麦克风录音或倒计时进行中，请先结束录音再重命名项目文件夹');
      return false;
    }
    const cur = get();
    const video = getVideo();
    const savedTime = video && Number.isFinite(video.currentTime) ? mediaTimeToProject(video.currentTime) : cur.currentTime;
    const wasPlaying = video ? !video.paused : cur.playing;
    const prevMode = cur.playMode;
    const prevClipId = cur.activeClipId;
    const prevVoice = cur.voiceSource;
    const oldUrl = cur.videoUrl;

    audioEngine.pauseManual();
    audioEngine.resetToFull();
    set({ videoUrl: '', playing: false });
    // 等待 React 卸载 <video> 元素并让 WebView2 媒体管线释放文件句柄
    await new Promise((r) => window.setTimeout(r, 350));

    try {
      const summary = await api.renameProject(projectId, newName);
      await get().refreshProjects();
      const fresh = await api.loadProject(projectId);
      const absolute = await api.resolveProjectVideo(projectId);
      const nextUrl = convertFileSrc(absolute);
      set({
        project: fresh,
        videoUrl: nextUrl,
        playing: false,
        currentTime: savedTime,
        pendingSeekSec: savedTime,
        duration: fresh.source.video.durationSec,
        selectedTrackId: fresh.ui.selectedTrackId ?? null,
        selectedClipId:
          prevMode === 'clip' && prevClipId
            ? prevClipId
            : (fresh.ui.selectedClipId ?? get().selectedClipId),
        playMode: 'full',
        activeClipId: null,
        auditionKind: null,
        recordingUrls: {},
      });
      get().configureEngineTracks();
      await get().preloadRecordingUrls(fresh);
      await get().refreshAudioSources();
      if (prevMode === 'clip' && prevClipId && fresh.clips.some((c) => c.clipId === prevClipId)) {
        get().enterClipFollow(prevClipId, prevVoice, false);
      }
      if (wasPlaying) {
        window.setTimeout(() => {
          const v = getVideo();
          if (v && v.paused) void togglePlay();
        }, 650);
      }
      void api.logEvent(
        'INFO',
        `rename_project 当前打开项目重命名完成 folder=${summary.folderName} 恢复原播放位置=${savedTime.toFixed(2)}`,
      );
      get().pushToast('info', `已重命名为 ${summary.displayName}，内部素材关联与播放位置均已保留`);
      return true;
    } catch (err) {
      // 失败时恢复原视频路径与播放位置，保证打开的项目不受影响
      set({
        videoUrl: oldUrl,
        currentTime: savedTime,
        pendingSeekSec: savedTime,
        playing: false,
      });
      get().configureEngineTracks();
      if (wasPlaying) {
        window.setTimeout(() => {
          const v = getVideo();
          if (v && v.paused) void togglePlay();
        }, 650);
      }
      get().pushToast('error', `重命名失败（已恢复原视频播放）：${errorText(err)}`);
      return false;
    }
  },

  revealProject: async (projectId) => {
    try {
      await api.revealProject(projectId);
    } catch (err) {
      get().pushToast('error', `打开文件夹失败：${errorText(err)}`);
    }
  },

  reloadProject: async () => {
    const current = get().project;
    if (!current) return;
    try {
      const project = await api.loadProject(current.projectId);
      get().applyServerProjectPreservingPlayback(project);
    } catch (err) {
      void api.logEvent('ERROR', `重新读取项目失败：${errorText(err)}`);
    }
  },

  seekTo: (seconds) => {
    seekTo(seconds);
    set({ currentTime: seconds });
  },

  updateLayout: (patch, persist = false) => {
    const next = normalizeLayout({ ...get().layout, ...patch });
    set({ layout: next });
    if (persist) {
      void api.saveLayout(next).catch((err) => {
        void api.logEvent('ERROR', `保存布局失败：${errorText(err)}`);
      });
    }
  },

  resetLayout: () => {
    set({ layout: DEFAULT_LAYOUT });
    void api.saveLayout(DEFAULT_LAYOUT).catch(() => undefined);
  },

  setAppearance: async (patch) => {
    const appearance = { ...get().appearance, ...patch };
    const settings: Settings = { ...get().settings, appearance };
    set({ appearance, settings });
    applyAppearance(appearance);

    const themeId = resolveThemeId(appearance, systemPrefersDark());
    const theme =
      appearance.customTheme && appearance.customTheme.themeId === themeId
        ? appearance.customTheme
        : findTheme(themeId);
    if (theme && (patch.customTheme !== undefined || patch.themeId !== undefined)) {
      const suggestion = layoutSuggestion(theme);
      if (suggestion && layoutDiffers(suggestion, get().layout)) {
        set({
          pendingLayout: {
            themeId: theme.themeId,
            themeName: theme.name,
            suggestion,
          },
        });
      }
    }

    try {
      await api.saveSettings(settings);
    } catch (err) {
      get().pushToast('error', `保存外观设置失败：${errorText(err)}`);
    }
  },

  applyPendingLayout: () => {
    const pending = get().pendingLayout;
    if (!pending) return;
    get().updateLayout(pending.suggestion, true);
    set({ pendingLayout: null });
    void api.logEvent('INFO', `已应用主题布局建议 ${pending.themeId}`);
  },

  dismissPendingLayout: () => set({ pendingLayout: null }),

  setPlaying: (playing) => set({ playing }),
  setFullscreenState: (value) => set({ fullscreen: value }),
  setCurrentTime: (seconds) => set({ currentTime: seconds }),
  setDuration: (seconds) => set({ duration: seconds }),

  selectTrack: (trackId) => {
    set({ selectedTrackId: trackId });
    get().persistProjectUi(true);
  },

  setSettingsOpen: (open) => set({ settingsOpen: open }),
  openThemeStudio: () => set({ themeStudioOpen: true, settingsOpen: false }),
  closeThemeStudio: () => set({ themeStudioOpen: false }),
  reapplyCommittedAppearance: () => applyAppearance(get().appearance),
  setLeftTab: (tab) => set({ leftTab: tab }),
  applyLibraryRootSwitch: async (libraryRoot, projects) => {
    projectOpInFlight += 1;
    try {
      const prevId = get().project?.projectId ?? null;
      clearUiPersistTimer();
      audioEngine.resetToFull();
      const settings = { ...get().settings, libraryRoot };
      set({
        libraryRoot,
        projects,
        settings,
        leftTab: 'library',
        selectedProjectId: null,
        selectedTrackId: null,
        selectedClipId: null,
        auditionKind: null,
      });
      if (prevId && projects.some((pr) => pr.projectId === prevId && !pr.broken)) {
        await get().openProject(prevId);
      } else {
        (commandBridge as unknown as { resetProjectHistory?: (() => void) | null }).resetProjectHistory?.();
      useMediaCompatStore.getState().resetForProjectSwitch();
        set({
          ...EMPTY_OPEN_PROJECT_PATCH,
        });
        audioEngine.configureBase({
          separatedReady: false,
          tracks: [],
          bgUrl: null,
          voiceUrl: null,
          rangeStart: 0,
          rangeEnd: 0,
        });
        const first = projects.find((pr) => !pr.broken);
        if (first) {
          await get().openProject(first.projectId);
        } else {
          set({ selectedProjectId: projects[0]?.projectId ?? null });
        }
      }
      void api.logEvent('INFO', `资料库上下文已切换 library=${libraryRoot} projects=${projects.length}`);
    } finally {
      projectOpInFlight -= 1;
    }
  },
  openClipList: () => {
    const nextLayout = normalizeLayout({ ...get().layout, leftCollapsed: false });
    set({ leftTab: 'clips', layout: nextLayout });
    void api.saveLayout(nextLayout).catch(() => undefined);
  },
  setSearchQuery: (query) => set({ searchQuery: query }),

  pushToast: (kind, text) => {
    const id = toastSeq++;
    set({ toasts: [...get().toasts, { id, kind, text }] });
    window.setTimeout(() => get().dismissToast(id), 5000);
  },

  dismissToast: (id) => set({ toasts: get().toasts.filter((t) => t.id !== id) }),

  persistProjectUi: (immediate = false) => {
    const { project, currentTime, selectedTrackId, selectedClipId } = get();
    if (!project) return;
    const send = () => {
      void api
        .saveProjectUi(project.projectId, currentTime, selectedTrackId, selectedClipId)
        .catch((err) => void api.logEvent('ERROR', `保存播放位置失败：${errorText(err)}`));
    };
    if (uiTimer !== null) {
      window.clearTimeout(uiTimer);
      uiTimer = null;
    }
    if (immediate) {
      send();
    } else {
      uiTimer = window.setTimeout(() => {
        uiTimer = null;
        send();
      }, 800);
    }
  },
}));
