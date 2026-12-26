/**
 * 播放模式与片段跟读纯逻辑（不依赖 DOM / Tauri，供 vitest 直接测试）。
 *
 * 两大顶层播放模式（用户明确要求）：
 * - full（全视频播放模式，默认）：完整时间轴自由播放/暂停/定位，使用未修改的原始混合音频（<video> 原声），
 *   分离音轨与片段绝不限制播放范围、绝不叠加播放。
 * - clip（片段跟读模式）：点击学习片段的人声音轨进入，从 clip.startSec 播放，播放背景声 + 当前选中的
 *   原始人声或某一个个人录音（互斥，绝不同时播放），到 clip.endSec 自动暂停，空格可手动暂停。
 */

import type { Clip, Track } from '../types';
import { gainDbToVolume, clampNum } from './separationModel';

export type PlayMode = 'full' | 'clip';

/** 片段跟读播放所需的片段信息（由 Clip + 当前选中录音解析而来）。 */
export interface ClipSession {
  clipId: string;
  label: string;
  startSec: number;
  endSec: number;
  /** 'original' 或某个 recordingId */
  voiceSource: string;
  recordingRelPath?: string | null;
  recordingDurationSec?: number | null;
  recordingDelayMs?: number;
  recordingGainDb?: number;
  voiceGroupDeleted?: boolean;
  /** 分轨独立试听：仅播背景声或仅播原人声（忽略个人录音与另一 stem） */
  solo?: 'background' | 'originalVoice' | null;
}

export interface PlayMixInput {
  mode: PlayMode;
  separatedReady: boolean;
  tracks: Track[];
  clip: ClipSession | null;
  sepRangeStart: number;
  sepRangeEnd: number;
}

export interface PlayMixPlan {
  mode: PlayMode;
  /** <video> 内置音轨静音：full=false（原始混合音频），clip=true（防止与分离人声/录音重叠） */
  videoMuted: boolean;
  bgActive: boolean;
  originalVoiceActive: boolean;
  recordingActive: boolean;
  activeRecordingId: string | null;
  bgVolume: number;
  originalVoiceVolume: number;
  recordingVolume: number;
  /** 自动暂停时间点（秒）；full 模式恒为 null（不受片段/分离区间限制） */
  stopAtSec: number | null;
  /** 片段超出已分离区间覆盖范围时为 true（UI 如实提示，不伪造区间外人声） */
  exceedsSeparationRange: boolean;
}

export const FULL_MIX_PLAN: PlayMixPlan = {
  mode: 'full',
  videoMuted: false,
  bgActive: false,
  originalVoiceActive: false,
  recordingActive: false,
  activeRecordingId: null,
  bgVolume: 0,
  originalVoiceVolume: 0,
  recordingVolume: 0,
  stopAtSec: null,
  exceedsSeparationRange: false,
};

export function findTrackGainDb(tracks: Track[], kind: string): number {
  return tracks.find((t) => t.kind === kind && !t.deletedAt)?.gainDb ?? 0;
}

export function findRecordingGainDb(tracks: Track[], clipId: string, recordingId: string): number {
  return (
    tracks.find(
      (t) =>
        t.kind === 'recording' &&
        !t.deletedAt &&
        t.recordingId === recordingId &&
        (t.clipId === clipId || t.clipId == null),
    )?.gainDb ?? 0
  );
}

/** 判断当前项目音轨列表中是否存在指定类型的有效（未软删除）音轨。 */
export function hasActiveTrack(tracks: Track[] | undefined | null, kind: string): boolean {
  if (!tracks) return false;
  return tracks.some((t) => t.kind === kind && !t.deletedAt);
}

/**
 * 录音文件内的本地播放时间（秒）：
 * 录音是在视频从 clip.startSec 播放时同步录下的；手动延迟校准 delayMs（ms）在回放时反向补偿：
 * delayMs > 0 表示用户声音录得偏晚，回放时让人声提前对齐画面，故本地读取位置 = (t - clip.startSec) + delaySec。
 * 同一参数在录音提示与回放中使用一致（任务书 7.3）。
 */
export function recordingLocalTime(timelineSec: number, clip: ClipSession): number {
  const delaySec = (clip.recordingDelayMs ?? 0) / 1000;
  return timelineSec - clip.startSec + delaySec;
}

/** 计算当前时刻的混音计划（纯函数，保证原声与替代人声互斥）。 */
export function computePlayMixPlan(input: PlayMixInput, timelineNowSec: number): PlayMixPlan {
  const { mode, separatedReady, tracks, clip, sepRangeStart, sepRangeEnd } = input;
  if (mode !== 'clip' || !clip || !(clip.endSec > clip.startSec)) {
    return { ...FULL_MIX_PLAN };
  }

  const inSepCoverage =
    sepRangeEnd > sepRangeStart &&
    timelineNowSec >= sepRangeStart - 0.03 &&
    timelineNowSec < sepRangeEnd - 0.02;

  // 底层一致性：轨道数据模型中不存在（或已软删除）的音轨绝不参与混音，也不产生音量
  const bgTrackExists = hasActiveTrack(tracks, 'background');
  const voiceTrackExists = hasActiveTrack(tracks, 'originalVoice');

  // 背景声在片段内始终存在（只要当前位置在背景 stem 覆盖范围内且背景轨存在）
  let bgActive = separatedReady && bgTrackExists && inSepCoverage;

  // 人声严格互斥：要么 originalVoice，要么某一个 recording，绝不同时 active
  const useOriginal = clip.voiceSource === 'original' || !clip.voiceSource;
  let originalVoiceActive = false;
  let recordingActive = false;
  let activeRecordingId: string | null = null;

  if (clip.solo === 'background') {
    originalVoiceActive = false;
  } else if (clip.solo === 'originalVoice') {
    bgActive = false;
    originalVoiceActive =
      separatedReady && voiceTrackExists && !clip.voiceGroupDeleted && inSepCoverage;
  } else if (useOriginal) {
    originalVoiceActive =
      separatedReady && voiceTrackExists && !clip.voiceGroupDeleted && inSepCoverage;
  } else if (clip.recordingRelPath) {
    const recLocal = recordingLocalTime(timelineNowSec, clip);
    const recDur = clip.recordingDurationSec;
    const notEnded = recDur == null || recDur <= 0 || recLocal < recDur - 0.02;
    const recTrackExists = tracks.some(
      (t) => t.kind === 'recording' && !t.deletedAt && t.recordingId === clip.voiceSource,
    );
    recordingActive = notEnded && recTrackExists && !clip.voiceGroupDeleted;
    if (recordingActive) activeRecordingId = clip.voiceSource;
  }

  const bgVol = gainDbToVolume(findTrackGainDb(tracks, 'background'));
  const voiceVol = gainDbToVolume(findTrackGainDb(tracks, 'originalVoice'));
  const recVol = gainDbToVolume(
    clip.recordingGainDb ?? findRecordingGainDb(tracks, clip.clipId, clip.voiceSource),
  );

  const exceedsSeparationRange =
    separatedReady &&
    sepRangeEnd > sepRangeStart &&
    (clip.startSec < sepRangeStart - 0.05 || clip.endSec > sepRangeEnd + 0.05);

  return {
    mode: 'clip',
    videoMuted: true,
    bgActive,
    originalVoiceActive,
    recordingActive,
    activeRecordingId,
    bgVolume: bgActive ? bgVol : 0,
    originalVoiceVolume: originalVoiceActive ? voiceVol : 0,
    recordingVolume: recordingActive ? recVol : 0,
    stopAtSec: clip.endSec,
    exceedsSeparationRange,
  };
}

/**
 * 人声切换循环列表：仅 Original Voice 与未删除的个人录音；背景声永不参与。
 * tracks 未提供时保持历史回退行为；提供 tracks 时严格过滤已软删/移除的 originalVoice 轨，空列表返回 []。
 */
export function computeVoiceChoices(
  clip: Clip | undefined | null,
  separatedReady: boolean,
  tracks?: Track[],
): string[] {
  if (tracks === undefined) {
    if (!clip) return ['original'];
    const list: string[] = [];
    if (separatedReady && !clip.voiceGroupDeleted) list.push('original');
    for (const r of clip.recordings) {
      if (!r.deletedAt) list.push(r.recordingId);
    }
    return list.length > 0 ? list : ['original'];
  }

  const list: string[] = [];
  if (separatedReady && !clip?.voiceGroupDeleted && hasActiveTrack(tracks, 'originalVoice')) {
    list.push('original');
  }
  if (clip) {
    for (const r of clip.recordings) {
      if (!r.deletedAt) list.push(r.recordingId);
    }
  }
  return list;
}

/** 录音采集混音计划：只保留背景声与画面时序，彻底屏蔽演员原声与上一版个人录音。 */
export function applyRecordingCapturePlan(plan: PlayMixPlan, capture: boolean): PlayMixPlan {
  if (!capture) return plan;
  return {
    ...plan,
    videoMuted: true,
    originalVoiceActive: false,
    originalVoiceVolume: 0,
    recordingActive: false,
    recordingVolume: 0,
    activeRecordingId: null,
  };
}

/** 构建“仅背景声 / 仅人声”独立试听会话。 */
export function buildSoloAuditionSession(
  kind: 'background' | 'voice',
  startSec: number,
  endSec: number,
): ClipSession {
  return {
    clipId: '__stem_audition__',
    label: kind === 'background' ? '仅背景声试听' : '仅人声试听',
    startSec,
    endSec,
    voiceSource: 'original',
    recordingRelPath: null,
    voiceGroupDeleted: false,
    solo: kind === 'background' ? 'background' : 'originalVoice',
  };
}

/** 循环切换人声音轨（Ctrl+↑ / Ctrl+↓ 与点轨共用下一状态的纯计算）。 */
export function cycleVoiceChoice(current: string, choices: string[], dir: 1 | -1): string {
  if (choices.length === 0) return current;
  const idx = choices.indexOf(current);
  if (idx < 0) return choices[0];
  return choices[(idx + dir + choices.length) % choices.length];
}

/** C 键三次逻辑状态机（任务书第五部分）。 */
export interface ClipMarkState {
  stage: 'idle' | 'startSet';
  pendingStart: number | null;
}

export interface ClipMarkResult {
  next: ClipMarkState;
  createRange: { start: number; end: number } | null;
  message: string;
  error?: string;
}

export function clipMarkTransition(prev: ClipMarkState, playheadSec: number): ClipMarkResult {
  const t = Math.max(0, Math.round(playheadSec * 100) / 100);
  if (prev.stage === 'idle' || prev.pendingStart == null) {
    return {
      next: { stage: 'startSet', pendingStart: t },
      createRange: null,
      message: `已记录片段起点 ${formatMinuteTimecode(t)}，请移动播放头后再次按 C 设置终点`,
    };
  }
  if (t <= prev.pendingStart) {
    return {
      next: prev,
      createRange: null,
      message: '',
      error: `片段终点（${formatMinuteTimecode(t)}）必须大于起点（${formatMinuteTimecode(prev.pendingStart)}），请先向后移动播放头`,
    };
  }
  const span = Math.round((t - prev.pendingStart) * 100) / 100;
  return {
    next: { stage: 'idle', pendingStart: null },
    createRange: { start: prev.pendingStart, end: t },
    message: `已建立学习片段 ${formatMinuteTimecode(prev.pendingStart)} ~ ${formatMinuteTimecode(t)}（时长 ${span.toFixed(1)}s）`,
  };
}

/**
 * 统一 MM:SS.d 时间格式（分钟数不取模 60，53 分钟显示 05:16.0；与分离时间输入框一致）。
 */
export function formatMinuteTimecode(sec: number): string {
  if (!Number.isFinite(sec) || sec < 0) return '00:00.0';
  const totalTenths = Math.round(sec * 10);
  const tenth = totalTenths % 10;
  const totalSecs = Math.floor(totalTenths / 10);
  const s = totalSecs % 60;
  const m = Math.floor(totalSecs / 60);
  return `${String(m).padStart(2, '0')}:${String(s).padStart(2, '0')}.${tenth}`;
}

/** Ctrl + 鼠标滚轮时间轴缩放（常见剪辑软件习惯）：向上滚放大（视口变窄），向下滚缩小（视口变宽），以鼠标位置为锚点。 */
export const MIN_VIEW_SPAN_SEC = 2;

export function zoomViewport(
  viewStart: number,
  viewEnd: number,
  totalDuration: number,
  anchorTimeSec: number,
  wheelDeltaY: number,
): { viewStart: number; viewEnd: number } {
  const total = Math.max(0, totalDuration);
  if (total <= 0 || wheelDeltaY === 0) {
    return { viewStart: 0, viewEnd: total };
  }
  const curStart = clampNum(viewStart, 0, total);
  const curEnd = clampNum(Math.max(curStart + 0.1, viewEnd), curStart + 0.1, total);
  const curSpan = curEnd - curStart;
  // 比例指数因子：与事件分块方式无关——一次 deltaY=-120 与 120 个 -1 平滑滚轮微事件累积结果完全一致，
  // 避免 Chromium/WebView2 平滑滚轮将一次滚动拆成数十个微事件时按固定 0.8 倍率连乘导致缩放失控。
  // deltaY < 0 = 向上滚 = 放大（视口跨度缩小）；向下滚 = 缩小。
  const factor = Math.pow(1.0018, wheelDeltaY);
  const maxSpan = Math.max(total, MIN_VIEW_SPAN_SEC);
  const nextSpan = clampNum(curSpan * factor, Math.min(MIN_VIEW_SPAN_SEC, total || MIN_VIEW_SPAN_SEC), maxSpan);

  if (nextSpan >= total) return { viewStart: 0, viewEnd: total };

  const anchor = clampNum(anchorTimeSec, 0, total);
  const frac = clampNum((anchor - curStart) / curSpan, 0, 1);
  let nextStart = anchor - frac * nextSpan;
  nextStart = clampNum(nextStart, 0, Math.max(0, total - nextSpan));
  const nextEnd = Math.min(total, nextStart + nextSpan);
  return {
    viewStart: Math.round(nextStart * 1000) / 1000,
    viewEnd: Math.round(nextEnd * 1000) / 1000,
  };
}

/** 字幕可变行高虚拟滚动：计算每行顶部偏移与总高度，避免放大字号后重叠或错位。 */
export function computeRowOffsets(
  count: number,
  heightOf: (index: number) => number,
): { offsets: number[]; totalHeight: number } {
  const offsets: number[] = new Array(count);
  let acc = 0;
  for (let i = 0; i < count; i += 1) {
    offsets[i] = acc;
    acc += heightOf(i);
  }
  return { offsets, totalHeight: acc };
}

/** 二分查找可见行区间（闭区间 [first, last]，含 overscanPx 预渲染边距）。 */
export function findVisibleRowRange(
  offsets: number[],
  totalHeight: number,
  scrollTop: number,
  viewportHeight: number,
  overscanPx = 240,
): { first: number; last: number } {
  const n = offsets.length;
  if (n === 0 || totalHeight <= 0) return { first: 0, last: -1 };
  const top = Math.max(0, scrollTop - overscanPx);
  const bottom = Math.min(totalHeight, scrollTop + viewportHeight + overscanPx);

  // 找到 offsets[i] <= top 的最大 i（保证该行底 > top 或覆盖 top）
  let lo = 0;
  let hi = n - 1;
  let first = 0;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const rowBottom = offsets[mid] + (mid + 1 < n ? offsets[mid + 1] - offsets[mid] : totalHeight - offsets[mid]);
    if (rowBottom < top) {
      lo = mid + 1;
    } else if (offsets[mid] > top) {
      hi = mid - 1;
    } else {
      first = mid;
      break;
    }
  }
  if (lo > hi) first = Math.min(lo, n - 1);

  let last = first;
  for (let i = first; i < n; i += 1) {
    last = i;
    if (offsets[i] > bottom) {
      last = Math.max(first, i - 1);
      break;
    }
    if (i === n - 1) last = n - 1;
  }
  return { first, last: Math.max(first, Math.min(n - 1, last)) };
}


/** 从持久化 Clip + 人声选择构建一次片段跟读会话（纯函数）。 */
export function buildClipSessionFromClip(clip: Clip, voiceSource: string): ClipSession {
  const rec =
    voiceSource && voiceSource !== 'original'
      ? clip.recordings.find((r) => r.recordingId === voiceSource && !r.deletedAt)
      : undefined;
  const effectiveVoice = rec ? voiceSource : 'original';
  return {
    clipId: clip.clipId,
    label: clip.label || '学习片段',
    startSec: clip.startSec,
    endSec: clip.endSec,
    voiceSource: effectiveVoice,
    recordingRelPath: rec?.relPath ?? null,
    recordingDurationSec: rec?.durationSec ?? null,
    recordingDelayMs: rec?.delayMs ?? 0,
    voiceGroupDeleted: clip.voiceGroupDeleted === true,
  };
}

// 本轮视觉规范：右侧所有字幕正文统一固定 20px（行高 1.5 = 30px），激活字幕不再改字号；
// 行高也不再随激活状态跳动（由文本预估行数确定，消除 offsets 重算引起的滚动跳动）。
export const SUB_BASE_FONT_PX = 20;
export const SUB_ACTIVE_FONT_PX = 20;
export const SUB_LINE_HEIGHT_PX = 30;
export const SUB_BASE_ROW_HEIGHT = 76;
export const SUB_ACTIVE_ROW_HEIGHT = 76;
export const SUB_EDIT_ROW_HEIGHT = 240;

export function subtitleRowHeight(opts: {
  isActive?: boolean;
  isEditing: boolean;
  lineCount?: number;
}): number {
  if (opts.isEditing) return SUB_EDIT_ROW_HEIGHT;
  const lines = Math.max(1, opts.lineCount ?? 2);
  // 24px 头部时间戳 + 每行 30px 正文 + 上下内边距 16px + 间距与 8px 安全余量
  return 48 + lines * SUB_LINE_HEIGHT_PX;
}
