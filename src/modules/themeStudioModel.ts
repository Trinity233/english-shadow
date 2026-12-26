/**
 * AI Theme Studio 纯逻辑模型（不依赖 DOM/window 顶层副作用，可在 vitest node 环境直接测试）。
 * - 前端二次严格校验（在 AJV Schema + 危险内容扫描之上显式补齐嵌套白名单与文件大小检查）
 * - 明确标注非 AI 的离线本地预设模板（无 Key 时离线体验）
 * - 真实令牌差异摘要与当前生效主题解析
 */
import type { AppearanceSettings } from '../types';
import {
  builtinThemes,
  findTheme,
  resolveThemeId,
  validateTheme,
  type ThemeFile,
} from '../theme/themeEngine';

const MAX_THEME_BYTES = 256 * 1024;

const TOP_LEVEL_KEYS = new Set([
  'format',
  'schemaVersion',
  'themeId',
  'name',
  'description',
  'author',
  'createdAt',
  'appearance',
  'designTokens',
  'componentStyles',
  'optionalLayoutPreset',
]);
const COLOR_KEYS = new Set([
  'appBackground',
  'panelBackground',
  'secondaryBackground',
  'primaryText',
  'secondaryText',
  'borderColor',
  'accentColor',
  'successColor',
  'warningColor',
  'errorColor',
  'waveformColors',
]);
const WAVEFORM_COLOR_KEYS = new Set([
  'background',
  'backgroundTrack',
  'originalVoice',
  'recording',
  'playhead',
  'clipHighlight',
  'gridLine',
  'selectedTrack',
]);
const TYPOGRAPHY_KEYS = new Set(['fontFamily', 'fontSize', 'fontWeight', 'lineHeight', 'letterSpacing']);
const COMPONENT_TOKEN_KEYS = new Set([
  'buttonStyle',
  'inputStyle',
  'menuStyle',
  'cardStyle',
  'borderRadius',
  'shadowStyle',
  'panelStyle',
]);
const LAYOUT_KEYS = new Set([
  'leftPanelWidth',
  'rightPanelWidth',
  'timelineHeight',
  'panelSpacing',
  'contentSpacing',
]);
const REGION_KEYS = new Set([
  'videoPlayerStyle',
  'timelineStyle',
  'audioTrackHeight',
  'waveformStyle',
  'subtitleStyle',
  'subtitleHighlight',
  'countdownStyle',
]);
const COMPONENT_STYLE_COMPONENTS = new Set([
  'player',
  'timeline',
  'subtitlePanel',
  'fileTree',
  'button',
  'input',
  'menu',
  'card',
  'settingsPanel',
  'aiThemeStudio',
]);
const COMPONENT_STYLE_PROPS = new Set([
  'background',
  'borderColor',
  'textColor',
  'borderRadius',
  'shadow',
  'padding',
  'opacity',
  'backdropBlur',
]);

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return typeof v === 'object' && v !== null && !Array.isArray(v);
}

function checkWhitelist(obj: unknown, allowed: Set<string>, label: string, errors: string[]): void {
  if (!isPlainObject(obj)) return;
  for (const key of Object.keys(obj)) {
    if (!allowed.has(key)) {
      errors.push(`${label} 含不支持的字段：${key}`);
    }
  }
}

export function formatValidationErrors(errors: string[]): string {
  if (!errors || errors.length === 0) return '';
  const head = errors.slice(0, 6).map((e, i) => `${i + 1}. ${e}`).join('\n');
  return errors.length > 6 ? `${head}\n…（另有 ${errors.length - 6} 项问题）` : head;
}

/** 前端严格二次校验：Schema AJV + 危险内容扫描 + 显式白名单 + 大小 + ID 路径安全。 */
export function strictValidateTheme(candidate: unknown): { ok: boolean; errors: string[] } {
  const errors: string[] = [];

  try {
    const jsonText = JSON.stringify(candidate);
    if (typeof jsonText === 'string' && new TextEncoder().encode(jsonText).length > MAX_THEME_BYTES) {
      errors.push('主题文件超过 256KB 大小上限');
    }
  } catch {
    errors.push('主题对象无法序列化为 JSON');
  }

  const baseResult = validateTheme(candidate);
  errors.push(...baseResult.errors);

  if (!isPlainObject(candidate)) {
    return { ok: false, errors };
  }

  checkWhitelist(candidate, TOP_LEVEL_KEYS, '顶层', errors);

  const themeId = candidate.themeId;
  if (typeof themeId !== 'string' || !/^[a-z0-9][a-z0-9_-]{2,63}$/.test(themeId) || themeId.includes('..')) {
    errors.push('themeId 格式不安全（仅允许 3~64 位小写字母数字开头的标识符，禁止 ../ 等路径字符）');
  }

  checkWhitelist(candidate.appearance, new Set(['mode']), 'appearance', errors);

  if (isPlainObject(candidate.designTokens)) {
    const dt = candidate.designTokens;
    checkWhitelist(dt, new Set(['colors', 'typography', 'components', 'layout', 'regions']), 'designTokens', errors);
    checkWhitelist(dt.colors, COLOR_KEYS, 'designTokens.colors', errors);
    if (isPlainObject(dt.colors)) {
      checkWhitelist(dt.colors.waveformColors, WAVEFORM_COLOR_KEYS, 'designTokens.colors.waveformColors', errors);
    }
    checkWhitelist(dt.typography, TYPOGRAPHY_KEYS, 'designTokens.typography', errors);
    checkWhitelist(dt.components, COMPONENT_TOKEN_KEYS, 'designTokens.components', errors);
    checkWhitelist(dt.layout, LAYOUT_KEYS, 'designTokens.layout', errors);
    checkWhitelist(dt.regions, REGION_KEYS, 'designTokens.regions', errors);
  }

  if (isPlainObject(candidate.componentStyles)) {
    checkWhitelist(candidate.componentStyles, COMPONENT_STYLE_COMPONENTS, 'componentStyles', errors);
    for (const [comp, styleObj] of Object.entries(candidate.componentStyles)) {
      if (COMPONENT_STYLE_COMPONENTS.has(comp)) {
        checkWhitelist(styleObj, COMPONENT_STYLE_PROPS, `componentStyles.${comp}`, errors);
      }
    }
  }

  checkWhitelist(candidate.optionalLayoutPreset, new Set(['preset', 'note']), 'optionalLayoutPreset', errors);

  // 去重（AJV 白名单与手动白名单可能报同一字段）
  const unique = Array.from(new Set(errors));
  return { ok: unique.length === 0, errors: unique };
}

// ============================================================================
// 离线本地预设（非 AI 输出，UI 中必须明确标注）
// ============================================================================

export interface OfflineThemePreset {
  key: string;
  name: string;
  summary: string;
  mode: 'light' | 'dark';
  colors: Partial<Record<string, string>>;
  waveformColors: Partial<Record<string, string>>;
  typography?: ThemeFile['designTokens']['typography'];
  components?: Record<string, string>;
  layout?: Record<string, number>;
  regions?: Record<string, string | number>;
  optionalLayoutPreset?: { preset: string; note?: string };
}

export const OFFLINE_THEME_PRESETS: OfflineThemePreset[] = [
  {
    key: 'obsidian-minimal',
    name: 'Obsidian 深色极简（本地预设）',
    summary: '深蓝灰背景、低对比边框、柔和蓝紫强调色、小圆角极简按钮，字幕区加宽至 420px',
    mode: 'dark',
    colors: {
      appBackground: '#161922',
      panelBackground: '#1D212C',
      secondaryBackground: '#252A38',
      primaryText: '#E5E8F0',
      secondaryText: '#98A0B3',
      borderColor: '#2B3142',
      accentColor: '#8B7CF6',
      successColor: '#5FB58A',
      warningColor: '#E0B054',
      errorColor: '#E06C75',
    },
    waveformColors: {
      background: '#181C26',
      backgroundTrack: '#7C86A0',
      originalVoice: '#8B7CF6',
      playhead: '#E06C75',
      clipHighlight: '#8B7CF633',
      gridLine: '#272D3B',
      selectedTrack: '#8B7CF640',
    },
    typography: { fontFamily: 'system', fontSize: 'medium', fontWeight: 'regular', lineHeight: 1.5, letterSpacing: 'normal' },
    components: { buttonStyle: 'minimal', inputStyle: 'filled', menuStyle: 'flat', cardStyle: 'flat', borderRadius: 'small', shadowStyle: 'none', panelStyle: 'flat' },
    layout: { leftPanelWidth: 250, rightPanelWidth: 420, timelineHeight: 240, panelSpacing: 6, contentSpacing: 10 },
    regions: { videoPlayerStyle: 'minimal', timelineStyle: 'minimal', audioTrackHeight: 52, waveformStyle: 'filled', subtitleStyle: 'plain', subtitleHighlight: 'text', countdownStyle: 'ring-minimal' },
    optionalLayoutPreset: { preset: 'wide-subtitle', note: '字幕区加宽建议（需确认）' },
  },
  {
    key: 'warm-paper',
    name: '米白护眼纸感（本地预设）',
    summary: '暖米白背景、深棕灰正文、柔和茶色强调，适合长时间阅读字幕',
    mode: 'light',
    colors: {
      appBackground: '#F5EFE4',
      panelBackground: '#FBF7EE',
      secondaryBackground: '#EEE6D7',
      primaryText: '#3A322B',
      secondaryText: '#7A6E61',
      borderColor: '#E2D8C6',
      accentColor: '#B3783E',
      successColor: '#5E8B57',
      warningColor: '#C28A2C',
      errorColor: '#C0563F',
    },
    waveformColors: {
      background: '#F1EADB',
      backgroundTrack: '#8A7D6D',
      originalVoice: '#B3783E',
      playhead: '#C0563F',
      clipHighlight: '#B3783E2E',
      gridLine: '#E2D8C6',
      selectedTrack: '#B3783E40',
    },
    typography: { fontFamily: 'system', fontSize: 'medium', fontWeight: 'regular', lineHeight: 1.6, letterSpacing: 'normal' },
    components: { buttonStyle: 'outline', inputStyle: 'outlined', menuStyle: 'elevated', cardStyle: 'soft', borderRadius: 'medium', shadowStyle: 'subtle', panelStyle: 'soft' },
    layout: { leftPanelWidth: 260, rightPanelWidth: 360, timelineHeight: 230, panelSpacing: 10, contentSpacing: 14 },
    regions: { videoPlayerStyle: 'flat', timelineStyle: 'minimal', audioTrackHeight: 56, waveformStyle: 'bars', subtitleStyle: 'card', subtitleHighlight: 'background', countdownStyle: 'ring' },
    optionalLayoutPreset: { preset: 'balanced' },
  },
  {
    key: 'blue-gray-studio',
    name: '蓝灰音频工作站（本地预设）',
    summary: '冷蓝灰专业面板、青蓝强调色、专业工作站时间轴与较高时间轴区域',
    mode: 'dark',
    colors: {
      appBackground: '#1B2430',
      panelBackground: '#222E3D',
      secondaryBackground: '#2B3A4C',
      primaryText: '#E3ECF5',
      secondaryText: '#9BB0C7',
      borderColor: '#35475C',
      accentColor: '#3FC1D9',
      successColor: '#4CC38A',
      warningColor: '#E5B455',
      errorColor: '#F07178',
    },
    waveformColors: {
      background: '#192330',
      backgroundTrack: '#8AA4BE',
      originalVoice: '#3FC1D9',
      playhead: '#F07178',
      clipHighlight: '#3FC1D92E',
      gridLine: '#2F4156',
      selectedTrack: '#3FC1D940',
    },
    typography: { fontFamily: 'system', fontSize: 'medium', fontWeight: 'medium', lineHeight: 1.45, letterSpacing: 'normal' },
    components: { buttonStyle: 'solid', inputStyle: 'filled', menuStyle: 'elevated', cardStyle: 'outlined', borderRadius: 'small', shadowStyle: 'subtle', panelStyle: 'bordered' },
    layout: { leftPanelWidth: 280, rightPanelWidth: 360, timelineHeight: 320, panelSpacing: 8, contentSpacing: 10 },
    regions: { videoPlayerStyle: 'cinema', timelineStyle: 'workstation', audioTrackHeight: 64, waveformStyle: 'bars', subtitleStyle: 'card', subtitleHighlight: 'underline', countdownStyle: 'pulse' },
    optionalLayoutPreset: { preset: 'wide-timeline' },
  },
  {
    key: 'high-contrast-focus',
    name: '高对比专注深色（本地预设）',
    summary: '近纯黑背景、纯白文字、醒目金黄强调色与高对比边框，弱光环境专注学习',
    mode: 'dark',
    colors: {
      appBackground: '#050608',
      panelBackground: '#0C0E12',
      secondaryBackground: '#151922',
      primaryText: '#FFFFFF',
      secondaryText: '#C8D0DC',
      borderColor: '#4A5568',
      accentColor: '#FFD43B',
      successColor: '#40C057',
      warningColor: '#FFC107',
      errorColor: '#FF6B6B',
    },
    waveformColors: {
      background: '#080A0E',
      backgroundTrack: '#B0BACB',
      originalVoice: '#FFD43B',
      playhead: '#FF6B6B',
      clipHighlight: '#FFD43B33',
      gridLine: '#222936',
      selectedTrack: '#FFD43B45',
    },
    typography: { fontFamily: 'system', fontSize: 'medium', fontWeight: 'semibold', lineHeight: 1.55, letterSpacing: 'normal' },
    components: { buttonStyle: 'solid', inputStyle: 'outlined', menuStyle: 'flat', cardStyle: 'outlined', borderRadius: 'medium', shadowStyle: 'none', panelStyle: 'bordered' },
    layout: { leftPanelWidth: 250, rightPanelWidth: 380, timelineHeight: 260, panelSpacing: 8, contentSpacing: 12 },
    regions: { videoPlayerStyle: 'cinema', timelineStyle: 'workstation', audioTrackHeight: 60, waveformStyle: 'line', subtitleStyle: 'plain', subtitleHighlight: 'underline', countdownStyle: 'ring' },
    optionalLayoutPreset: { preset: 'balanced' },
  },
];

export function buildOfflinePresetTheme(presetKey: string, baseTheme: ThemeFile): ThemeFile {
  const preset = OFFLINE_THEME_PRESETS.find((p) => p.key === presetKey);
  if (!preset) {
    throw new Error(`未知的离线预设：${presetKey}`);
  }
  const next = JSON.parse(JSON.stringify(baseTheme)) as ThemeFile;
  next.format = 'english-shadow-theme';
  next.schemaVersion = 1;
  next.themeId = `${preset.key}-local`;
  next.name = preset.name;
  next.description = `${preset.summary}。本地预设生成（未调用云端 AI），非大模型输出。`;
  next.author = 'English Shadow 本地预设';
  next.appearance = { mode: preset.mode };

  const mergedColors: Record<string, string> = { ...(next.designTokens.colors as unknown as Record<string, string>) };
  Object.assign(mergedColors, preset.colors);
  const mergedWave: Record<string, string> = { ...next.designTokens.colors.waveformColors };
  Object.assign(mergedWave, preset.waveformColors);
  next.designTokens = {
    ...next.designTokens,
    colors: {
      ...mergedColors,
      waveformColors: mergedWave,
    } as ThemeFile['designTokens']['colors'],
    typography: { ...(next.designTokens.typography ?? {}), ...(preset.typography ?? {}) },
    components: { ...(next.designTokens.components ?? {}), ...(preset.components ?? {}) },
    layout: { ...(next.designTokens.layout ?? {}), ...(preset.layout ?? {}) },
    regions: { ...(next.designTokens.regions ?? {}), ...(preset.regions ?? {}) },
  };
  if (preset.optionalLayoutPreset) {
    next.optionalLayoutPreset = { ...preset.optionalLayoutPreset };
  } else {
    delete next.optionalLayoutPreset;
  }
  return next;
}

// ============================================================================
// 差异摘要与当前主题解析
// ============================================================================

const COLOR_LABELS: Record<string, string> = {
  appBackground: '应用背景',
  panelBackground: '面板背景',
  secondaryBackground: '次级背景',
  primaryText: '主文字',
  secondaryText: '次文字',
  borderColor: '边框',
  accentColor: '强调色',
  successColor: '成功色',
  warningColor: '警告色',
  errorColor: '错误色',
};
const RADIUS_LABELS: Record<string, string> = { none: '直角', small: '小圆角', medium: '中圆角', large: '大圆角', pill: '胶囊圆角' };
const BUTTON_LABELS: Record<string, string> = { solid: '实色', outline: '描边', minimal: '极简', ghost: '幽灵' };

export function diffThemeTokenSummary(base: ThemeFile, next: ThemeFile): string[] {
  const out: string[] = [];
  const bc = base.designTokens.colors;
  const nc = next.designTokens.colors;

  let colorChanged = 0;
  const notableColorChanges: string[] = [];
  for (const [key, label] of Object.entries(COLOR_LABELS)) {
    if (bc[key] !== nc[key]) {
      colorChanged += 1;
      if (key === 'accentColor' || key === 'appBackground' || key === 'panelBackground') {
        notableColorChanges.push(`${label} ${bc[key]} → ${nc[key]}`);
      }
    }
  }
  const bWave = bc.waveformColors ?? {};
  const nWave = nc.waveformColors ?? {};
  for (const key of Object.keys(nWave)) {
    if (bWave[key] !== nWave[key]) colorChanged += 1;
  }
  if (colorChanged > 0) {
    out.push(
      `颜色令牌：${colorChanged} 项变化${notableColorChanges.length ? `（${notableColorChanges.slice(0, 2).join('、')}）` : ''}`,
    );
  }

  const bt = base.designTokens.typography ?? {};
  const nt = next.designTokens.typography ?? {};
  const typeDiffs: string[] = [];
  if (bt.fontSize !== nt.fontSize) typeDiffs.push(`字号 ${bt.fontSize ?? '默认'} → ${nt.fontSize ?? '默认'}`);
  if (bt.fontWeight !== nt.fontWeight) typeDiffs.push(`字重 ${bt.fontWeight ?? '默认'} → ${nt.fontWeight ?? '默认'}`);
  if (bt.lineHeight !== nt.lineHeight) typeDiffs.push(`行高 ${bt.lineHeight ?? 1.5} → ${nt.lineHeight ?? 1.5}`);
  if (typeDiffs.length) out.push(`排版变化：${typeDiffs.join('、')}`);

  const bComp = base.designTokens.components ?? {};
  const nComp = next.designTokens.components ?? {};
  const compDiffs: string[] = [];
  if (bComp.borderRadius !== nComp.borderRadius) {
    compDiffs.push(`圆角 ${RADIUS_LABELS[bComp.borderRadius ?? ''] ?? bComp.borderRadius} → ${RADIUS_LABELS[nComp.borderRadius ?? ''] ?? nComp.borderRadius}`);
  }
  if (bComp.buttonStyle !== nComp.buttonStyle) {
    compDiffs.push(`按钮 ${BUTTON_LABELS[bComp.buttonStyle ?? ''] ?? bComp.buttonStyle} → ${BUTTON_LABELS[nComp.buttonStyle ?? ''] ?? nComp.buttonStyle}`);
  }
  if (bComp.cardStyle !== nComp.cardStyle) compDiffs.push(`卡片样式 → ${nComp.cardStyle}`);
  if (bComp.panelStyle !== nComp.panelStyle) compDiffs.push(`面板样式 → ${nComp.panelStyle}`);
  if (compDiffs.length) out.push(`组件风格：${compDiffs.join('、')}`);

  const bLayout = base.designTokens.layout ?? {};
  const nLayout = next.designTokens.layout ?? {};
  const layoutDiffs: string[] = [];
  for (const [key, label] of [
    ['leftPanelWidth', '文件树宽度'],
    ['rightPanelWidth', '字幕区宽度'],
    ['timelineHeight', '时间轴高度'],
  ] as const) {
    if (bLayout[key] !== nLayout[key]) layoutDiffs.push(`${label} ${bLayout[key] ?? '-'} → ${nLayout[key] ?? '-'}px`);
  }
  const presetChanged = base.optionalLayoutPreset?.preset !== next.optionalLayoutPreset?.preset;
  if (layoutDiffs.length || presetChanged) {
    out.push(`布局建议变化（应用前需确认）：${layoutDiffs.join('、') || `预设 ${next.optionalLayoutPreset?.preset ?? ''}`}`);
  }

  const bReg = base.designTokens.regions ?? {};
  const nReg = next.designTokens.regions ?? {};
  const regDiffs: string[] = [];
  if (bReg.timelineStyle !== nReg.timelineStyle) regDiffs.push(`时间轴 ${bReg.timelineStyle} → ${nReg.timelineStyle}`);
  if (bReg.waveformStyle !== nReg.waveformStyle) regDiffs.push(`波形 ${bReg.waveformStyle} → ${nReg.waveformStyle}`);
  if (bReg.subtitleStyle !== nReg.subtitleStyle) regDiffs.push(`字幕 ${bReg.subtitleStyle} → ${nReg.subtitleStyle}`);
  if (regDiffs.length) out.push(`学习区域：${regDiffs.join('、')}`);

  return out;
}

export function currentResolvedTheme(appearance: AppearanceSettings, prefersDark?: boolean): ThemeFile {
  const dark =
    prefersDark ??
    (typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia('(prefers-color-scheme: dark)').matches
      : false);
  const resolvedId = resolveThemeId(appearance, dark);
  if (!appearance.followSystem && appearance.customTheme && appearance.customTheme.themeId === resolvedId) {
    return appearance.customTheme;
  }
  return findTheme(resolvedId) ?? findTheme('default-light') ?? builtinThemes()[0];
}
