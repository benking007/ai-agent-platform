import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import FeatureDialog from './FeatureDialog.jsx';
import ChannelsDialog from './ChannelsDialog.jsx';
import WorkflowDesigner from './WorkflowDesigner.jsx';
import WorkflowSentinelPanel from './WorkflowSentinelPanel.jsx';
import ScheduleFields from './ScheduleFields.jsx';
import NotifyChannelSelect from './NotifyChannelSelect.jsx';
import { FeatureActions } from './FeatureActions.jsx';
import { editorApi } from '../api/editor.js';
import { useTranslation } from '../lib/i18n.js';
import { buildBotAutomationPatch, hydrateAutomationEditorState } from '../lib/editorState.js';
import { assembleWorkflowPrompt, notifyChannelFromGraph, validateAutomationEditorDraft, validateAutomationEditorState } from '../lib/automationCreatePayload.js';
import { createDefaultWorkflowGraph } from '../lib/workflowGraph.js';
import { bindWorkflowCanvasHost, readWorkflowCanvasHost } from '../lib/workflowCanvasHost.js';
import { isCanvasRunActive, pickLatestRun, runHasArtifact, runRecordId } from '../lib/workflowCanvasRun.js';
import ErrorNotice from '../../../components/ErrorNotice.jsx';
import { BotMarkdown } from '../../../lib/markdown.jsx';

function ArtifactDialog({ api, run, onClose, themeStyle }) {
  const { t } = useTranslation();
  const [preview, setPreview] = useState(null);
  const [error, setError] = useState(null);
  useEffect(() => {
    let cancelled = false;
    api.runDetail(runRecordId(run)).then(async (detail) => {
      const path = detail.report?.path || detail.artifacts?.find((item) => item.path)?.path || '';
      const file = path ? await api.runFile(runRecordId(run), path) : null;
      if (!cancelled) setPreview({ path, text: file?.content || detail.report?.excerpt || '' });
    }).catch((err) => { if (!cancelled) setError(err); });
    return () => { cancelled = true; };
  }, [api, run]);
  return <FeatureDialog title={t('workflowRun.artifactPreview')} onClose={onClose} style={themeStyle} wide>
    {error ? <ErrorNotice error={error} /> : !preview ? <div className="feature-skeleton" role="status" aria-label={t('common.loading')} /> : /\.html?$/i.test(preview.path) ? <iframe className="feature-artifact-frame" title={t('workflowRun.artifactPreview')} sandbox="" srcDoc={preview.text} /> : <BotMarkdown text={preview.text || t('workflowRun.previewEmpty')} />}
  </FeatureDialog>;
}

export default function AutomationEditorDialog({ botId, taskId, onClose, onSaved, themeStyle }) {
  const { t } = useTranslation();
  const api = useMemo(() => editorApi(botId, taskId), [botId, taskId]);
  const [original, setOriginal] = useState(null);
  const [state, setState] = useState(null);
  const [error, setError] = useState(null);
  const [loadError, setLoadError] = useState(null);
  const [attempt, setAttempt] = useState(0);
  const [saving, setSaving] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [channelsOpen, setChannelsOpen] = useState(false);
  const [channelRevision, setChannelRevision] = useState(0);
  const [discard, setDiscard] = useState(false);
  const [running, setRunning] = useState(false);
  const [runPending, setRunPending] = useState(false);
  const [latestRun, setLatestRun] = useState(null);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [scriptFields, setScriptFields] = useState({});
  const snapshot = useRef('');
  const lock = useRef(false);
  const mounted = useRef(false);
  const submittedRun = useRef(null);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; bindWorkflowCanvasHost(); }; }, []);
  useEffect(() => {
    let cancelled = false;
    api.get().then((task) => {
      if (cancelled) return;
      const next = hydrateAutomationEditorState(task);
      setOriginal(task); setState(next); snapshot.current = JSON.stringify(next); setLoadError(null);
    }).catch((err) => { if (!cancelled) setLoadError(err); });
    return () => { cancelled = true; };
  }, [api, attempt]);
  useEffect(() => {
    if (!original) return undefined;
    let cancelled = false;
    let timer;
    async function poll() {
      try {
        const run = pickLatestRun(await api.listRuns());
        if (cancelled) return;
        const submitted = submittedRun.current;
        const waitingForRun = submitted && (!run || String(runRecordId(run)) === submitted.previousId) && Date.now() < submitted.expiresAt;
        if (!waitingForRun) {
          submittedRun.current = null;
          setLatestRun(run);
        }
        const active = waitingForRun || isCanvasRunActive(run);
        setRunning(active);
        if (active) timer = setTimeout(poll, 2500);
      } catch { if (!cancelled && running) timer = setTimeout(poll, 5000); }
    }
    poll();
    return () => { cancelled = true; clearTimeout(timer); };
  }, [api, Boolean(original), running]);
  const patch = (key, value) => setState((current) => ({ ...current, [key]: value }));
  const channelChanged = useCallback(() => setChannelRevision((n) => n + 1), []);
  const manageChannels = useCallback(() => setChannelsOpen(true), []);
  const featureActions = useMemo(() => ({ channelRevision, onManageChannels: manageChannels }), [channelRevision, manageChannels]);
  const close = () => {
    if (lock.current || runPending) return;
    if (state && snapshot.current !== JSON.stringify(state)) setDiscard(true);
    else onClose();
  };
  async function save(runAfter = false) {
    if (lock.current || !state) return;
    const draft = validateAutomationEditorDraft(state);
    const check = draft.ok ? validateAutomationEditorState(state) : draft;
    if (!check.ok) { setError(t(check.errorKey)); setSettingsOpen(true); return; }
    lock.current = true; setSaving(true); setError(null);
    try {
      const saved = await api.update(buildBotAutomationPatch(state, original));
      if (!mounted.current) return;
      setOriginal(saved); snapshot.current = JSON.stringify(state); onSaved?.(saved);
      if (runAfter) {
        const previous = pickLatestRun(await api.listRuns());
        await api.run();
        if (mounted.current) {
          submittedRun.current = { previousId: String(runRecordId(previous)), expiresAt: Date.now() + 30000 };
          setLatestRun(null);
          setRunning(true);
        }
      }
      else onClose();
    } catch (err) { if (mounted.current) setError(err); }
    finally { lock.current = false; if (mounted.current) setSaving(false); }
  }
  async function cancelRun() {
    if (runPending || lock.current) return;
    setRunPending(true);
    try { await api.cancel(); }
    catch (err) { if (mounted.current) setError(err); }
    finally { if (mounted.current) setRunPending(false); }
  }
  function switchMode(mode) {
    setState((current) => {
      if (mode === current.editorMode) return current;
      if (mode === 'workflow' && !current.graph.nodes.length) {
        const graph = createDefaultWorkflowGraph();
        return { ...current, editorMode: mode, notifyChannel: current.notifyChannel || 'mybot', graph: { ...graph, nodes: graph.nodes.map((node) => node.type === 'prompt' ? { ...node, data: { ...node.data, text: current.prompt } } : node) } };
      }
      return { ...current, editorMode: mode, prompt: current.prompt || assembleWorkflowPrompt(current.graph) };
    });
  }
  function setChannel(value) {
    setState((current) => ({ ...current, notifyChannel: value, graph: { ...current.graph, nodes: current.graph.nodes.map((node) => node.type === 'notify' ? { ...node, data: { ...node.data, channel: value } } : node) } }));
  }
  bindWorkflowCanvasHost({ running, pending: saving || runPending, hasArtifact: runHasArtifact(latestRun), onRun: () => save(true), onCancel: cancelRun, onPreviewArtifact: () => setPreviewOpen(true), scriptFields });
  return <FeatureActions.Provider value={featureActions}>
    <FeatureDialog title={t('automations.editTitle')} onClose={close} busy={saving || runPending} style={themeStyle} wide className="task-editor-overlay" actions={<>
      <span className="feature-task-name">{state?.name || ''}</span>
      <button type="button" className="btn-secondary" onClick={close} disabled={saving || runPending}>{t('common.cancel')}</button>
      <button type="button" className="btn-primary" onClick={() => save()} disabled={!state || Boolean(loadError) || saving || runPending}>{t(saving ? 'common.saving' : 'autoEditor.save')}</button>
    </>}>
      {loadError ? <ErrorNotice error={loadError} onRetry={() => setAttempt((n) => n + 1)} variant="empty" /> : !state ? <div className="feature-skeleton" role="status" aria-label={t('common.loading')} /> : <>
        <div className="feature-editor-toolbar">
          <div className="feature-tabs" role="tablist" aria-label={t('autoEditor.modeHint')}>
            {['workflow', 'prompt'].map((mode) => <button type="button" role="tab" aria-selected={state.editorMode === mode} key={mode} disabled={saving} onClick={() => switchMode(mode)}>{t(mode === 'workflow' ? 'integration.workflowMode' : 'integration.promptMode')}</button>)}
          </div>
          <button type="button" className="btn-secondary" disabled={saving} aria-expanded={settingsOpen} onClick={() => setSettingsOpen((open) => !open)}>{t('autoEditor.taskInfoTitle')}</button>
          <button type="button" className="btn-secondary" disabled={saving} onClick={manageChannels}>{t('integration.manageChannels')}</button>
        </div>
        {error ? <ErrorNotice error={error} onDismiss={() => setError(null)} /> : null}
        <fieldset className="feature-settings" disabled={saving} hidden={!settingsOpen}>
          <label className="field-block">{t('autoEditor.taskNameLabel')}<input className="input" value={state.name} maxLength={128} onChange={(event) => patch('name', event.target.value)} /></label>
          <label className="field-block">{t('autoEditor.taskDescLabel')}<textarea className="input" rows={2} value={state.description} maxLength={2000} onChange={(event) => patch('description', event.target.value)} /></label>
          <ScheduleFields {...state} setPlanType={(value) => patch('planType', value)} setFreq={(value) => patch('freq', value)} setTime={(value) => patch('time', value)} setWeekdays={(value) => setState((current) => ({ ...current, weekdays: typeof value === 'function' ? value(current.weekdays) : value }))} setCronExpr={(value) => patch('cronExpr', value)} idPrefix="bot-task" />
          <label className="field-block">{t('integration.timezone')}<input className="input" value={state.timezone} onChange={(event) => patch('timezone', event.target.value)} /></label>
          <label className="field-block">{t('integration.symbols')}<input className="input" value={state.symbols} onChange={(event) => patch('symbols', event.target.value)} /></label>
          <NotifyChannelSelect id="bot-task-notify" value={state.notifyChannel} disabled={saving} onChange={setChannel} />
          <label className="check"><input type="checkbox" checked={state.enabled} onChange={(event) => patch('enabled', event.target.checked)} />{t('autoEditor.taskEnabledLabel')}</label>
        </fieldset>
        {state.editorMode === 'prompt' ? <section className="feature-prompt"><label className="field-label" htmlFor="bot-task-prompt">{t('autoEditor.promptPanelTitle')}</label><textarea id="bot-task-prompt" className="input" value={state.prompt} onChange={(event) => patch('prompt', event.target.value)} disabled={saving} placeholder={t('autoEditor.promptPlaceholder')} /></section> : <>
          <fieldset className="feature-workflow" disabled={saving}><WorkflowDesigner value={state.graph} onChange={(graph) => setState((current) => ({ ...current, graph, notifyChannel: notifyChannelFromGraph(graph, current.notifyChannel) || '' }))} /></fieldset>
          <WorkflowSentinelPanel taskId={taskId} api={api} compact onTestResult={(result) => setScriptFields(result?.scriptFields || {})} onUseField={(field) => readWorkflowCanvasHost().applyGateField?.(field)} />
        </>}
      </>}
    </FeatureDialog>
    {channelsOpen ? <ChannelsDialog onClose={() => setChannelsOpen(false)} onChanged={channelChanged} /> : null}
    {previewOpen && latestRun ? <ArtifactDialog api={api} run={latestRun} themeStyle={themeStyle} onClose={() => setPreviewOpen(false)} /> : null}
    {discard ? <FeatureDialog title={t('integration.unsavedTitle')} style={themeStyle} onClose={() => setDiscard(false)} actions={<><button className="btn-secondary" type="button" onClick={() => setDiscard(false)}>{t('integration.keepEditing')}</button><button type="button" className="btn-primary" onClick={onClose}>{t('integration.discard')}</button></>}><p>{t('integration.unsavedDescription')}</p></FeatureDialog> : null}
  </FeatureActions.Provider>;
}
