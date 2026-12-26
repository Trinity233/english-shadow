import { useEffect, useState } from 'react';
import { Palette, RotateCcw, Sparkles, X } from 'lucide-react';
import { api } from '../api';
import { useAppStore } from '../store';
import { systemPrefersDark, themeFamilies } from '../theme/themeEngine';
import type { ThemeFile } from '../theme/themeEngine';
import { MicSettingsPanel } from './MicSettingsPanel';
import { StorageSettingsPanel } from './StorageSettingsPanel';
import { AiProcessingSettingsPanel } from './AiProcessingSettingsPanel';
import { ShortcutSettingsPanel } from './ShortcutSettingsPanel';

type Tab = 'appearance' | 'storage' | 'mic' | 'ai' | 'shortcuts';

const TABS: Array<{ id: Tab; label: string }> = [
  { id: 'appearance', label: '外观' },
  { id: 'storage', label: '存储' },
  { id: 'mic', label: '麦克风' },
  { id: 'ai', label: 'AI 与处理' },
  { id: 'shortcuts', label: '快捷键' },
];

/** 设置中心（阶段 5 完整整合）：外观与主题管理、文件与存储、麦克风与音频、AI 与处理、自定义快捷键。 */
export function SettingsModal() {
  const appearance = useAppStore((s) => s.appearance);
  const setAppearance = useAppStore((s) => s.setAppearance);
  const resetLayout = useAppStore((s) => s.resetLayout);
  const setSettingsOpen = useAppStore((s) => s.setSettingsOpen);
  const openThemeStudio = useAppStore((s) => s.openThemeStudio);
  const applyLibraryRootSwitch = useAppStore((s) => s.applyLibraryRootSwitch);
  const pushToast = useAppStore((s) => s.pushToast);

  const [tab, setTab] = useState<Tab>('appearance');
  const [customThemes, setCustomThemes] = useState<ThemeFile[]>([]);
  const families = themeFamilies();

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setSettingsOpen(false);
    };
    window.addEventListener('keydown', onKey);
    void api
      .themeListLibrary()
      .then((lib) => setCustomThemes(lib.custom))
      .catch(() => undefined);
    return () => window.removeEventListener('keydown', onKey);
  }, [setSettingsOpen]);

  const currentDark = appearance.followSystem
    ? systemPrefersDark()
    : appearance.customTheme && appearance.customTheme.themeId === appearance.themeId
      ? appearance.customTheme.appearance.mode === 'dark'
      : appearance.themeId.endsWith('-dark');
  const mode: 'system' | 'light' | 'dark' = appearance.followSystem
    ? 'system'
    : currentDark
      ? 'dark'
      : 'light';

  const setMode = (next: 'system' | 'light' | 'dark') => {
    const family = families.find((f) => f.family === appearance.themeFamily) ?? families[0];
    if (next === 'system') {
      void setAppearance({ followSystem: true, customTheme: null });
      return;
    }
    void setAppearance({
      followSystem: false,
      themeId: next === 'dark' ? family.dark : family.light,
      customTheme: null,
    });
  };

  const setFamily = (familyName: string) => {
    const family = families.find((f) => f.family === familyName) ?? families[0];
    void setAppearance({
      themeFamily: family.family,
      themeId: currentDark ? family.dark : family.light,
      followSystem: false,
      customTheme: null,
    });
  };

  const resetDefaultTheme = () => {
    void setAppearance({
      themeId: 'default-light',
      themeFamily: 'default',
      followSystem: false,
      customTheme: null,
    });
    pushToast('info', '已恢复默认主题（主题选择已保存，重启后生效）');
  };

  const activeCustomId =
    appearance.customTheme && !appearance.followSystem ? appearance.themeId : null;

  return (
    <div className="es-modal-backdrop" onClick={() => setSettingsOpen(false)}>
      <div
        className="es-modal"
        role="dialog"
        aria-modal="true"
        aria-label="设置"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="es-modal-head">
          <h2>设置</h2>
          <button
            type="button"
            className="es-icon-button"
            aria-label="关闭设置"
            onClick={() => setSettingsOpen(false)}
          >
            <X size={16} />
          </button>
        </header>

        <div className="es-modal-body">
          <nav className="es-tabs" aria-label="设置类别">
            {TABS.map((item) => (
              <button
                key={item.id}
                type="button"
                id={`es-tab-${item.id}`}
                className={`es-tab${tab === item.id ? ' is-active' : ''}`}
                onClick={() => setTab(item.id)}
              >
                {item.label}
              </button>
            ))}
          </nav>

          <div className="es-tab-panel">
            {tab === 'appearance' && (
              <>
                <div className="es-field">
                  <span className="es-field-label">外观模式</span>
                  <div className="es-segmented">
                    {(
                      [
                        ['light', '浅色'],
                        ['dark', '深色'],
                        ['system', '跟随系统'],
                      ] as const
                    ).map(([value, label]) => (
                      <button
                        key={value}
                        type="button"
                        className={`es-segment${mode === value ? ' is-active' : ''}`}
                        onClick={() => setMode(value)}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="es-field">
                  <span className="es-field-label">内置配色主题</span>
                  <div className="es-theme-list">
                    {families.map((family) => (
                      <button
                        key={family.family}
                        type="button"
                        className={`es-theme-chip${appearance.themeFamily === family.family && !activeCustomId ? ' is-active' : ''}`}
                        onClick={() => setFamily(family.family)}
                      >
                        {family.name}
                      </button>
                    ))}
                  </div>
                  <p className="es-hint">
                    主题只改变设计令牌（颜色、字体、控件风格、间距），不会改动你自行调整的面板尺寸。布局建议仅在确认后应用。
                  </p>
                </div>

                <div className="es-field">
                  <span className="es-field-label">AI 主题设计工作室（AI Theme Studio）</span>
                  <p className="es-hint">
                    支持 BYOK 配置 OpenAI 兼容大模型生成主题、真实组件预览与确认应用、外部主题文件导入导出、自定义主题复制/重命名/删除与主题历史恢复。
                  </p>
                  <div className="es-row">
                    <button
                      type="button"
                      id="es-btn-open-theme-studio"
                      className="es-button es-button-primary"
                      onClick={() => openThemeStudio()}
                    >
                      <Sparkles size={14} /> 打开 AI 主题设计工作室
                    </button>
                    <button
                      type="button"
                      id="es-btn-reset-theme-default"
                      className="es-button"
                      onClick={resetDefaultTheme}
                    >
                      <RotateCcw size={14} /> 恢复默认主题
                    </button>
                  </div>
                </div>

                {customThemes.length > 0 && (
                  <div className="es-field">
                    <span className="es-field-label">我的自定义主题（已保存到本地）</span>
                    <div className="es-theme-list">
                      {customThemes.map((t) => (
                        <button
                          key={t.themeId}
                          type="button"
                          className={`es-theme-chip${activeCustomId === t.themeId ? ' is-active' : ''}`}
                          data-theme-id={t.themeId}
                          title={t.description || t.name}
                          onClick={() =>
                            void setAppearance({
                              themeId: t.themeId,
                              followSystem: false,
                              customTheme: t,
                            })
                          }
                        >
                          <Palette size={12} /> {t.name}
                        </button>
                      ))}
                    </div>
                  </div>
                )}

                <div className="es-field">
                  <span className="es-field-label">工作区布局</span>
                  <button type="button" className="es-button" onClick={resetLayout}>
                    <RotateCcw size={14} /> 恢复默认布局
                  </button>
                </div>
              </>
            )}

            {tab === 'storage' && (
              <StorageSettingsPanel
                onLibraryChanged={async (libraryRoot, projects) => {
                  await applyLibraryRootSwitch(libraryRoot, projects);
                }}
              />
            )}

            {tab === 'mic' && <MicSettingsPanel />}

            {tab === 'ai' && <AiProcessingSettingsPanel />}

            {tab === 'shortcuts' && <ShortcutSettingsPanel />}
          </div>
        </div>
      </div>
    </div>
  );
}
