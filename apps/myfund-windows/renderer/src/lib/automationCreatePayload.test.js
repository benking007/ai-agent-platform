import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';

import { dictionaries } from './i18n.js';
import {
  EDITOR_MODE_PROMPT,
  EDITOR_MODE_WORKFLOW,
  EMPTY_WORKFLOW_GRAPH,
  addWorkflowNode,
  assembleWorkflowPrompt,
  buildAutomationCreatePayload,
  buildPromptModePayload,
  buildWorkflowModePayload,
  cloneWorkflowGraph,
  createWorkflowNode,
  emptyWorkflowGraph,
  notifyChannelFromGraph,
  outputContractFromGraph,
  parseSymbols,
  presetConditionsOf,
  resolveNewEditorMode,
  templatePromptOf,
  validateAutomationEditorDraft,
  validateAutomationEditorState,
  workflowWarningKeys,
} from './automationCreatePayload.js';
import { NODE_TYPES, createNode } from './workflowGraph.js';

const FROZEN_AUTO_EDITOR_KEYS = [
  'title', 'modePrompt', 'modeWorkflow', 'modeHint', 'back', 'save', 'saving',
  'cancel', 'namePlaceholder', 'descPlaceholder', 'scheduleSection', 'symbolsLabel',
  'paletteTitle', 'paletteHint', 'nodePrompt', 'nodeDataApi', 'nodeDataFactor',
  'nodeOutput', 'nodeNotify', 'inspectorTitle', 'inspectorEmpty', 'fieldTitle',
  'fieldText', 'fieldEndpoint', 'fieldEndpointParams', 'fieldFactorKey', 'fieldWindow',
  'fieldFormat', 'fieldContract', 'fieldChannel', 'fieldTemplate', 'canvasEmpty',
  'canvasHint', 'warnIsolated', 'warnNoOutput', 'warnCycle', 'warnEmpty',
  'formatMarkdown', 'formatHtml', 'deleteNode', 'duplicateNode', 'saveFailed',
  'saveOk', 'promptRequired', 'savedRedirectHint',
  'taskInfoTitle', 'taskInfoHint', 'taskInfoConfirm', 'taskInfoCancel',
  'taskNameLabel', 'taskDescLabel', 'taskSymbolsLabel', 'taskScheduleLabel',
  'taskNotifyLabel', 'taskEnabledLabel', 'nameRequired',
  'promptPanelTitle', 'promptPlaceholder', 'templatePickerLabel', 'templateNone',
  'promptHint', 'linkNotAllowed',
];

const sampleTemplate = {
  id: 'W1',
  key: 'W1',
  task_type: 'W1_WATCH_TIME',
  title: 'Watch',
  defaultName: 'Watch name',
  defaultDesc: 'Watch desc',
  prompt: 'Watch the symbol until the event.',
  creationSource: 'template',
  symbols: ['AAPL'],
  timezone: 'Asia/Shanghai',
  conditions: [
    { key: 'news', label: 'News' },
    { key: 'price', label: 'Price' },
    { key: 'custom', label: 'Custom' },
  ],
  params: { horizon: '1d' },
  output_contract: { format: 'markdown' },
};

function promptState(overrides = {}) {
  return {
    editorMode: EDITOR_MODE_PROMPT,
    name: 'Daily brief',
    description: 'A short note',
    symbols: '600519, 000001',
    timezone: 'Asia/Shanghai',
    planType: 'repeat',
    freq: 'daily',
    time: '09:30',
    weekdays: ['1'],
    cronExpr: '0 8 * * *',
    enabled: true,
    notifyChannel: 'email',
    template: null,
    logic: 'AND',
    action: 'brief',
    conds: {},
    customCondition: '',
    prompt: '',
    ...overrides,
  };
}

function workflowGraph() {
  return {
    version: 1,
    mode: 'workflow',
    nodes: [
      {
        id: 'prompt-1',
        type: 'prompt',
        position: { x: 40, y: 40 },
        data: { title: 'Goal', text: 'Summarize overnight movers.' },
      },
      {
        id: 'api-1',
        type: 'data_api',
        position: { x: 240, y: 40 },
        data: { title: 'Quote', endpoint: '/quote/realtime', endpointParams: 'symbol=600519' },
      },
      {
        id: 'factor-1',
        type: 'data_factor',
        position: { x: 440, y: 40 },
        data: { title: 'Momentum', factorKey: 'mom_20', window: '20d' },
      },
      {
        id: 'output-1',
        type: 'output',
        position: { x: 640, y: 40 },
        data: { format: 'html', contract: 'Keep it to 5 bullets.' },
      },
      {
        id: 'notify-1',
        type: 'notify',
        position: { x: 840, y: 40 },
        data: { channel: 'feishu', template: 'brief' },
      },
    ],
    edges: [
      { id: 'e1', source: 'prompt-1', target: 'api-1' },
      { id: 'e2', source: 'api-1', target: 'factor-1' },
      { id: 'e3', source: 'factor-1', target: 'output-1' },
      { id: 'e4', source: 'output-1', target: 'notify-1' },
    ],
  };
}

describe('automationCreatePayload helpers', () => {
  it('creates manual prompt and workflow tasks without requiring a hidden cron expression', () => {
    for (const editorMode of [EDITOR_MODE_PROMPT, EDITOR_MODE_WORKFLOW]) {
      const state = promptState({ editorMode, planType: 'manual', freq: 'custom', cronExpr: '', graph: workflowGraph() });
      assert.deepEqual(validateAutomationEditorState(state), { ok: true, errorKey: '' });
      const payload = buildAutomationCreatePayload(state);
      assert.equal(payload.plan_type, 'manual');
      assert.equal(payload.schedule_type, 'none');
      assert.equal(payload.schedule_value, '');
      assert.equal(validateAutomationEditorState({ ...state, planType: 'repeat' }).ok, false);
    }
  });
  it('shares the canvas default data shape for every node type and preserves configured caps in the payload', () => {
    for (const type of NODE_TYPES) {
      assert.deepEqual(createWorkflowNode(type).data, createNode(type).data, type);
    }
    const watch = createWorkflowNode('watch');
    // 0 means "no daily cap" (backend treats a falsy dailyLimit as unlimited).
    assert.equal(watch.data.dailyLimit, 0);
    for (const dailyLimit of [0, 7, 100]) {
      watch.data.dailyLimit = dailyLimit;
      const payload = buildWorkflowModePayload(promptState({ graph: {
        version: 1, mode: 'workflow', nodes: [watch], edges: [],
      } }));
      assert.equal(payload.params.workflow.nodes[0].data.dailyLimit, dailyLimit);
    }
  });

  it('parses symbols from text and arrays', () => {
    assert.deepEqual(parseSymbols('600519, 000001'), ['600519', '000001']);
    assert.deepEqual(parseSymbols(['  AAPL ', '', 'TSLA']), ['AAPL', 'TSLA']);
    assert.deepEqual(parseSymbols(''), []);
  });

  it('clones graph JSON without sharing references', () => {
    const graph = workflowGraph();
    const cloned = cloneWorkflowGraph(graph);
    cloned.nodes[0].data.text = 'changed';
    cloned.nodes[0].position.x = 9;
    cloned.edges[0].source = 'x';
    assert.equal(graph.nodes[0].data.text, 'Summarize overnight movers.');
    assert.equal(graph.nodes[0].position.x, 40);
    assert.equal(graph.edges[0].source, 'prompt-1');
    assert.deepEqual(emptyWorkflowGraph(), EMPTY_WORKFLOW_GRAPH);
  });

  it('assembles an executable prompt from prompt / data / output nodes', () => {
    const prompt = assembleWorkflowPrompt(workflowGraph());
    assert.match(prompt, /Summarize overnight movers/);
    assert.match(prompt, /endpoint=\/quote\/realtime/);
    assert.match(prompt, /factor=mom_20/);
    assert.match(prompt, /Output format: html/);
    assert.match(prompt, /Keep it to 5 bullets/);
  });

  it('reads notify channel and output contract from graph nodes', () => {
    assert.equal(notifyChannelFromGraph(workflowGraph(), 'email'), 'feishu');
    assert.equal(notifyChannelFromGraph(emptyWorkflowGraph(), 'email'), 'email');
    assert.deepEqual(outputContractFromGraph(workflowGraph()), {
      format: 'html',
      instructions: ['Keep it to 5 bullets.'],
    });
    assert.equal(outputContractFromGraph(emptyWorkflowGraph()), undefined);
  });

  it('flags empty / isolated / missing-output / cyclic graphs', () => {
    assert.deepEqual(workflowWarningKeys(emptyWorkflowGraph()), ['warnEmpty']);
    const isolated = addWorkflowNode(addWorkflowNode(emptyWorkflowGraph(), 'prompt'), 'output');
    assert.ok(workflowWarningKeys(isolated).includes('warnIsolated'));
    const noOutput = {
      version: 1,
      mode: 'workflow',
      nodes: [createWorkflowNode('prompt', 0)],
      edges: [],
    };
    assert.ok(workflowWarningKeys(noOutput).includes('warnNoOutput'));
    const cyclic = {
      version: 1,
      mode: 'workflow',
      nodes: [
        { id: 'a', type: 'prompt', position: { x: 0, y: 0 }, data: { text: 'A' } },
        { id: 'b', type: 'output', position: { x: 1, y: 0 }, data: { format: 'markdown' } },
      ],
      edges: [
        { id: 'e1', source: 'a', target: 'b' },
        { id: 'e2', source: 'b', target: 'a' },
      ],
    };
    assert.ok(workflowWarningKeys(cyclic).includes('warnCycle'));
  });
});

describe('prompt-mode payload matches the legacy wizard fields', () => {
  it('creates a custom task without inventing top-level extras', () => {
    const payload = buildPromptModePayload(promptState());
    assert.equal(payload.name, 'Daily brief');
    assert.equal(payload.description, 'A short note');
    assert.deepEqual(payload.symbols, ['600519', '000001']);
    assert.equal(payload.task_type, 'CUSTOM');
    assert.equal(payload.source, 'custom');
    assert.equal(payload.schedule_type, 'daily');
    assert.equal(payload.schedule_value, '09:30');
    assert.equal(payload.timezone, 'Asia/Shanghai');
    assert.equal(payload.notify_channel, 'email');
    assert.equal(payload.enabled, true);
    assert.equal('template_id' in payload, false);
    assert.equal('params' in payload, false);
    assert.equal('workflow' in payload, false);
    assert.equal(payload.prompt, undefined);
  });

  it('keeps template conditions / params / output_contract equivalent to the wizard', () => {
    const payload = buildPromptModePayload(promptState({
      template: sampleTemplate,
      logic: 'OR',
      action: 'notify',
      conds: { news: true, price: false },
      customCondition: 'volume spike',
      symbols: sampleTemplate.symbols,
    }));
    assert.equal(payload.task_type, 'W1_WATCH_TIME');
    assert.equal(payload.source, 'template');
    assert.equal(payload.template_id, 'W1');
    assert.deepEqual(payload.params, { horizon: '1d', condition_logic: 'OR', action: 'notify' });
    assert.deepEqual(payload.conditions, {
      logic: 'OR',
      preset: ['news'],
      custom: 'volume spike',
      action: 'notify',
    });
    assert.deepEqual(payload.output_contract, { format: 'markdown' });
    assert.equal(payload.prompt, sampleTemplate.prompt);
    assert.deepEqual(presetConditionsOf(sampleTemplate).map((item) => item.key), ['news', 'price']);
    assert.equal(templatePromptOf(sampleTemplate), sampleTemplate.prompt);
  });

  it('prefers the dialog / editor prompt text over the template default', () => {
    const payload = buildPromptModePayload(promptState({
      template: sampleTemplate,
      prompt: 'Edited by the user.',
      name: 'From dialog',
      description: 'Dialog desc',
      symbols: 'TSLA',
      notifyChannel: 'wechat',
      enabled: false,
    }));
    assert.equal(payload.prompt, 'Edited by the user.');
    assert.equal(payload.name, 'From dialog');
    assert.equal(payload.description, 'Dialog desc');
    assert.deepEqual(payload.symbols, ['TSLA']);
    assert.equal(payload.notify_channel, 'wechat');
    assert.equal(payload.enabled, false);
  });
});

describe('workflow-mode payload stores the graph in params.workflow', () => {
  it('maps the whole supplement to a single trimmed instruction through the public builder', () => {
    const graph = { nodes: [{ id: 'out', type: 'output', data: {
      format: 'markdown', supplement: '  A report for investors.\n  Keep internal indentation.\n',
    } }], edges: [] };
    const payload = buildAutomationCreatePayload({ editorMode: EDITOR_MODE_WORKFLOW, graph });
    assert.deepEqual(payload.output_contract, { format: 'markdown', instructions: ['A report for investors.\n  Keep internal indentation.'] });
    for (const key of ['artifact_type', 'skeleton', 'style', 'template', 'customized']) {
      assert.equal(Object.hasOwn(payload.output_contract, key), false);
    }
    assert.match(payload.prompt, /A report for investors/);
  });

  it('omits instructions entirely for missing, blank or malformed supplements', () => {
    for (const data of [{}, { supplement: ' \n\t' }, { supplement: [] }, { skeleton: ['', '  '], style: '  ', template: '\n' }]) {
      const result = outputContractFromGraph({ nodes: [{ type: 'output', data }] });
      assert.deepEqual(result, { format: 'markdown' });
      assert.equal(Object.hasOwn(result, 'instructions'), false);
    }
  });

  it('preserves HTML and falls back to markdown for invalid formats', () => {
    for (const format of ['markdown', 'html', 'pdf', 'HTML', '', null, undefined, {}, 42]) {
      const result = buildAutomationCreatePayload({ editorMode: EDITOR_MODE_WORKFLOW,
        graph: { nodes: [{ type: 'output', data: { format, artifact_type: 'table' } }] } });
      assert.deepEqual(result.output_contract, { format: format === 'html' ? 'html' : 'markdown' });
    }
  });

  it('migrates every legacy output field once in both the contract and stored graph', () => {
    const graph = { nodes: [{ id: 'out', type: 'output', data: { format: 'html', artifact_type: 'table',
      template: '# Example', contract: 'Old instructions', style: 'Plain', skeleton: ['Overview', 'Details'] } }], edges: [] };
    const payload = buildAutomationCreatePayload({ editorMode: EDITOR_MODE_WORKFLOW, graph });
    const supplement = '# Example\nOld instructions\nPlain\n章节：Overview → Details';
    assert.deepEqual(payload.output_contract, { format: 'html', instructions: [supplement] });
    assert.deepEqual(payload.params.workflow.nodes[0].data, { format: 'html', supplement });
    const reloaded = buildAutomationCreatePayload({ editorMode: EDITOR_MODE_WORKFLOW, graph: payload.params.workflow });
    assert.deepEqual(reloaded, payload);
    assert.equal(graph.nodes[0].data.template, '# Example');
  });

  it('keeps last-output selection even when its supplement is empty', () => {
    const nodes = [{ type: 'output', data: { supplement: 'Ignored' } },
      { type: 'output', data: { format: 'html', supplement: ' Final ' } }];
    assert.deepEqual(outputContractFromGraph({ nodes }), { format: 'html', instructions: ['Final'] });
    nodes[1].data.supplement = '';
    assert.deepEqual(outputContractFromGraph({ nodes }), { format: 'html' });
  });

  it('creates every legacy factory node without a title', () => {
    for (const type of ['prompt', 'data_api', 'data_factor', 'output', 'notify']) {
      assert.equal(Object.hasOwn(createWorkflowNode(type).data, 'title'), false);
    }
  });

  it('maps shared fields plus workflow-only keys', () => {
    const graph = workflowGraph();
    const payload = buildWorkflowModePayload(promptState({
      editorMode: EDITOR_MODE_WORKFLOW,
      graph,
      notifyChannel: 'email',
    }));
    assert.equal(payload.task_type, 'workflow');
    assert.equal(payload.source, 'workflow');
    assert.deepEqual(payload.params.workflow, cloneWorkflowGraph(graph));
    assert.notEqual(payload.params.workflow, graph);
    assert.match(payload.prompt, /Summarize overnight movers/);
    assert.equal(payload.notify_channel, 'feishu');
    assert.deepEqual(payload.output_contract, {
      format: 'html',
      instructions: ['Keep it to 5 bullets.'],
    });
    assert.equal(payload.name, 'Daily brief');
    assert.deepEqual(payload.symbols, ['600519', '000001']);
  });

  it('falls back to the toolbar notify channel when no notify node exists', () => {
    const graph = {
      version: 1,
      mode: 'workflow',
      nodes: [
        { id: 'p1', type: 'prompt', position: { x: 0, y: 0 }, data: { text: 'Hello' } },
      ],
      edges: [],
    };
    const payload = buildAutomationCreatePayload({
      ...promptState({ editorMode: EDITOR_MODE_WORKFLOW, graph, notifyChannel: 'wechat' }),
    });
    assert.equal(payload.notify_channel, 'wechat');
    assert.equal('output_contract' in payload, false);
  });
});

describe('editor validation and mode switch isolation', () => {
  it('requires a dialog name and cron, not a workflow prompt summary', () => {
    assert.equal(validateAutomationEditorState(promptState({ name: '  ' })).errorKey, 'autoEditor.nameRequired');
    assert.equal(validateAutomationEditorState(promptState()).ok, true);
    assert.equal(
      validateAutomationEditorState(promptState({
        editorMode: EDITOR_MODE_WORKFLOW,
        graph: emptyWorkflowGraph(),
      })).ok,
      true,
    );
    assert.equal(
      validateAutomationEditorState(promptState({ freq: 'custom', cronExpr: '  ' })).errorKey,
      'automations.cronRequired',
    );
  });

  it('blocks empty or cyclic graphs before the task-info dialog', () => {
    assert.equal(
      validateAutomationEditorDraft(promptState({
        editorMode: EDITOR_MODE_WORKFLOW,
        graph: emptyWorkflowGraph(),
      })).errorKey,
      'autoEditor.warnEmpty',
    );
    const cyclic = {
      version: 1,
      mode: 'workflow',
      nodes: [
        { id: 'a', type: 'prompt', position: { x: 0, y: 0 }, data: { text: 'A' } },
        { id: 'b', type: 'output', position: { x: 1, y: 0 }, data: { format: 'markdown' } },
      ],
      edges: [
        { id: 'e1', source: 'a', target: 'b' },
        { id: 'e2', source: 'b', target: 'a' },
      ],
    };
    assert.equal(
      validateAutomationEditorDraft(promptState({
        editorMode: EDITOR_MODE_WORKFLOW,
        graph: cyclic,
      })).errorKey,
      'autoEditor.warnCycle',
    );
    assert.equal(validateAutomationEditorDraft(promptState({ prompt: '' })).errorKey, 'autoEditor.promptRequired');
    assert.equal(validateAutomationEditorDraft(promptState({ template: sampleTemplate })).ok, true);
    assert.equal(validateAutomationEditorDraft(promptState({ prompt: 'hello' })).ok, true);
    assert.equal(
      validateAutomationEditorDraft(promptState({
        editorMode: EDITOR_MODE_WORKFLOW,
        graph: workflowGraph(),
      })).ok,
      true,
    );
  });

  it('does not drop the other mode when building the active payload', () => {
    const promptDraft = promptState({ name: 'Prompt draft', description: 'from prompt' });
    const workflowDraft = promptState({
      editorMode: EDITOR_MODE_WORKFLOW,
      name: 'Workflow draft',
      graph: workflowGraph(),
    });
    const promptPayload = buildAutomationCreatePayload(promptDraft);
    const workflowPayload = buildAutomationCreatePayload(workflowDraft);
    assert.equal(promptPayload.task_type, 'CUSTOM');
    assert.equal('workflow' in (promptPayload.params || {}), false);
    assert.equal(workflowPayload.task_type, 'workflow');
    assert.ok(workflowPayload.params.workflow.nodes.length);
    assert.equal(promptDraft.graph, undefined);
  });
});

describe('frozen autoEditor i18n keys', () => {
  it('adds four supplement keys in Chinese and English without duplicating summaryOutput', () => {
    const keys = ['outputSupplementLabel', 'outputSupplementPlaceholder', 'outputSupplementHint', 'summarySupplemented'];
    for (const language of ['zh', 'en']) {
      for (const key of keys) assert.ok(dictionaries[language][`autoEditor.${key}`]?.trim());
      assert.equal(dictionaries[language]['autoEditor.summaryOutput'], '{delivery} · {format}');
    }
  });

  it('adds the 21 output and summary keys as nonempty Chinese/English pairs', () => {
    const keys = ['outputDeliveryLabel', 'deliveryReport', 'deliveryRuleOutput', 'deliveryStructured', 'deliveryTable',
      'formatLabel', 'outputConstraintLabel', 'outputConstraintHint', 'skeletonLabel', 'skeletonPlaceholder',
      'skeletonAdd', 'skeletonRemove', 'skeletonMoveUp', 'skeletonMoveDown', 'styleLabel', 'stylePlaceholder',
      'templateLabel', 'templatePlaceholder', 'advancedSection', 'nodeSummaryEmpty', 'summaryOutput'];
    assert.equal(keys.length, 21);
    for (const language of ['zh', 'en']) {
      for (const key of keys) assert.ok(dictionaries[language][`autoEditor.${key}`]?.trim());
      assert.equal(Object.keys(dictionaries[language]).filter((key) => key.startsWith('autoEditor.')).length, 108);
    }
  });

  it('adds every frozen key in both zh and en', () => {
    FROZEN_AUTO_EDITOR_KEYS.forEach((suffix) => {
      const key = `autoEditor.${suffix}`;
      assert.equal(typeof dictionaries.zh[key], 'string', key);
      assert.equal(typeof dictionaries.en[key], 'string', key);
      assert.ok(dictionaries.zh[key].trim(), key);
      assert.ok(dictionaries.en[key].trim(), key);
    });
    assert.equal(FROZEN_AUTO_EDITOR_KEYS.length, 62);
  });
});

describe('new editor mode default', () => {
  it('defaults new automations to workflow unless URL mode is prompt', () => {
    assert.equal(resolveNewEditorMode(), EDITOR_MODE_WORKFLOW);
    assert.equal(resolveNewEditorMode(''), EDITOR_MODE_WORKFLOW);
    assert.equal(resolveNewEditorMode('?foo=1'), EDITOR_MODE_WORKFLOW);
    assert.equal(resolveNewEditorMode('?mode=workflow'), EDITOR_MODE_WORKFLOW);
    assert.equal(resolveNewEditorMode('mode=prompt'), EDITOR_MODE_PROMPT);
    assert.equal(resolveNewEditorMode('?mode=prompt'), EDITOR_MODE_PROMPT);
    assert.equal(resolveNewEditorMode('?mode=PROMPT&x=1'), EDITOR_MODE_PROMPT);
  });
});

describe('editor wiring', () => {
  it('opens a full-page editor route and binds the canvas contract', () => {
    const app = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
    const editor = readFileSync(new URL('../pages/AutomationEditor.jsx', import.meta.url), 'utf8');
    const dialog = readFileSync(new URL('../components/AutomationTaskInfoDialog.jsx', import.meta.url), 'utf8');
    const automations = readFileSync(new URL('../pages/Automations.jsx', import.meta.url), 'utf8');
    assert.match(app, /lazy\(\(\) => import\('\.\/pages\/AutomationEditor\.jsx'\)\)/);
    assert.match(app, /path="\/automations\/new"/);
    assert.match(app, /path="\/automations\/:id\/edit"/);
    assert.match(editor, /import WorkflowDesigner from '\.\.\/components\/WorkflowDesigner\.jsx'/);
    assert.match(editor, /<WorkflowDesigner value=\{graph\} onChange=\{setGraph\} \/>/);
    assert.match(editor, /useParams/);
    assert.match(editor, /automationsApi\.get\(id\)/);
    assert.match(editor, /automationsApi\.update\(id,/);
    assert.match(editor, /import AutomationTaskInfoDialog from '\.\.\/components\/AutomationTaskInfoDialog\.jsx'/);
    assert.match(editor, /className="input auto-editor-prompt-text"/);
    assert.doesNotMatch(editor, /auto-editor-shared/);
    assert.match(dialog, /import ScheduleFields from '\.\/ScheduleFields\.jsx'/);
    assert.match(dialog, /import NotifyChannelSelect from '\.\/NotifyChannelSelect\.jsx'/);
    assert.match(automations, /navigate\('\/automations\/new'\)/);
    assert.doesNotMatch(automations, /<AutomationCreateWizard/);
    assert.match(editor, /isEdit \? EDITOR_MODE_PROMPT : resolveNewEditorMode\(location\.search\)/);
    const modeTabs = editor.match(/className="auto-editor-mode"[\s\S]*?<\/div>/);
    assert.ok(modeTabs);
    assert.ok(modeTabs[0].indexOf('EDITOR_MODE_WORKFLOW') < modeTabs[0].indexOf('EDITOR_MODE_PROMPT'));
  });
});
