/**
 * MKV 内嵌字幕 / 图像轨 / 外挂字幕纯数据模型（不依赖 React / DOM / Tauri，便于 Vitest 单测）。
 */

import type { MkvSubtitleScanResult, MkvSubtitleStreamInfo } from '../types';

export type SubtitleBadgeInput = Pick<
  MkvSubtitleStreamInfo,
  'defaultFlag' | 'forcedFlag' | 'hearingImpairedFlag' | 'alreadyImported'
>;

export type CodecBadgeInput = Pick<
  MkvSubtitleStreamInfo,
  'subtitleKind' | 'imageFormat' | 'codecId'
>;

export type LabelStreamInput = Pick<
  MkvSubtitleStreamInfo,
  'trackName' | 'language' | 'normalizedLanguage' | 'matroskaTrackNumber'
>;

export function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let value = bytes;
  let idx = 0;
  while (value >= 1024 && idx < units.length - 1) {
    value /= 1024;
    idx += 1;
  }
  if (idx === 0) return `${Math.round(value)} B`;
  return `${Number(value.toFixed(1))} ${units[idx]}`;
}

export function codecKindBadge(stream: CodecBadgeInput): string {
  if (stream.subtitleKind === 'text') return '文本';
  if (stream.subtitleKind === 'image') {
    const fmt = (stream.imageFormat || '').trim();
    if (fmt) return `图像 ${fmt}`;
    const cid = stream.codecId.toUpperCase();
    if (cid.includes('PGS') || cid.includes('HDMV')) return '图像 PGS';
    if (cid.includes('VOBSUB') || cid.includes('DVD')) return '图像 VobSub';
    return '图像';
  }
  return '未知';
}

export function streamLanguageLabel(stream: LabelStreamInput): string | null {
  const norm = stream.normalizedLanguage?.trim();
  const raw = stream.language?.trim();
  if (norm && raw && norm !== raw) return `${norm}（${raw}）`;
  return norm || raw || null;
}

export function streamPrimaryLabel(stream: LabelStreamInput): string {
  const name = stream.trackName?.trim();
  const lang = streamLanguageLabel(stream);
  if (name) return lang && lang !== name ? `${name}（${lang}）` : name;
  if (lang) return `${lang} · 轨道 ${stream.matroskaTrackNumber}`;
  return `轨道 ${stream.matroskaTrackNumber}`;
}

export function flagBadges(stream: SubtitleBadgeInput): string[] {
  const out: string[] = [];
  if (stream.defaultFlag) out.push('默认');
  if (stream.forcedFlag) out.push('强制');
  if (stream.hearingImpairedFlag) out.push('听障');
  if (stream.alreadyImported) out.push('已导入');
  return out;
}

export function isTextImportable(s: MkvSubtitleStreamInfo): boolean {
  return s.subtitleKind === 'text' && s.textImportSupported && s.streamIndex != null;
}

export function isImageExtractable(s: MkvSubtitleStreamInfo): boolean {
  return s.subtitleKind === 'image' && s.rawExtractSupported && s.streamIndex != null;
}

/**
 * 打开弹窗时的默认预选：优先未导入的默认文本轨；没有默认文本轨时退而选第一条未导入文本轨。
 * 图像轨绝不进入文本默认预选。
 */
export function defaultSelectedTextStreamIndices(scan: MkvSubtitleScanResult): number[] {
  const importableFresh = scan.subtitleStreams.filter((s) => isTextImportable(s) && !s.alreadyImported);
  const defaultOnes = importableFresh.filter((s) => s.defaultFlag);
  if (defaultOnes.length > 0) return defaultOnes.map((s) => s.streamIndex as number);
  if (importableFresh.length > 0) return [importableFresh[0].streamIndex as number];
  return [];
}

/**
 * 「默认推荐轨」按钮：按容器默认标记/第一条文本轨推荐，即使已导入也可重新选中（显式导入仍由后端去重保护）。
 */
export function recommendedDefaultStreamIndices(scan: MkvSubtitleScanResult): number[] {
  const importable = scan.subtitleStreams.filter(isTextImportable);
  const defaultOnes = importable.filter((s) => s.defaultFlag);
  if (defaultOnes.length > 0) return defaultOnes.map((s) => s.streamIndex as number);
  if (importable.length > 0) return [importable[0].streamIndex as number];
  return [];
}

export function extractLogicalFormatLabel(
  stream: Pick<MkvSubtitleStreamInfo, 'subtitleKind' | 'imageFormat' | 'codecId' | 'targetFormat'>,
): string {
  if (stream.targetFormat && stream.targetFormat.trim()) return stream.targetFormat.trim().toUpperCase();
  const cid = (stream.codecId || '').toUpperCase();
  if (cid.includes('ASS')) return 'ASS';
  if (cid.includes('SSA')) return 'SSA';
  if (cid.includes('WEBVTT') || cid.includes('VTT')) return 'VTT';
  if (stream.subtitleKind === 'image') {
    const fmt = (stream.imageFormat || '').toLowerCase();
    if (fmt.includes('vobsub')) return 'IDX+SUB';
    return 'SUP';
  }
  if (stream.subtitleKind === 'text') return 'SRT';
  return '—';
}

export function formatDurationClock(sec: number): string {
  const total = Math.max(0, Math.floor(Number.isFinite(sec) ? sec : 0));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const pad = (n: number) => String(n).padStart(2, '0');
  return h > 0 ? `${pad(h)}:${pad(m)}:${pad(s)}` : `${pad(m)}:${pad(s)}`;
}
