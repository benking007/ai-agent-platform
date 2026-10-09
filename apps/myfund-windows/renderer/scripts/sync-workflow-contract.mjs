// Snapshot validator, matching the upstream generator at 4c8f118.
// This module never modifies the shared macOS/web/backend working trees.
export function renderContractModule(jsonText) {
  const body = JSON.stringify(JSON.parse(jsonText), null, 2);
  return [
    '// GENERATED FILE — do not edit by hand.',
    '// Source: services/myfund/contracts/workflow-node-contract.json',
    '// Regenerate: node scripts/sync-workflow-contract.mjs  (verify: --check)',
    '',
    'function deepFreeze(value) {',
    "  if (value && typeof value === 'object' && !Object.isFrozen(value)) {",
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
