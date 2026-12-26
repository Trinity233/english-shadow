import { useEffect } from 'react';
import { AlertCircle, Check, X } from 'lucide-react';
import { api } from './api';
import { FileTree } from './components/FileTree';
import { SettingsModal } from './components/SettingsModal';
import { Splitter } from './components/Splitter';
import { SubtitlePanel } from './components/SubtitlePanel';
import { Timeline } from './components/Timeline';
import { VideoPlayer } from './components/VideoPlayer';
import { useAppStore } from './store';
import { useClipStore } from './modules/clipStore';
import { useRecordingStore } from './modules/recordingStore';
import { useSubtitleTaskStore } from './modules/subtitleTaskStore';
import { useTaskStore } from './modules/taskStore';
import { commandBridge } from './modules/historyBridge';
import { DEFAULT_ACTIONS, shortcutManager } from './modules/shortcutManager';
import {
  seekBy,
  startForwardHold,
  startReverseHold,
  stopHold,
  togglePlay,
} from './modules/playerController';
import { setFullscreen, toggleFullscreen, watchNativeFullscreen } from './modules/windowController';
import { attachCursorAutoHide } from './modules/cursorController';
import { useTimelineUiStore } from './modules/timelineUiStore';
import { AiThemeStudioModal } from './components/AiThemeStudioModal';
import { ExportModal } from './components/ExportModal';
import { MkvSubtitleModal } from './components/MkvSubtitleModal';
import { useExportStore } from './modules/exportStore';
import { audioEngine } from './modules/audioEngine';
import { buildDefaultMediaCompatHost, registerMediaCompatHost } from './modules/mediaCompatStore';
import './styles/main-stage56.css';

let initStarted = false;

const BASE_DEFAULT_KEYS: Record<string, string[]> = Object.fromEntries(
  DEFAULT_ACTIONS.map((action) => [action.actionId, [...action.keys]]),
);

function syncShortcutOverrides(overrides: Record<string, string[]> | undefined): void {
  const map = overrides ?? {};
  for (const base of DEFAULT_ACTIONS) {
    const nextKeys = map[base.actionId] ?? BASE_DEFAULT_KEYS[base.actionId] ?? base.keys;
    shortcutManager.setKeys(base.actionId, [...nextKeys]);
  }
}

async function runUndo(): Promise<void> {
  const unified = (commandBridge as unknown as { unifiedUndo?: (() => Promise<boolean>) | null }).unifiedUndo;
  if (unified) {
    if (await unified()) return;
  }
  const domain = useAppStore.getState().lastEditDomain;
  if (domain === 'clip') {
    if ((await commandBridge.undoClip?.()) || false) return;
    if (commandBridge.undoSubtitle?.()) return;
  } else {
    if (commandBridge.undoSubtitle?.()) return;
    if ((await commandBridge.undoClip?.()) || false) return;
  }
  void api.logEvent('INFO', 'shortcut Ctrl+Z 无可撤销项');
}

async function runRedo(): Promise<void> {
  const unified = (commandBridge as unknown as { unifiedRedo?: (() => Promise<boolean>) | null }).unifiedRedo;
  if (unified) {
    if (await unified()) return;
  }
  const domain = useAppStore.getState().lastEditDomain;
  if (domain === 'clip') {
    if ((await commandBridge.redoClip?.()) || false) return;
    if (commandBridge.redoSubtitle?.()) return;
  } else {
    if (commandBridge.redoSubtitle?.()) return;
    if ((await commandBridge.redoClip?.()) || false) return;
  }
  void api.logEvent('INFO', 'shortcut Ctrl+Y 无可重做项');
}

function registerShortcuts(): void {
  const overrides = useAppStore.getState().settings?.shortcuts ?? {};
  const actions = DEFAULT_ACTIONS.map((action) => ({
    ...action,
    keys: [...(overrides[action.actionId] ?? BASE_DEFAULT_KEYS[action.actionId] ?? action.keys)],
  }));
  const enable = (actionId: string, handler: () => void, onRelease?: () => void) => {
    const action = actions.find((item) => item.actionId === actionId);
    if (!action) return;
    action.enabled = true;
    action.handler = handler;
    if (onRelease) action.onRelease = onRelease;
  };

  enable('player.togglePlay', () => void togglePlay());
  enable('player.fullscreen', () => void toggleFullscreen());
  enable('player.exitFullscreen', () => {
    if (useAppStore.getState().fullscreen) {
      void setFullscreen(false);
    } else if (useAppStore.getState().playMode === 'clip') {
      // Esc 在非全屏且处于片段跟读时也作为退出片段的便捷快捷键（不与按钮逻辑冲突）
      useAppStore.getState().exitClipMode();
    }
  });
  enable('seek.backward', () => seekBy(-5));
  enable('seek.forward', () => seekBy(5));
  enable('speed.forwardHold', () => startForwardHold(2), () => stopHold());
  enable('speed.backwardHold', () => startReverseHold(2), () => stopHold());

  // 音源分离（S 打开音频处理弹出参数面板）、学习片段、录音、人声切换、删除选中音轨与撤销重做
  enable('separate.run', () => useTimelineUiStore.getState().toggleSepPanel());
  enable('clip.mark', () => useClipStore.getState().markByCKey());
  enable('record.start', () => useRecordingStore.getState().startOrToggleByV());
  enable('voiceGroup.delete', () => void useClipStore.getState().deleteSelectedTrack());
  enable('track.prev', () => useAppStore.getState().switchVoiceByStep(-1));
  enable('track.next', () => useAppStore.getState().switchVoiceByStep(1));
  enable('edit.undo', () => void runUndo());
  enable('edit.redo', () => void runRedo());

  // Ctrl+M 导出视频（打开导出配置与进度窗口，与界面图标按钮共用 openModal）
  enable('export.open', () => useExportStore.getState().openModal());

  // Ctrl+S 保存字幕（在文字输入组件内也放行）
  enable('subtitle.save', () => {
    if (commandBridge.saveSubtitlesNow) {
      void commandBridge.saveSubtitlesNow();
    }
  });

  for (const action of actions) shortcutManager.register(action);
  shortcutManager.start();
}

// 在组件挂载前完成 Host 注入，保证首次自动 openProject 触发兼容检测时可直接读取 store 与 <video>
registerMediaCompatHost(
  buildDefaultMediaCompatHost({
    useAppStoreGetState: () => useAppStore.getState(),
    useAppStoreSetState: (patch) => useAppStore.setState(patch),
    // libmpv 主链路不渲染 HTML <video>，Host 的 HTMLVideoElement 接口返回 null（走原生播放状态）
    getVideoElement: () => null,
    pauseAudioEngine: () => audioEngine.pauseManual(),
    resumeAudioEngine: () => audioEngine.playFromTransport(),
  }),
);

export default function App() {
  const ready = useAppStore((s) => s.ready);
  const initError = useAppStore((s) => s.initError);
  const layout = useAppStore((s) => s.layout);
  const fullscreen = useAppStore((s) => s.fullscreen);
  const settingsOpen = useAppStore((s) => s.settingsOpen);
  const pendingLayout = useAppStore((s) => s.pendingLayout);
  const toasts = useAppStore((s) => s.toasts);
  const updateLayout = useAppStore((s) => s.updateLayout);

  useEffect(() => {
    if (initStarted) return;
    initStarted = true;
    useSubtitleTaskStore.getState().subscribeEvents();
    void useTaskStore.getState().subscribe();
    void useAppStore.getState().init();
    registerShortcuts();
    return () => shortcutManager.stop();
  }, []);

  // 原生窗口全屏状态对账（处理 F11 / 系统快捷键退出全屏时 store.fullscreen 不更新导致底部时间轴残留的问题）
  useEffect(() => {
    if (!ready) return;
    const disposeCursor = attachCursorAutoHide();
    let disposed = false;
    let cleanup: (() => void) | null = null;
    void watchNativeFullscreen().then((un) => {
      if (disposed) un();
      else cleanup = un;
    });

    const onF11 = (e: KeyboardEvent) => {
      if (e.key === 'F11') {
        e.preventDefault();
        e.stopPropagation();
        void toggleFullscreen();
      }
    };
    window.addEventListener('keydown', onF11, true);
    return () => {
      disposeCursor();
      disposed = true;
      cleanup?.();
      window.removeEventListener('keydown', onF11, true);
    };
  }, [ready]);

  useEffect(() => {
    useExportStore.getState().subscribeEvents();
    const onOpenExport = () => useExportStore.getState().openModal();
    window.addEventListener('es:open-export', onOpenExport);
    return () => window.removeEventListener('es:open-export', onOpenExport);
  }, []);

  // 资料库与磁盘自动同步：用户在系统文件管理器中直接删除项目文件夹/project.json 时自动移除列表项并清理选中态；
  // 外部拷入/回收站还原的有效项目也自动出现。切回窗口或页面重新可见时立即对账一次。
  useEffect(() => {
    if (!ready) return;
    const tick = () => {
      void useAppStore.getState().syncProjectsFromDisk();
    };
    const onVisible = () => {
      if (!document.hidden) tick();
    };
    const interval = window.setInterval(tick, 1500);
    window.addEventListener('focus', tick);
    document.addEventListener('visibilitychange', onVisible);
    return () => {
      window.clearInterval(interval);
      window.removeEventListener('focus', tick);
      document.removeEventListener('visibilitychange', onVisible);
    };
  }, [ready]);

  const shortcutsOverrides = useAppStore((s) => s.settings.shortcuts);
  useEffect(() => {
    if (ready) syncShortcutOverrides(shortcutsOverrides);
  }, [ready, shortcutsOverrides]);

  useEffect(() => {
    const media = window.matchMedia('(prefers-color-scheme: dark)');
    const onChange = () => {
      const { appearance } = useAppStore.getState();
      if (appearance.followSystem) void useAppStore.getState().setAppearance({});
    };
    media.addEventListener('change', onChange);
    return () => media.removeEventListener('change', onChange);
  }, []);

  if (!ready) {
    return <div className="es-boot">正在启动…</div>;
  }

  if (initError) {
    return (
      <div className="es-boot es-boot-error">
        <AlertCircle size={22} />
        <div>
          <p>启动失败</p>
          <p className="es-boot-detail">{initError}</p>
        </div>
      </div>
    );
  }

  const tlCollapsed = Boolean(layout.timelineCollapsed);
  const shellStyle = {
    '--es-left-panel-width': `${layout.leftWidth}px`,
    '--es-right-panel-width': `${layout.rightWidth}px`,
    '--es-timeline-height': `${tlCollapsed ? 32 : layout.timelineHeight}px`,
  } as React.CSSProperties;

  return (
    <div
      className={`app-shell${fullscreen ? ' is-fullscreen' : ''}`}
      style={shellStyle}
    >
      {/* 真全屏：从 DOM 树直接卸载左右面板、分隔条与底部时间轴（而不仅是 CSS 隐藏），确保全屏只剩视频画面 */}
      {!fullscreen && (
        <>
          {!layout.leftCollapsed && <FileTree />}

          <Splitter
            orientation="vertical"
            id="es-toggle-left"
            label="调整左栏宽度"
            collapsed={layout.leftCollapsed}
            onToggle={() => updateLayout({ leftCollapsed: !layout.leftCollapsed }, true)}
            onDelta={(delta) => updateLayout({ leftWidth: layout.leftWidth + delta })}
            onEnd={() => updateLayout({}, true)}
          />
        </>
      )}

      <main className="es-center">
        <div className="es-player-area">
          <VideoPlayer />
        </div>
        {!fullscreen && (
          <>
            {!tlCollapsed && (
              <Splitter
                orientation="horizontal"
                label="调整播放区与时间轴高度"
                onDelta={(delta) => updateLayout({ timelineHeight: layout.timelineHeight - delta })}
                onEnd={() => updateLayout({}, true)}
              />
            )}
            <div className="es-timeline-area">
              <Timeline />
            </div>
          </>
        )}
      </main>

      {!fullscreen && (
        <>
          <Splitter
            orientation="vertical"
            id="es-toggle-right"
            label="调整右栏宽度"
            collapsed={layout.rightCollapsed}
            onToggle={() => updateLayout({ rightCollapsed: !layout.rightCollapsed }, true)}
            onDelta={(delta) => updateLayout({ rightWidth: layout.rightWidth - delta })}
            onEnd={() => updateLayout({}, true)}
          />

          {!layout.rightCollapsed && <SubtitlePanel />}
        </>
      )}

      {settingsOpen && <SettingsModal />}
      <AiThemeStudioModal />
      <ExportModal />
      <MkvSubtitleModal />

      {pendingLayout && (
        <div className="es-modal-backdrop">
          <div className="es-modal es-modal-small" role="dialog" aria-modal="true">
            <header className="es-modal-head">
              <h2>应用主题的布局建议？</h2>
            </header>
            <div className="es-modal-body">
              <p>
                主题「{pendingLayout.themeName}」包含布局建议。应用后会改变你当前的面板尺寸；不应用则保留现有布局。
              </p>
              <div className="es-row es-row-end">
                <button
                  type="button"
                  className="es-button"
                  onClick={() => useAppStore.getState().dismissPendingLayout()}
                >
                  保留现有布局
                </button>
                <button
                  type="button"
                  className="es-button es-button-primary"
                  onClick={() => useAppStore.getState().applyPendingLayout()}
                >
                  <Check size={14} /> 应用布局建议
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      <div className="es-toasts" role="status" aria-live="polite">
        {toasts.map((toast) => (
          <div key={toast.id} className={`es-toast es-toast-${toast.kind}`}>
            <span>{toast.text}</span>
            <button
              type="button"
              className="es-icon-button"
              aria-label="关闭提示"
              onClick={() => useAppStore.getState().dismissToast(toast.id)}
            >
              <X size={14} />
            </button>
          </div>
        ))}
      </div>
    </div>
  );
}
