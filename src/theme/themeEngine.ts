/**
 * 主题引擎。
 *
 * 边界（任务书第十三部分）：
 * - 主题只能调整设计令牌、受控组件样式与有限布局预设；
 * - 绝不执行任何代码、不加载外部资源、不修改程序源代码；
 * - 所有主题必须通过本地 JSON Schema + 字段白名单 + 值域校验；
 * - 布局与主题分离：主题中的布局建议必须由用户确认后才写入布局。
 */
import Ajv2020 from 'ajv/dist/2020';
import themeSchema from '../../schemas/esh-theme.schema.json';
import tokensJson from '../../design/tokens.default.json';
import { BUILTIN_THEMES, THEME_FAMILIES } from './builtinThemes.generated';
import type { AppearanceSettings, LayoutState } from '../types';

export interface ThemeFile {
  format: string;
  schemaVersion: number;
  themeId: string;
  name: string;
  description?: string;
  author?: string;
  appearance: { mode: 'light' | 'dark' };
  designTokens: {
    colors: Record<string, string> & { waveformColors: Record<string, string> };
    typography?: {
      fontFamily?: string;
      fontSize?: string;
      fontWeight?: string;
      lineHeight?: number;
      letterSpacing?: string;
    };
    components?: Record<string, string>;
    layout?: Record<string, number>;
    regions?: Record<string, string | number>;
  };
  componentStyles?: Record<string, Record<string, string | number>>;
  optionalLayoutPreset?: { preset: string; note?: string };
}

export interface ThemeFamily {
  family: string;
  name: string;
  light: string;
  dark: string;
}

const scales = tokensJson.scales as {
  fontFamily: Record<string, string>;
  fontSize: Record<string, number>;
  fontWeight: Record<string, number>;
  letterSpacing: Record<string, string>;
  borderRadius: Record<string, number>;
  shadow: Record<string, string>;
};

// ---------- 校验 ----------

const ajv = new Ajv2020({ allErrors: true, strict: false });
const validateSchema = ajv.compile(themeSchema as object);

/**
 * 显式危险内容扫描：Schema 层面本就不存在这些字段，这里用于给出更明确的拒绝原因。
 * 键名必须**整词精确匹配**（不能用子串，否则会误伤 description 等合法字段）。
 */
const DANGEROUS_KEYS = new Set([
  'script',
  'html',
  'javascript',
  'eval',
  'exec',
  'command',
  'shell',
  'iframe',
  'srcdoc',
  'onload',
  'onclick',
  'onerror',
  'function',
  'import',
  'url',
  'path',
  'file',
  'object',
  'embed',
]);
const DANGEROUS_VALUE = /(javascript:|url\(|<script|expression\(|@import|data:text\/html)/i;

function scanDangerous(value: unknown, path: string, out: string[]): void {
  if (Array.isArray(value)) {
    value.forEach((item, index) => scanDangerous(item, `${path}/${index}`, out));
    return;
  }
  if (value && typeof value === 'object') {
    for (const [key, child] of Object.entries(value as Record<string, unknown>)) {
      const childPath = `${path}/${key}`;
      if (DANGEROUS_KEYS.has(key.toLowerCase())) {
        out.push(`字段 ${childPath} 命中危险键名规则`);
      }
      scanDangerous(child, childPath, out);
    }
    return;
  }
  if (typeof value === 'string' && DANGEROUS_VALUE.test(value)) {
    out.push(`字段 ${path} 含可疑内容`);
  }
}

export interface ValidationResult {
  ok: boolean;
  errors: string[];
}

export function validateTheme(candidate: unknown): ValidationResult {
  const errors: string[] = [];
  const schemaOk = validateSchema(candidate);
  if (!schemaOk) {
    for (const err of validateSchema.errors ?? []) {
      errors.push(`${err.instancePath || '/'} ${err.message ?? ''}`.trim());
    }
  }
  scanDangerous(candidate, '', errors);
  return { ok: errors.length === 0, errors };
}

// ---------- 主题解析 ----------

export function builtinThemes(): ThemeFile[] {
  return BUILTIN_THEMES as unknown as ThemeFile[];
}

export function themeFamilies(): ThemeFamily[] {
  return THEME_FAMILIES as unknown as ThemeFamily[];
}

export function findTheme(themeId: string): ThemeFile | null {
  const found = (BUILTIN_THEMES as unknown as ThemeFile[]).find((t) => t.themeId === themeId);
  return found ?? null;
}

export function systemPrefersDark(): boolean {
  return window.matchMedia('(prefers-color-scheme: dark)').matches;
}

/** 根据外观设置解析出应实际应用的主题文件 ID。 */
export function resolveThemeId(appearance: AppearanceSettings, prefersDark: boolean): string {
  const families = themeFamilies();
  const family = families.find((f) => f.family === appearance.themeFamily) ?? families[0];
  if (appearance.followSystem) {
    return prefersDark ? family.dark : family.light;
  }
  return appearance.themeId;
}

// ---------- 应用 ----------

const COLOR_VARS: Record<string, string> = {
  appBackground: '--es-color-app-background',
  panelBackground: '--es-color-panel-background',
  secondaryBackground: '--es-color-secondary-background',
  primaryText: '--es-color-primary-text',
  secondaryText: '--es-color-secondary-text',
  borderColor: '--es-color-border',
  accentColor: '--es-color-accent',
  successColor: '--es-color-success',
  warningColor: '--es-color-warning',
  errorColor: '--es-color-error',
};

const WAVE_VARS: Record<string, string> = {
  background: '--es-wave-background',
  backgroundTrack: '--es-wave-background-track',
  originalVoice: '--es-wave-original-voice',
  recording: '--es-wave-recording',
  playhead: '--es-wave-playhead',
  clipHighlight: '--es-wave-clip-highlight',
  gridLine: '--es-wave-grid-line',
  selectedTrack: '--es-wave-selected-track',
};

const COMPONENT_STYLE_KEYS = [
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
] as const;

const COMPONENT_STYLE_VAR: Record<string, string> = {
  player: 'player',
  timeline: 'timeline',
  subtitlePanel: 'subtitle-panel',
  fileTree: 'file-tree',
  button: 'button',
  input: 'input',
  menu: 'menu',
  card: 'card',
  settingsPanel: 'settings-panel',
  aiThemeStudio: 'ai-theme-studio',
};

function setVar(root: HTMLElement, name: string, value: string): void {
  root.style.setProperty(name, value);
}

function clearComponentStyleVars(root: HTMLElement): void {
  for (const key of COMPONENT_STYLE_KEYS) {
    const prefix = `--es-cs-${COMPONENT_STYLE_VAR[key]}`;
    for (const suffix of [
      '-background',
      '-border-color',
      '-text-color',
      '-radius',
      '-shadow',
      '-padding',
      '-opacity',
      '-blur',
    ]) {
      root.style.removeProperty(`${prefix}${suffix}`);
    }
  }
}

/** 把主题令牌写入 CSS 自定义属性。无需重新编译程序即可生效。 */
export function applyTheme(theme: ThemeFile, target: HTMLElement = document.documentElement): void {
  const colors = theme.designTokens.colors ?? ({} as ThemeFile['designTokens']['colors']);

  for (const [token, cssVar] of Object.entries(COLOR_VARS)) {
    const value = colors[token];
    if (typeof value === 'string') setVar(target, cssVar, value);
  }
  const wave = (colors.waveformColors ?? {}) as Record<string, string>;
  for (const [token, cssVar] of Object.entries(WAVE_VARS)) {
    const value = wave[token];
    if (typeof value === 'string') setVar(target, cssVar, value);
  }

  const typography = theme.designTokens.typography ?? {};
  if (typography.fontFamily && scales.fontFamily[typography.fontFamily]) {
    setVar(target, '--es-font-family', scales.fontFamily[typography.fontFamily]);
  }
  if (typography.fontSize && scales.fontSize[typography.fontSize] !== undefined) {
    setVar(target, '--es-font-size', `${scales.fontSize[typography.fontSize]}px`);
  }
  if (typography.fontWeight && scales.fontWeight[typography.fontWeight] !== undefined) {
    const weight = scales.fontWeight[typography.fontWeight];
    setVar(target, '--es-font-weight', String(weight));
    setVar(target, '--es-font-weight-strong', String(Math.min(700, weight + 200)));
  }
  if (typeof typography.lineHeight === 'number') {
    setVar(target, '--es-line-height', String(typography.lineHeight));
  }
  if (typography.letterSpacing && scales.letterSpacing[typography.letterSpacing]) {
    setVar(target, '--es-letter-spacing', scales.letterSpacing[typography.letterSpacing]);
  }

  const components = theme.designTokens.components ?? {};
  target.dataset.esButton = components.buttonStyle ?? 'outline';
  target.dataset.esInput = components.inputStyle ?? 'outlined';
  target.dataset.esMenu = components.menuStyle ?? 'elevated';
  target.dataset.esCard = components.cardStyle ?? 'outlined';
  target.dataset.esPanel = components.panelStyle ?? 'bordered';
  target.dataset.esShadow = components.shadowStyle ?? 'subtle';
  if (components.borderRadius && scales.borderRadius[components.borderRadius] !== undefined) {
    const radius = scales.borderRadius[components.borderRadius];
    setVar(target, '--es-radius', `${radius}px`);
    setVar(target, '--es-radius-small', `${Math.min(radius, 6)}px`);
    setVar(target, '--es-radius-large', `${Math.max(radius, 12)}px`);
  }
  setVar(target, '--es-shadow', scales.shadow[components.shadowStyle ?? 'subtle'] ?? 'none');

  const regions = theme.designTokens.regions ?? {};
  target.dataset.esPlayer = String(regions.videoPlayerStyle ?? 'flat');
  target.dataset.esTimeline = String(regions.timelineStyle ?? 'workstation');
  target.dataset.esWaveform = String(regions.waveformStyle ?? 'filled');
  target.dataset.esSubtitle = String(regions.subtitleStyle ?? 'plain');
  target.dataset.esSubtitleHighlight = String(regions.subtitleHighlight ?? 'background');
  target.dataset.esCountdown = String(regions.countdownStyle ?? 'ring');
  if (typeof regions.audioTrackHeight === 'number') {
    setVar(target, '--es-audio-track-height', `${regions.audioTrackHeight}px`);
  }

  // 受控组件样式覆盖（仅白名单属性）
  clearComponentStyleVars(target);
  for (const [key, style] of Object.entries(theme.componentStyles ?? {})) {
    if (!COMPONENT_STYLE_KEYS.includes(key as (typeof COMPONENT_STYLE_KEYS)[number])) continue;
    const prefix = `--es-cs-${COMPONENT_STYLE_VAR[key]}`;
    if (typeof style.background === 'string') setVar(target, `${prefix}-background`, style.background);
    if (typeof style.borderColor === 'string') setVar(target, `${prefix}-border-color`, style.borderColor);
    if (typeof style.textColor === 'string') setVar(target, `${prefix}-text-color`, style.textColor);
    if (typeof style.borderRadius === 'string' && scales.borderRadius[style.borderRadius] !== undefined) {
      setVar(target, `${prefix}-radius`, `${scales.borderRadius[style.borderRadius]}px`);
    }
    if (typeof style.shadow === 'string' && scales.shadow[style.shadow]) {
      setVar(target, `${prefix}-shadow`, scales.shadow[style.shadow]);
    }
    if (typeof style.padding === 'number') setVar(target, `${prefix}-padding`, `${style.padding}px`);
    if (typeof style.opacity === 'number') setVar(target, `${prefix}-opacity`, String(style.opacity));
    if (typeof style.backdropBlur === 'number') setVar(target, `${prefix}-blur`, `${style.backdropBlur}px`);
  }

  target.dataset.esTheme = theme.appearance.mode;
  target.style.colorScheme = theme.appearance.mode;
}

// ---------- 布局建议（必须用户确认） ----------

const LAYOUT_PRESETS: Record<string, Partial<LayoutState>> = {
  balanced: { leftWidth: 260, rightWidth: 340, timelineHeight: 240 },
  'wide-subtitle': { rightWidth: 460 },
  'wide-timeline': { timelineHeight: 340 },
  compact: { leftWidth: 220, rightWidth: 300, timelineHeight: 180 },
};

/** 读取主题中的布局建议（不直接应用）。 */
export function layoutSuggestion(theme: ThemeFile): Partial<LayoutState> | null {
  const layout = theme.designTokens.layout;
  const preset = theme.optionalLayoutPreset?.preset;
  if (!layout && !preset) return null;

  const suggestion: Partial<LayoutState> = {};
  if (layout?.leftPanelWidth) suggestion.leftWidth = layout.leftPanelWidth;
  if (layout?.rightPanelWidth) suggestion.rightWidth = layout.rightPanelWidth;
  if (layout?.timelineHeight) suggestion.timelineHeight = layout.timelineHeight;
  if (preset && LAYOUT_PRESETS[preset]) Object.assign(suggestion, LAYOUT_PRESETS[preset]);

  return Object.keys(suggestion).length > 0 ? suggestion : null;
}

/** 判断建议是否与当前布局存在实际差异（差异小于 1px 视为相同）。 */
export function layoutDiffers(suggestion: Partial<LayoutState>, current: LayoutState): boolean {
  return Object.entries(suggestion).some(([key, value]) => {
    const now = current[key as keyof LayoutState];
    return typeof value === 'number' && typeof now === 'number' && Math.abs(value - now) >= 1;
  });
}
