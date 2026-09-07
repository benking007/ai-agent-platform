import { useCallback, useEffect, useMemo, useState } from 'react';
import AppShell from '../components/AppShell.jsx';
import {
  modelsApi,
  readCachedUser,
  subagentsAdminApi,
  userApi,
} from '../api/client.js';
import {
  buildSubagentPayload,
  emptySubagentForm,
  formatTraceFileContent,
  subagentItemsFromResponse,
  subagentToForm,
  traceEventsFromResponse,
} from '../lib/subagentAdmin.js';
import { formatUserTime } from '../lib/time.js';
import { useTranslation } from '../lib/i18n.js';
import '../styles/admin.css';
import '../styles/subagents.css';

const JSON_FIELDS = [
  ['tool_whitelist', 5],
  ['tool_groups_override', 5],
  ['token_quota', 4],
  ['fallback_policy', 4],
  ['params_schema', 7],
];

function storedRole() {
  const role = readCachedUser().role;
  return role === 'admin' || role === 'user' ? role : null;
}

function modelOptions(payload) {
  const items = Array.isArray(payload) ? payload : payload?.items;
  if (!Array.isArray(items)) return [];
  return items
    .filter((item) => item && item.enabled !== false && item.enabled !== 0)
    .map((item) => ({ value: String(item.key || item.id || ''), label: String(item.name || item.key || item.id || '') }))
    .filter((item) => item.value);
}

function errorKey(field, code) {
  if (field === 'name') return 'admin.subagentNameError';
  if (field === 'display_name') return 'admin.subagentDisplayNameError';
  if (field === 'description' && code === 'description_broad') return 'admin.subagentDescriptionBroad';
  if (field === 'description') return 'admin.subagentDescriptionLength';
  if (field === 'constraint_file') return 'admin.subagentConstraintError';
  if (code === 'string_array_required') return 'admin.subagentJsonArrayError';
  if (code === 'object_required') return 'admin.subagentJsonObjectError';
  if (code === 'integer_range') return field === 'max_react_steps'
    ? 'admin.subagentStepsError'
    : 'admin.subagentTimeoutError';
  return 'admin.subagentJsonError';
}

function FieldError({ field, errors }) {
  const { t } = useTranslation();
  if (!errors[field]) return null;
  return <small className="subagent-field-error">{t(errorKey(field, errors[field]))}</small>;
}

function Switch({ checked, onChange, label }) {
  return (
    <label className="admin-switch">
      <input type="checkbox" checked={checked} aria-label={label} onChange={onChange} />
      <span className="admin-switch-track" aria-hidden="true" />
    </label>
  );
}

function SubagentForm({ form, setForm, errors, models, saving, onSubmit, onClose }) {
  const { t } = useTranslation();
  const set = (field, value) => setForm((current) => ({ ...current, [field]: value }));
  return (
    <form className="admin-form subagent-form" onSubmit={onSubmit} noValidate>
      <div className="admin-form-head">
        <div>
          <p className="admin-kicker">{form.id == null ? 'NEW SPECIALIST' : `SPECIALIST · V${form.version}`}</p>
          <h2>{form.id == null ? t('admin.subagentNew') : t('admin.subagentEdit')}</h2>
        </div>
        <button type="button" className="btn-ghost" onClick={onClose}>{t('common.close')}</button>
      </div>

      <div className="subagent-form-section">
        <h3>{t('admin.subagentIdentity')}</h3>
        <div className="admin-form-grid">
          <label className="field-block">
            <span className="field-label">name</span>
            <input className="input" maxLength="64" value={form.name} placeholder="news_sentinel" onChange={(event) => set('name', event.target.value)} />
            <FieldError field="name" errors={errors} />
          </label>
          <label className="field-block">
            <span className="field-label">display_name</span>
            <input className="input" maxLength="128" value={form.display_name} placeholder={t('admin.subagentDisplayPlaceholder')} onChange={(event) => set('display_name', event.target.value)} />
            <FieldError field="display_name" errors={errors} />
          </label>
          <label className="field-block subagent-field-wide">
            <span className="field-label">description</span>
            <textarea className="input input-area" rows="3" maxLength="512" value={form.description} placeholder={t('admin.subagentDescriptionPlaceholder')} onChange={(event) => set('description', event.target.value)} />
            <small className="admin-field-help">{t('admin.subagentDescriptionHint')}</small>
            <FieldError field="description" errors={errors} />
          </label>
          <label className="field-block">
            <span className="field-label">agent_type</span>
            <select className="input" value="executor" disabled><option value="executor">executor</option></select>
          </label>
          <label className="field-block">
            <span className="field-label">model_alias</span>
            <select className="input" value={form.model_alias} onChange={(event) => set('model_alias', event.target.value)}>
              <option value="">{t('admin.subagentFollowMain')}</option>
              {models.map((model) => <option key={model.value} value={model.value}>{model.label} · {model.value}</option>)}
            </select>
          </label>
        </div>
      </div>

      <div className="subagent-form-section">
        <h3>{t('admin.subagentPromptAndTools')}</h3>
        <div className="admin-form-grid">
          <label className="field-block subagent-field-wide">
            <span className="field-label">constraint_file</span>
            <input className="input" maxLength="255" value={form.constraint_file} placeholder="AGENTS.news_sentinel.md" onChange={(event) => set('constraint_file', event.target.value)} />
            <FieldError field="constraint_file" errors={errors} />
          </label>
          <label className="field-block subagent-field-wide">
            <span className="field-label">prompt_override</span>
            <textarea className="input input-area subagent-code-input" rows="6" maxLength="30000" value={form.prompt_override} placeholder={t('admin.subagentPromptPlaceholder')} onChange={(event) => set('prompt_override', event.target.value)} />
          </label>
          {JSON_FIELDS.map(([field, rows]) => (
            <label key={field} className={`field-block${field === 'params_schema' ? ' subagent-field-wide' : ''}`}>
              <span className="field-label">{field}</span>
              <textarea
                className="input input-area subagent-code-input"
                rows={rows}
                value={form[field]}
                placeholder={field === 'tool_whitelist' ? '["quote_a_realtime"]' : '{}'}
                onChange={(event) => set(field, event.target.value)}
              />
              <FieldError field={field} errors={errors} />
            </label>
          ))}
        </div>
      </div>

      <div className="subagent-form-section">
        <h3>{t('admin.subagentRuntime')}</h3>
        <div className="admin-form-grid">
          <label className="field-block">
            <span className="field-label">max_react_steps</span>
            <input className="input" type="number" min="1" max="100" value={form.max_react_steps} onChange={(event) => set('max_react_steps', event.target.value)} />
            <FieldError field="max_react_steps" errors={errors} />
          </label>
          <label className="field-block">
            <span className="field-label">timeout_seconds</span>
            <input className="input" type="number" min="1" max="3600" value={form.timeout_seconds} onChange={(event) => set('timeout_seconds', event.target.value)} />
            <FieldError field="timeout_seconds" errors={errors} />
          </label>
          <label className="field-block">
            <span className="field-label">audit_level</span>
            <select className="input" value={form.audit_level} onChange={(event) => set('audit_level', event.target.value)}>
              <option value="strict">strict</option><option value="trace">trace</option><option value="summary">summary</option>
            </select>
          </label>
        </div>
        <div className="admin-toggle-grid">
          <div className="admin-toggle-field">
            <div><strong>enabled</strong><small>{t('admin.subagentEnabledHint')}</small></div>
            <Switch checked={form.enabled} label="enabled" onChange={(event) => set('enabled', event.target.checked)} />
          </div>
          <div className="admin-toggle-field">
            <div><strong>readonly</strong><small>{t('admin.subagentReadonlyHint')}</small></div>
            <Switch checked={form.readonly} label="readonly" onChange={(event) => set('readonly', event.target.checked)} />
          </div>
        </div>
      </div>

      <div className="admin-form-actions">
        <button type="button" className="btn-secondary" onClick={onClose}>{t('common.cancel')}</button>
        <button type="submit" className="btn-primary" disabled={saving}>{saving ? t('common.saving') : t('admin.subagentSave')}</button>
      </div>
    </form>
  );
}

function DryRunPreview({ value }) {
  const { t } = useTranslation();
  const preview = value?.result;
  if (!preview) return null;
  return (
    <section className="admin-panel subagent-preview" data-testid="subagent-dry-run-preview">
      <div className="admin-panel-head"><div><h2>{t('admin.subagentDryRunResult')}</h2><p>{value.note}</p></div><span className="admin-badge is-success">{preview.status}</span></div>
      <dl>
        <div><dt>{t('admin.subagentModel')}</dt><dd>{preview.model_alias || t('admin.subagentFollowMain')}</dd></div>
        <div><dt>{t('admin.subagentToolSurface')}</dt><dd>{preview.tools?.join(' · ') || '—'}</dd></div>
        <div><dt>{t('admin.subagentQuota')}</dt><dd><code>{JSON.stringify(preview.token_quota ?? null)}</code></dd></div>
        <div><dt>{t('admin.subagentTimeout')}</dt><dd>{preview.timeout_seconds}s · {preview.max_react_steps} steps</dd></div>
        <div><dt>{t('admin.subagentConstraints')}</dt><dd>{preview.constraint_file || (preview.prompt_override ? t('admin.subagentInlinePrompt') : '—')}</dd></div>
      </dl>
    </section>
  );
}

function VersionPanel({ selected, versions, busy, onReload, onRollback }) {
  const { t, language } = useTranslation();
  if (!selected) return null;
  return (
    <section className="admin-panel subagent-version-panel" data-testid="subagent-version-panel">
      <div className="admin-panel-head">
        <div><h2>{t('admin.subagentVersions')}</h2><p>{t('admin.subagentVersionsHint', { name: selected.display_name })}</p></div>
        <button type="button" className="btn-ghost admin-small-btn" disabled={busy} onClick={onReload}>{t('common.refresh')}</button>
      </div>
      {!versions.length ? <div className="admin-empty">{t('admin.subagentNoVersions')}</div> : (
        <div className="subagent-version-list">
          {versions.map((version) => (
            <div key={version.version} className="subagent-version-row">
              <div><strong>v{version.version}</strong>{version.is_current && <span className="admin-badge is-success">{t('admin.subagentCurrent')}</span>}<p>{version.change_note || '—'} · {version.created_by || '—'} · {formatUserTime(version.created_at, { language, style: 'full' })}</p></div>
              {!version.is_current && <button type="button" className="btn-secondary admin-small-btn" disabled={busy} onClick={() => onRollback(version.version)}>{t('admin.subagentRollback')}</button>}
            </div>
          ))}
        </div>
      )}
    </section>
  );
}

function AuditEvent({ event, traceRef, onOpenFile }) {
  const { t, language } = useTranslation();
  const hasDetail = event.input || event.output || event.text || event.answer || event.error || event.input_ref || event.output_ref;
  return (
    <li className={`subagent-audit-event is-${event.event_type}${event.status ? ` status-${event.status}` : ''}`} data-trace-event={event.event_type}>
      <span className="subagent-audit-dot" aria-hidden="true" />
      <div className="subagent-audit-main">
        <div className="subagent-audit-title"><strong>{event.title}</strong><span>{formatUserTime(event.created_at, { language, style: 'full' })}</span></div>
        <div className="subagent-audit-meta">
          {event.status && <span>{event.status}</span>}
          {event.role && <span>{event.role}</span>}
          {event.duration_ms != null && <span>{event.duration_ms} ms</span>}
          {event.span_trace_id && <code>{event.span_trace_id}</code>}
        </div>
        {hasDetail && (
          <details>
            <summary>{t('admin.subagentAuditDetails')}</summary>
            {event.text && <p>{event.text}</p>}
            {event.input && <><h4>{t('admin.subagentInputPreview')}</h4><pre>{event.input}</pre></>}
            {event.output && <><h4>{t('admin.subagentOutputPreview')}</h4><pre>{event.output}</pre></>}
            {event.answer && <><h4>{t('admin.subagentAnswerPreview')}</h4><pre>{event.answer}</pre></>}
            {event.error && <p className="subagent-audit-error">{event.error}</p>}
            <div className="subagent-audit-files">
              {event.input_ref && <button type="button" className="btn-ghost admin-small-btn" onClick={() => onOpenFile(traceRef, event.input_ref)}>{t('admin.subagentOpenRawInput')}</button>}
              {event.output_ref && <button type="button" className="btn-ghost admin-small-btn" onClick={() => onOpenFile(traceRef, event.output_ref)}>{t('admin.subagentOpenRawOutput')}</button>}
            </div>
          </details>
        )}
      </div>
    </li>
  );
}

function AuditPanel({ trace, loading, error, onSearch, onOpenFile, fileView, onCloseFile }) {
  const { t } = useTranslation();
  const [query, setQuery] = useState('');
  const events = useMemo(() => traceEventsFromResponse(trace), [trace]);
  return (
    <section className="admin-panel subagent-audit-panel" data-testid="subagent-audit-panel">
      <div className="admin-panel-head"><div><h2>{t('admin.subagentAudit')}</h2><p>{t('admin.subagentAuditHint')}</p></div>{trace && <span className="admin-count">{t('common.total', { count: trace.total || events.length })}</span>}</div>
      <form className="subagent-audit-search" onSubmit={(event) => { event.preventDefault(); onSearch(query); }}>
        <input className="input" value={query} minLength="8" placeholder={t('admin.subagentTracePlaceholder')} onChange={(event) => setQuery(event.target.value)} />
        <button type="submit" className="btn-primary" disabled={loading || query.trim().length < 8}>{loading ? t('common.loading') : t('admin.subagentSearchTrace')}</button>
      </form>
      {error && <div className="auth-error subagent-audit-error-banner">{error}</div>}
      {trace && <div className="subagent-audit-summary"><code>{trace.trace_id}</code><span>job · {trace.job_id}</span><span>{trace.trace_file}</span></div>}
      {trace && !events.length && <div className="admin-empty">{t('admin.subagentNoTraceEvents')}</div>}
      {events.length > 0 && <ol className="subagent-audit-timeline">{events.map((event) => <AuditEvent key={event.key} event={event} traceRef={trace.trace_id || trace.job_id} onOpenFile={onOpenFile} />)}</ol>}
      {fileView && (
        <div className="subagent-raw-file" data-testid="subagent-raw-file">
          <div><strong>{fileView.path}</strong><button type="button" className="btn-ghost admin-small-btn" onClick={onCloseFile}>{t('common.close')}</button></div>
          <pre>{fileView.content}</pre>
        </div>
      )}
    </section>
  );
}

export default function SubagentsAdmin() {
  const { t } = useTranslation();
  const [role, setRole] = useState(storedRole);
  const [roleLoading, setRoleLoading] = useState(true);
  const [items, setItems] = useState([]);
  const [models, setModels] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [form, setForm] = useState(null);
  const [formErrors, setFormErrors] = useState({});
  const [saving, setSaving] = useState(false);
  const [busyId, setBusyId] = useState(null);
  const [selected, setSelected] = useState(null);
  const [versions, setVersions] = useState([]);
  const [dryRun, setDryRun] = useState(null);
  const [view, setView] = useState('registry');
  const [trace, setTrace] = useState(null);
  const [traceLoading, setTraceLoading] = useState(false);
  const [traceError, setTraceError] = useState('');
  const [fileView, setFileView] = useState(null);

  const loadItems = useCallback(async () => {
    setLoading(true); setError('');
    try {
      const [subagentPayload, modelPayload] = await Promise.all([subagentsAdminApi.list(), modelsApi.list()]);
      setItems(subagentItemsFromResponse(subagentPayload));
      setModels(modelOptions(modelPayload));
    } catch (loadError) {
      setError(loadError.message || t('admin.subagentLoadFailed'));
    } finally { setLoading(false); }
  }, [t]);

  useEffect(() => {
    let cancelled = false;
    userApi.me().then((user) => { if (!cancelled) setRole(user.role === 'admin' ? 'admin' : 'user'); })
      .catch(() => { if (!cancelled) setRole(storedRole() || 'user'); })
      .finally(() => { if (!cancelled) setRoleLoading(false); });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => { if (!roleLoading && role === 'admin') loadItems(); }, [loadItems, role, roleLoading]);

  const refreshSelected = (saved) => {
    setItems((current) => current.map((item) => (item.id === saved.id ? saved : item)));
    setSelected(saved); setForm(subagentToForm(saved));
  };

  const submit = async (event) => {
    event.preventDefault();
    const built = buildSubagentPayload(form);
    setFormErrors(built.errors);
    if (!built.payload) return;
    setSaving(true); setError(''); setNotice('');
    try {
      const saved = form.id == null
        ? await subagentsAdminApi.create({ ...built.payload, change_note: t('admin.subagentCreatedNote') })
        : await subagentsAdminApi.update(form.id, { ...built.payload, expected_version: form.version, change_note: t('admin.subagentUpdatedNote') });
      if (form.id == null) setItems((current) => [...current, saved]); else refreshSelected(saved);
      setSelected(saved); setForm(subagentToForm(saved)); setNotice(t(form.id == null ? 'admin.subagentCreated' : 'admin.subagentSaved'));
      setVersions([]); setDryRun(null);
    } catch (saveError) { setError(saveError.message || t('admin.subagentSaveFailed')); }
    finally { setSaving(false); }
  };

  const toggle = async (item) => {
    if (!window.confirm(t(item.enabled ? 'admin.subagentDisableConfirm' : 'admin.subagentEnableConfirm', { name: item.display_name }))) return;
    setBusyId(item.id); setError('');
    try { const saved = await subagentsAdminApi.setEnabled(item.id, !item.enabled, item.version); refreshSelected(saved); setNotice(t(item.enabled ? 'admin.subagentDisabled' : 'admin.subagentEnabled')); }
    catch (toggleError) { setError(toggleError.message || t('admin.subagentToggleFailed')); }
    finally { setBusyId(null); }
  };

  const remove = async (item) => {
    if (!window.confirm(t('admin.subagentDeleteConfirm', { name: item.display_name }))) return;
    setBusyId(item.id); setError('');
    try { const response = await subagentsAdminApi.remove(item.id, item.version); const saved = response.subagent; refreshSelected(saved); setNotice(t('admin.subagentDeleted')); }
    catch (deleteError) { setError(deleteError.message || t('admin.subagentDeleteFailed')); }
    finally { setBusyId(null); }
  };

  const loadVersions = async (item = selected) => {
    if (!item) return;
    setBusyId(item.id); setError('');
    try { const response = await subagentsAdminApi.versions(item.id); setVersions(Array.isArray(response?.versions) ? response.versions : []); setSelected(item); }
    catch (versionError) { setError(versionError.message || t('admin.subagentVersionsFailed')); }
    finally { setBusyId(null); }
  };

  const rollback = async (version) => {
    if (!selected || !window.confirm(t('admin.subagentRollbackConfirm', { version }))) return;
    setBusyId(selected.id); setError('');
    try { const response = await subagentsAdminApi.rollback(selected.id, version, selected.version); refreshSelected(response.subagent); setNotice(t('admin.subagentRolledBack', { version })); await loadVersions(response.subagent); }
    catch (rollbackError) { setError(rollbackError.message || t('admin.subagentRollbackFailed')); setBusyId(null); }
  };

  const runDry = async (item) => {
    setBusyId(item.id); setError(''); setDryRun(null);
    try { setDryRun(await subagentsAdminApi.dryRun(item.id)); setSelected(item); }
    catch (dryError) { setError(dryError.message || t('admin.subagentDryRunFailed')); }
    finally { setBusyId(null); }
  };

  const searchTrace = async (ref) => {
    setTraceLoading(true); setTraceError(''); setTrace(null); setFileView(null);
    try { setTrace(await subagentsAdminApi.trace(ref.trim())); }
    catch (traceLoadError) { setTraceError(traceLoadError.message || t('admin.subagentTraceFailed')); }
    finally { setTraceLoading(false); }
  };

  const openFile = async (ref, path) => {
    setTraceError('');
    try { const content = await subagentsAdminApi.traceFile(ref, path); setFileView({ path, content: formatTraceFileContent(content) }); }
    catch (fileError) { setTraceError(fileError.message || t('admin.subagentTraceFileFailed')); }
  };

  return (
    <AppShell>
      <div className="admin-page page-wrap">
        {roleLoading ? <div className="admin-state">{t('admin.checkingAdmin')}</div> : role !== 'admin' ? (
          <section className="admin-access-denied"><p className="admin-kicker">ADMIN ONLY</p><h1 className="page-title">{t('admin.subagentAccessDenied')}</h1><p>{t('admin.subagentAdminOnly')}</p></section>
        ) : (
          <>
            <header className="admin-page-head">
              <div><p className="admin-kicker">SUBAGENT REGISTRY</p><h1 className="page-title">{t('admin.subagents')}</h1><p className="page-sub">{t('admin.subagentsSubtitle')}</p></div>
              {view === 'registry' && <button type="button" className="btn-primary" onClick={() => { setForm(emptySubagentForm()); setFormErrors({}); setSelected(null); }}>{t('admin.subagentNew')}</button>}
            </header>
            <div className="subagent-view-tabs" role="tablist">
              <button type="button" role="tab" aria-selected={view === 'registry'} className={view === 'registry' ? 'is-active' : ''} onClick={() => setView('registry')}>{t('admin.subagentRegistry')}</button>
              <button type="button" role="tab" aria-selected={view === 'audit'} className={view === 'audit' ? 'is-active' : ''} onClick={() => setView('audit')}>{t('admin.subagentAudit')}</button>
            </div>
            {notice && <div className="admin-notice">{notice}</div>}
            {error && <div className="auth-error admin-list-error">{error}</div>}
            {view === 'audit' ? (
              <AuditPanel trace={trace} loading={traceLoading} error={traceError} onSearch={searchTrace} onOpenFile={openFile} fileView={fileView} onCloseFile={() => setFileView(null)} />
            ) : (
              <>
                <div className="subagent-admin-layout">
                  <section className="admin-panel">
                    <div className="admin-panel-head"><div><h2>{t('admin.subagentList')}</h2><p>{t('admin.subagentListHint')}</p></div><span className="admin-count">{items.length}</span></div>
                    {loading ? <div className="admin-state">{t('common.loading')}</div> : !items.length ? <div className="admin-empty">{t('admin.subagentEmpty')}</div> : (
                      <div className="admin-table-wrap"><table className="admin-table subagent-table"><thead><tr><th>{t('admin.subagentName')}</th><th>{t('admin.subagentResponsibility')}</th><th>{t('admin.subagentModel')}</th><th>{t('admin.subagentToolSurface')}</th><th>{t('admin.subagentRecentTrace')}</th><th>{t('admin.actions')}</th></tr></thead><tbody>
                        {items.map((item) => <tr key={item.id} className={selected?.id === item.id ? 'is-selected' : ''}>
                          <td><div className="admin-primary-cell">{item.display_name}</div><code className="admin-code">{item.name}</code><div className="admin-badge-row admin-row-note"><span className={`admin-badge ${item.enabled ? 'is-success' : 'is-muted'}`}>{item.enabled ? t('settings.enabled') : t('settings.disabled')}</span><span className="admin-badge is-muted">v{item.version}</span></div></td>
                          <td><p className="subagent-description">{item.description}</p></td>
                          <td>{item.model_alias || t('admin.subagentFollowMain')}</td>
                          <td><div className="subagent-tools-summary">{item.resolved_tools.slice(0, 3).map((tool) => <code key={tool}>{tool}</code>)}{item.resolved_tools.length > 3 && <span>+{item.resolved_tools.length - 3}</span>}{!item.resolved_tools.length && '—'}</div></td>
                          <td><span className="admin-number-cell">{item.run_stats?.trace_count ?? 0}</span>{item.run_stats?.last_trace_id && <code className="admin-code">{item.run_stats.last_trace_id}</code>}</td>
                          <td><div className="admin-row-actions subagent-row-actions"><button type="button" className="btn-secondary admin-small-btn" onClick={() => { setSelected(item); setForm(subagentToForm(item)); setFormErrors({}); setDryRun(null); }}>{t('common.edit')}</button><button type="button" className="btn-ghost admin-small-btn" disabled={busyId === item.id} onClick={() => toggle(item)}>{item.enabled ? t('common.disable') : t('common.enable')}</button><button type="button" className="btn-ghost admin-small-btn" disabled={busyId === item.id} onClick={() => loadVersions(item)}>{t('admin.subagentVersions')}</button><button type="button" className="btn-ghost admin-small-btn" disabled={busyId === item.id || !item.enabled} onClick={() => runDry(item)}>{t('admin.subagentDryRun')}</button><button type="button" className="btn-danger admin-small-btn" disabled={busyId === item.id} onClick={() => remove(item)}>{t('common.delete')}</button></div></td>
                        </tr>)}
                      </tbody></table></div>
                    )}
                  </section>
                  {form && <section className="admin-panel subagent-editor-panel"><SubagentForm form={form} setForm={setForm} errors={formErrors} models={models} saving={saving} onSubmit={submit} onClose={() => { setForm(null); setFormErrors({}); }} /></section>}
                </div>
                <DryRunPreview value={dryRun} />
                <VersionPanel selected={selected} versions={versions} busy={busyId === selected?.id} onReload={() => loadVersions()} onRollback={rollback} />
              </>
            )}
          </>
        )}
      </div>
    </AppShell>
  );
}
