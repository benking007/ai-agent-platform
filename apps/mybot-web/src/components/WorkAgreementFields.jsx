import { useEffect, useId, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { mybotsApi } from '../api.js';
import { frameworkChoices, workAgreementText } from '../lib/workAgreement.js';
import ErrorNotice from './ErrorNotice.jsx';

export default function WorkAgreementFields({ botId, value, onChange, language, disabled, revision = 0, createSkillTo }) {
  const text = (key) => workAgreementText(language, key);
  const prefix = useId();
  const [items, setItems] = useState([]), [loading, setLoading] = useState(true);
  const [error, setError] = useState(null), [attempt, setAttempt] = useState(0), [query, setQuery] = useState('');
  useEffect(() => {
    const controller = new AbortController();
    setLoading(true); setError(null); setItems([]);
    mybotsApi.frameworks(botId, { signal: controller.signal }).then((data) => { if (!controller.signal.aborted) setItems(frameworkChoices(data.items)); }).catch((err) => { if (!controller.signal.aborted) setError(err); }).finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [botId, attempt, revision]);
  const filtered = useMemo(() => frameworkChoices(items, query), [items, query]);
  const selected = items.find((item) => item.id === value.default_skill_id);
  const unavailable = !loading && !error && value.default_skill_id && !selected;
  const options = selected && !filtered.some((item) => item.id === selected.id) ? [selected, ...filtered] : filtered;
  function field(key, label, placeholder, maxLength, rows) {
    return <label className="work-agreement-field" htmlFor={`${prefix}-${key}`}><span>{text(label)}</span>{rows ? <textarea id={`${prefix}-${key}`} value={value[key]} onChange={(event) => onChange({ ...value, [key]: event.target.value })} placeholder={text(placeholder)} maxLength={maxLength} rows={rows} disabled={disabled} /> : <input id={`${prefix}-${key}`} value={value[key]} onChange={(event) => onChange({ ...value, [key]: event.target.value })} placeholder={text(placeholder)} maxLength={maxLength} disabled={disabled} />}</label>;
  }
  return <section className="work-agreement-section" id="work-agreement" aria-labelledby={`${prefix}-title`}>
    <header><h2 id={`${prefix}-title`}>{text('title')}</h2><p>{text('intro')}</p></header>
    {field('role', 'role', 'rolePlaceholder', 500)}
    {field('research_scope', 'scope', 'scopePlaceholder', 1500, 3)}
    <div className="work-agreement-field">
      <label htmlFor={`${prefix}-framework`}>{text('framework')}</label>
      {items.length > 8 ? <input type="search" value={query} onChange={(event) => setQuery(event.target.value)} aria-label={text('find')} placeholder={text('find')} disabled={disabled} /> : null}
      <select id={`${prefix}-framework`} value={value.default_skill_id} onChange={(event) => onChange({ ...value, default_skill_id: event.target.value })} disabled={disabled || loading || Boolean(error)} aria-describedby={`${prefix}-framework-hint`}>
        <option value="">{loading ? text('loading') : text('generic')}</option>
        {unavailable ? <option value={value.default_skill_id}>{text('unavailable')}</option> : null}
        {options.map((item) => <option key={item.id} value={item.id}>{item.name} · {text(item.scope)}</option>)}
      </select>
      {selected ? <p className="work-agreement-skill-description">{selected.description}</p> : null}
      {unavailable ? <p className="work-agreement-warning" role="status">{text('unavailableHint')}</p> : null}
      {!loading && !error && !filtered.length ? <p>{text('empty')}</p> : null}
      <p id={`${prefix}-framework-hint`}>{text('frameworkHint')} {createSkillTo ? <Link className="work-agreement-create-skill" to={createSkillTo} aria-disabled={disabled || undefined} onClick={(event) => { if (disabled) event.preventDefault(); }}>{text('createSkill')}</Link> : null}</p>
      {error ? <ErrorNotice error={error} pending={loading} onRetry={() => setAttempt((current) => current + 1)} /> : null}
    </div>
    {field('expression_style', 'style', 'stylePlaceholder', 1000, 3)}
    <p className="work-agreement-footnote">{text('precedence')}</p>
  </section>;
}
