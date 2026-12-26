import { getCurrentWindow } from '@tauri-apps/api/window';
import { api, errorText } from '../api';
import { useAppStore } from '../store';

/** 真正的桌面窗口全屏（非播放器区域放大）。 */
export async function setFullscreen(value: boolean): Promise<void> {
  const store = useAppStore.getState();
  try {
    await api.setFullscreen(value);
    store.setFullscreenState(value);
    void api.logEvent('INFO', `fullscreen=${value}`);
  } catch (err) {
    store.pushToast('error', `切换全屏失败：${errorText(err)}`);
  }
}

export async function toggleFullscreen(): Promise<void> {
  await setFullscreen(!useAppStore.getState().fullscreen);
}

/** 与原生窗口真实全屏状态对账（处理 F11/系统快捷键/系统按钮导致的全屏变化）。 */
export async function syncFullscreenFromWindow(): Promise<void> {
  try {
    const fs = await getCurrentWindow().isFullscreen();
    if (useAppStore.getState().fullscreen !== fs) {
      useAppStore.getState().setFullscreenState(fs);
      void api.logEvent('INFO', `fullscreen synced from native=${fs}`);
    }
  } catch {
    // 窗口句柄销毁期间忽略
  }
}

/** 监听原生窗口尺寸/焦点变化，保证 store.fullscreen 永不与桌面窗口脱节。 */
export async function watchNativeFullscreen(): Promise<() => void> {
  const win = getCurrentWindow();
  const un1 = await win.onResized(() => {
    void syncFullscreenFromWindow();
  });
  const un2 = await win.onFocusChanged(() => {
    void syncFullscreenFromWindow();
  });
  await syncFullscreenFromWindow();
  return () => {
    un1();
    un2();
  };
}
