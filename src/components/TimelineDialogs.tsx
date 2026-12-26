import { useEffect, useRef, useState } from 'react';
import { Save, X } from 'lucide-react';
import { useAppStore } from '../store';
import { useClipStore } from '../modules/clipStore';
import { useTimelineUiStore, type InfoDialogData } from '../modules/timelineUiStore';
import { formatMinuteTimecode } from '../modules/playModeModel';
import { parseTimecode } from '../utils/format';

/** 修改起止时间弹出对话框：支持单侧 blur/Enter 独立提交（不互读草稿）与显式「保存学习片段」整体校验保存。 */
export function ClipBoundsDialog() {
  const targetId = useTimelineUiStore((s) => s.clipEditTargetId);
  const setTargetId = useTimelineUiStore((s) => s.setClipEditTargetId);
  const project = useAppStore((s) => s.project);
  const clipStore = useClipStore();
  const pushToast = useAppStore((s) => s.pushToast);

  const clip = project?.clips.find((c) => c.clipId === targetId) ?? null;
  const [startText, setStartText] = useState('');
  const [endText, setEndText] = useState('');
  const sRef = useRef<HTMLInputElement | null>(null);
  const eRef = useRef<HTMLInputElement | null>(null);

  useEffect(() => {
    if (!clip) return;
    if (document.activeElement !== sRef.current) setStartText(formatMinuteTimecode(clip.startSec));
    if (document.activeElement !== eRef.current) setEndText(formatMinuteTimecode(clip.endSec));
  }, [clip?.clipId, clip?.startSec, clip?.endSec]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!clip || !targetId) return null;

  const close = () => setTargetId(null);

  const commitOneSide = async (side: 'start' | 'end', raw: string) => {
    const fresh = useAppStore.getState().project?.clips.find((c) => c.clipId === targetId);
    if (!fresh) return;
    const parsed = parseTimecode(raw);
    const s = side === 'start' && parsed !== null ? parsed : fresh.startSec;
    const e = side === 'end' && parsed !== null ? parsed : fresh.endSec;
    if (parsed === null || !(e > s)) {
      pushToast('error', `片段${side === 'start' ? '起点' : '终点'}无效：须为 MM:SS.d 且终点大于起点`);
      if (side === 'start') setStartText(formatMinuteTimecode(fresh.startSec));
      else setEndText(formatMinuteTimecode(fresh.endSec));
      return;
    }
    if (side === 'start') setStartText(formatMinuteTimecode(s));
    else setEndText(formatMinuteTimecode(e));
    if (s !== fresh.startSec || e !== fresh.endSec) {
      await clipStore.updateBounds(fresh.clipId, s, e);
    }
  };

  const saveAll = async () => {
    const s = parseTimecode(startText);
    const e = parseTimecode(endText);
    if (s === null || e === null || !(e > s) || e - s < 0.5) {
      pushToast('error', '请检查起止时间：格式 MM:SS.d，且终点须至少比起点多 0.5 秒');
      return;
    }
    const ok = await clipStore.updateBounds(clip.clipId, s, e);
    if (ok) {
      await clipStore.saveClip(clip.clipId);
      close();
    }
  };

  return (
    <div className="es-modal-backdrop" onClick={close}>
      <div
        className="es-modal es-modal-small"
        id="es-clip-bounds-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="修改学习片段起止时间"
        data-clip-id={clip.clipId}
        onClick={(e) => e.stopPropagation()}
      >
        <header className="es-modal-head">
          <h2>修改起止时间 · {clip.label || '学习片段'}</h2>
          <button type="button" className="es-icon-button" aria-label="关闭" onClick={close}>
            <X size={15} />
          </button>
        </header>
        <div className="es-modal-body">
          <div className="es-field es-row">
            <label htmlFor="es-clip-start-input">起点</label>
            <input
              ref={sRef}
              id="es-clip-start-input"
              className="es-input"
              aria-label="片段起点时间码"
              value={startText}
              onChange={(e) => setStartText(e.target.value)}
              onBlur={(e) => void commitOneSide('start', e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault();
                  (e.target as HTMLInputElement).blur();
                }
              }}
            />
            <label htmlFor="es-clip-end-input">终点</label>
            <input
              ref={eRef}
              id="es-clip-end-input"
              className="es-input"
              aria-label="片段终点时间码"
              value={endText}
              onChange={(e) => setEndText(e.target.value)}
              onBlur={(e) => void commitOneSide('end', e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault();
                  (e.target as HTMLInputElement).blur();
                }
              }}
            />
          </div>
          <p className="es-hint es-clip-bounds-duration" id="es-clip-bounds-duration">
            当前片段时长：{(() => {
              const s = parseTimecode(startText);
              const e = parseTimecode(endText);
              const dur = s !== null && e !== null && e > s ? e - s : Math.max(0, clip.endSec - clip.startSec);
              return `${dur.toFixed(2)} 秒`;
            })()}
          </p>
          <p className="es-hint">格式为 MM:SS.d（如 05:16.5）。单框失焦/回车可单独生效；点击「保存学习片段」整体保存并写入项目文件。</p>
          <div className="es-row es-row-end">
            <button type="button" className="es-button" onClick={close}>
              关闭
            </button>
            <button
              type="button"
              id="es-btn-save-clip-bounds"
              className="es-button es-button-primary"
              onClick={() => void saveAll()}
            >
              <Save size={14} /> 保存学习片段
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

/** 录音/音轨重命名对话框。 */
export function RenameTrackDialog() {
  const targetId = useTimelineUiStore((s) => s.renameTrackTargetId);
  const setTargetId = useTimelineUiStore((s) => s.setRenameTrackTargetId);
  const project = useAppStore((s) => s.project);
  const clipStore = useClipStore();
  const track = project?.tracks.find((t) => t.trackId === targetId && !t.deletedAt) ?? null;
  const [label, setLabel] = useState('');

  useEffect(() => {
    if (!track) return;
    const recIdx =
      track.kind === 'recording' && project
        ? project.tracks.filter((t) => t.kind === 'recording' && !t.deletedAt).findIndex((t) => t.trackId === track.trackId) + 1
        : 0;
    const fallback =
      track.kind === 'recording'
        ? `我的录音 ${String(Math.max(1, recIdx)).padStart(2, '0')}`
        : track.kind === 'originalVoice'
          ? '原始人声'
          : track.kind === 'background'
            ? '背景声'
            : track.kind;
    setLabel(track.label ?? fallback);
  }, [track?.trackId]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!targetId || !track) return null;
  const close = () => setTargetId(null);
  const submit = async () => {
    const ok = await clipStore.renameTrackById(track.trackId, label);
    if (ok) close();
  };

  return (
    <div className="es-modal-backdrop" onClick={close}>
      <div
        className="es-modal es-modal-small"
        id="es-rename-track-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="重命名音轨"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="es-modal-head">
          <h2>重命名音轨</h2>
          <button type="button" className="es-icon-button" aria-label="关闭" onClick={close}>
            <X size={15} />
          </button>
        </header>
        <div className="es-modal-body">
          <div className="es-field">
            <label htmlFor="es-rename-track-input">显示名称（留空恢复默认名称）</label>
            <input
              id="es-rename-track-input"
              className="es-input"
              value={label}
              autoFocus
              maxLength={60}
              onChange={(e) => setLabel(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === 'Enter') {
                  e.preventDefault();
                  void submit();
                }
              }}
            />
          </div>
          <div className="es-row es-row-end">
            <button type="button" className="es-button" id="es-btn-cancel-rename-track" onClick={close}>
              取消
            </button>
            <button
              type="button"
              className="es-button es-button-primary"
              id="es-btn-confirm-rename-track"
              onClick={() => void submit()}
            >
              确定
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

/** 通用信息查看弹窗（音轨信息、分离信息、录音信息）。 */
export function InfoDialog({ data, onClose }: { data: InfoDialogData | null; onClose: () => void }) {
  useEffect(() => {
    if (!data) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [data, onClose]);

  if (!data) return null;
  return (
    <div className="es-modal-backdrop" onClick={onClose}>
      <div
        className="es-modal es-modal-small"
        id="es-info-dialog"
        role="dialog"
        aria-modal="true"
        aria-label={data.title}
        onClick={(e) => e.stopPropagation()}
      >
        <header className="es-modal-head">
          <h2>{data.title}</h2>
          <button type="button" className="es-icon-button" aria-label="关闭" id="es-btn-close-info-dialog" onClick={onClose}>
            <X size={15} />
          </button>
        </header>
        <div className="es-modal-body">
          {data.subtitle && <p className="es-modal-note">{data.subtitle}</p>}
          <table className="es-table" id="es-info-dialog-table">
            <tbody>
              {data.rows.map((r, i) => (
                <tr key={`${r.label}-${i}`}>
                  <td className="es-info-key">{r.label}</td>
                  <td className="es-mono es-info-val">{r.value}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

/** 调整时间轴显示范围弹出面板（替代原常驻视口范围滑块，有独立精确时间输入价值）。 */
export function AdjustRangePopover({
  viewStart,
  viewEnd,
  totalDur,
  onApply,
}: {
  viewStart: number;
  viewEnd: number;
  totalDur: number;
  onApply: (s: number, e: number) => void;
}) {
  const open = useTimelineUiStore((s) => s.adjustRangeOpen);
  const setOpen = useTimelineUiStore((s) => s.setAdjustRangeOpen);
  const pushToast = useAppStore((s) => s.pushToast);
  const [sText, setSText] = useState('');
  const [eText, setEText] = useState('');
  const ref = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    setSText(formatMinuteTimecode(viewStart));
    setEText(formatMinuteTimecode(viewEnd));
  }, [open, viewStart, viewEnd]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: PointerEvent) => {
      const t = e.target as HTMLElement | null;
      if (!t) return;
      if (ref.current?.contains(t)) return;
      if (t.closest('[data-es-popover-toggle="range"]')) return;
      setOpen(false);
    };
    window.addEventListener('pointerdown', onDown, true);
    return () => window.removeEventListener('pointerdown', onDown, true);
  }, [open, setOpen]);

  if (!open) return null;

  const apply = () => {
    const s = parseTimecode(sText);
    const e = parseTimecode(eText);
    if (s === null || e === null || !(e > s) || s < 0 || (totalDur > 0 && e > totalDur + 0.01)) {
      pushToast('error', `显示范围无效：须满足 0 ≤ 起点 < 终点 ≤ ${formatMinuteTimecode(totalDur)}`);
      return;
    }
    onApply(s, Math.min(totalDur || e, e));
    setOpen(false);
  };

  return (
    <div ref={ref} className="es-popover es-range-popover" id="es-adjust-range-popover" role="group" aria-label="调整显示范围">
      <div className="es-popover-head">
        <span className="es-popover-title">调整时间轴显示范围</span>
        <button type="button" className="es-icon-button es-icon-button-sm" aria-label="关闭" onClick={() => setOpen(false)}>
          <X size={14} />
        </button>
      </div>
      <div className="es-sep-form-row">
        <label htmlFor="es-view-range-start">起点</label>
        <input
          id="es-view-range-start"
          className="es-input es-sep-time-input"
          value={sText}
          onChange={(e) => setSText(e.target.value)}
        />
        <label htmlFor="es-view-range-end">终点</label>
        <input
          id="es-view-range-end"
          className="es-input es-sep-time-input"
          value={eText}
          onChange={(e) => setEText(e.target.value)}
        />
        <button type="button" id="es-btn-apply-view-range" className="es-button es-button-primary es-button-sm" onClick={apply}>
          应用
        </button>
      </div>
    </div>
  );
}
