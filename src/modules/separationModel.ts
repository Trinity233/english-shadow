/**
 * 音源分离与多轨混音纯逻辑（不依赖 DOM / Tauri，供 vitest 直接测试）。
 *
 * 约定：
 * - 分离产物只覆盖时间轴上的 [rangeStartSec, rangeEndSec] 区间（分阶段开发的明确边界：
 *   总任务书把 C 键选段列在阶段 4；阶段 3 以可编辑的分离区间承载学习片段范围）。
 * - 试听模式：
 *   - stems      ：背景 + 人声（视频原声静音，两条 stem 同时播放）
 *   - voice      ：仅人声（只听 Original Voice）
 *   - background ：仅背景声（只听 Background Audio）
 *   - original   ：原始混合（播放 <video> 原声，两条 stem 暂停）
 * - Background Audio 轨道恒为锁定：不参与人声切换、不可删除、锁定标记不可被关闭。
 */

import type { Separation, Track } from '../types';

export type ListenMode = 'stems' | 'voice' | 'background' | 'original';

export interface SeparationModelStatus {
  id: string;
  label: string;
  fileName: string;
  repo: string;
  approxMb: number;
  sizeBytes: number;
  downloaded: boolean;
  sha256Verified: boolean;
  sessionLoaded?: boolean;
  loadedProvider?: string | null;
  availableProviders: string[];
  dmlAvailable: boolean;
  license: string;
  licenseUrl: string;
  attribution: string;
  sourceUrl: string;
  localPath?: string | null;
}

export interface SeparationProgress {
  phase: string;
  processedSec: number;
  totalSec: number;
  rangeStartSec?: number;
  rangeEndSec?: number;
  percent: number;
  etaSec: number | null;
  provider?: string;
}

export interface SeparationAudioSources {
  mixed: string | null;
  background: string | null;
  voice: string | null;
  rangeStartSec: number;
  rangeEndSec: number;
  engine?: string | null;
  provider?: string | null;
}

export interface WaveformData {
  relPath: string;
  durationSec: number;
  sampleRate: number;
  channels: number;
  buckets: number;
  min: number[];
  max: number[];
  rms: number[];
  peakAbs: number;
  cached: boolean;
}

export const MIN_SEP_RANGE_SEC = 1.0;
export const LONG_RANGE_CONFIRM_SEC = 300.0;

export function clampNum(v: number, lo: number, hi: number): number {
  if (!Number.isFinite(v)) return lo;
  return Math.min(Math.max(v, lo), hi);
}

/** dB 增益转 HTMLMediaElement 音量（0~1）；-60dB 视为静音 0。 */
export function gainDbToVolume(gainDb: number): number {
  if (!Number.isFinite(gainDb) || gainDb <= -60) return 0;
  if (gainDb >= 0) return 1;
  return clampNum(Math.pow(10, gainDb / 20), 0, 1);
}

export function volumeToGainDb(volume: number): number {
  if (!Number.isFinite(volume) || volume <= 0.001) return -60;
  return clampNum(Math.round(20 * Math.log10(clampNum(volume, 0.001, 1))), -60, 12);
}

export interface RangeValidation {
  ok: boolean;
  start: number;
  end: number;
  duration: number;
  needLongConfirm: boolean;
  message?: string;
}

/** 校验并归一化用户输入的分离区间（终点必须大于起点，最小 1 秒，不超过总时长）。 */
export function validateSepRange(start: number, end: number, totalDuration: number): RangeValidation {
  const dur = Math.max(0, totalDuration);
  if (!Number.isFinite(dur) || dur <= 0) {
    return { ok: false, start: 0, end: 0, duration: 0, needLongConfirm: false, message: '请先打开视频' };
  }
  const s = clampNum(start, 0, Math.max(0, dur - MIN_SEP_RANGE_SEC));
  const e = clampNum(end, 0, dur);
  const len = e - s;
  if (!Number.isFinite(start) || !Number.isFinite(end) || e <= s || len < MIN_SEP_RANGE_SEC) {
    return {
      ok: false,
      start: s,
      end: e,
      duration: Math.max(0, len),
      needLongConfirm: false,
      message: `区间无效：终点须大于起点且时长不少于 ${MIN_SEP_RANGE_SEC} 秒`,
    };
  }
  return {
    ok: true,
    start: Math.round(s * 100) / 100,
    end: Math.round(e * 100) / 100,
    duration: Math.round(len * 100) / 100,
    needLongConfirm: len > LONG_RANGE_CONFIRM_SEC,
  };
}

export interface MixPlan {
  effectiveMode: ListenMode;
  videoMuted: boolean;
  bgActive: boolean;
  voiceActive: boolean;
  bgVolume: number;
  voiceVolume: number;
}

/** 判断分离结果是否已具备两条可播放 stem（不只看 status，调用方应同时核对文件路径）。 */
export function hasPlayableSeparation(sep: Separation | undefined | null): boolean {
  return Boolean(
    sep &&
      sep.status === 'done' &&
      sep.background?.relPath &&
      sep.voice?.relPath,
  );
}

export function findTrackByKind(tracks: Track[], kind: string): Track | undefined {
  return tracks.find((t) => t.kind === kind);
}

/**
 * 由试听模式与轨道增益计算混音计划。
 * Background 的 locked 不影响其音量滑块响度调节（任务书允许调整背景音量），但绝不会被切换删除或替换。
 */
export function computeMixPlan(
  mode: ListenMode,
  tracks: Track[],
  separatedReady: boolean,
): MixPlan {
  const bgTrack = findTrackByKind(tracks, 'background');
  const voiceTrack = findTrackByKind(tracks, 'originalVoice');
  const bgVol = gainDbToVolume(bgTrack?.gainDb ?? 0);
  const voiceVol = gainDbToVolume(voiceTrack?.gainDb ?? 0);

  if (!separatedReady || mode === 'original') {
    return {
      effectiveMode: 'original',
      videoMuted: false,
      bgActive: false,
      voiceActive: false,
      bgVolume: 0,
      voiceVolume: 0,
    };
  }

  switch (mode) {
    case 'stems':
      return {
        effectiveMode: 'stems',
        videoMuted: true,
        bgActive: true,
        voiceActive: true,
        bgVolume: bgVol,
        voiceVolume: voiceVol,
      };
    case 'voice':
      return {
        effectiveMode: 'voice',
        videoMuted: true,
        bgActive: false,
        voiceActive: true,
        bgVolume: 0,
        voiceVolume: voiceVol,
      };
    case 'background':
      return {
        effectiveMode: 'background',
        videoMuted: true,
        bgActive: true,
        voiceActive: false,
        bgVolume: bgVol,
        voiceVolume: 0,
      };
    default:
      return {
        effectiveMode: 'original',
        videoMuted: false,
        bgActive: false,
        voiceActive: false,
        bgVolume: 0,
        voiceVolume: 0,
      };
  }
}

export interface DriftDecision {
  action: 'seek' | 'rate' | 'ok';
  rate: number;
  targetTime: number;
}

/**
 * 音轨对视频主时钟的漂移校正：
 * - 偏差 > 150ms：直接对齐时间（跳转/恢复播放/卡顿后）；
 * - 偏差在 35~150ms：以 0.95~1.05 的微调速率平滑追赶，避免 audible seek 爆音；
 * - 偏差 < 35ms：保持 1.0 原速。
 */
export function computeDriftCorrection(stemTime: number, expectedTime: number): DriftDecision {
  const diff = expectedTime - stemTime;
  if (!Number.isFinite(diff)) return { action: 'ok', rate: 1, targetTime: expectedTime };
  const abs = Math.abs(diff);
  if (abs > 0.15) {
    return { action: 'seek', rate: 1, targetTime: Math.max(0, expectedTime) };
  }
  if (abs > 0.035) {
    const rate = clampNum(1 + diff * 1.5, 0.95, 1.05);
    return { action: 'rate', rate: Math.round(rate * 1000) / 1000, targetTime: Math.max(0, expectedTime) };
  }
  return { action: 'ok', rate: 1, targetTime: Math.max(0, expectedTime) };
}

/** 时间轴时刻对应到分离区间文件内的本地媒体时间。 */
export function stemLocalTime(timelineSec: number, rangeStartSec: number, stemDurationSec: number): number {
  const local = timelineSec - rangeStartSec;
  if (!Number.isFinite(stemDurationSec) || stemDurationSec <= 0) return Math.max(0, local);
  return clampNum(local, 0, stemDurationSec);
}

/** 判断给定模式与播放头位置播放时应在何时自动暂停（null = 播到视频结束）。 */
export function computeStopTime(
  plan: MixPlan,
  rangeStart: number,
  rangeEnd: number,
  rangePreview: boolean,
): number | null {
  if (plan.effectiveMode !== 'original') {
    // stem 文件只存在于分离区间，区间外无 stem，统一在分离终点自动暂停
    return rangeEnd > rangeStart ? rangeEnd : null;
  }
  if (rangePreview && rangeEnd > rangeStart) return rangeEnd;
  return null;
}

/** 计算一次试听从哪里开始播放（区间外或已播到末尾时从区间起点开始）。 */
export function computeStartTime(
  currentTime: number,
  plan: MixPlan,
  rangeStart: number,
  rangeEnd: number,
  rangePreview: boolean,
): number {
  if (plan.effectiveMode === 'original' && !rangePreview) {
    return Math.max(0, currentTime);
  }
  if (currentTime < rangeStart - 0.05 || currentTime >= rangeEnd - 0.08) {
    return Math.max(0, rangeStart);
  }
  return Math.max(0, currentTime);
}

/**
 * 将波形桶映射到屏幕某一列像素 [px0, px1) 对应的时间跨度，
 * 返回该时间跨度覆盖的所有桶的 min/max（聚合真实极值，不抽稀丢峰）。
 */
export function aggregateBucketsForSpan(
  data: Pick<WaveformData, 'min' | 'max' | 'buckets' | 'durationSec'>,
  spanStartSec: number,
  spanEndSec: number,
): { min: number; max: number } {
  const n = Math.min(data.buckets, data.min.length, data.max.length);
  if (n === 0 || data.durationSec <= 0) return { min: 0, max: 0 };
  const s = clampNum(spanStartSec, 0, data.durationSec);
  const e = clampNum(spanEndSec, s, data.durationSec);
  let b0 = Math.floor((s / data.durationSec) * n);
  let b1 = Math.ceil((e / data.durationSec) * n) - 1;
  b0 = clampNum(b0, 0, n - 1);
  b1 = clampNum(b1, b0, n - 1);
  let mn = Infinity;
  let mx = -Infinity;
  for (let b = b0; b <= b1; b += 1) {
    if (data.min[b] < mn) mn = data.min[b];
    if (data.max[b] > mx) mx = data.max[b];
  }
  if (mn === Infinity) return { min: 0, max: 0 };
  return { min: mn, max: mx };
}

export function sepIdOf(relPath: string | undefined | null): string | null {
  if (!relPath) return null;
  const parts = relPath.split('/').filter(Boolean);
  if (parts.length < 2) return null;
  return parts[parts.length - 2] || null;
}

/** 分离区间显示用短标签（MM:SS 或 HH:MM:SS）。 */
export function formatShortTime(sec: number): string {
  if (!Number.isFinite(sec) || sec < 0) return '00:00';
  const h = Math.floor(sec / 3600);
  const m = Math.floor((sec % 3600) / 60);
  const s = Math.floor(sec % 60);
  const mm = String(m).padStart(2, '0');
  const ss = String(s).padStart(2, '0');
  return h > 0 ? `${String(h).padStart(2, '0')}:${mm}:${ss}` : `${mm}:${ss}`;
}
