import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  Crosshair,
  FileText,
  Layers,
  Loader2,
  Pencil,
  Plus,
  RefreshCw,
  Save,
  Search,
  SlidersHorizontal,
  Sparkles,
  Trash2,
  Undo2,
  Redo2,
  Upload,
  X,
} from 'lucide-react';
import { useAppStore } from '../store';
import { api, errorText } from '../api';
import {
  DEFAULT_CUE_DURATION,
  buildWordSegments,
  estimateWrappedLineCount,
  findActiveCueIndex,
  findActiveWordIndex,
  findQueryRangesInText,
  hasReliableWordTimestamps,
  insertCueAt,
  normalizeCue,
  removeCue,
  searchCuesDetailed,
  sortCues,
  splitTextByRanges,
  subtitleStats,
  updateCue,
  type AiModelInfo,
  type AiRuntimeStatus,
  buildEstimatedWordsForCue,
  type SubtitleCue,
  type SubtitleDoc,
  type SubtitleWord,
} from '../modules/subtitleModel';
import type {
  CommitSubtitleImportResult,
  ImportSubtitlePreview,
  SubtitleFixOptionsInfo,
  SubtitleFixPreviewInfo,
  SubtitleTrackInfo,
} from '../types';
import { SubtitleHistory } from '../modules/subtitleHistory';
import { useSubtitleTaskStore } from '../modules/subtitleTaskStore';
import { useSeparationStore } from '../modules/separationStore';
import { commandBridge } from '../modules/historyBridge';
import {
  computeRowOffsets,
  findVisibleRowRange,
  subtitleRowHeight,
  SUB_ACTIVE_FONT_PX,
  SUB_BASE_FONT_PX,
} from '../modules/playModeModel';
import { formatTimecode, parseTimecode } from '../utils/format';
import { mpvClient, onMpvState, type MpvStateSnapshot } from '../modules/libmpvClient';
import { useMkvSubtitleStore } from '../modules/mkvSubtitleStore';
import {
  deleteTrackWithUndo,
  triggerTrackDeletionRedo,
  triggerTrackDeletionUndo,
  useTrackDeletionUiStore,
} from '../modules/subtitleTrackHistory';
import '../styles/mkv-subtitles.css';

async function setNativeSubSidByFfIndex(streamIndex: number | null): Promise<string> {
  return mpvClient.setSidByFfIndex(streamIndex);
}

function nativeSubBannerFromSnapshot(snap: MpvStateSnapshot): { sid: string; label: string } | null {
  const sid = snap.sid ?? 'no';
  if (sid === 'no' || sid === 'auto' || sid === '') return null;
  const track = snap.tracks.find((t) => t.kind === 'sub' && String(t.id) === sid);
  if (!track) return { sid, label: `sid ${sid}` };
  const label = [track.title || track.lang || '内嵌轨道', track.codec].filter(Boolean).join(' · ');
  return { sid, label: label || `sid ${sid}` };
}

/** 本轮规范：所有字幕正文统一 20px（激活字幕与普通字幕完全相同字号与行高）。 */
export { SUB_ACTIVE_FONT_PX, SUB_BASE_FONT_PX };

/**
 * 加粗宽度精确补偿（letter-spacing 负补偿二分求解）：
 * 普通词保持完全自然的宽度与字间距；仅当前激活词设 font-weight:700 并附加计算出的负字距，
 * 使加粗后整词前进宽度与原常规宽度误差 <0.02px，既不撑宽普通词间距，也绝不引起换行或行高抖动。
 */
const lsCompCache = new Map<string, number>();
let measureCanvasCtx: (CanvasRenderingContext2D & { letterSpacing?: string }) | null | undefined;

function measureLetterSpacingComp(text: string, fontFamily: string): number {
  const key = `${fontFamily}|${text}`;
  const cached = lsCompCache.get(key);
  if (cached !== undefined) return cached;
  if (measureCanvasCtx === undefined && typeof document !== 'undefined') {
    const c = document.createElement('canvas');
    measureCanvasCtx = c.getContext('2d') as CanvasRenderingContext2D & { letterSpacing?: string };
  }
  const ctx = measureCanvasCtx;
  if (!ctx) return 0;

  ctx.font = `400 20px ${fontFamily}`;
  if (ctx.letterSpacing !== undefined) ctx.letterSpacing = '0px';
  const normalW = ctx.measureText(text).width;
  ctx.font = `700 20px ${fontFamily}`;
  if (ctx.letterSpacing !== undefined) ctx.letterSpacing = '0px';
  const boldW = ctx.measureText(text).width;

  let ls = 0;
  if (boldW > normalW + 0.01) {
    if (ctx.letterSpacing !== undefined) {
      let lo = -3;
      let hi = 0;
      for (let iter = 0; iter < 8; iter += 1) {
        const mid = (lo + hi) / 2;
        ctx.letterSpacing = `${mid}px`;
        const w = ctx.measureText(text).width;
        if (w > normalW) hi = mid; // 当前宽度太宽 -> 需要更负的字距 -> 收窄上界 hi
        else lo = mid; // 当前宽度偏窄 -> 字距需向 0 靠拢 -> 抬高下界 lo
      }
      ls = Math.round(((lo + hi) / 2) * 1000) / 1000;
      ctx.letterSpacing = '0px';
    } else {
      ls = Math.round(((normalW - boldW) / Math.max(1, text.length)) * 1000) / 1000;
    }
  }
  if (lsCompCache.size < 12000) lsCompCache.set(key, ls);
  return ls;
}

/** 高亮搜索命中片段（拼接严格等于原文，<mark> 只改背景色不改字重/字号）。 */
function renderWithSearchMarks(text: string, query: string) {
  const ranges = findQueryRangesInText(text, query);
  if (ranges.length === 0) return text;
  const parts = splitTextByRanges(text, ranges);
  return parts.map((p, i) =>
    p.hit ? (
      <mark key={i} className="es-sub-mark">
        {p.text}
      </mark>
    ) : (
      <span key={i}>{p.text}</span>
    ),
  );
}

interface ImportModalState {
  preview: ImportSubtitlePreview;
  mode: 'add' | 'replace';
  targetTrackId: string | null;
  fixes: SubtitleFixOptionsInfo;
  trackName: string;
  language: string;
  confirmReplaceChecked: boolean;
  fixPreview: SubtitleFixPreviewInfo | null;
  error: string | null;
  busy: boolean;
}

const DEFAULT_IMPORT_FIXES: SubtitleFixOptionsInfo = {
  sortByTime: true,
  swapInverted: true,
  fixNonPositive: true,
  trimOverlap: false,
  dropOutOfBounds: false,
  dropEmpty: false,
  dropDuplicates: false,
};

function arrayBufferToBase64(buf: ArrayBuffer): string {
  const bytes = new Uint8Array(buf);
  const chunk = 0x8000;
  const parts: string[] = [];
  for (let i = 0; i < bytes.length; i += chunk) {
    parts.push(String.fromCharCode(...bytes.subarray(i, i + chunk)));
  }
  return btoa(parts.join(''));
}

export function languageLabelZh(lang?: string | null): string {
  if (!lang) return '未知语言';
  const l = lang.toLowerCase();
  if (l === 'zh' || l.startsWith('zh-cn') || l.startsWith('zh-hans')) return '中文';
  if (l === 'zh-en') return '中英双语';
  if (l === 'en' || l.startsWith('en-')) return '英文';
  return lang;
}

export function subtitleTrackKindLabel(
  t: Pick<SubtitleTrackInfo, 'source' | 'edited' | 'language'> & { origin?: string | null },
): string {
  const lang = t.language ? ` · ${languageLabelZh(t.language)}` : '';
  if (t.source === 'ai') return `${t.edited ? 'AI·已编辑' : 'AI 识别'}${lang}`;
  if (t.origin === 'mkv_embedded') return `${t.edited ? 'MKV内嵌·已编辑' : 'MKV 内嵌'}${lang}`;
  return `${t.edited ? '导入·已编辑' : '外部导入'}${lang}`;
}

export function SubtitlePanel() {
  const project = useAppStore((s) => s.project);
  const currentTime = useAppStore((s) => s.currentTime);
  const seekTo = useAppStore((s) => s.seekTo);
  const pushToast = useAppStore((s) => s.pushToast);
  const noteEditDomain = useAppStore((s) => s.noteEditDomain);
  const applySubtitleMetaUpdate = useAppStore((s) => s.applySubtitleMetaUpdate);

  const task = useSubtitleTaskStore();

  const [doc, setDoc] = useState<SubtitleDoc | null>(null);
  const [loading, setLoading] = useState(false);
  const [dirty, setDirty] = useState(false);
  const [search, setSearch] = useState('');
  const [editingId, setEditingId] = useState<string | null>(null);
  const [timeDrafts, setTimeDrafts] = useState({ start: '', end: '' });
  const [confirmDeleteCueId, setConfirmDeleteCueId] = useState<string | null>(null);
  const [confirmRefreshOpen, setConfirmRefreshOpen] = useState(false);
  const [models, setModels] = useState<AiModelInfo[]>([]);
  const [selectedModel, setSelectedModel] = useState('small');
  const [runtime, setRuntime] = useState<AiRuntimeStatus | null>(null);
  const [, forceRender] = useState(0);

  const history = useRef(new SubtitleHistory());
  const docRef = useRef<SubtitleDoc | null>(null);
  const editBeforeRef = useRef<SubtitleCue[] | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);
  const saveTimer = useRef<number | null>(null);
  const pendingSaveRef = useRef<{ projectId: string; trackId: string | null; doc: SubtitleDoc } | null>(null);
  const deleteConfirmTimer = useRef<number | null>(null);

  const autoFollowRef = useRef(true);
  const [autoFollowUi, setAutoFollowUi] = useState(true);
  const programmaticRef = useRef<{ until: number; targetTop: number }>({ until: 0, targetTop: -1 });
  const rafScrollRef = useRef<number | null>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const [viewportHeight, setViewportHeight] = useState(600);
  const [contentWidth, setContentWidth] = useState(300);
  const [fontFamily, setFontFamily] = useState('sans-serif');

  // ---- 多字幕轨道与外部导入状态 ----
  const tracks = useMemo(() => project?.subtitleTracks ?? [], [project?.subtitleTracks]);
  const activeTrackId = project?.activeSubtitleTrackId ?? null;
  const activeTrack = useMemo(
    () => tracks.find((t) => t.trackId === activeTrackId) ?? tracks[0] ?? null,
    [tracks, activeTrackId],
  );
  const secondaryTrackId = project?.secondarySubtitleTrackId ?? null;
  const activeOffsetMs = activeTrack?.offsetMs ?? 0;
  const offsetSec = activeOffsetMs / 1000;
  const syncTime = currentTime - offsetSec;

  const [showTrackSettings, setShowTrackSettings] = useState(false);
  const [offsetDraft, setOffsetDraft] = useState('0');
  const offsetInputRef = useRef<HTMLInputElement | null>(null);
  const offsetTimerRef = useRef<number | null>(null);
  const [importBusy, setImportBusy] = useState(false);
  const [importError, setImportError] = useState<string | null>(null);
  const [lastImportOk, setLastImportOk] = useState<CommitSubtitleImportResult | null>(null);
  const [importModal, setImportModal] = useState<ImportModalState | null>(null);
  const fixReqSeq = useRef(0);
  const [dragActive, setDragActive] = useState(false);
  const [subMenu, setSubMenu] = useState<{ x: number; y: number } | null>(null);
  const [secondaryDoc, setSecondaryDoc] = useState<SubtitleDoc | null>(null);
  const loadedTrackIdRef = useRef<string | null>(null);
  const estWordsCache = useRef(new Map<string, { sig: string; words: SubtitleWord[] }>());
  const [nativeSubBanner, setNativeSubBanner] = useState<{ sid: string; label: string } | null>(null);
  const [confirmDeleteTrackId, setConfirmDeleteTrackId] = useState<string | null>(null);
  const [trackDeleteBusy, setTrackDeleteBusy] = useState(false);
  const trackDelCanUndo = useTrackDeletionUiStore((s) => s.canUndo);
  const trackDelCanRedo = useTrackDeletionUiStore((s) => s.canRedo);
  const mkvModalOpen = useMkvSubtitleStore((s) => s.isOpen);

  const projectId = project?.projectId ?? null;
  const completedVer = projectId ? task.completedVersionByProject[projectId] ?? 0 : 0;
  const runningProjectId = task.runningProjectId;
  const isCurrentTranscribing = Boolean(projectId && runningProjectId === projectId);

  useEffect(() => {
    docRef.current = doc;
  }, [doc]);

  // ---- 自动保存与 Ctrl+S 立即保存 ----
  const persistDoc = useCallback(
    async (
      pid: string,
      target: SubtitleDoc,
      manual: boolean,
      targetTrackId?: string | null,
    ): Promise<boolean> => {
      try {
        const tid = targetTrackId !== undefined ? targetTrackId : loadedTrackIdRef.current;
        await api.saveSubtitles(pid, target, manual, tid);
        if (projectId === pid && docRef.current === target) {
          setDirty(false);
        }
        if (pendingSaveRef.current?.projectId === pid) {
          pendingSaveRef.current = null;
        }
        if (manual) {
          void api.logEvent('INFO', `subtitle 手动保存完成 project=${pid} cues=${target.cues.length}`);
          pushToast('info', `字幕已保存（${target.cues.length} 条，SRT/VTT 已更新）`);
        }
        return true;
      } catch (err) {
        pushToast('error', `保存字幕失败：${errorText(err)}`);
        return false;
      }
    },
    [projectId, pushToast],
  );

  /** 切换轨道/项目前把未落盘的编辑写回原轨道，防止串写到新激活轨道。 */
  const flushPendingSaveNow = useCallback(async (): Promise<void> => {
    if (saveTimer.current !== null) {
      window.clearTimeout(saveTimer.current);
      saveTimer.current = null;
    }
    const pending = pendingSaveRef.current;
    if (pending) {
      pendingSaveRef.current = null;
      await persistDoc(pending.projectId, pending.doc, false, pending.trackId);
    }
  }, [persistDoc]);

  const scheduleSave = useCallback(
    (next: SubtitleDoc) => {
      if (!projectId) return;
      setDirty(true);
      const pending = { projectId, trackId: loadedTrackIdRef.current, doc: next };
      pendingSaveRef.current = pending;
      if (saveTimer.current !== null) window.clearTimeout(saveTimer.current);
      saveTimer.current = window.setTimeout(() => {
        saveTimer.current = null;
        if (pendingSaveRef.current === pending) {
          void persistDoc(pending.projectId, pending.doc, false, pending.trackId);
        }
      }, 700);
    },
    [projectId, persistDoc],
  );

  const saveNow = useCallback(async (): Promise<boolean> => {
    const pid = projectId;
    const target = docRef.current;
    if (!pid || !target) return false;
    if (saveTimer.current !== null) {
      window.clearTimeout(saveTimer.current);
      saveTimer.current = null;
    }
    return persistDoc(pid, target, true);
  }, [projectId, persistDoc]);

  // ---- 加载字幕（切项目防串写）----
  useEffect(() => {
    let cancelled = false;
    const pending = pendingSaveRef.current;
    if (pending && (pending.projectId !== projectId || pending.trackId !== loadedTrackIdRef.current)) {
      pendingSaveRef.current = null;
      void api.saveSubtitles(pending.projectId, pending.doc, false, pending.trackId).catch(() => undefined);
    }
    if (saveTimer.current !== null) {
      window.clearTimeout(saveTimer.current);
      saveTimer.current = null;
    }

    setEditingId(null);
    editBeforeRef.current = null;
    setConfirmDeleteCueId(null);
    setConfirmRefreshOpen(false);
    setSearch('');
    setDirty(false);
    docRef.current = null;
    autoFollowRef.current = true;
    setAutoFollowUi(true);

    if (!projectId) {
      setDoc(null);
      setLoading(false);
      return;
    }

    setLoading(true);
    void (async () => {
      try {
        const loaded = await api.loadSubtitles(projectId);
        if (cancelled) return;
        const curProj = useAppStore.getState().project;
        loadedTrackIdRef.current =
          curProj && curProj.projectId === projectId ? curProj.activeSubtitleTrackId ?? null : null;
        estWordsCache.current.clear();
        setSecondaryDoc(null);
        docRef.current = loaded;
        setDoc(loaded);
        history.current.reset(loaded?.cues ?? []);
        forceRender((n) => n + 1);
        void api.logEvent(
          'INFO',
          `subtitle_panel 加载 project=${projectId} cues=${loaded?.cues.length ?? 0}`,
        );
      } catch (err) {
        if (!cancelled) pushToast('error', `读取字幕失败：${errorText(err)}`);
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [projectId, completedVer, pushToast]);

  // ---- 原生画面字幕（libmpv sid）状态条：开启图像字幕后关弹窗仍有一键关闭入口 ----
  useEffect(() => {
    setConfirmDeleteTrackId(null);
  }, [projectId, activeTrack?.trackId]);

  useEffect(() => {
    if (!projectId) {
      setNativeSubBanner(null);
      return;
    }
    let disposed = false;
    let unlisten: (() => void) | null = null;
    void onMpvState((snap) => {
      if (!disposed) setNativeSubBanner(nativeSubBannerFromSnapshot(snap));
    })
      .then((fn) => {
        if (disposed) fn();
        else unlisten = fn;
      })
      .catch(() => undefined);
    mpvClient
      .getState()
      .then((snap) => {
        if (!disposed) setNativeSubBanner(nativeSubBannerFromSnapshot(snap));
      })
      .catch(() => undefined);
    return () => {
      disposed = true;
      unlisten?.();
    };
  }, [projectId]);

  // MKV 弹窗关闭时重新同步一次 sid（弹窗期间用户可能已开启原生图像字幕）
  useEffect(() => {
    if (mkvModalOpen || !projectId) return;
    let cancelled = false;
    mpvClient
      .getState()
      .then((snap) => {
        if (!cancelled) setNativeSubBanner(nativeSubBannerFromSnapshot(snap));
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [mkvModalOpen, projectId]);

  // ---- MKV 弹窗转来的预览确认请求 & 轨道导入/删除后的文档重载 ----
  useEffect(() => {
    let cancelled = false;
    const onOpenPreview = (e: Event) => {
      const detail = (e as CustomEvent<{ projectId: string; preview: ImportSubtitlePreview }>).detail;
      if (!detail?.preview || useAppStore.getState().project?.projectId !== detail.projectId) return;
      const preview = detail.preview;
      void (async () => {
        if (pendingSaveRef.current) await flushPendingSaveNow();
        if (cancelled || useAppStore.getState().project?.projectId !== detail.projectId) return;
        let fixPreview: SubtitleFixPreviewInfo | null = null;
        try {
          fixPreview = await api.previewSubtitleFixes(
            preview.previewId,
            DEFAULT_IMPORT_FIXES,
            preview.videoDurationSec,
          );
        } catch {
          fixPreview = null;
        }
        if (cancelled || useAppStore.getState().project?.projectId !== detail.projectId) return;
        const stem =
          preview.fileName.replace(/\.[^.]+$/, '').slice(0, 80) ||
          `MKV内嵌 ${preview.detectedFormat.toUpperCase()}`;
        setImportError(null);
        setImportModal({
          preview,
          mode: 'add',
          targetTrackId: null,
          fixes: { ...DEFAULT_IMPORT_FIXES },
          trackName: stem,
          language: preview.language ?? 'auto',
          confirmReplaceChecked: false,
          fixPreview,
          error: null,
          busy: false,
        });
      })();
    };
    const onReloadDoc = (e: Event) => {
      const detail = (e as CustomEvent<{ projectId: string; activeTrackId?: string | null }>).detail;
      if (!detail?.projectId || detail.projectId !== projectId) return;
      if (saveTimer.current !== null) {
        window.clearTimeout(saveTimer.current);
        saveTimer.current = null;
      }
      pendingSaveRef.current = null;
      void (async () => {
        try {
          const loaded = await api.loadSubtitles(detail.projectId);
          if (cancelled || useAppStore.getState().project?.projectId !== detail.projectId) return;
          const curProj = useAppStore.getState().project;
          loadedTrackIdRef.current =
            detail.activeTrackId ?? curProj?.activeSubtitleTrackId ?? null;
          estWordsCache.current.clear();
          docRef.current = loaded;
          setDoc(loaded);
          setDirty(false);
          history.current.reset(loaded?.cues ?? []);
          setEditingId(null);
          editBeforeRef.current = null;
          setConfirmDeleteCueId(null);
          forceRender((n) => n + 1);
        } catch (err) {
          if (!cancelled) pushToast('error', `刷新字幕轨道内容失败：${errorText(err)}`);
        }
      })();
    };
    window.addEventListener('es:open-subtitle-preview', onOpenPreview);
    window.addEventListener('es:reload-subtitle-panel-doc', onReloadDoc);
    return () => {
      cancelled = true;
      window.removeEventListener('es:open-subtitle-preview', onOpenPreview);
      window.removeEventListener('es:reload-subtitle-panel-doc', onReloadDoc);
    };
  }, [projectId, flushPendingSaveNow, pushToast]);

  // ---- AI 运行时与模型清单 ----
  useEffect(() => {
    task.subscribeEvents();
    void (async () => {
      try {
        const status = await api.aiRuntimeStatus();
        setRuntime(status);
        if (status.available) {
          const list = await api.listAiModels();
          setModels(list);
          const recommended =
            list.find((m) => m.recommended && m.downloaded) ?? list.find((m) => m.downloaded);
          if (recommended) setSelectedModel(recommended.id);
        }
      } catch {
        setRuntime(null);
      }
    })();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // ---- 编辑提交工具 ----
  const commitCues = useCallback(
    (nextCues: SubtitleCue[], label: string, immediateSave: boolean) => {
      const base: SubtitleDoc = docRef.current ?? { cues: [], edited: true };
      history.current.commit(base.cues, nextCues, label);
      const next: SubtitleDoc = { ...base, cues: nextCues, edited: true };
      docRef.current = next;
      setDoc(next);
      noteEditDomain('subtitle');
      forceRender((n) => n + 1);
      if (immediateSave) {
        if (saveTimer.current !== null) {
          window.clearTimeout(saveTimer.current);
          saveTimer.current = null;
        }
        pendingSaveRef.current = null;
        void persistDoc(projectId!, next, false);
      } else {
        scheduleSave(next);
      }
    },
    [noteEditDomain, persistDoc, projectId, scheduleSave],
  );

  const handleUndo = useCallback((): boolean => {
    if (isCurrentTranscribing) {
      pushToast('info', '当前视频正在生成字幕，请先取消识别后再撤销恢复字幕');
      return false;
    }
    const snap = history.current.undo();
    if (!snap) return false;
    const next: SubtitleDoc = { ...(docRef.current ?? { cues: [], edited: true }), cues: snap.cues, edited: true };
    docRef.current = next;
    setDoc(next);
    setEditingId(null);
    noteEditDomain('subtitle');
    forceRender((n) => n + 1);
    void persistDoc(projectId!, next, false);
    void api.logEvent('INFO', `subtitle 撤销 cues=${snap.cues.length}`);
    return true;
  }, [isCurrentTranscribing, noteEditDomain, persistDoc, projectId, pushToast]);

  const handleRedo = useCallback((): boolean => {
    const snap = history.current.redo();
    if (!snap) return false;
    const next: SubtitleDoc = { ...(docRef.current ?? { cues: [], edited: true }), cues: snap.cues, edited: true };
    docRef.current = next;
    setDoc(next);
    setEditingId(null);
    noteEditDomain('subtitle');
    forceRender((n) => n + 1);
    void persistDoc(projectId!, next, false);
    void api.logEvent('INFO', `subtitle 重做 cues=${snap.cues.length}`);
    return true;
  }, [noteEditDomain, persistDoc, projectId]);

  useEffect(() => {
    commandBridge.saveSubtitlesNow = saveNow;
    commandBridge.undoSubtitle = handleUndo;
    commandBridge.redoSubtitle = handleRedo;
    commandBridge.canUndoSubtitle = () => history.current.canUndo();
    commandBridge.canRedoSubtitle = () => history.current.canRedo();
    return () => {
      if (commandBridge.saveSubtitlesNow === saveNow) commandBridge.saveSubtitlesNow = null;
      if (commandBridge.undoSubtitle === handleUndo) commandBridge.undoSubtitle = null;
      if (commandBridge.redoSubtitle === handleRedo) commandBridge.redoSubtitle = null;
      commandBridge.canUndoSubtitle = null;
      commandBridge.canRedoSubtitle = null;
    };
  }, [saveNow, handleUndo, handleRedo]);

  // ---- 刷新（重新识别）二次确认 ----
  const requestRefresh = () => {
    if (!projectId || runningProjectId) return;
    setConfirmRefreshOpen(true);
    void api.logEvent('INFO', `subtitle 刷新请求（等待二次确认） project=${projectId}`);
  };

  const cancelRefreshConfirm = () => {
    setConfirmRefreshOpen(false);
    void api.logEvent('INFO', `subtitle 刷新已取消（用户取消确认框，字幕未改动） project=${projectId}`);
  };

  const confirmRefreshAndRetranscribe = async () => {
    if (!project || !projectId || task.runningProjectId) {
      pushToast('info', '当前已有字幕识别任务进行中，本次未清空字幕。请等待完成或取消后再试');
      setConfirmRefreshOpen(false);
      return;
    }
    const before = docRef.current;
    history.current.commit(before?.cues ?? [], [], '重新识别前清空');
    forceRender((n) => n + 1);
    setConfirmRefreshOpen(false);

    try {
      const backupPath = await api.clearSubtitles(projectId, true);
      docRef.current = before ? { ...before, cues: [] } : { cues: [], edited: true };
      setDoc(docRef.current);
      setDirty(false);
      await useAppStore.getState().refreshProjects();
      pushToast('info', '原字幕已备份。重新识别中；若中途取消或失败将自动恢复原字幕');
      void api.logEvent(
        'INFO',
        `subtitle 刷新已确认并备份 project=${projectId} backup=${backupPath ?? 'none'}`,
      );
      const ok = await task.start(projectId, project.displayName, selectedModel, backupPath);
      if (!ok) {
        // 取消/失败后立即把后端自动恢复的原字幕加载回面板与撤销栈（无需用户手动 Ctrl+Z）
        const restored = await api.loadSubtitles(projectId);
        const rc = restored?.cues ?? [];
        docRef.current = restored ?? { cues: [], edited: true };
        setDoc(docRef.current);
        history.current.reset(rc);
        setDirty(false);
        forceRender((n) => n + 1);
        if (rc.length > 0 && before?.cues.length) {
          pushToast('info', `已恢复原字幕（共 ${rc.length} 条）`);
        }
      }
    } catch (err) {
      pushToast('error', `重新识别准备失败（已尽量保留原字幕）：${errorText(err)}`);
    }
  };

  // ---- 编辑操作 ----
  const enterEdit = useCallback(
    (cue: SubtitleCue) => {
      editBeforeRef.current = (docRef.current?.cues ?? []).map((c) => ({ ...c }));
      setEditingId(cue.id);
      setTimeDrafts({ start: formatTimecode(cue.startSec), end: formatTimecode(cue.endSec) });
      noteEditDomain('subtitle');
    },
    [noteEditDomain],
  );

  const handleTextChange = (cueId: string, text: string) => {
    const cur = docRef.current;
    if (!cur) return;
    const nextCues = updateCue(cur.cues, cueId, { text, words: undefined });
    const next: SubtitleDoc = { ...cur, cues: nextCues, edited: true };
    docRef.current = next;
    setDoc(next);
    setDirty(true);
    noteEditDomain('subtitle');
    scheduleSave(next);
  };

  const finishEdit = useCallback(() => {
    if (!editingId) return;
    const cur = docRef.current;
    const s = parseTimecode(timeDrafts.start);
    const e = parseTimecode(timeDrafts.end);
    let finalCues = cur?.cues ?? [];
    if (s !== null && e !== null && e > s) {
      finalCues = updateCue(finalCues, editingId, { startSec: s, endSec: e });
    }
    finalCues = sortCues(finalCues);

    const before = editBeforeRef.current;
    editBeforeRef.current = null;
    const nextDoc: SubtitleDoc = {
      ...(cur ?? { cues: [], edited: true }),
      cues: finalCues,
      edited: true,
    };
    if (before && JSON.stringify(before) !== JSON.stringify(finalCues)) {
      history.current.commit(before, finalCues, '编辑字幕');
    }
    docRef.current = nextDoc;
    setDoc(nextDoc);
    setEditingId(null);
    setDirty(true);
    scheduleSave(nextDoc);
    forceRender((n) => n + 1);
  }, [editingId, timeDrafts, scheduleSave]);

  const applyTimeInputsNow = () => {
    if (!editingId) return;
    const s = parseTimecode(timeDrafts.start);
    const e = parseTimecode(timeDrafts.end);
    if (s === null || e === null || e <= s) {
      pushToast('error', '字幕起止时间无效：终点必须大于起点');
      setTimeDrafts((prev) => ({ ...prev }));
      return;
    }
    const cur = docRef.current;
    if (!cur) return;
    const norm = normalizeCue({ id: editingId, startSec: s, endSec: e, text: '' });
    commitCues(updateCue(cur.cues, editingId, { startSec: norm.startSec, endSec: norm.endSec }), '调整时间', true);
    setTimeDrafts({ start: formatTimecode(norm.startSec), end: formatTimecode(norm.endSec) });
  };

  const handleAdd = (originalIndex: number) => {
    const cur = docRef.current;
    if (!cur) return;
    const { cues: nextCues, created } = insertCueAt(cur.cues, originalIndex + 1);
    commitCues(nextCues, '新增字幕', true);
    editBeforeRef.current = null;
    setEditingId(created.id);
    setTimeDrafts({ start: formatTimecode(created.startSec), end: formatTimecode(created.endSec) });
  };

  const handleDeleteClick = (cueId: string) => {
    setConfirmDeleteCueId(cueId);
    if (deleteConfirmTimer.current !== null) window.clearTimeout(deleteConfirmTimer.current);
    deleteConfirmTimer.current = window.setTimeout(() => {
      setConfirmDeleteCueId((cur) => (cur === cueId ? null : cur));
    }, 10000);
    void api.logEvent('INFO', `subtitle 删除字幕请求（等待二次确认） cueId=${cueId}`);
  };

  const cancelDeleteCue = () => {
    const id = confirmDeleteCueId;
    setConfirmDeleteCueId(null);
    if (deleteConfirmTimer.current !== null) window.clearTimeout(deleteConfirmTimer.current);
    void api.logEvent('INFO', `subtitle 删除字幕已取消（未删除） cueId=${id}`);
  };

  const confirmDeleteCue = (cueId: string) => {
    const cur = docRef.current;
    if (!cur) return;
    if (editingId === cueId) setEditingId(null);
    commitCues(removeCue(cur.cues, cueId), '删除字幕', true);
    setConfirmDeleteCueId(null);
    if (deleteConfirmTimer.current !== null) window.clearTimeout(deleteConfirmTimer.current);
    void api.logEvent('INFO', `subtitle 删除字幕已确认 cueId=${cueId}（可通过撤销恢复）`);
  };

  // ---- 全量搜索与虚拟列表数据 ----
  const cues = useMemo(() => doc?.cues ?? [], [doc]);
  const activeIndex = useMemo(() => findActiveCueIndex(cues, syncTime), [cues, syncTime]);
  const searchTrimmed = search.trim();
  const searchHits = useMemo(() => searchCuesDetailed(cues, searchTrimmed), [cues, searchTrimmed]);
  const stats = useMemo(() => subtitleStats(doc), [doc]);

  // 展示序列：搜索时只列匹配结果（立即可见），清空后恢复全部字幕
  const displayItems = useMemo(() => {
    if (searchTrimmed) {
      return searchHits.map((h) => ({ cue: cues[h.index], originalIndex: h.index }));
    }
    return cues.map((cue, originalIndex) => ({ cue, originalIndex }));
  }, [cues, searchHits, searchTrimmed]);

  // 尺寸与字体测量（只在面板宽度或字体变化时重算，绝不在 activeIndex 变化时重算行高！）
  useEffect(() => {
    const el = listRef.current;
    if (!el) return;
    const update = () => {
      setViewportHeight(el.clientHeight || 600);
      setContentWidth(Math.max(140, el.clientWidth - 34));
      const ff = getComputedStyle(el).fontFamily || 'sans-serif';
      setFontFamily(ff);
    };
    update();
    const observer = new ResizeObserver(update);
    observer.observe(el);
    return () => observer.disconnect();
  }, [projectId, Boolean(doc && doc.cues.length > 0)]); // eslint-disable-line react-hooks/exhaustive-deps

  const normalMeasure = useCallback(
    (s: string) => {
      if (!measureCanvasCtx && typeof document !== 'undefined') {
        measureCanvasCtx = document.createElement('canvas').getContext('2d');
      }
      if (!measureCanvasCtx) return s.length * 10;
      measureCanvasCtx.font = `400 20px ${fontFamily}`;
      return measureCanvasCtx.measureText(s).width;
    },
    [fontFamily],
  );

  const lineCounts = useMemo(
    () =>
      cues.map((c) =>
        // 使用 90% 可用宽度做预估（偏保守多算行数），确保绝不因低估行数而截断正文
        estimateWrappedLineCount(c.text, Math.max(120, contentWidth * 0.9), normalMeasure),
      ),
    [cues, contentWidth, normalMeasure],
  );

  // 实测高度兜底：只向上补偿内容超出预估行盒的情况（多行 \n、词宽差异等），保证 1 次同步收敛不循环
  const measuredRowHeightsRef = useRef<Record<string, number>>({});
  const [measuredRowHeights, setMeasuredRowHeights] = useState<Record<string, number>>({});
  useEffect(() => {
    measuredRowHeightsRef.current = {};
    setMeasuredRowHeights({});
  }, [projectId]);

  // 行高只依赖文本行数、实测补偿与编辑状态，与激活状态无关 -> 激活切换不引起行高/offset 跳动
  const rowHeights = useMemo(
    () =>
      displayItems.map(({ cue, originalIndex }) => {
        const estimated = subtitleRowHeight({
          isEditing: editingId === cue.id,
          lineCount: lineCounts[originalIndex] ?? 1,
        });
        return Math.max(estimated, measuredRowHeights[cue.id] ?? 0);
      }),
    [displayItems, editingId, lineCounts, measuredRowHeights],
  );
  const rowLayout = useMemo(
    () => computeRowOffsets(displayItems.length, (i) => rowHeights[i]),
    [displayItems.length, rowHeights],
  );

  // 浏览器绘制前同步检查已挂载行的真实溢出：仅当 scrollHeight > clientHeight（内容确实超出当前行盒）时，
  // 按超出像素做一次性增量补偿并加 2px 余量；装下后 scrollHeight 回落至等于 clientHeight，条件立即失效，严格 1 次收敛不循环。
  useLayoutEffect(() => {
    const root = listRef.current;
    if (!root) return;
    const pending: Record<string, number> = {};
    let changed = false;
    const nodes = root.querySelectorAll<HTMLElement>('.es-sub-item[data-cue-id]');
    nodes.forEach((el) => {
      const id = el.getAttribute('data-cue-id');
      if (!id) return;
      const overflowPx = el.scrollHeight - el.clientHeight;
      if (overflowPx > 0.5) {
        const allocated = Math.ceil(el.getBoundingClientRect().height);
        const nextAlloc = allocated + overflowPx + 2;
        if (nextAlloc > (measuredRowHeightsRef.current[id] ?? 0)) {
          pending[id] = nextAlloc;
          changed = true;
        }
      }
    });
    if (changed) {
      measuredRowHeightsRef.current = { ...measuredRowHeightsRef.current, ...pending };
      setMeasuredRowHeights(measuredRowHeightsRef.current);
    }
  });

  // 当前播放字幕在展示列表中的位置
  const activeCueId = activeIndex >= 0 ? cues[activeIndex]?.id : null;
  const displayActiveIdx = useMemo(
    () => (activeCueId ? displayItems.findIndex((d) => d.cue.id === activeCueId) : -1),
    [displayItems, activeCueId],
  );

  // 用 ref 持有最新布局，滚动 effect 只依赖 displayActiveIdx（避免任何布局微调触发自动滚动）
  const layoutRef = useRef({ offsets: rowLayout.offsets, heights: rowHeights, displayItems });
  useEffect(() => {
    layoutRef.current = { offsets: rowLayout.offsets, heights: rowHeights, displayItems };
  }, [rowLayout.offsets, rowHeights, displayItems]);

  const scrollToRowSmooth = useCallback((idx: number, center: boolean) => {
    const el = listRef.current;
    const { offsets, heights } = layoutRef.current;
    if (!el || idx < 0 || idx >= offsets.length) return;
    const top = offsets[idx];
    const h = heights[idx];
    const target = center
      ? Math.max(0, top - el.clientHeight / 2 + h / 2)
      : Math.max(0, top - el.clientHeight * 0.3);
    programmaticRef.current = { until: performance.now() + 750, targetTop: target };
    el.scrollTo({ top: target, behavior: 'smooth' });
  }, []);

  // 搜索条件变化时立即滚到匹配结果顶部展示结果（不沿用全量列表的数万像素滚动位置），搜索期间不自动拉走列表
  useEffect(() => {
    programmaticRef.current = { until: 0, targetTop: -1 };
    const el = listRef.current;
    if (el) el.scrollTo({ top: 0, behavior: 'auto' });
    setScrollTop(0);
  }, [searchTrimmed]);

  // 播放中当前字幕切换时：仅当自动跟随开启且不在舒适可视区内才平滑滚动（已在舒适区绝不重复滚动；搜索浏览时不打断）
  useEffect(() => {
    if (searchTrimmed || !autoFollowRef.current || displayActiveIdx < 0 || editingId !== null) return;
    const el = listRef.current;
    if (!el) return;
    const { offsets, heights } = layoutRef.current;
    if (displayActiveIdx >= offsets.length) return;
    const top = offsets[displayActiveIdx];
    const h = heights[displayActiveIdx];
    const bottom = top + h;
    const margin = Math.min(90, Math.max(32, el.clientHeight * 0.2));
    const inComfortZone = top >= el.scrollTop + margin && bottom <= el.scrollTop + el.clientHeight - margin;
    if (inComfortZone) return;
    scrollToRowSmooth(displayActiveIdx, true);
  }, [displayActiveIdx, editingId, searchTrimmed, scrollToRowSmooth]);

  // 手动滚轮/触摸滚动立即暂停自动跟随并终止正在进行的平滑动画，避免自动与手动抢滚动条
  const interruptAutoScrollForUser = useCallback(() => {
    const el = listRef.current;
    if (!el) return;
    const wasAutoScrolling = performance.now() < programmaticRef.current.until;
    programmaticRef.current = { until: 0, targetTop: -1 };
    if (autoFollowRef.current || wasAutoScrolling) {
      autoFollowRef.current = false;
      setAutoFollowUi(false);
    }
    if (wasAutoScrolling) {
      // 取消浏览器当前正在播放的 smooth scroll 动画，立即停在用户当前位置
      el.scrollTo({ top: el.scrollTop, behavior: 'auto' });
    }
  }, []);

  const onListScroll = useCallback(() => {
    const el = listRef.current;
    if (!el) return;
    if (rafScrollRef.current === null) {
      rafScrollRef.current = requestAnimationFrame(() => {
        rafScrollRef.current = null;
        const node = listRef.current;
        if (node) setScrollTop(node.scrollTop);
      });
    }
    // 程序平滑滚动结束之后若仍继续发生非程序滚动（如用户拖动滚动条），按手动滚动处理
    if (performance.now() > programmaticRef.current.until && programmaticRef.current.targetTop !== -1) {
      programmaticRef.current = { until: 0, targetTop: -1 };
    }
  }, []);

  const onListPointerDown = (e: React.PointerEvent<HTMLDivElement>) => {
    const rect = e.currentTarget.getBoundingClientRect();
    if (e.clientX >= rect.right - 22) {
      // 用户点击原生滚动条区域 -> 视为手动滚动
      programmaticRef.current = { until: 0, targetTop: -1 };
      autoFollowRef.current = false;
      setAutoFollowUi(false);
    }
  };

  const handleCueSeek = (cue: SubtitleCue, displayIdx: number) => {
    const target = Math.max(0, cue.startSec + offsetSec);
    seekTo(target);
    autoFollowRef.current = true;
    setAutoFollowUi(true);
    scrollToRowSmooth(displayIdx, true);
    void api.logEvent(
      'INFO',
      `subtitle 点击字幕定位 cueId=${cue.id} seekTo=${target.toFixed(3)} rawStart=${cue.startSec.toFixed(3)} offsetMs=${activeOffsetMs} searchActive=${searchTrimmed.length > 0}`,
    );
  };

  // 当暂停在两条字幕之间间隙（activeIndex=-1）时，取时间上最接近当前播放位置的字幕作为锚点
  const anchorCueId = useMemo(() => {
    if (activeCueId) return activeCueId;
    if (cues.length === 0) return null;
    let best = cues[0];
    for (const c of cues) {
      if (c.startSec <= syncTime) best = c;
      else break;
    }
    return best.id;
  }, [activeCueId, cues, syncTime]);

  const scrollToActiveNow = useCallback(() => {
    autoFollowRef.current = true;
    setAutoFollowUi(true);
    let targetIdx = displayActiveIdx;
    if (targetIdx < 0 && anchorCueId) {
      targetIdx = layoutRef.current.displayItems.findIndex((d) => d.cue.id === anchorCueId);
    }
    if (targetIdx >= 0) scrollToRowSmooth(targetIdx, true);
  }, [displayActiveIdx, anchorCueId, scrollToRowSmooth]);

  // ---- 字幕轨道切换、时间校准与外部导入 ----
  useEffect(() => {
    if (offsetInputRef.current && document.activeElement === offsetInputRef.current) return;
    setOffsetDraft(String(activeOffsetMs));
  }, [activeTrack?.trackId, activeOffsetMs]);

  useEffect(() => {
    let cancelled = false;
    if (!projectId || !secondaryTrackId) {
      setSecondaryDoc(null);
      return;
    }
    void api
      .loadSubtitleTrackDoc(projectId, secondaryTrackId)
      .then((d) => {
        if (!cancelled) setSecondaryDoc(d);
      })
      .catch(() => {
        if (!cancelled) setSecondaryDoc(null);
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, secondaryTrackId]);

  useEffect(() => {
    if (!subMenu) return;
    const close = () => setSubMenu(null);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setSubMenu(null);
    };
    window.addEventListener('click', close);
    window.addEventListener('contextmenu', close);
    window.addEventListener('blur', close);
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('click', close);
      window.removeEventListener('contextmenu', close);
      window.removeEventListener('blur', close);
      window.removeEventListener('keydown', onKey);
    };
  }, [subMenu]);

  const getEstimatedWords = useCallback((cue: SubtitleCue): SubtitleWord[] => {
    const sig = `${cue.startSec.toFixed(3)}|${cue.endSec.toFixed(3)}|${cue.text}`;
    const hit = estWordsCache.current.get(cue.id);
    if (hit && hit.sig === sig) return hit.words;
    const words = buildEstimatedWordsForCue(cue.text, cue.startSec, cue.endSec);
    if (estWordsCache.current.size > 6000) estWordsCache.current.clear();
    estWordsCache.current.set(cue.id, { sig, words });
    return words;
  }, []);

  const handleSwitchTrack = useCallback(
    async (nextTrackId: string): Promise<void> => {
      const pid = useAppStore.getState().project?.projectId ?? null;
      if (!pid || !nextTrackId || nextTrackId === loadedTrackIdRef.current) return;
      const beforeTime = currentTime;
      await flushPendingSaveNow();
      try {
        const res = await api.switchSubtitleTrack(pid, nextTrackId);
        if (useAppStore.getState().project?.projectId !== pid) return;
        loadedTrackIdRef.current = nextTrackId;
        estWordsCache.current.clear();
        docRef.current = res.doc;
        setDoc(res.doc);
        setDirty(false);
        setEditingId(null);
        history.current.reset(res.doc.cues ?? []);
        autoFollowRef.current = true;
        setAutoFollowUi(true);
        applySubtitleMetaUpdate(res.project);
        forceRender((n) => n + 1);
        pushToast('info', `已切换字幕轨道（播放位置保持不变）：${res.doc.cues.length} 条`);
        void api.logEvent(
          'INFO',
          `subtitle_track 前端切换完成 project=${pid} track=${nextTrackId} timeBefore=${beforeTime.toFixed(3)} timeAfter=${useAppStore.getState().currentTime.toFixed(3)}`,
        );
      } catch (err) {
        pushToast('error', `切换字幕轨道失败：${errorText(err)}`);
      }
    },
    [applySubtitleMetaUpdate, currentTime, flushPendingSaveNow, pushToast],
  );

  const applyOffsetValue = useCallback(
    async (ms: number) => {
      const pid = useAppStore.getState().project?.projectId ?? null;
      const tid = activeTrack?.trackId;
      if (!pid || !tid) return;
      const clean = Math.max(-3600000, Math.min(3600000, Math.round(ms)));
      setOffsetDraft(String(clean));
      try {
        const nextProject = await api.updateSubtitleTrackOptions(pid, tid, { offsetMs: clean });
        applySubtitleMetaUpdate(nextProject);
      } catch (err) {
        pushToast('error', `保存时间偏移失败：${errorText(err)}`);
      }
    },
    [activeTrack?.trackId, applySubtitleMetaUpdate, pushToast],
  );

  const onOffsetInputChange = (raw: string) => {
    setOffsetDraft(raw);
    if (offsetTimerRef.current !== null) window.clearTimeout(offsetTimerRef.current);
    if (raw.trim() === '' || raw.trim() === '-') return;
    const n = Number(raw);
    if (!Number.isFinite(n)) return;
    offsetTimerRef.current = window.setTimeout(() => {
      offsetTimerRef.current = null;
      void applyOffsetValue(n);
    }, 280);
  };

  const updateTrackLanguage = async (lang: string) => {
    const pid = project?.projectId;
    const tid = activeTrack?.trackId;
    if (!pid || !tid) return;
    try {
      const nextProject = await api.updateSubtitleTrackOptions(pid, tid, { language: lang === 'auto' ? 'auto' : lang });
      applySubtitleMetaUpdate(nextProject);
    } catch (err) {
      pushToast('error', `更新轨道语言失败：${errorText(err)}`);
    }
  };

  const setDualTrack = async (secId: string | null) => {
    const pid = project?.projectId;
    if (!pid) return;
    try {
      const nextProject = await api.setSecondarySubtitleTrack(pid, secId);
      applySubtitleMetaUpdate(nextProject);
    } catch (err) {
      pushToast('error', `设置双语同显失败：${errorText(err)}`);
    }
  };

  const inspectAndOpenImportModal = useCallback(
    async (
      pid: string,
      source: { srcPath: string } | { fileName: string; base64: string },
      initialMode: 'add' | 'replace' = 'add',
      targetTrackId?: string | null,
    ) => {
      setImportBusy(true);
      setImportError(null);
      try {
        const preview =
          'srcPath' in source
            ? await api.inspectSubtitleFile(pid, source.srcPath)
            : await api.inspectSubtitleBytes(pid, source.fileName, source.base64);
        if (useAppStore.getState().project?.projectId !== pid) return;
        const canReplace = preview.hasExistingSubtitles || Boolean(preview.activeTrackId);
        const mode: 'add' | 'replace' = initialMode === 'replace' && canReplace ? 'replace' : 'add';
        const defaultTarget =
          targetTrackId !== undefined ? targetTrackId : preview.activeTrackId ?? null;
        let fixPreview: SubtitleFixPreviewInfo | null = null;
        try {
          fixPreview = await api.previewSubtitleFixes(
            preview.previewId,
            DEFAULT_IMPORT_FIXES,
            preview.videoDurationSec,
          );
        } catch {
          fixPreview = null;
        }
        const stem =
          preview.fileName.replace(/\.[^.]+$/, '').slice(0, 80) || `导入字幕 ${preview.detectedFormat.toUpperCase()}`;
        setImportModal({
          preview,
          mode,
          targetTrackId: mode === 'replace' ? defaultTarget : null,
          fixes: { ...DEFAULT_IMPORT_FIXES },
          trackName: stem,
          language: preview.language ?? 'auto',
          confirmReplaceChecked: false,
          fixPreview,
          error: null,
          busy: false,
        });
        void api.logEvent(
          'INFO',
          `subtitle_import 解析预览成功 project=${pid} file=${preview.fileName} fmt=${preview.detectedFormat} enc=${preview.encoding} cues=${preview.rawCueCount} issues=${preview.issueSummary.inverted + preview.issueSummary.outOfBounds + preview.issueSummary.outOfOrder + preview.issueSummary.overlap + preview.issueSummary.empty + preview.issueSummary.duplicate}`,
        );
      } catch (err) {
        const msg = errorText(err);
        setImportError(
          `导入失败：${msg}。建议解决办法：确认文件为未损坏的 SRT / VTT / ASS / SSA / LRC / TXT 字幕文本，编码为 UTF-8 / UTF-8 BOM / GBK；如为其他编码请先另存为 UTF-8。`,
        );
        pushToast('error', `导入字幕失败：${msg}`);
        void api.logEvent('WARN', `subtitle_import 预览/解析失败 project=${pid} err=${msg.slice(0, 240)}`);
      } finally {
        setImportBusy(false);
      }
    },
    [pushToast],
  );

  const openImportFromPicker = useCallback(
    async (initialMode: 'add' | 'replace' = 'add', targetTrackId?: string | null) => {
      setSubMenu(null);
      const pid = projectId;
      if (!pid || importBusy) return;
      try {
        const path = await api.pickSubtitleFile();
        if (!path) return;
        await inspectAndOpenImportModal(pid, { srcPath: path }, initialMode, targetTrackId);
      } catch (err) {
        pushToast('error', `选择字幕文件失败：${errorText(err)}`);
      }
    },
    [importBusy, inspectAndOpenImportModal, projectId],
  );

  const refreshImportFixPreview = useCallback((nextModal: ImportModalState) => {
    const seq = ++fixReqSeq.current;
    void api
      .previewSubtitleFixes(
        nextModal.preview.previewId,
        nextModal.fixes,
        nextModal.preview.videoDurationSec,
      )
      .then((fp) => {
        setImportModal((cur) =>
          cur && cur.preview.previewId === nextModal.preview.previewId && seq === fixReqSeq.current
            ? { ...cur, fixPreview: fp }
            : cur,
        );
      })
      .catch(() => undefined);
  }, []);

  const patchImportModal = (patch: Partial<ImportModalState>, refreshFixes = false) => {
    setImportModal((cur) => {
      if (!cur) return cur;
      const next = { ...cur, ...patch };
      if (refreshFixes) refreshImportFixPreview(next);
      return next;
    });
  };

  const closeImportModal = useCallback(() => {
    setImportModal((cur) => {
      if (cur) void api.cancelSubtitleImportPreview(cur.preview.previewId).catch(() => undefined);
      return null;
    });
  }, []);

  const submitImport = useCallback(async () => {
    const modal = importModal;
    const pid = projectId;
    if (!modal || !pid || modal.busy) return;
    if (modal.mode === 'replace' && !modal.confirmReplaceChecked) {
      patchImportModal({
        error: '请先勾选确认替换当前字幕轨道（原有文件会自动归档保留，绝不会物理删除）。',
      });
      return;
    }
    setImportModal({ ...modal, busy: true, error: null });
    // 先把当前轨道的未保存编辑写回原轨道，避免随后激活轨道变化造成串写
    await flushPendingSaveNow();
    try {
      const res = await api.commitSubtitleImport(pid, {
        previewId: modal.preview.previewId,
        mode: modal.mode,
        confirmReplace: modal.mode === 'replace' ? modal.confirmReplaceChecked : false,
        targetTrackId: modal.targetTrackId,
        autoActivate: true,
        name: modal.trackName.trim() || null,
        language: modal.language === 'auto' ? null : modal.language,
        fixes: modal.fixes,
      });
      if (useAppStore.getState().project?.projectId !== pid) return;
      const newActiveId = res.project.activeSubtitleTrackId ?? res.trackId;
      const nextDoc = await api.loadSubtitleTrackDoc(pid, newActiveId);
      if (saveTimer.current !== null) {
        window.clearTimeout(saveTimer.current);
        saveTimer.current = null;
      }
      pendingSaveRef.current = null;
      loadedTrackIdRef.current = newActiveId;
      estWordsCache.current.clear();
      docRef.current = nextDoc;
      setDoc(nextDoc);
      setDirty(false);
      setEditingId(null);
      history.current.reset(nextDoc.cues ?? []);
      autoFollowRef.current = true;
      setAutoFollowUi(true);
      applySubtitleMetaUpdate(res.project);
      setImportModal(null);
      setImportError(null);
      setLastImportOk(res);
      pushToast('info', res.message);
      void api.logEvent(
        'INFO',
        `subtitle_import 前端加载完成 project=${pid} track=${res.trackId} active=${newActiveId} cues=${nextDoc.cues.length}`,
      );
      forceRender((n) => n + 1);
    } catch (err) {
      const msg = errorText(err);
      setImportModal((cur) => (cur ? { ...cur, busy: false, error: msg } : cur));
      pushToast('error', `导入未写入：${msg}`);
      void api.logEvent('WARN', `subtitle_import 提交导入失败 project=${pid} err=${msg.slice(0, 240)}`);
    }
  }, [applySubtitleMetaUpdate, flushPendingSaveNow, importModal, projectId, pushToast]);

  const handleDroppedFiles = useCallback(
    async (files: File[]) => {
      if (!files.length) return;
      if (!projectId) {
        pushToast('info', '请先打开一个视频项目，再拖入字幕文件。');
        return;
      }
      if (files.length > 1) {
        pushToast('info', `一次拖入了 ${files.length} 个文件，本次先导入第一个「${files[0].name}」；其余可分别导入为独立轨道。`);
      }
      const f = files[0];
      try {
        const buf = await f.arrayBuffer();
        const b64 = arrayBufferToBase64(buf);
        await inspectAndOpenImportModal(projectId, { fileName: f.name, base64: b64 }, 'add');
      } catch (err) {
        const msg = `读取拖入的字幕文件失败：${errorText(err)}`;
        setImportError(msg);
        pushToast('error', msg);
      }
    },
    [inspectAndOpenImportModal, projectId, pushToast],
  );

  const panelDropProps = useMemo(
    () => ({
      onDragOver: (e: React.DragEvent<HTMLElement>) => {
        e.preventDefault();
        e.stopPropagation();
        e.dataTransfer.dropEffect = 'copy';
        if (projectId) setDragActive(true);
      },
      onDragEnter: (e: React.DragEvent<HTMLElement>) => {
        e.preventDefault();
        e.stopPropagation();
        if (projectId) setDragActive(true);
      },
      onDragLeave: (e: React.DragEvent<HTMLElement>) => {
        if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
          setDragActive(false);
        }
      },
      onDrop: (e: React.DragEvent<HTMLElement>) => {
        e.preventDefault();
        e.stopPropagation();
        setDragActive(false);
        void handleDroppedFiles(Array.from(e.dataTransfer?.files ?? []));
      },
      onContextMenu: (e: React.MouseEvent<HTMLElement>) => {
        const target = e.target as HTMLElement | null;
        if (target && (target.closest('textarea, input, .es-sub-edit, select'))) return;
        e.preventDefault();
        e.stopPropagation();
        setSubMenu({
          x: Math.max(0, Math.min(e.clientX, window.innerWidth - 240)),
          y: Math.max(0, Math.min(e.clientY, window.innerHeight - 180)),
        });
      },
    }),
    [handleDroppedFiles, projectId],
  );

  useEffect(() => {
    return () => {
      if (saveTimer.current !== null) window.clearTimeout(saveTimer.current);
      if (deleteConfirmTimer.current !== null) window.clearTimeout(deleteConfirmTimer.current);
      if (rafScrollRef.current !== null) cancelAnimationFrame(rafScrollRef.current);
      if (offsetTimerRef.current !== null) window.clearTimeout(offsetTimerRef.current);
    };
  }, []);

  if (!project) {
    return (
      <aside className="es-pane es-subtitle-panel" aria-label="字幕编辑区" data-drag-active={dragActive ? 'true' : 'false'} {...panelDropProps}>
      {dragActive && (
        <div className="es-sub-drop-overlay" id="es-sub-drop-overlay" role="status">
          松开鼠标以导入字幕文件（支持 SRT / VTT / ASS / SSA / LRC / TXT）
        </div>
      )}
        <header className="es-pane-header">
          <span className="es-pane-title">字幕</span>
        </header>
        <div className="es-subtitle-body">
          <div className="es-empty">
            <FileText size={24} />
            <p>打开项目后在此查看与编辑字幕</p>
          </div>
        </div>
      </aside>
    );
  }

  const hasSubtitles = cues.length > 0;
  const progress = task.progress;
  const etaText =
    progress?.etaSec != null && progress.etaSec > 0
      ? `预计剩余 ${Math.ceil(progress.etaSec)} 秒`
      : '正在估算处理时间';
  const emptySearchResult = Boolean(searchTrimmed) && hasSubtitles && displayItems.length === 0;

  return (
    <aside className="es-pane es-subtitle-panel" aria-label="字幕编辑区" data-drag-active={dragActive ? 'true' : 'false'} {...panelDropProps}>
      {dragActive && (
        <div className="es-sub-drop-overlay" id="es-sub-drop-overlay" role="status">
          松开鼠标以导入字幕文件（支持 SRT / VTT / ASS / SSA / LRC / TXT）
        </div>
      )}
      <header className="es-pane-header">
        <span className="es-pane-title">字幕</span>
        <span
          className="es-pane-sub"
          id="es-sub-header-status"
          role="note"
          aria-label={loading ? '字幕读取中' : hasSubtitles ? `${stats.cueCount} 条` : '字幕未生成'}
        >
          {loading ? '读取中…' : hasSubtitles ? `${stats.cueCount} 条` : '未生成'}
          {dirty ? ' · 未保存' : ' · 已保存'}
        </span>
      </header>

      {/* 字幕工具栏 */}
      <div className="es-sub-toolbar">
        <button
          type="button"
          className="es-icon-button"
          id="es-btn-import-subtitle"
          title="导入外部字幕文件（SRT/VTT/ASS/SSA/LRC/TXT），也可直接拖入字幕文件或右键导入"
          aria-label="导入字幕"
          disabled={importBusy}
          onClick={() => void openImportFromPicker('add')}
        >
          {importBusy ? <Loader2 size={14} className="es-spin" /> : <Upload size={14} />}
        </button>
        <button
          type="button"
          className="es-icon-button"
          id="es-btn-mkv-subtitles"
          aria-label="内嵌与外挂字幕管理"
          title="MKV 内嵌字幕扫描、图像原始素材与同名外挂字幕"
          disabled={importBusy || !projectId}
          onClick={() => {
            if (projectId) useMkvSubtitleStore.getState().openModal(projectId);
          }}
        >
          <Layers size={14} />
        </button>
        <button
          type="button"
          className={`es-icon-button${showTrackSettings ? ' is-active' : ''}`}
          id="es-btn-sub-track-settings"
          title="字幕轨道切换、整体时间偏移与双语同显设置"
          aria-label="字幕轨道与时间校准设置"
          disabled={tracks.length === 0}
          onClick={() => setShowTrackSettings((v) => !v)}
        >
          <SlidersHorizontal size={14} />
        </button>
        <div className="es-sub-search">
          <Search size={13} />
          <input
            type="search"
            id="es-sub-search-input"
            placeholder="搜索全部字幕（英文/短语）"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            aria-label="搜索字幕"
          />
          {search && (
            <button
              type="button"
              className="es-icon-button es-icon-button-sm"
              id="es-btn-clear-sub-search"
              onClick={() => {
                setSearch('');
                setTimeout(scrollToActiveNow, 40);
              }}
              aria-label="清除搜索"
              title="清除搜索并回到当前字幕"
            >
              <X size={12} />
            </button>
          )}
        </div>
        <button
          type="button"
          className="es-icon-button"
          id="es-btn-undo-subtitle"
          title="撤销字幕编辑（Ctrl+Z）"
          aria-label="撤销字幕"
          disabled={!history.current.canUndo() || isCurrentTranscribing}
          onClick={() => handleUndo()}
        >
          <Undo2 size={14} />
        </button>
        <button
          type="button"
          className="es-icon-button"
          id="es-btn-redo-subtitle"
          title="重做字幕编辑（Ctrl+Y）"
          aria-label="重做字幕"
          disabled={!history.current.canRedo()}
          onClick={() => handleRedo()}
        >
          <Redo2 size={14} />
        </button>
        <button
          type="button"
          className="es-icon-button"
          id="es-btn-save-subtitles"
          title="保存字幕编辑（Ctrl+S，输入中也可用）"
          aria-label="保存字幕"
          onClick={() => void saveNow()}
        >
          <Save size={14} />
        </button>
        {hasSubtitles && (
          <button
            type="button"
            className="es-icon-button"
            id="es-btn-refresh-subtitles"
            title={
              runningProjectId
                ? '已有字幕识别任务进行中，完成后可重新识别'
                : '重新识别字幕（需二次确认，自动备份原字幕）'
            }
            aria-label="重新识别字幕"
            disabled={Boolean(runningProjectId)}
            onClick={requestRefresh}
          >
            <RefreshCw size={14} />
          </button>
        )}
      </div>

      {importError && (
        <div className="es-sub-import-banner is-error" id="es-sub-import-error" role="alert">
          <span className="es-sub-import-banner-text">{importError}</span>
          <button
            type="button"
            className="es-icon-button es-icon-button-sm"
            id="es-btn-close-import-error"
            aria-label="关闭导入错误提示"
            onClick={() => setImportError(null)}
          >
            <X size={12} />
          </button>
        </div>
      )}

      {lastImportOk && !importError && (
        <div
          className="es-sub-import-banner is-success"
          id="es-sub-import-success"
          role="status"
          data-file-name={lastImportOk.fileName}
          data-format={lastImportOk.format}
          data-cue-count={String(lastImportOk.cueCount)}
          data-language={lastImportOk.language ?? ''}
        >
          <span className="es-sub-import-banner-text">
            已导入：{lastImportOk.fileName} · 格式 {lastImportOk.format.toUpperCase()} ·{' '}
            {lastImportOk.cueCount} 条 · 语言 {languageLabelZh(lastImportOk.language)}
          </span>
          <button
            type="button"
            className="es-icon-button es-icon-button-sm"
            id="es-btn-close-import-ok"
            aria-label="关闭导入成功提示"
            onClick={() => setLastImportOk(null)}
          >
            <X size={12} />
          </button>
        </div>
      )}

      {tracks.length > 0 && (
        <div className="es-sub-track-bar" id="es-sub-track-bar">
          <select
            id="es-sub-track-select"
            className="es-select es-sub-track-select"
            aria-label="当前字幕轨道"
            value={activeTrack?.trackId ?? ''}
            onChange={(e) => void handleSwitchTrack(e.target.value)}
          >
            {tracks.map((t) => (
              <option key={t.trackId} value={t.trackId}>
                {subtitleTrackKindLabel(t)} · {t.name}（{t.cueCount}条）
              </option>
            ))}
          </select>
          {activeOffsetMs !== 0 && (
            <span className="es-sub-offset-chip" id="es-sub-offset-badge">
              {activeOffsetMs > 0 ? `+${activeOffsetMs}` : activeOffsetMs}ms
            </span>
          )}
          <button
            type="button"
            className="es-icon-button es-icon-button-sm"
            id="es-btn-toggle-track-offset"
            title="调整当前轨道整体时间偏移"
            aria-label="调整当前轨道时间偏移"
            onClick={() => setShowTrackSettings((v) => !v)}
          >
            <SlidersHorizontal size={13} />
          </button>
        </div>
      )}

      {nativeSubBanner && (
        <div className="es-mkv-native-sub-banner" id="es-native-sub-banner" role="status" data-sid={nativeSubBanner.sid}>
          <span>正在原生显示画面字幕：{nativeSubBanner.label}（不占用右侧文本轨）</span>
          <button
            type="button"
            className="es-button es-button-sm"
            id="es-btn-close-native-sub"
            aria-label="关闭画面原生字幕"
            onClick={() => {
              setNativeSubBanner(null);
              void setNativeSubSidByFfIndex(null).catch((err) => {
                pushToast('error', `关闭画面原生字幕失败：${errorText(err)}`);
              });
            }}
          >
            关闭画面原生字幕
          </button>
        </div>
      )}

      {showTrackSettings && activeTrack && (
        <div className="es-sub-track-settings" id="es-sub-track-settings">
          <div className="es-sub-offset-row">
            <span className="es-sub-setting-label">整体偏移</span>
            <button type="button" className="es-chip-btn" id="es-offset-minus-500" onClick={() => void applyOffsetValue(activeOffsetMs - 500)} title="整体提前 500ms">
              -500ms
            </button>
            <button type="button" className="es-chip-btn" id="es-offset-minus-100" onClick={() => void applyOffsetValue(activeOffsetMs - 100)}>
              -100ms
            </button>
            <input
              ref={offsetInputRef}
              type="number"
              step={50}
              className="es-input es-sub-offset-input"
              id="es-sub-offset-input"
              aria-label="字幕时间偏移毫秒"
              value={offsetDraft}
              onChange={(e) => onOffsetInputChange(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && Number.isFinite(Number(offsetDraft))) {
                  if (offsetTimerRef.current !== null) window.clearTimeout(offsetTimerRef.current);
                  void applyOffsetValue(Number(offsetDraft));
                }
              }}
            />
            <button type="button" className="es-chip-btn" id="es-offset-plus-100" onClick={() => void applyOffsetValue(activeOffsetMs + 100)}>
              +100ms
            </button>
            <button type="button" className="es-chip-btn" id="es-offset-plus-500" onClick={() => void applyOffsetValue(activeOffsetMs + 500)} title="整体延后 500ms">
              +500ms
            </button>
            <button type="button" className="es-chip-btn" id="es-offset-reset-0" onClick={() => void applyOffsetValue(0)}>
              归零
            </button>
          </div>
          <p className="es-sub-offset-hint" id="es-sub-offset-hint">
            单位 ms，正数延后、负数提前；当前 {activeOffsetMs > 0 ? `+${activeOffsetMs}` : activeOffsetMs}ms。只影响显示同步与导出对齐，不修改原始字幕文件。
          </p>
          <div className="es-sub-offset-row">
            <span className="es-sub-setting-label">轨道语言</span>
            <select
              className="es-select"
              id="es-sub-track-lang-select"
              aria-label="当前轨道语言"
              value={activeTrack.language ?? 'auto'}
              onChange={(e) => void updateTrackLanguage(e.target.value)}
            >
              <option value={activeTrack.language ?? 'auto'}>
                {activeTrack.language ? `${languageLabelZh(activeTrack.language)}（${activeTrack.language}）` : '自动/未指定'}
              </option>
              {activeTrack.language !== 'en' && <option value="en">英文 (en)</option>}
              {activeTrack.language !== 'zh' && <option value="zh">中文 (zh)</option>}
              {activeTrack.language !== 'zh-en' && <option value="zh-en">中英双语 (zh-en)</option>}
              {activeTrack.language && !['en', 'zh', 'zh-en'].includes(activeTrack.language) && (
                <option value="auto">清除语言标记</option>
              )}
            </select>
          </div>
          <div className="es-sub-offset-row">
            <button
              type="button"
              className="es-button es-button-sm"
              id="es-btn-reselect-sub-track"
              disabled={importBusy}
              onClick={() => void openImportFromPicker('replace', activeTrack.trackId)}
              title="重新选择一个字幕文件替换当前轨道；旧文件自动归档保留"
            >
              <RefreshCw size={12} /> 重新选择字幕文件
            </button>
          </div>
          <div className="es-sub-offset-row">
            <label className="es-sub-dual-check">
              <input
                type="checkbox"
                id="es-sub-dual-toggle"
                checked={Boolean(secondaryTrackId)}
                onChange={(e) => {
                  if (e.target.checked) {
                    const cand = tracks.find((t) => t.trackId !== activeTrack.trackId);
                    if (!cand) {
                      pushToast('info', '请先把第二种语言字幕导入为独立轨道，再开启双语同显');
                      return;
                    }
                    void setDualTrack(cand.trackId);
                  } else {
                    void setDualTrack(null);
                  }
                }}
              />
              双语同显（辅轨同步显示）
            </label>
            {secondaryTrackId && (
              <select
                className="es-select es-sub-dual-select"
                id="es-sub-secondary-track-select"
                aria-label="双语同显辅轨"
                value={secondaryTrackId}
                onChange={(e) => void setDualTrack(e.target.value)}
              >
                {tracks.filter((t) => t.trackId !== activeTrack.trackId).map((t) => (
                  <option key={t.trackId} value={t.trackId}>
                    {t.name}（{languageLabelZh(t.language)}）
                  </option>
                ))}
              </select>
            )}
          </div>
          <div className="es-sub-offset-row es-mkv-track-delete-row" id="es-sub-track-delete-row">
            <span className="es-sub-setting-label">轨道管理</span>
            {confirmDeleteTrackId !== activeTrack.trackId ? (
              <button
                type="button"
                className="es-button es-button-sm"
                id="es-btn-delete-subtitle-track"
                disabled={trackDeleteBusy}
                title="删除当前字幕轨道（后端归档保留，可撤销恢复，不修改原 MKV 字幕流）"
                onClick={() => setConfirmDeleteTrackId(activeTrack.trackId)}
              >
                <Trash2 size={12} /> 删除当前轨道
              </button>
            ) : (
              <>
                <span className="es-mkv-delete-confirm-text" id="es-sub-delete-track-confirm-text">
                  确认删除当前轨道？（文件保留可恢复）
                </span>
                <button
                  type="button"
                  className="es-button es-button-sm"
                  id="es-btn-confirm-delete-subtitle-track"
                  disabled={trackDeleteBusy || !projectId}
                  onClick={() => {
                    const pid = projectId;
                    const tid = activeTrack.trackId;
                    if (!pid) return;
                    setTrackDeleteBusy(true);
                    void (async () => {
                      try {
                        await flushPendingSaveNow();
                        await deleteTrackWithUndo(pid, tid);
                      } finally {
                        setTrackDeleteBusy(false);
                        setConfirmDeleteTrackId(null);
                      }
                    })();
                  }}
                >
                  确认删除
                </button>
                <button
                  type="button"
                  className="es-button es-button-sm"
                  id="es-btn-cancel-delete-subtitle-track"
                  disabled={trackDeleteBusy}
                  onClick={() => setConfirmDeleteTrackId(null)}
                >
                  取消
                </button>
              </>
            )}
            <button
              type="button"
              className="es-button es-button-sm"
              id="es-btn-undo-track-delete"
              disabled={!trackDelCanUndo}
              title="撤销最近一次字幕轨道删除（也可按 Ctrl+Z）"
              onClick={() => void triggerTrackDeletionUndo()}
            >
              <Undo2 size={12} /> 撤销轨道删除
            </button>
            <button
              type="button"
              className="es-button es-button-sm"
              id="es-btn-redo-track-delete"
              disabled={!trackDelCanRedo}
              title="重做字幕轨道删除（也可按 Ctrl+Y）"
              onClick={() => void triggerTrackDeletionRedo()}
            >
              <Redo2 size={12} /> 重做删除
            </button>
          </div>
        </div>
      )}

      {secondaryTrackId && (() => {
        const secTrack = tracks.find((t) => t.trackId === secondaryTrackId);
        const secOffset = (secTrack?.offsetMs ?? 0) / 1000;
        const secCues = secondaryDoc?.cues ?? [];
        const secIdx = findActiveCueIndex(secCues, currentTime - secOffset);
        const secCue = secIdx >= 0 ? secCues[secIdx] : null;
        return (
          <div
            id="es-sub-secondary-display"
            className="es-sub-secondary-display"
            data-track-id={secondaryTrackId}
            data-cue-id={secCue?.id ?? ''}
            style={{ fontSize: '20px', lineHeight: '28px' }}
          >
            <span className="es-sub-secondary-tag">辅轨 · {languageLabelZh(secTrack?.language)}</span>
            <span className="es-sub-secondary-text">{secCue ? secCue.text : '当前时间无辅轨字幕'}</span>
          </div>
        );
      })()}

      {searchTrimmed && hasSubtitles && (
        <div
          className="es-sub-searchinfo"
          id="es-sub-searchinfo"
          role="status"
          data-match-count={searchHits.length}
        >
          {searchHits.length > 0
            ? `在全部 ${cues.length} 条中匹配 ${searchHits.length} 条（点击结果跳转视频时间）`
            : `在全部 ${cues.length} 条字幕中未找到匹配「${searchTrimmed}」的内容`}
        </div>
      )}

      {runningProjectId && (
        <div
          className="es-sub-progress-banner"
          id="es-sub-progress"
          aria-label={`字幕生成进度：${task.runningProjectName || runningProjectId}`}
          data-running-project={runningProjectId}
          role="status"
          aria-live="polite"
        >
          <div className="es-sub-progress-banner-head">
            <Loader2 size={13} className="es-spin" />
            <span
              className="es-sub-progress-banner-title"
              id="es-sub-progress-title"
              aria-label={`正在生成字幕 ${task.runningProjectName || runningProjectId}`}
            >
              正在生成字幕：{task.runningProjectName || runningProjectId}
              {runningProjectId !== projectId ? '（当前显示另一项目字幕）' : ''}
            </span>
            <button
              type="button"
              className="es-chip-btn es-button-sm"
              id="es-btn-cancel-transcribe"
              disabled={task.cancelling}
              onClick={() => void task.cancel()}
            >
              {task.cancelling ? '正在取消…' : '取消'}
            </button>
          </div>
          <div
            className="es-progress-bar"
            id="es-sub-progress-bar"
            role="progressbar"
            aria-label="字幕识别进度"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(progress?.percent ?? 0)}
          >
            <div
              className="es-progress-bar-fill"
              style={{ width: `${Math.max(1, Math.min(100, progress?.percent ?? 0))}%` }}
            />
          </div>
          <div className="es-sub-progress-banner-meta" id="es-sub-progress-meta">
            {progress
              ? `${progress.percent.toFixed(0)}% · ${formatTimecode(progress.processedSec)} / ${formatTimecode(progress.totalSec)} · ${etaText}`
              : '正在准备模型与音频…'}
            {task.modelMessage ? ` · ${task.modelMessage}` : ''}
          </div>
        </div>
      )}

      {/* 字幕正文区：统一真实 CSS 20px，永不随单词播放缩放 */}
      <div
        className="es-subtitle-body"
        ref={listRef}
        onScroll={onListScroll}
        onWheelCapture={interruptAutoScrollForUser}
        onTouchStartCapture={interruptAutoScrollForUser}
        onPointerDownCapture={onListPointerDown}
        data-auto-follow={autoFollowUi ? 'true' : 'false'}
      >
        {!hasSubtitles ? (
          loading ? (
            <div className="es-empty es-skeleton-wrap" aria-busy="true">
              <p className="es-empty-note">正在读取本地字幕…</p>
              <div className="es-skeleton-line" />
              <div className="es-skeleton-line" />
              <div className="es-skeleton-line" />
            </div>
          ) : (
            <div className="es-empty">
              <Sparkles size={24} />
              <p>{isCurrentTranscribing ? '字幕生成完成后将在此显示' : '该项目还没有字幕'}</p>
              {!isCurrentTranscribing &&
                (runtime && !runtime.available ? (
                  <p className="es-empty-note">未找到 AI 运行时（Python），无法本地识别字幕。</p>
                ) : (
                  <>
                    <p className="es-empty-note">
                      本地识别 · 模型 {models.find((m) => m.id === selectedModel)?.id ?? selectedModel}
                      {runningProjectId ? `（${task.runningProjectName ?? ''} 正在识别，完成后可识别本视频）` : ''}
                    </p>
                    {models.length > 0 && (
                      <select
                        className="es-select"
                        value={selectedModel}
                        onChange={(e) => setSelectedModel(e.target.value)}
                        aria-label="识别模型"
                        disabled={Boolean(runningProjectId)}
                      >
                        {models.map((m) => (
                          <option key={m.id} value={m.id}>
                            {m.id} · {m.label}
                            {m.downloaded ? '（已下载）' : `（约 ${m.approxMb} MB）`}
                          </option>
                        ))}
                      </select>
                    )}
                    <button
                      type="button"
                      className="es-button es-button-primary"
                      id="es-btn-transcribe"
                      disabled={loading || Boolean(runningProjectId) || !runtime?.available}
                      onClick={() => {
                        if (project) void task.start(project.projectId, project.displayName, selectedModel);
                      }}
                    >
                      生成字幕
                    </button>
                  </>
                ))}
              {!isCurrentTranscribing && (
                <>
                  <p className="es-empty-note">也可直接导入本地字幕文件（SRT / VTT / ASS / SSA / LRC / TXT）或拖入字幕面板</p>
                  <button
                    type="button"
                    className="es-button es-button-primary"
                    id="es-btn-import-subtitle-empty"
                    disabled={importBusy}
                    onClick={() => void openImportFromPicker('add')}
                  >
                    <Upload size={14} /> 导入外部字幕文件
                  </button>
                </>
              )}
            </div>
          )
        ) : emptySearchResult ? (
          <div className="es-empty" id="es-sub-no-match" role="status">
            <Search size={22} />
            <p>没有找到匹配「{searchTrimmed}」的字幕</p>
            <p className="es-empty-note">已检索全部 {cues.length} 条字幕；英文搜索默认不区分大小写</p>
            <button
              type="button"
              className="es-button es-button-sm"
              id="es-btn-clear-empty-search"
              onClick={() => setSearch('')}
            >
              清除搜索
            </button>
          </div>
        ) : (
          <div
            className="es-sub-list"
            id="es-sub-list"
            role="list"
            aria-label="字幕列表"
            data-search-mode={searchTrimmed ? 'filtered' : 'all'}
            style={{ height: `${rowLayout.totalHeight}px`, position: 'relative' }}
          >
            {(() => {
              const { first, last } = findVisibleRowRange(
                rowLayout.offsets,
                rowLayout.totalHeight,
                scrollTop,
                viewportHeight,
                300,
              );
              const out: Array<{ cue: SubtitleCue; originalIndex: number; displayIdx: number }> = [];
              // 激活行始终挂载到 DOM（即使平滑滚动动画尚未滚到），保证外部与辅助功能立即可读
              const idxSet = new Set<number>();
              for (let d = first; d <= last; d += 1) idxSet.add(d);
              if (displayActiveIdx >= 0 && displayActiveIdx < displayItems.length) idxSet.add(displayActiveIdx);
              const sortedIdxs = [...idxSet].filter((d) => d >= 0 && d < displayItems.length).sort((a, b) => a - b);
              for (const d of sortedIdxs) {
                const it = displayItems[d];
                if (!it) continue;
                out.push({ cue: it.cue, originalIndex: it.originalIndex, displayIdx: d });
              }
              return out.map(({ cue, originalIndex, displayIdx }) => {
                const isActive = cue.id === anchorCueId;
                const isEditing = editingId === cue.id;
                const isConfirmingDelete = confirmDeleteCueId === cue.id;
                const reliableWords = hasReliableWordTimestamps(cue);
                const useEstWords =
                  !reliableWords && (activeTrack?.source ?? 'imported') === 'imported'
                    ? getEstimatedWords(cue).length > 0
                    : false;
                const estWords = useEstWords ? getEstimatedWords(cue) : [];
                const displayWords = reliableWords ? (cue.words ?? null) : useEstWords ? estWords : null;
                const activeWordIdxForRow =
                  isActive && displayWords ? findActiveWordIndex(displayWords, syncTime) : -1;
                const wordMode = reliableWords ? 'word' : useEstWords ? 'estimated-word' : 'sentence-fallback';

                return (
                  <div
                    key={cue.id}
                    role="listitem"
                    className={`es-sub-item${isActive ? ' is-active' : ''}${isEditing ? ' is-editing' : ''}`}
                    id={isActive ? 'es-sub-item-active' : 'es-sub-item'}
                    data-cue-id={cue.id}
                    data-original-index={originalIndex}
                    data-active={isActive ? 'true' : 'false'}
                    data-row-height-allocated={rowHeights[displayIdx]}
                    data-font-size={SUB_BASE_FONT_PX}
                    data-start-sec={cue.startSec.toFixed(3)}
                    data-effective-start-sec={(cue.startSec + offsetSec).toFixed(3)}
                    style={{
                      position: 'absolute',
                      top: `${rowLayout.offsets[displayIdx]}px`,
                      left: 0,
                      right: 0,
                      height: `${rowHeights[displayIdx]}px`,
                      boxSizing: 'border-box',
                    }}
                  >
                    <div className="es-sub-item-head">
                      <button
                        type="button"
                        id={`es-cue-time-${cue.id}`}
                        className="es-sub-time"
                        title="点击跳转到该字幕"
                        onClick={() => handleCueSeek(cue, displayIdx)}
                      >
                        {formatTimecode(Math.max(0, cue.startSec + offsetSec))} → {formatTimecode(Math.max(0, cue.endSec + offsetSec))}
                      </button>

                      {isConfirmingDelete ? (
                        <div className="es-sub-confirm-inline" role="group" aria-label="确认删除该字幕">
                          <span className="es-confirm-label">删除？</span>
                          <button
                            type="button"
                            className="es-btn-danger-xs"
                            id="es-btn-confirm-delete-cue"
                            aria-label="确认删除字幕"
                            onClick={() => confirmDeleteCue(cue.id)}
                          >
                            确认
                          </button>
                          <button
                            type="button"
                            className="es-btn-neutral-xs"
                            id="es-btn-cancel-delete-cue"
                            aria-label="取消删除字幕"
                            onClick={cancelDeleteCue}
                          >
                            取消
                          </button>
                        </div>
                      ) : (
                        <div className="es-sub-item-actions">
                          <button
                            type="button"
                            className="es-icon-button es-icon-button-sm"
                            title="编辑此字幕（也可双击文本编辑）"
                            aria-label="编辑字幕"
                            id={`es-btn-edit-cue-${cue.id}`}
                            onClick={() => enterEdit(cue)}
                          >
                            <Pencil size={12} />
                          </button>
                          <button
                            type="button"
                            className="es-icon-button es-icon-button-sm"
                            id={`es-btn-add-cue-${cue.id}`}
                            title="在下方新增字幕"
                            aria-label="在下方新增字幕"
                            onClick={() => handleAdd(originalIndex)}
                          >
                            <Plus size={12} />
                          </button>
                          <button
                            type="button"
                            className="es-icon-button es-icon-button-sm"
                            id={`es-btn-del-cue-${cue.id}`}
                            title="删除字幕（需确认，可撤销）"
                            aria-label="删除字幕"
                            onClick={() => handleDeleteClick(cue.id)}
                          >
                            <Trash2 size={12} />
                          </button>
                        </div>
                      )}
                    </div>

                    {isEditing ? (
                      <div
                        className="es-sub-edit"
                        onBlur={(e) => {
                          if (!e.currentTarget.contains(e.relatedTarget as Node | null)) {
                            finishEdit();
                          }
                        }}
                      >
                        <textarea
                          className="es-sub-textarea"
                          id="es-sub-textarea"
                          value={cue.text}
                          rows={3}
                          autoFocus
                          onChange={(e) => handleTextChange(cue.id, e.target.value)}
                          aria-label="字幕文本"
                        />
                        <div className="es-sub-time-inputs">
                          <label>
                            起
                            <input
                              type="text"
                              value={timeDrafts.start}
                              onChange={(e) => setTimeDrafts((d) => ({ ...d, start: e.target.value }))}
                              onBlur={applyTimeInputsNow}
                              aria-label="起点时间"
                            />
                          </label>
                          <label>
                            止
                            <input
                              type="text"
                              value={timeDrafts.end}
                              onChange={(e) => setTimeDrafts((d) => ({ ...d, end: e.target.value }))}
                              onBlur={applyTimeInputsNow}
                              aria-label="终点时间"
                            />
                          </label>
                        </div>
                      </div>
                    ) : (
                      <p
                        id={`es-sub-text-${cue.id}`}
                        className={`es-sub-text${isActive && !reliableWords && !useEstWords ? ' is-cue-sentence-hl' : ''}`}
                        role="button"
                        tabIndex={0}
                        style={{ fontSize: '20px', lineHeight: '30px' }}
                        data-font-px={20}
                        data-word-mode={wordMode}
                        onClick={() => handleCueSeek(cue, displayIdx)}
                        onDoubleClick={() => enterEdit(cue)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter') handleCueSeek(cue, displayIdx);
                          if (e.key === 'F2') enterEdit(cue);
                        }}
                        title="单击跳转到此字幕时间；双击或点右侧铅笔图标编辑（Ctrl+S 保存）"
                        aria-label={cue.text}
                      >
                        {displayWords
                          ? buildWordSegments({ text: cue.text, words: displayWords }).map((seg, si) => {
                              if (seg.wordIndex === null) {
                                return (
                                  <span key={`lit-${si}`} className="es-sub-lit">
                                    {searchTrimmed ? renderWithSearchMarks(seg.text, searchTrimmed) : seg.text}
                                  </span>
                                );
                              }
                              const w = displayWords[seg.wordIndex];
                              const isCurrentWord = isActive && activeWordIdxForRow === seg.wordIndex;
                              const lsComp = measureLetterSpacingComp(seg.text, fontFamily);
                              return (
                                <span key={`word-${seg.wordIndex}-${si}`} className="es-sub-word-wrap">
                                  <span
                                    className={`es-sub-word${isCurrentWord ? ' is-current-word' : ''}`}
                                    style={{ '--ls-comp': `${lsComp}px` } as React.CSSProperties}
                                    data-word-idx={seg.wordIndex}
                                    data-current={isCurrentWord ? 'true' : 'false'}
                                    data-estimated-word={reliableWords ? 'false' : 'true'}
                                    data-word-start={w.startSec.toFixed(3)}
                                    data-word-end={w.endSec.toFixed(3)}
                                    title={
                                      reliableWords
                                        ? w.probability > 0
                                          ? `真实词级时间戳 ${w.startSec.toFixed(2)}~${w.endSec.toFixed(2)}s · 置信度 ${(w.probability * 100).toFixed(0)}%`
                                          : undefined
                                        : `句内估算词时间 ${w.startSec.toFixed(2)}~${w.endSec.toFixed(2)}s（非 ASR 逐词时间轴，仅作高亮参考）`
                                    }
                                  >
                                    {searchTrimmed ? renderWithSearchMarks(seg.text, searchTrimmed) : seg.text}
                                  </span>
                                </span>
                              );
                            })
                          : searchTrimmed
                            ? renderWithSearchMarks(cue.text, searchTrimmed)
                            : cue.text}
                      </p>
                    )}
                  </div>
                );
              });
            })()}
          </div>
        )}
      </div>

      <footer className="es-sub-footer">
        <span
          id="es-sub-font-state"
          role="note"
          className="es-sub-font-state"
          aria-label="字幕正文统一 20px"
        >
          正文 20px · 行高 1.5 · {stats.directWordCount > 0 ? '真实词级高亮' : activeTrack?.source === 'imported' ? '估算词级高亮' : '句级显示'}
          {searchTrimmed ? ` · 匹配 ${searchHits.length}` : ''}
        </span>
        {hasSubtitles && !autoFollowUi && (
          <button
            type="button"
            className="es-chip-btn"
            id="es-btn-scroll-to-current"
            onClick={scrollToActiveNow}
            title="滚动回当前播放位置对应的字幕并恢复自动跟随"
          >
            <Crosshair size={11} /> 回到当前句
          </button>
        )}
      </footer>

      {confirmRefreshOpen && (
        <div className="es-modal-backdrop" role="presentation">
          <div
            className="es-modal es-modal-small"
            id="es-dialog-confirm-refresh"
            role="dialog"
            aria-modal="true"
            aria-labelledby="es-refresh-dialog-title"
          >
            <header className="es-modal-head">
              <h2 id="es-refresh-dialog-title">确认重新识别字幕？</h2>
            </header>
            <div className="es-modal-body">
              <p>
                本项目当前有 <strong>{cues.length}</strong> 条字幕。重新识别会重新运行本地 AI，期间可取消。
              </p>
              <p className="es-modal-note">
                确认后会先把现有字幕完整备份到项目目录 <code>subtitles/backups/</code>，不会直接丢失。取消则不改动任何字幕。
              </p>
              <div className="es-row es-row-end">
                <button
                  type="button"
                  className="es-button"
                  id="es-btn-refresh-cancel"
                  onClick={cancelRefreshConfirm}
                >
                  取消
                </button>
                <button
                  type="button"
                  className="es-button es-button-primary"
                  id="es-btn-refresh-confirm"
                  onClick={() => void confirmRefreshAndRetranscribe()}
                >
                  备份并重新识别
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
      {subMenu &&
        createPortal(
          <div
            id="es-sub-context-menu"
            className="es-context-menu"
            style={{ left: subMenu.x, top: subMenu.y }}
            role="menu"
            aria-label="字幕面板右键菜单"
            onClick={(e) => e.stopPropagation()}
            onContextMenu={(e) => e.preventDefault()}
          >
            <button
              type="button"
              id="es-sub-menu-import"
              role="menuitem"
              onClick={() => {
                setSubMenu(null);
                void openImportFromPicker('add');
              }}
            >
              <Upload size={14} /> 导入字幕文件…
            </button>
            <button
              type="button"
              id="es-sub-menu-reimport"
              role="menuitem"
              disabled={!activeTrack}
              onClick={() => {
                const tid = activeTrack?.trackId ?? null;
                setSubMenu(null);
                void openImportFromPicker('replace', tid);
              }}
            >
              <RefreshCw size={14} /> 重新选择当前轨道字幕…
            </button>
            <button
              type="button"
              id="es-sub-menu-calibrate"
              role="menuitem"
              disabled={!activeTrack}
              onClick={() => {
                setSubMenu(null);
                setShowTrackSettings(true);
              }}
            >
              <SlidersHorizontal size={14} /> 时间偏移与轨道设置
            </button>
          </div>,
          document.body,
        )}

      {importModal &&
        createPortal(
          <div
            className="es-modal-backdrop"
            onMouseDown={(e) => {
              if (e.target === e.currentTarget && !importModal.busy) closeImportModal();
            }}
          >
            <div
              id="es-sub-import-modal"
              className="es-modal es-modal-small es-sub-import-modal"
              role="dialog"
              aria-modal="true"
              aria-label="导入外部字幕确认"
              data-preview-id={importModal.preview.previewId}
              data-format={importModal.preview.detectedFormat}
              data-encoding={importModal.preview.encoding}
              data-raw-count={String(importModal.preview.rawCueCount)}
              data-language={importModal.preview.language ?? ''}
            >
              <header className="es-modal-head">
                <h2>导入外部字幕</h2>
                <button
                  type="button"
                  className="es-icon-button"
                  aria-label="关闭导入窗口"
                  id="es-sub-import-modal-close"
                  disabled={importModal.busy}
                  onClick={closeImportModal}
                >
                  <X size={15} />
                </button>
              </header>
              <div className="es-modal-body es-sub-import-modal-body">
                <div className="es-import-summary-grid" id="es-import-summary">
                  <div><span className="es-import-k">文件名称</span><span id="es-import-info-file" title={importModal.preview.fileName}>{importModal.preview.fileName}</span></div>
                  <div><span className="es-import-k">识别格式</span><span id="es-import-info-format">{importModal.preview.detectedFormat.toUpperCase()}</span></div>
                  <div><span className="es-import-k">解析条目</span><span id="es-import-info-count">{importModal.preview.rawCueCount}</span></div>
                  <div><span className="es-import-k">文件编码</span><span id="es-import-info-encoding">{importModal.preview.encoding}</span></div>
                  <div><span className="es-import-k">识别语言</span><span id="es-import-info-language">{languageLabelZh(importModal.preview.language)}{importModal.preview.language ? ` (${importModal.preview.language})` : ''}</span></div>
                  <div><span className="es-import-k">解析组件</span><span id="es-import-info-parser">{importModal.preview.parser}</span></div>
                </div>

                {importModal.preview.intervalDerived && (
                  <p className="es-import-note" id="es-import-interval-note">
                    {importModal.preview.detectedFormat === 'lrc'
                      ? 'LRC 歌词时间点已自动推导显示区间（至下一句或最多 5 秒，最后一句 4 秒），未与 SRT/VTT 解析混淆。'
                      : '纯文本已按每行 3 秒顺序生成时间区间，可在导入后手动微调。'}
                  </p>
                )}

                {importModal.preview.isBilingual && importModal.preview.bilingualSuggestion && (
                  <p className="es-import-note is-info" id="es-import-bilingual-hint">
                    {importModal.preview.bilingualSuggestion}
                  </p>
                )}

                <div className="es-import-form-row">
                  <label htmlFor="es-import-track-name">轨道名称</label>
                  <input
                    id="es-import-track-name"
                    className="es-input"
                    value={importModal.trackName}
                    maxLength={80}
                    onChange={(e) => patchImportModal({ trackName: e.target.value })}
                  />
                </div>
                <div className="es-import-form-row">
                  <label htmlFor="es-import-language">字幕语言</label>
                  <select
                    id="es-import-language"
                    className="es-select"
                    value={importModal.language}
                    onChange={(e) => patchImportModal({ language: e.target.value })}
                  >
                    <option value={importModal.preview.language ?? 'auto'}>
                      {importModal.preview.language
                        ? `自动识别：${languageLabelZh(importModal.preview.language)}（${importModal.preview.language}）`
                        : '自动/未指定'}
                    </option>
                    <option value="en">英文 (en)</option>
                    <option value="zh">中文 (zh)</option>
                    <option value="zh-en">中英双语 (zh-en)</option>
                    <option value="auto">不指定语言</option>
                  </select>
                </div>

                {importModal.preview.hasExistingSubtitles ? (
                  <fieldset className="es-import-mode-box" id="es-import-mode-box">
                    <legend>当前项目已有字幕：选择导入方式（不会直接覆盖）</legend>
                    <label className="es-import-radio-row">
                      <input
                        type="radio"
                        name="es-import-mode"
                        id="es-import-mode-add"
                        checked={importModal.mode === 'add'}
                        onChange={() => patchImportModal({ mode: 'add', error: null })}
                      />
                      <span>新增为独立字幕轨道（保留现有 AI 与其他字幕轨道）</span>
                    </label>
                    <label className="es-import-radio-row">
                      <input
                        type="radio"
                        name="es-import-mode"
                        id="es-import-mode-replace"
                        checked={importModal.mode === 'replace'}
                        onChange={() =>
                          patchImportModal({
                            mode: 'replace',
                            targetTrackId: importModal.targetTrackId ?? importModal.preview.activeTrackId ?? null,
                            error: null,
                          })
                        }
                      />
                      <span>替换当前激活的字幕轨道（原轨道文件归档保留、不物理删除）</span>
                    </label>
                    {importModal.mode === 'replace' && (
                      <div className="es-import-replace-confirm" id="es-import-replace-warning">
                        <p>
                          目标轨道：{importModal.preview.existingTracks.find((t) => t.trackId === importModal.targetTrackId)?.name ?? '当前激活轨道'}。
                          确认后旧版本将复制归档到该轨道目录的 <code>revisions/</code> 下，原始文件仍保留。
                        </p>
                        <label className="es-import-radio-row">
                          <input
                            type="checkbox"
                            id="es-import-confirm-replace"
                            checked={importModal.confirmReplaceChecked}
                            onChange={(e) =>
                              patchImportModal({ confirmReplaceChecked: e.target.checked, error: null })
                            }
                          />
                          <span>我已确认替换上述轨道（不删除旧文件）</span>
                        </label>
                      </div>
                    )}
                    <p className="es-import-note">若不想导入，点击底部「取消」即可，不会改动任何文件或轨道状态。</p>
                  </fieldset>
                ) : (
                  <p className="es-import-note is-info" id="es-import-first-track-note">
                    当前项目暂无字幕，确认后将创建第一条独立字幕轨道（原始文件复制到项目内保存）。
                  </p>
                )}

                <div className="es-import-issues" id="es-sub-import-issues">
                  <strong>字幕异常检测</strong>
                  {importModal.preview.issueSummary.inverted +
                    importModal.preview.issueSummary.outOfBounds +
                    importModal.preview.issueSummary.outOfOrder +
                    importModal.preview.issueSummary.overlap +
                    importModal.preview.issueSummary.empty +
                    importModal.preview.issueSummary.duplicate ===
                  0 ? (
                    <p id="es-import-no-issues" className="es-import-note">
                      未检测到起止颠倒、时间越界、顺序错误、时间重叠、空字幕或重复字幕异常。
                    </p>
                  ) : (
                    <>
                      <div className="es-import-issue-counts">
                        <span id="es-issue-inverted">起止异常 {importModal.preview.issueSummary.inverted}</span>
                        <span id="es-issue-out-of-bounds">超出时长 {importModal.preview.issueSummary.outOfBounds}</span>
                        <span id="es-issue-out-of-order">顺序错误 {importModal.preview.issueSummary.outOfOrder}</span>
                        <span id="es-issue-overlap">时间重叠 {importModal.preview.issueSummary.overlap}</span>
                        <span id="es-issue-empty">空字幕 {importModal.preview.issueSummary.empty}</span>
                        <span id="es-issue-duplicate">重复字幕 {importModal.preview.issueSummary.duplicate}</span>
                      </div>
                      <ul className="es-import-issue-samples">
                        {importModal.preview.issues.slice(0, 5).map((it, idx) => (
                          <li key={`${it.kind}-${it.index}-${idx}`}>{it.message}</li>
                        ))}
                      </ul>
                    </>
                  )}

                  <div className="es-import-fix-list" id="es-import-fix-list">
                    <p className="es-import-fix-group-title">不丢失文字内容的安全修正（默认开启）：</p>
                    {(
                      [
                        ['sortByTime', 'es-fix-sort', '按开始时间稳定排序（修正条目乱序）'],
                        ['swapInverted', 'es-fix-swap', '交换起止颠倒的字幕起止时间'],
                        ['fixNonPositive', 'es-fix-nonpos', '将零时长条目最小延长为 0.5s（时间需人工核对）'],
                        ['trimOverlap', 'es-fix-overlap', '消除重叠：将上一条终点截到下一条起点（文字不变）'],
                      ] as const
                    ).map(([key, id, label]) => (
                      <label key={key} className="es-import-check-row">
                        <input
                          type="checkbox"
                          id={id}
                          checked={importModal.fixes[key]}
                          onChange={(e) =>
                            patchImportModal(
                              { fixes: { ...importModal.fixes, [key]: e.target.checked } },
                              true,
                            )
                          }
                        />
                        <span>{label}</span>
                      </label>
                    ))}
                    <p className="es-import-fix-group-title is-warn">
                      可能减少/丢失内容的选项（默认不勾选，必须手动确认）：
                    </p>
                    {(
                      [
                        ['dropOutOfBounds', 'es-fix-drop-outofbounds', `剔除超出视频总时长的字幕（${importModal.preview.issueSummary.outOfBounds} 条风险）`],
                        ['dropEmpty', 'es-fix-drop-empty', `剔除空字幕条目（${importModal.preview.issueSummary.empty} 条）`],
                        ['dropDuplicates', 'es-fix-drop-dup', `剔除相邻重复字幕（${importModal.preview.issueSummary.duplicate} 条）`],
                      ] as const
                    ).map(([key, id, label]) => (
                      <label key={key} className="es-import-check-row is-warn">
                        <input
                          type="checkbox"
                          id={id}
                          checked={importModal.fixes[key]}
                          onChange={(e) =>
                            patchImportModal(
                              { fixes: { ...importModal.fixes, [key]: e.target.checked } },
                              true,
                            )
                          }
                        />
                        <span>{label}</span>
                      </label>
                    ))}
                  </div>

                  <div className="es-import-fix-preview" id="es-import-fix-preview" data-remaining-invalid={String(importModal.fixPreview?.remainingInvalid ?? 0)}>
                    修正后预计保留 {importModal.fixPreview?.cueCount ?? importModal.preview.rawCueCount} 条，减少{' '}
                    {importModal.fixPreview?.removedCount ?? 0} 条。
                    {(importModal.fixPreview?.remainingInvalid ?? 0) > 0 && (
                      <span className="es-import-warn-text" id="es-import-remaining-invalid">
                        {' '}仍有 {importModal.fixPreview?.remainingInvalid} 条无效时间，请勾选上方时间修正选项后再导入。
                      </span>
                    )}
                    {importModal.fixPreview?.appliedNotes.map((n, i) => (
                      <p key={i} className="es-import-note">{n}</p>
                    ))}
                  </div>
                </div>

                <details className="es-import-samples-box">
                  <summary>预览前 {Math.min(5, importModal.preview.sampleCues.length)} 条解析文本</summary>
                  <ul id="es-import-sample-cues" className="es-import-sample-list">
                    {importModal.preview.sampleCues.slice(0, 5).map((c) => (
                      <li key={c.id} data-cue-start={c.startSec}>
                        [{formatTimecode(c.startSec)} → {formatTimecode(c.endSec)}] {c.text}
                      </li>
                    ))}
                  </ul>
                </details>

                {importModal.error && (
                  <div className="es-sub-import-banner is-error" id="es-import-modal-error" role="alert">
                    <span className="es-sub-import-banner-text">{importModal.error}</span>
                  </div>
                )}
              </div>
              <footer className="es-project-modal-foot">
                <button
                  type="button"
                  className="es-button es-button-sm"
                  id="es-import-modal-cancel"
                  disabled={importModal.busy}
                  onClick={closeImportModal}
                >
                  取消
                </button>
                <button
                  type="button"
                  className={`es-button es-button-sm${importModal.mode === 'replace' ? ' es-project-delete-confirm-btn' : ' es-button-primary'}`}
                  id="es-import-modal-confirm"
                  disabled={
                    importModal.busy ||
                    (importModal.fixPreview !== null && importModal.fixPreview.remainingInvalid > 0)
                  }
                  onClick={() => void submitImport()}
                >
                  {importModal.busy
                    ? '正在写入轨道…'
                    : importModal.mode === 'replace'
                      ? '确认替换'
                      : '确认导入'}
                </button>
              </footer>
            </div>
          </div>,
          document.body,
        )}
    </aside>
  );
}
