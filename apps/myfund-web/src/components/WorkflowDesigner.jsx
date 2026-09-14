import { useMemo, useRef, useState } from 'react';
import { Background, Controls, Handle, Position, ReactFlow } from '@xyflow/react';
import { useTranslation } from '../lib/i18n.js';
import { createNode, deserializeGraph, NODE_HEIGHT, NODE_LABEL_KEYS, NODE_TYPES, NODE_WIDTH, validateGraph, WORKFLOW_DRAG_TYPE } from '../lib/workflowGraph.js';
import WorkflowPalette, { NODE_ICONS } from './WorkflowPalette.jsx';
import WorkflowNodeInspector from './WorkflowNodeInspector.jsx';
import '@xyflow/react/dist/style.css';
import '../styles/workflow-designer.css';

function DesignerNode({ data, type, selected }) {
  const { t } = useTranslation();
  const label = t(`autoEditor.${NODE_LABEL_KEYS[type]}`);
  return <div className={`workflow-designer-node${selected ? ' is-selected' : ''}`}>
    <Handle type="target" position={Position.Left} aria-label={`${label} ${t('autoEditor.canvasHint')}`} />
    <small><span aria-hidden="true">{NODE_ICONS[type]}</span> {label}</small>
    <strong>{data.title || label}</strong>
    <span>{data.text || data.endpoint || data.factorKey || data.format || data.channel || t('autoEditor.canvasHint')}</span>
    <Handle type="source" position={Position.Right} aria-label={`${label} ${t('autoEditor.canvasHint')}`} />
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
  const [instance, setInstance] = useState(null);
  const [cycleRejected, setCycleRejected] = useState(false);
  const canvas = useRef(null);
  const selected = graph.nodes.find(({ id }) => id === selectedId);
  const validation = useMemo(() => validateGraph(graph), [graph]);
  const emit = (next) => { setCycleRejected(false); onChange?.(deserializeGraph(next)); };
  const addNode = (type, position) => {
    if (!NODE_TYPES.includes(type)) return;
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
  };
  const issues = [...validation.errors, ...validation.warnings];
  return <div className="workflow-designer">
    <div className="workflow-designer-main">
      <p className="workflow-designer-hint">{t('autoEditor.canvasHint')}</p>
      <div className="workflow-designer-canvas" ref={canvas}
        onDragOver={(event) => { event.preventDefault(); event.dataTransfer.dropEffect = 'copy'; }}
        onDrop={(event) => {
          event.preventDefault();
          if (!instance) return;
          const type = event.dataTransfer.getData(WORKFLOW_DRAG_TYPE) || event.dataTransfer.getData('text/plain');
          addNode(type, instance.screenToFlowPosition({ x: event.clientX, y: event.clientY }));
        }}>
        <ReactFlow nodes={graph.nodes.map((node) => ({ ...node, width: NODE_WIDTH, height: NODE_HEIGHT, selected: node.id === selectedId }))}
          edges={graph.edges.map((edge) => ({ ...edge, type: 'smoothstep', selected: edge.id === selectedEdgeId }))}
          nodeTypes={nodeTypes} onInit={setInstance} colorMode={theme}
          onNodesChange={(changes) => {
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
          onConnect={({ source, target }) => {
            if (!source || !target || graph.edges.some((e) => e.source === source && e.target === target)) return;
            const next = { ...graph, edges: [...graph.edges, { id: `edge-${createNode('prompt').id}`, source, target }] };
            if (validateGraph(next).errors.some((e) => e.code === 'cycle')) { setCycleRejected(true); return; }
            emit(next);
          }}
          onDelete={({ nodes, edges }) => remove(nodes.map((n) => n.id), edges.map((e) => e.id))}
          deleteKeyCode={['Backspace', 'Delete']} multiSelectionKeyCode={null} selectionOnDrag={false}
          minZoom={0.15} maxZoom={2} fitView={initialFit.current} fitViewOptions={fitOptions}
          ariaLabelConfig={{
            'node.a11yDescription.default': t('autoEditor.canvasHint'),
            'edge.a11yDescription.default': t('autoEditor.canvasHint'),
            'controls.ariaLabel': t('automations.flowControls'),
            'controls.zoomIn.ariaLabel': t('automations.flowZoomIn'),
            'controls.zoomOut.ariaLabel': t('automations.flowZoomOut'),
            'controls.fitView.ariaLabel': t('automations.flowFit'),
          }}>
          <Background gap={20} size={1} />
          <Controls showInteractive={false} fitViewOptions={fitOptions} />
        </ReactFlow>
        {!graph.nodes.length && <div className="workflow-designer-empty">{t('autoEditor.canvasEmpty')}</div>}
        {selectedEdgeId && graph.edges.some((e) => e.id === selectedEdgeId) && <button type="button" className="workflow-designer-delete-edge"
          onClick={() => remove([], [selectedEdgeId])}>{t('common.delete')}</button>}
      </div>
      {cycleRejected && <p className="workflow-designer-error" role="alert">{t('autoEditor.warnCycle')}</p>}
      {issues.length > 0 && <ul className="workflow-designer-issues" aria-live="polite">
        {issues.map((issue) => <li key={`${issue.code}-${issue.nodeId || ''}`}>
          {issue.nodeId && <strong>{graph.nodes.find((n) => n.id === issue.nodeId)?.data.title || t(`autoEditor.${NODE_LABEL_KEYS[graph.nodes.find((n) => n.id === issue.nodeId)?.type]}`)}: </strong>}
          {issue.code === 'prompt_empty' ? `${t('autoEditor.fieldText')}: ${t('common.noData')}` : t(issue.messageKey)}
        </li>)}
      </ul>}
    </div>
    <aside className="workflow-designer-sidebar">
      <WorkflowPalette onAdd={addNode} />
      <WorkflowNodeInspector node={selected} onChange={(node) => emit({ ...graph, nodes: graph.nodes.map((n) => n.id === node.id ? node : n) })}
        onDelete={(id) => remove([id])} onDuplicate={(id) => {
          const original = graph.nodes.find((n) => n.id === id);
          if (!original) return;
          const node = createNode(original.type, { x: original.position.x + 32, y: original.position.y + 32 });
          emit({ ...graph, nodes: [...graph.nodes, { ...node, data: original.data }] });
          setSelectedId(node.id);
        }} />
    </aside>
  </div>;
}

export default WorkflowDesigner;
