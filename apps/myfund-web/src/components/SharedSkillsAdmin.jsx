import { useCallback, useEffect, useMemo, useState } from 'react';
import { api as client } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';
import SkillWorkbench, { ReviewReport } from '../../../shared/skills/SkillWorkbench.jsx';

const base = '/admin/skill-registry';
const registryApi = {
  list: (signal) => client.get(base, { signal }), detail: (id) => client.get(`${base}/${id}`),
  create: (body) => client.post(base, body), edit: (id, body) => client.post(`${base}/${id}/versions`, body),
  review: (id, version_id) => client.post(`${base}/${id}/review`, { version_id }),
  activate: (id, version_id) => client.post(`${base}/${id}/activate`, { version_id }),
  assign: (id, assignment) => client.put(`${base}/${id}/assignment`, assignment),
  bots: (q, signal) => client.get(`${base}/assignments/bots?q=${encodeURIComponent(q)}`, { signal }),
  disable: (id) => client.post(`${base}/${id}/disable`), remove: (id) => client.del(`${base}/${id}`),
  upload: (file) => { const body = new FormData(); body.append('file', file); return client.post(`${base}/upload`, body); },
};
export default function SharedSkillsAdmin() {
  const { t } = useTranslation();
  const [tickets, setTickets] = useState([]), [ticket, setTicket] = useState(null), [note, setNote] = useState('');
  const [bundles, setBundles] = useState([]), [bundle, setBundle] = useState(''), [revision, setRevision] = useState(0);
  const [error, setError] = useState(''), [notice, setNotice] = useState(''), [busy, setBusy] = useState(false);
  const reload = useCallback(() => client.get(`${base}/tickets/manual`).then((data) => setTickets(data.items || [])).catch((err) => setError(err.message)), []);
  useEffect(() => { let active = true; client.get(`${base}/tickets/manual`).then((data) => { if (active) setTickets(data.items || []); }).catch((err) => { if (active) setError(err.message); }); return () => { active = false; }; }, []);
  useEffect(() => { client.get(`${base}/bundled/catalog`).then((data) => { setBundles(data.items || []); setBundle(data.items?.[0]?.name || ''); }).catch((err) => setError(err.message)); }, []);
  const api = useMemo(() => registryApi, []);
  return <section className="admin-panel" style={{ marginBottom: 24, padding: 20, '--primary': '#ed174c', '--primary-soft': '#ed174c12', '--on-primary': '#fff' }}>
    <h2>{t('skills.shared')}</h2>
    <div className="skill-workbench" style={{ marginBottom: 16 }}><div className="skill-toolbar"><select style={{ maxWidth: 300 }} value={bundle} aria-label={t('skills.bundled')} onChange={(e) => setBundle(e.target.value)}>{bundles.map((row) => <option key={row.name} value={row.name}>{row.name}{row.bot_blocked ? ' · blocked' : ''}</option>)}</select><button type="button" className="btn-secondary" disabled={busy || !bundle} onClick={async () => { setBusy(true); setError(''); setNotice(''); try { const data = await client.post(`${base}/bundled/import`, { name: bundle }); setNotice(data?.message || ''); setRevision((v) => v + 1); } catch (err) { setError(err.message); } finally { setBusy(false); } }}>{t('skills.bundled')}</button></div>{error ? <p role="alert">{error}</p> : null}{notice ? <p>{notice}</p> : null}</div>
    <SkillWorkbench key={revision} api={api} t={t} admin onChanged={reload} />
    <details style={{ marginTop: 24 }} onToggle={(event) => { if (event.currentTarget.open) void reload(); }}><summary>{t('skills.audit')} ({tickets.length})</summary>
      {error ? <p role="alert">{error}</p> : null}
      <div className="skill-workbench"><div className="skill-toolbar">{tickets.map((row) => <button className="btn-secondary" type="button" key={row.id} onClick={async () => { try { setTicket(await client.get(`${base}/tickets/${row.skill_id}/${row.id}`)); setNote(''); setError(''); } catch (err) { setError(err.message); } }}>{row.name} · {row.scope} · Bot {row.bot_id}</button>)}</div>
        {ticket ? <div className="skill-form"><h3>{ticket.name}</h3><ReviewReport version={ticket.version} t={t} />{Object.entries(ticket.version.files).map(([name, content]) => <details key={name}><summary>{name}</summary><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{content}</pre></details>)}<label>{t('skills.approvalNote')}<textarea value={note} onChange={(e) => setNote(e.target.value)} maxLength={2000} /></label><button className="btn-primary" type="button" disabled={busy || note.trim().length < 20} onClick={async () => { setBusy(true); try { await client.post(`${base}/${ticket.version.skill_id}/versions/${ticket.version.id}/approve`, { note: note.trim() }); setTicket(null); await reload(); } catch (err) { setError(err.message); } finally { setBusy(false); } }}>{t('skills.approve')}</button></div> : null}
      </div>
    </details>
  </section>;
}
