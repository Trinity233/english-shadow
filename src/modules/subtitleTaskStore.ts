/**
 * 全局字幕识别任务 store（接入统一后台任务生命周期 task://state）。
 *
 * - 任务状态（runningProjectId / runningTaskId / cancelling / progress）放在全局 store 而非组件局部 state，
 *   面板卸载或切换 projectId 不会重置任务状态，也不会让 `cancelling` 卡在其他项目上。
 * - 取消按钮点击后立即进入 `cancelling` 状态（按钮禁用显示“正在取消…”），通过 `cancel_task(taskId)` 精确取消本任务，
 *   绝不调用无 taskId 的全局取消从而误伤并行分离任务。
 * - 识别完成时仅递增 `completedVersionByProject[projectId]`，SubtitlePanel 仅在「自己显示的 projectId」
 *   版本号变化时重新读取字幕文件；绝不把 A 项目的识别结果直接写到正在显示 B 项目的面板里。
 */

import { create } from 'zustand';
import { listen } from '@tauri-apps/api/event';
import { api, errorText, onModelEvent, onSubtitleProgress } from '../api';
import { useAppStore } from '../store';
import { useTaskStore } from './taskStore';
import type { BackgroundTaskInfo } from '../types';
import type { SubtitleProgress } from './subtitleModel';

interface SubtitleTaskStore {
  runningProjectId: string | null;
  runningProjectName: string | null;
  runningTaskId: string | null;
  cancelling: boolean;
  progress: SubtitleProgress | null;
  modelMessage: string | null;
  selectedModel: string;
  modelsLoaded: boolean;
  completedVersionByProject: Record<string, number>;

  subscribeEvents: () => void;
  syncFromBackend: () => Promise<void>;
  start: (projectId: string, projectName: string, model?: string, priorBackupPath?: string | null) => Promise<boolean>;
  cancel: () => Promise<void>;
}

let eventsBound = false;

const STAGE_TO_PHASE: Record<string, string> = {
  queued: 'preparing',
  audio_extract: 'audio_extract',
  model_load: 'loading-model',
  model_download: 'downloading',
  preprocess: 'preprocess',
  transcribe: 'transcribing',
  subtitle_write: 'saving',
  done: 'done',
};

export const useSubtitleTaskStore = create<SubtitleTaskStore>((set, get) => ({
  runningProjectId: null,
  runningProjectName: null,
  runningTaskId: null,
  cancelling: false,
  progress: null,
  modelMessage: null,
  selectedModel: 'small',
  modelsLoaded: false,
  completedVersionByProject: {},

  subscribeEvents: () => {
    void useTaskStore.getState().subscribe();
    if (eventsBound) return;
    eventsBound = true;

    void listen<BackgroundTaskInfo>('task://state', (ev) => {
      const p = ev.payload;
      if (!p || p.kind !== 'transcribe') return;
      const st = get();
      if (p.status === 'queued' || p.status === 'running' || p.status === 'cancelling') {
        if (st.runningProjectId && st.runningProjectId !== p.projectId) return;
        const projName =
          st.runningProjectName ??
          useAppStore.getState().projects.find((x) => x.projectId === p.projectId)?.displayName ??
          p.projectId;
        set((prev) => ({
          runningProjectId: p.projectId,
          runningProjectName: projName,
          runningTaskId: p.taskId,
          cancelling: p.status === 'cancelling' || prev.cancelling,
          progress: {
            phase: STAGE_TO_PHASE[p.stage] ?? p.stage ?? 'transcribing',
            processedSec: Number(p.processedSec ?? 0),
            totalSec: Number(p.totalSec ?? 0),
            percent: Number(p.percent ?? prev.progress?.percent ?? 0),
            etaSec: p.etaSec ?? prev.progress?.etaSec ?? null,
            cueCount: prev.progress?.cueCount ?? null,
          },
          ...(p.status === 'cancelling' ? { modelMessage: '正在取消识别任务…' } : {}),
        }));
      }
    }).catch(() => undefined);

    void onSubtitleProgress((payload) => {
      // 与统一 task://state 保持一致：进度数值已由 task://state 驱动；这里只补充 cueCount 等附加字段
      const pid = payload.projectId != null ? String(payload.projectId) : null;
      const currentRunning = get().runningProjectId;
      if (currentRunning && pid && pid !== currentRunning) return;
      if (!get().runningProjectId) return;
      set((prev) => ({
        progress: {
          phase: prev.cancelling ? prev.progress?.phase ?? 'transcribing' : String(payload.phase ?? 'transcribing'),
          processedSec: Number(payload.processedSec ?? prev.progress?.processedSec ?? 0),
          totalSec: Number(payload.totalSec ?? prev.progress?.totalSec ?? 0),
          percent: Number(payload.percent ?? prev.progress?.percent ?? 0),
          etaSec: payload.etaSec == null ? prev.progress?.etaSec ?? null : Number(payload.etaSec),
          cueCount: payload.cueCount == null ? prev.progress?.cueCount ?? null : Number(payload.cueCount),
        },
      }));
    });

    void onModelEvent((payload) => {
      if (String(payload.kind ?? '') === 'separation') return;
      if (get().cancelling) return;
      const pid = payload.projectId != null ? String(payload.projectId) : null;
      if (get().runningProjectId && pid && pid !== get().runningProjectId) return;
      if (!get().runningProjectId) return;
      set({ modelMessage: String(payload.message ?? '') });
    });

    void get().syncFromBackend();
  },

  syncFromBackend: async () => {
    try {
      const st = await api.subtitleTaskStatus();
      if (st.runningProjectId && st.runningProjectId !== get().runningProjectId) {
        const p = useAppStore.getState().projects.find((x) => x.projectId === st.runningProjectId);
        const activeT = useTaskStore.getState().activeOfKind('transcribe', st.runningProjectId);
        set({
          runningProjectId: st.runningProjectId,
          runningProjectName: p?.displayName ?? st.runningProjectId,
          runningTaskId: activeT?.taskId ?? st.taskId ?? null,
          cancelling: activeT?.status === 'cancelling',
          progress: {
            phase: 'transcribing',
            processedSec: st.processedSec ?? 0,
            totalSec: st.totalSec ?? 0,
            percent: st.percent ?? 0,
            etaSec: st.etaSec ?? null,
            cueCount: null,
          },
        });
      }
    } catch {
      // 忽略查询失败（应用刚启动时 sidecar 未启动属正常）
    }
  },

  start: async (projectId, projectName, model, priorBackupPath) => {
    const store = get();
    if (store.runningProjectId || useTaskStore.getState().activeOfKind('transcribe', projectId)) {
      useAppStore
        .getState()
        .pushToast('info', `已有字幕识别任务正在进行中，请等待完成或先取消`);
      return false;
    }
    // 人声分离与字幕识别位于不同专属子进程，可并行运行且各自独立取消（任务书多任务并行取消场景）。

    set({
      runningProjectId: projectId,
      runningProjectName: projectName,
      runningTaskId: null,
      cancelling: false,
      progress: null,
      modelMessage: '正在准备识别任务…',
    });
    void api.logEvent('INFO', `subtitle_task 开始识别 project=${projectId} model=${model ?? get().selectedModel}`);

    try {
      const asrPrefs = useAppStore.getState().settings.audioTranscribe;
      const langPref = asrPrefs?.language && asrPrefs.language !== 'auto' ? asrPrefs.language : null;
      const result = await api.startTranscribe(projectId, {
        model: model ?? asrPrefs?.model ?? get().selectedModel,
        language: langPref,
        wordTimestamps: true,
        vadFilter: true,
        beamSize: asrPrefs?.beamSize ?? 5,
        device: asrPrefs?.device ?? 'auto',
        computeType: asrPrefs?.computeType || undefined,
        cpuThreads: asrPrefs?.cpuThreads,
        priorBackupPath: priorBackupPath ?? null,
      });
      set((prev) => ({
        completedVersionByProject: {
          ...prev.completedVersionByProject,
          [projectId]: (prev.completedVersionByProject[projectId] ?? 0) + 1,
        },
      }));
      await useAppStore.getState().refreshProjects();
      const current = useAppStore.getState().project;
      if (current && current.projectId === projectId) {
        await useAppStore.getState().reloadProject();
      }
      useAppStore.getState().pushToast('info', `字幕识别完成（${projectName}），共 ${result.cues.length} 条`);
      void api.logEvent('INFO', `subtitle_task 识别完成 project=${projectId} cues=${result.cues.length} model=${result.model}`);
      return true;
    } catch (err) {
      const msg = errorText(err);
      if (msg.includes('cancelled') || msg.includes('取消')) {
        useAppStore.getState().pushToast('info', msg.startsWith('识别已取消') ? msg : `已取消「${projectName}」字幕生成：${msg}`);
      } else {
        useAppStore.getState().pushToast('error', `字幕识别失败（${projectName}）：${msg}`);
      }
      void api.logEvent('WARN', `subtitle_task 未成功 project=${projectId} msg=${msg.slice(0, 240)}`);
      await useAppStore.getState().refreshProjects();
      if (priorBackupPath) {
        await useAppStore.getState().reloadProject();
      }
      return false;
    } finally {
      set({
        runningProjectId: null,
        runningProjectName: null,
        runningTaskId: null,
        cancelling: false,
        progress: null,
        modelMessage: null,
      });
    }
  },

  cancel: async () => {
    if (get().cancelling) return; // 幂等：取消中禁止重复提交
    const projectId = get().runningProjectId;
    const taskId =
      get().runningTaskId ?? useTaskStore.getState().activeOfKind('transcribe', projectId)?.taskId ?? null;

    // 第一步立即同步 UI 反馈（不等待任何后端响应）
    set({ cancelling: true, modelMessage: '正在取消识别任务…' });
    void api.logEvent('INFO', `subtitle_task 取消请求 project=${projectId ?? ''} taskId=${taskId ?? ''}`);

    try {
      if (taskId) {
        await useTaskStore.getState().cancelTask(taskId);
      } else {
        await api.cancelAiTask(null, Date.now());
      }
      useAppStore.getState().pushToast('info', '正在取消字幕识别任务…');
    } catch (err) {
      useAppStore.getState().pushToast('error', `取消失败：${errorText(err)}`);
    }
  },
}));
