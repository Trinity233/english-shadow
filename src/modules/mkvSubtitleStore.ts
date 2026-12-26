/**
 * MKV 内嵌字幕 / 图像原始素材 / 同名外挂字幕弹窗状态（Zustand）。
 * 与右侧字幕面板的文本预览弹窗通过 CustomEvent 解耦：
 * - 'es:open-subtitle-preview'：请求 SubtitlePanel 打开既有「新增/替换 + 安全修正」确认弹窗；
 * - 'es:reload-subtitle-panel-doc'：通知 SubtitlePanel 丢弃本地旧 pending 并重新拉取激活轨 doc。
 */

import { create } from 'zustand';
import { api, errorText } from '../api';
import type {
  ImportSubtitlePreview,
  MkvImageExtractSummary,
  MkvImportOptions,
  MkvImportSummary,
  MkvSubtitleScanResult,
} from '../types';
import { useAppStore } from '../store';
import { defaultSelectedTextStreamIndices, isTextImportable } from './mkvSubtitleModel';

export function dispatchOpenSubtitlePreview(projectId: string, preview: ImportSubtitlePreview): void {
  window.dispatchEvent(new CustomEvent('es:open-subtitle-preview', { detail: { projectId, preview } }));
}

export function dispatchReloadSubtitlePanelDoc(projectId: string, activeTrackId: string | null): void {
  window.dispatchEvent(
    new CustomEvent('es:reload-subtitle-panel-doc', { detail: { projectId, activeTrackId } }),
  );
}

export interface MkvSubtitleState {
  isOpen: boolean;
  projectId: string | null;
  loading: boolean;
  busy: boolean;
  scan: MkvSubtitleScanResult | null;
  error: string | null;
  notice: string | null;
  selectedStreamIndices: number[];
  selectedExternalPaths: string[];
  autoActivate: boolean;
  externalDirDraft: string;
  lastImportSummary: MkvImportSummary | null;
  lastExtractSummary: MkvImageExtractSummary | null;

  openModal: (projectId: string, autoActivateDefault?: boolean) => void;
  autoPromptAfterImport: (projectId: string, hasActiveTrack: boolean) => Promise<void>;
  refresh: (externalDir?: string | null, resetSelection?: boolean) => Promise<void>;
  closeModal: () => void;
  setAutoActivate: (value: boolean) => void;
  toggleStreamSelected: (streamIndex: number) => void;
  setSelectedStreams: (indices: number[]) => void;
  toggleExternalSelected: (path: string) => void;
  setExternalDir: (dir: string) => Promise<void>;
  setFeedback: (patch: { notice?: string | null; error?: string | null }) => void;

  importSelectedText: () => Promise<void>;
  importSelectedExternal: () => Promise<void>;
  importOneEmbedded: (streamIndex: number) => Promise<void>;
  importOneExternal: (path: string) => Promise<void>;
  previewEmbedded: (streamIndex: number) => Promise<void>;
  previewExternal: (path: string) => Promise<void>;
  extractImages: (streamIndices: number[]) => Promise<void>;
}

let refreshSeq = 0;

function summarizeImport(s: MkvImportSummary): string {
  return `新增 ${s.importedCount} 条轨道，跳过 ${s.skippedCount} 条已导入，失败 ${s.failedCount} 条`;
}

export const useMkvSubtitleStore = create<MkvSubtitleState>((set, get) => {
  const isCurrentProject = (pid: string) =>
    get().projectId === pid && useAppStore.getState().project?.projectId === pid;

  const runImport = async (
    options: MkvImportOptions,
    extraNote: string,
    removeImportedStreamIndices: number[],
  ): Promise<void> => {
    const pid = get().projectId;
    if (!pid || get().busy) return;
    set({ busy: true, error: null, notice: null });
    try {
      const summary = await api.importMkvTracks(pid, {
        autoActivate: get().autoActivate,
        allowDuplicates: false,
        ...options,
      });
      if (!isCurrentProject(pid)) return;
      useAppStore.getState().applySubtitleMetaUpdate(summary.project);
      dispatchReloadSubtitlePanelDoc(pid, summary.project.activeSubtitleTrackId ?? null);
      const notice = `导入结果：${summarizeImport(summary)}${extraNote}`;
      set({
        lastImportSummary: summary,
        notice: summary.importedCount === 0 && summary.failedCount === 0
          ? `未新增轨道：跳过 ${summary.skippedCount} 条已导入${extraNote}`
          : notice,
      });
      if (summary.failedCount > 0) {
        useAppStore.getState().pushToast('error', summary.results.find((r) => !r.ok)?.message || summarizeImport(summary));
      } else {
        useAppStore.getState().pushToast('info', `MKV 字幕导入完成：${summarizeImport(summary)}`);
      }
      await get().refresh(undefined, false);
      if (removeImportedStreamIndices.length > 0) {
        const importedKeys = new Set(
          summary.results.filter((r) => r.ok && r.kind === 'embedded').map((r) => Number(r.key)),
        );
        set((s) => ({
          selectedStreamIndices: s.selectedStreamIndices.filter(
            (i) => !(importedKeys.has(i) || (summary.results.length === 0 && summary.importedCount > 0 && removeImportedStreamIndices.includes(i))),
          ),
        }));
      }
    } catch (err) {
      const msg = errorText(err);
      if (get().projectId === pid) set({ error: `MKV 字幕导入失败：${msg}` });
      useAppStore.getState().pushToast('error', `MKV 字幕导入失败：${msg}`);
    } finally {
      set({ busy: false });
    }
  };

  return {
    isOpen: false,
    projectId: null,
    loading: false,
    busy: false,
    scan: null,
    error: null,
    notice: null,
    selectedStreamIndices: [],
    selectedExternalPaths: [],
    autoActivate: true,
    externalDirDraft: '',
    lastImportSummary: null,
    lastExtractSummary: null,

    openModal: (projectId, autoActivateDefault) => {
      const proj = useAppStore.getState().project;
      const hasActive = Boolean(proj && proj.projectId === projectId && proj.activeSubtitleTrackId);
      const autoActivate = autoActivateDefault ?? !hasActive;
      refreshSeq += 1;
      set({
        isOpen: true,
        projectId,
        loading: true,
        busy: false,
        scan: null,
        error: null,
        notice: null,
        selectedStreamIndices: [],
        selectedExternalPaths: [],
        autoActivate,
        externalDirDraft: '',
        lastImportSummary: null,
        lastExtractSummary: null,
      });
      void get().refresh(undefined, true);
    },

    autoPromptAfterImport: async (projectId, hasActiveTrack) => {
      try {
        const scan = await api.scanMkvSubtitles(projectId);
        if (useAppStore.getState().project?.projectId !== projectId) return;
        if (scan.subtitleStreams.length > 0 || scan.externalSubtitles.length > 0) {
          refreshSeq += 1;
          set({
            isOpen: true,
            projectId,
            scan,
            loading: false,
            busy: false,
            error: null,
            notice: null,
            selectedStreamIndices: defaultSelectedTextStreamIndices(scan),
            selectedExternalPaths: [],
            autoActivate: !hasActiveTrack,
            externalDirDraft: scan.externalDir ?? '',
            lastImportSummary: null,
            lastExtractSummary: null,
          });
        } else if (!get().isOpen) {
          set({ isOpen: false });
        }
      } catch (err) {
        void api.logEvent('WARN', `MKV 导入后自动扫描字幕失败（静默不弹窗）：${errorText(err).slice(0, 200)}`).catch(() => undefined);
      }
    },

    refresh: async (externalDir, resetSelection = false) => {
      const pid = get().projectId;
      if (!pid) return;
      const seq = ++refreshSeq;
      set({ loading: true, error: null });
      try {
        const scan = await api.scanMkvSubtitles(pid, externalDir ?? null);
        if (seq !== refreshSeq || get().projectId !== pid) return;
        const validStreamIndices = new Set(
          scan.subtitleStreams.map((s) => s.streamIndex).filter((i): i is number => i != null),
        );
        const validPaths = new Set(scan.externalSubtitles.map((c) => c.path));
        set((s) => ({
          scan,
          loading: false,
          externalDirDraft: scan.externalDir ?? '',
          selectedStreamIndices: resetSelection
            ? defaultSelectedTextStreamIndices(scan)
            : s.selectedStreamIndices.filter((i) => validStreamIndices.has(i)),
          selectedExternalPaths: resetSelection
            ? []
            : s.selectedExternalPaths.filter((p) => validPaths.has(p)),
        }));
      } catch (err) {
        if (seq !== refreshSeq || get().projectId !== pid) return;
        set({ loading: false, error: `扫描字幕失败：${errorText(err)}` });
      }
    },

    closeModal: () => {
      // 仅关闭窗口，绝不关闭 libmpv sid：用户开启原生图像字幕后关弹窗即可直接观看。
      set({ isOpen: false });
    },

    setAutoActivate: (value) => set({ autoActivate: value }),

    toggleStreamSelected: (streamIndex) =>
      set((s) => ({
        selectedStreamIndices: s.selectedStreamIndices.includes(streamIndex)
          ? s.selectedStreamIndices.filter((i) => i !== streamIndex)
          : [...s.selectedStreamIndices, streamIndex],
      })),

    setSelectedStreams: (indices) => set({ selectedStreamIndices: Array.from(new Set(indices)) }),

    toggleExternalSelected: (path) =>
      set((s) => ({
        selectedExternalPaths: s.selectedExternalPaths.includes(path)
          ? s.selectedExternalPaths.filter((p) => p !== path)
          : [...s.selectedExternalPaths, path],
      })),

    setExternalDir: async (dir) => {
      set({ externalDirDraft: dir });
      await get().refresh(dir.trim() || null, true);
    },

    setFeedback: (patch) => set(patch),

    importSelectedText: async () => {
      const { scan, selectedStreamIndices } = get();
      if (!scan) return;
      const chosen = scan.subtitleStreams.filter(
        (s) => s.streamIndex != null && selectedStreamIndices.includes(s.streamIndex),
      );
      const textIndices = chosen.filter(isTextImportable).map((s) => s.streamIndex as number);
      const imageCount = chosen.filter((s) => s.subtitleKind === 'image').length;
      const extraNote = imageCount > 0 ? `；另有 ${imageCount} 条已勾选图像轨未按文本导入（可点「提取所选图像原始素材」）` : '';
      if (textIndices.length === 0) {
        set({
          notice: null,
          error: `所选轨道中没有可导入的文本字幕（已勾选图像轨 ${imageCount} 条，图像轨请使用提取原始素材或播放器原生显示）`,
        });
        return;
      }
      await runImport(
        { streamIndices: textIndices, externalPaths: [] },
        extraNote,
        textIndices,
      );
    },

    importSelectedExternal: async () => {
      const paths = get().selectedExternalPaths;
      if (paths.length === 0) {
        set({ error: '请先勾选至少一个同名外挂字幕文件', notice: null });
        return;
      }
      await runImport({ streamIndices: [], externalPaths: paths }, '', []);
      set({ selectedExternalPaths: [] });
    },

    importOneEmbedded: async (streamIndex) => {
      await runImport({ streamIndices: [streamIndex], externalPaths: [] }, '', [streamIndex]);
    },

    importOneExternal: async (path) => {
      await runImport({ streamIndices: [], externalPaths: [path] }, '', []);
    },

    previewEmbedded: async (streamIndex) => {
      const pid = get().projectId;
      if (!pid || get().busy) return;
      set({ busy: true, error: null });
      try {
        const preview = await api.inspectMkvTextSubtitle(pid, streamIndex);
        if (!isCurrentProject(pid)) return;
        set({ isOpen: false });
        dispatchOpenSubtitlePreview(pid, preview);
      } catch (err) {
        const msg = `预览内嵌字幕失败：${errorText(err)}`;
        set({ error: msg });
        useAppStore.getState().pushToast('error', msg);
      } finally {
        set({ busy: false });
      }
    },

    previewExternal: async (path) => {
      const pid = get().projectId;
      if (!pid || get().busy) return;
      set({ busy: true, error: null });
      try {
        const preview = await api.inspectSubtitleFile(pid, path);
        if (!isCurrentProject(pid)) return;
        set({ isOpen: false });
        dispatchOpenSubtitlePreview(pid, preview);
      } catch (err) {
        const msg = `预览外挂字幕失败：${errorText(err)}`;
        set({ error: msg });
        useAppStore.getState().pushToast('error', msg);
      } finally {
        set({ busy: false });
      }
    },

    extractImages: async (streamIndices) => {
      const pid = get().projectId;
      const clean = Array.from(new Set(streamIndices.filter((i) => Number.isFinite(i))));
      if (!pid || clean.length === 0 || get().busy) return;
      set({ busy: true, error: null });
      try {
        const summary = await api.extractMkvImageAssets(pid, clean);
        if (!isCurrentProject(pid)) return;
        const okCount = summary.results.filter((r) => r.ok).length;
        const failCount = summary.results.filter((r) => !r.ok).length;
        const sampleDir = summary.assets[0]?.primaryRelPath
          ? summary.assets[0].primaryRelPath.split('/').slice(0, 3).join('/') + '/'
          : 'subtitles/extracted/si_.../';
        const notice = `图像原始素材提取完成：成功 ${okCount} 条，失败 ${failCount} 条。文件保存在项目 ${sampleDir}（${summary.assets.map((a) => a.assetRelPaths.join('、')).filter(Boolean)[0] || '详见列表'}）；图像字幕未作为文本导入。`;
        set({ lastExtractSummary: summary, notice });
        if (failCount > 0) {
          useAppStore.getState().pushToast('error', summary.results.find((r) => !r.ok)?.message || summary.message);
        } else {
          useAppStore.getState().pushToast('info', `已提取 ${okCount} 条图像字幕原始素材到 ${sampleDir}，未写入右侧文本轨`);
        }
        await get().refresh(undefined, false);
      } catch (err) {
        const msg = `提取图像原始素材失败：${errorText(err)}`;
        if (get().projectId === pid) set({ error: msg });
        useAppStore.getState().pushToast('error', msg);
      } finally {
        set({ busy: false });
      }
    },
  };
});
