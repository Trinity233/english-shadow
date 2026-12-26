/**
 * 全屏光标自动隐藏控制器（浏览器/Tauri 接线层）。
 *
 * 防闪烁要点：
 * 1. 单例挂载（重复 mount 自动 dispose 旧实例），事件监听只绑定一次并在 dispose 完整移除；
 * 2. 单一 setTimeout 计时器，播放态按剩余毫秒精确重排；一旦暂停立即清除定时器、强制确保鼠标可见，不再重排；
 * 3. 以主 `<video>` DOM 的 `pause`/`play`/`ended` 事件与 `video.paused` 真值为权威播放状态，store.playing 仅作辅助同步，
 *    杜绝 store 更新滞后于真实视频暂停/播放时出现的“已暂停却仍走自动隐藏”竞争；
 * 4. 单一执行者：只切换 CSS `cursor:none` 类（由 WebView2 在 UI 线程执行 SetCursor），不额外调用跨线程 ShowCursor；
 *    显隐只在布尔翻转时执行一次，忽略零位移合成事件与隐藏后极短窗口内的微小抖动。
 */

import { api } from '../api';
import { useAppStore } from '../store';
import { libmpvSession } from './libmpvTransport';
import { playbackClock } from './playbackClock';
import {
  CURSOR_IDLE_DELAY_MS,
  cursorReducer,
  initialCursorState,
  msUntilHide,
  type CursorState,
} from './cursorModel';

let activeCleanup: (() => void) | null = null;
let activeInstances = 0;

const MAIN_VIDEO_ID = 'es-video-main';

export function attachCursorAutoHide(): () => void {
  if (activeCleanup) {
    activeCleanup();
    activeCleanup = null;
  }

  let state: CursorState = initialCursorState(performance.now());
  let timerId: number | null = null;
  let disposed = false;
  activeInstances += 1;

  const clearHideTimer = () => {
    if (timerId !== null) {
      window.clearTimeout(timerId);
      timerId = null;
    }
  };

  // 单一执行者原则：只切换 CSS cursor:none 类，由 WebView2 自身在正确的 UI 线程执行 Win32 SetCursor(NULL)。
  // 不额外调用跨线程 ShowCursor（避免计数器与 Chromium 光标缓存双写竞争导致反复显隐/标志抖动）。
  const applyHiddenEffect = (hidden: boolean, reason: string) => {
    const root = document.documentElement;
    if (root.classList.contains('es-cursor-hidden') !== hidden) {
      root.classList.toggle('es-cursor-hidden', hidden);
    }
    // 同步控制原生 libmpv 视频子窗口光标（覆盖原生画面时 WebView CSS cursor:none 管不到原生 HWND）
    void api.mpvSetCursorHidden(hidden).catch(() => undefined);
    const st = useAppStore.getState();
    void api.logEvent(
      'INFO',
      `${hidden ? 'cursor 隐藏（全屏静止超时）' : `cursor 恢复显示 reason=${reason}`} projectId=${st.project?.projectId ?? '-'} playMode=${st.playMode} playing=${st.playing}`,
    );
  };

  const scheduleTimer = () => {
    clearHideTimer();
    if (disposed) return;
    const now = performance.now();
    // 非播放态（含暂停）绝不排隐藏定时器，且强制保证未隐藏
    const waitMs = msUntilHide(state, now, CURSOR_IDLE_DELAY_MS);
    if (waitMs === null || state.hidden) return;
    timerId = window.setTimeout(() => {
      timerId = null;
      dispatch({ type: 'tick', now: performance.now() });
    }, Math.max(10, waitMs + 5));
  };

  const dispatch = (ev: Parameters<typeof cursorReducer>[1]) => {
    if (disposed) return;
    const next = cursorReducer(state, ev, CURSOR_IDLE_DELAY_MS);
    const hiddenChanged = next.hidden !== state.hidden;
    state = next;
    if (hiddenChanged) {
      applyHiddenEffect(state.hidden, next.lastReason);
    }
    // 暂停态下额外强制清除定时器，保证“暂停时不再有任何后台计时器在跑”
    if (state.playing) scheduleTimer();
    else clearHideTimer();
  };

  const modalOpen = () => Boolean(document.querySelector('.es-modal-backdrop'));

  const isVideoActuallyPlaying = (fallback: boolean): boolean => {
    const v = document.getElementById(MAIN_VIDEO_ID) as HTMLVideoElement | null;
    if (v) return !v.paused && !v.ended;
    if (playbackClock.isLoaded()) return !playbackClock.isPaused() && !playbackClock.isEnded();
    return fallback;
  };

  const syncFromStore = () => {
    const s = useAppStore.getState();
    const now = performance.now();
    dispatch({ type: 'fullscreen', value: s.fullscreen, now });
    dispatch({ type: 'playing', value: isVideoActuallyPlaying(s.playing), now });
    dispatch({ type: 'modal', value: modalOpen(), now });
  };

  // 直接监听主 <video> 的真实媒体事件（capture 捕获不冒泡的 media 事件），消除 store 同步延迟窗口
  const onVideoPauseCapture = (e: Event) => {
    const t = e.target as HTMLElement | null;
    if (!t || t.id !== MAIN_VIDEO_ID) return;
    dispatch({ type: 'playing', value: false, now: performance.now() });
  };
  const onVideoPlayCapture = (e: Event) => {
    const t = e.target as HTMLElement | null;
    if (!t || t.id !== MAIN_VIDEO_ID) return;
    dispatch({ type: 'playing', value: isVideoActuallyPlaying(true), now: performance.now() });
  };

  const onMouseMove = (e: MouseEvent) => {
    if (!e.isTrusted) return; // 忽略 JS dispatchEvent 伪造的 mousemove
    dispatch({
      type: 'pointerActivity',
      x: e.clientX,
      y: e.clientY,
      movementX: e.movementX,
      movementY: e.movementY,
      now: performance.now(),
    });
  };
  const onPointerDown = (e: PointerEvent) => {
    if (!e.isTrusted) return;
    dispatch({ type: 'pointerActivity', x: e.clientX, y: e.clientY, force: true, now: performance.now() });
  };
  const onWheel = (e: WheelEvent) => {
    if (!e.isTrusted) return;
    dispatch({ type: 'pointerActivity', x: e.clientX, y: e.clientY, force: true, now: performance.now() });
  };
  const onBlur = () => dispatch({ type: 'focus', value: false, now: performance.now() });
  const onFocus = () => dispatch({ type: 'focus', value: true, now: performance.now() });
  const onVisibilityChange = () => {
    if (document.hidden) onBlur();
    else onFocus();
  };

  window.addEventListener('mousemove', onMouseMove, { passive: true, capture: true });
  window.addEventListener('pointerdown', onPointerDown, { passive: true, capture: true });
  window.addEventListener('wheel', onWheel, { passive: true, capture: true });
  window.addEventListener('blur', onBlur);
  window.addEventListener('focus', onFocus);
  document.addEventListener('visibilitychange', onVisibilityChange);
  document.addEventListener('pause', onVideoPauseCapture, true);
  document.addEventListener('play', onVideoPlayCapture, true);
  document.addEventListener('ended', onVideoPauseCapture, true);

  // 原生 libmpv 子窗口上的真实鼠标移动/点击不会派发 WebView DOM 事件，通过后端 mpv://pointer 转发给同一状态机
  const unsubMpvPointer = libmpvSession.onPointer(() => {
    const now = performance.now();
    // 原生 WM_MOUSEMOVE 事件已节流且来自真实鼠标消息，传 force 确保微小移动也能唤醒计时器
    const st = useAppStore.getState();
    dispatch({ type: 'pointerActivity', x: -1, y: -1, movementX: 2, movementY: 0, force: false, now });
    void st;
  });

  const unsubStore = useAppStore.subscribe((s, prev) => {
    if (
      s.fullscreen !== prev.fullscreen ||
      s.playing !== prev.playing ||
      s.settingsOpen !== prev.settingsOpen
    ) {
      syncFromStore();
    }
  });

  const diagFn = () => ({
    activeInstances,
    timerScheduled: timerId !== null,
    hidden: state.hidden,
    playing: state.playing,
    lastReason: state.lastReason,
  });
  (window as unknown as Record<string, unknown>).__esCursorDiagnostics = diagFn;

  syncFromStore();

  const cleanup = () => {
    if (disposed) return;
    disposed = true;
    clearHideTimer();
    activeInstances = Math.max(0, activeInstances - 1);
    unsubStore();
    unsubMpvPointer();
    window.removeEventListener('mousemove', onMouseMove, true);
    window.removeEventListener('pointerdown', onPointerDown, true);
    window.removeEventListener('wheel', onWheel, true);
    window.removeEventListener('blur', onBlur);
    window.removeEventListener('focus', onFocus);
    document.removeEventListener('visibilitychange', onVisibilityChange);
    document.removeEventListener('pause', onVideoPauseCapture, true);
    document.removeEventListener('play', onVideoPlayCapture, true);
    document.removeEventListener('ended', onVideoPauseCapture, true);
    // 退出/销毁强制恢复系统光标
    document.documentElement.classList.remove('es-cursor-hidden');
    void api.mpvSetCursorHidden(false).catch(() => undefined);
    const w = window as unknown as Record<string, unknown>;
    if (w.__esCursorDiagnostics === diagFn) delete w.__esCursorDiagnostics;
    if (activeCleanup === cleanup) activeCleanup = null;
  };

  activeCleanup = cleanup;
  return cleanup;
}
