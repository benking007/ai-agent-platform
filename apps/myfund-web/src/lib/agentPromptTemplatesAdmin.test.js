import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { dictionaries } from './i18n.js';
import {
  applicableTypesError,
  draftsEqual,
  findPlaceholders,
  normalizeTemplates,
  parseApplicableTypes,
  templateDraft,
} from './agentPromptTemplatesAdmin.js';

const I18N_KEYS = [
  'nav.agentPromptTemplates',
  'admin.agentPromptTemplates',
  'admin.agentPromptTemplatesSubtitle',
  'admin.agentPromptTemplateList',
  'admin.agentPromptTemplateListHint',
  'admin.agentPromptTemplatesLoading',
  'admin.agentPromptTemplatesLoadFailed',
  'admin.agentPromptTemplatesSaveFailed',
  'admin.agentPromptTemplateSaved',
  'admin.saveAgentPromptTemplate',
  'admin.editAgentPromptTemplate',
  'admin.agentPromptTemplateName',
  'admin.agentPromptTemplateTypes',
  'admin.agentPromptTemplateTypesHint',
  'admin.agentPromptTemplateTypesRequired',
  'admin.agentPromptTemplateTypesInvalid',
  'admin.agentPromptTemplateEnabled',
  'admin.agentPromptTemplateEnabledHint',
  'admin.agentPromptTemplateBody',
  'admin.agentPromptTemplateBodyRequired',
  'admin.agentPromptTemplateNameRequired',
  'admin.agentPromptTemplatePlaceholderHint',
  'admin.agentPromptTemplatePlaceholders',
  'admin.agentPromptTemplateVersion',
  'admin.agentPromptTemplatesUnsavedConfirm',
  'admin.agentPromptTemplateEditorEmpty',
  'admin.agentPromptTemplatesAccessDenied',
  'admin.agentPromptTemplatesAdminOnly',
  'admin.agentPromptTemplatesEmpty',
];

test('normalizes prompt templates and applicable types', () => {
  const items = normalizeTemplates({
    items: [
      {
        key: 'mybot_local_system',
        name: 'mybot 本地对话系统提示',
        template_body: '你是 {{ bot_title }}，缺 {{missing}}',
        enabled: 1,
        version: 3,
        applicable_types: ['Mybot_Local', 'mybot_local'],
        placeholders: ['bot_title'],
      },
      { name: 'no-key' },
    ],
  });
  assert.equal(items.length, 1);
  assert.equal(items[0].enabled, true);
  assert.equal(items[0].version, 3);
  assert.deepEqual(items[0].applicable_types, ['mybot_local']);
  assert.deepEqual(findPlaceholders(items[0].template_body), ['bot_title', 'missing']);
  assert.deepEqual(
    parseApplicableTypes(' analysis, mybot_local ，analysis '),
    ['analysis', 'mybot_local'],
  );
  assert.equal(applicableTypesError([]), 'required');
  assert.equal(applicableTypesError(['Bad Type']), 'invalid');
  assert.equal(applicableTypesError(['mybot_local']), '');
  const draft = templateDraft(items[0]);
  assert.equal(draft.applicable_types, 'mybot_local');
  assert.equal(draftsEqual(draft, { ...draft }), true);
  assert.equal(draftsEqual(draft, { ...draft, template_body: 'x' }), false);
});

test('prompt admin page is routed and wired to the template API', () => {
  const page = readFileSync(new URL('../pages/AgentPromptTemplatesAdmin.jsx', import.meta.url), 'utf8');
  const app = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
  const sidebar = readFileSync(new URL('../components/Sidebar.jsx', import.meta.url), 'utf8');
  const client = readFileSync(new URL('../api/client.js', import.meta.url), 'utf8');

  assert.match(app, /path="\/admin\/agent-prompt-templates"/);
  assert.match(app, /AgentPromptTemplatesAdmin/);
  assert.match(sidebar, /to: '\/admin\/agent-prompt-templates', labelKey: 'nav\.agentPromptTemplates'/);
  assert.match(client, /list: \(\) => api\.get\('\/admin\/agent-prompt-templates'\)/);
  assert.match(client, /get: \(key\) => api\.get\(`\/admin\/agent-prompt-templates\/\$\{encodeURIComponent\(key\)\}`\)/);
  assert.match(
    client,
    /update: \(key, payload\) => api\.put\(\s*`\/admin\/agent-prompt-templates\/\$\{encodeURIComponent\(key\)\}`,\s*payload,\s*\)/,
  );
  assert.match(page, /agentPromptTemplatesApi\.list\(/);
  assert.match(page, /agentPromptTemplatesApi\.update\(selectedKey,/);
  assert.match(page, /window\.confirm\(t\('admin\.agentPromptTemplatesUnsavedConfirm'\)\)/);
  assert.match(page, /agents-file-textarea/);
  assert.match(page, /error\?\.status === 403/);
  assert.match(page, /admin\.agentPromptTemplatePlaceholderHint/);
  assert.doesNotMatch(page, /history_pack|schedule_wake/);

  const adminPaths = [...sidebar.matchAll(
    /\{ to: '([^']+)'[^\n]+section: 'admin' \}/g,
  )].map((match) => match[1]);
  assert.equal(adminPaths.at(-1), '/admin/settings');
  assert.ok(adminPaths.includes('/admin/agent-prompt-templates'));
  assert.ok(
    adminPaths.indexOf('/admin/agent-prompt-templates') > adminPaths.indexOf('/admin/agents-files'),
  );

  assert.equal(dictionaries.zh['nav.agentPromptTemplates'], '提示词管理');
  assert.equal(dictionaries.en['nav.agentPromptTemplates'], 'Prompt templates');
  I18N_KEYS.forEach((key) => {
    assert.equal(typeof dictionaries.zh[key], 'string', key);
    assert.equal(typeof dictionaries.en[key], 'string', key);
    assert.ok(dictionaries.zh[key].trim(), key);
    assert.ok(dictionaries.en[key].trim(), key);
  });
  assert.match(dictionaries.zh['admin.agentPromptTemplatePlaceholderHint'], /\{\{bot_title\}\}/);
  assert.match(dictionaries.zh['admin.agentPromptTemplatePlaceholderHint'], /人设/);
  assert.match(dictionaries.zh['admin.agentPromptTemplatePlaceholderHint'], /历史/);
  assert.match(dictionaries.en['admin.agentPromptTemplatePlaceholderHint'], /\{\{bot_title\}\}/);
  assert.match(dictionaries.zh['admin.agentPromptTemplatesAdminOnly'], /管理员/);
});
