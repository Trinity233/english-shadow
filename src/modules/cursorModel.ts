/**
 * 全屏鼠标自动隐藏纯状态机（无 DOM/Tauri 依赖，vitest 可直接单测时间推进与竞态）。
 *
 * 规则（严格对应任务书）：
 * - 仅当 fullscreen && playing && !modalOpen && windowFocused 且距上次真实指针活动 >= delayMs（默认 2000ms）时隐藏；
 * - 鼠标真实移动 / 点击 / 滚轮立即恢复显示；
 * - 忽略 (movementX=0, movementY=0) 且坐标未变的合成 mousemove（WebView2/系统重绘可能派发零位移事件，避免计时器被反复重置或光标闪烁）；
 * - 视频暂停立即恢复；窗口失焦立即恢复；退出全屏立即恢复；模态框打开时保持可见；
 * - 显隐状态只在布尔翻转时产生一次效果（幂等），由控制器保证不重复调用原生接口。
 */

export interface CursorState {
  fullscreen: boolean;
  playing: boolean;
  modalOpen: boolean;
  windowFocused: boolean;
  hidden: boolean;
  lastActivityAt: number;
  lastX: number | null;
  lastY: number | null;
  /** 最近一次显隐状态翻转原因（用于日志追溯与防闪烁审计） */
  lastReason: string;
  /** 进入隐藏态的时间戳（用于过滤刚隐藏后极短窗口内的合成微抖动） */
  hiddenAt?: number;
}

export type CursorEvent =
  | { type: 'fullscreen'; value: boolean; now: number }
  | { type: 'playing'; value: boolean; now: number }
  | { type: 'modal'; value: boolean; now: number }
  | { type: 'focus'; value: boolean; now: number }
  | { type: 'pointerActivity'; x: number; y: number; movementX?: number; movementY?: number; force?: boolean; now: number }
  | { type: 'tick'; now: number };

export const CURSOR_IDLE_DELAY_MS = 2000;

export function initialCursorState(now = 0): CursorState {
  return {
    fullscreen: false,
    playing: false,
    modalOpen: false,
    windowFocused: true,
    hidden: false,
    lastActivityAt: now,
    lastX: null,
    lastY: null,
    lastReason: 'init',
  };
}

export function canHideCursor(s: CursorState): boolean {
  return s.fullscreen && s.playing && !s.modalOpen && s.windowFocused;
}

/** 距离下次可隐藏还需等待的毫秒数；若当前不可隐藏返回 null。 */
export function msUntilHide(s: CursorState, now: number, delayMs = CURSOR_IDLE_DELAY_MS): number | null {
  if (!canHideCursor(s)) return null;
  const remain = delayMs - (now - s.lastActivityAt);
  return remain > 0 ? remain : 0;
}

export function cursorReducer(
  prev: CursorState,
  event: CursorEvent,
  delayMs = CURSOR_IDLE_DELAY_MS,
): CursorState {
  const applyVisibility = (s: CursorState, now: number): CursorState => {
    const shouldHide = canHideCursor(s) && now - s.lastActivityAt >= delayMs;
    if (s.hidden === shouldHide) return s;
    return { ...s, hidden: shouldHide, hiddenAt: shouldHide ? now : undefined };
  };

  switch (event.type) {
    case 'fullscreen': {
      // 幂等：同值重复同步绝不重置空闲计时或改变显隐状态（防状态同步抖动引发闪烁）
      if (event.value === prev.fullscreen) return prev;
      const next = { ...prev, fullscreen: event.value, lastActivityAt: event.value ? event.now : prev.lastActivityAt };
      const applied = applyVisibility(next, event.now);
      return applied.hidden !== prev.hidden ? { ...applied, lastReason: event.value ? 'enter-fullscreen' : 'exit-fullscreen' } : applied;
    }
    case 'playing': {
      if (event.value === prev.playing) {
        // 防御性幂等：即使上游重复上报暂停态，只要光标仍处于隐藏态也强制恢复显示，绝不残留隐藏
        if (!event.value && prev.hidden) {
          return { ...prev, hidden: false, hiddenAt: undefined, lastReason: 'pause-force-visible' };
        }
        return prev; // 重复 playing=true 不重置计时
      }
      const applied = applyVisibility({ ...prev, playing: event.value, lastActivityAt: event.now }, event.now);
      return applied.hidden !== prev.hidden ? { ...applied, lastReason: event.value ? 'resume-play' : 'pause' } : applied;
    }
    case 'modal': {
      if (event.value === prev.modalOpen) return prev;
      const applied = applyVisibility({ ...prev, modalOpen: event.value, lastActivityAt: event.now }, event.now);
      return applied.hidden !== prev.hidden ? { ...applied, lastReason: event.value ? 'modal-open' : 'modal-close' } : applied;
    }
    case 'focus': {
      if (event.value === prev.windowFocused) return prev;
      const applied = applyVisibility({ ...prev, windowFocused: event.value, lastActivityAt: event.now }, event.now);
      return applied.hidden !== prev.hidden ? { ...applied, lastReason: event.value ? 'window-focus' : 'window-blur' } : applied;
    }
    case 'pointerActivity': {
      const mx = Math.abs(event.movementX ?? 0);
      const my = Math.abs(event.movementY ?? 0);
      // 只有非零位移（movementX/Y != 0）或明确物理点击/滚轮（force）才算真实活动。
      // 合成 mousemove（光标样式变化、布局偏移、重绘派发）通常 movement=0，即使 clientX/Y 跳动也绝不唤醒光标。
      // 光标刚隐藏后的极短窗口内，合成事件的微小位移噪声（<3px）不视为真实用户移动
      if (
        prev.hidden &&
        !event.force &&
        mx + my < 3 &&
        event.now - (prev.hiddenAt ?? 0) < 200
      ) {
        return prev;
      }
      const isRealActivity = Boolean(event.force) || mx > 0 || my > 0 || prev.lastX === null;
      if (!isRealActivity) {
        return prev;
      }
      return {
        ...prev,
        lastActivityAt: event.now,
        lastX: event.x,
        lastY: event.y,
        hidden: false,
        lastReason: event.force ? 'pointer-click-or-wheel' : 'mouse-move',
      };
    }
    case 'tick': {
      const applied = applyVisibility(prev, event.now);
      return applied.hidden !== prev.hidden ? { ...applied, lastReason: 'idle-timeout-2000ms' } : applied;
    }
    default:
      return prev;
  }
}
