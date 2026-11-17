#!/usr/bin/env node
/**
 * 把 services/invstbot/contracts/workflow-node-contract.json 同步为前端模块
 * src/lib/workflowContract.js（ADR-0001：契约单一事实源，前端持有同构只读副本）。
 *
 *   node scripts/sync-workflow-contract.mjs          # 重新生成
 *   node scripts/sync-workflow-contract.mjs --check  # 只校验，不一致时退出码 1（CI 用）
 *
 * 同步后 src/lib/workflowContract.test.js 会再次与 JSON 逐字段比对。
 */
import { readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const here = path.dirname(fileURLToPath(import.meta.url));
export const CONTRACT_JSON = path.resolve(here, '../../../services/invstbot/contracts/workflow-node-contract.json');
export const CONTRACT_MODULE = path.resolve(here, '../src/lib/workflowContract.js');

/** Checkout on Windows rewrites LF to CRLF; comparisons ignore that and writes stay LF. */
export function normalizeNewlines(text) {
  return String(text).replace(/\r\n/g, '\n');
}

export function renderContractModule(jsonText) {
  const contract = JSON.parse(jsonText);
  const body = JSON.stringify(contract, null, 2);
  return [
    '// GENERATED FILE — do not edit by hand.',
    '// Source: services/invstbot/contracts/workflow-node-contract.json',
    '// Regenerate: node scripts/sync-workflow-contract.mjs  (verify: --check)',
    '',
    'function deepFreeze(value) {',
    '  if (value && typeof value === \'object\' && !Object.isFrozen(value)) {',
    '    Object.freeze(value);',
    '    Object.values(value).forEach(deepFreeze);',
    '  }',
    '  return value;',
    '}',
    '',
    `export const WORKFLOW_NODE_CONTRACT = deepFreeze(${body});`,
    '',
    'export default WORKFLOW_NODE_CONTRACT;',
    '',
  ].join('\n');
}

function main(argv) {
  const check = argv.includes('--check');
  const expected = renderContractModule(readFileSync(CONTRACT_JSON, 'utf8'));
  let current = '';
  try { current = readFileSync(CONTRACT_MODULE, 'utf8'); } catch { current = ''; }
  for (const [script, file, constant] of [['tech_snapshot', 'techSnapshotFields', 'TECH_SNAPSHOT_FIELDS'], ['metals_snapshot', 'metalsSnapshotFields', 'METALS_SNAPSHOT_FIELDS']]) {
    const fieldsPath = path.resolve(here, `../../../services/invstbot/templates/task_scripts/${script}.json`);
    const fieldsTarget = path.resolve(here, `../src/data/${file}.js`);
    const fields = JSON.parse(readFileSync(fieldsPath, 'utf8')).outputs;
    const fieldsExpected = `// GENERATED from ${script} outputs by sync-workflow-contract.mjs\n`
      + `export const ${constant} = ${JSON.stringify(fields, null, 2)};\n`;
    let fieldsCurrent = '';
    try { fieldsCurrent = readFileSync(fieldsTarget, 'utf8'); } catch { /* first generation */ }
    if (normalizeNewlines(fieldsCurrent) !== fieldsExpected) {
      if (check) { console.error(`${file}.js is out of sync`); return 1; }
      writeFileSync(fieldsTarget, fieldsExpected);
    }
  }
  if (normalizeNewlines(current) === expected) {
    console.log(`workflowContract.js is in sync with ${path.relative(process.cwd(), CONTRACT_JSON)}`);
    return 0;
  }
  if (check) {
    console.error('workflowContract.js is out of sync; run: node scripts/sync-workflow-contract.mjs');
    return 1;
  }
  writeFileSync(CONTRACT_MODULE, expected);
  console.log(`wrote ${path.relative(process.cwd(), CONTRACT_MODULE)}`);
  return 0;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  process.exit(main(process.argv.slice(2)));
}
