import { useId, useState } from 'react';
import { useTranslation } from '../lib/i18n.js';
import NotifyChannelSelect from './NotifyChannelSelect.jsx';
import '../styles/workflow-designer.css';

// Existing frontend API names; these are editable suggestions, never invoked here.
const ENDPOINTS = ['/quote/batch', '/holdings/quotes', '/watchlist/quotes', '/admin/factors'];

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
  const field = (key, label, multiline = false) => {
    const value = node.data[key] ?? '';
    const props = { value: typeof value === 'string' ? value : JSON.stringify(value, null, 2), 'aria-label': t(`autoEditor.${label}`),
      onChange: (event) => patch(key, event.target.value) };
    return <label className="workflow-designer-field"><span>{t(`autoEditor.${label}`)}</span>
      {multiline ? <textarea rows={5} {...props} /> : <input type="text" {...props} />}
    </label>;
  };
  return <section className="workflow-designer-inspector" aria-label={t('autoEditor.inspectorTitle')}>
    <h3>{t('autoEditor.inspectorTitle')}</h3>
    {!node ? <p>{t('autoEditor.inspectorEmpty')}</p> : <div key={node.id}>
      {field('title', 'fieldTitle')}
      {node.type === 'prompt' && <>
        {field('text', 'fieldText', true)}
        {field('templateId', 'fieldTemplate')}
      </>}
      {node.type === 'data_api' && <>
        <label className="workflow-designer-field"><span>{t('autoEditor.fieldEndpoint')}</span>
          <input list={`${id}-endpoints`} value={node.data.endpoint}
            onChange={(event) => patch('endpoint', event.target.value)} />
          <datalist id={`${id}-endpoints`}>{ENDPOINTS.map((endpoint) => <option key={endpoint} value={endpoint} />)}</datalist>
        </label>
        <ParamsField value={node.data.params} label={t('autoEditor.fieldEndpointParams')} onChange={(params) => patch('params', params)} />
      </>}
      {node.type === 'data_factor' && <>
        {field('factorKey', 'fieldFactorKey')}
        <label className="workflow-designer-field"><span>{t('autoEditor.fieldWindow')}</span>
          <input type="number" min="1" step="1" value={node.data.window ?? ''}
            onChange={(event) => {
              const value = event.target.value;
              if (!value || (Number.isSafeInteger(Number(value)) && Number(value) > 0)) patch('window', value ? Number(value) : undefined);
            }} />
        </label>
      </>}
      {node.type === 'output' && <>
        <label className="workflow-designer-field"><span>{t('autoEditor.fieldFormat')}</span>
          <select value={node.data.format} onChange={(event) => patch('format', event.target.value)}>
            <option value="markdown">{t('autoEditor.formatMarkdown')}</option>
            <option value="html">{t('autoEditor.formatHtml')}</option>
          </select>
        </label>
        {field('contract', 'fieldContract', true)}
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
