import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import {
  buildSubagentPayload,
  emptySubagentForm,
  formatTraceFileContent,
  traceEventsFromResponse,
  validateSubagentForm,
} from './subagentAdmin.js';

function validForm() {
  return {
    ...emptySubagentForm(),
    name: 'news_verifier',
    display_name: '新闻核验员',
    description: '核验指定标的当日新闻与公告，并在主代理需要双源回证时提供结构化结论。',
    tool_whitelist: '["news", "web_search"]',
    tool_groups_override: '{"research_news": true}',
    token_quota: '{"input_tokens": 32000, "output_tokens": 8000}',
    fallback_policy: '{"on_source_failure": "mark_gap"}',
    params_schema: '{"type":"object","properties":{"symbol":{"type":"string"}}}',
  };
}

test('subagent form rejects broad descriptions and malformed JSON', () => {
  const broad = validateSubagentForm({ ...validForm(), description: '处理金融问题' });
  assert.equal(broad.description, 'description_broad');
  const malformed = validateSubagentForm({ ...validForm(), token_quota: '{bad' });
  assert.equal(malformed.token_quota, 'invalid_json');
  const wrongShape = validateSubagentForm({ ...validForm(), tool_whitelist: '{"news":true}' });
  assert.equal(wrongShape.tool_whitelist, 'string_array_required');
});

test('subagent form builds the CRUD payload with nullable inherited fields', () => {
  const { errors, payload } = buildSubagentPayload(validForm());
  assert.deepEqual(errors, {});
  assert.equal(payload.model_alias, null);
  assert.equal(payload.agent_type, 'executor');
  assert.equal(payload.readonly, true);
  assert.deepEqual(payload.tool_whitelist, ['news', 'web_search']);
  assert.deepEqual(payload.token_quota, { input_tokens: 32000, output_tokens: 8000 });
});

test('audit view keeps the four key event types and raw file references', () => {
  const events = traceEventsFromResponse({ events: [
    { seq: 1, event_type: 'run_started' },
    { seq: 2, event_type: 'debug_noise' },
    { seq: 3, event_type: 'agent_event', kind: 'subagent_started' },
    { seq: 4, event_type: 'tool_call', tool: 'news', input_ref: 'tool_io/in.json', output_ref: 'tool_io/out.txt' },
    { seq: 5, event_type: 'run_terminal', status: 'completed' },
  ] });
  assert.deepEqual(events.map((event) => event.event_type), ['run_started', 'agent_event', 'tool_call', 'run_terminal']);
  assert.equal(events[2].title, 'news');
  assert.equal(events[2].output_ref, 'tool_io/out.txt');
  assert.equal(formatTraceFileContent({ ok: true }), '{\n  "ok": true\n}');
});

test('subagent admin page wires soft delete, rollback, dry-run preview, and trace files', () => {
  const page = readFileSync(new URL('../pages/SubagentsAdmin.jsx', import.meta.url), 'utf8');
  const app = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
  const sidebar = readFileSync(new URL('../components/Sidebar.jsx', import.meta.url), 'utf8');
  assert.match(page, /subagentsAdminApi\.remove\(item\.id, item\.version\)/);
  assert.match(page, /subagentsAdminApi\.rollback\(selected\.id, version, selected\.version\)/);
  assert.match(page, /data-testid="subagent-dry-run-preview"/);
  assert.match(page, /subagentsAdminApi\.traceFile\(ref, path\)/);
  assert.match(page, /item\.run_stats\?\.trace_count/);
  assert.match(
    readFileSync(new URL('../api/client.js', import.meta.url), 'utf8'),
    /include_disabled=true&include_stats=true/,
  );
  assert.match(app, /path="\/admin\/subagents"/);
  assert.match(sidebar, /to: '\/admin\/subagents'/);
});
