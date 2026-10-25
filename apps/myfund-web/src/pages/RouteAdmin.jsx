import { useCallback, useEffect, useMemo, useState } from 'react';
import AppShell from '../components/AppShell.jsx';
import { readCachedUser, routeAdminApi, userApi } from '../api/client.js';
import {
  DEFAULT_EXAMPLE_STATUS,
  ROUTE_ADMIN_TABS,
  applyCriteriaPatches,
  banksFromResponse,
  examplesFromResponse,
  routeCriteriaRows,
  rowsFromResponse,
} from '../lib/routeAdmin.js';
import { useTranslation } from '../lib/i18n.js';
import { formatUserTime, resolveUserTimezone } from '../lib/time.js';
import '../styles/admin.css';

function readStoredRole() {
  const user = readCachedUser();
  return user.role === 'admin' || user.role === 'user' ? user.role : null;
}

function formatDate(value, language = 'zh') {
  return formatUserTime(value, {
    timezone: resolveUserTimezone(readCachedUser()),
    language,
    style: 'compact',
  }) || '—';
}

function emptyKeywordDraft(groupName = 'quote') {
  return {
    group_name: groupName,
    pattern: '',
    match_type: 'contains',
    destination: 'local',
    intent: 'quote',
    reason: 'quote',
    enabled: true,
    priority: 0,
  };
}

function emptyTriggerDraft(groupName = 'correction_research') {
  return {
    group_name: groupName,
    pattern: '',
    match_type: 'contains',
    gold_route: 'expert_research',
    source: 'user_correct',
    enabled: true,
    priority: 0,
  };
}

function DictRow({ item, kind, busy, language, onToggle, onEdit, onDelete }) {
  const { t } = useTranslation();
  return (
    <tr>
      <td><span className="admin-code">{item.group_name || '—'}</span></td>
      <td>{item.pattern || '—'}</td>
      <td>{item.match_type}</td>
      <td>{kind === 'keyword' ? item.destination : item.gold_route}</td>
      <td>{kind === 'keyword' ? item.reason : item.source}</td>
      <td>
        <span className={`admin-badge ${item.enabled ? 'is-success' : 'is-danger'}`}>
          {item.enabled ? t('admin.normal') : t('admin.disabled')}
        </span>
      </td>
      <td className="admin-number-cell">{item.priority}</td>
      <td className="admin-date-cell">{formatDate(item.updated_at || item.created_at, language)}</td>
      <td>
        <div className="admin-row-actions">
          <button type="button" className="btn-ghost admin-small-btn" disabled={busy} onClick={() => onToggle(item)}>
            {item.enabled ? t('common.disable') : t('common.enable')}
          </button>
          <button type="button" className="btn-secondary admin-small-btn" disabled={busy} onClick={() => onEdit(item)}>
            {t('common.edit')}
          </button>
          <button type="button" className="btn-ghost admin-small-btn" disabled={busy} onClick={() => onDelete(item)}>
            {t('common.delete')}
          </button>
        </div>
      </td>
    </tr>
  );
}

function DictDialog({
  kind,
  draft,
  groups,
  goldRoutes,
  saving,
  error,
  onChange,
  onSubmit,
  onClose,
}) {
  const { t } = useTranslation();
  if (!draft) return null;
  const title = draft.id ? t('admin.routeEditRow') : t('admin.routeAddRow');
  return (
    <div className="admin-modal-backdrop" role="presentation" onMouseDown={onClose}>
      <section
        className="admin-modal"
        role="dialog"
        aria-modal="true"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="admin-modal-head">
          <div>
            <p className="admin-kicker">BOT ROUTE</p>
            <h2>{title}</h2>
          </div>
          <button type="button" className="btn-ghost" disabled={saving} onClick={onClose}>{t('common.close')}</button>
        </div>
        {error && <div className="auth-error admin-form-error">{error}</div>}
        <form className="admin-points-form" onSubmit={onSubmit}>
          <label className="field-block">
            <span className="field-label">{t('admin.routeGroup')}</span>
            <select className="input" value={draft.group_name} onChange={(event) => onChange('group_name', event.target.value)}>
              {groups.map((group) => <option key={group} value={group}>{group}</option>)}
            </select>
          </label>
          <label className="field-block">
            <span className="field-label">{t('admin.routePattern')}</span>
            <input className="input" value={draft.pattern} required maxLength={255} onChange={(event) => onChange('pattern', event.target.value)} />
          </label>
          <label className="field-block">
            <span className="field-label">{t('admin.routeMatchType')}</span>
            <select className="input" value={draft.match_type} onChange={(event) => onChange('match_type', event.target.value)}>
              <option value="contains">contains</option>
              <option value="regex">regex</option>
            </select>
          </label>
          {kind === 'keyword' ? (
            <>
              <label className="field-block">
                <span className="field-label">{t('admin.routeDestination')}</span>
                <select className="input" value={draft.destination} onChange={(event) => onChange('destination', event.target.value)}>
                  <option value="local">local</option>
                  <option value="expert">expert</option>
                </select>
              </label>
              <label className="field-block">
                <span className="field-label">{t('admin.routeIntent')}</span>
                <input className="input" value={draft.intent} required onChange={(event) => onChange('intent', event.target.value)} />
              </label>
              <label className="field-block">
                <span className="field-label">{t('admin.routeReason')}</span>
                <input className="input" value={draft.reason} required onChange={(event) => onChange('reason', event.target.value)} />
              </label>
            </>
          ) : (
            <>
              <label className="field-block">
                <span className="field-label">{t('admin.routeGold')}</span>
                <select className="input" value={draft.gold_route} onChange={(event) => onChange('gold_route', event.target.value)}>
                  {goldRoutes.map((route) => <option key={route} value={route}>{route}</option>)}
                </select>
              </label>
              <label className="field-block">
                <span className="field-label">{t('admin.routeSource')}</span>
                <input className="input" value={draft.source} required onChange={(event) => onChange('source', event.target.value)} />
              </label>
            </>
          )}
          <label className="field-block">
            <span className="field-label">{t('admin.routePriority')}</span>
            <input className="input" type="number" value={draft.priority} onChange={(event) => onChange('priority', event.target.value)} />
          </label>
          <div className="admin-form-actions">
            <button type="button" className="btn-secondary" disabled={saving} onClick={onClose}>{t('common.cancel')}</button>
            <button type="submit" className="btn-primary" disabled={saving}>
              {saving ? t('common.saving') : t('common.save')}
            </button>
          </div>
        </form>
      </section>
    </div>
  );
}

export default function RouteAdmin() {
  const { t, language } = useTranslation();
  const [role, setRole] = useState(readStoredRole());
  const [roleLoading, setRoleLoading] = useState(true);
  const [roleError, setRoleError] = useState('');
  const [tab, setTab] = useState('keywords');
  const [meta, setMeta] = useState({ keyword_groups: [], trigger_groups: [], gold_routes: [] });
  const [keywordGroup, setKeywordGroup] = useState('');
  const [triggerGroup, setTriggerGroup] = useState('');
  const [keywords, setKeywords] = useState([]);
  const [triggers, setTriggers] = useState([]);
  const [banks, setBanks] = useState([]);
  const [selectedVersion, setSelectedVersion] = useState('');
  const [selectedBank, setSelectedBank] = useState(null);
  const [criteriaDraft, setCriteriaDraft] = useState({});
  const [examples, setExamples] = useState([]);
  const [exampleStatus, setExampleStatus] = useState(DEFAULT_EXAMPLE_STATUS);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busyId, setBusyId] = useState(null);
  const [draft, setDraft] = useState(null);
  const [draftKind, setDraftKind] = useState('keyword');
  const [draftError, setDraftError] = useState('');
  const [draftSaving, setDraftSaving] = useState(false);

  const selectedCriteria = useMemo(
    () => routeCriteriaRows(selectedBank?.bank),
    [selectedBank],
  );

  const loadMeta = useCallback(async () => {
    const data = await routeAdminApi.meta();
    setMeta({
      keyword_groups: Array.isArray(data?.keyword_groups) ? data.keyword_groups : [],
      trigger_groups: Array.isArray(data?.trigger_groups) ? data.trigger_groups : [],
      gold_routes: Array.isArray(data?.gold_routes) ? data.gold_routes : [],
    });
  }, []);

  const loadKeywords = useCallback(async () => {
    const data = await routeAdminApi.listKeywords({ group_name: keywordGroup || undefined });
    setKeywords(rowsFromResponse(data, t, 'admin.routeKeywordResponseInvalid'));
  }, [keywordGroup, t]);

  const loadTriggers = useCallback(async () => {
    const data = await routeAdminApi.listTriggers({ group_name: triggerGroup || undefined });
    setTriggers(rowsFromResponse(data, t, 'admin.routeTriggerResponseInvalid'));
  }, [t, triggerGroup]);

  const loadBanks = useCallback(async () => {
    const data = await routeAdminApi.listBanks();
    const items = banksFromResponse(data, t);
    setBanks(items);
    return items;
  }, [t]);

  const loadBank = useCallback(async (version) => {
    if (!version) {
      setSelectedBank(null);
      setCriteriaDraft({});
      return;
    }
    const data = await routeAdminApi.getBank(version);
    setSelectedVersion(version);
    setSelectedBank(data);
    const rows = routeCriteriaRows(data?.bank);
    setCriteriaDraft(Object.fromEntries(rows.map((row) => [row.id, row.criteria])));
  }, []);

  const loadExamples = useCallback(async () => {
    const data = await routeAdminApi.listExamples({ status: exampleStatus || undefined });
    setExamples(examplesFromResponse(data, t).items);
  }, [exampleStatus, t]);

  const refreshTab = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      if (tab === 'keywords') await loadKeywords();
      if (tab === 'triggers') await loadTriggers();
      if (tab === 'bank') {
        const items = await loadBanks();
        const next = selectedVersion || items.find((item) => item.status === 'published')?.version || items[0]?.version;
        if (next) await loadBank(next);
      }
      if (tab === 'examples') await loadExamples();
    } catch (err) {
      setError(err.message || t('admin.routeLoadFailed'));
    } finally {
      setLoading(false);
    }
  }, [loadBank, loadBanks, loadExamples, loadKeywords, loadTriggers, selectedVersion, t, tab]);

  useEffect(() => {
    let cancelled = false;
    const storedRole = readStoredRole();
    userApi.me()
      .then((remoteUser) => {
        if (cancelled) return;
        const nextRole = remoteUser.role === 'admin' || remoteUser.role === 'user'
          ? remoteUser.role
          : (storedRole || 'user');
        setRole(nextRole);
        setRoleError('');
      })
      .catch((err) => {
        if (cancelled) return;
        setRole(storedRole || 'user');
        setRoleError(err.message || t('admin.roleRefreshFailed'));
      })
      .finally(() => {
        if (!cancelled) setRoleLoading(false);
      });
    return () => { cancelled = true; };
  }, [t]);

  useEffect(() => {
    if (roleLoading || role !== 'admin') return undefined;
    loadMeta().catch(() => {});
    return undefined;
  }, [loadMeta, role, roleLoading]);

  useEffect(() => {
    if (!roleLoading && role === 'admin') refreshTab();
  }, [refreshTab, role, roleLoading]);

  const onDraftChange = (key, value) => {
    setDraft((current) => ({ ...current, [key]: key === 'priority' ? Number(value) : value }));
  };

  const submitDraft = async (event) => {
    event.preventDefault();
    if (!draft) return;
    setDraftSaving(true);
    setDraftError('');
    try {
      const payload = { ...draft };
      delete payload.id;
      delete payload.created_at;
      delete payload.updated_at;
      if (draftKind === 'keyword') {
        if (draft.id) await routeAdminApi.updateKeyword(draft.id, payload);
        else await routeAdminApi.createKeyword(payload);
      } else if (draft.id) {
        await routeAdminApi.updateTrigger(draft.id, payload);
      } else {
        await routeAdminApi.createTrigger(payload);
      }
      setDraft(null);
      setNotice(t('admin.routeSaved'));
      await refreshTab();
    } catch (err) {
      setDraftError(err.message || t('admin.routeSaveFailed'));
    } finally {
      setDraftSaving(false);
    }
  };

  const toggleRow = async (kind, item) => {
    setBusyId(item.id);
    setError('');
    try {
      if (kind === 'keyword') await routeAdminApi.enableKeyword(item.id, !item.enabled);
      else await routeAdminApi.enableTrigger(item.id, !item.enabled);
      setNotice(t('admin.routeSaved'));
      await refreshTab();
    } catch (err) {
      setError(err.message || t('admin.routeSaveFailed'));
    } finally {
      setBusyId(null);
    }
  };

  const deleteRow = async (kind, item) => {
    if (!window.confirm(t('admin.routeDeleteConfirm'))) return;
    setBusyId(item.id);
    try {
      if (kind === 'keyword') await routeAdminApi.deleteKeyword(item.id);
      else await routeAdminApi.deleteTrigger(item.id);
      setNotice(t('admin.routeDeleted'));
      await refreshTab();
    } catch (err) {
      setError(err.message || t('admin.routeSaveFailed'));
    } finally {
      setBusyId(null);
    }
  };

  const saveBank = async () => {
    if (!selectedVersion || !selectedBank?.bank) return;
    setLoading(true);
    try {
      const bank = applyCriteriaPatches(selectedBank.bank, criteriaDraft);
      const saved = await routeAdminApi.saveBank(selectedVersion, bank);
      setSelectedBank(saved.item || saved);
      setNotice(t('admin.routeBankSaved'));
      await loadBanks();
    } catch (err) {
      setError(err.message || t('admin.routeSaveFailed'));
    } finally {
      setLoading(false);
    }
  };

  const publishBank = async () => {
    if (!selectedVersion) return;
    setLoading(true);
    try {
      await routeAdminApi.publishBank(selectedVersion);
      setNotice(t('admin.routeBankPublished'));
      await loadBanks();
      await loadBank(selectedVersion);
    } catch (err) {
      setError(err.message || t('admin.routeSaveFailed'));
    } finally {
      setLoading(false);
    }
  };

  const proposeBank = async () => {
    setLoading(true);
    try {
      const proposed = await routeAdminApi.proposeBank({ min_examples: 2 });
      const version = proposed?.item?.version || proposed?.version;
      setNotice(t('admin.routeBankProposed'));
      await loadBanks();
      if (version) await loadBank(version);
    } catch (err) {
      setError(err.message || t('admin.routeSaveFailed'));
    } finally {
      setLoading(false);
    }
  };

  const reviewExample = async (item, action) => {
    setBusyId(item.id);
    try {
      if (action === 'accept') await routeAdminApi.acceptExample(item.id);
      else await routeAdminApi.rejectExample(item.id);
      setNotice(t('admin.routeExampleReviewed'));
      await loadExamples();
    } catch (err) {
      setError(err.message || t('admin.routeSaveFailed'));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <AppShell>
      <div className="admin-page page-wrap">
        {roleLoading ? (
          <div className="admin-state" role="status">{t('admin.checkingAdmin')}</div>
        ) : role !== 'admin' ? (
          <section className="admin-access-denied">
            <p className="admin-kicker">ADMIN ONLY</p>
            <h1 className="page-title">{t('admin.routeAccessDenied')}</h1>
            <p>{t('admin.routeAdminOnly')}</p>
            {roleError && <small>{roleError}</small>}
          </section>
        ) : (
          <>
            <header className="admin-page-head">
              <div>
                <p className="admin-kicker">BOT DECISION ROUTING</p>
                <h1 className="page-title">{t('admin.routeTitle')}</h1>
                <p className="page-sub">{t('admin.routeSubtitle')}</p>
              </div>
              <button type="button" className="btn-secondary" onClick={refreshTab} disabled={loading}>
                {t('common.refresh')}
              </button>
            </header>

            <div className="auto-tabs settings-admin-tabs" role="tablist" aria-label={t('admin.routeTabsLabel')}>
              {ROUTE_ADMIN_TABS.map((item) => (
                <button
                  key={item.id}
                  type="button"
                  role="tab"
                  aria-selected={tab === item.id}
                  className={`auto-tab${tab === item.id ? ' is-on' : ''}`}
                  onClick={() => setTab(item.id)}
                >
                  {t(item.labelKey)}
                </button>
              ))}
            </div>

            {notice && <div className="chat-gate-banner settings-admin-banner">{notice}</div>}
            {error && <div className="chat-gate-banner settings-admin-banner is-error">{error}</div>}

            {tab === 'keywords' && (
              <section className="admin-panel">
                <div className="admin-panel-head">
                  <div>
                    <h2>{t('admin.routeKeywordsTitle')}</h2>
                    <p>{t('admin.routeKeywordsHint')}</p>
                  </div>
                  <div className="admin-row-actions">
                    <select className="input" value={keywordGroup} onChange={(event) => setKeywordGroup(event.target.value)}>
                      <option value="">{t('admin.routeAllGroups')}</option>
                      {meta.keyword_groups.map((group) => <option key={group} value={group}>{group}</option>)}
                    </select>
                    <button type="button" className="btn-primary" onClick={() => { setDraftKind('keyword'); setDraft(emptyKeywordDraft(keywordGroup || 'quote')); setDraftError(''); }}>
                      {t('admin.routeAddRow')}
                    </button>
                  </div>
                </div>
                <div className="admin-table-wrap">
                  <table className="admin-table">
                    <thead>
                      <tr>
                        <th>{t('admin.routeGroup')}</th>
                        <th>{t('admin.routePattern')}</th>
                        <th>{t('admin.routeMatchType')}</th>
                        <th>{t('admin.routeDestination')}</th>
                        <th>{t('admin.routeReason')}</th>
                        <th>{t('admin.routeEnabled')}</th>
                        <th>{t('admin.routePriority')}</th>
                        <th>{t('admin.routeUpdated')}</th>
                        <th>{t('admin.routeActions')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {loading && !keywords.length ? (
                        <tr><td colSpan={9}>{t('common.loading')}</td></tr>
                      ) : keywords.length ? keywords.map((item) => (
                        <DictRow
                          key={item.id}
                          item={item}
                          kind="keyword"
                          busy={busyId === item.id}
                          language={language}
                          onToggle={(row) => toggleRow('keyword', row)}
                          onEdit={(row) => { setDraftKind('keyword'); setDraft(row); setDraftError(''); }}
                          onDelete={(row) => deleteRow('keyword', row)}
                        />
                      )) : (
                        <tr><td colSpan={9}>{t('admin.routeEmpty')}</td></tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </section>
            )}

            {tab === 'triggers' && (
              <section className="admin-panel">
                <div className="admin-panel-head">
                  <div>
                    <h2>{t('admin.routeTriggersTitle')}</h2>
                    <p>{t('admin.routeTriggersHint')}</p>
                  </div>
                  <div className="admin-row-actions">
                    <select className="input" value={triggerGroup} onChange={(event) => setTriggerGroup(event.target.value)}>
                      <option value="">{t('admin.routeAllGroups')}</option>
                      {meta.trigger_groups.map((group) => <option key={group} value={group}>{group}</option>)}
                    </select>
                    <button type="button" className="btn-primary" onClick={() => { setDraftKind('trigger'); setDraft(emptyTriggerDraft(triggerGroup || 'correction_research')); setDraftError(''); }}>
                      {t('admin.routeAddRow')}
                    </button>
                  </div>
                </div>
                <div className="admin-table-wrap">
                  <table className="admin-table">
                    <thead>
                      <tr>
                        <th>{t('admin.routeGroup')}</th>
                        <th>{t('admin.routePattern')}</th>
                        <th>{t('admin.routeMatchType')}</th>
                        <th>{t('admin.routeGold')}</th>
                        <th>{t('admin.routeSource')}</th>
                        <th>{t('admin.routeEnabled')}</th>
                        <th>{t('admin.routePriority')}</th>
                        <th>{t('admin.routeUpdated')}</th>
                        <th>{t('admin.routeActions')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {loading && !triggers.length ? (
                        <tr><td colSpan={9}>{t('common.loading')}</td></tr>
                      ) : triggers.length ? triggers.map((item) => (
                        <DictRow
                          key={item.id}
                          item={item}
                          kind="trigger"
                          busy={busyId === item.id}
                          language={language}
                          onToggle={(row) => toggleRow('trigger', row)}
                          onEdit={(row) => { setDraftKind('trigger'); setDraft(row); setDraftError(''); }}
                          onDelete={(row) => deleteRow('trigger', row)}
                        />
                      )) : (
                        <tr><td colSpan={9}>{t('admin.routeEmpty')}</td></tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </section>
            )}

            {tab === 'bank' && (
              <section className="admin-panel">
                <div className="admin-panel-head">
                  <div>
                    <h2>{t('admin.routeBankTitle')}</h2>
                    <p>{t('admin.routeBankHint')}</p>
                  </div>
                  <div className="admin-row-actions">
                    <select className="input" value={selectedVersion} onChange={(event) => loadBank(event.target.value)}>
                      {banks.map((item) => (
                        <option key={item.version} value={item.version}>
                          {item.version} · {item.status}
                        </option>
                      ))}
                    </select>
                    <button type="button" className="btn-secondary" disabled={loading} onClick={proposeBank}>{t('admin.routePropose')}</button>
                    <button type="button" className="btn-secondary" disabled={loading || !selectedVersion} onClick={saveBank}>{t('common.save')}</button>
                    <button type="button" className="btn-primary" disabled={loading || !selectedVersion} onClick={publishBank}>{t('admin.routePublish')}</button>
                  </div>
                </div>
                <div className="admin-table-wrap">
                  <table className="admin-table">
                    <thead>
                      <tr>
                        <th>{t('admin.routeGold')}</th>
                        <th>{t('admin.routeDestination')}</th>
                        <th>{t('admin.routeCriteria')}</th>
                        <th>{t('admin.routeExamplesCol')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {selectedCriteria.length ? selectedCriteria.map((row) => (
                        <tr key={row.id}>
                          <td><span className="admin-code">{row.id}</span><div className="admin-secondary-cell">{row.label}</div></td>
                          <td>{row.destination}</td>
                          <td>
                            <textarea
                              className="input admin-note-input"
                              rows={3}
                              value={criteriaDraft[row.id] || ''}
                              onChange={(event) => setCriteriaDraft((current) => ({ ...current, [row.id]: event.target.value }))}
                            />
                          </td>
                          <td>{row.examples.join('；') || '—'}</td>
                        </tr>
                      )) : (
                        <tr><td colSpan={4}>{t('admin.routeEmpty')}</td></tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </section>
            )}

            {tab === 'examples' && (
              <section className="admin-panel">
                <div className="admin-panel-head">
                  <div>
                    <h2>{t('admin.routeExamplesTitle')}</h2>
                    <p>{t('admin.routeExamplesHint')}</p>
                  </div>
                  <select className="input" value={exampleStatus} onChange={(event) => setExampleStatus(event.target.value)}>
                    <option value="pending_review">pending_review</option>
                    <option value="accepted">accepted</option>
                    <option value="rejected">rejected</option>
                  </select>
                </div>
                <div className="admin-table-wrap">
                  <table className="admin-table">
                    <thead>
                      <tr>
                        <th>{t('admin.routeExampleText')}</th>
                        <th>{t('admin.routeGold')}</th>
                        <th>{t('admin.routeSource')}</th>
                        <th>{t('admin.routeEnabled')}</th>
                        <th>{t('admin.routeUpdated')}</th>
                        <th>{t('admin.routeActions')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {examples.length ? examples.map((item) => (
                        <tr key={item.id}>
                          <td>{item.text}</td>
                          <td><span className="admin-code">{item.gold_route}</span></td>
                          <td>{item.source}</td>
                          <td>{item.status}</td>
                          <td className="admin-date-cell">{formatDate(item.created_at, language)}</td>
                          <td>
                            <div className="admin-row-actions">
                              <button type="button" className="btn-primary admin-small-btn" disabled={busyId === item.id} onClick={() => reviewExample(item, 'accept')}>
                                {t('admin.routeAccept')}
                              </button>
                              <button type="button" className="btn-ghost admin-small-btn" disabled={busyId === item.id} onClick={() => reviewExample(item, 'reject')}>
                                {t('admin.routeReject')}
                              </button>
                            </div>
                          </td>
                        </tr>
                      )) : (
                        <tr><td colSpan={6}>{t('admin.routeEmpty')}</td></tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </section>
            )}

            <DictDialog
              kind={draftKind}
              draft={draft}
              groups={draftKind === 'keyword' ? meta.keyword_groups : meta.trigger_groups}
              goldRoutes={meta.gold_routes}
              saving={draftSaving}
              error={draftError}
              onChange={onDraftChange}
              onSubmit={submitDraft}
              onClose={() => setDraft(null)}
            />
          </>
        )}
      </div>
    </AppShell>
  );
}
