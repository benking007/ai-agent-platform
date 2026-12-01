import { useEffect, useRef, useState } from 'react';
import { mybotsApi } from '../../api.js';
import { gapContinueRequest, microAppsApi, microCanResume, microCostText, microCandidateRun, microFailureDraft, microGenerationBody, microHasVersion, microIsGenerating, microPassed, microRunIsContinue } from '../../lib/microAppsApi.js';
import { acceptReferenceImages, microEarlyStopCode, MAX_REFERENCE_IMAGES } from '../../lib/microResearchWorkbench.js';
import ErrorNotice from '../../components/ErrorNotice.jsx';
import SettingsModalFrame from '../../components/SettingsModalFrame.jsx';
import { microErrorMessage } from './copy.js';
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
  const [tab, setTab] = useState('research');
  const [images, setImages] = useState([]);
  const [imageHint, setImageHint] = useState('');
  const alive = useRef(true);
  const locked = useRef(false);
  const promptRef = useRef(null);
  const fileRef = useRef(null);
  const chatRef = useRef(null);
  const imagesRef = useRef([]);
  imagesRef.current = images;
  const generating = microIsGenerating(run);
  const passed = microPassed(run);
  const previewCandidate = passed ? run : candidate;
  const busy = Boolean(busyAction);
  useEffect(() => { alive.current = true; return () => { alive.current = false; imagesRef.current.forEach((item) => URL.revokeObjectURL(item.url)); }; }, []);
  useEffect(() => {
    const node = chatRef.current;
    if (!node || tab !== 'research') return;
    node.scrollTop = node.scrollHeight;
  }, [run?.progress?.length, run?.status, tab]);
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

  async function uploadedAttachments() {
    const pending = imagesRef.current.filter((item) => item.file);
    if (!pending.length) return [];
    const selectedBot = Number(app?.bot_id ?? botId);
    if (!Number.isSafeInteger(selectedBot) || selectedBot <= 0) throw new Error(copy.imageBot);
    const attachments = [];
    for (const item of pending) {
      if (!item.uploaded) {
        const saved = await mybotsApi.upload(selectedBot, item.file);
        const fileId = String(saved?.file_id || '').trim();
        if (!fileId) throw new Error(copy.imageUpload);
        item.uploaded = { id: fileId, kind: 'image', name: item.name };
      }
      attachments.push(item.uploaded);
    }
    return attachments;
  }

  async function generate(event, { restart = false } = {}) {
    event?.preventDefault();
    const draft = microFailureDraft(run);
    const editCandidate = !restart && (passed || Boolean(baseRunId) || Boolean(candidate));
    const request = microGenerationBody(prompt, { continueEdit: continuing || editCandidate, baseRunId: editCandidate ? (passed ? runId(run) : baseRunId || runId(candidate)) : undefined, baseVersion: !editCandidate && continuing ? baseVersion : undefined, restart: Boolean(restart && draft) });
    if (!request || locked.current || generating || blockedApp) return;
    locked.current = true; setBusyAction('generate'); setError(null); setDiscardConfirm(false);
    let current = app;
    try {
      const attachments = await uploadedAttachments();
      const body = attachments.length ? { ...request, attachments } : request;
      if (!current) {
        const selectedBot = Number(botId);
        const createBody = { ...body };
        delete createBody.attachments;
        current = await microAppsApi.create({ ...createBody, title: prompt.trim().split('\n')[0].slice(0, 40), ...(Number.isSafeInteger(selectedBot) && selectedBot > 0 ? { bot_id: selectedBot } : {}) });
        if (alive.current) setApp(current);
      }
      const result = await microAppsApi.generate(appId(current), body);
      if (alive.current) { const next = result.run || result; setRun(next); setApp((current) => ({ ...current, latest_run: next })); setPollError(null); setBaseRunId(null); if (editCandidate) setContinuing(true); clearImages(); }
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
      const preset = Array.isArray(request.attachments) && request.attachments.length ? request.attachments : null;
      const attachments = preset ?? await uploadedAttachments();
      const body = preset ? request : (attachments.length ? { ...request, attachments } : request);
      if (!current) {
        const selectedBot = Number(botId);
        const createBody = { ...body };
        delete createBody.attachments;
        current = await microAppsApi.create({ ...createBody, title: prompt.trim().split('\n')[0].slice(0, 40), ...(Number.isSafeInteger(selectedBot) && selectedBot > 0 ? { bot_id: selectedBot } : {}) });
        if (alive.current) setApp(current);
      }
      const result = await microAppsApi.generate(appId(current), body);
      if (alive.current) { const next = result.run || result; setRun(next); setApp((current) => ({ ...current, latest_run: next })); setPollError(null); setBaseRunId(null); if (request.instruction) setContinuing(true); clearImages(); }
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

  async function continueFromGaps() {
    if (locked.current || generating || blockedApp) return;
    const fields = { typed: prompt, appPrompt: app?.prompt, runPrompt: run?.prompt };
    if (!gapContinueRequest(fields)) return;
    locked.current = true; setBusyAction('generate'); setError(null); setDiscardConfirm(false);
    let attachments = [];
    try {
      attachments = await uploadedAttachments();
    } catch (failure) {
      locked.current = false;
      if (alive.current) { setError(failure); setBusyAction(''); }
      return;
    }
    locked.current = false;
    if (!alive.current) return;
    const request = gapContinueRequest({ ...fields, attachments });
    if (!request) { if (alive.current) setBusyAction(''); return; }
    return submitGeneration(request);
  }

  function restartFresh() {
    const text = prompt.trim() || app?.prompt || run?.prompt || '';
    return submitGeneration(microGenerationBody(text, { restart: true }));
  }

  function clearImages() {
    imagesRef.current.forEach((item) => URL.revokeObjectURL(item.url));
    imagesRef.current = [];
    setImages([]);
    setImageHint('');
  }

  function addImages(list) {
    const { accepted, rejected } = acceptReferenceImages(list, imagesRef.current.length);
    setImageHint(rejected === 'limit' ? copy.imageLimit.replace('{count}', String(MAX_REFERENCE_IMAGES)) : rejected === 'type' ? copy.imageType : rejected === 'size' ? copy.imageSize : '');
    if (!accepted.length) return;
    const next = accepted.map((file, index) => ({
      id: `${file.name || 'image'}-${file.size}-${file.lastModified || index}-${Math.random().toString(36).slice(2, 8)}`,
      name: file.name || copy.pastedImage,
      file,
      url: URL.createObjectURL(file),
    }));
    setImages((current) => [...current, ...next]);
  }

  function removeImage(id) {
    setImages((current) => {
      const target = current.find((item) => item.id === id);
      if (target) URL.revokeObjectURL(target.url);
      return current.filter((item) => item.id !== id);
    });
    setImageHint('');
  }

  function onPasteImage(event) {
    const data = event.clipboardData;
    if (!data || generating || busy) return;
    const files = [];
    for (const item of Array.from(data.items || [])) {
      if (item.kind === 'file' && String(item.type || '').startsWith('image/')) {
        const file = item.getAsFile();
        if (file) files.push(file);
      }
    }
    if (!files.length) {
      for (const file of Array.from(data.files || [])) {
        if (String(file.type || '').startsWith('image/')) files.push(file);
      }
    }
    if (!files.length) return;
    event.preventDefault();
    addImages(files);
    const text = data.getData('text/plain');
    if (!text) return;
    const node = promptRef.current;
    const start = node?.selectionStart ?? prompt.length;
    const end = node?.selectionEnd ?? start;
    setPrompt((prompt.slice(0, start) + text + prompt.slice(end)).slice(0, 8000));
  }

  function continueEarlyStop() {
    const text = prompt.trim() || String(run?.prompt || app?.prompt || '').trim();
    if (!text) return;
    return submitGeneration(microGenerationBody(text, {}));
  }

  function onTabKey(event) {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    event.preventDefault();
    const next = tab === 'research' ? 'preview' : 'research';
    setTab(next);
    document.getElementById(next === 'research' ? 'micro-tab-research' : 'micro-tab-preview')?.focus();
  }

  const editMode = continuing || passed;
  const title = editMode ? copy.modifyTitle : initial ? copy.regenerateTitle : copy.editTitle;
  const spoken = String(run?.prompt || '').trim();
  const showSpoken = Boolean(spoken && spoken !== prompt.trim());
  const noPreview = !previewCandidate && Boolean(run) && !generating && ['failed', 'stopped'].includes(run.status);
  const earlyStopCode = microEarlyStopCode(run);
  const earlyStopReason = earlyStopCode ? microErrorMessage(earlyStopCode, copy) : '';
  const canContinueEarlyStop = Boolean(prompt.trim() || String(run?.prompt || app?.prompt || '').trim());
  return <SettingsModalFrame title={title} closeLabel={copy.close} className="micro-layer micro-editor-layer micro-workbench-layer" onClose={onClose} busy={busy}>
    <div className="micro-workbench-shell">
      <div className="micro-workbench-tabs" role="tablist" aria-label={copy.workbenchTabs} onKeyDown={onTabKey}>
        <button type="button" role="tab" id="micro-tab-research" aria-controls="micro-panel-research" aria-selected={tab === 'research'} tabIndex={tab === 'research' ? 0 : -1} onClick={() => setTab('research')}>{copy.tabResearch}</button>
        <button type="button" role="tab" id="micro-tab-preview" aria-controls="micro-panel-preview" aria-selected={tab === 'preview'} tabIndex={tab === 'preview' ? 0 : -1} onClick={() => setTab('preview')}>{copy.tabPreview}</button>
      </div>
      <div className="micro-workbench">
      <form id="micro-panel-research" role="tabpanel" aria-labelledby="micro-tab-research" hidden={tab !== 'research'} className="micro-editor" onSubmit={generate}>
        <div className="micro-chat" ref={chatRef}>
          {!run && <div className="micro-chat-empty"><h3>{copy.chatEmptyTitle}</h3><p>{copy.chatEmpty}</p></div>}
          {showSpoken && <article className="micro-chat-user"><p>{spoken}</p></article>}
          {editMode && <p className="micro-help">{passed ? copy.modifyCandidateHelp : copy.modifyHelp}</p>}
          <p className="micro-help">{copy.permission}</p>
          {run && <div className="micro-process-block"><h3 className="micro-process-title">{copy.processTitle}</h3><RunStatus run={run} copy={copy} /></div>}
          {pollError && <ErrorNotice error={pollError} onRetry={() => setPollAttempt((value) => value + 1)} />}
          {error && <ErrorNotice error={error} onDismiss={() => setError(null)} />}
          {discardConfirm && <div className="micro-inline-confirm" role="alert"><p>{copy.discardBody}</p><div className="micro-button-row"><button type="button" className="micro-button" onClick={() => setDiscardConfirm(false)} disabled={busy}>{copy.cancel}</button><button type="button" className="micro-button danger-text" onClick={() => stopOrDiscard(true)} disabled={busy}>{copy.confirmDiscard}</button></div></div>}
          {appId(app) && microHasVersion(app) && <EditHistory id={appId(app)} copy={copy} />}
        </div>
        <div className="micro-composer">
          {earlyStopReason && <section className="micro-early-stop" role="region" aria-labelledby="micro-early-stop-title">
            <p className="micro-early-stop-kicker">{copy.earlyStopKicker}</p>
            <h3 id="micro-early-stop-title">{copy.earlyStopTitle}</h3>
            <p className="micro-early-stop-reason">{earlyStopReason}</p>
            <p className="micro-help">{copy.earlyStopHint}</p>
            <div className="micro-button-row">
              <button className="micro-button primary" type="button" disabled={busy || !canContinueEarlyStop} onClick={continueEarlyStop}>{busyAction === 'generate' ? copy.generating : copy.earlyStopContinue}</button>
              <button className="micro-button" type="button" disabled={busy} onClick={onClose}>{copy.close}</button>
            </div>
          </section>}
          <label className="micro-prompt-label" htmlFor="micro-prompt">{editMode ? copy.modifyPrompt : copy.prompt}</label>
          <div className="micro-composer-box">
            {images.length > 0 && <ul className="micro-composer-images">
              {images.map((image) => <li key={image.id}>
                <img src={image.url} alt={image.name} />
                <button type="button" aria-label={`${copy.removeImage} ${image.name}`} onClick={() => removeImage(image.id)}>×</button>
              </li>)}
            </ul>}
            <textarea ref={promptRef} id="micro-prompt" className="micro-prompt" value={prompt} onChange={(event) => setPrompt(event.target.value)} onPaste={onPasteImage} placeholder={editMode ? copy.modifyPlaceholder : copy.placeholder} maxLength={8000} required disabled={generating || busy} autoFocus={!run && tab === 'research'} aria-describedby={imageHint ? 'micro-image-hint' : undefined} />
            <div className="micro-composer-bar">
              <button className="micro-icon-button micro-attach" type="button" aria-label={copy.attachImage} title={copy.attachImage} disabled={generating || busy || images.length >= MAX_REFERENCE_IMAGES} onClick={() => fileRef.current?.click()}>
                <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true"><rect x="3" y="5" width="18" height="14" rx="2" /><circle cx="9" cy="10" r="1.4" /><path d="m21 15-4.5-4.5L7 20" /></svg>
              </button>
              <input ref={fileRef} type="file" accept="image/png,image/jpeg,image/webp,image/gif" multiple hidden onChange={(event) => { addImages(event.target.files); event.target.value = ''; }} />
              <p className="micro-help micro-image-hint" id="micro-image-hint">{imageHint || copy.imageHint}</p>
            </div>
          </div>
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
      <div id="micro-panel-preview" role="tabpanel" aria-labelledby="micro-tab-preview" hidden={tab !== 'preview'} className="micro-preview-panel">
        <ArtifactStage appId={appId(app)} runId={failureDraft ? '' : (previewCandidate ? runId(previewCandidate) : '')} generating={generating} unavailable={noPreview && !failureDraft} copy={copy} draft={failureDraft ? { html: failureDraft.html, manifest: failureDraft.manifest } : null} emptyMessage={noEditablePage ? copy.noEditablePage : ''} />
      </div>
      </div>
    </div>
  </SettingsModalFrame>;
}
