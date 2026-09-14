import { useId, useState } from 'react';
import { useTranslation } from '../lib/i18n.js';
import NotifyChannelSelect from './NotifyChannelSelect.jsx';
import KeywordPicker from './KeywordPicker.jsx';
import { DATA_INTERFACES } from '../data/dataInterfaces.js';
import { DATA_FACTORS } from '../data/dataFactors.js';
import { factorWindows } from '../lib/keywordSearch.js';
import { isScreenSpecFactor, screenFactorOps } from '../lib/workflowGraph.js';
import '../styles/workflow-designer.css';

function ParamsField({ value, onChange, label }) {
  const canonical = JSON.stringify(value || {}, null, 2);
  const [draft, setDraft] = useState(null);
  const displayed = draft?.base === canonical ? draft.text : canonical;
  const [invalid, setInvalid] = useState(false);
  return <label className="workflow-designer-field"><span>{label}</span>
    <textarea rows={5} value={displayed} aria-label={label} aria-invalid={invalid && draft?.base === canonical}
      onChange={(event) => {
        const next = event.target.value;
        setDraft({ base: canonical, text: next });
        try {
          const parsed = next.trim() ? JSON.parse(next) : {};
          if (!parsed || Array.isArray(parsed) || typeof parsed !== 'object') throw new Error('object');
          setInvalid(false);
          setDraft({ base: JSON.stringify(parsed, null, 2), text: next });
          onChange(parsed);
        } catch { setInvalid(true); }
      }} />
  </label>;
}

/** onChange receives the complete replacement node, onDelete/onDuplicate its id. */
export default function WorkflowNodeInspector({ node, onChange, onDelete, onDuplicate }) {
  const { t } = useTranslation();
  const id = useId();
  const patch = (key, value) => onChange?.({ ...node, data: { ...node.data, [key]: value } });
  const api = DATA_INTERFACES.find((item) => item.key === node?.data.apiKey);
  const factor = DATA_FACTORS.find((item) => item.key === node?.data.factorKey);
  const windows = factorWindows(factor);
  const choose = (prefix, item) => {
    const data = { ...node.data, [`${prefix}Key`]: item?.key || '', [`${prefix}Label`]: item?.label || '', [`${prefix}LabelEn`]: item?.labelEn || '' };
    if (prefix === 'api') { delete data.legacyEndpoint; delete data.endpoint; }
    if (prefix === 'factor') { delete data.window; delete data.condition; }
    onChange?.({ ...node, data });
  };
  const patchCondition = (part, nextValue) => {
    const current = node.data.condition && typeof node.data.condition === 'object' ? { ...node.data.condition } : {};
    if (nextValue === undefined || nextValue === '') delete current[part];
    else current[part] = nextValue;
    const data = { ...node.data };
    if (current.op || current.value != null) data.condition = current;
    else delete data.condition;
    onChange?.({ ...node, data });
  };
  const screenFactor = isScreenSpecFactor(factor);
  const conditionOps = screenFactorOps(factor);
  const opI18n = {
    gt: 'opGt', gte: 'opGte', lt: 'opLt', lte: 'opLte',
    eq: 'opEq', ne: 'opNe', crosses_above: 'opCrossesAbove', crosses_below: 'opCrossesBelow',
  };
  const field = (key, label, multiline = false, placeholder) => {
    const value = node.data[key] ?? '';
    const props = { value: typeof value === 'string' ? value : JSON.stringify(value, null, 2), 'aria-label': t(`autoEditor.${label}`),
      placeholder: placeholder ? t(`autoEditor.${placeholder}`) : undefined,
      onChange: (event) => patch(key, event.target.value) };
    return <label className="workflow-designer-field"><span>{t(`autoEditor.${label}`)}</span>
      {multiline ? <textarea rows={5} {...props} /> : <input type="text" {...props} />}
    </label>;
  };
  return <section className="workflow-designer-inspector" aria-label={t('autoEditor.inspectorTitle')}>
    <h3>{t('autoEditor.inspectorTitle')}</h3>
    {!node ? <p>{t('autoEditor.inspectorEmpty')}</p> : <div key={node.id}>
      {node.type === 'prompt' && <>
        {field('text', 'fieldText', true)}
        {field('templateId', 'fieldTemplate')}
      </>}
      {node.type === 'data_api' && <>
        <KeywordPicker items={DATA_INTERFACES} label={t('autoEditor.interfaceField')}
          value={{ key: node.data.apiKey, label: api?.labelZh || node.data.apiLabel, labelEn: api?.labelEn || node.data.apiLabelEn }}
          onChange={(item) => choose('api', item)} secondary={(item) => `${item.method} ${item.path}`} />
        {(api || node.data.legacyEndpoint) && <div className="workflow-designer-field workflow-designer-readonly">
          <span>{t('autoEditor.apiPathReadonly')}</span><code>{api ? `${api.method} ${api.path}` : node.data.legacyEndpoint}</code>
        </div>}
        <ParamsField value={node.data.params} label={t('autoEditor.fieldEndpointParams')} onChange={(params) => patch('params', params)} />
      </>}
      {node.type === 'data_factor' && <>
        <KeywordPicker items={DATA_FACTORS} label={t('autoEditor.factorField')}
          value={{ key: node.data.factorKey, label: factor?.labelZh || node.data.factorLabel, labelEn: factor?.labelEn || node.data.factorLabelEn }}
          onChange={(item) => choose('factor', item)} secondary={(item) => [item.window, item.unit].filter(Boolean).join(' · ')} />
        <label className="workflow-designer-field"><span>{t('autoEditor.windowLabel')}</span>
          {windows.length > 0 || typeof node.data.window === 'string' ? <select value={node.data.window ?? ''}
            onChange={(event) => patch('window', event.target.value || undefined)}>
            <option value="">—</option>
            {[...new Set([...windows, ...(node.data.window != null ? [String(node.data.window)] : [])])].map((window) => <option key={window} value={window}>{window}</option>)}
          </select> : <input type="number" min="1" step="1" value={node.data.window ?? ''}
            onChange={(event) => {
              const value = event.target.value;
              if (!value || (Number.isSafeInteger(Number(value)) && Number(value) > 0)) patch('window', value ? Number(value) : undefined);
            }} />}
        </label>
        {screenFactor && <>
          <label className="workflow-designer-field"><span>{t('workflowNode.fieldCondition')}</span>
            <select aria-label={t('workflowNode.fieldConditionOp')} value={node.data.condition?.op ?? ''}
              onChange={(event) => patchCondition('op', event.target.value || undefined)}>
              <option value="">—</option>
              {conditionOps.map((op) => <option key={op} value={op}>{t(`workflowNode.${opI18n[op] || op}`)}</option>)}
            </select>
          </label>
          <label className="workflow-designer-field"><span>{t('workflowNode.fieldConditionValue')}</span>
            <input type="number" aria-label={t('workflowNode.fieldConditionValue')}
              value={node.data.condition?.value ?? ''}
              onChange={(event) => {
                const value = event.target.value;
                patchCondition('value', value === '' ? undefined : Number(value));
              }} />
          </label>
        </>}
        <label className="workflow-designer-field"><span>{t('workflowNode.fieldSymbol')}</span>
          <input type="text" aria-label={t('workflowNode.fieldSymbol')}
            placeholder={t('workflowNode.fieldSymbolPlaceholder')}
            value={typeof node.data.symbol === 'string' ? node.data.symbol : ''}
            onChange={(event) => patch('symbol', event.target.value)} />
        </label>
      </>}
      {node.type === 'output' && <>
        <label className="workflow-designer-field"><span>{t('autoEditor.formatLabel')}</span>
          <select aria-label={t('autoEditor.formatLabel')} value={node.data.format} onChange={(event) => patch('format', event.target.value)}>
            <option value="markdown">{t('autoEditor.formatMarkdown')}</option>
            <option value="html">{t('autoEditor.formatHtml')}</option>
          </select>
        </label>
        {field('supplement', 'outputSupplementLabel', true, 'outputSupplementPlaceholder')}
        <p>{t('autoEditor.outputSupplementHint')}</p>
      </>}
      {node.type === 'notify' && <fieldset>
        <legend>{t('autoEditor.fieldChannel')}</legend>
        <NotifyChannelSelect id={`${id}-channel`} value={node.data.channel} onChange={(channel) => patch('channel', channel)} />
      </fieldset>}
      <div className="workflow-designer-actions">
        {onDuplicate && <button type="button" onClick={() => onDuplicate(node.id)}>{t('autoEditor.duplicateNode')}</button>}
        {onDelete && <button type="button" onClick={() => onDelete(node.id)}>{t('autoEditor.deleteNode')}</button>}
      </div>
    </div>}
  </section>;
}
