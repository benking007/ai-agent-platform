import { useTranslation } from '../lib/i18n.js';
import { canAddNode, nodeLabelKey, PALETTE_NODE_TYPES, WORKFLOW_DRAG_TYPE } from '../lib/workflowGraph.js';
import '../styles/workflow-designer.css';

export const NODE_ICONS = {
  product: '◈', indicator: '≷', trigger: '◷',
  prompt: '✎', data_api: '↔', data_factor: 'ƒ', data_script: '⌘',
  gate: '⌥', watch: '◎', branch: '⑂', output: '▤', notify: '♧',
};

export const HINT_KEYS = {
  product: 'flow.product.hint',
  indicator: 'flow.indicator.hint',
  trigger: 'flow.trigger.hint',
  prompt: 'workflowNode.hintPrompt',
  data_api: 'workflowNode.hintDataApi',
  data_factor: 'workflowNode.hintDataFactor',
  data_script: 'workflowNode.hintDataScript',
  gate: 'workflowNode.hintGate',
  watch: 'workflowNode.hintWatch',
  branch: 'workflowNode.hintBranch',
  output: 'workflowNode.hintOutput',
  notify: 'workflowNode.hintNotify',
};

export const PALETTE_GROUPS = [
  { id: 'monitor', titleKey: 'autoEditor.groupMonitor', types: ['product', 'indicator', 'trigger'] },
  { id: 'data', titleKey: 'autoEditor.groupData', types: ['data_api', 'data_factor'] },
  { id: 'computeWatch', titleKey: 'autoEditor.groupComputeWatch', types: ['data_script', 'gate', 'watch'] },
  { id: 'ai', titleKey: 'autoEditor.groupAI', types: ['prompt', 'branch'] },
  { id: 'output', titleKey: 'autoEditor.groupOutput', types: ['output', 'notify'] },
];

function paletteTypesOf(group) {
  return group.types.filter((type) => PALETTE_NODE_TYPES.includes(type));
}

export default function WorkflowPalette({ graph, onAdd }) {
  const { t } = useTranslation();
  return (
    <details className="workflow-designer-palette" open>
      <summary>{t('autoEditor.paletteTitle')}</summary>
      <p>{t('autoEditor.paletteHint')}</p>
      {PALETTE_GROUPS.map((group) => {
        const types = paletteTypesOf(group);
        if (!types.length) return null;
        return (
          <section key={group.id} className="workflow-designer-palette-group" data-palette-group={group.id}>
            <h4 className="workflow-designer-palette-group-title">{t(group.titleKey)}</h4>
            <div className="workflow-designer-palette-list">
              {types.map((type) => {
                const disabled = !canAddNode(graph, type);
                return <button key={type} type="button" draggable={!disabled} disabled={disabled} data-node-type={type}
                  title={disabled ? t('workflowNode.singletonHint') : undefined}
                  onClick={() => { if (!disabled) onAdd?.(type); }}
                  onDragStart={(event) => {
                    if (disabled) { event.preventDefault(); return; }
                    event.dataTransfer.setData(WORKFLOW_DRAG_TYPE, type);
                    event.dataTransfer.setData('text/plain', type);
                    event.dataTransfer.effectAllowed = 'copy';
                  }}>
                  <span className="workflow-designer-icon" aria-hidden="true">{NODE_ICONS[type]}</span>
                  <span><strong>{t(nodeLabelKey(type))}</strong><small>{t(HINT_KEYS[type])}</small></span>
                </button>;
              })}
            </div>
          </section>
        );
      })}
    </details>
  );
}
