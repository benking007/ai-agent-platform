import dagre from '@dagrejs/dagre';

const isRecord = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);
const record = (value) => isRecord(value) ? value : {};
const records = (value) => Array.isArray(value) ? value.filter(isRecord) : [];
const scalar = (value) => ['string', 'number'].includes(typeof value) ? String(value) : '';
const nonempty = (value) => isRecord(value) && Object.keys(value).length > 0;

export function flowText(value) {
  if (value == null) return '';
  if (typeof value === 'string') return value;
  try { return JSON.stringify(value, null, 2) || ''; } catch { return ''; }
}

export function flowStatus(value) {
  const status = scalar(value).toLowerCase();
  if (['success', 'completed', 'complete', 'done', 'accepted'].includes(status)) return 'success';
  if (['running', 'executing', 'checking', 'started', 'in_progress'].includes(status)) return 'running';
  if (['failed', 'failure', 'error', 'timeout', 'timed_out', 'cancelled', 'canceled', 'invalid'].includes(status)) return 'failed';
  if (['pending', 'queued', 'waiting', 'scheduled'].includes(status)) return 'pending';
  if (['partial', 'partial_success', 'warning', 'emergency', 'silent', 'skipped'].includes(status)) return 'warning';
  return 'unknown';
}

function roundOf(value) {
  const text = scalar(value).trim();
  const number = Number(text);
  return text && Number.isSafeInteger(number) && number > 0 ? number : null;
}

// These edges describe observed round order and file associations, not a persisted DAG.
export function buildAutomationFlow(detail) {
  const data = record(detail);
  const run = record(data.run);
  const input = record(record(data.orchestrator).input);
  const plan = record(input.plan);
  const children = records(data.children);
  const report = record(data.report);
  const nodes = [];
  const edges = [];
  const addNode = (id, kind, payload, options = {}) => {
    nodes.push({
      id, type: 'workflow', position: { x: 0, y: 0 },
      width: 224, height: 116, connectable: false, deletable: false,
      data: { kind, payload, section: kind, status: 'unknown', ...options },
    });
    return id;
  };
  const link = (sources, target, association = false) => {
    for (const source of sources) {
      if (!source || source === target) continue;
      edges.push({ id: `${source}:${target}`, source, target, type: 'smoothstep',
        selectable: false, deletable: false, reconnectable: false,
        className: association ? 'workflow-edge-association' : undefined });
    }
  };
  const start = nonempty(run) || input.task_prompt
    ? addNode('run', 'Start', { ...run, task_prompt: input.task_prompt }, {
      section: 'input', name: scalar(run.task_name),
      status: flowStatus(run.outcome_status || run.status),
      summary: scalar(run.started_at || run.created_at),
    }) : null;
  let frontier = start ? [start] : [];
  const planExists = Boolean(input.plan_path || scalar(plan.planning_notes) || records(plan.tasks).length);
  if (planExists) {
    addNode('plan', 'Plan', plan, { section: 'input', summary: scalar(plan.planning_notes), status: 'recorded' });
    link(frontier, 'plan');
    frontier = ['plan'];
  }
  const rootFrontier = [...frontier];
  const gates = [];
  const seenGates = new Set();
  const addGate = (value, fallbackRound) => {
    if (!nonempty(value)) return;
    const round = roundOf(value.round) ?? fallbackRound ?? null;
    const path = scalar(value.path);
    const key = path ? `path:${path}` : round !== null ? `round:${round}` : flowText(value);
    if (seenGates.has(key)) return;
    // child.gate repeats the entire round gate; never draw it once per child.
    if (!path && round !== null && gates.some((gate) => gate.round === round)) return;
    seenGates.add(key);
    gates.push({ payload: value, round, path });
  };
  records(data.gates).forEach((gate) => addGate(gate));
  children.forEach((child) => addGate(child.gate, roundOf(child.round)));
  const rounds = new Map();
  const group = (round) => {
    if (!rounds.has(round)) rounds.set(round, { children: [], gates: [] });
    return rounds.get(round);
  };
  children.forEach((child, index) => group(roundOf(child.round)).children.push({ child, index }));
  gates.forEach((gate, index) => group(gate.round).gates.push({ ...gate, index }));
  const childSources = [];
  const gateSources = new Map();
  let unknownFrontier = [];
  for (const [round, items] of [...rounds].sort(([a], [b]) => (a ?? Infinity) - (b ?? Infinity))) {
    const before = round === null ? rootFrontier : frontier;
    const childIds = items.children.map(({ child, index }) => {
      const id = addNode(`child-${index}`, 'Child', child, {
        section: 'children', round, name: scalar(child.child_id),
        status: flowStatus(child.status || record(child.result).status),
        summary: scalar(record(child.assignment).objective) || scalar(record(child.result).summary),
      });
      link(before, id);
      childSources.push({ id, paths: Object.values(record(child.paths)).map(scalar).filter(Boolean) });
      return id;
    });
    const gateIds = items.gates.map(({ payload, index, path }) => {
      const id = addNode(`gate-${index}`, 'Gate', payload, {
        section: 'gates', round, summary: scalar(payload.recommended_action),
        status: payload.pass === true ? 'success' : payload.pass === false ? 'failed' : 'unknown',
      });
      link(childIds.length ? childIds : before, id);
      if (path) gateSources.set(path, id);
      return id;
    });
    const after = gateIds.length ? gateIds : childIds;
    if (round === null) unknownFrontier = after;
    else if (after.length) frontier = after;
  }
  const reportExists = report.exists === true || (report.exists == null && Boolean(scalar(report.excerpt)));
  if (reportExists) {
    addNode('report', 'Report', report, { section: 'report', name: scalar(report.path), status: 'recorded', summary: scalar(report.excerpt) });
    link([...new Set([...frontier, ...unknownFrontier])], 'report');
  }
  const seenFiles = new Set();
  records(data.artifacts).forEach((file, index) => {
    const path = scalar(file.path);
    if (!path || seenFiles.has(path) || (reportExists && path === scalar(report.path))) return;
    seenFiles.add(path);
    const id = addNode(`artifact-${index}`, 'Artifact', file, {
      section: 'artifacts', name: path, status: 'recorded', summary: scalar(file.source),
    });
    const childSource = childSources.find(({ paths }) => paths.some((candidate) => candidate === path));
    const source = childSource?.id || gateSources.get(path)
      || (planExists && path === scalar(input.plan_path) ? 'plan' : null)
      || (reportExists && path.startsWith('final/') ? 'report' : null)
      || start || (planExists ? 'plan' : null);
    link(source ? [source] : [], id, true);
  });
  if (!nodes.length) return { nodes, edges };
  const graph = new dagre.graphlib.Graph().setDefaultEdgeLabel(() => ({}));
  graph.setGraph({ rankdir: 'LR', ranksep: 70, nodesep: 28, marginx: 20, marginy: 20 });
  nodes.forEach((node) => graph.setNode(node.id, { width: node.width, height: node.height }));
  edges.forEach((edge) => graph.setEdge(edge.source, edge.target));
  dagre.layout(graph);
  nodes.forEach((node) => {
    const position = graph.node(node.id);
    node.position = { x: position.x - node.width / 2, y: position.y - node.height / 2 };
  });
  return { nodes, edges };
}
