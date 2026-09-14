import { useTranslation } from '../lib/i18n.js';
import { canAddNode, NODE_LABEL_KEYS, NODE_TYPES, WORKFLOW_DRAG_TYPE } from '../lib/workflowGraph.js';
import '../styles/workflow-designer.css';

export const NODE_ICONS = { prompt: '✎', data_api: '↔', data_factor: 'ƒ', output: '▤', notify: '♧' };
const hints = { prompt: 'fieldText', data_api: 'searchHint', data_factor: 'searchHint', output: 'fieldFormat', notify: 'fieldChannel' };

export default function WorkflowPalette({ graph, onAdd }) {
  const { t } = useTranslation();
  return (
    <details className="workflow-designer-palette" open>
      <summary>{t('autoEditor.paletteTitle')}</summary>
      <p>{t('autoEditor.paletteHint')}</p>
      <div className="workflow-designer-palette-list">
        {NODE_TYPES.map((type) => {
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
            <span><strong>{t(`autoEditor.${NODE_LABEL_KEYS[type]}`)}</strong><small>{t(`autoEditor.${hints[type]}`)}</small></span>
          </button>;
        })}
      </div>
    </details>
  );
}
