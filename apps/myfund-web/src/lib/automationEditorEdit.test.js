import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';

import {
  EDITOR_MODE_PROMPT,
  EDITOR_MODE_WORKFLOW,
  buildAutomationCreatePayload,
  emptyWorkflowGraph,
  resolveNewEditorMode,
  symbolsToInput,
} from './automationCreatePayload.js';
import { fromSchedule } from './automationUtils.js';
import { normalizeNotifyChannel } from './channelUtils.js';
import { dictionaries } from './i18n.js';
import { deserializeGraph } from './workflowGraph.js';

const AUTOMATION_PATCH_FIELDS = [
  'name',
  'description',
  'task_type',
  'schedule_type',
  'schedule_value',
  'plan_type',
  'symbols',
  'enabled',
  'timezone',
  'prompt',
  'notify_channel',
  'params',
];

export function isWorkflowAutomation(task) {
  if (!task || typeof task !== 'object') return false;
  const type = String(task.task_type || '').trim().toLowerCase();
  const source = String(task.source || task.definition?.source || '').trim().toLowerCase();
  return type === 'workflow' || source === 'workflow';
}

export function workflowGraphFromTask(task) {
  const row = task && typeof task === 'object' ? task : {};
  const topParams = row.params && typeof row.params === 'object' ? row.params : null;
  const definitionParams = row.definition?.params && typeof row.definition.params === 'object'
    ? row.definition.params
    : null;
  const params = topParams || definitionParams || {};
  return deserializeGraph(params.workflow);
}

export function buildAutomationUpdatePayload(state) {
  const created = buildAutomationCreatePayload(state);
  const payload = {};
  AUTOMATION_PATCH_FIELDS.forEach((key) => {
    if (Object.hasOwn(created, key) && created[key] !== undefined) {
      payload[key] = created[key];
    }
  });
  return payload;
}

export function hydrateAutomationEditorState(task) {
  const row = task && typeof task === 'object' ? task : {};
  const sched = fromSchedule(row.schedule_type, row.schedule_value);
  const rawConditions = row.conditions ?? row.definition?.conditions;
  const conditions = rawConditions && typeof rawConditions === 'object' && !Array.isArray(rawConditions)
    ? rawConditions
    : {};
  const preset = Array.isArray(conditions.preset) ? conditions.preset : [];
  const workflow = isWorkflowAutomation(row);
  return {
    editorMode: workflow ? EDITOR_MODE_WORKFLOW : EDITOR_MODE_PROMPT,
    name: String(row.name || ''),
    description: String(row.description || ''),
    symbols: symbolsToInput(row.symbols),
    planType: row.plan_type === 'once' ? 'once' : (sched.planType || 'repeat'),
    freq: sched.freq,
    time: sched.time,
    weekdays: Array.isArray(sched.weekdays) && sched.weekdays.length ? [...sched.weekdays] : ['1'],
    cronExpr: sched.cronExpr,
    enabled: row.enabled !== false,
    notifyChannel: normalizeNotifyChannel(row.notify_channel) || '',
    prompt: String(row.prompt || ''),
    graph: workflowGraphFromTask(row),
    logic: conditions.logic || 'AND',
    action: conditions.action || 'brief',
    conds: Object.fromEntries(preset.filter(Boolean).map((key) => [String(key), true])),
    customCondition: String(conditions.custom || ''),
    template: null,
  };
}

function sampleWorkflowGraph() {
  return {
    version: 1,
    mode: 'workflow',
    nodes: [
      {
        id: 'prompt-1',
        type: 'prompt',
        position: { x: 40, y: 40 },
        data: { text: 'Summarize overnight movers.' },
      },
      {
        id: 'output-1',
        type: 'output',
        position: { x: 240, y: 40 },
        data: { format: 'html', supplement: 'Keep it to 5 bullets.' },
      },
      {
        id: 'notify-1',
        type: 'notify',
        position: { x: 440, y: 40 },
        data: { channel: 'feishu' },
      },
    ],
    edges: [
      { id: 'e1', source: 'prompt-1', target: 'output-1' },
      { id: 'e2', source: 'output-1', target: 'notify-1' },
    ],
  };
}

function workflowTask(overrides = {}) {
  const graph = sampleWorkflowGraph();
  return {
    id: 42,
    name: 'Overnight movers',
    description: 'Daily movers brief',
    task_type: 'workflow',
    source: 'workflow',
    schedule_type: 'daily',
    schedule_value: '09:30',
    plan_type: 'repeat',
    symbols: ['600519', '000001'],
    timezone: 'Asia/Shanghai',
    enabled: true,
    notify_channel: 'feishu',
    prompt: 'Summarize overnight movers.',
    params: { workflow: graph },
    definition: { source: 'workflow', params: { workflow: graph } },
    ...overrides,
  };
}

describe('workflow vs inline edit routing', () => {
  it('treats task_type or definition.source as workflow', () => {
    assert.equal(isWorkflowAutomation({ task_type: 'workflow' }), true);
    assert.equal(isWorkflowAutomation({ task_type: 'WORKFLOW', source: 'custom' }), true);
    assert.equal(isWorkflowAutomation({ task_type: 'CUSTOM', source: 'workflow' }), true);
    assert.equal(isWorkflowAutomation({ task_type: 'CUSTOM', definition: { source: 'workflow' } }), true);
    assert.equal(isWorkflowAutomation({ task_type: 'CUSTOM', source: 'template' }), false);
    assert.equal(isWorkflowAutomation({ task_type: 'W6_SCHEDULED_REPORT' }), false);
    assert.equal(isWorkflowAutomation(null), false);
    assert.equal(isWorkflowAutomation({}), false);
  });

  it('sends workflow tasks to the full-page editor and keeps others inline', () => {
    const modal = readFileSync(new URL('../components/AutomationDetailModal.jsx', import.meta.url), 'utf8');
    assert.match(modal, /export function isWorkflowAutomation/);
    assert.match(modal, /task_type/);
    assert.match(modal, /definition\?\.source/);
    assert.match(modal, /navigate\(`\/automations\/\$\{encodeURIComponent\(row\.id\)\}\/edit`\)/);
    assert.match(modal, /setEditing\(true\)/);
    assert.match(modal, /onClick=\{startEdit\}/);
  });
});

describe('edit-mode graph echo via deserializeGraph', () => {
  it('restores nodes and edges stored in params.workflow', () => {
    const stored = sampleWorkflowGraph();
    const graph = deserializeGraph(stored);
    assert.equal(graph.version, 1);
    assert.equal(graph.mode, 'workflow');
    assert.deepEqual(graph.nodes.map((node) => node.id), ['prompt-1', 'output-1', 'notify-1']);
    assert.equal(graph.nodes[0].data.text, 'Summarize overnight movers.');
    assert.equal(graph.nodes[1].data.format, 'html');
    assert.equal(graph.nodes[1].data.supplement, 'Keep it to 5 bullets.');
    assert.deepEqual(graph.edges.map((edge) => [edge.source, edge.target]), [
      ['prompt-1', 'output-1'],
      ['output-1', 'notify-1'],
    ]);
  });

  it('accepts stringified workflow JSON and definition.params fallback', () => {
    const stored = sampleWorkflowGraph();
    const fromString = workflowGraphFromTask({ params: { workflow: JSON.stringify(stored) } });
    assert.equal(fromString.nodes.length, 3);
    assert.equal(fromString.nodes[0].id, 'prompt-1');
    const fromDefinition = workflowGraphFromTask({
      definition: { params: { workflow: stored } },
    });
    assert.equal(fromDefinition.nodes.length, 3);
    assert.deepEqual(fromDefinition.nodes.map((node) => node.id), fromString.nodes.map((node) => node.id));
    assert.deepEqual(workflowGraphFromTask({}).nodes, emptyWorkflowGraph().nodes);
  });

  it('normalizes legacy output contract text when echoing', () => {
    const graph = deserializeGraph({
      nodes: [{
        id: 'out',
        type: 'output',
        position: { x: 1, y: 2 },
        data: { format: 'html', contract: 'Old instructions' },
      }],
      edges: [],
    });
    assert.deepEqual(graph.nodes[0].data, { format: 'html', supplement: 'Old instructions' });
  });
});

describe('hydrateAutomationEditorState', () => {
  it('maps a workflow task onto canvas mode and shared fields', () => {
    const next = hydrateAutomationEditorState(workflowTask());
    assert.equal(next.editorMode, EDITOR_MODE_WORKFLOW);
    assert.equal(next.name, 'Overnight movers');
    assert.equal(next.description, 'Daily movers brief');
    assert.equal(next.symbols, '600519, 000001');
    assert.equal(next.planType, 'repeat');
    assert.equal(next.freq, 'daily');
    assert.equal(next.time, '09:30');
    assert.equal(next.notifyChannel, 'feishu');
    assert.equal(next.enabled, true);
    assert.equal(next.graph.nodes.length, 3);
    assert.equal(next.graph.nodes[0].data.text, 'Summarize overnight movers.');
  });

  it('keeps non-workflow tasks in prompt mode and reads once/custom schedules', () => {
    const next = hydrateAutomationEditorState({
      name: 'Once brief',
      description: 'One shot',
      task_type: 'CUSTOM',
      source: 'custom',
      plan_type: 'once',
      schedule_type: 'cron',
      schedule_value: '15 8 * * 1,3,5',
      symbols: 'TSLA',
      prompt: 'Write a brief.',
      notify_channel: 'email',
      enabled: false,
      conditions: { logic: 'OR', preset: ['news'], custom: 'volume spike', action: 'notify' },
    });
    assert.equal(next.editorMode, EDITOR_MODE_PROMPT);
    assert.equal(next.planType, 'once');
    assert.equal(next.freq, 'weekly');
    assert.equal(next.time, '08:15');
    assert.deepEqual(next.weekdays, ['1', '3', '5']);
    assert.equal(next.prompt, 'Write a brief.');
    assert.equal(next.enabled, false);
    assert.equal(next.notifyChannel, 'email');
    assert.equal(next.logic, 'OR');
    assert.deepEqual(next.conds, { news: true });
    assert.equal(next.customCondition, 'volume spike');
    assert.equal(next.action, 'notify');
    assert.deepEqual(next.graph.nodes, []);
  });
});

describe('edit-mode update payload', () => {
  it('reuses create semantics but drops PATCH-forbidden extras', () => {
    const state = hydrateAutomationEditorState(workflowTask());
    const created = buildAutomationCreatePayload(state);
    const updated = buildAutomationUpdatePayload(state);
    assert.equal(created.task_type, 'workflow');
    assert.equal(created.source, 'workflow');
    assert.ok(created.output_contract);
    assert.equal(updated.task_type, 'workflow');
    assert.equal(updated.name, 'Overnight movers');
    assert.deepEqual(updated.symbols, ['600519', '000001']);
    assert.equal(updated.schedule_type, 'daily');
    assert.equal(updated.schedule_value, '09:30');
    assert.equal(updated.notify_channel, 'feishu');
    assert.equal(updated.enabled, true);
    assert.ok(updated.params.workflow.nodes.length);
    assert.equal(Object.hasOwn(updated, 'source'), false);
    assert.equal(updated.plan_type, 'repeat');
    assert.equal(Object.hasOwn(updated, 'output_contract'), false);
    assert.deepEqual(Object.keys(updated).sort(), AUTOMATION_PATCH_FIELDS.filter((key) => Object.hasOwn(updated, key)).sort());
  });

  it('keeps prompt-mode updates within the same PATCH field set', () => {
    const updated = buildAutomationUpdatePayload({
      editorMode: EDITOR_MODE_PROMPT,
      name: 'Daily brief',
      description: 'A short note',
      symbols: 'AAPL',
      timezone: 'Asia/Shanghai',
      planType: 'repeat',
      freq: 'daily',
      time: '18:00',
      weekdays: ['1'],
      cronExpr: '0 8 * * *',
      enabled: true,
      notifyChannel: 'email',
      prompt: 'Hello',
    });
    assert.equal(updated.task_type, 'CUSTOM');
    assert.equal(updated.prompt, 'Hello');
    assert.equal(updated.notify_channel, 'email');
    assert.equal(Object.hasOwn(updated, 'params'), false);
    assert.equal(Object.hasOwn(updated, 'source'), false);
    assert.equal(Object.hasOwn(updated, 'template_id'), false);
  });
});

describe('create default mode and tab order', () => {
  it('defaults new automations to workflow', () => {
    assert.equal(resolveNewEditorMode(), EDITOR_MODE_WORKFLOW);
    assert.equal(resolveNewEditorMode('?mode=prompt'), EDITOR_MODE_PROMPT);
    const editor = readFileSync(new URL('../pages/AutomationEditor.jsx', import.meta.url), 'utf8');
    assert.match(editor, /isEdit \? EDITOR_MODE_PROMPT : resolveNewEditorMode\(location\.search\)/);
    assert.match(editor, /if \(isEdit\) return;/);
    assert.match(editor, /setEditorMode\(resolveNewEditorMode\(location\.search\)\)/);
    assert.match(editor, /setEditorMode\(next\.editorMode\)/);
  });

  it('keeps prompt tasks in prompt mode when editing', () => {
    const next = hydrateAutomationEditorState({
      name: 'Prompt task',
      task_type: 'CUSTOM',
      source: 'custom',
      prompt: 'Stay in prompt mode.',
    });
    assert.equal(next.editorMode, EDITOR_MODE_PROMPT);
    const editor = readFileSync(new URL('../pages/AutomationEditor.jsx', import.meta.url), 'utf8');
    assert.match(editor, /const next = hydrateAutomationEditorState\(task\);/);
    assert.match(editor, /setEditorMode\(next\.editorMode\)/);
  });

  it('places the workflow tab to the left of the prompt tab', () => {
    const editor = readFileSync(new URL('../pages/AutomationEditor.jsx', import.meta.url), 'utf8');
    const modeTabs = editor.match(/className="auto-editor-mode"[\s\S]*?<\/div>/);
    assert.ok(modeTabs);
    const workflowIdx = modeTabs[0].indexOf('autoEditor.modeWorkflow');
    const promptIdx = modeTabs[0].indexOf('autoEditor.modePrompt');
    assert.ok(workflowIdx >= 0 && promptIdx > workflowIdx);
    assert.ok(modeTabs[0].indexOf('EDITOR_MODE_WORKFLOW') < modeTabs[0].indexOf('EDITOR_MODE_PROMPT'));
  });
});

describe('edit-mode wiring and copy', () => {
  it('loads / updates through the editor and distinguishes create vs edit copy', () => {
    const editor = readFileSync(new URL('../pages/AutomationEditor.jsx', import.meta.url), 'utf8');
    const app = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
    assert.match(app, /path="\/automations\/:id\/edit"/);
    assert.match(editor, /export function hydrateAutomationEditorState/);
    assert.match(editor, /export function buildAutomationUpdatePayload/);
    assert.match(editor, /deserializeGraph/);
    assert.match(editor, /automationsApi\.get\(id\)/);
    assert.match(editor, /automationsApi\.update\(id, buildAutomationUpdatePayload\(state\)\)/);
    assert.match(editor, /automationsApi\.create\(buildAutomationCreatePayload\(state\)\)/);
    assert.match(editor, /automations\.editTitle/);
    assert.doesNotMatch(editor, /auto-editor-mode-hint/);
    assert.match(editor, /automations\.editNotFound/);
    assert.match(editor, /automations\.editLoadFailed/);
    assert.match(editor, /automations\.editSaveOk/);
    for (const language of ['zh', 'en']) {
      for (const key of ['editTitle', 'editHint', 'editLoadFailed', 'editNotFound', 'editSaveOk']) {
        const full = `automations.${key}`;
        assert.equal(typeof dictionaries[language][full], 'string', full);
        assert.ok(dictionaries[language][full].trim(), full);
      }
      assert.equal(Object.keys(dictionaries[language]).filter((key) => key.startsWith('autoEditor.')).length, 102);
    }
  });
});
