import type { LayoutState } from '../types';

export const DEFAULT_LAYOUT: LayoutState = {
  leftWidth: 260,
  rightWidth: 340,
  // 默认约占中间工作区高度的 28%~35%（900px 窗口下中心工作区约 860px，264px ≈ 31%）
  timelineHeight: 264,
  leftCollapsed: false,
  rightCollapsed: false,
  timelineCollapsed: false,
  timelineCompact: false,
  trackHeight: 44,
};

const LIMITS: Record<'leftWidth' | 'rightWidth' | 'timelineHeight' | 'trackHeight', [number, number]> = {
  leftWidth: [180, 560],
  rightWidth: [220, 640],
  timelineHeight: [110, 620],
  trackHeight: [30, 80],
};

function clampTo(value: unknown, fallback: number, range: [number, number]): number {
  if (typeof value !== 'number' || Number.isNaN(value)) return fallback;
  return Math.min(Math.max(value, range[0]), range[1]);
}

export function normalizeLayout(raw: unknown): LayoutState {
  const source = (raw && typeof raw === 'object' ? raw : {}) as Partial<LayoutState>;
  return {
    leftWidth: clampTo(source.leftWidth, DEFAULT_LAYOUT.leftWidth, LIMITS.leftWidth),
    rightWidth: clampTo(source.rightWidth, DEFAULT_LAYOUT.rightWidth, LIMITS.rightWidth),
    timelineHeight: clampTo(source.timelineHeight, DEFAULT_LAYOUT.timelineHeight, LIMITS.timelineHeight),
    leftCollapsed: source.leftCollapsed === true,
    rightCollapsed: source.rightCollapsed === true,
    timelineCollapsed: source.timelineCollapsed === true,
    timelineCompact: source.timelineCompact === true,
    trackHeight: clampTo(source.trackHeight, DEFAULT_LAYOUT.trackHeight!, LIMITS.trackHeight),
  };
}
