import { describe, expect, it } from 'vitest';
import { builtinThemes, findTheme, type ThemeFile } from '../../theme/themeEngine';
import {
  OFFLINE_THEME_PRESETS,
  buildOfflinePresetTheme,
  currentResolvedTheme,
  diffThemeTokenSummary,
  formatValidationErrors,
  strictValidateTheme,
} from '../themeStudioModel';

function cloneDark(): ThemeFile {
  return JSON.parse(JSON.stringify(findTheme('default-dark')!)) as ThemeFile;
}

describe('themeStudioModel: strictValidateTheme', () => {
  it('内置主题全部通过严格校验（不误杀）', () => {
    const all = builtinThemes();
    expect(all.length).toBeGreaterThan(0);
    for (const theme of all) {
      const res = strictValidateTheme(theme);
      expect(res.ok, `内置主题 ${theme.themeId} 应通过：${res.errors.join('; ')}`).toBe(true);
      expect(res.errors).toEqual([]);
    }
  });

  it('场景 C：格式错误、未知版本、未知字段、嵌套未知键一律拒绝', () => {
    const badFormat = { ...cloneDark(), format: 'other-format' };
    expect(strictValidateTheme(badFormat).ok).toBe(false);

    const badVersion = { ...cloneDark(), schemaVersion: 999 };
    expect(strictValidateTheme(badVersion).ok).toBe(false);

    const topScript = { ...cloneDark(), script: 'alert(1)' };
    expect(strictValidateTheme(topScript).ok).toBe(false);

    const topUnknown = { ...cloneDark(), unknownField: 'x' } as unknown as ThemeFile;
    expect(strictValidateTheme(topUnknown).ok).toBe(false);

    const nestedColorUnknown = cloneDark();
    (nestedColorUnknown.designTokens.colors as Record<string, unknown>).customEvil = '#123456';
    expect(strictValidateTheme(nestedColorUnknown).ok).toBe(false);

    const nestedCompUnknown = cloneDark();
    nestedCompUnknown.designTokens.components = { ...nestedCompUnknown.designTokens.components, unknownStyle: 'x' };
    expect(strictValidateTheme(nestedCompUnknown).ok).toBe(false);

    const nestedTypographyUnknown = cloneDark();
    nestedTypographyUnknown.designTokens.typography = {
      ...(nestedTypographyUnknown.designTokens.typography ?? {}),
      cssUrl: 'x',
    } as unknown as ThemeFile['designTokens']['typography'];
    expect(strictValidateTheme(nestedTypographyUnknown).ok).toBe(false);
  });

  it('场景 C：脚本内容、危险键、路径穿越、超长名称、越界数值与超限大小一律拒绝', () => {
    const urlColor = cloneDark();
    urlColor.designTokens.colors.accentColor = 'url(javascript:alert(1))';
    expect(strictValidateTheme(urlColor).ok).toBe(false);

    const jsString = cloneDark();
    jsString.description = '背景使用 javascript:alert(1)';
    expect(strictValidateTheme(jsString).ok).toBe(false);

    const scriptTag = cloneDark();
    scriptTag.description = '<script>steal()</script>';
    expect(strictValidateTheme(scriptTag).ok).toBe(false);

    const onclickKey = cloneDark() as unknown as Record<string, unknown>;
    onclickKey.onclick = 'alert(1)';
    expect(strictValidateTheme(onclickKey).ok).toBe(false);

    const traversal = { ...cloneDark(), themeId: '../../evil' };
    expect(strictValidateTheme(traversal).ok).toBe(false);

    const traversalBackslash = { ...cloneDark(), themeId: '..\\evil' };
    expect(strictValidateTheme(traversalBackslash).ok).toBe(false);

    const longName = { ...cloneDark(), name: 'x'.repeat(65) };
    expect(strictValidateTheme(longName).ok).toBe(false);

    const outOfRange = cloneDark();
    outOfRange.designTokens.layout = { ...outOfRange.designTokens.layout, leftPanelWidth: 99999 };
    expect(strictValidateTheme(outOfRange).ok).toBe(false);

    const badColor = cloneDark();
    badColor.designTokens.colors.appBackground = 'rgb(0,0,0)';
    expect(strictValidateTheme(badColor).ok).toBe(false);

    const oversized = cloneDark();
    oversized.description = 'x'.repeat(300 * 1024);
    expect(strictValidateTheme(oversized).ok).toBe(false);
    expect(strictValidateTheme(oversized).errors.some((e) => e.includes('256KB'))).toBe(true);
  });
});

describe('themeStudioModel: 离线预设、差异摘要与当前主题解析', () => {
  it('4 款离线预设全部合法、标注本地预设且颜色与默认底不同', () => {
    expect(OFFLINE_THEME_PRESETS.length).toBeGreaterThanOrEqual(4);
    const base = cloneDark();
    for (const preset of OFFLINE_THEME_PRESETS) {
      const built = buildOfflinePresetTheme(preset.key, base);
      const check = strictValidateTheme(built);
      expect(check.ok, `${preset.key} 校验错误：${check.errors.join('; ')}`).toBe(true);
      expect(built.description).toContain('本地预设');
      expect(built.description).toContain('未调用云端 AI');
      expect(built.designTokens.colors.accentColor).not.toBe(base.designTokens.colors.accentColor);
      expect(built.designTokens.colors.appBackground).not.toBe(base.designTokens.colors.appBackground);
    }
  });

  it('diffThemeTokenSummary 真实比较令牌变化', () => {
    const base = cloneDark();
    expect(diffThemeTokenSummary(base, JSON.parse(JSON.stringify(base)))).toEqual([]);
    const presetTheme = buildOfflinePresetTheme('obsidian-minimal', base);
    const summary = diffThemeTokenSummary(base, presetTheme);
    expect(summary.length).toBeGreaterThan(0);
    expect(summary.some((line) => line.includes('颜色'))).toBe(true);
    expect(summary.some((line) => line.includes('布局'))).toBe(true);
  });

  it('currentResolvedTheme 正确选择自定义主题或内置主题', () => {
    const custom = buildOfflinePresetTheme('warm-paper', cloneDark());
    const customAppearance = {
      themeId: custom.themeId,
      themeFamily: 'default',
      followSystem: false,
      customTheme: custom,
    };
    expect(currentResolvedTheme(customAppearance, false).themeId).toBe(custom.themeId);
    expect(currentResolvedTheme(customAppearance, false).appearance.mode).toBe('light');
    expect(currentResolvedTheme({ themeId: 'default-dark', themeFamily: 'default', followSystem: false }, false).themeId).toBe('default-dark');
  });

  it('formatValidationErrors 可读拼接并限制条数', () => {
    expect(formatValidationErrors([])).toBe('');
    const formatted = formatValidationErrors(['a', 'b', 'c', 'd', 'e', 'f', 'g']);
    expect(formatted).toContain('1. a');
    expect(formatted).toContain('6. f');
    expect(formatted).not.toContain('7. g');
    expect(formatted).toContain('另有 1 项');
  });
});
