import { reconcileProductIndicators } from '../lib/workflowSimpleChain.js';
import { useEffect, useMemo, useRef, useState } from 'react';
import { Background, Controls, Handle, Position, ReactFlow } from '@xyflow/react';
import { useTranslation } from '../lib/i18n.js';
import { readWorkflowCanvasHost } from '../lib/workflowCanvasHost.js';
import { canAddNode, canConnect, createNode, deserializeGraph, nodeLabelKey, nodePorts, nodeSummary, NODE_HEIGHT, NODE_TYPES, NODE_WIDTH, validateGraph, WORKFLOW_DRAG_TYPE } from '../lib/workflowGraph.js';
import { applyTestFieldToGateData, collectGateFieldOptions, describeCondition, fetchScriptLibrary, isSentinelNodeType } from '../lib/workflowScheduler.js';
import { nodeReadiness, readinessSummary } from '../lib/workflowReadiness.js';
import WorkflowPalette, { NODE_ICONS } from './WorkflowPalette.jsx';
import WorkflowNodeInspector from './WorkflowNodeInspector.jsx';
import '@xyflow/react/dist/style.css';
import '../styles/workflow-designer.css';

function PlayIcon() {
  return <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 2.4v11.2L13.6 8z" fill="currentColor" /></svg>;
}

function StopIcon() {
  return <svg viewBox="0 0 16 16" aria-hidden="true"><rect x="3.2" y="3.2" width="9.6" height="9.6" rx="1.2" fill="currentColor" /></svg>;
}

function PencilIcon() {
  return <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M11.6 2.3a1.1 1.1 0 0 1 1.6 1.6l-8.1 8.1L3 13l1-2.1 7.6-8.6z" fill="currentColor" /></svg>;
}

function DocIcon() {
  return <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4.2 2.2h5.2L12 4.8v9H4.2V2.2zm5.1.3v2.6H11.8" fill="none" stroke="currentColor" strokeWidth="1.3" /></svg>;
}

function DesignerNode({ data, type, selected }) {
  const { t, language } = useTranslation();
  const host = readWorkflowCanvasHost();
  const label = t(nodeLabelKey(type));
  const legacySummary = nodeSummary(type, data, t, language);
  const condition = type === 'watch' && data.conditionFields?.length
    ? describeCondition(data, data.conditionFields, t, language) : '';
  const summary = condition || legacySummary;
  const summaryTitle = condition ? `${condition} · ${legacySummary}` : summary;
  const readiness = data.readiness || { ready: false, reasons: ['isolated'] };
  const reasonTitle = readiness.ready
    ? t('workflowRun.ready')
    : (readiness.reasons || []).map((code) => t(code.startsWith('flow.') ? code : `workflowRun.${code}`)).join('；');
  const renderPorts = (direction, types) => types.map((port, index) => {
    const portLabel = t(`autoEditor.port${port[0].toUpperCase()}${port.slice(1)}`);
    const title = `${t(direction === 'target' ? 'autoEditor.portInput' : 'autoEditor.portOutput')}: ${portLabel}`;
    return <Handle key={`${direction}-${port}`} id={port} type={direction}
      position={direction === 'target' ? Position.Left : Position.Right}
      className={`workflow-port workflow-port-${port}`} style={{ top: `${(index + 1) * 100 / (types.length + 1)}%` }}
      data-port-type={port} title={title} aria-label={`${label} ${title}`}>
      <span className="workflow-port-label">{portLabel}</span>
    </Handle>;
  });
  return <div className={`workflow-designer-node${selected ? ' is-selected' : ''}${host.running ? ' is-running' : ''}${isSentinelNodeType(type) || type === 'branch' ? ' is-sentinel' : ''}`}>
    <div className="workflow-node-chrome">
      <button type="button" className="workflow-node-edit nodrag nopan" title={t('workflowRun.editNode')}
        aria-label={t('workflowRun.editNode')}
        onClick={(event) => { event.stopPropagation(); data.onEdit?.(); }}>
        <PencilIcon />
      </button>
      <span className={`workflow-node-lamp ${readiness.ready ? 'is-green' : 'is-red'}`} title={reasonTitle} />
    </div>
    {renderPorts('target', nodePorts(type).inputs)}
    {data.legacyInputs?.map((id) => <Handle key={id} id={id} type="target" position={Position.Left} isConnectable={false} className="workflow-port-legacy" />)}
    <strong><span aria-hidden="true">{NODE_ICONS[type]}</span> {label}</strong>
    <span className={`workflow-node-summary${condition ? ' workflow-node-summary-condition' : ''}`} title={summaryTitle}>
      {summary}
      {condition && <small className="workflow-node-summary-meta"> · {legacySummary}</small>}
    </span>
    {type === 'output' && <button type="button"
      className={`workflow-node-artifact nodrag nopan${host.hasArtifact ? '' : ' is-disabled'}`}
      disabled={!host.hasArtifact}
      title={host.hasArtifact ? t('workflowRun.artifactPreview') : t('workflowRun.noArtifact')}
      aria-label={host.hasArtifact ? t('workflowRun.artifactPreview') : t('workflowRun.noArtifact')}
      onClick={(event) => { event.stopPropagation(); if (host.hasArtifact) host.onPreviewArtifact?.(); }}>
      <DocIcon />
    </button>}
    {renderPorts('source', nodePorts(type).outputs)}
    {data.legacyOutputs?.map((id) => <Handle key={id} id={id} type="source" position={Position.Right} isConnectable={false} className="workflow-port-legacy" />)}
  </div>;
}

const nodeTypes = Object.fromEntries(NODE_TYPES.map((type) => [type, DesignerNode]));
const fitOptions = { padding: 0.2, maxZoom: 1 };

/** Controlled graph editor: only user graph edits emit onChange; no mount/layout emissions. */
export function WorkflowDesigner({ value, onChange }) {
  const { t, theme } = useTranslation();
  const graph = useMemo(() => deserializeGraph(value), [value]);
  const initialFit = useRef(graph.nodes.length > 0);
  const [selectedId, setSelectedId] = useState(null);
  const [selectedEdgeId, setSelectedEdgeId] = useState(null);
  // React Flow resets handleBounds whenever a controlled node loses `measured`.
  // Serialization intentionally strips UI metadata, so keep measurements outside
  // the persisted graph and restore them on every render (including drag ticks).
  const [nodeMeasurements, setNodeMeasurements] = useState(() => new Map());
  const [instance, setInstance] = useState(null);
  const [linkRejected, setLinkRejected] = useState(false);
  const reconnectingEdge = useRef(null);
  const connectionAccepted = useRef(false);
  const [scriptLibrary, setScriptLibrary] = useState([]);
  useEffect(() => {
    let cancelled = false;
    fetchScriptLibrary().then(({ scripts, unavailable }) => {
      if (!cancelled) setScriptLibrary(unavailable ? [] : scripts);
    });
    return () => { cancelled = true; };
  }, []);
  const canvas = useRef(null);
  const selected = graph.nodes.find(({ id }) => id === selectedId);
  const validation = useMemo(() => validateGraph(graph), [graph]);
  const summary = useMemo(() => readinessSummary(graph), [graph]);
  const host = readWorkflowCanvasHost();
  const [editingId, setEditingId] = useState(null);
  useEffect(() => {
    if (!editingId) return undefined;
    const closeOnEscape = event => { if (event.key === 'Escape') setEditingId(null); };
    document.addEventListener('keydown', closeOnEscape);
    return () => document.removeEventListener('keydown', closeOnEscape);
  }, [editingId]);
  const editing = graph.nodes.find(({ id }) => id === editingId);
  const emit = (next) => { setLinkRejected(false); onChange?.(deserializeGraph(next)); };
  const connectionEnded = (event, state) => {
    // Click-to-connect may report an outdated drag state after onConnect succeeds.
    if (connectionAccepted.current) { connectionAccepted.current = false; return; }
    // React Flow does not invoke onConnect when its validity check rejects a drop.
    const element = event.target instanceof Element ? event.target : null;
    if (!state.isValid && (state.toNode || element?.closest('.react-flow__node'))) setLinkRejected(true);
  };
  const addNode = (type, position) => {
    if (!canAddNode(graph, type)) return;
    const bounds = canvas.current?.getBoundingClientRect();
    const center = bounds && instance?.screenToFlowPosition({ x: bounds.left + bounds.width / 2, y: bounds.top + bounds.height / 2 });
    const node = createNode(type, position || (center && { x: center.x - NODE_WIDTH / 2, y: center.y - NODE_HEIGHT / 2 }));
    emit({ ...graph, nodes: [...graph.nodes, node] });
    setSelectedId(node.id);
    setSelectedEdgeId(null);
  };
  const remove = (nodeIds, edgeIds = []) => {
    emit({ ...graph, nodes: graph.nodes.filter((n) => !nodeIds.includes(n.id)),
      edges: graph.edges.filter((e) => !edgeIds.includes(e.id) && !nodeIds.includes(e.source) && !nodeIds.includes(e.target)) });
    if (nodeIds.includes(selectedId)) setSelectedId(null);
    if (edgeIds.includes(selectedEdgeId)) setSelectedEdgeId(null);
    if (nodeIds.includes(editingId)) setEditingId(null);
    if (nodeIds.length) setNodeMeasurements(previous => new Map(
      [...previous].filter(([id]) => !nodeIds.includes(id))));
  };
  const patchNode = (node) => emit(reconcileProductIndicators({ ...graph, nodes: graph.nodes.map((n) => n.id === node.id ? node : n) }));
  const duplicateNode = (id) => {
    const original = graph.nodes.find((n) => n.id === id);
    if (!original || !canAddNode(graph, original.type)) return;
    const node = createNode(original.type, { x: original.position.x + 32, y: original.position.y + 32 });
    emit(reconcileProductIndicators({ ...graph, nodes: [...graph.nodes, { ...node, data: original.data }] }));
    setSelectedId(node.id);
    if (editingId === id) setEditingId(node.id);
  };
  const inspector = {
    onChange: patchNode,
    canDuplicate: selected ? canAddNode(graph, selected.type) : false,
    onDelete: (id) => remove([id]),
    onDuplicate: duplicateNode,
  };
  host.applyGateField = (field) => {
    const target = editing || selected;
    if (!target || (target.type !== 'gate' && target.type !== 'watch')) return false;
    patchNode({ ...target, data: applyTestFieldToGateData(target.data, field) });
    return true;
  };
  const issues = [...validation.errors, ...validation.warnings];
  const runLabel = host.running ? t('workflowRun.stop') : t('workflowRun.run');
  return <div className="workflow-designer">
    <div className="workflow-designer-main">
      <div className="workflow-designer-canvas" ref={canvas}
        onDragOver={(event) => { event.preventDefault(); event.dataTransfer.dropEffect = 'copy'; }}
        onDrop={(event) => {
          event.preventDefault();
          if (!instance) return;
          const type = event.dataTransfer.getData(WORKFLOW_DRAG_TYPE) || event.dataTransfer.getData('text/plain');
          addNode(type, instance.screenToFlowPosition({ x: event.clientX, y: event.clientY }));
        }}>
        <ReactFlow nodes={graph.nodes.map((node) => ({ ...node, width: NODE_WIDTH, height: NODE_HEIGHT,
          measured: nodeMeasurements.get(node.id), selected: node.id === selectedId,
          data: { ...node.data,
            ...(node.type === 'watch' ? {
              conditionFields: collectGateFieldOptions({ node, graph, scripts: scriptLibrary, scriptFields: host.scriptFields }),
            } : {}),
            legacyInputs: [...new Set(graph.edges.filter((edge) => edge.target === node.id && !nodePorts(node.type).inputs.includes(edge.targetHandle)).map((edge) => edge.targetHandle))],
            legacyOutputs: [...new Set(graph.edges.filter((edge) => edge.source === node.id && !nodePorts(node.type).outputs.includes(edge.sourceHandle)).map((edge) => edge.sourceHandle))],
            readiness: summary.nodes[node.id] || nodeReadiness(graph, node),
            onEdit: () => { setSelectedId(node.id); setSelectedEdgeId(null); setEditingId(node.id); },
          },
        }))}
          edges={graph.edges.map((edge) => ({ ...edge, type: 'smoothstep', selected: edge.id === selectedEdgeId, animated: Boolean(host.running) }))}
          nodeTypes={nodeTypes} onInit={setInstance} colorMode={theme}
          onNodesChange={(changes) => {
            const dimensions = changes.filter(change => change.type === 'dimensions' && change.dimensions);
            if (dimensions.length) setNodeMeasurements(previous => {
              const next = new Map(previous);
              let changed = false;
              for (const { id, dimensions: size } of dimensions) {
                if (!graph.nodes.some(node => node.id === id)) continue;
                if (previous.get(id)?.width === size.width && previous.get(id)?.height === size.height) continue;
                next.set(id, { width: size.width, height: size.height });
                changed = true;
              }
              return changed ? next : previous;
            });
            const positions = new Map(changes.filter((c) => c.type === 'position' && c.position).map((c) => [c.id, c.position]));
            if (positions.size) emit({ ...graph, nodes: graph.nodes.map((node) => positions.has(node.id) ? { ...node, position: positions.get(node.id) } : node) });
            const selection = changes.find((c) => c.type === 'select' && c.selected);
            if (selection) { setSelectedId(selection.id); setSelectedEdgeId(null); }
          }}
          onEdgesChange={(changes) => {
            const selection = changes.find((c) => c.type === 'select' && c.selected);
            if (selection) { setSelectedEdgeId(selection.id); setSelectedId(null); }
          }}
          onNodeClick={(_, node) => { setSelectedId(node.id); setSelectedEdgeId(null); }}
          onEdgeClick={(_, edge) => { setSelectedEdgeId(edge.id); setSelectedId(null); }}
          onPaneClick={() => { setSelectedId(null); setSelectedEdgeId(null); }}
          isValidConnection={(connection) => canConnect({ ...graph, edges: graph.edges.filter(edge => edge.id !== reconnectingEdge.current) }, connection)}
          onReconnectStart={(_, edge) => { reconnectingEdge.current = edge.id; setLinkRejected(false); }}
          onReconnect={(edge, connection) => {
            const remaining = { ...graph, edges: graph.edges.filter(item => item.id !== edge.id) };
            if (!canConnect(remaining, connection)) { setLinkRejected(true); return; }
            emit(reconcileProductIndicators({ ...graph, edges: graph.edges.map(item => item.id === edge.id ? { ...item, ...connection } : item) }));
          }}
          onReconnectEnd={() => { reconnectingEdge.current = null; }}
          edgesReconnectable reconnectRadius={24} connectionRadius={30}
          panOnDrag={[0, 1, 2]} zoomOnScroll zoomOnPinch zoomOnDoubleClick={false}
          panOnScroll={false} autoPanOnNodeDrag autoPanOnConnect
          onConnectStart={() => { connectionAccepted.current = false; setLinkRejected(false); }}
          onClickConnectStart={() => { connectionAccepted.current = false; setLinkRejected(false); }}
          onConnectEnd={connectionEnded} onClickConnectEnd={connectionEnded}
          onConnect={(connection) => {
            if (!canConnect(graph, connection)) { setLinkRejected(true); return; }
            connectionAccepted.current = true;
            emit(reconcileProductIndicators({ ...graph, edges: [...graph.edges, { id: `edge-${createNode('prompt').id}`, ...connection }] }));
          }}
          onDelete={({ nodes, edges }) => remove(nodes.map((n) => n.id), edges.map((e) => e.id))}
          deleteKeyCode={['Backspace', 'Delete']} multiSelectionKeyCode={null} selectionOnDrag={false}
          minZoom={0.15} maxZoom={2} fitView={initialFit.current} fitViewOptions={fitOptions}
          ariaLabelConfig={{
            'controls.ariaLabel': t('automations.flowControls'),
            'controls.zoomIn.ariaLabel': t('automations.flowZoomIn'),
            'controls.zoomOut.ariaLabel': t('automations.flowZoomOut'),
            'controls.fitView.ariaLabel': t('automations.flowFit'),
          }}>
          <Background gap={20} size={1} />
          <Controls showInteractive={false} fitViewOptions={fitOptions} />
        </ReactFlow>
        {!graph.nodes.length && <div className="workflow-designer-empty">{t('autoEditor.canvasEmpty')}</div>}
        <div className="workflow-designer-run-bar">
          <button type="button" className={`workflow-designer-run-btn${host.running ? ' is-stop' : ''}`}
            disabled={Boolean(host.pending)}
            aria-busy={Boolean(host.pending)}
            aria-label={runLabel}
            title={runLabel}
            onClick={() => { if (host.pending) return; if (host.running) host.onCancel?.(); else host.onRun?.(); }}>
            {host.running ? <StopIcon /> : <PlayIcon />}
            <span>{runLabel}</span>
          </button>
        </div>
        {selectedEdgeId && graph.edges.some((e) => e.id === selectedEdgeId) && <button type="button" className="workflow-designer-delete-edge"
          onClick={() => remove([], [selectedEdgeId])}>{t('common.delete')}</button>}
      </div>
      {linkRejected && <p className="workflow-designer-error" role="alert">{t('autoEditor.linkInvalid')}</p>}
      {issues.length > 0 && <ul className="workflow-designer-issues" aria-live="polite">
        {issues.map((issue) => <li key={`${issue.code}-${issue.edgeId || issue.nodeId || ''}`} role={issue.code === 'port_incompatible' || issue.code === 'edge_not_allowed' ? 'alert' : undefined}>
          {issue.nodeId && <strong>{t(nodeLabelKey(graph.nodes.find((n) => n.id === issue.nodeId)?.type))}: </strong>}
          {issue.code === 'prompt_empty' ? `${t('autoEditor.fieldText')}: ${t('common.noData')}` : t(issue.messageKey)}
        </li>)}
      </ul>}
    </div>
    <aside className="workflow-designer-sidebar">
      <WorkflowPalette graph={graph} onAdd={addNode} />
      {!editing && <WorkflowNodeInspector node={selected} onChange={inspector.onChange}
        canDuplicate={inspector.canDuplicate}
        onDelete={inspector.onDelete} onDuplicate={inspector.onDuplicate}
        graph={graph} scriptFields={host.scriptFields} />}
    </aside>
    {editing && <div className="workflow-node-edit-overlay" role="presentation" onClick={() => setEditingId(null)}>
      <div className="workflow-node-edit-modal" role="dialog" aria-modal="true" aria-label={t('workflowRun.editNode')}
        onClick={(event) => event.stopPropagation()}
        onKeyDown={(event) => { if (event.key === 'Escape' && !event.defaultPrevented) { event.preventDefault(); event.stopPropagation(); setEditingId(null); } }}>
        <button type="button" className="wl-close-circle" aria-label={t('common.close')} onClick={() => setEditingId(null)}>×</button>
        <WorkflowNodeInspector node={editing} onChange={inspector.onChange}
          canDuplicate={canAddNode(graph, editing.type)}
          onDelete={(id) => { inspector.onDelete(id); setEditingId(null); }}
          onDuplicate={inspector.onDuplicate}
          graph={graph} scriptFields={host.scriptFields} />
      </div>
    </div>}
  </div>;
}

export default WorkflowDesigner;
