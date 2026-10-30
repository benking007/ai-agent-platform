import assert from 'node:assert/strict';
import test from 'node:test';
import { buildBotAutomationPatch, hydrateAutomationEditorState } from '../features/automations/lib/editorState.js';
import { createDefaultWorkflowGraph } from '../features/automations/lib/workflowGraph.js';
import { dictionaries } from '../features/automations/lib/copy.js';
import { editorApi } from '../features/automations/api/editor.js';
import { channelsApi } from '../features/automations/api/client.js';
import { automationTheme } from './automationTheme.js';

const task = {
  id: 201, bot_id: 1, task_type: 'W6_SCHEDULED_REPORT', source: 'custom', name: '早报', description: '原简介',
  prompt: '检查公开数据', symbols: ['600519'], schedule_type: 'interval', schedule_value: '2h',
  timezone: 'America/New_York', plan_type: 'repeat', enabled: true, notify_channel: 'wechat',
  params: { legacy: { keep: true }, threshold: 42 },
};

test('editing a legacy prompt task preserves task kind, arbitrary intervals, timezone and unrelated params', () => {
  const state = hydrateAutomationEditorState(task);
  state.prompt = '新的执行指令';
  const payload = buildBotAutomationPatch(state, task);
  assert.equal(payload.task_type, task.task_type);
  assert.equal(payload.schedule_type, 'interval');
  assert.equal(payload.schedule_value, '2h');
  assert.equal(payload.timezone, task.timezone);
  assert.deepEqual(payload.params, task.params);
  assert.equal(payload.prompt, '新的执行指令');
  assert.equal(payload.notify_channel, 'wechat');
  for (const key of ['id', 'bot_id', 'source', 'output_contract', 'status']) assert.equal(Object.hasOwn(payload, key), false, key);
});

test('workflow edits round-trip node data, edges and custom parameters without dropping bot association', () => {
  const graph = createDefaultWorkflowGraph();
  graph.nodes[0].data.text = '分析资料';
  graph.nodes[0].position = { x: 240, y: 160 };
  const original = { ...task, task_type: 'workflow', params: { ...task.params, workflow: graph } };
  const state = hydrateAutomationEditorState(original);
  assert.equal(state.editorMode, 'workflow');
  state.graph.nodes[0].data.text = '调整后的分析';
  const payload = buildBotAutomationPatch(state, original);
  assert.equal(payload.task_type, 'workflow');
  assert.equal(payload.params.workflow.nodes[0].data.text, '调整后的分析');
  assert.deepEqual(payload.params.workflow.nodes[0].position, graph.nodes[0].position);
  assert.deepEqual(payload.params.legacy, task.params.legacy);
  assert.equal(Object.hasOwn(payload, 'bot_id'), false);
});

test('explicit workflow-to-prompt conversion removes the graph but keeps other params and reopens in prompt mode', () => {
  const original = { ...task, task_type: 'workflow', source: 'workflow', params: { workflow: createDefaultWorkflowGraph(), threshold: 42 } };
  const state = { ...hydrateAutomationEditorState(original), editorMode: 'prompt', prompt: '改用提示词执行' };
  const payload = buildBotAutomationPatch(state, original);
  assert.equal(payload.task_type, 'CUSTOM');
  assert.deepEqual(payload.params, { threshold: 42 });
  assert.equal(hydrateAutomationEditorState({ ...original, ...payload }).editorMode, 'prompt');
});

test('manual/once plans remain intact and schedule edits intentionally produce the new schedule', () => {
  assert.equal(hydrateAutomationEditorState({ ...task, plan_type: 'manual', schedule_type: 'none' }).planType, 'manual');
  assert.equal(hydrateAutomationEditorState({ ...task, plan_type: 'once' }).planType, 'once');
  const state = { ...hydrateAutomationEditorState(task), freq: 'daily', time: '17:20' };
  const payload = buildBotAutomationPatch(state, task);
  assert.equal(payload.schedule_type, 'daily');
  assert.equal(payload.schedule_value, '17:20');
});

test('workflow and notification dictionaries have matching Chinese and English keys', () => {
  assert.deepEqual(Object.keys(dictionaries.zh).sort(), Object.keys(dictionaries.en).sort());
  for (const language of ['zh', 'en']) for (const key of ['settings.platform.wechat', 'autoEditor.modeWorkflow', 'autoEditor.modePrompt', 'integration.manageChannels']) assert.ok(dictionaries[language][key]);
});

test('task modal colors follow the selected bot and choose readable button text', () => {
  const red = automationTheme({ icon: { color: '#e9164b', shape: 'capsule' } });
  assert.equal(red['--primary'], '#E9164B');
  assert.equal(red['--accent'], red['--primary']);
  assert.equal(red['--on-primary'], '#FFFFFF');
  assert.equal(automationTheme({ icon: { color: '#ffff00' } })['--on-primary'], '#111418');
  assert.equal(automationTheme(null), undefined);
});

test('task and channel adapters stay same-origin and authenticate with the mybot account', async () => {
  const storage = Object.getOwnPropertyDescriptor(globalThis, 'localStorage');
  const fetch = globalThis.fetch;
  const requests = [];
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, value: { getItem: (key) => ({ mybot_token: 'active-bot-token', myfund_token: 'different-account-token' })[key] } });
  globalThis.fetch = async (url, options) => {
    requests.push({ url, ...options });
    return new Response(JSON.stringify({ id: 201 }), { status: 200 });
  };
  try {
    const api = editorApi('bot/a', 201);
    await api.get();
    await api.update({ prompt: '保存的草稿' });
    await api.run();
    await channelsApi.update('channel/a', { enabled: false });
    await channelsApi.unbind(31, 3101);
    await channelsApi.bindStart(31);
    assert.deepEqual(requests.map((request) => [request.method, request.url]), [
      ['GET', '/api/mybots/bot%2Fa/schedules/201/editor'],
      ['PATCH', '/api/mybots/bot%2Fa/schedules/201/editor'],
      ['POST', '/api/mybots/bot%2Fa/schedules/201/editor/run'],
      ['PATCH', '/api/channels/channel%2Fa'],
      ['POST', '/api/channels/31/unbind'],
      ['POST', '/api/channels/31/bind-start?surface=mybot'],
    ]);
    assert.equal(requests[1].body, JSON.stringify({ prompt: '保存的草稿' }));
    assert.equal(requests[4].body, JSON.stringify({ binding_id: 3101 }));
    for (const request of requests) assert.equal(request.headers.Authorization, 'Bearer active-bot-token');
  } finally {
    globalThis.fetch = fetch;
    if (storage) Object.defineProperty(globalThis, 'localStorage', storage);
    else delete globalThis.localStorage;
  }
});
