/**
 * 分离任务与分离模型状态（zustand 独立 store，S 键与界面按钮共用同一组 action）。
 */

import { create } from 'zustand';
import { api, errorText, onSeparationModel, onSeparationProgress } from '../api';
import { useAppStore } from '../store';
import { useTaskStore } from './taskStore';
import { listen } from '@tauri-apps/api/event';
import type { BackgroundTaskInfo } from '../types';
import type { ProjectData } from '../types';
import {
  validateSepRange,
  type SeparationModelStatus,
  type SeparationProgress,
} from './separationModel';

interface SeparationUiStore {
  rangeStart: number;
  rangeEnd: number;
  /** 每次区间被程序性提交（含数值不变的重复提交）都递增，供输入框草稿强制同步 */
  rangeRev: number;
  running: boolean;
  cancelling: boolean;
  taskId: string | null;
  extracting: boolean;
  modelBusy: boolean;
  modelStatus: SeparationModelStatus | null;
  modelMessage: string | null;
  modelPercent: number | null;
  progress: SeparationProgress | null;
  longConfirmed: boolean;

  initRange: (projectId: string | null, duration: number, defaultStart: number, sepStart?: number | null, sepEnd?: number | null) => void;
  setRange: (start: number, end: number, duration: number, opts?: { keepDraft?: boolean }) => boolean;
  setPresetSpan: (seconds: number, duration: number) => void;
  refreshModelStatus: () => Promise<void>;
  downloadModel: () => Promise<boolean>;
  importModel: () => Promise<void>;
  extractAudio: () => Promise<boolean>;
  start: (opts?: { allowLong?: boolean }) => Promise<boolean>;
  cancel: () => Promise<void>;
  subscribeEvents: () => Promise<() => void>;
}

let currentRangeProjectId: string | null = null;
let globalEventsSubscribed = false;

function applyProjectToMain(project: ProjectData | null): void {
  if (!project) return;
  const main = useAppStore.getState();
  main.setProjectFromServer(project);
  void main.refreshProjects();
}

export const useSeparationStore = create<SeparationUiStore>((set, get) => ({
  rangeStart: 0,
  rangeEnd: 30,
  rangeRev: 0,
  running: false,
  cancelling: false,
  taskId: null,
  extracting: false,
  modelBusy: false,
  modelStatus: null,
  modelMessage: null,
  modelPercent: null,
  progress: null,
  longConfirmed: false,

  initRange: (projectId, duration, defaultStart, sepStart, sepEnd) => {
    if (currentRangeProjectId === projectId) return;
    currentRangeProjectId = projectId;
    const anchor = sepStart != null ? sepStart : defaultStart;
    const end = sepEnd != null ? sepEnd : Math.min(duration, anchor + 30);
    set((prev) => ({
      rangeStart: Math.max(0, anchor),
      rangeEnd: Math.max(anchor + 1, end),
      rangeRev: prev.rangeRev + 1,
      longConfirmed: false,
      progress: null,
      modelMessage: null,
    }));
  },

  setRange: (start, end, duration, opts) => {
    const check = validateSepRange(start, end, duration);
    if (!check.ok) {
      if (!opts?.keepDraft) {
        useAppStore.getState().pushToast('error', check.message ?? '分离区间无效');
      }
      return false;
    }
    if (opts?.keepDraft) {
      // 打字过程中合法值实时生效（高亮区间与 S 立即可用），但不改写正在编辑的光标文本
      set({ rangeStart: check.start, rangeEnd: check.end, longConfirmed: false });
      return true;
    }
    set((prev) => ({
      rangeStart: check.start,
      rangeEnd: check.end,
      rangeRev: prev.rangeRev + 1,
      longConfirmed: false,
    }));
    void api.logEvent('INFO', `separate range set start=${check.start} end=${check.end} dur=${check.duration}`);
    return true;
  },

  setPresetSpan: (seconds, duration) => {
    const { rangeStart } = get();
    const start = Math.min(Math.max(0, rangeStart), Math.max(0, duration - 1));
    const end = Math.min(duration, start + seconds);
    set((prev) => ({
      rangeStart: Math.round(start * 100) / 100,
      rangeEnd: Math.round(end * 100) / 100,
      rangeRev: prev.rangeRev + 1,
      longConfirmed: false,
    }));
  },

  refreshModelStatus: async () => {
    try {
      const st = await api.separationModelStatus();
      set({ modelStatus: st });
    } catch (err) {
      void api.logEvent('WARN', `查询分离模型状态失败：${errorText(err)}`);
    }
  },

  downloadModel: async () => {
    if (get().modelBusy) return false;
    set({ modelBusy: true, modelPercent: 0, modelMessage: '准备下载分离模型…' });
    void api.logEvent('INFO', '开始下载 BandIt v2 分离模型（CC BY-SA 4.0，77 MB）');
    try {
      const st = await api.downloadSeparationModel();
      set({ modelStatus: st, modelPercent: 100 });
      useAppStore.getState().pushToast('info', '分离模型下载完成（SHA-256 校验通过）');
      void api.logEvent('INFO', '分离模型下载完成（界面）');
      return true;
    } catch (err) {
      const msg = errorText(err);
      if (msg.startsWith('CANCELLED:')) {
        useAppStore.getState().pushToast('info', '模型下载已取消');
      } else {
        useAppStore.getState().pushToast('error', `模型下载失败：${msg}`);
      }
      return false;
    } finally {
      set({ modelBusy: false, modelPercent: null, modelMessage: null });
      void get().refreshModelStatus();
    }
  },

  importModel: async () => {
    if (get().modelBusy) return;
    set({ modelBusy: true, modelMessage: '正在校验所选模型文件 SHA-256…' });
    try {
      const st = await api.importSeparationModel();
      if (st) {
        set({ modelStatus: st });
        useAppStore.getState().pushToast('info', '本地分离模型导入成功（SHA-256 校验通过）');
      }
    } catch (err) {
      useAppStore.getState().pushToast('error', `导入失败：${errorText(err)}`);
    } finally {
      set({ modelBusy: false, modelMessage: null });
    }
  },

  extractAudio: async () => {
    const project = useAppStore.getState().project;
    if (!project || get().extracting || get().running) return false;
    set({ extracting: true });
    try {
      const updated = await api.extractOriginalAudio(project.projectId);
      applyProjectToMain(updated);
      await useAppStore.getState().refreshAudioSources();
      useAppStore.getState().pushToast('info', '已提取 48kHz 原始混合音频，波形已就绪');
      void api.logEvent('INFO', `original_mix 提取完成（界面） project=${project.projectId}`);
      return true;
    } catch (err) {
      useAppStore.getState().pushToast('error', `原始音频提取失败：${errorText(err)}`);
      return false;
    } finally {
      set({ extracting: false });
    }
  },

  start: async (opts) => {
    const main = useAppStore.getState();
    const project = main.project;
    if (!project) {
      main.pushToast('info', '请先导入并打开一个视频项目');
      return false;
    }
    if (get().running) {
      main.pushToast('info', '分离任务正在进行中，请等待完成或点击取消');
      return false;
    }

    let st = get().modelStatus;
    if (!st) {
      await get().refreshModelStatus();
      st = get().modelStatus;
    }
    if (!st?.downloaded) {
      main.pushToast('error', '分离模型尚未下载：请先点击「下载模型」（约 77 MB，CC BY-SA 4.0）');
      void api.logEvent('WARN', 'separate 被阻止：分离模型未就绪');
      return false;
    }

    const duration = main.duration || project.source.video.durationSec;
    const check = validateSepRange(get().rangeStart, get().rangeEnd, duration);
    if (!check.ok) {
      main.pushToast('error', check.message ?? '分离区间无效');
      return false;
    }
    const allowLong = Boolean(opts?.allowLong) || get().longConfirmed;
    if (check.needLongConfirm && !allowLong) {
      main.pushToast('info', `区间超过 300 秒（当前 ${Math.round(check.duration)} 秒），请确认后再执行长时间分离`);
      return false;
    }

    const prefs = main.settings.audioSeparation ?? { provider: 'auto' as const, hopSec: 4 };
    void useTaskStore.getState().subscribe();
    set({ running: true, cancelling: false, taskId: null, progress: null, modelMessage: '正在准备分离任务…' });
    void api.logEvent(
      'INFO',
      `separate 请求 project=${project.projectId} start=${check.start} end=${check.end} provider=${prefs.provider} hop=${prefs.hopSec}`,
    );

    try {
      const matchedClip = project.clips.find(
        (c) => Math.abs(c.startSec - check.start) < 0.05 && Math.abs(c.endSec - check.end) < 0.05,
      );
      const updated = await api.startSeparation(project.projectId, {
        startSec: check.start,
        endSec: check.end,
        provider: prefs.provider,
        hopSec: prefs.hopSec,
        allowLong,
        clipId: matchedClip?.clipId ?? null,
      });
      applyProjectToMain(updated);
      await useAppStore.getState().refreshAudioSources();
      // 保持全视频播放模式不被分离劫持：分离完成不自动跳回分离区间、不改变原声播放策略。
      // 用户需要试听时点击人声音轨或「片段跟读」按钮即可。
      main.pushToast(
        'info',
        `分离完成（${updated.separation.provider === 'DmlExecutionProvider' ? 'DirectML' : updated.separation.provider || '本地'}）。已生成独立人声/背景轨，点击音轨可进入片段跟读`,
      );
      void api.logEvent('INFO', `separate 完成（界面） project=${project.projectId} provider=${updated.separation.provider}`);
      return true;
    } catch (err) {
      const msg = errorText(err);
      if (msg.startsWith('CANCELLED:')) {
        useAppStore.getState().pushToast('info', '已取消本次分离，原有素材与此前版本已保留');
      } else {
        useAppStore.getState().pushToast('error', `分离失败：${msg}`);
      }
      void api.logEvent('WARN', `separate 未成功 project=${project.projectId} msg=${msg.slice(0, 200)}`);
      await main.reloadProject();
      return false;
    } finally {
      set({ running: false, cancelling: false, taskId: null, progress: null, modelMessage: null });
      await get().refreshModelStatus();
    }
  },

  cancel: async () => {
    if (get().cancelling) return; // 幂等防重复
    const pid = useAppStore.getState().project?.projectId ?? null;
    const taskId = get().taskId ?? useTaskStore.getState().activeOfKind('separate', pid)?.taskId ?? null;
    // 立即反馈“正在取消”，并仅取消本分离任务（绝不调用无 taskId 的全局取消而误伤字幕识别）
    set({ cancelling: true, modelMessage: '正在取消分离任务…' });
    try {
      if (taskId) {
        await useTaskStore.getState().cancelTask(taskId);
      } else {
        await api.cancelAiTask(null, Date.now());
      }
      useAppStore.getState().pushToast('info', '正在取消音源分离任务…');
      void api.logEvent('INFO', `separate 取消请求（界面按钮） taskId=${taskId ?? ''}`);
    } catch (err) {
      useAppStore.getState().pushToast('error', `取消失败：${errorText(err)}`);
    }
  },

  subscribeEvents: async () => {
    if (globalEventsSubscribed) return () => undefined;
    globalEventsSubscribed = true;
    let un1: (() => void) | null = null;
    let un2: (() => void) | null = null;
    let un3Cleanup: (() => void) | null = null;

    void useTaskStore.getState().subscribe();
    const unTask = await listen<BackgroundTaskInfo>('task://state', (ev) => {
      const p = ev.payload;
      if (!p || p.kind !== 'separate') return;
      if (p.status === 'running' || p.status === 'queued' || p.status === 'cancelling') {
        if (get().running) {
          set({
            taskId: p.taskId,
            cancelling: p.status === 'cancelling' || get().cancelling,
            ...(p.stage === 'ffmpeg_audio_extract' && p.status !== 'cancelling' ? { modelMessage: '正在提取原始混合音频…' } : {}),
            ...(p.status === 'cancelling' ? { modelMessage: '正在取消分离任务…' } : {}),
          });
        }
      }
    }).catch(() => () => undefined);
    un3Cleanup = unTask;

    un1 = await onSeparationProgress((payload) => {
      const task = String(payload.task ?? '');
      if (task && task !== 'separate') return;
      if (payload.taskId && !get().cancelling) {
        set({ taskId: String(payload.taskId) });
      }
      const etaRaw = payload.etaSec;
      set({
        progress: {
          phase: String(payload.phase ?? 'separating'),
          processedSec: Number(payload.processedSec ?? 0),
          totalSec: Number(payload.totalSec ?? 0),
          rangeStartSec: payload.rangeStartSec == null ? undefined : Number(payload.rangeStartSec),
          rangeEndSec: payload.rangeEndSec == null ? undefined : Number(payload.rangeEndSec),
          percent: Number(payload.percent ?? 0),
          etaSec: etaRaw == null ? null : Number(etaRaw),
          provider: payload.provider == null ? undefined : String(payload.provider),
        },
      });
    });

    un2 = await onSeparationModel((payload) => {
      const phase = String(payload.phase ?? '');
      const message = String(payload.message ?? '');
      const pct = payload.percent == null ? null : Number(payload.percent);
      set({ modelMessage: message, modelPercent: pct });
      if (phase === 'loading') {
        // 首次加载原生会话约 26s：保持进度条处于准备阶段并明确告知用户原因
        set((prev) => ({
          progress:
            prev.running && prev.progress === null
              ? { phase: 'loading-model', processedSec: 0, totalSec: prev.rangeEnd - prev.rangeStart, percent: 0, etaSec: null }
              : prev.progress,
        }));
      }
    });

    return () => {
      globalEventsSubscribed = false;
      un1?.();
      un2?.();
      un3Cleanup?.();
    };
  },
}));
