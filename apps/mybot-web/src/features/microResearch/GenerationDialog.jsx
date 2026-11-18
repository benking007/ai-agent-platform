import { useEffect, useRef, useState } from 'react';
import { microAppsApi, microCanResume, microCostText, microCandidateRun, microFailureDraft, microGenerationBody, microHasVersion, microIsGenerating, microPassed, microRunIsContinue } from '../../lib/microAppsApi.js';
import ErrorNotice from '../../components/ErrorNotice.jsx';
import SettingsModalFrame from '../../components/SettingsModalFrame.jsx';
import ArtifactStage from './ArtifactStage.jsx';
import EditHistory from './EditHistory.jsx';
import RunStatus from './RunEvidence.jsx';

const appId = (app) => app?.app_id || app?.id;
const runId = (run) => run?.run_id || run?.id;
export function initialMicroRun(app, mode) {
  const latest = app?.latest_run;
  if (!latest || ['saved', 'published', 'discarded'].includes(latest.status)) return null;
  if (microPassed(latest)) return latest;
  if (microFailureDraft(latest)) return latest;
  if ((mode === 'continue') !== microRunIsContinue(latest)) return null;
  return latest;
}

export default function GenerationDialog({ initial, mode = 'create', baseVersion, draft, botId, copy, onClose, onSaved, onChanged, onOpenDraft }) {
  const [app, setApp] = useState(initial || null);
  const [continuing, setContinuing] = useState(mode === 'continue');
  const [prompt, setPrompt] = useState(() => draft || (mode === 'continue' || microPassed(initial?.latest_run) ? '' : (initial?.prompt || '')));
  const [run, setRun] = useState(initialMicroRun(initial, mode));
  const [candidate, setCandidate] = useState(() => baseVersion ? null : microCandidateRun(initial));
  const [baseRunId, setBaseRunId] = useState(null);
  const [error, setError] = useState(null);
  const [pollError, setPollError] = useState(null);
  const [blockedApp, setBlockedApp] = useState(null);
  const [busyAction, setBusyAction] = useState('');
  const [discardConfirm, setDiscardConfirm] = useState(false);
  const [pollAttempt, setPollAttempt] = useState(0);
  const [model, setModel] = useState(null);
  const alive = useRef(true);
  const locked = useRef(false);
  const promptRef = useRef(null);
  const generating = microIsGenerating(run);
  const passed = microPassed(run);
  const previewCandidate = passed ? run : candidate;
  const busy = Boolean(busyAction);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  const modelBot = app?.bot_id ?? botId;
  useEffect(() => {
    const controller = new AbortController();
    microAppsApi.generationModel(modelBot, { signal: controller.signal })
      .then((next) => { if (alive.current) setModel(next); })
      .catch(() => { /* fall back to the points copy */ });
    return () => controller.abort();
  }, [modelBot]);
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
        if (!microIsGenerating(next)) { if (microPassed(next)) { setPrompt(''); setCandidate(next); setBaseRunId(runId(next)); setApp((current) => ({ ...current, candidate_run: next, latest_run: next })); } onChanged(); return; }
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

  async function generate(event, { restart = false } = {}) {
    event?.preventDefault();
    const draft = microFailureDraft(run);
    const editCandidate = !restart && (passed || Boolean(baseRunId) || Boolean(candidate));
    const request = microGenerationBody(prompt, { continueEdit: continuing || editCandidate, baseRunId: editCandidate ? (passed ? runId(run) : baseRunId || runId(candidate)) : undefined, baseVersion: !editCandidate && continuing ? baseVersion : undefined, restart: Boolean(restart && draft) });
    if (!request || locked.current || generating || blockedApp) return;
    locked.current = true; setBusyAction('generate'); setError(null); setDiscardConfirm(false);
    let current = app;
    try {
      if (!current) {
        const selectedBot = Number(botId);
        current = await microAppsApi.create({ ...request, title: prompt.trim().split('\n')[0].slice(0, 40), ...(Number.isSafeInteger(selectedBot) && selectedBot > 0 ? { bot_id: selectedBot } : {}) });
        if (alive.current) setApp(current);
      }
      const result = await microAppsApi.generate(appId(current), request);
      if (alive.current) { const next = result.run || result; setRun(next); setApp((current) => ({ ...current, latest_run: next })); setPollError(null); setBaseRunId(null); if (editCandidate) setContinuing(true); }
      onChanged();
    } catch (failure) {
      if (alive.current && failure.status === 409 && appId(current)) {
        try {
          const refreshed = await microAppsApi.get(appId(current));
          if (alive.current && (microIsGenerating(refreshed.latest_run) || microPassed(refreshed.latest_run))) setBlockedApp(refreshed);
          onChanged();
        } catch { /* Keep the original error and the user's instruction. */ }
      }
      if (alive.current) setError(failure);
    } finally { locked.current = false; if (alive.current) setBusyAction(''); }
  }

  async function save(publish = false) {
    if (locked.current || !passed) return;
    locked.current = true; setBusyAction(publish ? 'publish' : 'save'); setError(null);
    try {
      const saved = await microAppsApi.save(appId(app), runId(run));
      if (alive.current) { setApp(saved); setRun(saved.latest_run || { ...run, status: 'saved' }); }
      onChanged();
      // Saving is durable even if publishing fails. The owner runtime then
      // offers an explicit publish retry without regenerating or charging again.
      if (publish) {
        try { const published = await microAppsApi.publish(appId(saved), saved.latest_version); if (alive.current) onSaved(published); }
        catch (failure) { if (alive.current) { setError(failure); onSaved(saved, failure); } }
      } else if (alive.current) onSaved(saved);
    } catch (failure) { if (alive.current) setError(failure); }
    finally { locked.current = false; if (alive.current) setBusyAction(''); }
  }

  async function stopOrDiscard(discard = false) {
    if (locked.current || !runId(run)) return;
    locked.current = true; setBusyAction(discard ? 'discard' : 'stop'); setError(null);
    try {
      const result = discard ? await microAppsApi.discard(appId(app), runId(run)) : await microAppsApi.stop(appId(app), runId(run));
      if (alive.current) { setRun(result.run || result); setBaseRunId(null); setDiscardConfirm(false); }
      onChanged();
      if (discard && alive.current) onClose();
    } catch (failure) { if (alive.current) setError(failure); }
    finally { locked.current = false; if (alive.current) setBusyAction(''); }
  }

  async function resume() {
    if (locked.current || !microCanResume(run)) return;
    locked.current = true; setBusyAction('resume'); setError(null);
    try {
      const result = await microAppsApi.resume(appId(app), runId(run));
      if (alive.current) { setRun(result.run || result); setPollError(null); setPollAttempt((value) => value + 1); }
      onChanged();
    } catch (failure) { if (alive.current) setError(failure); }
    finally { locked.current = false; if (alive.current) setBusyAction(''); }
  }

  const failureDraft = microFailureDraft(run);
  const noEditablePage = run?.status === 'failed' && !failureDraft && ['self_test_failed', 'generation_no_progress'].includes(run?.error);
  async function submitGeneration(request) {
    if (!request || locked.current || generating || blockedApp) return;
    locked.current = true; setBusyAction('generate'); setError(null); setDiscardConfirm(false);
    let current = app;
    try {
      if (!current) {
        const selectedBot = Number(botId);
        current = await microAppsApi.create({ ...request, title: prompt.trim().split('\n')[0].slice(0, 40), ...(Number.isSafeInteger(selectedBot) && selectedBot > 0 ? { bot_id: selectedBot } : {}) });
        if (alive.current) setApp(current);
      }
      const result = await microAppsApi.generate(appId(current), request);
      if (alive.current) { const next = result.run || result; setRun(next); setApp((current) => ({ ...current, latest_run: next })); setPollError(null); setBaseRunId(null); if (request.instruction) setContinuing(true); }
      onChanged();
    } catch (failure) {
      if (alive.current && failure.status === 409 && appId(current)) {
        try {
          const refreshed = await microAppsApi.get(appId(current));
          if (alive.current && (microIsGenerating(refreshed.latest_run) || microPassed(refreshed.latest_run))) setBlockedApp(refreshed);
          onChanged();
        } catch { /* Keep the original error and the user's instruction. */ }
      }
      if (alive.current) setError(failure);
    } finally { locked.current = false; if (alive.current) setBusyAction(''); }
  }

  function continueFromGaps() {
    const text = app?.prompt || run?.prompt || prompt;
    return submitGeneration(microGenerationBody(text, {}));
  }

  function restartFresh() {
    const text = prompt.trim() || app?.prompt || run?.prompt || '';
    return submitGeneration(microGenerationBody(text, { restart: true }));
  }

  const editMode = continuing || passed;
  const title = editMode ? copy.modifyTitle : initial ? copy.regenerateTitle : copy.editTitle;
  const spoken = String(run?.prompt || '').trim();
  const showSpoken = Boolean(spoken && spoken !== prompt.trim());
  const noPreview = !previewCandidate && Boolean(run) && !generating && ['failed', 'stopped'].includes(run.status);
  return <SettingsModalFrame title={title} closeLabel={copy.close} className="micro-layer micro-editor-layer micro-workbench-layer" onClose={onClose} busy={busy}>
    <div className="micro-workbench">
      <form className="micro-editor" onSubmit={generate}>
        <div className="micro-chat">
          {!run && <div className="micro-chat-empty"><h3>{copy.chatEmptyTitle}</h3><p>{copy.chatEmpty}</p></div>}
          {showSpoken && <article className="micro-chat-user"><p>{spoken}</p></article>}
          {editMode && <p className="micro-help">{passed ? copy.modifyCandidateHelp : copy.modifyHelp}</p>}
          <p className="micro-help">{copy.permission}</p>
          {run && <RunStatus run={run} copy={copy} />}
          {pollError && <ErrorNotice error={pollError} onRetry={() => setPollAttempt((value) => value + 1)} />}
          {error && <ErrorNotice error={error} onDismiss={() => setError(null)} />}
          {discardConfirm && <div className="micro-inline-confirm" role="alert"><p>{copy.discardBody}</p><div className="micro-button-row"><button type="button" className="micro-button" onClick={() => setDiscardConfirm(false)} disabled={busy}>{copy.cancel}</button><button type="button" className="micro-button danger-text" onClick={() => stopOrDiscard(true)} disabled={busy}>{copy.confirmDiscard}</button></div></div>}
          {appId(app) && microHasVersion(app) && <EditHistory id={appId(app)} copy={copy} />}
        </div>
        <div className="micro-composer">
          <label className="micro-prompt-label" htmlFor="micro-prompt">{editMode ? copy.modifyPrompt : copy.prompt}</label>
          <textarea ref={promptRef} id="micro-prompt" className="micro-prompt" value={prompt} onChange={(event) => setPrompt(event.target.value)} placeholder={editMode ? copy.modifyPlaceholder : copy.placeholder} maxLength={8000} required disabled={generating || busy} autoFocus={!run} />
          <div className="micro-editor-footer"><p className="micro-help">{passed ? copy.candidateSaveHint : microCostText(copy, model)}</p>
            <div className="micro-button-row">
              {microCanResume(run) && <button className="micro-button primary" type="button" disabled={busy} onClick={resume}>{busyAction === 'resume' ? copy.resumingTask : copy.resumeTask}</button>}
              {!generating && !passed && previewCandidate && <button className="micro-button" type="button" disabled={busy} onClick={() => { setRun(previewCandidate); setBaseRunId(runId(previewCandidate)); setPrompt(''); setError(null); }}>{copy.resumeCandidate}</button>}
              {failureDraft && !generating && <button className="micro-button primary" type="button" disabled={busy} onClick={continueFromGaps}>{copy.continueFromGaps}</button>}
              {failureDraft && !generating && <button className="micro-text-button" type="button" disabled={busy} onClick={restartFresh}>{copy.restartFresh}</button>}
              {generating && <button className="micro-button danger-text" type="button" onClick={() => stopOrDiscard()} disabled={busy}>{busyAction === 'stop' ? copy.stopping : copy.stop}</button>}
              {passed && <button className="micro-text-button danger-text" type="button" onClick={() => setDiscardConfirm(true)} disabled={busy}>{copy.discardCandidate}</button>}
              <button className="micro-button" type="button" onClick={onClose} disabled={busy}>{copy.close}</button>
              {blockedApp ? <button className="micro-button primary" type="button" onClick={() => onOpenDraft(blockedApp)} disabled={busy}>{copy.openDraft}</button>
                : <>
                  {microFailureDraft(run) && !generating && <button className="micro-button" type="button" disabled={!prompt.trim() || busy} onClick={() => generate(null, { restart: true })}>{copy.restartGeneration}</button>}
                  <button className="micro-button" type="submit" disabled={!prompt.trim() || generating || busy}>{busyAction === 'generate' || generating ? copy.generating : microFailureDraft(run) ? copy.continueDraft : editMode ? copy.modifySubmit : copy.generate}</button>
                </>}
            </div>
            {passed && <div className="micro-button-row micro-candidate-decisions"><button className="micro-button" type="button" onClick={() => save()} disabled={busy}>{busyAction === 'save' ? copy.saving : copy.saveDraft}</button><button className="micro-button primary" type="button" onClick={() => save(true)} disabled={busy}>{busyAction === 'publish' ? copy.publishing : copy.publishCandidate}</button></div>}
          </div>
        </div>
      </form>
      <ArtifactStage appId={appId(app)} runId={failureDraft ? '' : (previewCandidate ? runId(previewCandidate) : '')} generating={generating} unavailable={noPreview && !failureDraft} copy={copy} draft={failureDraft ? { html: failureDraft.html, manifest: failureDraft.manifest } : null} emptyMessage={noEditablePage ? copy.noEditablePage : ''} />
    </div>
  </SettingsModalFrame>;
}
