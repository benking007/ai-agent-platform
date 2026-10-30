import { useState } from 'react';
import { INDICATOR_FIELDS, METAL_INDICATOR_FIELDS, indicatorFieldsForNode, indicatorLabel, indicatorOps, indicatorSelection, indicatorSummary, indicatorUnit } from '../lib/workflowSimpleChain.js';
import { WORKFLOW_NODE_CONTRACT as CONTRACT } from '../lib/workflowContract.js';

export default function WorkflowSimpleChainPanel({ node, onChange, t, language, SecurityPicker, graph }) {
  const data = node.data;
  const [unit, setUnit] = useState(1);
  const patch = (key, value) => onChange({ ...node, data: { ...data, [key]: value } });
  const number = (event) => event.target.value === '' ? '' : Number(event.target.value);
  const numericControl = (key, label, min, max) => <label className="workflow-designer-field">
    <span>{t(label)}</span><input type="number" step="1" min={min} max={max} aria-label={t(label)}
      value={data[key] ?? ''} onChange={(event) => {
        if (key === 'cooldownSec' && event.target.value === '') {
          const next = { ...data }; delete next.cooldownSec; onChange({ ...node, data: next });
        } else patch(key, number(event));
      }} />
  </label>;
  if (node.type === 'product') return <label className="workflow-designer-field">
    <span>{t('flow.product.hint')}</span>
    <SecurityPicker spec={{ name: t('flow.product.label'), type: 'string' }} value={data.symbol} t={t}
      placeholder={t('flow.product.placeholder')} onChange={(value) => patch('symbol', value)} />
  </label>;
  if (node.type === 'indicator') {
    const fields = graph ? indicatorFieldsForNode(node, graph) : [...INDICATOR_FIELDS, ...METAL_INDICATOR_FIELDS];
    const groups = [...new Set(fields.map((field) => field.group))];
    const selected = fields.find((field) => field.path === data.field) || fields[0];
    const selectField = (path) => onChange({ ...node, data: indicatorSelection(path) });
    const range = ['between', 'not_between'].includes(data.op);
    return <>
      <label className="workflow-designer-field"><span>{t('flow.indicator.group')}</span>
        <select aria-label={t('flow.indicator.group')} value={selected.group}
          onChange={(event) => selectField(fields.find((field) => field.group === event.target.value).path)}>
          {groups.map((group) => <option key={group} value={group}>{t(`flow.indicator.group.${group}`)}</option>)}
        </select>
      </label>
      <label className="workflow-designer-field"><span>{t('flow.indicator.label')}</span>
        <select aria-label={t('flow.indicator.label')} value={selected.path} onChange={(event) => selectField(event.target.value)}>
          {fields.filter((field) => field.group === selected.group).map((field) => <option key={field.path} value={field.path}>{indicatorLabel(field, language)}</option>)}
        </select>
      </label>
      <label className="workflow-designer-field"><span>{t('flow.indicator.condition')}</span>
        <select aria-label={t('flow.indicator.condition')} value={data.op} onChange={(event) => {
          const next = { ...data, op: event.target.value };
          if (!['between', 'not_between'].includes(next.op)) delete next.value2;
          onChange({ ...node, data: next });
        }}>
          {indicatorOps(selected).map((op) => <option key={op} value={op}>{t(`flow.indicator.${op}`)}</option>)}
        </select>
      </label>
      <label className="workflow-designer-field"><span>{t(range ? 'flow.indicator.lower' : 'flow.indicator.value')}</span>
        {selected.options ? <select aria-label={t('flow.indicator.value')} value={data.value}
          onChange={(event) => patch('value', event.target.value)}>
          {selected.options.map((option) => <option key={option.value} value={option.value}>{indicatorLabel(option, language)}</option>)}
        </select> : <input type={selected.type === 'number' ? 'number' : 'text'} step="any"
          aria-label={t(range ? 'flow.indicator.lower' : 'flow.indicator.value')} value={data.value ?? ''}
          onChange={(event) => patch('value', selected.type === 'number' ? number(event) : event.target.value)} />}
      </label>
      {range && <label className="workflow-designer-field"><span>{t('flow.indicator.upper')}</span>
        <input type="number" step="any" aria-label={t('flow.indicator.upper')} value={data.value2 ?? ''}
          onChange={(event) => patch('value2', number(event))} />
      </label>}
      <small>{indicatorUnit(selected, t)}</small>
      <p>{indicatorSummary(data, t, language)}</p>
    </>;
  }
  return <>
    <label className="workflow-designer-field"><span>{t('flow.trigger.interval')}</span>
      <input type="number" step={unit === 1 ? 1 : 'any'} min={CONTRACT.sentinel.watch.min_interval_sec / unit}
        aria-label={t('flow.trigger.interval')} value={data.intervalSec === '' ? '' : data.intervalSec / unit}
        onChange={(event) => patch('intervalSec', event.target.value === '' ? '' : Number(event.target.value) * unit)} />
      <select aria-label={t('flow.trigger.unit')} value={unit} onChange={(event) => setUnit(Number(event.target.value))}>
        <option value={1}>{t('flow.trigger.seconds')}</option><option value={60}>{t('flow.trigger.minutes')}</option>
      </select>
    </label>
    {numericControl('dailyLimit', 'flow.trigger.dailyLimit', 0, CONTRACT.sentinel.watch.daily_limit_max)}
    <small>{t('flow.trigger.unlimited')}</small>
    <label className="workflow-designer-field"><span>{t('flow.trigger.offHours')}</span>
      <input type="checkbox" role="switch" aria-label={t('flow.trigger.offHours')} checked={data.offHours}
        onChange={(event) => patch('offHours', event.target.checked)} />
    </label>
    <details><summary>{t('flow.trigger.advanced')}</summary>
      {numericControl('cooldownSec', 'flow.trigger.cooldown', 0)}
    </details>
  </>;
}
