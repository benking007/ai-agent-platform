import { useCallback, useEffect, useRef, useState } from 'react';
import './styles.css';
import BotAssignment from './BotAssignment.jsx';

import { toolGroup, splitTools, draftContent, skillError } from './utils.js';

export function ReviewReport({ version, t }) {
  const report = version?.report;
  return <div className="skill-review-report">
    <span className={`skill-status ${version?.status || ''}`}>{t(`skills.status.${version?.status || 'draft'}`)}</span>
    {version?.status === 'manual' ? <p>{t('skills.manualHint')}</p> : null}
    {!['passed', 'blocked', 'manual'].includes(version?.status) ? <p>{t('skills.notReviewed')}</p> : null}
    {report?.findings?.length ? <ul>{report.findings.map((finding, i) => <li key={i}><strong>{t(`skills.${finding.code}`) === `skills.${finding.code}` ? finding.code : t(`skills.${finding.code}`)}</strong><small>{finding.file}{finding.line ? `:${finding.line}` : ''}</small>{finding.reason ? <p>{finding.reason}</p> : null}{finding.path || finding.url ? <code>{finding.path || finding.url}</code> : null}</li>)}</ul> : version?.status === 'passed' ? <p>{t('skills.noFindings')}</p> : null}
    {version?.content_hash ? <small className="skill-hash">{t('skills.hash')}: {version.content_hash}</small> : null}
  </div>;
}
export default function SkillWorkbench({ api, t, admin = false, onChanged = () => {}, onDirtyChange }) {
  const [items, setItems] = useState(null), [detail, setDetail] = useState(null), [versionId, setVersionId] = useState('');
  const [tab, setTab] = useState('instructions'), [files, setFiles] = useState({}), [filename, setFilename] = useState('SKILL.md');
  const [tools, setTools] = useState(''), [saved, setSaved] = useState(''), [assignmentDirty, setAssignmentDirty] = useState(false);
  const [form, setForm] = useState(null), [name, setName] = useState(''), [description, setDescription] = useState(''), [prompt, setPrompt] = useState('');
  const [error, setError] = useState(null), [notice, setNotice] = useState(''), [busy, setBusy] = useState(false), [deleting, setDeleting] = useState(false);
  const [policy, setPolicy] = useState(null), [inherit, setInherit] = useState(true), [grants, setGrants] = useState([]);
  const generation = useRef(0), alive = useRef(true), upload = useRef(null), detailRef = useRef(null), dirtyRef = useRef(false);
  const version = detail?.versions.find((row) => row.id === versionId);
  const draftDirty = JSON.stringify([files, splitTools(tools)]) !== saved;
  const dirty = draftDirty || assignmentDirty;
  dirtyRef.current = Boolean(detail && dirty); detailRef.current = detail;
  useEffect(() => { onDirtyChange?.(Boolean(detail && dirty)); }, [detail, dirty, onDirtyChange]);
  useEffect(() => { alive.current = true; return () => { alive.current = false; generation.current += 1; }; }, []);
  function adopt(next, id) {
    setDetail(next); const v = next.versions.find((row) => row.id === id) || next.versions[0];
    setVersionId(v?.id || ''); setFiles(v?.files || {}); setTools((v?.required_tools || []).join(', '));
    setSaved(JSON.stringify([v?.files || {}, v?.required_tools || []])); setFilename('SKILL.md'); setAssignmentDirty(false); setForm(null); setDeleting(false);
  }
  const refresh = useCallback(async (signal) => {
    const data = await api.list(signal); if (alive.current) setItems(data.items || []);
    return data;
  }, [api]);
  useEffect(() => {
    const controller = new AbortController();
    refresh(controller.signal).catch((err) => { if (!controller.signal.aborted) setError(err); });
    if (!admin) api.policy(controller.signal).then((data) => { if (!controller.signal.aborted) { setPolicy(data); setInherit(data.inherit); setGrants(data.allowed_tools || data.options.map((o) => o.name)); } }).catch((err) => { if (!controller.signal.aborted) setError(err); });
    return () => controller.abort();
  }, [api, admin, refresh]);
  useEffect(() => {
    if (!(items || []).some((row) => ['queued', 'reviewing'].includes(row.latest?.status))) return undefined;
    const timer = setInterval(async () => {
      try {
        await refresh();
        const selected = detailRef.current;
        if (selected && !dirtyRef.current) { const updated = await api.detail(selected.id); if (alive.current && detailRef.current?.id === selected.id && !dirtyRef.current) adopt(updated); }
      } catch (err) { if (alive.current) setError(err); }
    }, 4000);
    return () => clearInterval(timer);
  }, [items, api, refresh]);
  async function run(action) {
    if (busy) return;
    setBusy(true); setError(null); setNotice('');
    try { await action(); } catch (err) { if (alive.current) setError(err); }
    finally { if (alive.current) setBusy(false); }
  }
  async function select(id) {
    if (dirtyRef.current && !window.confirm(t('skills.unsaved'))) return;
    const gen = ++generation.current; setError(null);
    try { const data = await api.detail(id); if (alive.current && gen === generation.current) { adopt(data); setTab('instructions'); } } catch (err) { if (alive.current) setError(err); }
  }
  function switchVersion(row) {
    if (dirtyRef.current && !window.confirm(t('skills.unsaved'))) return;
    adopt(detail, row.id); setTab('instructions');
  }
  async function mutated(action, text) {
    await action(); const data = await api.detail(detail.id); if (!alive.current) return;
    adopt(data); await refresh(); onChanged(); setNotice(text || t('skills.saved'));
  }
  const start = (mode) => { if (!dirtyRef.current || window.confirm(t('skills.unsaved'))) { setDetail(null); setAssignmentDirty(false); setForm(mode); setName(''); setDescription(''); setPrompt(''); setError(null); } };
  const options = policy?.options || [];
  const groups = ['data', 'knowledge', 'tasks', 'messaging', 'connections'];
  return <div className="skill-workbench" aria-busy={busy}>
    <p className="skill-intro">{t(admin ? 'skills.sharedIntro' : 'skills.intro')}</p>
    <div className="skill-toolbar">
      {!admin ? <button className="btn-primary" type="button" disabled={busy || !policy?.creator_enabled} onClick={() => start('generate')}>{t('skills.botCreate')}</button> : null}
      <button className="btn-secondary" type="button" disabled={busy} onClick={() => upload.current?.click()}>{t('skills.upload')}</button>
      <button className="btn-secondary" type="button" disabled={busy} onClick={() => start('manual')}>{t('skills.create')}</button>
      {!admin ? <button className="skill-text-button" type="button" disabled={busy} onClick={() => { if (!dirtyRef.current || window.confirm(t('skills.unsaved'))) { setDetail(null); setAssignmentDirty(false); setForm('policy'); } }}>{t('skills.capabilities')}</button> : null}
      <input ref={upload} type="file" accept=".zip,application/zip" aria-label={t('skills.upload')} hidden onChange={(event) => { const file = event.target.files?.[0]; event.target.value = ''; if (file) { if (dirtyRef.current && !window.confirm(t('skills.unsaved'))) return; void run(async () => { const p = await api.upload(file); if (alive.current) adopt(p); await refresh(); }); } }} />
    </div>
    <small className="skill-package-hint">{t('skills.packageHint')}</small>
    {error ? <div className="skill-error" role="alert">{skillError(error, t)} <button type="button" onClick={() => void run(() => refresh())}>{t('skills.retry')}</button></div> : null}
    {notice ? <p className="skill-notice" role="status">{notice}</p> : null}
    <div className="skill-layout">
      <nav className="skill-list" aria-label={t('skills.title')}>
        {items === null ? <div className="skill-skeleton" role="status" aria-label={t('skills.loading')} /> : !items.length ? <p>{t('skills.empty')}</p> : items.map((item) => <button key={item.id} type="button" disabled={busy} aria-current={detail?.id === item.id ? 'true' : undefined} onClick={() => void select(item.id)}><strong>{item.name}</strong><span>{item.description}</span><small>{t(`skills.source.${item.source}`)} · {t(item.enabled ? 'skills.enabled' : 'skills.disabled')}</small><span className={`skill-status ${item.latest?.status}`}>{t(`skills.status.${item.latest?.status || 'draft'}`)}</span>{item.missing_tools?.length ? <small>{t('skills.missing', { tools: item.missing_tools.join(', ') })}</small> : null}</button>)}
      </nav>
      <section className="skill-detail">
        {form === 'manual' ? <form className="skill-form" onSubmit={(event) => { event.preventDefault(); void run(async () => { const content = draftContent(name, description, t('skills.template')); const p = await api.create({ files: { 'SKILL.md': content }, required_tools: [] }); if (alive.current) adopt(p); await refresh(); }); }}><h3>{t('skills.create')}</h3><label>{t('skills.name')}<input value={name} onChange={(e) => setName(e.target.value)} required maxLength={64} pattern="[a-z0-9]+(-[a-z0-9]+)*" /></label><label>{t('skills.description')}<textarea value={description} onChange={(e) => setDescription(e.target.value)} required maxLength={1024} /></label><button className="btn-primary" disabled={busy}>{t('skills.save')}</button></form> : null}
        {form === 'generate' ? <form className="skill-form" onSubmit={(event) => { event.preventDefault(); void run(async () => { const p = await api.generate(prompt); if (alive.current) adopt(p); await refresh(); setNotice(t('skills.reviewQueued')); }); }}><h3>{t('skills.botCreate')}</h3><label>{t('skills.prompt')}<textarea value={prompt} onChange={(e) => setPrompt(e.target.value)} required minLength={5} maxLength={8000} /></label><button className="btn-primary" disabled={busy}>{t(busy ? 'skills.pending' : 'skills.generate')}</button></form> : null}
        {form === 'policy' ? <form className="skill-form" onSubmit={(event) => { event.preventDefault(); void run(async () => { const data = await api.savePolicy({ inherit, allowed_tools: inherit ? [] : grants }); if (alive.current) { setPolicy(data); setNotice(t('skills.saved')); } await refresh(); onChanged(); }); }}><h3>{t('skills.capabilities')}</h3><p>{t('skills.policyIntro')}</p><label className="skill-check"><input type="checkbox" checked={inherit} onChange={(e) => setInherit(e.target.checked)} />{t('skills.inherit')}</label>{!inherit ? groups.map((group) => { const rows = options.filter((o) => toolGroup(o.name) === group); if (!rows.length) return null; return <fieldset key={group}><legend>{t(`skills.group.${group}`)}</legend><label className="skill-check"><input type="checkbox" checked={rows.every((o) => grants.includes(o.name))} onChange={(e) => setGrants((prev) => e.target.checked ? [...new Set([...prev, ...rows.map((o) => o.name)])] : prev.filter((n) => !rows.some((o) => o.name === n)))} />{t(`skills.group.${group}`)}</label><details><summary>{t('skills.tools')}</summary>{rows.map((o) => <label className="skill-check" key={o.name} title={o.description}><input type="checkbox" checked={grants.includes(o.name)} onChange={(e) => setGrants((prev) => e.target.checked ? [...prev, o.name] : prev.filter((n) => n !== o.name))} />{o.name}</label>)}</details></fieldset>; }) : null}<button className="btn-primary" disabled={busy || !policy}>{t('skills.savePolicy')}</button></form> : null}
        {!detail && !form ? <p className="skill-placeholder">{t('skills.choose')}</p> : null}
        {detail && version ? <>
          <header className="skill-detail-heading"><h3>{detail.name}</h3><span>{t(`skills.status.${version.status}`)}</span></header>
          <div className="skill-tabs" role="tablist" aria-label={t('skills.title')}>{['instructions', 'review', 'versions'].map((value) => <button type="button" key={value} role="tab" aria-selected={tab === value} onClick={() => setTab(value)}>{t(`skills.${value}`)}</button>)}</div>
          {tab === 'instructions' ? <div className="skill-form"><label>{t('skills.files')}<select value={filename} onChange={(e) => setFilename(e.target.value)}>{Object.keys(files).map((file) => <option key={file}>{file}</option>)}</select></label><label>{t('skills.body')}<textarea className="skill-code" spellCheck={false} value={files[filename] || ''} onChange={(e) => setFiles((prev) => ({ ...prev, [filename]: e.target.value }))} maxLength={96000} disabled={busy} /></label><label>{t('skills.tools')}<input value={tools} onChange={(e) => setTools(e.target.value)} disabled={busy} /></label></div> : null}
          {tab === 'review' ? <><p>{(version.required_tools || []).join(', ') || t('skills.noTools')}</p><ReviewReport version={version} t={t} /></> : null}
          {tab === 'versions' ? <div className="skill-version-list">{detail.versions.map((row, i) => <button type="button" key={row.id} disabled={busy} onClick={() => switchVersion(row)}><strong>{i === 0 ? t('skills.latest') : row.created_at}</strong><small>{t(`skills.status.${row.status}`)}{detail.active_version === row.id ? ` · ${t('skills.active')}` : ''}</small><code>{row.content_hash.slice(0, 12)}</code></button>)}</div> : null}
          {admin ? <BotAssignment value={detail.assignment} api={api} t={t} busy={busy} onDirtyChange={setAssignmentDirty} onSave={(assignment) => void run(async () => { const data = await api.assign(detail.id, assignment); if (alive.current) { setDetail((prev) => ({ ...prev, assignment: data.assignment })); setAssignmentDirty(false); setNotice(t('skills.saved')); } })} /> : null}
          <footer className="skill-actions"><button type="button" className="btn-secondary" disabled={busy || !draftDirty || assignmentDirty} onClick={() => void run(() => mutated(() => api.edit(detail.id, { files, required_tools: splitTools(tools), base_version: detail.versions[0].id })))}>{t('skills.save')}</button>
            {['draft', 'manual'].includes(version.status) ? <button type="button" className="btn-primary" disabled={busy || dirty} onClick={() => void run(() => mutated(() => api.review(detail.id, version.id), t('skills.reviewQueued')))}>{t('skills.submit')}</button> : null}
            {version.status === 'passed' ? <button type="button" className="btn-primary" disabled={busy || dirty} onClick={() => void run(() => mutated(() => api.activate(detail.id, version.id)))}>{t('skills.enable')}</button> : null}
            {detail.enabled ? <button type="button" className="btn-secondary" disabled={busy || dirty} onClick={() => void run(() => mutated(() => api.disable(detail.id)))}>{t('skills.disable')}</button> : null}
            {api.remove && detail.source !== 'platform' ? <button type="button" className="skill-text-button danger" disabled={busy} onClick={() => setDeleting(true)}>{t('skills.delete')}</button> : null}
          </footer>
          {deleting ? <div className="skill-delete-confirm" role="alert"><p>{t('skills.deleteConfirm')}</p><button type="button" className="btn-secondary" disabled={busy} onClick={() => setDeleting(false)}>{t('skills.cancel')}</button><button type="button" className="btn-primary" disabled={busy} onClick={() => void run(async () => { await api.remove(detail.id); if (alive.current) { setDetail(null); setDeleting(false); } await refresh(); onChanged(); })}>{t('skills.confirm')}</button></div> : null}
        </> : null}
      </section>
    </div>
  </div>;
}
