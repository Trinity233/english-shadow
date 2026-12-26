import { create } from 'zustand';
import { listen } from '@tauri-apps/api/event';
import { api, errorText } from '../api';
import type { ExportPreviewData, ExportStartOptions, ExportTaskStatus } from '../types';
import { useAppStore } from '../store';
import { defaultClipVoiceMap } from './exportModel';

const IDLE_STATUS: ExportTaskStatus = {
  status: 'idle',
  percent: 0,
  processedSec: 0,
  durationSec: 0,
  etaSec: null,
  outputPath: null,
  message: '',
};

export interface ExportStoreState {
  modalOpen: boolean;
  preview: ExportPreviewData | null;
  status: ExportTaskStatus;
  exportMode: 'full' | 'clip';
  selectedExportClipId: string | null;
  clipVoiceKey: string;
  exportSubtitleFile: boolean;
  burnSubtitles: boolean;
  outputDir: string;
  clipVoiceMap: Record<string, string | null>;
  loadingPreview: boolean;
  previewProjectId: string | null;
  cancelling: boolean;

  openModal: () => void;
  closeModal: () => void;
  setExportMode: (mode: 'full' | 'clip') => void;
  setSelectedExportClipId: (clipId: string) => void;
  setClipVoiceKey: (key: string) => void;
  setExportSubtitleFile: (v: boolean) => void;
  setBurnSubtitles: (v: boolean) => void;
  setOutputDir: (dir: string) => void;
  setClipVoice: (clipId: string, voiceKey: string | null) => void;
  loadPreview: () => Promise<void>;
  startExport: () => Promise<boolean>;
  cancelExport: () => Promise<void>;
  subscribeEvents: () => void;
}

let eventsBound = false;
let lastNotifiedKey = '';

function notifyTerminalStatus(payload: ExportTaskStatus): void {
  if (payload.status !== 'done' && payload.status !== 'error' && payload.status !== 'cancelled') return;
  const key = `${payload.taskId ?? 'task'}:${payload.status}:${payload.outputPath ?? ''}`;
  if (key === lastNotifiedKey) return;
  lastNotifiedKey = key;
  const pushToast = useAppStore.getState().pushToast;
  if (payload.status === 'done') {
    pushToast('info', `视频导出完成：${payload.outputPath ?? payload.message}`);
  } else if (payload.status === 'error') {
    pushToast('error', payload.message || '视频导出失败');
  } else {
    pushToast('info', payload.message || '已取消导出');
  }
}

export const useExportStore = create<ExportStoreState>((set, get) => ({
  modalOpen: false,
  preview: null,
  status: { ...IDLE_STATUS },
  exportMode: 'full',
  selectedExportClipId: null,
  clipVoiceKey: 'original',
  exportSubtitleFile: true,
  burnSubtitles: false,
  outputDir: '',
  clipVoiceMap: {},
  loadingPreview: false,
  previewProjectId: null,
  cancelling: false,

  openModal: () => {
    set({ modalOpen: true });
    get().subscribeEvents();
    void get().loadPreview();
  },

  closeModal: () => {
    const running = get().status.status === 'running';
    set({ modalOpen: false });
    if (running) {
      useAppStore.getState().pushToast('info', '导出在后台继续，可按 Ctrl+M 重新打开查看进度');
    }
  },

  setExportMode: (mode) => set({ exportMode: mode }),
  setSelectedExportClipId: (clipId) => {
    const preview = get().preview;
    const clip = preview?.clips.find((c) => c.clipId === clipId);
    // 切换片段时同步带入该片段默认关联录音（无录音则为 original），用户仍可手动改选
    set({ selectedExportClipId: clipId, clipVoiceKey: clip?.defaultRecordingId ?? 'original' });
  },
  setClipVoiceKey: (key) => set({ clipVoiceKey: key || 'original' }),
  setExportSubtitleFile: (v) => set({ exportSubtitleFile: v }),
  setBurnSubtitles: (v) => set({ burnSubtitles: v }),
  setOutputDir: (dir) => set({ outputDir: dir }),

  setClipVoice: (clipId, voiceKey) => {
    const clean = voiceKey && voiceKey.trim() !== '' ? voiceKey : null;
    set({ clipVoiceMap: { ...get().clipVoiceMap, [clipId]: clean } });
  },

  loadPreview: async () => {
    const projectId = useAppStore.getState().project?.projectId;
    if (!projectId) {
      useAppStore.getState().pushToast('info', '请先打开一个项目');
      set({ preview: null, previewProjectId: null, loadingPreview: false });
      return;
    }
    set({ loadingPreview: true });
    try {
      const preview = await api.getExportPreview(projectId);
      if (useAppStore.getState().project?.projectId !== projectId) {
        set({ loadingPreview: false });
        return;
      }
      const sameProject = get().previewProjectId === projectId;
      const keepDir = sameProject && get().outputDir.trim() !== '' ? get().outputDir : preview.defaultDir;
      const curSelectedClip = useAppStore.getState().selectedClipId;
      const preferredClipId =
        (sameProject && get().selectedExportClipId && preview.clips.some((c) => c.clipId === get().selectedExportClipId)
          ? get().selectedExportClipId
          : null) ??
        (curSelectedClip && preview.clips.some((c) => c.clipId === curSelectedClip) ? curSelectedClip : null) ??
        preview.clips[0]?.clipId ??
        null;
      const preferredClip = preview.clips.find((c) => c.clipId === preferredClipId) ?? null;
      set({
        preview,
        previewProjectId: projectId,
        outputDir: keepDir,
        selectedExportClipId: preferredClipId,
        clipVoiceKey:
          sameProject && get().clipVoiceKey !== 'original' && preferredClip?.recordings.some((r) => r.recordingId === get().clipVoiceKey)
            ? get().clipVoiceKey
            : (preferredClip?.defaultRecordingId ?? 'original'),
        clipVoiceMap: defaultClipVoiceMap(preview),
        burnSubtitles: preview.hasSubtitles ? get().burnSubtitles : false,
        loadingPreview: false,
      });
    } catch (err) {
      set({ loadingPreview: false });
      useAppStore.getState().pushToast('error', `读取导出预览失败：${errorText(err)}`);
    }
  },

  startExport: async () => {
    if (get().status.status === 'running') return false;
    const projectId = useAppStore.getState().project?.projectId ?? get().preview?.projectId;
    if (!projectId) {
      useAppStore.getState().pushToast('info', '请先打开一个项目');
      return false;
    }
    const { exportMode, selectedExportClipId, clipVoiceKey, exportSubtitleFile, burnSubtitles, outputDir, clipVoiceMap, preview } = get();
    if (burnSubtitles && preview && !preview.hasSubtitles) {
      const message = '当前项目暂无字幕文件，不能烧录字幕';
      set({ status: { ...get().status, status: 'error', message } });
      useAppStore.getState().pushToast('error', message);
      return false;
    }
    if (exportMode === 'clip' && !selectedExportClipId) {
      const message = '请先选择一个要导出的学习片段（当前项目暂无学习片段）';
      useAppStore.getState().pushToast('error', message);
      return false;
    }
    const options: ExportStartOptions =
      exportMode === 'clip'
        ? {
            exportMode: 'clip',
            clipId: selectedExportClipId,
            voiceKey: clipVoiceKey === 'original' ? null : clipVoiceKey,
            burnSubtitles,
            exportSubtitleFile,
            outputDir: outputDir.trim() || null,
            crf: 20,
            preset: 'veryfast',
          }
        : {
            exportMode: 'full',
            burnSubtitles,
            outputDir: outputDir.trim() || null,
            crf: 20,
            preset: 'veryfast',
            clipVoiceMap,
          };
    try {
      set({ cancelling: false });
      const status = await api.startVideoExport(projectId, options);
      set({ status, cancelling: false });
      return true;
    } catch (err) {
      const message = errorText(err);
      set({
        status: {
          ...IDLE_STATUS,
          projectId,
          durationSec: preview?.durationSec ?? 0,
          status: 'error',
          message,
        },
      });
      useAppStore.getState().pushToast('error', message);
      return false;
    }
  },

  cancelExport: async () => {
    if (get().cancelling) return;
    const st = get().status;
    // 立即显示正在取消（禁止重复点击），后端 kill FFmpeg 并清理 .part
    set({
      cancelling: true,
      status: st.status === 'running' ? { ...st, message: '正在取消导出…' } : st,
    });
    try {
      if (st.taskId) {
        await api.cancelTask(st.taskId, Date.now());
      } else {
        await api.cancelVideoExport();
      }
    } catch (err) {
      set({ cancelling: false });
      useAppStore.getState().pushToast('error', `取消导出失败：${errorText(err)}`);
    }
  },

  subscribeEvents: () => {
    if (eventsBound) return;
    eventsBound = true;
    listen<ExportTaskStatus>('export://progress', (event) => {
      const payload = event.payload;
      if (!payload || typeof payload.status !== 'string') return;
      set({ status: payload, ...(payload.status !== 'running' ? { cancelling: false } : {}) });
      notifyTerminalStatus(payload);
    }).catch(() => {
      eventsBound = false;
    });
    api.getVideoExportStatus()
      .then((status) => {
        if (status && status.status !== 'idle') {
          set({ status });
        }
      })
      .catch(() => {});
  },
}));
