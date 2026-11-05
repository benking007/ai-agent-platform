import { useCallback, useEffect, useRef, useState } from 'react';
import { microAppsApi, microGenerationBody, microHasVersion, microIsGenerating, microPassed, microRunIsContinue, microShareUrl } from '../../lib/microAppsApi.js';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import ErrorNotice from '../../components/ErrorNotice.jsx';
import SettingsModalFrame from '../../components/SettingsModalFrame.jsx';
import EditHistory from './EditHistory.jsx';
import MicroSandbox from './MicroSandbox.jsx';
import MicroIcon from './MicroIcon.jsx';
import { microCopy, microErrorMessage } from './copy.js';
import '../../settings.css';
import './microResearch.css';

const appId = (app) => app?.app_id || app?.id;
const runId = (run) => run?.run_id || run?.id;
const rowList = (result) => Array.isArray(result) ? result : result?.items || result?.apps || [];
const unfinishedRun = (run) => microIsGenerating(run) || microPassed(run);

function Badge({ app, copy }) {
  const run = app.latest_run;
  const status = microIsGenerating(run) ? 'generating' : microPassed(run) ? 'passed' : microHasVersion(app) ? 'ready' : run?.status === 'failed' ? 'failed' : 'draft';
  return <span className={`micro-badge micro-badge--${status}`}>{copy[status]}</span>;
}

function Loading({ copy }) {
  return <div className="micro-loading-grid" aria-label={copy.loading} role="status">{[1, 2, 3, 4].map((key) => <div className="micro-skeleton" key={key}><span /><span /><span /></div>)}</div>;
}

function RunStatus({ run, copy }) {
  const generating = microIsGenerating(run);
  const passed = microPassed(run) || run?.status === 'published';
  const failed = run?.status === 'failed';
  const continuing = microRunIsContinue(run);
  const entries = Array.isArray(run?.progress) ? run.progress : [];
  const editPlan = continuing ? entries[0]?.edit_plan : null;
  const checks = Array.isArray(run?.self_test?.checks) ? run.self_test.checks : [
    ...(run?.self_test?.test ? [{ name: copy.stepTest, status: run.self_test.test.status, passed: run.self_test.test.passed ?? run.self_test.test.ok }] : []),
    ...(run?.self_test?.visual_qa ? [{ name: copy.stepVisual, status: run.self_test.visual_qa.status, passed: run.self_test.visual_qa.passed ?? run.self_test.visual_qa.ok }] : []),
  ];
  const billing = run?.billing || {};
  const refunded = billing.refunded === true || ['refunded', 'refund_complete'].includes(billing.status) || Number(billing.refunded_points) > 0;
  const nothingCharged = billing.status === 'not_charged' || (Object.hasOwn(billing, 'points') && Number(billing.points) === 0) || (Object.hasOwn(billing, 'charged_points') && Number(billing.charged_points) === 0);
  const stages = [
    ...(continuing ? [['inspect', copy.stepInspect], ['edit', copy.stepEdit]] : [['prepare', copy.stepPrepare], ['generat', copy.stepBuild]]),
    ['test', copy.stepTest], ['visual_qa', copy.stepVisual],
  ];
  const entry = entries.at(-1);
  const latest = String(entry?.stage || entry?.step || '');
  const current = stages.findIndex(([step]) => latest.includes(step) || (step === 'edit' && latest.includes('generat')));
  const pendingTitle = latest === 'refining' ? copy.refining : continuing ? copy.editPending : copy.pending;
  return <section className={`micro-run-state${passed ? ' is-passed' : failed ? ' is-failed' : ''}`} aria-live="polite" aria-busy={generating}>
    <div className="micro-run-heading"><span className={generating ? 'micro-spinner' : 'micro-result-icon'} aria-hidden="true">{generating ? '' : passed ? '✓' : '!'}</span><div><h3>{generating ? pendingTitle : passed ? copy.passedTitle : copy.failedTitle}</h3><p>{generating ? copy.pendingBody : passed ? copy.passedBody : copy.failedBody}</p></div></div>
    {generating ? <ol className="micro-stages" aria-label={continuing ? copy.editSteps : copy.steps}>{stages.map(([step, label], index) => <li key={step} className={index <= Math.max(0, current) ? 'active' : ''}><span />{label}</li>)}</ol> : null}
    {failed ? <><p className="micro-failure-summary">{microErrorMessage(run.error, copy)}</p><p className="micro-refund">{nothingCharged ? copy.refundNone : refunded ? copy.refundDone : copy.refundPending}</p></> : null}
    {editPlan?.diagnosis && Array.isArray(editPlan.steps) ? <details className="micro-log micro-edit-plan">
      <summary>{copy.editPlan}</summary>
      <p>{editPlan.diagnosis}</p>
      <ol>{editPlan.steps.map((step, index) => <li key={index}>{step}</li>)}</ol>
    </details> : null}
    {checks.length ? <details className="micro-log"><summary>{copy.checks}</summary><ul>{checks.map((check, index) => <li key={index}><span aria-hidden="true">{['passed', 'pass', 'green'].includes(check.status) || check.passed === true ? '✓' : '–'}</span> {check.name || check.title || check.message}</li>)}</ul></details> : null}
    {entries.length ? <details className="micro-log"><summary>{copy.progress}</summary><ol>{entries.slice(-30).map((entry, index) => <li key={index}>{entry.stage === 'refining' ? copy.refining : entry.message || entry.step}</li>)}</ol></details> : null}
  </section>;
}

function initialRun(app, mode) {
  const latest = app?.latest_run;
  if (!latest || latest.status === 'published') return null;
  if ((mode === 'continue') !== microRunIsContinue(latest)) return null;
  return latest;
}

function GenerationDialog({ initial, mode = 'create', botId, copy, onClose, onSaved, onChanged, onOpenDraft }) {
  const continuing = mode === 'continue';
  const [app, setApp] = useState(initial || null);
  const [prompt, setPrompt] = useState(continuing ? '' : (initial?.prompt || ''));
  const [run, setRun] = useState(initialRun(initial, mode));
  const [error, setError] = useState(null);
  const [pollError, setPollError] = useState(null);
  const [blockedApp, setBlockedApp] = useState(null);
  const [busy, setBusy] = useState(false);
  const [pollAttempt, setPollAttempt] = useState(0);
  const alive = useRef(true);
  const locked = useRef(false);
  const generating = microIsGenerating(run);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    if (!appId(app) || !runId(run) || !generating) return undefined;
    let cancelled = false;
    let timer;
    const controller = new AbortController();
    const poll = async () => {
      try {
        const result = await microAppsApi.run(appId(app), runId(run), { signal: controller.signal });
        if (cancelled) return;
        const next = result.run || result;
        setRun(next); setPollError(null);
        if (!microIsGenerating(next)) { onChanged(); return; }
        timer = setTimeout(poll, 1800);
      } catch (failure) {
        if (cancelled) return;
        setPollError(failure);
        timer = setTimeout(poll, 5000);
      }
    };
    void poll();
    return () => { cancelled = true; clearTimeout(timer); controller.abort(); };
  }, [appId(app), runId(run), generating, pollAttempt]);

  async function generate(event) {
    event?.preventDefault();
    const request = microGenerationBody(prompt, { continueEdit: continuing });
    if (!request || locked.current || generating || blockedApp) return;
    locked.current = true; setBusy(true); setError(null);
    let current = app;
    try {
      if (continuing) {
        if (!appId(current)) throw Object.assign(new Error(copy.modifyHelp), { status: 409 });
        const result = await microAppsApi.generate(appId(current), request);
        if (alive.current) { setRun(result.run || result); setPollError(null); }
        onChanged();
        return;
      }
      const selectedBot = Number(botId);
      const body = { ...request, ...(Number.isSafeInteger(selectedBot) && selectedBot > 0 ? { bot_id: selectedBot } : {}) };
      if (!current) {
        current = await microAppsApi.create({ ...body, title: prompt.trim().split('\n')[0].slice(0, 40) });
        if (alive.current) setApp(current);
      }
      const result = await microAppsApi.generate(appId(current), request);
      if (alive.current) { setRun(result.run || result); setPollError(null); }
      onChanged();
    } catch (failure) {
      if (alive.current && failure.status === 409 && appId(current)) {
        try {
          const refreshed = await microAppsApi.get(appId(current));
          if (alive.current && unfinishedRun(refreshed.latest_run)) setBlockedApp(refreshed);
          onChanged();
        } catch { /* Keep the original generation error. */ }
      }
      if (alive.current) setError(failure);
    } finally { locked.current = false; if (alive.current) setBusy(false); }
  }

  async function save() {
    if (locked.current || !microPassed(run)) return;
    locked.current = true; setBusy(true); setError(null);
    try {
      const result = await microAppsApi.save(appId(app), runId(run));
      if (alive.current) onSaved(result);
    } catch (failure) { if (alive.current) setError(failure); }
    finally { locked.current = false; if (alive.current) setBusy(false); }
  }

  const title = continuing ? copy.modifyTitle : initial ? copy.regenerateTitle : copy.editTitle;
  const submitLabel = continuing ? copy.modifySubmit : copy.generate;
  return <SettingsModalFrame title={title} closeLabel={copy.close} className="micro-layer micro-editor-layer" onClose={onClose}>
    <form className="micro-editor" onSubmit={generate}>
      <label className="micro-prompt-label" htmlFor="micro-prompt">{continuing ? copy.modifyPrompt : copy.prompt}</label>
      <textarea id="micro-prompt" className="micro-prompt" value={prompt} onChange={(event) => setPrompt(event.target.value)} placeholder={continuing ? copy.modifyPlaceholder : copy.placeholder} maxLength={8000} required disabled={generating || busy} autoFocus={!run} />
      {continuing ? <p className="micro-help">{copy.modifyHelp}</p> : null}
      <p className="micro-help">{copy.permission}</p>
      {continuing && microHasVersion(app) ? <EditHistory id={appId(app)} copy={copy} /> : null}
      {run ? <RunStatus run={run} copy={copy} /> : null}
      {pollError ? <ErrorNotice error={pollError} onRetry={() => setPollAttempt((value) => value + 1)} /> : null}
      {error ? <ErrorNotice error={error} onDismiss={() => setError(null)} /> : null}
      <div className="micro-editor-footer"><p className="micro-help">{copy.cost}</p>
        <div className="micro-button-row"><button className="micro-button" type="button" onClick={onClose}>{copy.close}</button>
          {blockedApp ? <button className="micro-button primary" type="button" onClick={() => onOpenDraft(blockedApp)} disabled={busy}>{copy.openDraft}</button>
            : microPassed(run) ? <button className="micro-button primary" type="button" onClick={save} disabled={busy}>{busy ? copy.saving : copy.save}</button>
            : <button className="micro-button primary" type="submit" disabled={!prompt.trim() || generating || busy}>{busy || generating ? copy.generating : submitLabel}</button>}
        </div>
      </div>
    </form>
  </SettingsModalFrame>;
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

export function MicroRuntime({ app, publicToken, copy, onModify, onClose, standalone = false }) {
  const [runtime, setRuntime] = useState(null);
  const [error, setError] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const [shareOpen, setShareOpen] = useState(false);
  const [shareState, setShareState] = useState(app?.share || null);
  useEffect(() => {
    const controller = new AbortController();
    let alive = true;
    setRuntime(null); setError(null);
    const load = publicToken ? microAppsApi.publicRuntime(publicToken, { signal: controller.signal }) : microAppsApi.runtime(appId(app), { signal: controller.signal });
    load.then((result) => { if (alive) setRuntime(result); }).catch((failure) => { if (alive) setError(failure); });
    return () => { alive = false; controller.abort(); };
  }, [appId(app), publicToken, attempt]);
  const loadData = useCallback((body, options) => publicToken ? microAppsApi.publicData(publicToken, body, options) : microAppsApi.data(appId(app), body, options), [appId(app), publicToken]);
  const refresh = () => setAttempt((value) => value + 1);
  const content = <>
    <div className="micro-runtime-toolbar"><div className="micro-runtime-meta"><strong>{runtime?.title || app?.title || copy.title}</strong>{runtime ? <span>{copy.version} {runtime.version}</span> : null}</div><div className="micro-runtime-actions">
      <button type="button" className="micro-icon-button" aria-label={copy.refresh} title={copy.refresh} onClick={refresh}><MicroIcon name="refresh" /></button>
      {!publicToken && onModify ? <button type="button" className="micro-button" onClick={onModify}>{copy.modify}</button> : null}
      {!publicToken && runtime ? <button type="button" className="micro-button" onClick={() => setShareOpen(true)}><MicroIcon name="share" size={16} />{copy.share}</button> : null}
    </div></div>
    {error ? (publicToken && [400, 404, 410].includes(error.status) ? <div className="micro-empty"><h2>{copy.shareMissing}</h2><p>{copy.shareMissingBody}</p></div> : <ErrorNotice error={error} onRetry={refresh} sessionRecovery={!publicToken} />) : null}
    {!runtime && !error ? <div className="micro-runtime-loading" role="status"><span className="micro-spinner" />{copy.running}</div> : null}
    {runtime ? <MicroSandbox runtime={runtime} loadData={loadData} copy={copy} onEscape={shareOpen ? undefined : onClose} /> : null}
  </>;
  return <>{standalone ? <section className="micro-standalone-runtime">{content}</section> : <SettingsModalFrame title={copy.title} closeLabel={copy.close} onClose={onClose} className="micro-layer micro-runtime-layer">{content}</SettingsModalFrame>}
    {shareOpen ? <ShareDialog app={{ ...app, share: shareState }} copy={copy} onChanged={setShareState} onClose={() => setShareOpen(false)} /> : null}
  </>;
}

export default function MicroResearch({ botId, onClose }) {
  const { language } = useTranslation();
  const copy = microCopy(language);
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [editor, setEditor] = useState(null);
  const [runtime, setRuntime] = useState(null);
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
    const latest = app?.latest_run;
    const resolved = mode || (microRunIsContinue(latest) && latest.status !== 'published' ? 'continue' : (app ? 'regenerate' : 'create'));
    setEditor({ app, mode: resolved });
  }
  const savedAndIdle = (app) => microHasVersion(app) && !unfinishedRun(app.latest_run) && app.latest_run?.status !== 'failed';
  const activeApp = runtime ? items.find((app) => appId(app) === appId(runtime)) || runtime : null;
  const canModify = activeApp && (!unfinishedRun(activeApp.latest_run) || microRunIsContinue(activeApp.latest_run));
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
        {microHasVersion(app) && app.latest_run?.status === 'failed' ? <span className="micro-draft-note">{copy.newGeneration} · {copy.failed}</span> : null}
        <footer><button type="button" className="micro-button" onClick={() => microHasVersion(app) ? setRuntime(app) : openEditor(app)}>{microHasVersion(app) ? <MicroIcon name="play" size={14} /> : null}{microHasVersion(app) ? copy.open : copy.continue}</button>
          {savedAndIdle(app) ? <>
            <button type="button" className="micro-text-button" onClick={() => openEditor(app, 'continue')}>{copy.modify}</button>
            <button type="button" className="micro-text-button" onClick={() => openEditor(app, 'regenerate')}>{copy.regenerateTitle}</button>
          </> : null}
          {microHasVersion(app) && (microIsGenerating(app.latest_run) || microPassed(app.latest_run) || app.latest_run?.status === 'failed') ? <button className="micro-text-button" type="button" onClick={() => openEditor(app)}>{microIsGenerating(app.latest_run) ? copy.generating : microPassed(app.latest_run) ? copy.save : copy.continue}</button> : null}
          <button type="button" className="micro-icon-button micro-delete" aria-label={`${copy.remove}: ${app.title}`} title={copy.remove} onClick={() => setDeleting(app)} disabled={microIsGenerating(app.latest_run)}><MicroIcon name="trash" size={18} /></button>
        </footer>
      </article>)}</div>}
    </SettingsModalFrame>
    {editor ? <GenerationDialog key={`${appId(editor.app) || 'new'}:${editor.mode}:${runId(initialRun(editor.app, editor.mode)) || ''}`} initial={editor.app} mode={editor.mode} botId={botId} copy={copy} onClose={() => { setEditor(null); void load(); }} onChanged={() => { void load(); }} onOpenDraft={openEditor} onSaved={(app) => { setEditor(null); setRuntime(app); void load(); }} /> : null}
    {activeApp ? <MicroRuntime app={activeApp} copy={copy} onClose={() => { setRuntime(null); void load(); }} onModify={canModify ? () => { setRuntime(null); openEditor(activeApp, 'continue'); } : undefined} /> : null}
    {deleting ? <SettingsModalFrame title={copy.removeTitle} closeLabel={copy.close} className="micro-layer micro-confirm-layer" onClose={() => { if (!deletingBusy) setDeleting(null); }} busy={deletingBusy}><p className="micro-description">{copy.removeBody}</p><div className="micro-button-row"><button type="button" className="micro-button" disabled={deletingBusy} onClick={() => setDeleting(null)}>{copy.cancel}</button><button type="button" className="micro-button primary" disabled={deletingBusy} onClick={remove}>{copy.confirmRemove}</button></div></SettingsModalFrame> : null}
  </>;
}
