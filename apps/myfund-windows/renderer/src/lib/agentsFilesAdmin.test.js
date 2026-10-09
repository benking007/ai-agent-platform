import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  FILE_ROLES,
  normalizeItems,
  roleDescKey,
  roleLabelKey,
} from './agentsFilesAdmin.js';

test('agents files roles include automation and map to AGENTS.automation.md', () => {
  assert.ok(FILE_ROLES.includes('automation'), 'automation must be an editable role');
  const items = normalizeItems({ items: [
    { role: 'automation', file: 'AGENTS.automation.md', exists: true, content: '# automation' },
  ] });
  assert.equal(items.length, FILE_ROLES.length);
  const automation = items.find((item) => item.role === 'automation');
  assert.equal(automation.file, 'AGENTS.automation.md');
  assert.equal(automation.exists, true);
  assert.equal(automation.content, '# automation');
  assert.equal(roleLabelKey('automation'), 'admin.agentRole.automation');
  assert.equal(roleDescKey('automation'), 'admin.agentRole.automationDesc');
  assert.equal(roleLabelKey('invest'), null);
});

test('agents files admin page wires automation label, description, GET/PUT and save echo', () => {
  const page = readFileSync(new URL('../pages/AgentsFilesAdmin.jsx', import.meta.url), 'utf8');
  const client = readFileSync(new URL('../api/client.js', import.meta.url), 'utf8');
  const i18n = readFileSync(new URL('./i18n.js', import.meta.url), 'utf8');

  // 页面复用 lib 的角色列表与文案映射，不再本地声明角色。
  assert.match(page, /import\s*\{[^}]*FILE_ROLES[^}]*\}\s*from\s+'\.\.\/lib\/agentsFilesAdmin\.js'/s);
  assert.match(page, /roleLabelKey\(/);
  assert.match(page, /roleDescKey\(/);

  // 选中角色后 PUT 到 /admin/agents-files/{role}，保存回显（结果 content 或草稿回填 savedContent）。
  assert.match(page, /agentsFilesApi\.update\(selectedRole, draft\)/);
  assert.match(page, /const content = typeof result\?\.content === 'string' \? result\.content : draft;/);
  assert.match(page, /setSavedContent\(content\)/);

  // GET/PUT 路径按角色 encode，automation 落在 /admin/agents-files/automation。
  assert.match(client, /get: \(role\) => api\.get\(`\/admin\/agents-files\/\$\{encodeURIComponent\(role\)\}`\)/);
  assert.match(client, /update: \(role, content\) => api\.put\(`\/admin\/agents-files\/\$\{encodeURIComponent\(role\)\}`, \{ content \}\)/);
  assert.equal(`/admin/agents-files/${encodeURIComponent('automation')}`, '/admin/agents-files/automation');

  // zh/en 对称，均含 automation 角色名与描述 key。
  assert.match(i18n, /'admin\.agentRole\.automation': '自动化产物 \(automation\)'/);
  assert.match(i18n, /'admin\.agentRole\.automation': 'Automation artifacts \(automation\)'/);
  assert.match(i18n, /'admin\.agentRole\.automationDesc': '约束自动化报告、素材与通知的对外表达与文风。'/);
});
