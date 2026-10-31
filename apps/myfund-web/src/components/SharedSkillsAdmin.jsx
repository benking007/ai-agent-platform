import { useCallback, useEffect, useMemo, useState } from 'react';
import { api as client } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';
import OfficialSkillCatalog from '../../../shared/skills/OfficialSkillCatalog.jsx';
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
  const [tickets, setTickets] = useState([]);
  const [ticket, setTicket] = useState(null);
  const [note, setNote] = useState('');
  const [bundles, setBundles] = useState(null);
  const [bundle, setBundle] = useState('');
  const [query, setQuery] = useState('');
  const [catalogError, setCatalogError] = useState('');
  const [ticketError, setTicketError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const reload = useCallback(() => client.get(`${base}/tickets/manual`).then((data) => setTickets(data.items || [])).catch((err) => setTicketError(err.message)), []);
  const reloadCatalog = useCallback(() => client.get(`${base}/bundled/catalog`).then((data) => {
    const items = data.items || [];
    setBundles(items);
    setBundle((current) => (items.some((row) => row.name === current) ? current : (items[0]?.name || '')));
  }).catch((err) => {
    setCatalogError(err.message);
    setBundles((current) => current ?? []);
  }), []);

  useEffect(() => {
    let active = true;
    client.get(`${base}/tickets/manual`).then((data) => { if (active) setTickets(data.items || []); }).catch((err) => { if (active) setTicketError(err.message); });
    return () => { active = false; };
  }, []);
  useEffect(() => { reloadCatalog(); }, [reloadCatalog]);

  async function checkAvailability() {
    if (!bundle) return;
    setBusy(true);
    setCatalogError('');
    setNotice('');
    try {
      const data = await client.post(`${base}/bundled/import`, { name: bundle });
      setNotice(t('skills.officialOpenResult', { name: data?.name || bundle }));
      await reloadCatalog();
    } catch (err) {
      if (err?.status === 409) setCatalogError(t('skills.officialBlockedResult', { name: bundle }));
      else setCatalogError(err.message);
      await reloadCatalog();
    } finally {
      setBusy(false);
    }
  }

  const api = useMemo(() => registryApi, []);
  return (
    <section className="admin-panel" style={{ marginBottom: 24, padding: 20, '--primary': '#ed174c', '--primary-soft': '#ed174c12', '--on-primary': '#fff' }}>
      <h2>{t('skills.shared')}</h2>
      <div className="skill-workbench">
        <OfficialSkillCatalog
          items={bundles}
          query={query}
          onQuery={setQuery}
          selected={bundle}
          onSelect={setBundle}
          busy={busy}
          notice={notice}
          error={catalogError}
          onCheck={() => { void checkAvailability(); }}
          t={t}
        />
      </div>
      <h3 style={{ margin: '20px 0 8px', fontSize: 16 }}>{t('skills.registryTitle')}</h3>
      <SkillWorkbench api={api} t={t} admin onChanged={reload} />
      <details style={{ marginTop: 24 }} onToggle={(event) => { if (event.currentTarget.open) void reload(); }}>
        <summary>{t('skills.audit')} ({tickets.length})</summary>
        {ticketError ? <p role="alert">{ticketError}</p> : null}
        <div className="skill-workbench">
          <div className="skill-toolbar">
            {tickets.map((row) => (
              <button className="btn-secondary" type="button" key={row.id} onClick={async () => { try { setTicket(await client.get(`${base}/tickets/${row.skill_id}/${row.id}`)); setNote(''); setTicketError(''); } catch (err) { setTicketError(err.message); } }}>
                {row.name} · {row.scope} · Bot {row.bot_id}
              </button>
            ))}
          </div>
          {ticket ? (
            <div className="skill-form">
              <h3>{ticket.name}</h3>
              <ReviewReport version={ticket.version} t={t} />
              {Object.entries(ticket.version.files).map(([name, content]) => (
                <details key={name}><summary>{name}</summary><pre style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{content}</pre></details>
              ))}
              <label>
                {t('skills.approvalNote')}
                <textarea value={note} onChange={(e) => setNote(e.target.value)} maxLength={2000} />
              </label>
              <button className="btn-primary" type="button" disabled={busy || note.trim().length < 20} onClick={async () => { setBusy(true); try { await client.post(`${base}/${ticket.version.skill_id}/versions/${ticket.version.id}/approve`, { note: note.trim() }); setTicket(null); await reload(); } catch (err) { setTicketError(err.message); } finally { setBusy(false); } }}>
                {t('skills.approve')}
              </button>
            </div>
          ) : null}
        </div>
      </details>
    </section>
  );
}
