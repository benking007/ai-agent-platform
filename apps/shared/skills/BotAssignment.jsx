import { useEffect, useState } from 'react';

const emptyAssignment = { mode: 'all', bot_ids: [] };
const signature = (value) => JSON.stringify([value.mode, [...value.bot_ids].sort((a, b) => a - b)]);

export default function BotAssignment({ value = emptyAssignment, api, t, busy, onSave, onDirtyChange }) {
  const [mode, setMode] = useState(value.mode), [ids, setIds] = useState(value.bot_ids);
  const [query, setQuery] = useState(''), [bots, setBots] = useState([]), [labels, setLabels] = useState({});
  const [loading, setLoading] = useState(false), [error, setError] = useState('');
  const assignment = { mode, bot_ids: mode === 'all' ? [] : ids };
  const dirty = signature(assignment) !== signature(value);
  useEffect(() => { setMode(value.mode); setIds(value.bot_ids); }, [value]);
  useEffect(() => { onDirtyChange(dirty); }, [dirty, onDirtyChange]);
  useEffect(() => {
    if (mode === 'all') return undefined;
    const controller = new AbortController();
    setLoading(true); setError('');
    const timer = setTimeout(async () => {
      try {
        const data = await api.bots(query, controller.signal);
        if (controller.signal.aborted) return;
        setBots(data.items || []);
        setLabels((prev) => ({ ...prev, ...Object.fromEntries((data.items || []).map((bot) => [bot.id, bot.name])) }));
      } catch (err) { if (!controller.signal.aborted) setError(err.message); }
      finally { if (!controller.signal.aborted) setLoading(false); }
    }, 250);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [api, mode, query]);
  return <fieldset className="skill-assignment" disabled={busy}>
    <legend>{t('skills.targets')}</legend>
    <div className="skill-assignment-modes">{['all', 'exclude', 'include'].map((item) => <label key={item} className="skill-check"><input type="radio" name="skill-assignment-mode" value={item} checked={mode === item} onChange={() => setMode(item)} />{t(`skills.assignment.${item}`)}</label>)}</div>
    {mode !== 'all' ? <>
      <label className="skill-bot-search">{t('skills.assignment.search')}<input type="search" value={query} onChange={(event) => setQuery(event.target.value)} maxLength={100} /></label>
      {ids.length ? <div className="skill-selected-bots">{ids.map((id) => <button type="button" key={id} onClick={() => setIds((prev) => prev.filter((other) => other !== id))} aria-label={`${t('skills.assignment.remove')} ${labels[id] || `Bot #${id}`}`}>{labels[id] || `Bot #${id}`} <span aria-hidden="true">×</span></button>)}</div> : null}
      <div className="skill-bot-options" aria-busy={loading}>
        {loading ? <small role="status">{t('skills.loading')}</small> : error ? <p role="alert">{error}</p> : bots.length ? bots.map((bot) => <label className="skill-check" key={bot.id}><input type="checkbox" checked={ids.includes(bot.id)} disabled={!ids.includes(bot.id) && ids.length >= 100} onChange={(event) => setIds((prev) => event.target.checked ? [...prev, bot.id] : prev.filter((id) => id !== bot.id))} /><span>{bot.name}<small>Bot #{bot.id} · {bot.owner}</small></span></label>) : <small>{t('skills.assignment.noBots')}</small>}
      </div>
      <small>{t(mode === 'include' ? 'skills.assignment.includeHint' : 'skills.assignment.excludeHint')}</small>
    </> : null}
    <button type="button" className="btn-secondary" disabled={busy || !dirty} onClick={() => onSave(assignment)}>{t('skills.assignment.save')}</button>
  </fieldset>;
}
