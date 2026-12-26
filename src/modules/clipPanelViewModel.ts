import type { Clip, Recording, Track } from '../types';
import { formatMinuteTimecode } from './playModeModel';

function pad2(n: number): string {
  return String(Math.max(0, Math.trunc(n))).padStart(2, '0');
}

/** 紧凑时长徽标，如 26.5s。 */
export function formatCompactDuration(sec: number | null | undefined): string {
  const v = Number.isFinite(sec ?? NaN) ? Math.max(0, sec as number) : 0;
  return `${v.toFixed(1)}s`;
}

/** 完整录制时间 YYYY-MM-DD HH:mm:ss，供 title 提示使用。 */
export function formatFullDateTime(iso: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
}

/** 简短录制时间：当天只显示 HH:mm，跨天显示 MM-DD HH:mm。 */
export function formatRecordingTimeShort(iso: string, now: Date = new Date()): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  const hm = `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  const sameDay =
    d.getFullYear() === now.getFullYear() &&
    d.getMonth() === now.getMonth() &&
    d.getDate() === now.getDate();
  if (sameDay) return hm;
  return `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${hm}`;
}

/** 查找录音对应的有效（未软删）音轨。 */
export function findRecordingTrack(tracks: readonly Track[], recordingId: string): Track | undefined {
  return tracks.find(
    (t) => t.kind === 'recording' && t.recordingId === recordingId && !t.deletedAt,
  );
}

/** 录音显示短名：自定义音轨 label 优先，否则 录音 01 / 录音 02。 */
export function recordingDisplayLabel(
  tracks: readonly Track[],
  recordingId: string,
  index: number,
): string {
  const custom = findRecordingTrack(tracks, recordingId)?.label?.trim();
  return custom || `录音 ${pad2(index + 1)}`;
}

/** 片段显示名称：label 优先，否则两位编号如 片段 01。 */
export function clipDisplayName(label: string | null | undefined, index: number): string {
  return label?.trim() || `片段 ${pad2(index + 1)}`;
}

export interface ClipCardSummary {
  name: string;
  rangeText: string;
  durationSec: number;
  durationText: string;
  durationTitle: string;
  recCount: number;
}

/** 片段卡片三行结构所需的纯文本摘要。 */
export function clipCardSummary(
  clip: Pick<Clip, 'label' | 'startSec' | 'endSec' | 'recordings'>,
  index: number,
): ClipCardSummary {
  const durationSec = Math.max(0, clip.endSec - clip.startSec);
  return {
    name: clipDisplayName(clip.label, index),
    rangeText: `${formatMinuteTimecode(clip.startSec)} — ${formatMinuteTimecode(clip.endSec)}`,
    durationSec,
    durationText: formatCompactDuration(durationSec),
    durationTitle: `时长 ${durationSec.toFixed(2)} 秒`,
    recCount: clip.recordings.filter((r: Recording) => !r.deletedAt).length,
  };
}

/** 「新增录音」按钮按录音 phase 显示的 Tooltip。 */
export function recordingNewButtonTitle(phase: string): string {
  switch (phase) {
    case 'countdown':
      return '倒计时中…点击取消（V）';
    case 'recording':
      return '录音中…点击提前停止（V）';
    case 'saving':
      return '正在保存录音…';
    default:
      return '录制新版本（V）';
  }
}
