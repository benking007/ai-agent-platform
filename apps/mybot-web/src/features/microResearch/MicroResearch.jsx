import { useCallback, useEffect, useRef, useState } from 'react';
import { microAppsApi, microCandidateRun, microEditorState, microHasVersion, microIsGenerating, microPassed, microPublishedVersion, microShareUrl } from '../../lib/microAppsApi.js';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import ErrorNotice from '../../components/ErrorNotice.jsx';
import SettingsModalFrame from '../../components/SettingsModalFrame.jsx';
import EditHistory from './EditHistory.jsx';
import GenerationDialog, { initialMicroRun } from './GenerationDialog.jsx';
import MicroSandbox from './MicroSandbox.jsx';
import MicroIcon from './MicroIcon.jsx';
import { microCopy } from './copy.js';
import '../../settings.css';
import './microResearch.css';

const appId = (app) => app?.app_id || app?.id;
const runId = (run) => run?.run_id || run?.id;
const rowList = (result) => Array.isArray(result) ? result : result?.items || result?.apps || [];
const unfinishedRun = (run) => microIsGenerating(run) || microPassed(run);

function Badge({ app, copy }) {
  const run = app.latest_run;
  const status = microIsGenerating(run) ? 'generating' : microPassed(run) ? 'passed' : microHasVersion(app) ? (microPublishedVersion(app) === app.latest_version ? 'ready' : 'privateDraft') : run?.status === 'failed' ? 'failed' : 'draft';
  return <span className={`micro-badge micro-badge--${status}`}>{copy[status]}</span>;
}

function Loading({ copy }) {
  return <div className="micro-loading-grid" aria-label={copy.loading} role="status">{[1, 2, 3, 4].map((key) => <div className="micro-skeleton" key={key}><span /><span /><span /></div>)}</div>;
}

function ShareDialog({ app, copy, onClose, onChanged }) {
  const [share, setShare] = useState(app.share || null);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const [copiedUrl, setCopiedUrl] = useState('');
  const [revoked, setRevoked] = useState(false);
  const locked = useRef(false);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const url = microShareUrl(share);
  async function change(action) {
    if (locked.current) return;
    locked.current = true; setBusy(true); setError(null);
    try {
      if (action === 'revoke') { await microAppsApi.revoke(appId(app)); if (alive.current) { setShare(null); setRevoked(true); onChanged(null); } }
      else { const result = await microAppsApi.share(appId(app)); if (alive.current) { setShare(result); setRevoked(false); onChanged(result); } }
    } catch (failure) { if (alive.current) setError(failure); }
    finally { locked.current = false; if (alive.current) setBusy(false); }
  }
  async function copyLink() {
    try { await navigator.clipboard.writeText(url); setCopiedUrl(url); } catch { setError(new Error(copy.linkLabel)); }
  }
  return <SettingsModalFrame title={copy.shareTitle} closeLabel={copy.close} onClose={onClose} busy={busy} className="micro-layer micro-share-layer">
    <p className="micro-description">{copy.shareBody}</p><p className="micro-help">{copy.sharePrivate}</p>
    {error ? <ErrorNotice error={error} onDismiss={() => setError(null)} /> : null}
    {revoked ? <p className="micro-success" role="status">{copy.revokeDone}</p> : null}
    {url ? <div className="micro-share-controls"><label htmlFor="micro-share-link">{copy.linkLabel}</label><input id="micro-share-link" readOnly value={url} onFocus={(event) => event.target.select()} /><div className="micro-button-row"><button type="button" className="micro-button danger-text" onClick={() => change('revoke')} disabled={busy}>{copy.revoke}</button><button type="button" className="micro-button primary" onClick={copyLink} disabled={busy}>{copiedUrl === url ? copy.copied : copy.copy}</button></div></div>
      : <div className="micro-share-create"><button type="button" className="micro-button primary" disabled={busy} onClick={() => change('create')}>{copy.createShare}</button></div>}
  </SettingsModalFrame>;
}

export function MicroRuntime({ app, publicToken, copy, onModify, onClose, onChanged, initialError, standalone = false }) {
  const [runtime, setRuntime] = useState(null);
  const [error, setError] = useState(null);
  const [actionError, setActionError] = useState(initialError || null);
  const [currentApp, setCurrentApp] = useState(app);
  const [selectedVersion, setSelectedVersion] = useState(null);
  const [publishing, setPublishing] = useState(false);
  const [notice, setNotice] = useState('');
  const [attempt, setAttempt] = useState(0);
  const [shareOpen, setShareOpen] = useState(false);
  const [shareState, setShareState] = useState(app?.share || null);
  const mutationLock = useRef(false);
  const alive = useRef(true);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => { setCurrentApp(app); }, [app]);
  useEffect(() => {
    const controller = new AbortController();
    let alive = true;
    setRuntime(null); setError(null);
    const load = publicToken ? microAppsApi.publicRuntime(publicToken, { signal: controller.signal }) : selectedVersion ? microAppsApi.versionRuntime(appId(app), selectedVersion, { signal: controller.signal }) : microAppsApi.runtime(appId(app), { signal: controller.signal });
    load.then((result) => { if (alive) setRuntime(result); }).catch((failure) => { if (alive) setError(failure); });
    return () => { alive = false; controller.abort(); };
  }, [appId(app), app?.latest_version, publicToken, selectedVersion, attempt]);
  // Pin private data access to the previewed immutable version, including its
  // own permissions, even if another browser saves a newer private version.
  const loadData = useCallback((body, options) => publicToken ? microAppsApi.publicData(publicToken, body, options) : microAppsApi.versionData(appId(app), runtime.version, body, options), [appId(app), publicToken, runtime?.version]);
  const refresh = () => setAttempt((value) => value + 1);
  const publishedVersion = microPublishedVersion(currentApp);
  async function publish() {
    if (mutationLock.current || !runtime) return;
    mutationLock.current = true; setPublishing(true); setActionError(null);
    try {
      const result = await microAppsApi.publish(appId(app), runtime.version);
      if (alive.current) { setCurrentApp(result); setNotice(copy.publishDone); onChanged?.(result); }
    } catch (failure) { if (alive.current) setActionError(failure); }
    finally { mutationLock.current = false; if (alive.current) setPublishing(false); }
  }
  async function restore(version) {
    if (mutationLock.current) return;
    mutationLock.current = true; setPublishing(true); setActionError(null);
    try {
      const result = await microAppsApi.rollback(appId(app), version);
      if (alive.current) { setCurrentApp(result); setSelectedVersion(version); setNotice(copy.restoreDone); onChanged?.(result); }
    } finally { mutationLock.current = false; if (alive.current) setPublishing(false); }
  }
  const content = <>
    <div className="micro-runtime-toolbar"><div className="micro-runtime-meta"><strong>{runtime?.title || app?.title || copy.title}</strong>{runtime ? <span>{copy.version} {runtime.version}{!publicToken ? ` · ${runtime.version === publishedVersion ? copy.published : copy.privateDraft}` : ''}</span> : null}</div><div className="micro-runtime-actions">
      <button type="button" className="micro-icon-button" aria-label={copy.refresh} title={copy.refresh} onClick={refresh}><MicroIcon name="refresh" /></button>
      {!publicToken && selectedVersion != null && <button type="button" className="micro-button" onClick={() => setSelectedVersion(null)}>{copy.latestDraft}</button>}
      {!publicToken && onModify && (!selectedVersion || selectedVersion === currentApp?.latest_version) ? <button type="button" className="micro-button" onClick={onModify} disabled={publishing}>{copy.modify}</button> : null}
      {!publicToken && runtime && runtime.version !== publishedVersion && runtime.version === currentApp?.latest_version && <button type="button" className="micro-button primary" onClick={publish} disabled={publishing}>{publishing ? copy.publishing : copy.publishVersion}</button>}
      {!publicToken && publishedVersion > 0 ? <button type="button" className="micro-button" onClick={() => setShareOpen(true)} disabled={publishing}><MicroIcon name="share" size={16} />{copy.share}</button> : null}
    </div></div>
    {!publicToken && <div className="micro-publication-note"><p className="micro-help">{copy.publicationState.replace('{saved}', String(currentApp?.latest_version || 0)).replace('{published}', publishedVersion ? String(publishedVersion) : copy.notPublished)}</p><p className="micro-help">{copy.publishHint}</p></div>}
    {notice && <p className="micro-success micro-runtime-notice" role="status">{notice}</p>}
    {actionError && <><p className="micro-help micro-runtime-notice">{copy.publishRetryHint}</p><ErrorNotice error={actionError} onDismiss={() => setActionError(null)} /></>}
    {!publicToken && <div className="micro-owner-history"><EditHistory id={appId(app)} copy={copy} publishedVersion={publishedVersion} onPreview={(version) => { setSelectedVersion(version); setNotice(''); }} onRestore={restore} /></div>}
    {error ? (publicToken && [400, 404, 410].includes(error.status) ? <div className="micro-empty"><h2>{copy.shareMissing}</h2><p>{copy.shareMissingBody}</p></div> : <ErrorNotice error={error} onRetry={refresh} sessionRecovery={!publicToken} />) : null}
    {!runtime && !error ? <div className="micro-runtime-loading" role="status"><span className="micro-spinner" />{copy.running}</div> : null}
    {runtime ? <MicroSandbox runtime={runtime} loadData={loadData} copy={copy} onEscape={shareOpen ? undefined : onClose} /> : null}
  </>;
  return <>{standalone ? <section className="micro-standalone-runtime">{content}</section> : <SettingsModalFrame title={copy.title} closeLabel={copy.close} onClose={onClose} busy={publishing} className="micro-layer micro-runtime-layer">{content}</SettingsModalFrame>}
    {shareOpen ? <ShareDialog app={{ ...app, share: shareState }} copy={copy} onChanged={setShareState} onClose={() => setShareOpen(false)} /> : null}
  </>;
}

export default function MicroResearch({ botId, focus, onClose }) {
  const { language } = useTranslation();
  const copy = microCopy(language);
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [editor, setEditor] = useState(null);
  const [runtime, setRuntime] = useState(null);
  const [runtimeError, setRuntimeError] = useState(null);
  const [deleting, setDeleting] = useState(null);
  const [deletingBusy, setDeletingBusy] = useState(false);
  const alive = useRef(true);
  const loadingRequest = useRef(0);
  const deleteLock = useRef(false);
  useEffect(() => { alive.current = true; return () => { alive.current = false; loadingRequest.current += 1; }; }, []);
  const load = useCallback(async (initial = false) => {
    const revision = ++loadingRequest.current;
    if (initial) setLoading(true);
    try {
      const result = await microAppsApi.list();
      if (alive.current && revision === loadingRequest.current) { setItems(rowList(result)); setError(null); }
    } catch (failure) { if (alive.current && revision === loadingRequest.current) setError(failure); }
    finally { if (alive.current && revision === loadingRequest.current) setLoading(false); }
  }, []);
  useEffect(() => { void load(true); }, [load]);
  function openEditor(app, mode) {
    setEditor(microEditorState(app, mode));
  }
  const savedAndIdle = (app) => microHasVersion(app) && !unfinishedRun(app.latest_run);
  const focusApplied = useRef(false);
  useEffect(() => {
    if (!focus || focusApplied.current || loading) return;
    focusApplied.current = true;
    if (focus.mode === 'create') { setEditor({ ...microEditorState(null, 'create'), draft: focus.prompt }); return; }
    (async () => {
      let app = items.find((item) => appId(item) === focus.appId);
      if (!app) {
        try { app = await microAppsApi.get(focus.appId); } catch (failure) { if (alive.current) setError(failure); return; }
      }
      if (!alive.current) return;
      if (focus.mode === 'continue' && savedAndIdle(app)) setEditor({ ...microEditorState(app, 'continue'), draft: focus.prompt });
      else if (microHasVersion(app)) setRuntime(app);
      else openEditor(app);
    })();
  }, [focus, loading, items]);
  const activeApp = runtime ? items.find((app) => appId(app) === appId(runtime)) || runtime : null;
  const canModify = activeApp && !microIsGenerating(activeApp.latest_run);
  const anyGenerating = items.some((app) => microIsGenerating(app.latest_run));
  useEffect(() => {
    if (!anyGenerating || editor) return undefined;
    let cancelled = false;
    let timer;
    async function poll() {
      if (!document.hidden) await load();
      if (!cancelled) timer = setTimeout(poll, 3500);
    }
    timer = setTimeout(poll, 3500);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [anyGenerating, editor, load]);

  async function remove() {
    if (deleteLock.current || !deleting) return;
    deleteLock.current = true; setDeletingBusy(true);
    try { await microAppsApi.delete(appId(deleting)); if (alive.current) { setDeleting(null); await load(); } }
    catch (failure) { if (alive.current) { setDeleting(null); setError(failure); } }
    finally { deleteLock.current = false; if (alive.current) setDeletingBusy(false); }
  }

  return <>
    <SettingsModalFrame title={copy.title} closeLabel={copy.close} onClose={onClose} className="micro-layer micro-library-layer">
      <div className="micro-library-intro"><p className="micro-description">{copy.description}</p><button className="micro-button primary" type="button" onClick={() => openEditor(null)}><MicroIcon name="plus" size={17} />{copy.create}</button></div>
      {error ? <ErrorNotice error={error} onRetry={() => load(true)} /> : null}
      {loading ? <Loading copy={copy} /> : !items.length && !error ? <div className="micro-empty"><div className="micro-empty-mark"><MicroIcon size={28} /></div><h3>{copy.empty}</h3><p>{copy.emptyBody}</p></div> : <div className="micro-app-grid">{items.map((app) => <article key={appId(app)} className="micro-app-card">
        <header><span className="micro-app-mark"><MicroIcon size={23} /></span><Badge app={app} copy={copy} /></header>
        <h3>{app.title || copy.title}</h3><p>{app.summary || app.prompt?.slice(0, 120) || copy.description}</p>
        {microHasVersion(app) && <p className="micro-library-version">{copy.publicationState.replace('{saved}', String(app.latest_version)).replace('{published}', microPublishedVersion(app) ? String(microPublishedVersion(app)) : copy.notPublished)}</p>}
        {microHasVersion(app) && app.latest_run?.status === 'failed' ? <span className="micro-draft-note">{copy.newGeneration} · {copy.failed}</span> : null}
        <footer><button type="button" className="micro-button" onClick={() => { setRuntimeError(null); microHasVersion(app) ? setRuntime(app) : openEditor(app); }}>{microHasVersion(app) ? <MicroIcon name="play" size={14} /> : null}{microHasVersion(app) ? copy.open : microCandidateRun(app) ? copy.candidatePreview : copy.continue}</button>
          {savedAndIdle(app) ? <>
            <button type="button" className="micro-text-button" onClick={() => openEditor(app, 'continue')}>{copy.modify}</button>
            <button type="button" className="micro-text-button" onClick={() => openEditor(app, 'regenerate')}>{copy.regenerateTitle}</button>
          </> : null}
          {microHasVersion(app) && (microIsGenerating(app.latest_run) || microCandidateRun(app)) ? <button className="micro-text-button" type="button" onClick={() => openEditor(app)}>{microIsGenerating(app.latest_run) ? copy.generating : copy.candidatePreview}</button> : null}
          <button type="button" className="micro-icon-button micro-delete" aria-label={`${copy.remove}: ${app.title}`} title={copy.remove} onClick={() => setDeleting(app)} disabled={microIsGenerating(app.latest_run)}><MicroIcon name="trash" size={18} /></button>
        </footer>
      </article>)}</div>}
    </SettingsModalFrame>
    {editor ? <GenerationDialog key={`${appId(editor.app) || 'new'}:${editor.mode}:${runId(initialMicroRun(editor.app, editor.mode)) || ''}`} initial={editor.app} mode={editor.mode} baseVersion={editor.baseVersion} draft={editor.draft} botId={botId} copy={copy} onClose={() => { setEditor(null); void load(); }} onChanged={() => { void load(); }} onOpenDraft={openEditor} onSaved={(app, failure) => { setEditor(null); setRuntimeError(failure || null); setRuntime(app); void load(); }} /> : null}
    {activeApp ? <MicroRuntime app={activeApp} copy={copy} initialError={runtimeError} onChanged={(app) => { setRuntime(app); void load(); }} onClose={() => { setRuntime(null); setRuntimeError(null); void load(); }} onModify={canModify ? () => { setRuntime(null); openEditor(activeApp, 'continue'); } : undefined} /> : null}
    {deleting ? <SettingsModalFrame title={copy.removeTitle} closeLabel={copy.close} className="micro-layer micro-confirm-layer" onClose={() => { if (!deletingBusy) setDeleting(null); }} busy={deletingBusy}><p className="micro-description">{copy.removeBody}</p><div className="micro-button-row"><button type="button" className="micro-button" disabled={deletingBusy} onClick={() => setDeleting(null)}>{copy.cancel}</button><button type="button" className="micro-button primary" disabled={deletingBusy} onClick={remove}>{copy.confirmRemove}</button></div></SettingsModalFrame> : null}
  </>;
}
