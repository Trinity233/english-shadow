/**
 * 生成内置主题文件，并同步生成前端可直接导入的 TS 模块。
 *
 * 输入：design/tokens.default.json（默认浅色/深色令牌）
 * 输出：
 *   themes-builtin/*.esh-theme.json      —— 完整主题文件（与用户主题同一格式）
 *   src/theme/builtinThemes.generated.ts —— 前端导入用
 *
 * 运行：npm run themes:gen
 * 生成后会立即用 schemas/esh-theme.schema.json 校验全部主题。
 */
import { mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import Ajv2020 from 'ajv/dist/2020.js';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const tokens = JSON.parse(readFileSync(join(root, 'design/tokens.default.json'), 'utf8'));
const schema = JSON.parse(readFileSync(join(root, 'schemas/esh-theme.schema.json'), 'utf8'));

/** 主题族定义：family -> { 名称, 浅/深变体的颜色覆盖 } */
const FAMILIES = [
  {
    family: 'default',
    name: '默认',
    light: {},
    dark: {},
  },
  {
    family: 'graphite',
    name: '石墨',
    light: {
      appBackground: '#F4F5F6',
      panelBackground: '#FFFFFF',
      secondaryBackground: '#ECEEF0',
      primaryText: '#1F2225',
      secondaryText: '#636A72',
      borderColor: '#DCDFE3',
      accentColor: '#5A6B82',
      waveformColors: {
        originalVoice: '#5A6B82',
        playhead: '#B4503F',
        clipHighlight: '#5A6B8229',
        selectedTrack: '#5A6B8240',
      },
    },
    dark: {
      appBackground: '#141517',
      panelBackground: '#1C1E21',
      secondaryBackground: '#23262A',
      primaryText: '#E4E6E8',
      secondaryText: '#8E949C',
      borderColor: '#2E3237',
      accentColor: '#8A9BB0',
      waveformColors: {
        originalVoice: '#8A9BB0',
        playhead: '#D0705F',
        clipHighlight: '#8A9BB02E',
        selectedTrack: '#8A9BB04D',
      },
    },
  },
  {
    family: 'warm-paper',
    name: '暖纸',
    light: {
      appBackground: '#F7F4EE',
      panelBackground: '#FFFDF8',
      secondaryBackground: '#F0ECE3',
      primaryText: '#2B2A27',
      secondaryText: '#6E685F',
      borderColor: '#E2DCCD',
      accentColor: '#3F7F7A',
      waveformColors: {
        background: '#F0ECE3',
        originalVoice: '#3F7F7A',
        recording: '#5B8C5A',
        playhead: '#C0563F',
        clipHighlight: '#3F7F7A29',
        selectedTrack: '#3F7F7A40',
      },
    },
    dark: {
      appBackground: '#1B1A17',
      panelBackground: '#24221E',
      secondaryBackground: '#2C2A25',
      primaryText: '#EAE6DD',
      secondaryText: '#9A9488',
      borderColor: '#3A3731',
      accentColor: '#7FB5AE',
      waveformColors: {
        background: '#1F1E1A',
        originalVoice: '#7FB5AE',
        recording: '#8FBF8C',
        playhead: '#D97B66',
        clipHighlight: '#7FB5AE2E',
        selectedTrack: '#7FB5AE4D',
      },
    },
  },
];

const DESCRIPTIONS = {
  default: '默认配色，清晰的中性灰与蓝色强调色',
  graphite: '低饱和石墨配色，适合长时间学习',
  'warm-paper': '柔和暖纸配色，降低视觉疲劳',
};

function buildTheme(family, mode) {
  const base = tokens.themes[mode];
  const override = family[mode] ?? {};
  const colors = { ...base.colors, ...override };
  if (override.waveformColors) {
    colors.waveformColors = { ...base.colors.waveformColors, ...override.waveformColors };
  }

  const theme = {
    format: 'english-shadow-theme',
    schemaVersion: 1,
    themeId: `${family.family}-${mode}`,
    name: `${family.name}${mode === 'dark' ? '深色' : '浅色'}`,
    description: DESCRIPTIONS[family.family],
    appearance: { mode },
    designTokens: {
      colors,
      typography: base.typography,
      components: base.components,
      layout: base.layout,
      regions: base.regions,
    },
  };

  // 暖纸主题附带一个布局预设，用于验证“布局建议必须经用户确认”的流程
  if (family.family === 'warm-paper') {
    theme.optionalLayoutPreset = {
      preset: 'wide-subtitle',
      note: '加宽字幕区，适合精读练习',
    };
  }

  return theme;
}

const ajv = new Ajv2020({ allErrors: true, strict: false });
const validate = ajv.compile(schema);

const outDir = join(root, 'themes-builtin');
mkdirSync(outDir, { recursive: true });

const themes = [];
const families = [];
let failed = 0;

for (const family of FAMILIES) {
  const ids = {};
  for (const mode of ['light', 'dark']) {
    const theme = buildTheme(family, mode);
    const ok = validate(theme);
    if (!ok) {
      failed += 1;
      console.error(`✗ ${theme.themeId} 校验失败:`);
      for (const err of validate.errors ?? []) {
        console.error(`  ${err.instancePath || '/'} ${err.message}`);
      }
    } else {
      console.log(`✓ ${theme.themeId} 校验通过`);
    }
    writeFileSync(
      join(outDir, `${theme.themeId}.esh-theme.json`),
      `${JSON.stringify(theme, null, 2)}\n`,
      'utf8',
    );
    themes.push(theme);
    ids[mode] = theme.themeId;
  }
  families.push({ family: family.family, name: family.name, light: ids.light, dark: ids.dark });
}

const ts = `/* 本文件由 scripts/gen-builtin-themes.mjs 自动生成，请勿手工修改。 */
/* 重新生成：npm run themes:gen */

export const BUILTIN_THEMES = ${JSON.stringify(themes, null, 2)} as const;

export const THEME_FAMILIES = ${JSON.stringify(families, null, 2)} as const;
`;

writeFileSync(join(root, 'src/theme/builtinThemes.generated.ts'), ts, 'utf8');
console.log(`\n已生成 ${themes.length} 个内置主题 → themes-builtin/ 与 src/theme/builtinThemes.generated.ts`);

if (failed > 0) {
  console.error(`\n有 ${failed} 个主题未通过校验`);
  process.exit(1);
}
