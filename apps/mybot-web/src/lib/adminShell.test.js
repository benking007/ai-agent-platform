import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';
import {
  ADMIN_SECTIONS,
  adminSection,
  automationPutBody,
  chatGatePutBody,
  fundPolicyPutBody,
  microResearchPutBody,
  modelWriteBody,
  showAdminEntry,
} from './adminPayload.js';

const appSource = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
const railSource = readFileSync(new URL('../components/BotRail.jsx', import.meta.url), 'utf8');

test('admin route is registered before the bot catch-all', () => {
  const admin = appSource.indexOf('path="/admin/:section?"');
  const chat = appSource.indexOf('path="/:id?"');
  assert.ok(admin > 0);
  assert.ok(chat > admin);
});

test('rail exposes one admin entry only for an administrator', () => {
  assert.equal(showAdminEntry({ role: 'admin' }), true);
  assert.equal(showAdminEntry({ role: 'user' }), false);
  assert.equal(showAdminEntry(null), false);
  assert.match(railSource, /showAdminEntry\(profile\)/);
  assert.match(railSource, /to="\/admin"/);
  assert.equal(ADMIN_SECTIONS.map((item) => item.id).join(','), 'account,models,runtime,copy,ops,micro,bots,data');
  assert.equal(adminSection('runtime'), 'runtime');
  assert.equal(adminSection('missing'), '');
  assert.equal(adminSection(''), 'account');
});

test('automation and fund saves send the inner document', () => {
  assert.deepEqual(automationPutBody({
    config: { max_rounds: 3, tool_groups: { news: true } },
    available_tool_groups: [{ key: 'news' }],
    orchestrator_limits: { child_count_max: 4 },
    storage_available: true,
  }), { max_rounds: 3, tool_groups: { news: true } });
  assert.deepEqual(chatGatePutBody({
    config: { max_rounds: 20, humanizer_enabled: 1, extra: 1 },
    storage_available: true,
    sources: {},
  }), { max_rounds: 20, humanizer_enabled: 1 });
  assert.deepEqual(fundPolicyPutBody({ policy: { enabled: true }, meta: { source: 'override' } }), { enabled: true });
  assert.deepEqual(microResearchPutBody({
    config: { max_calls: 1, max_repairs: 0, max_seconds: 60, max_total_tokens: 10000, max_output_tokens: 1024, max_context_chars: 10000, max_reply_tokens: 1024, max_tool_calls: 1 },
    bounds: {},
    defaults: {},
  }).max_calls, 1);
  assert.throws(() => microResearchPutBody({ config: { max_calls: 1.5 }, bounds: {} }), /max_calls_integer/);
});

test('model writes omit a masked key and keep catalogs apart', () => {
  const mybot = modelWriteBody({ key: 'chat', api_key: 'sk-new', enabled: true, extra_config: '{}' }, { catalog: 'mybot', creating: false });
  assert.equal(mybot.api_key, 'sk-new');
  assert.equal('is_default' in mybot, false);
  const kept = modelWriteBody({ key: 'auto', api_key: '••••1234', is_default: true, extra_config: '{}' }, { catalog: 'harness' });
  assert.equal('api_key' in kept, false);
  assert.equal(kept.is_default, true);
});
