/**
 * 校验 themes-builtin/ 下的全部主题文件。
 * 运行：npm run themes:check
 */
import { readdirSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import Ajv2020 from 'ajv/dist/2020.js';

const root = join(dirname(fileURLToPath(import.meta.url)), '..');
const schema = JSON.parse(readFileSync(join(root, 'schemas/esh-theme.schema.json'), 'utf8'));
const ajv = new Ajv2020({ allErrors: true, strict: false });
const validate = ajv.compile(schema);

const dir = join(root, 'themes-builtin');
const files = readdirSync(dir).filter((name) => name.endsWith('.esh-theme.json'));

if (files.length === 0) {
  console.error('themes-builtin/ 下没有主题文件，请先运行 npm run themes:gen');
  process.exit(1);
}

let failed = 0;
for (const file of files) {
  const raw = readFileSync(join(dir, file), 'utf8');
  let theme;
  try {
    theme = JSON.parse(raw);
  } catch (err) {
    failed += 1;
    console.error(`✗ ${file} JSON 解析失败：${err.message}`);
    continue;
  }
  if (validate(theme)) {
    console.log(`✓ ${file}`);
  } else {
    failed += 1;
    console.error(`✗ ${file}`);
    for (const err of validate.errors ?? []) {
      console.error(`  ${err.instancePath || '/'} ${err.message}`);
    }
  }
}

console.log(`\n共校验 ${files.length} 个主题，失败 ${failed} 个`);
process.exit(failed > 0 ? 1 : 0);
