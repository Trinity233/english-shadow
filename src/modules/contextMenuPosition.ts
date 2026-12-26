/** 右键菜单定位与原生视频遮挡避让的纯函数工具（不依赖 React，可独立单测）。 */

export interface BoxRect {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

/** 将 fixed 定位菜单限制在视口内，保证完整显示不超出右/下边缘，也不被挤出左/上边缘。 */
export function clampMenuPosition(
  x: number,
  y: number,
  width: number,
  height: number,
  viewportWidth: number,
  viewportHeight: number,
  margin = 8,
): { left: number; top: number } {
  const safeW = Math.max(0, viewportWidth - margin * 2);
  const safeH = Math.max(0, viewportHeight - margin * 2);
  const maxLeft = Math.max(margin, viewportWidth - Math.min(width, safeW) - margin);
  const maxTop = Math.max(margin, viewportHeight - Math.min(height, safeH) - margin);
  return {
    left: Math.round(Math.max(margin, Math.min(x, maxLeft))),
    top: Math.round(Math.max(margin, Math.min(y, maxTop))),
  };
}

/** 两个矩形是否存在正面积交集（边缘恰好相接不算遮挡）。 */
export function rectsOverlap(a: BoxRect, b: BoxRect): boolean {
  return a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
}

/**
 * 判断候选菜单矩形是否会延伸到当前可见的 libmpv 原生视频舞台区域上方。
 * 原生 HWND 子窗口绘制在 WebView2 之上，普通 DOM z-index 无法覆盖它，需据此临时让位。
 */
export function menuOverlapsNativeVideo(candidate: BoxRect): boolean {
  if (typeof document === 'undefined') return false;
  const stage = document.getElementById('es-mpv-native-stage');
  if (!stage || stage.getAttribute('data-native-visible') !== 'true') return false;
  const r = stage.getBoundingClientRect();
  if (r.width < 4 || r.height < 4) return false;
  return rectsOverlap(candidate, r);
}
