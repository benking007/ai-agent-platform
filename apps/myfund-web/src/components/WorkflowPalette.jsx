import { useTranslation } from '../lib/i18n.js';
import { canAddNode, nodeLabelKey, PALETTE_NODE_TYPES, WORKFLOW_DRAG_TYPE } from '../lib/workflowGraph.js';
import '../styles/workflow-designer.css';

export const NODE_ICONS = {
  product: '◈', indicator: '≷', trigger: '◷',
  prompt: '✎', data_api: '↔', data_factor: 'ƒ', data_script: '⌘',
  gate: '⌥', watch: '◎', branch: '⑂', output: '▤', notify: '♧',
};
const HINT_KEYS = {
  product: 'flow.product.hint', indicator: 'flow.indicator.hint', trigger: 'flow.trigger.hint',
  prompt: 'autoEditor.fieldText',
  data_api: 'autoEditor.searchHint',
  data_factor: 'autoEditor.searchHint',
  data_script: 'workflowNode.hintDataScript',
  gate: 'workflowNode.hintGate',
  watch: 'workflowNode.hintWatch',
  branch: 'workflowNode.hintBranch',
  output: 'autoEditor.fieldFormat',
  notify: 'autoEditor.fieldChannel',
};

export default function WorkflowPalette({ graph, onAdd }) {
  const { t } = useTranslation();
  return (
    <details className="workflow-designer-palette" open>
      <summary>{t('autoEditor.paletteTitle')}</summary>
      <p>{t('autoEditor.paletteHint')}</p>
      <div className="workflow-designer-palette-list">
        {PALETTE_NODE_TYPES.map((type) => {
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
    </details>
  );
}
