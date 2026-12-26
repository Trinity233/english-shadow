import type { ExportClipItem, ExportPreviewData } from '../types';

export interface ReplacementPlanSummary {
  totalClips: number;
  replacedCount: number;
  originalKeptCount: number;
  summaryLines: string[];
}

/** 后端默认录音映射：优先使用 defaultRecordingId（最近选择的有效录音），否则 null。 */
export function defaultClipVoiceMap(preview: ExportPreviewData): Record<string, string | null> {
  const map: Record<string, string | null> = {};
  for (const clip of preview.clips) {
    const valid = clip.defaultRecordingId && clip.recordings.some((r) => r.recordingId === clip.defaultRecordingId)
      ? clip.defaultRecordingId
      : null;
    map[clip.clipId] = valid;
  }
  return map;
}

/** 解析某片段当前选中的录音 ID（键存在时以用户显式选择为准，显式 null 表示保留原声）。 */
export function resolveClipVoiceKey(clip: ExportClipItem, map: Record<string, string | null>): string | null {
  const raw = Object.prototype.hasOwnProperty.call(map, clip.clipId)
    ? map[clip.clipId]
    : (clip.defaultRecordingId ?? null);
  if (!raw) return null;
  return clip.recordings.some((r) => r.recordingId === raw) ? raw : null;
}

export function summarizeReplacementPlan(
  preview: ExportPreviewData,
  map: Record<string, string | null>,
): ReplacementPlanSummary {
  let replacedCount = 0;
  for (const clip of preview.clips) {
    if (resolveClipVoiceKey(clip, map)) replacedCount += 1;
  }
  const totalClips = preview.clips.length;
  const originalKeptCount = totalClips - replacedCount;
  const summaryLines = [
    `共 ${totalClips} 个学习片段：${replacedCount} 个使用个人录音替代，${originalKeptCount} 个保留原始人声。`,
  ];
  if (preview.separation.ready) {
    summaryLines.push(
      `仅已分离区间（${formatMinuteTime(preview.separation.rangeStartSec)} ~ ${formatMinuteTime(preview.separation.rangeEndSec)}）内替换生效，区间外保持原始混合声。`,
    );
  } else {
    summaryLines.push('当前项目尚无可用的人声分离结果，导出将全片保留原始混合声。');
  }
  return { totalClips, replacedCount, originalKeptCount, summaryLines };
}

/** 与后端一致的 ETA 估算：进度不足 2% 或耗时过短（<0.5s）时返回 null。 */
export function computeEtaSeconds(processedSec: number, durationSec: number, elapsedSec: number): number | null {
  if (!Number.isFinite(processedSec) || !Number.isFinite(durationSec) || !Number.isFinite(elapsedSec)) return null;
  if (durationSec <= 0 || processedSec <= 0 || elapsedSec < 0.5) return null;
  if (processedSec < durationSec * 0.02) return null;
  const speed = processedSec / elapsedSec;
  if (speed <= 0) return null;
  return Math.max(0, Math.round((durationSec - processedSec) / speed));
}

export function formatEtaText(etaSec: number | null | undefined): string {
  if (etaSec === null || etaSec === undefined || !Number.isFinite(etaSec)) {
    return '正在估算剩余时间';
  }
  const sec = Math.max(0, Math.round(etaSec));
  if (sec >= 60) {
    const m = Math.floor(sec / 60);
    const s = sec % 60;
    return `剩余约 ${m}:${String(s).padStart(2, '0')}`;
  }
  return `剩余约 ${sec} 秒`;
}

export function formatMinuteTime(sec: number): string {
  const safe = Number.isFinite(sec) ? Math.max(0, sec) : 0;
  const totalTenths = Math.floor(safe * 10 + 1e-6);
  const minutes = Math.floor(totalTenths / 600);
  const seconds = Math.floor((totalTenths % 600) / 10);
  const tenths = totalTenths % 10;
  return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}.${tenths}`;
}
