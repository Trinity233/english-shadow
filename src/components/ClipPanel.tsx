import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { createPortal } from 'react-dom';
import {
  Crosshair,
  Download,
  Info,
  LogOut,
  Mic,
  MoreHorizontal,
  Pencil,
  Play,
  Plus,
  RotateCcw,
  Save,
  Scissors,
  SlidersHorizontal,
  Square,
  Trash2,
  X,
  ChevronDown,
  ChevronRight,
} from 'lucide-react';
import { api, errorText } from '../api';
import { menuOverlapsNativeVideo } from '../modules/contextMenuPosition';
import { useAppStore } from '../store';
import type { Recording } from '../types';
import { useClipStore } from '../modules/clipStore';
import { useRecordingStore } from '../modules/recordingStore';
import { useTimelineUiStore } from '../modules/timelineUiStore';
import { formatMinuteTimecode } from '../modules/playModeModel';
import { seekTo } from '../modules/playerController';
import {
  clipCardSummary,
  findRecordingTrack,
  formatCompactDuration,
  formatFullDateTime,
  formatRecordingTimeShort,
  recordingDisplayLabel,
  recordingNewButtonTitle,
} from '../modules/clipPanelViewModel';
import '../styles/clip-shortcut.css';

const INFO_TOOLTIP = [
  '快捷键与删除说明',
  '• 点击卡片仅选中片段，点播放图标进入跟读',
  '• C：新建学习片段（记起点后再按记终点）',
  '• V：录制录音新版本（5 秒倒计时）',
  '• 删除片段/录音为非破坏软删，可 Ctrl+Z 撤销；已删录音在下方「回收站」恢复',
].join('\n');

function DelayEditor({ clipId, rec }: { clipId: string; rec: Recording }) {
  const currentDelay = rec.delayMs ?? 0;
  const [draft, setDraft] = useState(String(currentDelay));
  const inputRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (document.activeElement !== inputRef.current) {
      setDraft(String(currentDelay));
    }
  }, [currentDelay, rec.recordingId]);

  const commit = () => {
    const n = Number(draft);
    if (!draft.trim() || !Number.isFinite(n)) {
      setDraft(String(currentDelay));
      return;
    }
    const clamped = Math.max(-2000, Math.min(2000, Math.round(n)));
    setDraft(String(clamped));
    if (clamped !== currentDelay) {
      void useClipStore.getState().updateRecordingDelayMs(clipId, rec.recordingId, clamped);
    }
  };

  return (
    <div
      className="es-clip-delay-row"
      title="延迟校准（-2000 ~ 2000 ms）：正值表示声音录得偏晚，回放时提前对齐画面；负值反之。回车或失焦生效。"
    >
      <span className="es-clip-delay-label">延迟 ms</span>
      <input
        ref={inputRef}
        type="number"
        id={`es-rec-delay-input-${rec.recordingId}`}
        className="es-input es-clip-delay-input"
        aria-label={`录音延迟校准 ${rec.recordingId}`}
        min={-2000}
        max={2000}
        step={10}
        value={draft}
        onClick={(e) => e.stopPropagation()}
        onChange={(e) => setDraft(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === 'Enter') {
            e.preventDefault();
            commit();
            (e.currentTarget as HTMLInputElement).blur();
          } else if (e.key === 'Escape') {
            e.stopPropagation();
            setDraft(String(currentDelay));
            (e.target as HTMLInputElement).blur();
          }
        }}
      />
    </div>
  );
}

interface FloatingMenuProps {
  id?: string;
  x: number;
  y: number;
  ariaLabel: string;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
}

/** 通过 Portal 挂到 body 的防裁剪固定定位菜单。 */
function FloatingMenu({ id, x, y, ariaLabel, onClose, children, footer }: FloatingMenuProps) {
  const ref = useRef<HTMLDivElement | null>(null);
  const [pos, setPos] = useState({ left: x, top: y });
  const [occludesNative, setOccludesNative] = useState(false);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    const w = el.offsetWidth || 200;
    const h = el.offsetHeight || 200;
    const left = Math.max(8, Math.min(x, window.innerWidth - w - 8));
    const top = Math.max(8, Math.min(y, window.innerHeight - h - 8));
    setPos((prev) => (prev.left === left && prev.top === top ? prev : { left, top }));
    const occ = menuOverlapsNativeVideo({ left, top, right: left + w, bottom: top + h });
    setOccludesNative((prev) => (prev === occ ? prev : occ));
  }, [x, y]);

  useEffect(() => {
    const onDown = (e: PointerEvent) => {
      const el = e.target as HTMLElement | null;
      if (!el) return;
      if (ref.current?.contains(el)) return;
      if (el.closest('[data-es-menu-trigger="1"]')) return;
      onClose();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return;
      const active = document.activeElement;
      if (active && active.tagName === 'INPUT' && ref.current?.contains(active)) return;
      e.preventDefault();
      e.stopPropagation();
      onClose();
    };
    const onBlur = () => onClose();
    window.addEventListener('pointerdown', onDown, true);
    window.addEventListener('keydown', onKey, true);
    window.addEventListener('blur', onBlur);
    return () => {
      window.removeEventListener('pointerdown', onDown, true);
      window.removeEventListener('keydown', onKey, true);
      window.removeEventListener('blur', onBlur);
    };
  }, [onClose]);

  return createPortal(
    <div
      ref={ref}
      id={id}
      role="menu"
      aria-label={ariaLabel}
      className="es-context-menu es-clip-menu"
      data-es-occludes-native={occludesNative ? '1' : undefined}
      style={{ left: `${pos.left}px`, top: `${pos.top}px` }}
      onContextMenu={(e) => e.preventDefault()}
      onPointerDown={(e) => e.stopPropagation()}
    >
      {children}
      {footer && (
        <>
          <div className="es-clip-menu-sep" role="separator" />
          <div className="es-clip-menu-footer" onClick={(e) => e.stopPropagation()}>
            {footer}
          </div>
        </>
      )}
    </div>,
    document.body,
  );
}

function ModalFrame({
  id,
  label,
  title,
  onClose,
  children,
  footer,
}: {
  id: string;
  label: string;
  title: string;
  onClose: () => void;
  children: ReactNode;
  footer: ReactNode;
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        onClose();
      }
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [onClose]);

  return createPortal(
    <div
      className="es-modal-backdrop es-clip-modal-backdrop"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        id={id}
        className="es-modal es-modal-small es-clip-modal"
        role="dialog"
        aria-modal="true"
        aria-label={label}
        onClick={(e) => e.stopPropagation()}
      >
        <header className="es-modal-head es-clip-modal-head">
          <h2>{title}</h2>
          <button type="button" className="es-icon-button" aria-label="关闭" onClick={onClose}>
            <X size={14} />
          </button>
        </header>
        <div className="es-modal-body es-clip-modal-body">{children}</div>
        <footer className="es-clip-modal-foot">{footer}</footer>
      </div>
    </div>,
    document.body,
  );
}

type MenuState =
  | { kind: 'panel'; x: number; y: number }
  | { kind: 'clip'; clipId: string; x: number; y: number }
  | { kind: 'rec'; clipId: string; recId: string; x: number; y: number };

/** 学习片段列表 + 当前选中片段录音版本详情（挂载于左侧栏「学习片段」页签）。 */
export function ClipPanel() {
  const project = useAppStore((s) => s.project);
  const selectedClipId = useAppStore((s) => s.selectedClipId);
  const selectedTrackId = useAppStore((s) => s.selectedTrackId);
  const playMode = useAppStore((s) => s.playMode);
  const activeClipId = useAppStore((s) => s.activeClipId);
  const voiceSource = useAppStore((s) => s.voiceSource);
  const selectClip = useAppStore((s) => s.selectClip);
  const selectTrack = useAppStore((s) => s.selectTrack);
  const enterClipFollow = useAppStore((s) => s.enterClipFollow);
  const exitClipMode = useAppStore((s) => s.exitClipMode);

  const markStage = useClipStore((s) => s.markState.stage);
  const pendingStart = useClipStore((s) => s.markState.pendingStart);
  const recPhase = useRecordingStore((s) => s.phase);
  const setClipEditTargetId = useTimelineUiStore((s) => s.setClipEditTargetId);

  const [menu, setMenu] = useState<MenuState | null>(null);
  const [showDeleted, setShowDeleted] = useState(false);
  const [deleteClipId, setDeleteClipId] = useState<string | null>(null);
  const [purgeTarget, setPurgeTarget] = useState<{ clipId: string; recId: string } | null>(null);
  const [purgeBusy, setPurgeBusy] = useState(false);
  const [renameTarget, setRenameTarget] = useState<{ clipId: string; recId: string } | null>(null);
  const [renameDraft, setRenameDraft] = useState('');
  const [exportingRecId, setExportingRecId] = useState<string | null>(null);

  const closeMenu = useCallback(() => setMenu(null), []);
  const closeDeleteModal = useCallback(() => setDeleteClipId(null), []);
  const closePurgeModal = useCallback(() => {
    if (!purgeBusy) setPurgeTarget(null);
  }, [purgeBusy]);
  const closeRenameModal = useCallback(() => setRenameTarget(null), []);

  const clips = project
    ? project.clips.map((c, idx) => ({ clip: c, idx })).sort((a, b) => a.clip.startSec - b.clip.startSec)
    : [];
  const selectedEntry = project ? clips.find((e) => e.clip.clipId === selectedClipId) ?? null : null;
  const selectedClip = selectedEntry?.clip ?? null;
  const selectedClipName = selectedEntry
    ? clipCardSummary(selectedClip!, selectedEntry.idx).name
    : '';

  const openClipMenu = (clipId: string, x: number, y: number) => {
    setMenu((prev) =>
      prev?.kind === 'clip' && prev.clipId === clipId && prev.x === x && prev.y === y
        ? null
        : { kind: 'clip', clipId, x, y },
    );
  };

  const openRecMenu = (clipId: string, recId: string, x: number, y: number) => {
    setMenu((prev) =>
      prev?.kind === 'rec' && prev.recId === recId && prev.x === x && prev.y === y
        ? null
        : { kind: 'rec', clipId, recId, x, y },
    );
  };

  const openRenameForRec = (clipId: string, recId: string) => {
    const p = useAppStore.getState().project;
    const trk = p ? findRecordingTrack(p.tracks, recId) : undefined;
    setRenameDraft(trk?.label?.trim() ?? '');
    setRenameTarget({ clipId, recId });
  };

  const confirmRename = async () => {
    if (!renameTarget) return;
    const { recId } = renameTarget;
    const p = useAppStore.getState().project;
    const trk = p ? findRecordingTrack(p.tracks, recId) : undefined;
    if (!trk) {
      useAppStore.getState().pushToast('error', '未找到该录音对应的音轨，无法重命名');
      setRenameTarget(null);
      return;
    }
    const label = renameDraft.trim();
    setRenameTarget(null);
    await useClipStore.getState().renameTrackById(trk.trackId, label);
  };

  const exportRecording = async (clipId: string, recId: string) => {
    if (exportingRecId) return;
    const pid = useAppStore.getState().project?.projectId ?? project?.projectId;
    if (!pid) return;
    setExportingRecId(recId);
    try {
      const savedPath = await api.exportClipRecording(pid, recId);
      if (savedPath) {
        useAppStore.getState().pushToast('info', `已导出录音：${savedPath}`);
        void api.logEvent('INFO', `recording 导出 WAV clipId=${clipId} recordingId=${recId}`);
      }
    } catch (err) {
      useAppStore.getState().pushToast('error', `导出录音失败：${errorText(err)}`);
    } finally {
      setExportingRecId(null);
    }
  };

  const confirmPurge = async () => {
    if (!purgeTarget || purgeBusy) return;
    const { clipId, recId } = purgeTarget;
    const pid = project?.projectId;
    if (!pid) {
      setPurgeTarget(null);
      return;
    }
    setPurgeBusy(true);
    try {
      const updated = await api.permanentlyDeleteClipRecording(pid, clipId, recId, true);
      useAppStore.getState().applyServerProjectPreservingPlayback(updated);
      // WAV 已移入 Windows 系统回收站且 project.json 引用已移除：必须清空本地内存撤销栈，
      // 防止 Ctrl+Z 将撤销快照回滚到引用已不存在的 WAV 文件而产生悬空记录。
      useClipStore.getState().resetLocalHistoryForProjectSwitch();
      useAppStore.getState().pushToast('info', '已彻底删除录音记录，文件已送入 Windows 系统回收站');
      setPurgeTarget(null);
    } catch (err) {
      useAppStore.getState().pushToast('error', `彻底删除失败：${errorText(err)}`);
      setPurgeTarget(null);
    } finally {
      setPurgeBusy(false);
    }
  };

  const menuClip = (() => {
    if (!project || !menu) return null;
    const id = menu.kind === 'clip' ? menu.clipId : menu.kind === 'panel' ? selectedClipId : null;
    return id ? project.clips.find((c) => c.clipId === id) ?? null : null;
  })();

  const menuRecEntry = (() => {
    if (!menu || menu.kind !== 'rec') return null;
    const clip = project?.clips.find((c) => c.clipId === menu.clipId);
    const rec = clip?.recordings.find((r) => r.recordingId === menu.recId && !r.deletedAt);
    return clip && rec ? { clip, rec } : null;
  })();

  const renameCurrentLabel = renameTarget
    ? (() => {
        const p = project;
        const trk = p ? findRecordingTrack(p.tracks, renameTarget.recId) : undefined;
        return trk?.label?.trim() || '';
      })()
    : '';

  return (
    <aside className="es-pane es-clip-panel" id="es-clip-list-panel" aria-label="学习片段列表">
      <header className="es-pane-header es-clip-panel-head">
        <span className="es-clip-head-left">
          <Scissors size={14} className="es-clip-head-icon" />
          <span className="es-clip-head-title">学习片段</span>
          <span className="es-clip-count-badge">{clips.length}</span>
        </span>
        <span className="es-clip-head-actions">
          <span
            className="es-clip-info-wrap"
            id="es-clip-info-icon"
            title={INFO_TOOLTIP}
            role="img"
            aria-label="片段说明与快捷键"
          >
            <Info size={14} className="es-clip-info-icon" />
          </span>
          <button
            type="button"
            id="es-clip-list-new"
            className="es-icon-button es-clip-icon-btn"
            title="新建学习片段（C）"
            aria-label="新建学习片段"
            onClick={() => useClipStore.getState().markByCKey()}
          >
            <Plus size={14} />
          </button>
          <button
            type="button"
            id="es-clip-more-btn"
            className="es-icon-button es-clip-icon-btn"
            data-es-menu-trigger="1"
            title="更多操作"
            aria-label="更多操作"
            aria-expanded={menu?.kind === 'panel'}
            onClick={(e) => {
              const r = e.currentTarget.getBoundingClientRect();
              setMenu((prev) =>
                prev?.kind === 'panel'
                  ? null
                  : { kind: 'panel', x: r.left, y: r.bottom + 4 },
              );
            }}
          >
            <MoreHorizontal size={14} />
          </button>
        </span>
      </header>

      <div className="es-clip-list-scroll">
        {markStage === 'startSet' && (
          <div
            className="es-clip-mark-banner"
            id="es-clip-mark-banner"
            data-pending-start={pendingStart ?? ''}
          >
            <span className="es-clip-mark-text">
              起点 {formatMinuteTimecode(pendingStart ?? 0)}，再按 C 记终点
            </span>
            <button
              type="button"
              className="es-clip-mark-cancel"
              title="取消已记录的起点"
              aria-label="取消起点"
              onClick={() => useClipStore.getState().resetMarkState()}
            >
              <X size={12} />
            </button>
          </div>
        )}

        {!project && <div className="es-clip-empty-note">请先打开视频项目</div>}

        {project && clips.length === 0 && (
          <div className="es-clip-empty-note" id="es-clip-list-empty">
            暂无学习片段（按 C 记起点、再按 C 记终点）
          </div>
        )}

        {project && (
          <ul className="es-clip-items" id="es-clip-items" role="list">
            {clips.map(({ clip: c, idx }) => {
              const isSel = c.clipId === selectedClipId;
              const summary = clipCardSummary(c, idx);
              const isFollowing = playMode === 'clip' && activeClipId === c.clipId;
              return (
                <li
                  key={c.clipId}
                  role="listitem"
                  id={`es-clip-item-${c.clipId}`}
                  data-clip-id={c.clipId}
                  data-duration={summary.durationSec.toFixed(2)}
                  data-selected={isSel ? 'true' : 'false'}
                  className={`es-clip-card${isSel ? ' is-active' : ''}${isFollowing ? ' is-following' : ''}`}
                  title={`${summary.name}（点击选中，右键更多操作）`}
                  onClick={() => selectClip(c.clipId)}
                  onContextMenu={(e) => {
                    e.preventDefault();
                    e.stopPropagation();
                    selectClip(c.clipId);
                    setMenu({ kind: 'clip', clipId: c.clipId, x: e.clientX, y: e.clientY });
                  }}
                >
                  <div className="es-clip-card-row1">
                    <span className="es-clip-card-name">{summary.name}</span>
                    <span className="es-clip-rec-count" title={`${summary.recCount} 个录音版本`}>
                      <Mic size={11} />
                      <span className="es-clip-rec-count-num">{summary.recCount}</span>
                    </span>
                  </div>
                  <div className="es-clip-card-row2">
                    <span className="es-clip-card-time es-mono">{summary.rangeText}</span>
                    <span
                      className="es-clip-card-dur es-mono"
                      title={summary.durationTitle}
                      data-duration-sec={summary.durationSec.toFixed(2)}
                    >
                      {summary.durationText}
                    </span>
                  </div>
                  <div className="es-clip-card-actions" onClick={(e) => e.stopPropagation()}>
                    <button
                      type="button"
                      id={`es-clip-play-${c.clipId}`}
                      className="es-icon-button es-clip-icon-btn"
                      title="进入片段跟读（从片段起点播放）"
                      aria-label="进入片段跟读（从片段起点播放）"
                      onClick={() => enterClipFollow(c.clipId, undefined, true)}
                    >
                      <Play size={13} />
                    </button>
                    <button
                      type="button"
                      id={`es-clip-edit-${c.clipId}`}
                      className="es-icon-button es-clip-icon-btn"
                      title="修改片段起止时间"
                      aria-label="修改片段起止时间"
                      onClick={() => setClipEditTargetId(c.clipId)}
                    >
                      <SlidersHorizontal size={13} />
                    </button>
                    <button
                      type="button"
                      id={`es-clip-menu-btn-${c.clipId}`}
                      className="es-icon-button es-clip-icon-btn"
                      data-es-menu-trigger="1"
                      title="更多片段操作"
                      aria-label="更多片段操作"
                      aria-expanded={menu?.kind === 'clip' && menu.clipId === c.clipId}
                      onClick={(e) => {
                        const r = e.currentTarget.getBoundingClientRect();
                        openClipMenu(c.clipId, r.left, r.bottom + 4);
                      }}
                    >
                      <MoreHorizontal size={14} />
                    </button>
                  </div>
                </li>
              );
            })}
          </ul>
        )}
      </div>

      {project && selectedClip && selectedEntry && (
        <section className="es-clip-rec-section" id="es-clip-rec-section" aria-label="选中片段录音版本">
          <div className="es-clip-rec-head">
            <span className="es-clip-rec-head-left">
              <Mic size={13} className="es-clip-head-icon" />
              <span className="es-clip-rec-title">录音版本</span>
              <span className="es-clip-rec-clip-name" title={selectedClipName}>
                {selectedClipName}
              </span>
            </span>
            <span className="es-clip-rec-head-actions">
              {playMode === 'clip' && activeClipId === selectedClip.clipId && (
                <button
                  type="button"
                  id="es-rec-exit-clip-btn"
                  className="es-icon-button es-clip-icon-btn"
                  title="退出片段跟读"
                  aria-label="退出片段跟读"
                  onClick={() => exitClipMode()}
                >
                  <LogOut size={13} />
                </button>
              )}
              <button
                type="button"
                id="es-rec-new-btn"
                className={`es-icon-button es-clip-icon-btn${recPhase !== 'idle' ? ' is-rec-phase' : ''}`}
                title={recordingNewButtonTitle(recPhase)}
                aria-label={recordingNewButtonTitle(recPhase)}
                onClick={() => useRecordingStore.getState().startOrToggleByV()}
              >
                <Mic size={14} />
              </button>
            </span>
          </div>

          <div className="es-clip-rec-scroll">
            {selectedClip.voiceGroupDeleted && (
              <div className="es-clip-mini-hint">人声素材组已删除（可 Ctrl+Z 撤销）</div>
            )}

            <ul className="es-clip-rec-list" id="es-clip-rec-list" role="list">
              {selectedClip.recordings
                .filter((r) => !r.deletedAt)
                .map((rec, i) => {
                  const trk = findRecordingTrack(project.tracks, rec.recordingId);
                  const label = recordingDisplayLabel(project.tracks, rec.recordingId, i);
                  const isVoiceActive =
                    playMode === 'clip' &&
                    activeClipId === selectedClip.clipId &&
                    voiceSource === rec.recordingId;
                  const isTrackSel = Boolean(trk && selectedTrackId === trk.trackId);
                  const highlight = isVoiceActive || isTrackSel;
                  const fullCreated = formatFullDateTime(rec.createdAt);
                  return (
                    <li
                      key={rec.recordingId}
                      role="listitem"
                      id={`es-rec-item-${rec.recordingId}`}
                      data-recording-id={rec.recordingId}
                      data-created-at={rec.createdAt}
                      className={`es-rec-item${highlight ? ' is-active' : ''}`}
                      onClick={() => {
                        if (trk) selectTrack(trk.trackId);
                      }}
                      onContextMenu={(e) => {
                        e.preventDefault();
                        e.stopPropagation();
                        setMenu({
                          kind: 'rec',
                          clipId: selectedClip.clipId,
                          recId: rec.recordingId,
                          x: e.clientX,
                          y: e.clientY,
                        });
                      }}
                    >
                      <button
                        type="button"
                        id={`es-rec-play-${rec.recordingId}`}
                        className="es-icon-button es-clip-icon-btn es-rec-play-btn"
                        title="试听此录音 + 背景声"
                        aria-label="试听此录音 + 背景声"
                        onClick={(e) => {
                          e.stopPropagation();
                          enterClipFollow(selectedClip.clipId, rec.recordingId, true);
                        }}
                      >
                        <Play size={13} />
                      </button>
                      <div className="es-rec-item-main">
                        <div className="es-rec-item-top">
                          <span className="es-rec-item-name" title={label}>
                            {label}
                          </span>
                          <span className="es-rec-item-dur es-mono" title={`录音时长 ${(rec.durationSec ?? 0).toFixed(2)} 秒`}>
                            {formatCompactDuration(rec.durationSec)}
                          </span>
                        </div>
                        <div
                          className="es-rec-created-at es-clip-hide-narrow"
                          title={fullCreated}
                          data-created-at={rec.createdAt}
                        >
                          {formatRecordingTimeShort(rec.createdAt)}
                        </div>
                      </div>
                      <button
                        type="button"
                        id={`es-rec-more-btn-${rec.recordingId}`}
                        className="es-icon-button es-clip-icon-btn es-rec-more-btn"
                        data-es-menu-trigger="1"
                        title="更多录音操作"
                        aria-label="更多录音操作"
                        aria-expanded={
                          menu?.kind === 'rec' && menu.recId === rec.recordingId
                        }
                        onClick={(e) => {
                          e.stopPropagation();
                          const r = e.currentTarget.getBoundingClientRect();
                          openRecMenu(selectedClip.clipId, rec.recordingId, r.left, r.bottom + 4);
                        }}
                      >
                        <MoreHorizontal size={14} />
                      </button>
                    </li>
                  );
                })}
            </ul>

            {selectedClip.recordings.every((r) => Boolean(r.deletedAt)) && (
              <div className="es-clip-rec-empty" id="es-clip-rec-empty">
                <Mic size={20} className="es-clip-empty-mic" />
                <span className="es-clip-rec-empty-main">暂无录音</span>
                <span className="es-clip-rec-empty-sub">按 V 开始录制</span>
              </div>
            )}

            {selectedClip.recordings.some((r) => Boolean(r.deletedAt)) && (
              <div className="es-clip-deleted-box" id="es-rec-deleted-section">
                <button
                  type="button"
                  id="es-btn-toggle-deleted-recs"
                  className="es-clip-deleted-toggle"
                  aria-expanded={showDeleted}
                  data-expanded={showDeleted}
                  onClick={() => setShowDeleted((v) => !v)}
                >
                  <Trash2 size={13} />
                  <span className="es-clip-deleted-toggle-text">
                    回收站 · {selectedClip.recordings.filter((r) => Boolean(r.deletedAt)).length}
                  </span>
                  {showDeleted ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
                </button>
                {showDeleted && (
                  <ul className="es-clip-deleted-list" role="list">
                    {selectedClip.recordings
                      .filter((r) => Boolean(r.deletedAt))
                      .map((rec) => {
                        const trkLabel = project.tracks
                          .find((t) => t.kind === 'recording' && t.recordingId === rec.recordingId)
                          ?.label?.trim();
                        const shortName = trkLabel || `录音 ${rec.recordingId.slice(-4)}`;
                        return (
                          <li
                            key={rec.recordingId}
                            className="es-rec-deleted-item"
                            data-recording-id={rec.recordingId}
                          >
                            <span className="es-rec-deleted-meta" title={`已删除 ${formatFullDateTime(rec.deletedAt!)}`}>
                              <span className="es-rec-deleted-name">{shortName}</span>
                              <span className="es-rec-deleted-dur es-mono">
                                {formatCompactDuration(rec.durationSec)}
                              </span>
                            </span>
                            <span className="es-rec-deleted-actions">
                              <button
                                type="button"
                                id={`es-rec-restore-${rec.recordingId}`}
                                className="es-icon-button es-clip-icon-btn"
                                title="恢复此录音版本"
                                aria-label="恢复此录音版本"
                                onClick={() =>
                                  void useClipStore
                                    .getState()
                                    .restoreRecordingById(selectedClip.clipId, rec.recordingId)
                                }
                              >
                                <RotateCcw size={13} />
                              </button>
                              <button
                                type="button"
                                id={`es-rec-purge-${rec.recordingId}`}
                                className="es-icon-button es-clip-icon-btn es-clip-danger-icon"
                                title="彻底删除（移入 Windows 系统回收站）"
                                aria-label="彻底删除（移入 Windows 系统回收站）"
                                onClick={() =>
                                  setPurgeTarget({
                                    clipId: selectedClip.clipId,
                                    recId: rec.recordingId,
                                  })
                                }
                              >
                                <Trash2 size={13} />
                              </button>
                            </span>
                          </li>
                        );
                      })}
                  </ul>
                )}
              </div>
            )}
          </div>
        </section>
      )}

      {menu?.kind === 'panel' && (
        <FloatingMenu id="es-clip-panel-menu" x={menu.x} y={menu.y} ariaLabel="学习片段更多操作" onClose={closeMenu}>
          <button
            type="button"
            role="menuitem"
            id="es-clip-menu-new"
            className="es-clip-menu-item"
            onClick={() => {
              closeMenu();
              useClipStore.getState().markByCKey();
            }}
          >
            <Plus size={13} />
            <span>新建学习片段（C）</span>
          </button>
          <button
            type="button"
            role="menuitem"
            id="es-clip-menu-export-video"
            className="es-clip-menu-item"
            onClick={() => {
              closeMenu();
              window.dispatchEvent(new CustomEvent('es:open-export'));
            }}
          >
            <Download size={13} />
            <span>导出视频（Ctrl+M）</span>
          </button>
          <button
            type="button"
            role="menuitem"
            id="es-clip-menu-seek-selected"
            className="es-clip-menu-item"
            disabled={!selectedClip}
            onClick={() => {
              if (!selectedClip) return;
              closeMenu();
              selectClip(selectedClip.clipId);
              seekTo(selectedClip.startSec);
            }}
          >
            <Crosshair size={13} />
            <span>定位选中片段起点</span>
          </button>
        </FloatingMenu>
      )}

      {menu?.kind === 'clip' && menuClip && (
        <FloatingMenu id="es-clip-context-menu" x={menu.x} y={menu.y} ariaLabel="片段操作菜单" onClose={closeMenu}>
          <button
            type="button"
            role="menuitem"
            id={`es-clip-menu-follow-${menuClip.clipId}`}
            className="es-clip-menu-item"
            onClick={() => {
              closeMenu();
              enterClipFollow(menuClip.clipId, undefined, true);
            }}
          >
            <Play size={13} />
            <span>进入片段跟读</span>
          </button>
          <button
            type="button"
            role="menuitem"
            id={`es-clip-menu-exit-${menuClip.clipId}`}
            className="es-clip-menu-item"
            disabled={!(playMode === 'clip' && activeClipId === menuClip.clipId)}
            onClick={() => {
              closeMenu();
              exitClipMode();
            }}
          >
            <Square size={13} />
            <span>退出片段</span>
          </button>
          <button
            type="button"
            role="menuitem"
            id={`es-clip-menu-edit-${menuClip.clipId}`}
            className="es-clip-menu-item"
            onClick={() => {
              closeMenu();
              setClipEditTargetId(menuClip.clipId);
            }}
          >
            <SlidersHorizontal size={13} />
            <span>修改起止时间</span>
          </button>
          <button
            type="button"
            role="menuitem"
            id={`es-clip-menu-seek-${menuClip.clipId}`}
            className="es-clip-menu-item"
            onClick={() => {
              closeMenu();
              selectClip(menuClip.clipId);
              seekTo(menuClip.startSec);
            }}
          >
            <Crosshair size={13} />
            <span>定位到片段起点</span>
          </button>
          <button
            type="button"
            role="menuitem"
            id={`es-clip-menu-save-${menuClip.clipId}`}
            className="es-clip-menu-item"
            onClick={() => {
              const cid = menuClip.clipId;
              closeMenu();
              void useClipStore.getState().saveClip(cid);
            }}
          >
            <Save size={13} />
            <span>保存学习片段</span>
          </button>
          <div className="es-clip-menu-sep" role="separator" />
          <button
            type="button"
            role="menuitem"
            id={`es-clip-delete-${menuClip.clipId}`}
            className="es-clip-menu-item is-danger"
            onClick={() => {
              const cid = menuClip.clipId;
              closeMenu();
              setDeleteClipId(cid);
            }}
          >
            <Trash2 size={13} />
            <span>删除学习片段</span>
          </button>
        </FloatingMenu>
      )}

      {menu?.kind === 'rec' && menuRecEntry && (
        <FloatingMenu
          id="es-rec-context-menu"
          x={menu.x}
          y={menu.y}
          ariaLabel="录音操作菜单"
          onClose={closeMenu}
          footer={
            <DelayEditor clipId={menuRecEntry.clip.clipId} rec={menuRecEntry.rec} />
          }
        >
          <button
            type="button"
            role="menuitem"
            id={`es-rec-menu-rename-${menuRecEntry.rec.recordingId}`}
            className="es-clip-menu-item"
            onClick={() => {
              const { clip, rec } = menuRecEntry;
              closeMenu();
              openRenameForRec(clip.clipId, rec.recordingId);
            }}
          >
            <Pencil size={13} />
            <span>重命名</span>
          </button>
          <button
            type="button"
            role="menuitem"
            id={`es-rec-menu-play-${menuRecEntry.rec.recordingId}`}
            className="es-clip-menu-item"
            onClick={() => {
              const { clip, rec } = menuRecEntry;
              closeMenu();
              enterClipFollow(clip.clipId, rec.recordingId, true);
            }}
          >
            <Play size={13} />
            <span>播放</span>
          </button>
          <button
            type="button"
            role="menuitem"
            id={`es-rec-del-${menuRecEntry.rec.recordingId}`}
            className="es-clip-menu-item is-danger"
            onClick={() => {
              const { clip, rec } = menuRecEntry;
              closeMenu();
              void useClipStore.getState().deleteRecordingById(clip.clipId, rec.recordingId);
            }}
          >
            <Trash2 size={13} />
            <span>删除</span>
          </button>
          <button
            type="button"
            role="menuitem"
            id={`es-rec-menu-export-${menuRecEntry.rec.recordingId}`}
            className="es-clip-menu-item"
            disabled={exportingRecId === menuRecEntry.rec.recordingId}
            onClick={() => {
              const { clip, rec } = menuRecEntry;
              closeMenu();
              void exportRecording(clip.clipId, rec.recordingId);
            }}
          >
            <Download size={13} />
            <span>导出单独录音</span>
          </button>
        </FloatingMenu>
      )}

      {deleteClipId && (
        <ModalFrame
          id="es-clip-delete-confirm-modal"
          label="删除学习片段确认"
          title="删除学习片段"
          onClose={closeDeleteModal}
          footer={
            <>
              <button
                type="button"
                id="es-clip-cancel-delete-btn"
                className="es-button es-button-sm"
                onClick={closeDeleteModal}
              >
                取消
              </button>
              <button
                type="button"
                id="es-clip-confirm-delete-btn"
                className="es-button es-button-sm es-btn-danger"
                onClick={() => {
                  const cid = deleteClipId;
                  setDeleteClipId(null);
                  void useClipStore.getState().deleteClipById(cid);
                }}
              >
                确认删除
              </button>
            </>
          }
        >
          <p className="es-clip-modal-text">
            确定删除「{project?.clips.find((c) => c.clipId === deleteClipId)?.label || deleteClipId}」吗？
          </p>
          <p className="es-clip-modal-subtext">删除为非破坏操作，可通过 Ctrl+Z 撤销。</p>
        </ModalFrame>
      )}

      {renameTarget && (
        <ModalFrame
          id="es-rec-rename-modal"
          label="重命名录音"
          title="重命名录音"
          onClose={closeRenameModal}
          footer={
            <>
              <button
                type="button"
                id="es-rec-rename-cancel"
                className="es-button es-button-sm"
                onClick={closeRenameModal}
              >
                取消
              </button>
              <button
                type="button"
                id="es-rec-rename-confirm"
                className="es-button es-button-sm es-button-primary"
                onClick={() => void confirmRename()}
              >
                确认
              </button>
            </>
          }
        >
          <label className="es-clip-modal-label" htmlFor="es-rec-rename-input">
            录音名称（留空恢复默认名称）
          </label>
          <input
            id="es-rec-rename-input"
            className="es-input es-clip-rename-input"
            value={renameDraft}
            placeholder={renameCurrentLabel || '输入录音名称'}
            autoFocus
            onFocus={(e) => e.currentTarget.select()}
            onChange={(e) => setRenameDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') {
                e.preventDefault();
                void confirmRename();
              }
            }}
          />
        </ModalFrame>
      )}

      {purgeTarget && (
        <ModalFrame
          id="es-purge-confirm-modal"
          label="彻底删除录音确认"
          title="彻底删除录音"
          onClose={closePurgeModal}
          footer={
            <>
              <button
                type="button"
                id="es-purge-cancel-btn"
                className="es-button es-button-sm"
                disabled={purgeBusy}
                onClick={closePurgeModal}
              >
                取消
              </button>
              <button
                type="button"
                id="es-purge-confirm-btn"
                className="es-button es-button-sm es-btn-danger"
                disabled={purgeBusy}
                onClick={() => void confirmPurge()}
              >
                {purgeBusy ? '处理中…' : '确认彻底删除'}
              </button>
            </>
          }
        >
          <p className="es-clip-modal-text">
            将从项目中彻底移除该录音记录，文件移入 Windows 系统回收站（普通删除仍保留在项目目录；此操作不可通过软件 Ctrl+Z 撤销）
          </p>
        </ModalFrame>
      )}
    </aside>
  );
}
