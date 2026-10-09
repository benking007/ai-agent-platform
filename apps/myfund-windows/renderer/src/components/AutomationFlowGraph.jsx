import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Background, Controls, Handle, Position, ReactFlow, useNodesState } from '@xyflow/react';
import { useTranslation } from '../lib/i18n.js';
import { buildAutomationFlow, flowText } from '../lib/automationFlow.js';
import '@xyflow/react/dist/style.css';
import '../styles/workflow.css';

function WorkflowNode({ data, selected }) {
  const { t } = useTranslation();
  return (
    <div className={`workflow-node workflow-status-${data.status}${selected ? ' is-selected' : ''}`}>
      <Handle type="target" position={Position.Left} isConnectable={false} />
      <div className="workflow-node-heading">
        <span>{t(`automations.flowNode${data.kind}`)}</span>
        {data.round !== undefined && <span>{data.round === null
          ? t('automations.flowRoundUnknown') : t('automations.flowRound', { round: data.round })}</span>}
      </div>
      <strong title={data.name || data.summary}>{data.name || data.summary || t(`automations.flowNode${data.kind}`)}</strong>
      <span className="workflow-node-status"><i />{t(`automations.flowStatus${data.status}`)}</span>
      <Handle type="source" position={Position.Right} isConnectable={false} />
    </div>
  );
}

const nodeTypes = { workflow: WorkflowNode };
const fitOptions = { padding: 0.15, maxZoom: 1 };

export default function AutomationFlowGraph({ detail, onShowDetail }) {
  const { t, theme } = useTranslation();
  const graph = useMemo(() => buildAutomationFlow(detail), [detail]);
  const [nodes, setNodes, onNodesChange] = useNodesState(graph.nodes);
  const [selectedId, setSelectedId] = useState(null);
  const [instance, setInstance] = useState(null);
  const container = useRef(null);
  const selected = graph.nodes.find((node) => node.id === selectedId);
  const fit = useCallback(() => instance?.fitView(fitOptions), [instance]);

  useEffect(() => {
    setNodes(graph.nodes);
    setSelectedId(null);
  }, [graph, setNodes]);

  useEffect(() => {
    if (!instance || !container.current) return undefined;
    let frame;
    const resize = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(fit);
    };
    resize();
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(resize);
    observer?.observe(container.current);
    window.addEventListener('resize', resize);
    return () => {
      cancelAnimationFrame(frame);
      observer?.disconnect();
      window.removeEventListener('resize', resize);
    };
  }, [instance, graph, fit]);

  const ariaLabelConfig = {
    'node.a11yDescription.default': t('automations.flowKeyboardHint'),
    'node.a11yDescription.keyboardDisabled': t('automations.flowKeyboardHint'),
    'node.a11yDescription.ariaLiveMessage': ({ x, y }) => t('automations.flowMoved', { x, y }),
    'edge.a11yDescription.default': t('automations.flowEdgeHint'),
    'handle.ariaLabel': t('automations.flowHandle'),
    'controls.ariaLabel': t('automations.flowControls'),
    'controls.zoomIn.ariaLabel': t('automations.flowZoomIn'),
    'controls.zoomOut.ariaLabel': t('automations.flowZoomOut'),
    'controls.fitView.ariaLabel': t('automations.flowFit'),
  };

  if (!graph.nodes.length) return <div className="empty-state">{t('automations.flowEmpty')}</div>;

  return (
    <div className="workflow-view">
      <p className="workflow-hint">{t('automations.flowHint')}</p>
      <label className="workflow-node-picker">
        <span>{t('automations.flowSelectNode')}</span>
        <select value={selectedId || ''} onChange={(event) => {
          const id = event.target.value;
          setSelectedId(id || null);
          setNodes((current) => current.map((node) => ({ ...node, selected: node.id === id })));
          if (id) instance?.fitView({ nodes: [{ id }], padding: 0.4, maxZoom: 1 });
          else fit();
        }}>
          <option value="">{t('automations.flowFit')}</option>
          {graph.nodes.map((node) => <option key={node.id} value={node.id}>
            {[
              t(`automations.flowNode${node.data.kind}`),
              node.data.round === undefined ? '' : node.data.round === null
                ? t('automations.flowRoundUnknown') : t('automations.flowRound', { round: node.data.round }),
              node.data.name || node.data.summary,
            ].filter(Boolean).join(' · ')}
          </option>)}
        </select>
      </label>
      <div className="workflow-canvas" ref={container} aria-label={t('automations.flowTab')}>
        <ReactFlow
          nodes={nodes}
          edges={graph.edges}
          nodeTypes={nodeTypes}
          onNodesChange={(changes) => onNodesChange(changes.filter((change) => ['position', 'dimensions', 'select'].includes(change.type)))}
          onInit={setInstance}
          onNodeClick={(_, node) => setSelectedId(node.id)}
          onNodeDragStart={(_, node) => setSelectedId(node.id)}
          nodesDraggable
          nodesConnectable={false}
          edgesReconnectable={false}
          edgesFocusable={false}
          deleteKeyCode={null}
          connectionDragThreshold={Infinity}
          minZoom={0.05}
          maxZoom={2}
          fitView
          fitViewOptions={fitOptions}
          colorMode={theme}
          ariaLabelConfig={ariaLabelConfig}
        >
          <Background gap={20} size={1} />
          <Controls showInteractive={false} />
        </ReactFlow>
      </div>
      <aside className="workflow-inspector" aria-live="polite">
        {selected ? <>
          <div className="workflow-inspector-heading">
            <strong>{t(`automations.flowNode${selected.data.kind}`)}{selected.data.name ? ` · ${selected.data.name}` : ''}</strong>
            {onShowDetail && <button type="button" className="btn-ghost" onClick={() => onShowDetail(selected.data.section)}>
              {t('automations.flowShowDetail')}
            </button>}
          </div>
          <pre>{flowText(selected.data.payload) || t('common.noData')}</pre>
        </> : <p>{t('automations.flowSelectHint')}</p>}
      </aside>
    </div>
  );
}
