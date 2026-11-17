import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { runInNewContext } from 'node:vm';
import { transformSync } from 'esbuild';
import * as React from 'react';
import { renderToString } from 'react-dom/server';
import { adoptUserNodes } from '@xyflow/system';
import * as workflow from './workflowGraph.js';
import * as workflowReadiness from './workflowReadiness.js';
import * as workflowCanvasHost from './workflowCanvasHost.js';
import * as workflowScheduler from './workflowScheduler.js';
import * as workflowPromptDraft from './workflowPromptDraft.js';
import * as keywordSearch from './keywordSearch.js';
import * as interfaceParams from './interfaceParams.js';
import * as securityParams from './securityParams.js';
import * as interfaces from '../data/dataInterfaces.js';
import * as factors from '../data/dataFactors.js';
import { dictionaries, translate } from './i18n.js';

const require = createRequire(import.meta.url);

// Exercise component callbacks without a browser; keep hook state across renders.
function component(name, language = 'zh', moduleOverrides = {}) {
  const states = [];
  let cursor = 0;
  const hooks = {
    ...React,
    useMemo: (fn) => fn(),
    useRef: (current) => {
      const index = cursor++;
      if (!(index in states)) states[index] = { current };
      return states[index];
    },
    useId: () => 'test-field',
    useEffect: (fn) => { fn(); },
    useState: (initial) => {
      const index = cursor++;
      if (!(index in states)) states[index] = typeof initial === 'function' ? initial() : initial;
      return [states[index], (value) => { states[index] = typeof value === 'function' ? value(states[index]) : value; }];
    },
  };
  const modules = {
    react: hooks,
    '@xyflow/react': { ReactFlow: 'ReactFlow', Background: 'Background', Controls: 'Controls', Handle: 'Handle', Position: { Left: 'left', Right: 'right' } },
    '../lib/workflowGraph.js': workflow,
    '../lib/workflowReadiness.js': workflowReadiness,
    '../lib/workflowCanvasHost.js': workflowCanvasHost,
    '../lib/workflowScheduler.js': workflowScheduler,
    '../lib/workflowPromptDraft.js': workflowPromptDraft,
    '../lib/keywordSearch.js': keywordSearch,
    '../lib/interfaceParams.js': interfaceParams,
    '../lib/securityParams.js': securityParams,
    '../data/dataInterfaces.js': interfaces,
    '../data/dataFactors.js': factors,
    '../lib/i18n.js': { useTranslation: () => ({ t: (key, vars) => translate(key, vars, language), language, theme: 'light' }) },
    './WorkflowPalette.jsx': { __esModule: true, default: 'WorkflowPalette', NODE_ICONS: {} },
    ...moduleOverrides,
  };
  const source = readFileSync(new URL(`../components/${name}.jsx`, import.meta.url), 'utf8');
  const { code } = transformSync(source, { loader: 'jsx', format: 'cjs', jsx: 'automatic' });
  const module = { exports: {} };
  runInNewContext(code, {
    module, exports: module.exports,
    document: { addEventListener() {}, removeEventListener() {} },
    require: (id) => {
      if (modules[id]) return modules[id];
      if (id.endsWith('.css')) return {};
      if (id.endsWith('.jsx')) return { __esModule: true, default: id.match(/([^/]+)\.jsx$/)[1] };
      return require(id);
    },
  });
  // Expand local function children so tests can query native inputs without
  // calling those components as functions in production (that caused React #310).
  const expand = (node) => {
    if (Array.isArray(node)) return node.map(expand);
    if (!React.isValidElement(node)) return node;
    if (typeof node.type === 'function') return expand(node.type(node.props));
    const children = node.props?.children;
    if (children == null) return node;
    const next = React.Children.toArray(children).map(expand);
    return React.cloneElement(node, undefined, ...next);
  };
  return (props) => { cursor = 0; return expand(module.exports.default(props)); };
}

function elements(root) {
  if (!React.isValidElement(root)) return [];
  return [root, ...React.Children.toArray(root.props.children).flatMap(elements)];
}

function html(tree) {
  const sanitize = (node) => {
    if (Array.isArray(node)) return node.map(sanitize);
    if (!React.isValidElement(node)) return node;
    const type = typeof node.type === 'string' && node.type[0] === node.type[0].toUpperCase()
      ? 'div' : node.type;
    const { children, ...props } = node.props || {};
    const next = React.Children.toArray(children).map(sanitize);
    return React.createElement(type, props, ...next);
  };
  const prev = console.error;
  console.error = () => {};
  try { return renderToString(sanitize(tree)); }
  finally { console.error = prev; }
}
const find = (root, predicate) => elements(root).find(predicate);
const byType = (root, type) => find(root, (element) => element.type === type);

test('successful click-to-connect does not show a false error from the library stale end state', () => {
  const render = component('WorkflowDesigner');
  const product = workflow.createNode('product');
  const indicator = workflow.createNode('indicator');
  let graph = workflow.deserializeGraph({ nodes: [product, indicator] });
  const props = () => ({ value: graph, onChange: next => { graph = next; } });
  const flow = byType(render(props()), 'ReactFlow').props;
  flow.onClickConnectStart();
  flow.onConnect({ source: product.id, target: indicator.id, sourceHandle: 'dataset', targetHandle: 'dataset' });
  flow.onClickConnectEnd({ target: null }, { isValid: false });
  assert.equal(graph.edges.length, 1);
  assert.equal(find(render(props()), element => element.props.className === 'workflow-designer-error'), undefined);
});

test('desktop canvas reconnects without treating the original edge as a duplicate, and deletes explicitly', () => {
  workflowCanvasHost.resetWorkflowCanvasHost();
  const render = component('WorkflowDesigner');
  const product = workflow.createNode('product');
  const indicator = workflow.createNode('indicator');
  const replacement = workflow.createNode('indicator');
  const connection = { source: product.id, target: indicator.id, sourceHandle: 'dataset', targetHandle: 'dataset' };
  let graph = workflow.deserializeGraph({ nodes: [product, indicator, replacement], edges: [{ id: 'existing-edge', ...connection }] });
  const props = () => ({ value: graph, onChange: next => { graph = next; } });
  let flow = byType(render(props()), 'ReactFlow').props;
  flow.onReconnectStart(null, graph.edges[0]);
  assert.equal(flow.isValidConnection(connection), true);
  flow.onReconnect(graph.edges[0], { ...connection, target: replacement.id });
  assert.equal(graph.edges.length, 1);
  assert.equal(graph.edges[0].id, 'existing-edge');
  assert.equal(graph.edges[0].target, replacement.id);
  flow.onReconnectEnd();
  flow = byType(render(props()), 'ReactFlow').props;
  assert.equal(flow.isValidConnection({ ...connection, target: replacement.id }), false);
  flow.onReconnect(graph.edges[0], { ...connection, target: product.id });
  assert.equal(graph.edges[0].target, replacement.id, 'invalid drops preserve the original edge');
  flow.onDelete({ nodes: [], edges: [graph.edges[0]] });
  assert.deepEqual(graph.edges, []);
});

test('desktop canvas permits unbounded four-way movement and pan/zoom with accessible hit radii', () => {
  const render = component('WorkflowDesigner');
  const node = workflow.createNode('prompt', { x: 0, y: 0 });
  let graph = workflow.deserializeGraph({ nodes: [node] });
  const flow = byType(render({ value: graph, onChange: next => { graph = next; } }), 'ReactFlow').props;
  assert.deepEqual(Array.from(flow.panOnDrag), [0, 1, 2]);
  assert.equal(flow.zoomOnScroll, true);
  assert.equal(flow.zoomOnPinch, true);
  assert.equal(flow.translateExtent, undefined);
  assert.equal(flow.nodeExtent, undefined);
  assert.ok(flow.reconnectRadius >= 24);
  assert.ok(flow.connectionRadius >= 30);
  for (const position of [{ x: -900, y: -800 }, { x: 900, y: 800 }]) {
    const current = byType(render({ value: graph, onChange: next => { graph = next; } }), 'ReactFlow').props;
    current.onNodesChange([{ id: node.id, type: 'position', position }]);
    assert.deepEqual(graph.nodes[0].position, position);
  }
});

test('dragging every node preserves all measured ports and edges without persisting UI metadata', () => {
  const render = component('WorkflowDesigner');
  const nodes = ['product', 'indicator', 'trigger', 'prompt', 'output', 'notify']
    .map((type, i) => workflow.createNode(type, { x: i * 260, y: 0 }));
  let graph = workflow.deserializeGraph({ nodes, edges: nodes.slice(1).map((node, i) => ({
    id: `drag-edge-${i}`, source: nodes[i].id, target: node.id,
  })) });
  const edgesBefore = structuredClone(graph.edges);
  let emitted = 0;
  const props = () => ({ value: graph, onChange: next => { graph = next; emitted++; } });
  let flow = byType(render(props()), 'ReactFlow').props;
  flow.onNodesChange(nodes.map(node => ({ id: node.id, type: 'dimensions',
    dimensions: { width: workflow.NODE_WIDTH, height: workflow.NODE_HEIGHT } })));
  assert.equal(emitted, 0, 'measurement does not mark a task dirty');
  const lookup = new Map();
  const parents = new Map();
  flow = byType(render(props()), 'ReactFlow').props;
  adoptUserNodes(flow.nodes, lookup, parents);
  const handleBounds = new Map();
  for (const node of lookup.values()) {
    // The browser measures these once. Exercise the real library's retention
    // branch: later renders must not invalidate every node's handleBounds.
    const bounds = { source: [{ id: 'source', x: 224, y: 52 }], target: [{ id: 'target', x: 0, y: 52 }] };
    node.internals.handleBounds = bounds;
    handleBounds.set(node.id, bounds);
  }
  for (const dragged of nodes) {
    for (let tick = 1; tick <= 8; tick++) {
      flow = byType(render(props()), 'ReactFlow').props;
      adoptUserNodes(flow.nodes, lookup, parents);
      for (const node of lookup.values()) assert.equal(node.internals.handleBounds, handleBounds.get(node.id),
        `${dragged.type}: real React Flow retains ${node.type} port geometry`);
      flow.onNodesChange([{ id: dragged.id, type: 'position', dragging: tick < 8,
        position: { x: tick * 17 - 120, y: tick * 19 - 160 } }]);
      flow = byType(render(props()), 'ReactFlow').props;
      assert.deepEqual(graph.edges, edgesBefore, `${dragged.type}: drag never changes links`);
      for (const node of flow.nodes) {
        assert.deepEqual({ ...node.measured }, { width: workflow.NODE_WIDTH, height: workflow.NODE_HEIGHT },
          `${dragged.type}: ${node.type} keeps measured dimensions`);
      }
      assert.ok(graph.nodes.every(node => !Object.hasOwn(node, 'measured')));
      assert.deepEqual(workflow.deserializeGraph(workflow.serializeGraph(graph)).edges, edgesBefore);
    }
  }
  const added = workflow.createNode('indicator');
  graph = workflow.deserializeGraph({ ...graph, nodes: [...graph.nodes, added] });
  flow = byType(render(props()), 'ReactFlow').props;
  flow.onNodesChange([{ id: added.id, type: 'dimensions', dimensions: { width: 224, height: 104 } }]);
  flow = byType(render(props()), 'ReactFlow').props;
  assert.equal(flow.nodes.find(node => node.id === added.id).measured.width, 224);
  assert.ok(flow.nodes.every(node => node.measured));
});

test('desktop pencil editor exposes only one inspector and a labelled modal close action', () => {
  const render = component('WorkflowDesigner');
  const node = workflow.createNode('indicator');
  const props = { value: { nodes: [node], edges: [] }, onChange() {} };
  byType(render(props), 'ReactFlow').props.nodes[0].data.onEdit();
  let tree = render(props);
  assert.equal(elements(tree).filter(element => element.type === 'WorkflowNodeInspector').length, 1);
  const dialog = find(tree, element => element.props.role === 'dialog');
  assert.equal(dialog.props['aria-modal'], 'true');
  find(dialog, element => element.type === 'button' && element.props.className === 'modal-close').props.onClick();
  tree = render(props);
  assert.equal(find(tree, element => element.props.role === 'dialog'), undefined);
});

test('new workflow drafts start with one independent Harness; hydration and deletion never seed', () => {
  const graph = workflow.createDefaultWorkflowGraph();
  assert.deepEqual(graph.nodes.map((node) => node.type), ['prompt']);
  assert.deepEqual(graph.nodes[0].data, { text: '' });
  assert.deepEqual(graph.edges, []);
  assert.notEqual(workflow.createDefaultWorkflowGraph().nodes[0].id, graph.nodes[0].id);
  assert.deepEqual(workflow.deserializeGraph(workflow.serializeGraph(graph)), graph);
  assert.deepEqual(workflow.deserializeGraph({ ...graph, nodes: [] }).nodes, []);
  assert.deepEqual(workflow.deserializeGraph(null).nodes, []);
  const editor = readFileSync(new URL('../pages/AutomationEditor.jsx', import.meta.url), 'utf8');
  assert.match(editor, /useState\(\(\) => isEdit \? emptyWorkflowGraph\(\) : createDefaultWorkflowGraph\(\)\)/);
  assert.match(editor, /setGraph\(next.graph\)/);
});

for (const type of ['prompt', 'output']) {
  test(`${type}: palette disables click and drag until the existing node is removed`, () => {
    const render = component('WorkflowPalette');
    const added = [];
    const graph = { nodes: [workflow.createNode(type)] };
    let tree = render({ graph, onAdd: (kind) => added.push(kind) });
    let button = find(tree, (element) => element.props['data-node-type'] === type);
    assert.equal(button.props.disabled, true);
    assert.equal(button.props.draggable, false);
    button.props.onClick();
    let prevented = false;
    button.props.onDragStart({ preventDefault: () => { prevented = true; } });
    assert.equal(prevented, true);
    assert.deepEqual(added, []);
    tree = render({ graph: { nodes: [] }, onAdd: (kind) => added.push(kind) });
    button = find(tree, (element) => element.props['data-node-type'] === type);
    assert.equal(button.props.disabled, false);
    assert.equal(button.props.draggable, true);
    button.props.onClick();
    const transfer = { setData: (key, value) => { transfer[key] = value; } };
    button.props.onDragStart({ dataTransfer: transfer });
    assert.equal(transfer[workflow.WORKFLOW_DRAG_TYPE], type);
    assert.deepEqual(added, [type]);
  });

  test(`${type}: designer rejects duplicate click, drop and copy; deletion allows adding again`, () => {
    const render = component('WorkflowDesigner');
    let graph = workflow.deserializeGraph({ nodes: [workflow.createNode(type)] });
    let changes = 0;
    const props = () => ({ value: graph, onChange: (next) => { graph = next; changes++; } });
    let tree = render(props());
    byType(tree, 'ReactFlow').props.onInit({ screenToFlowPosition: ({ x, y }) => ({ x, y }) });
    tree = render(props());
    byType(tree, 'WorkflowPalette').props.onAdd(type);
    const drop = (root) => find(root, (element) => element.props.onDrop).props.onDrop({
      preventDefault() {}, clientX: 10, clientY: 20, dataTransfer: { getData: () => type },
    });
    drop(tree);
    byType(tree, 'WorkflowNodeInspector').props.onDuplicate(graph.nodes[0].id);
    assert.equal(changes, 0);
    byType(tree, 'ReactFlow').props.onNodeClick(null, graph.nodes[0]);
    tree = render(props());
    assert.equal(byType(tree, 'WorkflowNodeInspector').props.canDuplicate, false);
    byType(tree, 'WorkflowNodeInspector').props.onDelete(graph.nodes[0].id);
    tree = render(props());
    assert.equal(graph.nodes.length, 0);
    drop(tree);
    assert.equal(graph.nodes.length, 1);
    assert.equal(graph.nodes[0].type, type);
    tree = render(props());
    byType(tree, 'WorkflowNodeInspector').props.onDelete(graph.nodes[0].id);
    tree = render(props());
    byType(tree, 'WorkflowPalette').props.onAdd(type);
    assert.equal(graph.nodes.length, 1);
  });
}

test('non-singleton nodes remain repeatable and unknown node types are rejected', () => {
  const graph = { nodes: workflow.NODE_TYPES.map((type) => workflow.createNode(type)) };
  for (const type of ['data_api', 'data_factor', 'notify', 'watch']) assert.equal(workflow.canAddNode(graph, type), true);
  assert.equal(workflow.canAddNode(graph, 'unknown'), false);
  assert.equal(workflow.canAddNode(graph, 'data_script'), true);
  assert.equal(workflow.canAddNode(graph, 'gate'), false);
  assert.equal(workflow.canAddNode(graph, 'branch'), false);
});

const GROUPED_PALETTE_TYPES = [
  'product', 'indicator', 'trigger',
  'data_api', 'data_factor',
  'data_script', 'watch',
  'prompt',
  'output', 'notify',
];
const PALETTE_NODE_TITLES_ZH = [
  '产品', '指标', '触发', '数据接口', '数据因子', '计算引擎', '监听器', 'Harness', '输出', '通知',
];
const PALETTE_HINTS_ZH = {
  product: '选一只产品来监控',
  indicator: '选指标、设条件',
  trigger: '设检查频率',
  data_api: '取行情、估值、财报数据',
  data_factor: '取因子数据（量化指标）',
  data_script: '用脚本算出指标',
  gate: '满足条件才放行',
  watch: '盯住指标，命中就提醒',
  branch: '按条件走不同分支',
  prompt: '定义 AI 怎么汇报',
  output: '生成报告',
  notify: '推送到指定渠道',
};
const PALETTE_HINTS_EN = {
  product: 'Choose a product to watch',
  indicator: 'Pick a metric and set conditions',
  trigger: 'Set how often to check',
  data_api: 'Fetch quotes, valuation, filings',
  data_factor: 'Fetch factor data (quant metrics)',
  data_script: 'Compute a metric with a script',
  gate: 'Continue only when conditions pass',
  watch: 'Watch a metric and alert on hit',
  branch: 'Take different paths by condition',
  prompt: 'Define how AI reports',
  output: 'Generate a report',
  notify: 'Push to a chosen channel',
};

test('palette lists only PALETTE_NODE_TYPES, including data_script and omitting gate/branch', () => {
  const render = component('WorkflowPalette');
  const tree = render({ graph: { nodes: [] }, onAdd() {} });
  const types = elements(tree)
    .filter((element) => element.props?.['data-node-type'])
    .map((element) => element.props['data-node-type']);
  assert.deepEqual(types, GROUPED_PALETTE_TYPES);
  assert.deepEqual(new Set(types), new Set(workflow.PALETTE_NODE_TYPES));
  assert.equal(types.includes('data_script'), true);
  assert.equal(types.includes('gate'), false);
  assert.equal(types.includes('branch'), false);
  const markup = html(tree);
  assert.match(markup, /<strong>计算引擎<\/strong>/);
  assert.doesNotMatch(markup, /<strong>脚本<\/strong>|<strong>判定闸门<\/strong>|<strong>分支<\/strong>/);
});

test('palette renders five groups, visible node titles, and verb-led hints', () => {
  const tree = component('WorkflowPalette')({ graph: { nodes: [] }, onAdd() {} });
  const groups = elements(tree).filter((element) => element.props?.['data-palette-group']);
  assert.deepEqual(groups.map((element) => element.props['data-palette-group']), [
    'monitor', 'data', 'computeWatch', 'ai', 'output',
  ]);
  const markup = html(tree);
  for (const title of ['监控三步', '取数据', '计算与监听', '智能处理', '结果输出']) {
    assert.match(markup, new RegExp(title));
  }
  for (const title of PALETTE_NODE_TITLES_ZH) {
    assert.match(markup, new RegExp(`<strong>${title}</strong>`));
  }
  assert.match(markup, /点击节点即可添加到画布/);
  assert.match(markup, /选一只产品来监控/);
  assert.match(markup, /取行情、估值、财报数据/);
  assert.match(markup, /取因子数据（量化指标）/);
  assert.match(markup, /用脚本算出指标/);
  assert.match(markup, /定义 AI 怎么汇报/);
  assert.match(markup, /生成报告/);
  assert.doesNotMatch(markup, /输入关键词，使用/);
  assert.equal(dictionaries.zh['autoEditor.searchHint'], '输入关键词，使用 ↑ ↓ 和 Enter 选择');
  assert.equal(dictionaries.en['autoEditor.searchHint'], 'Type keywords; use ↑ ↓ and Enter to select');
  const hintKeys = {
    product: 'flow.product.hint', indicator: 'flow.indicator.hint', trigger: 'flow.trigger.hint',
    prompt: 'workflowNode.hintPrompt', data_api: 'workflowNode.hintDataApi',
    data_factor: 'workflowNode.hintDataFactor', data_script: 'workflowNode.hintDataScript',
    gate: 'workflowNode.hintGate', watch: 'workflowNode.hintWatch', branch: 'workflowNode.hintBranch',
    output: 'workflowNode.hintOutput', notify: 'workflowNode.hintNotify',
  };
  assert.equal(Object.keys(hintKeys).length, 12);
  assert.equal(Object.keys(PALETTE_HINTS_ZH).length, 12);
  for (const [type, key] of Object.entries(hintKeys)) {
    assert.equal(dictionaries.zh[key], PALETTE_HINTS_ZH[type], key);
    assert.equal(dictionaries.en[key], PALETTE_HINTS_EN[type], key);
  }
  const source = readFileSync(new URL('../components/WorkflowPalette.jsx', import.meta.url), 'utf8');
  assert.doesNotMatch(source, /autoEditor\.searchHint/);
  assert.match(source, /workflowNode\.hintDataApi/);
  assert.match(source, /workflowNode\.hintDataFactor/);
});

for (const language of ['zh', 'en']) {
  test(`${language}: Harness titles and prompt field are localized; hidden template metadata survives editing`, () => {
    assert.equal(dictionaries[language]['autoEditor.nodePrompt'], 'Harness');
    assert.equal(Object.keys(dictionaries[language]).filter((key) => key.startsWith('autoEditor.')).length, 108);
    const node = { ...workflow.createNode('prompt'), data: { text: '', templateId: 'legacy-template', variables: ['symbol'] } };
    let updated;
    const tree = component('WorkflowNodeInspector', language)({ node, canDuplicate: false, onDuplicate() {}, onChange: (next) => { updated = next; } });
    assert.equal(byType(tree, 'h3').props.children, 'Harness');
    const fields = elements(tree).filter((element) => ['input', 'textarea'].includes(element.type));
    assert.equal(fields.length, 1);
    assert.equal(fields[0].props['aria-label'], language === 'zh' ? '提示词' : 'Prompt');
    fields[0].props.onChange({ target: { value: 'Updated prompt' } });
    assert.deepEqual(workflow.deserializeGraph(workflow.serializeGraph({ nodes: [updated] })).nodes[0].data,
      { text: 'Updated prompt', templateId: 'legacy-template', variables: ['symbol'] });
    assert.equal(byType(tree, 'button').props.disabled, true);
    const designer = component('WorkflowDesigner', language)({ value: { nodes: [node] } });
    const card = byType(designer, 'ReactFlow').props.nodeTypes.prompt;
    assert.equal(byType(card({ type: 'prompt', data: node.data }), 'strong').props.children.at(-1), 'Harness');
  });
}

// Task 121 data as supplied; no scriptKey is present, so host fields provide labels.
const task121WatchData = {
  params: { symbol: '000426.SZ', market: 'A' }, intervalSec: 60,
  field: 'last', op: 'lte', compareField: 'boll_lower', cooldownSec: 1800,
  action: 'trigger_run', offHours: false,
};
// Relevant output declarations from templates/task_scripts/tech_snapshot.json.
const watchSummaryOutputs = [
  { path: 'last', type: 'number', label: '最新价', labelEn: 'Last price', role: 'threshold' },
  { path: 'boll_lower', type: 'number', label: '布林下轨', labelEn: 'Bollinger lower band', role: 'base' },
];
const watchConditionText = {
  zh: '当 最新价 低于或等于 布林下轨 时命中',
  en: 'Hits when Last price at or below Bollinger lower band',
};
const cardSummary = (card) => find(card, (element) => element.props.className?.split(' ').includes('workflow-node-summary'));
const designerWithLibrary = (language, fetchScriptLibrary, extra = {}) => component('WorkflowDesigner', language, {
  '../lib/workflowScheduler.js': { ...workflowScheduler, fetchScriptLibrary, ...extra },
});

for (const language of ['zh', 'en']) {
  test(`${language}: watch card renders task 121 condition from host fields and retains timing`, () => {
    workflowCanvasHost.bindWorkflowCanvasHost({ scriptFields: { watch121: watchSummaryOutputs } });
    try {
      const node = { ...workflow.createNode('watch'), data: task121WatchData };
      const render = designerWithLibrary(language, async () => ({ scripts: [], unavailable: true }));
      const flow = byType(render({ value: { nodes: [node] } }), 'ReactFlow');
      const renderedNode = flow.props.nodes[0];
      const summary = cardSummary(flow.props.nodeTypes.watch(renderedNode));
      assert.equal(summary.props.children[0], watchConditionText[language]);
      const legacy = workflow.nodeSummary('watch', node.data, (key, vars) => translate(key, vars, language), language);
      assert.equal(summary.props.children[1].props.children.join(''), ` · ${legacy}`);
      assert.equal(summary.props.title, `${watchConditionText[language]} · ${legacy}`);
      assert.match(summary.props.className, /workflow-node-summary-condition/);
      assert.match(html(summary), /60s \/ 1800s/);
      assert.equal(renderedNode.width, 224);
      assert.equal(renderedNode.height, 104);
      assert.equal(Object.hasOwn(node.data, 'conditionFields'), false);
    } finally {
      workflowCanvasHost.resetWorkflowCanvasHost();
    }
  });

  test(`${language}: watch card without condition fields keeps old summary; gate stays unchanged`, () => {
    const render = designerWithLibrary(language, async () => ({ scripts: [], unavailable: true }));
    const flow = byType(render({ value: { nodes: [] } }), 'ReactFlow');
    const data = { ...task121WatchData, scriptLabel: '布林带监控', scriptLabelEn: 'Bollinger watch' };
    const t = (key, vars) => translate(key, vars, language);
    for (const conditionFields of [undefined, []]) {
      const summary = cardSummary(flow.props.nodeTypes.watch({ type: 'watch', data: { ...data, conditionFields } }));
      assert.equal(summary.props.children[0], workflow.nodeSummary('watch', data, t, language));
      assert.equal(summary.props.title, summary.props.children[0]);
      assert.equal(summary.props.className, 'workflow-node-summary');
      assert.equal(byType(summary, 'small'), undefined);
    }
    const gate = cardSummary(flow.props.nodeTypes.gate({ type: 'gate', data: { ...data, conditionFields: watchSummaryOutputs } }));
    assert.equal(gate.props.children[0], workflow.nodeSummary('gate', data, t, language));
    assert.equal(gate.props.className, 'workflow-node-summary');
  });
}

test('designer loads script library asynchronously and collects condition fields only for watch nodes', async () => {
  workflowCanvasHost.resetWorkflowCanvasHost();
  let resolveLibrary;
  const pending = new Promise((resolve) => { resolveLibrary = resolve; });
  const collectedTypes = [];
  const render = designerWithLibrary('zh', () => pending, {
    collectGateFieldOptions: (args) => {
      collectedTypes.push(args.node.type);
      return workflowScheduler.collectGateFieldOptions(args);
    },
  });
  const watch = { ...workflow.createNode('watch'), data: {
    ...task121WatchData, scriptKey: 'tech_snapshot', scriptLabel: '技术指标快照',
  } };
  const props = { value: { nodes: [watch, workflow.createNode('gate'), workflow.createNode('prompt')] } };
  let flow = byType(render(props), 'ReactFlow');
  assert.equal(flow.props.nodes[0].data.conditionFields.length, 0);
  resolveLibrary(await workflowScheduler.fetchScriptLibrary(async () => ({ scripts: [
    { key: 'tech_snapshot', title: '技术指标快照', titleEn: 'Technical snapshot', outputs: watchSummaryOutputs },
  ] })));
  await pending;
  flow = byType(render(props), 'ReactFlow');
  assert.equal(flow.props.nodes[0].data.conditionFields.length, 2);
  assert.ok(flow.props.nodes.slice(1).every((node) => !Object.hasOwn(node.data, 'conditionFields')));
  assert.deepEqual(collectedTypes, ['watch', 'watch']);
  const summary = cardSummary(flow.props.nodeTypes.watch(flow.props.nodes[0]));
  assert.equal(summary.props.children[0], watchConditionText.zh);
  assert.equal(summary.props.title, `${watchConditionText.zh} · 技术指标快照 · 60s / 1800s`);
});

test('unavailable script library silently leaves watch cards on their legacy summary', async () => {
  workflowCanvasHost.resetWorkflowCanvasHost();
  const unavailable = workflowScheduler.fetchScriptLibrary(async () => { throw new Error('offline'); });
  const render = designerWithLibrary('zh', () => unavailable);
  const props = { value: { nodes: [{ ...workflow.createNode('watch'), data: {
    ...task121WatchData, scriptKey: 'tech_snapshot', scriptLabel: '布林带监控',
  } }] } };
  render(props);
  await unavailable;
  const flow = byType(render(props), 'ReactFlow');
  assert.equal(flow.props.nodes[0].data.conditionFields.length, 0);
  const summary = cardSummary(flow.props.nodeTypes.watch(flow.props.nodes[0]));
  assert.equal(summary.props.title, '布林带监控 · 60s / 1800s');
  assert.equal(summary.props.className, 'workflow-node-summary');
});

const factorNode = (data) => ({ ...workflow.createNode('data_factor'), data: { ...workflow.createNode('data_factor').data, ...data } });
const labelOf = (tree, key, language = 'zh') => find(tree, (element) => element.props['aria-label'] === translate(key, {}, language));

test('inspector between uses two numeric inputs and keeps unit hint', () => {
  let node = factorNode({ factorKey: 'volume_ratio' });
  let updated;
  const render = component('WorkflowNodeInspector');
  const props = () => ({ node, onChange: (next) => { updated = next; } });
  let tree = render(props());
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.unitHint', { unit: translate('workflowNode.unitRatio') }, 'zh')));
  labelOf(tree, 'workflowNode.fieldConditionOp').props.onChange({ target: { value: 'between' } });
  node = updated;
  tree = render(props());
  labelOf(tree, 'workflowNode.fieldConditionValueMin').props.onChange({ target: { value: '1.2' } });
  node = updated;
  tree = render(props());
  labelOf(tree, 'workflowNode.fieldConditionValueMax').props.onChange({ target: { value: '3' } });
  assert.deepEqual(workflow.deserializeGraph(workflow.serializeGraph({ nodes: [updated] })).nodes[0].data.condition, { op: 'between', value: [1.2, 3] });
});

test('inspector switches symbol labels by factor category', () => {
  const render = component('WorkflowNodeInspector');
  const security = render({ node: factorNode({ factorKey: 'rsi' }) });
  const metal = render({ node: factorNode({ factorKey: 'gold_etf_entry' }) });
  const market = render({ node: factorNode({ factorKey: 'mkt_limit_up_cnt' }) });
  assert.ok(labelOf(security, 'workflowNode.fieldSymbol'));
  assert.equal(labelOf(security, 'workflowNode.fieldSymbol').props.placeholder, translate('workflowNode.fieldSymbolPlaceholder'));
  assert.ok(labelOf(metal, 'workflowNode.fieldSymbolMetal'));
  assert.equal(labelOf(metal, 'workflowNode.fieldSymbolMetal').props.placeholder, translate('workflowNode.fieldSymbolMetalPlaceholder'));
  assert.ok(labelOf(market, 'workflowNode.fieldSymbolMarket'));
  assert.equal(labelOf(market, 'workflowNode.fieldSymbolMarket').props.placeholder, translate('workflowNode.fieldSymbolMarketPlaceholder'));
});

test('inspector disables unsupported windows and uses boolean value control', () => {
  const render = component('WorkflowNodeInspector');
  const drawdown = render({ node: factorNode({ factorKey: 'drawdown', window: '250d' }) });
  const windowSelect = find(drawdown, (element) => element.type === 'select' && Array.isArray(element.props.children)
    && React.Children.toArray(element.props.children).some((child) => child.props?.value === '250d'));
  const options = React.Children.toArray(windowSelect.props.children);
  const threeY = options.find((option) => option.props.value === '3y');
  const twoFifty = options.find((option) => option.props.value === '250d');
  assert.equal(threeY, undefined);
  assert.equal(twoFifty.props.value, '250d');
  assert.equal(twoFifty.props.disabled, false);
  assert.equal(String(twoFifty.props.children), '250 天');
  assert.ok(elements(drawdown).some((element) => element.props?.children === translate('autoEditor.windowLabel')));
  const legacy = render({ node: factorNode({ factorKey: 'drawdown', window: '3y' }) });
  const legacySelect = find(legacy, (element) => element.type === 'select' && Array.isArray(element.props.children)
    && React.Children.toArray(element.props.children).some((child) => child.props?.value === '3y'));
  const legacyThreeY = React.Children.toArray(legacySelect.props.children).find((option) => option.props.value === '3y');
  assert.equal(legacyThreeY.props.disabled, true);
  assert.equal(String(legacyThreeY.props.children), `3 年${translate('workflowNode.unsupportedSuffix')}`);
  const drawdownEn = component('WorkflowNodeInspector', 'en')({ node: factorNode({ factorKey: 'drawdown', window: '250d' }) });
  const enSelect = find(drawdownEn, (element) => element.type === 'select' && Array.isArray(element.props.children)
    && React.Children.toArray(element.props.children).some((child) => child.props?.value === '250d'));
  assert.equal(React.Children.toArray(enSelect.props.children).some((option) => option.props.value === '3y'), false);
  assert.ok(elements(drawdownEn).some((element) => element.props?.children === translate('autoEditor.windowLabel', {}, 'en')));
  const factorPicker = byType(drawdown, 'KeywordPicker');
  const drawdownItem = factors.DATA_FACTORS.find((item) => item.key === 'drawdown');
  assert.match(factorPicker.props.secondary(drawdownItem), /20 天 \/ 60 天 \/ 120 天 \/ 250 天/);
  assert.doesNotMatch(factorPicker.props.secondary(drawdownItem), /3 年|5 年/);
  const fcf = render({ node: factorNode({ factorKey: 'free_cash_flow' }) });
  assert.ok(elements(fcf).some((element) => element.props?.children === translate('workflowNode.unsupportedFreeCashFlow')));
  let node = factorNode({ factorKey: 'is_multi_ma_bullish', condition: { op: 'eq' } });
  let updated;
  const boolTree = render({ node, onChange: (next) => { updated = next; } });
  const boolSelect = labelOf(boolTree, 'workflowNode.fieldConditionValueBool');
  assert.ok(boolSelect);
  boolSelect.props.onChange({ target: { value: 'true' } });
  assert.deepEqual(workflow.deserializeGraph(workflow.serializeGraph({ nodes: [updated] })).nodes[0].data.condition, { op: 'eq', value: true });
});

test('data_api inspector fills declared params, keeps extras, and allows clear', () => {
  const api = interfaces.DATA_INTERFACES.find((item) => item.key === 'aspd_quote_realtime');
  let node = {
    ...workflow.createNode('data_api'),
    data: { ...workflow.createNode('data_api').data, apiKey: api.key, params: { codes: '600519', extraFlag: 1 } },
  };
  let updated;
  const render = component('WorkflowNodeInspector');
  const props = () => ({ node, onChange: (next) => { updated = next; } });
  let tree = render(props());
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.paramsHint')));
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.paramsAdvanced')));
  const codes = find(tree, (element) => element.props['aria-label'] === 'codes');
  assert.equal(codes.props.value, '600519');
  codes.props.onChange({ target: { value: '000001' } });
  assert.equal(updated.data.params.codes, '000001');
  assert.equal(updated.data.params.extraFlag, 1);
  node = updated;
  tree = render(props());
  find(tree, (element) => element.props['aria-label'] === `${translate('workflowNode.paramsClear')} codes`).props.onClick();
  assert.equal(Object.hasOwn(updated.data.params, 'codes'), false);
  assert.equal(updated.data.params.extraFlag, 1);
  const empty = render({
    node: { ...workflow.createNode('data_api'), data: { ...workflow.createNode('data_api').data, apiKey: 'aspd_health' } },
  });
  assert.ok(elements(empty).some((element) => element.props?.children === translate('workflowNode.paramsEmpty')));
});

test('data_api picker shows a note instead of the HTTP path', () => {
  const api = interfaces.DATA_INTERFACES.find((item) => item.key === 'aspd_quote_realtime');
  const render = component('WorkflowNodeInspector');
  const tree = render({
    node: {
      ...workflow.createNode('data_api'),
      data: { ...workflow.createNode('data_api').data, apiKey: api.key },
    },
  });
  const picker = byType(tree, 'KeywordPicker');
  const extra = picker.props.secondary(api);
  assert.match(extra, /通达信实时盘口/);
  assert.doesNotMatch(extra, /GET\s+\//);
  assert.doesNotMatch(extra, /\/api\/v1\//);
  assert.equal(elements(tree).some((element) => element.props?.children === translate('autoEditor.apiPathReadonly')), false);
  assert.doesNotMatch(html(tree), /GET\s+\/api\/v1\//);
});

for (const type of ['data_script', 'watch', 'data_api']) {
  test(`${type}: parameter titles and enum labels follow language switches while edits retain keys and values`, () => {
    const paramsSchema = {
      type: 'object', required: ['pool_type'], properties: {
        pool_type: {
          type: 'string', title: '股票池', titleEn: 'Pool type', description: '选择股票池',
          enum: ['auto', 'list'], enumNames: ['自动', '指定列表'], enumNamesEn: ['Automatic', 'List'],
        },
        count: { enum: [1, 2], title: '数量', titleEn: 'Count', enumNames: ['一', '二'], enumNamesEn: ['One', 'Two'] },
        enabled: { enum: [true, false], enumNames: ['开启', '关闭'], enumNamesEn: ['Enabled', 'Disabled'] },
      },
    };
    const scripts = workflowScheduler.normalizeScriptLibrary([{ key: 'localized', paramsSchema }]);
    let node = {
      ...workflow.createNode(type),
      data: { ...workflow.createNode(type).data, scriptKey: 'localized', apiKey: 'aspd_quote_realtime', params: { pool_type: 'auto', extraFlag: 9 } },
    };
    let language = 'zh';
    const render = component('WorkflowNodeInspector', language, {
      '../lib/i18n.js': { useTranslation: () => ({ language, t: (key, vars) => translate(key, vars, language) }) },
      '../lib/interfaceParams.js': { ...interfaceParams, interfaceParamSpecs: () => workflowScheduler.normalizeParamSpecs(paramsSchema) },
    });
    const props = () => ({ node, scripts, onChange: (next) => { node = next; } });
    const field = (tree, name) => find(tree, (element) => element.props['aria-label'] === name);
    for (const nextLanguage of ['zh', 'en', 'zh']) {
      language = nextLanguage;
      const tree = render(props());
      const names = elements(tree).filter((element) => element.props.className === 'workflow-designer-param-name');
      assert.equal(names[0].props.children, language === 'en' ? 'Pool type' : '股票池');
      assert.equal(names[1].props.children, language === 'en' ? 'Count' : '数量');
      const select = field(tree, 'pool_type');
      assert.equal(select.type, 'select');
      assert.equal(select.props.value, 'auto');
      assert.equal(select.props.title, '选择股票池');
      assert.equal(find(tree, (element) => element.props.className === 'workflow-designer-param').props.title, '选择股票池');
      const options = elements(select).filter((element) => element.type === 'option');
      assert.deepEqual(options.map((option) => option.props.value), ['', 'auto', 'list']);
      assert.deepEqual(options.map((option) => option.props.children), language === 'en' ? ['—', 'Automatic', 'List'] : ['—', '自动', '指定列表']);
      assert.ok(elements(tree).some((element) => element.props.className === 'workflow-designer-param-mark is-required'));
      assert.equal(Boolean(find(tree, (element) => element.type === 'details')), type === 'data_api');
    }
    field(render(props()), 'pool_type').props.onChange({ target: { value: 'list' } });
    assert.equal(node.data.params.pool_type, 'list');
    field(render(props()), 'count').props.onChange({ target: { value: '2' } });
    assert.equal(node.data.params.count, 2);
    field(render(props()), 'enabled').props.onChange({ target: { value: 'false' } });
    assert.equal(node.data.params.enabled, false);
    assert.equal(node.data.params.extraFlag, 9);
    assert.equal(Object.hasOwn(node.data.params, '股票池'), false);
    assert.equal(Object.hasOwn(node.data.params, 'Pool type'), false);
    field(render(props()), `${translate('workflowNode.paramsClear')} pool_type`).props.onClick();
    assert.equal(Object.hasOwn(node.data.params, 'pool_type'), false);
    assert.equal(node.data.params.extraFlag, 9);
    assert.ok(find(render(props()), (element) => element.props.className === 'workflow-designer-param-warn'));
  });
}

for (const language of ['zh', 'en']) {
  test(`${language}: parameter labels fall back across languages and then to original names and enum values`, () => {
    const params = [
      { name: 'bare', enum: ['auto', 'list'] },
      { name: 'zh_only', title: '仅中文', enum: ['auto', 'list'], enumNames: ['自动', '列表'] },
      { name: 'en_only', titleEn: 'English only', enum: ['auto', 'list'], enumNamesEn: ['Automatic', 'List'] },
      { name: 'blank', title: ' ', titleEn: '', enum: ['auto', 'list'], enumNames: ['', '列表'], enumNamesEn: ['Automatic', ''] },
      { name: 'invalid', title: {}, titleEn: 42, enum: ['auto', 'list'], enumNames: ['错位'], enumNamesEn: ['Automatic', null] },
    ];
    const scripts = workflowScheduler.normalizeScriptLibrary([{ key: 'fallback', params }]);
    const render = component('WorkflowNodeInspector', language);
    const tree = render({ node: { ...workflow.createNode('data_script'), data: { scriptKey: 'fallback', params: {} } }, scripts });
    const names = elements(tree).filter((element) => element.props.className === 'workflow-designer-param-name');
    assert.deepEqual(names.map((element) => element.props.children), ['bare', '仅中文', 'English only', 'blank', 'invalid']);
    const expected = [
      ['auto', 'list'], ['自动', '列表'], ['Automatic', 'List'], ['Automatic', '列表'], ['auto', 'list'],
    ];
    params.forEach((spec, index) => {
      const select = find(tree, (element) => element.props['aria-label'] === spec.name);
      const options = elements(select).filter((element) => element.type === 'option');
      assert.deepEqual(options.map((option) => option.props.value), ['', 'auto', 'list']);
      assert.deepEqual(options.map((option) => option.props.children), ['—', ...expected[index]]);
    });
  });
}

for (const type of ['data_script', 'watch']) {
  const trendScan = JSON.parse(readFileSync(new URL('../../../../services/invstbot/templates/task_scripts/trend_scan.json', import.meta.url), 'utf8'));
  const scripts = workflowScheduler.normalizeScriptLibrary([{ key: 'trend_scan', ...trendScan }]);
  const field = (tree, name) => find(tree, (element) => element.props['aria-label'] === name);

  test(`${type}: pool switches retain hidden values in onChange and restore them when shown`, () => {
    let node = {
      ...workflow.createNode(type),
      data: { scriptKey: 'trend_scan', params: { pool_type: 'list', extraFlag: 9 } },
    };
    const render = component('WorkflowNodeInspector');
    const props = () => ({ node, scripts, onChange: (next) => { node = next; } });
    const change = (name, value) => field(render(props()), name).props.onChange({ target: { value } });
    let tree = render(props());
    assert.ok(field(tree, 'pool_codes'));
    assert.equal(field(tree, 'index_code'), undefined);
    change('pool_codes', '000933,300750.SZ');
    change('pool_type', 'index');
    tree = render(props());
    assert.equal(field(tree, 'pool_codes'), undefined);
    assert.ok(field(tree, 'index_code'));
    assert.equal(node.data.params.pool_codes, '000933,300750.SZ');
    change('index_code', '000905.SH');
    assert.equal(node.data.params.pool_codes, '000933,300750.SZ');
    change('pool_type', 'list');
    tree = render(props());
    assert.equal(field(tree, 'pool_codes').props.value, '000933,300750.SZ');
    assert.equal(field(tree, 'index_code'), undefined);
    assert.equal(node.data.params.index_code, '000905.SH');
    change('pool_type', 'index');
    assert.equal(field(render(props()), 'index_code').props.value, '000905.SH');
    field(render(props()), `${translate('workflowNode.paramsClear')} index_code`).props.onClick();
    assert.equal(Object.hasOwn(node.data.params, 'index_code'), false);
    assert.equal(node.data.params.pool_codes, '000933,300750.SZ');
    assert.equal(node.data.params.extraFlag, 9);
  });

  test(`${type}: trend scan visibility uses pool defaults and preserves unconditional params`, () => {
    const render = component('WorkflowNodeInspector');
    const conditional = ['pool_codes', 'index_code', 'industry_code', 'top_by', 'top_limit'];
    const cases = [
      [undefined, ['top_by', 'top_limit']], ['', ['top_by', 'top_limit']],
      [null, ['top_by', 'top_limit']], ['  ', ['top_by', 'top_limit']],
      ['auto', ['top_by', 'top_limit']], ['top', ['top_by', 'top_limit']],
      ['list', ['pool_codes']], ['index', ['index_code']], ['industry', ['industry_code']],
      ['leaders', []], ['screen', []], ['watchlist', []],
    ];
    for (const [poolType, visible] of cases) {
      const tree = render({
        node: { ...workflow.createNode(type), data: { scriptKey: 'trend_scan', params: { pool_type: poolType } } },
        scripts,
      });
      for (const name of conditional) assert.equal(Boolean(field(tree, name)), visible.includes(name), `${poolType}: ${name}`);
      for (const name of Object.keys(trendScan.paramsSchema.properties).filter((name) => !conditional.includes(name))) {
        assert.ok(field(tree, name), `${poolType}: unconditional ${name}`);
      }
    }
  });

  test(`${type}: showWhen uses OR dependencies and only visible required params show warnings`, () => {
    const scripts = workflowScheduler.normalizeScriptLibrary([{
      key: 'conditional', watchVisible: true, params: [
        { name: 'pool_type', enum: ['auto', 'list'], default: 'auto' },
        { name: 'mode', enum: ['normal', 'custom'] },
        { name: 'conditional_value', required: true, showWhen: { pool_type: ['list'], mode: ['custom'] } },
        { name: 'missing_dependency', required: true, showWhen: { missing: ['list'] } },
        { name: 'legacy_value' },
      ],
    }]);
    let node = { ...workflow.createNode(type), data: { scriptKey: 'conditional', params: {} } };
    const render = component('WorkflowNodeInspector');
    const props = () => ({ node, scripts, onChange: (next) => { node = next; } });
    const warnings = (tree) => elements(tree).filter((element) => element.props.className === 'workflow-designer-param-warn');
    let tree = render(props());
    assert.equal(field(tree, 'conditional_value'), undefined);
    assert.equal(field(tree, 'missing_dependency'), undefined);
    assert.ok(field(tree, 'legacy_value'));
    assert.equal(warnings(tree).length, 0);
    field(tree, 'mode').props.onChange({ target: { value: 'custom' } });
    tree = render(props());
    assert.ok(field(tree, 'conditional_value'));
    assert.equal(warnings(tree).length, 1);
    field(tree, 'pool_type').props.onChange({ target: { value: 'list' } });
    field(render(props()), 'mode').props.onChange({ target: { value: 'normal' } });
    tree = render(props());
    assert.ok(field(tree, 'conditional_value'));
    assert.equal(warnings(tree).length, 1);
    field(tree, 'pool_type').props.onChange({ target: { value: 'auto' } });
    tree = render(props());
    assert.equal(field(tree, 'conditional_value'), undefined);
    assert.equal(warnings(tree).length, 0);
    assert.equal(elements(tree).some((element) => element.props.className === 'workflow-designer-param-mark is-required'), false);
  });
}

test('script inspector renders JSON Schema params as typed controls', () => {
  const scripts = workflowScheduler.normalizeScriptLibrary([{
    key: 'tech_snapshot',
    paramsSchema: {
      type: 'object',
      required: ['symbol'],
      properties: {
        symbol: { type: 'string' },
        market: { type: 'string', default: 'A', enum: ['A', 'HK', 'US'] },
        days: { type: 'integer', minimum: 1, default: 120 },
        tags: { type: 'array' },
      },
    },
  }]);
  let node = {
    ...workflow.createNode('watch'),
    data: { ...workflow.createNode('watch').data, scriptKey: 'tech_snapshot', params: { leftover: 9 } },
  };
  let updated;
  const render = component('WorkflowNodeInspector');
  const props = () => ({ node, scripts, onChange: (next) => { updated = next; } });
  let tree = render(props());
  assert.equal(elements(tree).some((element) => element.props?.children === translate('workflowNode.paramsEmpty')), false);
  const symbol = find(tree, (element) => element.props['aria-label'] === 'symbol');
  assert.equal(symbol.type, 'input');
  assert.equal(symbol.props.type, 'text');
  assert.ok(elements(tree).some((element) => (
    String(element.props?.className || '').includes('is-required')
    && element.props?.children === translate('workflowNode.paramsRequired')
  )));
  const market = find(tree, (element) => element.props['aria-label'] === 'market');
  assert.equal(market.type, 'input');
  assert.equal(market.props.readOnly, true);
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.marketAuto')));
  const days = find(tree, (element) => element.props['aria-label'] === 'days');
  assert.equal(days.type, 'input');
  assert.equal(days.props.type, 'number');
  assert.equal(days.props.placeholder, '120');
  const tags = find(tree, (element) => element.props['aria-label'] === 'tags');
  assert.equal(tags.type, 'input');
  assert.equal(tags.props.type, 'text');

  symbol.props.onChange({ target: { value: '600519' } });
  assert.equal(updated.data.params.symbol, '600519');
  assert.equal(updated.data.params.leftover, 9);
  node = updated;
  tree = render(props());
  find(tree, (element) => element.props['aria-label'] === 'symbol').props.onChange({ target: { value: '600519.SH' } });
  assert.equal(updated.data.params.symbol, '600519.SH');
  assert.equal(updated.data.params.market, 'A');
  node = updated;
  tree = render(props());
  find(tree, (element) => element.props?.children === translate('workflowNode.marketManual')).props.onClick();
  tree = render(props());
  const marketSelect = find(tree, (element) => element.props['aria-label'] === 'market');
  assert.equal(marketSelect.type, 'select');
  assert.deepEqual(
    React.Children.toArray(marketSelect.props.children).map((child) => child.props?.value),
    ['', 'A', 'HK', 'US'],
  );
  marketSelect.props.onChange({ target: { value: 'HK' } });
  assert.equal(updated.data.params.market, 'HK');
  assert.equal(updated.data.params.leftover, 9);
  node = updated;
  tree = render(props());
  find(tree, (element) => element.props['aria-label'] === 'symbol').props.onChange({ target: { value: '00700.HK' } });
  assert.equal(updated.data.params.symbol, '00700.HK');
  assert.equal(updated.data.params.market, 'HK');
  node = updated;
  tree = render(props());
  find(tree, (element) => element.props['aria-label'] === 'days').props.onChange({ target: { value: '90' } });
  assert.equal(updated.data.params.days, 90);
  node = updated;
  tree = render(props());
  find(tree, (element) => element.props['aria-label'] === 'tags').props.onChange({ target: { value: 'a, b' } });
  assert.deepEqual(updated.data.params.tags, ['a', 'b']);
  assert.equal(updated.data.params.leftover, 9);
  node = updated;
  tree = render(props());
  find(tree, (element) => element.props['aria-label'] === 'days').props.onChange({ target: { value: '' } });
  assert.equal(Object.hasOwn(updated.data.params, 'days'), false);
  assert.equal(updated.data.params.leftover, 9);
});

test('scheduler inspectors expose frozen fields and empty script library', () => {
  const render = component('WorkflowNodeInspector');
  const scripts = [{
    key: 'gold_spot', labelZh: '现货金', labelEn: 'Spot gold',
    params: [{ name: 'symbol', type: 'string', required: true, description: '' }],
  }];
  let node = { ...workflow.createNode('data_script'), data: { ...workflow.createNode('data_script').data } };
  let updated;
  let tree = render({
    node, scripts, scriptsUnavailable: false,
    onChange: (next) => { updated = next; },
  });
  assert.equal(byType(tree, 'KeywordPicker').props.label, translate('workflowNode.fieldScript'));
  const empty = component('WorkflowNodeInspector')({
    node: workflow.createNode('data_script'), scripts: [], scriptsUnavailable: false,
  });
  assert.ok(elements(empty).some((element) => element.props?.children === translate('workflowNode.scriptLibraryEmpty')));
  const unavailable = component('WorkflowNodeInspector')({
    node: workflow.createNode('watch'), scripts: [], scriptsUnavailable: true,
  });
  assert.ok(elements(unavailable).some((element) => element.props?.children === translate('workflowNode.scriptLibraryUnavailable')));
  tree = render({
    node: { ...workflow.createNode('gate'), data: { field: '', op: '', value: '', onMiss: 'silent' } },
    onChange: (next) => { updated = next; },
  });
  assert.match(html(tree), new RegExp(`aria-label="${translate('workflowNode.fieldGateField')}"`));
  assert.equal(translate('workflowNode.fieldGateField'), '监测指标');
  labelOf(tree, 'workflowNode.fieldGateField').props.onChange({ target: { value: 'close' } });
  assert.equal(updated.data.field, 'close');
  assert.equal(updated.data.onMiss, 'silent');
  tree = render({
    node: { ...workflow.createNode('watch'), data: { ...workflow.createNode('watch').data, scriptKey: 'gold_spot' } },
    scripts,
    onChange: (next) => { updated = next; },
  });
  labelOf(tree, 'workflowNode.fieldIntervalSec').props.onChange({ target: { value: '30' } });
  assert.equal(updated.data.intervalSec, 30);
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.intervalHint')));
});

test('notify inspector explains auto-generated summary semantics', () => {
  const render = component('WorkflowNodeInspector');
  const tree = render({ node: { ...workflow.createNode('notify'), data: { channel: 'feishu' } } });
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.notifyContentHint')));
});

test('gate field picker lists script outputs and keeps a stale operator', () => {
  const scripts = [{
    key: 'gold_spot', labelZh: '现货金', labelEn: 'Spot gold',
    params: [],
    outputs: [{ path: 'close', type: 'number', label: '收盘价', unit: 'USD', example: 10 }],
    metadataMissing: false,
  }];
  const node = {
    ...workflow.createNode('watch'),
    data: { ...workflow.createNode('watch').data, scriptKey: 'gold_spot', field: 'close', op: 'contains', value: 'x' },
  };
  const render = component('WorkflowNodeInspector');
  const props = { node, scripts, scriptFields: {} };
  let tree = render(props);
  const fieldInput = labelOf(tree, 'workflowNode.fieldGateField');
  assert.equal(fieldInput.props.role, 'combobox');
  assert.equal(fieldInput.props.placeholder, translate('workflowNode.gateFieldSearchPlaceholder'));
  assert.equal(fieldInput.props.placeholder, '搜索或输入监测指标');
  assert.match(html(tree), /role="combobox"/);
  fieldInput.props.onFocus?.();
  tree = render(props);
  assert.ok(elements(tree).some((element) => element.props?.children === '收盘价'));
  assert.match(html(tree), /收盘价/);
  assert.equal(labelOf(tree, 'workflowNode.fieldGateField').props.value, '收盘价');
  assert.doesNotMatch(labelOf(tree, 'workflowNode.fieldGateField').props.value, /close/);
  const opSelect = labelOf(tree, 'workflowNode.fieldGateOp');
  const opValues = React.Children.toArray(opSelect.props.children).map((child) => child.props?.value);
  assert.ok(opValues.includes('gt'));
  assert.ok(opValues.includes('contains'));
  assert.equal(opSelect.props['aria-invalid'], true);
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.gateOpStale')));
});

test('gate field picker option text includes bilingual names without path', () => {
  const scripts = [{
    key: 'market_quote', labelZh: '实时行情', labelEn: 'Market quote',
    params: [],
    outputs: [
      { path: 'last', type: 'number', label: '最新价', labelEn: 'Last price', unit: '元' },
      { path: 'close', type: 'number', label: '收盘价' },
    ],
    metadataMissing: false,
  }];
  for (const language of ['zh', 'en']) {
    const node = {
      ...workflow.createNode('watch'),
      data: { ...workflow.createNode('watch').data, scriptKey: 'market_quote', field: 'last' },
    };
    const render = component('WorkflowNodeInspector', language);
    const props = { node, scripts, scriptFields: {} };
    labelOf(render(props), 'workflowNode.fieldGateField', language).props.onFocus?.();
    const tree = render(props);
    const last = find(tree, (element) => element.props?.role === 'option'
      && String(element.props?.['aria-label'] || '').includes('Last price'));
    assert.ok(last, language);
    assert.equal(
      last.props['aria-label'],
      language === 'zh' ? '最新价 Last price' : 'Last price 最新价',
    );
    const lastHtml = html(last);
    assert.doesNotMatch(lastHtml, /\blast\b/);
    assert.doesNotMatch(lastHtml, /\bnumber\b/);
    assert.match(lastHtml, /元/);
    const close = find(tree, (element) => element.props?.role === 'option'
      && String(element.props?.['aria-label'] || '').includes('收盘价'));
    assert.ok(close, language);
    assert.equal(close.props['aria-label'], '收盘价');
    assert.doesNotMatch(html(close), /\bclose\b/);
    assert.equal(
      labelOf(tree, 'workflowNode.fieldGateField', language).props.value,
      language === 'zh' ? '最新价' : 'Last price',
    );
  }
});

test('script picker keeps metadataMissing options without showing the system-gap mark', () => {
  const scripts = [{
    key: 'legacy', labelZh: '旧脚本', labelEn: 'Legacy',
    params: [], outputs: [], metadataMissing: true, note: 'gold',
  }];
  const tree = component('WorkflowNodeInspector')({
    node: { ...workflow.createNode('data_script'), data: { ...workflow.createNode('data_script').data } },
    scripts,
  });
  const picker = byType(tree, 'KeywordPicker');
  assert.ok(picker.props.items.some((item) => item.key === 'legacy'));
  assert.doesNotMatch(picker.props.secondary(scripts[0]) || '', /未提供参数\/字段说明/);
});

test('watch inspector stays empty without a selected node', () => {
  const tree = component('WorkflowNodeInspector')({});
  assert.ok(elements(tree).some((element) => (
    element.props?.children === translate('autoEditor.inspectorEmpty')
  )));
});

test('watch script picker filters watchVisible and keeps current off-list value', () => {
  const scripts = [
    {
      key: 'market_quote', labelZh: '实时行情', labelEn: 'Market quote',
      params: [], outputs: [{ path: 'last', type: 'number' }], metadataMissing: false, watchVisible: true,
    },
    {
      key: 'tech_snapshot', labelZh: '技术指标快照', labelEn: 'Tech snapshot',
      params: [], outputs: [{ path: 'ma20', type: 'number' }], metadataMissing: false, watchVisible: true,
    },
    {
      key: 'gold_spot', labelZh: '现货金', labelEn: 'Spot gold',
      params: [], outputs: [{ path: 'close', type: 'number' }], metadataMissing: false, watchVisible: false,
    },
  ];
  const watchTree = component('WorkflowNodeInspector')({
    node: workflow.createNode('watch'),
    scripts,
  });
  assert.deepEqual(
    byType(watchTree, 'KeywordPicker').props.items.map((item) => item.key),
    ['market_quote', 'tech_snapshot'],
  );

  const keepTree = component('WorkflowNodeInspector')({
    node: {
      ...workflow.createNode('watch'),
      data: { ...workflow.createNode('watch').data, scriptKey: 'gold_spot', scriptLabel: '现货金' },
    },
    scripts,
  });
  const keepPicker = byType(keepTree, 'KeywordPicker');
  assert.equal(keepPicker.props.value.key, 'gold_spot');
  assert.equal(keepPicker.props.value.label, '现货金');
  const retained = keepPicker.props.items.find((item) => item.key === 'gold_spot');
  assert.ok(retained);
  assert.equal(retained.watchClosed, true);
  assert.match(keepPicker.props.secondary(retained), /已停止开放/);
  assert.ok(elements(keepTree).some((element) => (
    element.props?.children === translate('workflowNode.scriptWatchClosedHint')
  )));

  const scriptTree = component('WorkflowNodeInspector')({
    node: workflow.createNode('data_script'),
    scripts,
  });
  assert.deepEqual(
    byType(scriptTree, 'KeywordPicker').props.items.map((item) => item.key),
    ['market_quote', 'tech_snapshot', 'gold_spot'],
  );
});

test('script picker never lists internal scripts and has no system-script toggle', () => {
  const scripts = [
    {
      key: 'compute_event', labelZh: '事件计算', labelEn: 'compute_event',
      params: [], outputs: [], metadataMissing: true, internal: true, note: 'event',
    },
    {
      key: 'plain', labelZh: '普通脚本', labelEn: 'plain',
      params: [], outputs: [], metadataMissing: true, note: 'plain',
    },
    {
      key: 'gold_spot', labelZh: '现货金', labelEn: 'Spot gold',
      params: [], outputs: [{ path: 'close', type: 'number', label: '收盘价' }],
      metadataMissing: false, note: 'gold',
    },
  ];
  const render = component('WorkflowNodeInspector');
  const props = { node: workflow.createNode('watch'), scripts };
  const tree = render(props);
  const picker = byType(tree, 'KeywordPicker');
  assert.deepEqual(picker.props.items.map((item) => item.key), ['gold_spot', 'plain']);
  assert.equal(picker.props.items.some((item) => item.internal), false);
  assert.equal(picker.props.footer, undefined);
  assert.doesNotMatch(html(tree), /显示系统脚本|系统任务专用|系统脚本/);
  assert.equal(picker.props.groupLabel('available'), translate('workflowNode.scriptGroupAvailable'));
  assert.equal(picker.props.groupLabel('other'), translate('workflowNode.scriptGroupOther'));
  assert.doesNotMatch(picker.props.secondary(scripts[1]), /未提供参数\/字段说明/);
});

test('selecting an internal script shows the task-package hint and empty-field reason', () => {
  const scripts = [{
    key: 'compute_event', labelZh: '事件计算', labelEn: 'compute_event',
    params: [], outputs: [], metadataMissing: true, internal: true, note: 'event',
  }];
  const tree = component('WorkflowNodeInspector')({
    node: {
      ...workflow.createNode('watch'),
      data: { ...workflow.createNode('watch').data, scriptKey: 'compute_event' },
    },
    scripts,
  });
  const picker = byType(tree, 'KeywordPicker');
  assert.equal(picker.props.value.key, 'compute_event');
  assert.equal(picker.props.value.label, '事件计算');
  assert.equal(picker.props.items.some((item) => item.internal || item.key === 'compute_event'), false);
  assert.equal(picker.props.footer, undefined);
  const chipTree = component('KeywordPicker')({
    items: picker.props.items,
    value: picker.props.value,
    label: '脚本',
  });
  assert.match(html(chipTree), /事件计算/);
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.scriptInternalHint')));
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.gateFieldNoOptionsInternal')));
  assert.match(html(tree), /该脚本供系统后台任务使用/);
  assert.doesNotMatch(html(tree), /显示系统脚本|系统任务专用/);
});

test('keyword picker option text follows language for bilingual script names', () => {
  const items = [
    { key: 'market_quote', labelZh: '实时行情', labelEn: 'Market quote', keywords: ['quote'] },
    { key: 'gold_spot', labelZh: '现货金', labelEn: '', keywords: ['gold'] },
  ];
  for (const language of ['zh', 'en']) {
    const render = component('KeywordPicker', language);
    const props = { items, label: '脚本' };
    find(render(props), (element) => element.props?.role === 'combobox').props.onFocus();
    const tree = render(props);
    const quote = find(tree, (element) => element.props?.role === 'option'
      && String(element.props?.['aria-label'] || '').includes('market_quote') === false
      && String(element.props?.['aria-label'] || '').includes(language === 'en' ? 'Market quote' : '实时行情'));
    assert.ok(quote, language);
    assert.equal(quote.props['aria-label'], language === 'zh' ? '实时行情 Market quote' : 'Market quote 实时行情');
    const gold = find(tree, (element) => element.props?.role === 'option'
      && String(element.props?.['aria-label'] || '').includes('现货金'));
    assert.ok(gold, language);
    assert.equal(gold.props['aria-label'], language === 'zh' ? '现货金 gold_spot' : 'gold_spot 现货金');
  }
});

test('keyword picker renders group headers and internal warning class', () => {
  const items = [
    { key: 'gold_spot', labelZh: '现货金', labelEn: 'Spot gold', keywords: ['gold'] },
    { key: 'compute_event', labelZh: '事件计算', labelEn: 'Event', keywords: ['event'], internal: true },
  ];
  const render = component('KeywordPicker');
  const props = {
    items,
    label: '脚本',
    groupOf: (item) => (item.internal ? 'internal' : 'available'),
    groupLabel: (group) => (group === 'internal' ? translate('workflowNode.scriptGroupInternal') : translate('workflowNode.scriptGroupAvailable')),
    optionClassName: (item) => (item.internal ? 'is-internal' : undefined),
    secondary: (item) => (item.internal ? translate('workflowNode.scriptInternalMark') : item.key),
  };
  let tree = render(props);
  find(tree, (element) => element.props?.role === 'combobox').props.onFocus();
  tree = render(props);
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.scriptGroupAvailable')));
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.scriptGroupInternal')));
  const internalOpt = find(tree, (element) => element.props?.className === 'is-internal');
  assert.ok(internalOpt);
  assert.equal(internalOpt.props.role, 'option');
  assert.match(html(tree), /系统任务专用/);
  assert.doesNotMatch(html(tree), /未提供参数\/字段说明/);
});

test('inspector merges this-run scriptFields into the field picker', () => {
  const scripts = [{
    key: 'gold_spot', labelZh: '现货金', labelEn: 'Spot gold',
    params: [], outputs: [{ path: 'close', type: 'number', label: '收盘价' }],
  }];
  const render = component('WorkflowNodeInspector');
  const node = {
    ...workflow.createNode('watch'),
    data: { ...workflow.createNode('watch').data, scriptKey: 'gold_spot' },
  };
  const props = {
    node,
    scripts,
    scriptFields: { [node.id]: [{ path: 'bid', type: 'number', example: 1 }] },
  };
  let tree = render(props);
  labelOf(tree, 'workflowNode.fieldGateField').props.onFocus?.();
  tree = render(props);
  assert.ok(elements(tree).some((element) => element.props?.children === '收盘价'));
  assert.ok(elements(tree).some((element) => String(element.props?.children || '').includes(translate('workflowNode.gateFieldFromTest'))));
});

function fieldPickerOptionLabels(tree) {
  const list = find(tree, (element) => element.props?.role === 'listbox');
  return React.Children.toArray(list?.props?.children || [])
    .filter((item) => item?.props?.role === 'option')
    .map((item) => {
      const strong = React.Children.toArray(item.props?.children || []).find((child) => child?.type === 'strong');
      return strong?.props?.children;
    });
}

test('gate field picker opens every option, filters after typing, and still accepts a custom path', () => {
  const outputs = [
    { path: 'symbol', type: 'string', label: '代码' },
    { path: 'name', type: 'string', label: '名称' },
    { path: 'last', type: 'number', label: '最新价', unit: '元' },
    { path: 'prev_close', type: 'number', label: '昨收' },
    { path: 'change', type: 'number', label: '涨跌' },
    { path: 'change_percent', type: 'number', label: '涨跌幅' },
    { path: 'time', type: 'string', label: '时间' },
    { path: 'source', type: 'string', label: '来源' },
  ];
  const scripts = [{
    key: 'gold_spot', labelZh: '现货金', labelEn: 'Spot gold',
    params: [], outputs,
  }];
  let node = {
    ...workflow.createNode('watch'),
    data: { ...workflow.createNode('watch').data, scriptKey: 'gold_spot', field: 'last', op: 'gt', value: '1' },
  };
  const render = component('WorkflowNodeInspector');
  const props = () => ({ node, scripts, onChange: (next) => { node = next; } });
  let tree = render(props());
  const field = () => labelOf(tree, 'workflowNode.fieldGateField');
  field().props.onFocus?.();
  tree = render(props());
  assert.deepEqual(fieldPickerOptionLabels(tree), [
    '最新价', '代码', '名称', '昨收', '涨跌', '涨跌幅', '时间', '来源',
  ]);
  assert.equal(find(tree, (element) => element.props?.['aria-current'] === 'true')?.props?.className, 'is-current');
  assert.match(html(tree), /当前/);
  field().props.onChange({ target: { value: 'name' } });
  tree = render(props());
  assert.deepEqual(fieldPickerOptionLabels(tree), ['名称']);
  field().props.onChange({ target: { value: 'last' } });
  tree = render(props());
  assert.deepEqual(fieldPickerOptionLabels(tree), [
    '最新价', '代码', '名称', '昨收', '涨跌', '涨跌幅', '时间', '来源',
  ]);
  field().props.onKeyDown({
    nativeEvent: { isComposing: false },
    key: 'ArrowDown',
    preventDefault() {},
  });
  tree = render(props());
  field().props.onKeyDown({
    nativeEvent: { isComposing: false },
    key: 'Enter',
    preventDefault() {},
  });
  tree = render(props());
  assert.equal(node.data.field, 'symbol');
  assert.equal(field().props.value, '代码');
  field().props.onFocus?.();
  tree = render(props());
  field().props.onChange({ target: { value: 'custom.path' } });
  tree = render(props());
  assert.equal(node.data.field, 'custom.path');
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.gateFieldCustomHint')));
  field().props.onKeyDown({
    nativeEvent: { isComposing: false },
    key: 'Escape',
    preventDefault() {},
  });
  tree = render(props());
  assert.equal(find(tree, (element) => element.props?.role === 'listbox'), undefined);
});

test('watch node without outputs falls back to a plain field input', () => {
  const tree = component('WorkflowNodeInspector')({
    node: { ...workflow.createNode('watch'), data: { ...workflow.createNode('watch').data, scriptKey: 'empty' } },
    scripts: [{ key: 'empty', labelZh: '空', labelEn: 'Empty', params: [], outputs: [] }],
  });
  assert.equal(labelOf(tree, 'workflowNode.fieldGateField').props.role, undefined);
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.gateFieldNoOptions')));
  assert.match(html(tree), /当前脚本未提供可输出字段/);
});

test('inspector keeps rendering when switching across all node types', () => {
  const source = readFileSync(new URL('../components/WorkflowNodeInspector.jsx', import.meta.url), 'utf8');
  assert.doesNotMatch(source, /\{InterfaceParamsForm\(/);
  assert.doesNotMatch(source, /\{GateFieldPicker\(/);
  const render = component('WorkflowNodeInspector');
  const scripts = [{
    key: 'gold_spot', labelZh: '现货金', labelEn: 'Spot gold',
    params: [], outputs: [{ path: 'last', type: 'number', label: '最新价' }],
  }];
  const nodes = [
    workflow.createNode('prompt'),
    { ...workflow.createNode('data_api'), data: { ...workflow.createNode('data_api').data, apiKey: 'aspd_quote_realtime' } },
    workflow.createNode('data_factor'),
    { ...workflow.createNode('data_script'), data: { ...workflow.createNode('data_script').data, scriptKey: 'gold_spot' } },
    { ...workflow.createNode('gate'), data: { field: 'last', op: 'gt', value: '1', onMiss: 'silent' } },
    { ...workflow.createNode('watch'), data: { ...workflow.createNode('watch').data, scriptKey: 'gold_spot', field: 'last' } },
    workflow.createNode('output'),
    { ...workflow.createNode('notify'), data: { channel: 'feishu' } },
  ];
  for (const node of nodes) {
    const tree = render({ node, scripts, graph: { nodes, edges: [] } });
    assert.equal(tree.type, 'section');
    assert.equal(tree.props.className, 'workflow-designer-inspector');
    assert.match(html(tree), /workflow-designer-inspector/);
  }
  const gateNode = { ...workflow.createNode('gate'), data: { field: 'last', op: '', value: '' } };
  const gate = render({
    node: gateNode,
    scripts,
    scriptFields: { [gateNode.id]: [{ path: 'last', type: 'number', example: 1 }] },
  });
  assert.match(html(gate), /role="combobox"/);
  assert.match(html(gate), /最新价|last/);
  const numberOps = labelOf(gate, 'workflowNode.fieldGateOp');
  const opValues = React.Children.toArray(numberOps.props.children).map((child) => child.props?.value);
  assert.deepEqual(opValues.filter(Boolean), ['gt', 'gte', 'lt', 'lte', 'eq', 'ne', 'between', 'not_between']);
});

test('sentinel panel lists this-run fields and apply writes the selected gate', async () => {
  let graph = workflow.deserializeGraph({ nodes: [workflow.createNode('gate')] });
  const designerRender = component('WorkflowDesigner');
  const designerProps = () => ({ value: graph, onChange: (next) => { graph = next; } });
  let designer = designerRender(designerProps());
  byType(designer, 'ReactFlow').props.onNodeClick(null, graph.nodes[0]);
  designer = designerRender(designerProps());
  assert.equal(typeof workflowCanvasHost.readWorkflowCanvasHost().applyGateField, 'function');

  const render = component('WorkflowSentinelPanel');
  const props = {
    taskId: 't1',
    api: {
      signals: async () => [],
      testWatch: async () => ({
        hit: true,
        reason: 'ok',
        scriptFields: { w1: [{ path: 'last', type: 'number', example: 9 }] },
      }),
    },
    onUseField: (field) => workflowCanvasHost.readWorkflowCanvasHost().applyGateField?.(field),
  };
  let tree = render(props);
  const testButton = find(tree, (element) => element.type === 'button'
    && element.props.children === translate('automations.watchTest'));
  await testButton.props.onClick();
  tree = render(props);
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.watchTestFields')));
  assert.ok(elements(tree).some((element) => element.type === 'th'
    && element.props?.children === translate('workflowNode.watchTestFieldPath')));
  assert.ok(elements(tree).some((element) => element.type === 'th' && element.props?.children === '监测指标'));
  const useButton = find(tree, (element) => element.type === 'button'
    && element.props.children === translate('workflowNode.watchTestUseField'));
  useButton.props.onClick();
  assert.equal(graph.nodes[0].data.field, 'last');
  assert.equal(graph.nodes[0].data.op, 'gt');
});

function techSnapshotScripts() {
  return [{
    key: 'tech_snapshot', labelZh: '技术指标快照', labelEn: 'Technical snapshot',
    params: [], metadataMissing: false,
    outputs: [
      { path: 'last', type: 'number', label: '现价', labelEn: 'Last', role: 'threshold' },
      { path: 'ma20', type: 'number', label: '二十日均线', labelEn: 'MA 20', role: 'base' },
      {
        path: 'price_vs_ma20', type: 'string', label: '价格相对MA20', labelEn: 'Price vs MA20',
        role: 'state',
        options: [
          { value: 'below', label: '低于 MA20', labelEn: 'Below MA20' },
          { value: 'above', label: '高于 MA20', labelEn: 'Above MA20' },
        ],
      },
      { path: 'as_of', type: 'string', label: '时间', role: 'meta' },
    ],
  }];
}

test('base field shows rewrite hint and rewrites to last lt compareField', () => {
  const scripts = techSnapshotScripts();
  let node = {
    ...workflow.createNode('watch'),
    data: { ...workflow.createNode('watch').data, scriptKey: 'tech_snapshot', field: 'ma20', op: 'gt', value: '' },
  };
  const render = component('WorkflowNodeInspector');
  const props = () => ({ node, scripts, onChange: (next) => { node = next; } });
  let tree = render(props());
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.baseFieldHint')));
  const rewrite = find(tree, (element) => element.type === 'button'
    && String(element.props?.children || '').includes('现价'));
  assert.ok(rewrite);
  rewrite.props.onClick();
  assert.equal(node.data.field, 'last');
  assert.equal(node.data.op, 'lt');
  assert.equal(node.data.compareField, 'ma20');
  tree = render(props());
  assert.ok(elements(tree).some((element) => String(element.props?.children || '').includes('当 现价 低于')));
  assert.ok(!elements(tree).some((element) => String(element.props?.children || '').includes('现价(last)')));
});

test('state field uses a semantic value dropdown and eq/ne operators', () => {
  const scripts = techSnapshotScripts();
  let node = {
    ...workflow.createNode('watch'),
    data: { ...workflow.createNode('watch').data, scriptKey: 'tech_snapshot', field: 'price_vs_ma20', op: 'eq', value: '' },
  };
  const render = component('WorkflowNodeInspector');
  let tree = render({ node, scripts, onChange: (next) => { node = next; } });
  const value = labelOf(tree, 'workflowNode.fieldGateValue');
  assert.equal(value.type, 'select');
  const values = React.Children.toArray(value.props.children).map((child) => child.props?.value);
  assert.ok(values.includes('below'));
  assert.ok(values.includes('above'));
  const labels = React.Children.toArray(value.props.children).map((child) => child.props?.children);
  assert.ok(labels.includes('低于 MA20'));
  const opValues = React.Children.toArray(labelOf(tree, 'workflowNode.fieldGateOp').props.children)
    .map((child) => child.props?.value)
    .filter(Boolean);
  assert.deepEqual(opValues, ['eq', 'ne']);
  value.props.onChange({ target: { value: 'below' } });
  tree = render({ node, scripts, onChange: (next) => { node = next; } });
  assert.equal(node.data.value, 'below');
  assert.ok(elements(tree).some((element) => String(element.props?.children || '').includes('低于 MA20')));
});

test('threshold last can switch from a fixed value to comparing ma20', () => {
  const scripts = techSnapshotScripts();
  let node = {
    ...workflow.createNode('watch'),
    data: { ...workflow.createNode('watch').data, scriptKey: 'tech_snapshot', field: 'last', op: 'lt', value: '70' },
  };
  const render = component('WorkflowNodeInspector');
  const props = () => ({ node, scripts, onChange: (next) => { node = next; } });
  let tree = render(props());
  const compareBtn = find(tree, (element) => element.type === 'button'
    && element.props.children === translate('workflowNode.compareModeField'));
  assert.ok(compareBtn);
  compareBtn.props.onClick();
  tree = render(props());
  assert.equal(node.data.value, undefined);
  const compareField = labelOf(tree, 'workflowNode.fieldCompareField');
  assert.equal(compareField.props.role, 'combobox');
  compareField.props.onFocus?.();
  tree = render(props());
  const ma20 = find(tree, (element) => element.props?.role === 'option'
    && String(element.props?.['aria-label'] || '').includes('二十日均线'));
  assert.ok(ma20);
  ma20.props.onClick();
  tree = render(props());
  assert.equal(node.data.compareField, 'ma20');
  assert.ok(elements(tree).some((element) => String(element.props?.children || '').includes('当 现价 低于')));
  const fixedBtn = find(tree, (element) => element.type === 'button'
    && element.props.children === translate('workflowNode.compareModeFixed'));
  fixedBtn.props.onClick();
  assert.equal(node.data.compareField, undefined);
});

function marketQuoteScripts(outputs) {
  return [{
    key: 'market_quote', labelZh: '实时行情', labelEn: 'Market quote',
    params: [],
    outputs,
    metadataMissing: false,
  }];
}

function watchNodeWithField(field, extra = {}) {
  return {
    ...workflow.createNode('watch'),
    data: { ...workflow.createNode('watch').data, scriptKey: 'market_quote', field, op: 'lt', value: '1', ...extra },
  };
}

test('fixed gate value shows field unit beside the input', () => {
  let node = watchNodeWithField('last');
  const scripts = marketQuoteScripts([
    { path: 'last', type: 'number', label: '最新价', unit: '元' },
    { path: 'change_percent', type: 'number', label: '涨跌幅', unit: '%' },
  ]);
  const render = component('WorkflowNodeInspector');
  const props = () => ({ node, scripts, onChange: (next) => { node = next; } });
  let tree = render(props());
  const unit = find(tree, (element) => element.props?.className === 'workflow-designer-value-unit');
  assert.ok(unit);
  assert.equal(unit.props.children, '元');
  assert.equal(elements(tree).some((element) => element.props?.children === translate('workflowNode.gateValuePercentHint')), false);
  labelOf(tree, 'workflowNode.fieldGateValue').props.onChange({ target: { value: '1%' } });
  assert.equal(node.data.value, '1%');
  tree = render(props());
  assert.equal(labelOf(tree, 'workflowNode.fieldGateValue').props.value, '1%');
  assert.equal(labelOf(tree, 'workflowNode.fieldGateValue').props['aria-invalid'], undefined);
  const compareBtn = find(tree, (element) => element.type === 'button'
    && element.props.children === translate('workflowNode.compareModeField'));
  compareBtn.props.onClick();
  tree = render(props());
  assert.equal(find(tree, (element) => element.props?.className === 'workflow-designer-value-unit'), undefined);
  assert.ok(labelOf(tree, 'workflowNode.fieldCompareField'));
});

test('percent field shows numeric fill hint under the expected value', () => {
  const scripts = marketQuoteScripts([
    { path: 'change_percent', type: 'number', label: '涨跌幅', unit: '%' },
    { path: 'turnover_rate', type: 'number', label: '换手率', unit: '%' },
  ]);
  const render = component('WorkflowNodeInspector');
  const tree = render({ node: watchNodeWithField('change_percent'), scripts });
  const unit = find(tree, (element) => element.props?.className === 'workflow-designer-value-unit');
  assert.ok(unit);
  assert.equal(unit.props.children, '%');
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.gateValuePercentHint')));
  assert.equal(translate('workflowNode.gateValuePercentHint', {}, 'zh'), '按数值填写，如 1 表示 1%');
  assert.equal(translate('workflowNode.gateValuePercentHint', {}, 'en'), 'Enter a number, e.g. 1 means 1%');
  assert.equal(dictionaries.zh['workflowNode.gateValuePercentHint'], '按数值填写，如 1 表示 1%');
  assert.equal(dictionaries.en['workflowNode.gateValuePercentHint'], 'Enter a number, e.g. 1 means 1%');
  const enTree = component('WorkflowNodeInspector', 'en')({
    node: watchNodeWithField('turnover_rate'), scripts,
  });
  assert.ok(elements(enTree).some((element) => element.props?.children === translate('workflowNode.gateValuePercentHint', {}, 'en')));
});

test('gate value hides unit and percent hint when field has no unit', () => {
  const scripts = marketQuoteScripts([
    { path: 'last', type: 'number', label: '最新价' },
    { path: 'close', type: 'number', label: '收盘价', unit: '' },
  ]);
  const render = component('WorkflowNodeInspector');
  const last = render({ node: watchNodeWithField('last'), scripts });
  assert.equal(find(last, (element) => element.props?.className === 'workflow-designer-value-unit'), undefined);
  assert.equal(elements(last).some((element) => element.props?.children === translate('workflowNode.gateValuePercentHint')), false);
  const close = render({ node: watchNodeWithField('close'), scripts });
  assert.equal(find(close, (element) => element.props?.className === 'workflow-designer-value-unit'), undefined);
  assert.equal(elements(close).some((element) => element.props?.children === translate('workflowNode.gateValuePercentHint')), false);
});

test('field picker groups by role in plain language, hides badges and meta', () => {
  const scripts = techSnapshotScripts();
  const node = {
    ...workflow.createNode('watch'),
    data: { ...workflow.createNode('watch').data, scriptKey: 'tech_snapshot', field: 'last' },
  };
  const render = component('WorkflowNodeInspector');
  const props = { node, scripts };
  labelOf(render(props), 'workflowNode.fieldGateField').props.onFocus?.();
  const tree = render(props);
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.fieldRoleGroupThreshold')));
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.fieldRoleGroupBase')));
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.fieldRoleGroupState')));
  assert.equal(translate('workflowNode.fieldRoleGroupBase', {}, 'zh'), '比较基准');
  assert.equal(translate('workflowNode.fieldRoleGroupState', {}, 'zh'), '状态字段');
  assert.equal(translate('workflowNode.fieldRoleGroupMeta', {}, 'zh'), '其他');
  assert.equal(translate('workflowNode.fieldRoleGroupBase', {}, 'en'), 'Compare against');
  assert.equal(translate('workflowNode.fieldRoleGroupState', {}, 'en'), 'State fields');
  assert.equal(translate('workflowNode.fieldRoleGroupMeta', {}, 'en'), 'Other');
  assert.equal(elements(tree).some((element) => element.props?.children === translate('workflowNode.fieldRoleBadgeBase')), false);
  assert.equal(elements(tree).some((element) => element.props?.children === translate('workflowNode.fieldRoleBadgeState')), false);
  assert.equal(elements(tree).some((element) => String(element.props?.children || '').includes('as_of')), false);
});

test('gate field copy uses monitoring metric not field path', () => {
  assert.equal(translate('workflowNode.fieldGateField', {}, 'zh'), '监测指标');
  assert.equal(translate('workflowNode.gateFieldSearchPlaceholder', {}, 'zh'), '搜索或输入监测指标');
  assert.equal(translate('workflowNode.watchTestFieldPath', {}, 'zh'), '监测指标');
  assert.equal(translate('workflowNode.fieldGateField', {}, 'en'), 'Monitoring metric');
  assert.equal(translate('workflowNode.gateFieldSearchPlaceholder', {}, 'en'), 'Search or type a monitoring metric');
  assert.equal(translate('workflowNode.watchTestFieldPath', {}, 'en'), 'Monitoring metric');
  assert.equal(dictionaries.zh['workflowNode.fieldGateField'], '监测指标');
  assert.equal(dictionaries.en['workflowNode.fieldGateField'], 'Monitoring metric');
  for (const language of ['zh', 'en']) {
    const values = [
      dictionaries[language]['workflowNode.fieldGateField'],
      dictionaries[language]['workflowNode.gateFieldSearchPlaceholder'],
      dictionaries[language]['workflowNode.watchTestFieldPath'],
    ].join(' ');
    assert.equal(values.includes('字段路径'), false);
    assert.match(values, language === 'zh' ? /监测指标/ : /[Mm]onitoring metric/);
    assert.equal(/field path/i.test(values), false);
  }
});

test('watch hit action label is 执行工作流', () => {
  const render = component('WorkflowNodeInspector');
  const tree = render({ node: workflow.createNode('watch') });
  const actionSelect = find(tree, (element) => element.props?.['aria-label'] === translate('workflowNode.fieldWatchAction'));
  const labels = React.Children.toArray(actionSelect.props.children).map((child) => child.props?.children);
  assert.ok(labels.includes(translate('workflowNode.actionTriggerRun')));
  assert.equal(translate('workflowNode.actionTriggerRun'), '执行工作流');
  assert.equal(dictionaries.en['workflowNode.actionTriggerRun'], 'Execute workflow');
  assert.equal(dictionaries.zh['workflowNode.actionTriggerRun'], '执行工作流');
});

test('script and watch hide the advanced params editor', () => {
  const scripts = workflowScheduler.normalizeScriptLibrary([{
    key: 'tech_snapshot',
    paramsSchema: { type: 'object', properties: { symbol: { type: 'string' } } },
  }]);
  const render = component('WorkflowNodeInspector');
  for (const type of ['data_script', 'watch']) {
    const tree = render({
      node: {
        ...workflow.createNode(type),
        data: { ...workflow.createNode(type).data, scriptKey: 'tech_snapshot', params: {} },
      },
      scripts,
    });
    assert.equal(elements(tree).some((element) => element.props?.children === translate('workflowNode.paramsAdvanced')), false);
    assert.equal(elements(tree).some((element) => element.props?.children === translate('workflowNode.paramsAdvancedJson')), false);
    assert.equal(elements(tree).some((element) => String(element.props?.className || '').includes('workflow-designer-params-advanced')), false);
    assert.equal(elements(tree).some((element) => element.props?.children === translate('workflowNode.paramsAdvancedHidden')), false);
  }
});

test('hidden extra params show a readonly hint and survive save', () => {
  const scripts = workflowScheduler.normalizeScriptLibrary([{
    key: 'tech_snapshot',
    paramsSchema: { type: 'object', properties: { symbol: { type: 'string' } } },
  }]);
  let node = {
    ...workflow.createNode('watch'),
    data: { ...workflow.createNode('watch').data, scriptKey: 'tech_snapshot', params: { leftover: 9 } },
  };
  let updated;
  const render = component('WorkflowNodeInspector');
  const props = () => ({ node, scripts, onChange: (next) => { updated = next; } });
  let tree = render(props());
  assert.equal(elements(tree).some((element) => element.props?.children === translate('workflowNode.paramsAdvanced')), false);
  assert.equal(elements(tree).some((element) => element.props?.children === translate('workflowNode.paramsAdvancedJson')), false);
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.paramsAdvancedHidden')));
  find(tree, (element) => element.props['aria-label'] === 'symbol').props.onChange({ target: { value: '600519' } });
  assert.equal(updated.data.params.symbol, '600519');
  assert.equal(updated.data.params.leftover, 9);
  node = updated;
  tree = render(props());
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.paramsAdvancedHidden')));
  const scriptTree = render({
    node: {
      ...workflow.createNode('data_script'),
      data: { ...workflow.createNode('data_script').data, scriptKey: 'tech_snapshot', params: { leftover: 9 } },
    },
    scripts,
    onChange: (next) => { updated = next; },
  });
  assert.ok(elements(scriptTree).some((element) => element.props?.children === translate('workflowNode.paramsAdvancedHidden')));
  find(scriptTree, (element) => element.props['aria-label'] === 'symbol').props.onChange({ target: { value: '000001' } });
  assert.equal(updated.data.params.symbol, '000001');
  assert.equal(updated.data.params.leftover, 9);
});

for (const language of ['zh', 'en']) {
  test(`${language}: watch daily cap supports numeric edits, clearing, bounds, and save/reload`, () => {
    let node = workflow.createNode('watch');
    const render = component('WorkflowNodeInspector', language);
    const label = translate('workflowNode.watchDailyLimit', {}, language);
    const field = (tree) => find(tree, (element) => element.props['aria-label'] === label);
    const props = () => ({ node, onChange: (next) => { node = next; } });
    let tree = render(props());
    assert.equal(field(tree).props.type, 'number');
    assert.equal(field(tree).props.min, '0');
    assert.equal(field(tree).props.max, '100');
    assert.equal(field(tree).props.step, '1');
    assert.equal(field(tree).props.value, '');
    const hint = find(tree, (element) => element.props.id === field(tree).props['aria-describedby']);
    assert.equal(hint.props.children, translate('workflowNode.watchDailyLimitHint', {}, language));
    for (const [input, expected] of [['7', 7], ['100', 100], ['101', 100], ['3.8', 3], ['-1', 0], ['0', 0], ['5', 5], ['', undefined]]) {
      field(tree).props.onChange({ target: { value: input } });
      assert.equal(node.data.dailyLimit, expected);
      node = workflow.deserializeGraph(workflow.serializeGraph({ nodes: [node] })).nodes[0];
      assert.equal(node.data.dailyLimit, expected ?? 0);
      tree = render(props());
      assert.equal(field(tree).props.value, expected || '');
    }
    assert.equal(field(render({ node: workflow.createNode('gate') })), undefined);
  });
}

test('watch inspector offHours checkbox defaults unchecked, checks true, missing legacy is false, and save passes through', () => {
  let node = workflow.createNode('watch');
  let updated;
  const render = component('WorkflowNodeInspector');
  const props = () => ({ node, onChange: (next) => { updated = next; } });
  let tree = render(props());
  const box = labelOf(tree, 'workflowNode.fieldOffHours');
  assert.equal(box.props.type, 'checkbox');
  assert.equal(box.props.checked, false);
  assert.ok(elements(tree).some((element) => element.props?.children === translate('workflowNode.offHoursHint')));
  assert.equal(translate('workflowNode.fieldOffHours', {}, 'zh'), '非交易时段也执行');
  assert.equal(translate('workflowNode.offHoursHint', {}, 'zh'), '默认仅在开市时段运行');
  assert.equal(dictionaries.en['workflowNode.fieldOffHours'], 'Run outside market hours');
  assert.equal(dictionaries.en['workflowNode.offHoursHint'], 'Runs during market hours only by default');

  tree = render({
    node: { ...workflow.createNode('watch'), data: { scriptKey: 'gold_spot', intervalSec: 90 } },
    onChange: (next) => { updated = next; },
  });
  assert.equal(labelOf(tree, 'workflowNode.fieldOffHours').props.checked, false);

  labelOf(tree, 'workflowNode.fieldOffHours').props.onChange({ target: { checked: true } });
  assert.equal(updated.data.offHours, true);
  node = updated;
  tree = render(props());
  assert.equal(labelOf(tree, 'workflowNode.fieldOffHours').props.checked, true);
  assert.equal(workflow.deserializeGraph(workflow.serializeGraph({ nodes: [updated] })).nodes[0].data.offHours, true);

  labelOf(tree, 'workflowNode.fieldOffHours').props.onChange({ target: { checked: false } });
  assert.equal(updated.data.offHours, false);
  assert.equal(workflow.deserializeGraph(workflow.serializeGraph({ nodes: [updated] })).nodes[0].data.offHours, false);
});

test('indicator selector keeps gold-silver and stock groups in their own product family', () => {
  const render = component('WorkflowSimpleChainPanel', 'zh');
  const t = (key, vars) => translate(key, vars, 'zh');
  const control = (tree, key) => elements(tree).find((element) => element.props['aria-label'] === t(key));
  const groupsOf = (tree) => React.Children.toArray(control(tree, 'flow.indicator.group').props.children).map((option) => option.props.children);
  let node = { id: 'i', type: 'indicator', data: { field: 'last', op: 'gte', value: 1300 } };
  const graph = {
    nodes: [
      { id: 'p', type: 'product', data: { symbol: '518880' } },
      node,
    ],
    edges: [{ source: 'p', target: 'i' }],
  };
  const props = () => ({ node, graph, t, language: 'zh', onChange: (next) => { node = next; graph.nodes[1] = next; } });
  let tree = render(props());
  const stockGroups = groupsOf(tree);
  assert.ok(stockGroups.includes('价格'));
  assert.ok(!stockGroups.includes('金银'));
  node = { id: 'i', type: 'indicator', data: { field: 'xau_usd', op: 'gte', value: 4340 } };
  graph.nodes[1] = node;
  graph.nodes[0] = { id: 'p', type: 'product', data: { symbol: 'XAUUSD' } };
  tree = render(props());
  assert.deepEqual(groupsOf(tree), ['金银']);
  const markup = html(tree);
  assert.match(markup, /伦敦金现价/);
  assert.match(markup, /实时金银比/);
});

test('three-node indicator controls switch groups, numeric ranges and bilingual enums', () => {
  for (const language of ['zh', 'en']) {
    const render = component('WorkflowSimpleChainPanel', language);
    const t = (key, vars) => translate(key, vars, language);
    let node = { ...workflow.createNode('indicator'), data: { field: 'last', op: 'gte', value: 1300 } };
    const props = () => ({ node, t, language, onChange: (next) => { node = next; } });
    const control = (tree, key) => elements(tree).find((element) => element.props['aria-label'] === t(key));
    let tree = render(props());
    assert.equal(control(tree, 'flow.indicator.value').props.type, 'number');
    control(tree, 'flow.indicator.condition').props.onChange({ target: { value: 'between' } });
    tree = render(props());
    control(tree, 'flow.indicator.lower').props.onChange({ target: { value: '1200' } });
    tree = render(props());
    control(tree, 'flow.indicator.upper').props.onChange({ target: { value: '1400' } });
    assert.equal(node.data.value2, 1400);
    tree = render(props());
    control(tree, 'flow.indicator.group').props.onChange({ target: { value: 'average' } });
    tree = render(props());
    control(tree, 'flow.indicator.label').props.onChange({ target: { value: 'ma_align' } });
    tree = render(props());
    assert.equal(node.data.op, 'eq');
    assert.equal(node.data.value2, undefined);
    assert.equal(control(tree, 'flow.indicator.value').type, 'select');
    assert.equal(React.Children.toArray(control(tree, 'flow.indicator.condition').props.children).length, 2);
    const markup = html(tree);
    assert.doesNotMatch(markup, /flow\.|脚本|字段路径|运算符|消息模板/);
  }
});

test('three-node trigger controls preserve seconds when changing units and support zero limits', () => {
  const render = component('WorkflowSimpleChainPanel');
  let node = workflow.createNode('trigger');
  const t = (key, vars) => translate(key, vars, 'zh');
  const props = () => ({ node, t, language: 'zh', onChange: (next) => { node = next; } });
  const control = (tree, key) => elements(tree).find((element) => element.props['aria-label'] === t(key));
  let tree = render(props());
  control(tree, 'flow.trigger.unit').props.onChange({ target: { value: '60' } });
  tree = render(props());
  assert.equal(control(tree, 'flow.trigger.interval').props.value, 1);
  control(tree, 'flow.trigger.interval').props.onChange({ target: { value: '2' } });
  assert.equal(node.data.intervalSec, 120);
  tree = render(props());
  control(tree, 'flow.trigger.dailyLimit').props.onChange({ target: { value: '0' } });
  tree = render(props());
  control(tree, 'flow.trigger.offHours').props.onChange({ target: { checked: true } });
  assert.equal(node.data.dailyLimit, 0);
  assert.equal(node.data.offHours, true);
  assert.equal(elements(tree).find((element) => element.type === 'details').props.open, undefined);
});

test('product delegates to the existing security search and saves only symbol', () => {
  const render = component('WorkflowSimpleChainPanel');
  let node = workflow.createNode('product');
  const t = (key, vars) => translate(key, vars, 'en');
  const tree = render({ node, t, language: 'en', SecurityPicker: 'SecurityPicker', onChange: (next) => { node = next; } });
  const picker = byType(tree, 'SecurityPicker');
  assert.equal(picker.props.placeholder, t('flow.product.placeholder'));
  picker.props.onChange('00700.HK');
  assert.deepEqual(JSON.parse(JSON.stringify(node.data)), { symbol: '00700.HK' });
});

function promptDraftFixture(text = '') {
  const types = ['product', 'indicator', 'trigger', 'prompt'];
  const nodes = types.map((type) => ({ id: type, type, data: {} }));
  nodes[0].data = { symbol: '600519.SH' };
  nodes[1].data = { field: 'last', op: 'between', value: 1200, value2: 1400 };
  nodes[2].data = { intervalSec: 60, dailyLimit: 3, offHours: false };
  nodes[3].data = { text };
  return { nodes, edges: nodes.slice(1).map((node, i) => ({ source: nodes[i].id, target: node.id })) };
}
const draftButton = (tree) => find(tree, (element) => element.type === 'button' && Object.hasOwn(element.props, 'aria-busy'));

test('prompt AI button traverses upstream context, shows loading, suppresses double click and fills textarea', async () => {
  const graph = promptDraftFixture();
  let resolve;
  const calls = [];
  const render = component('WorkflowNodeInspector', 'zh', {
    '../lib/workflowPromptDraft.js': { ...workflowPromptDraft, requestPromptDraft: (payload) => {
      calls.push(payload);
      return new Promise((done) => { resolve = done; });
    } },
  });
  const props = { node: graph.nodes[3], graph, scripts: [], onChange: (node) => { props.node = node; } };
  const button = draftButton(render(props));
  assert.equal(button.props.disabled, false);
  const pending = button.props.onClick();
  await button.props.onClick();
  assert.equal(calls.length, 1);
  const loading = draftButton(render(props));
  assert.equal(loading.props.disabled, true);
  assert.equal(loading.props['aria-busy'], true);
  assert.equal(loading.props.children, translate('flow.prompt.generating'));
  assert.deepEqual(JSON.parse(JSON.stringify(calls[0])), {
    node_id: 'prompt', locale: 'zh',
    context: { upstream: [
      { type: 'trigger', ...graph.nodes[2].data },
      { type: 'indicator', ...graph.nodes[1].data },
      { type: 'product', ...graph.nodes[0].data },
    ] },
  });
  resolve({ draft: '汇报茅台的当前读数，未取得则标注未核实。' });
  await pending;
  const tree = render(props);
  assert.equal(byType(tree, 'textarea').props.value, '汇报茅台的当前读数，未取得则标注未核实。');
  assert.equal(draftButton(tree).props.disabled, false);
});

test('prompt AI overwrite can be cancelled or confirmed and replaces a hidden template', async () => {
  const graph = promptDraftFixture('原有正文');
  graph.nodes[3].data.template = '旧模板';
  let accepted = false;
  let requests = 0;
  const confirmations = [];
  const render = component('WorkflowNodeInspector', 'en', {
    '../lib/workflowPromptDraft.js': { ...workflowPromptDraft,
      confirmPromptOverwrite: (message) => { confirmations.push(message); return accepted; },
      requestPromptDraft: async (payload) => { requests += 1; assert.equal(payload.locale, 'en'); return { draft: 'Report verified readings only.' }; },
    },
  });
  const props = { node: graph.nodes[3], graph, scripts: [], onChange: (node) => { props.node = node; } };
  await draftButton(render(props)).props.onClick();
  assert.equal(requests, 0);
  assert.equal(props.node.data.text, '原有正文');
  accepted = true;
  await draftButton(render(props)).props.onClick();
  assert.equal(requests, 1);
  assert.equal(props.node.data.text, 'Report verified readings only.');
  assert.equal(props.node.data.template, undefined);
  assert.deepEqual(confirmations, Array(2).fill(translate('flow.prompt.overwriteConfirm', {}, 'en')));
});

test('prompt AI errors and empty responses preserve text and allow retry', async () => {
  for (const fail of [async () => { throw new Error('backend secret'); }, async () => ({ draft: '' })]) {
    const graph = promptDraftFixture('已有正文');
    const render = component('WorkflowNodeInspector', 'zh', {
      '../lib/workflowPromptDraft.js': { ...workflowPromptDraft, confirmPromptOverwrite: () => true, requestPromptDraft: fail },
    });
    const props = { node: graph.nodes[3], graph, scripts: [], onChange: () => assert.fail('must retain existing text') };
    await draftButton(render(props)).props.onClick();
    const tree = render(props);
    assert.equal(find(tree, (element) => element.props.role === 'alert').props.children, translate('flow.prompt.genFailed'));
    assert.equal(draftButton(tree).props.disabled, false);
    assert.equal(byType(tree, 'textarea').props.value, '已有正文');
  }
});

test('prompt AI button is enabled when only a data_script upstream is complete', () => {
  const graph = {
    nodes: [
      { id: 'script', type: 'data_script', data: { scriptKey: 'tech_snapshot' } },
      { id: 'prompt', type: 'prompt', data: { text: '' } },
    ],
    edges: [{ source: 'script', target: 'prompt' }],
  };
  const tree = component('WorkflowNodeInspector', 'zh')({ node: graph.nodes[1], graph, scripts: [] });
  assert.equal(draftButton(tree).props.disabled, false);
});

test('prompt AI button is disabled with a hint when upstream settings are absent or invalid', async () => {
  for (const change of [
    (graph) => { graph.edges = []; },
    (graph) => {
      graph.edges = [{ source: 'indicator', target: 'prompt' }];
      graph.nodes[1].data.value2 = 0;
    },
  ]) {
    const graph = promptDraftFixture();
    change(graph);
    const render = component('WorkflowNodeInspector', 'zh', {
      '../lib/workflowPromptDraft.js': { ...workflowPromptDraft, requestPromptDraft: () => assert.fail('no request') },
    });
    const tree = render({ node: graph.nodes[3], graph, scripts: [] });
    assert.equal(draftButton(tree).props.disabled, true);
    assert.ok(elements(tree).some((element) => element.props.children === translate('flow.prompt.noUpstream')));
    await draftButton(tree).props.onClick();
  }
});

test('prompt AI ignores late responses after text or upstream settings change', async () => {
  for (const change of [(props) => { props.node = { ...props.node, data: { text: '用户刚输入' } }; },
    (props) => { props.graph.nodes[0].data = { symbol: '000001.SZ' }; }]) {
    const graph = promptDraftFixture();
    let resolve;
    const render = component('WorkflowNodeInspector', 'zh', {
      '../lib/workflowPromptDraft.js': { ...workflowPromptDraft, requestPromptDraft: () => new Promise((done) => { resolve = done; }) },
    });
    const props = { node: graph.nodes[3], graph, scripts: [], onChange: () => assert.fail('late response must not overwrite') };
    const pending = draftButton(render(props)).props.onClick();
    change(props);
    render(props);
    resolve({ draft: '过期草稿' });
    await pending;
    const tree = render(props);
    assert.equal(find(tree, (element) => element.props.role === 'alert').props.children, translate('flow.prompt.contextChanged'));
    assert.equal(draftButton(tree).props.disabled, false);
  }
});

test('prompt context ignores disconnected and downstream nodes, collects all valid upstreams and terminates on cycles', () => {
  const products = (ctx) => (ctx?.upstream || []).filter((item) => item.type === 'product').map((item) => item.symbol);
  const graph = promptDraftFixture();
  graph.nodes.push({ id: 'other', type: 'product', data: { symbol: '000001.SZ' } });
  assert.deepEqual(products(workflowPromptDraft.promptDraftContext(graph, 'prompt')), ['600519.SH']);
  graph.edges.push({ source: 'prompt', target: 'other' });
  assert.deepEqual(products(workflowPromptDraft.promptDraftContext(graph, 'prompt')), ['600519.SH']);
  graph.edges.push({ source: 'other', target: 'prompt' });
  assert.equal(workflowPromptDraft.promptDraftContext(graph, 'prompt'), null);
  graph.edges = graph.edges.filter((edge) => edge.source !== 'prompt');
  assert.deepEqual(products(workflowPromptDraft.promptDraftContext(graph, 'prompt')).sort(), ['000001.SZ', '600519.SH']);
});

test('prompt context collects data_script and other data-emitting upstreams', () => {
  const graph = {
    nodes: [
      { id: 'script', type: 'data_script', data: { scriptKey: 'tech_snapshot', scriptLabel: '技术指标快照' } },
      { id: 'prompt', type: 'prompt', data: { text: '' } },
    ],
    edges: [{ source: 'script', target: 'prompt' }],
  };
  assert.deepEqual(workflowPromptDraft.promptDraftContext(graph, 'prompt'), {
    upstream: [{ type: 'data_script', scriptKey: 'tech_snapshot', label: '技术指标快照' }],
  });
  graph.nodes[0].data.scriptKey = '';
  assert.equal(workflowPromptDraft.promptDraftContext(graph, 'prompt'), null);
});

test('Harness prompt textarea uses a dedicated 400px min-height class', () => {
  const css = readFileSync(new URL('../styles/workflow-designer.css', import.meta.url), 'utf8');
  assert.match(css, /\.workflow-designer-prompt-text\s*\{[^}]*min-height:\s*400px;/);
  const tree = component('WorkflowNodeInspector', 'zh')({
    node: { id: 'prompt', type: 'prompt', data: { text: '' } },
    graph: { nodes: [{ id: 'prompt', type: 'prompt', data: { text: '' } }], edges: [] },
  });
  assert.equal(byType(tree, 'textarea').props.className, 'workflow-designer-prompt-text');
});
