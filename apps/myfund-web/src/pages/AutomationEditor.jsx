import { useEffect, useRef, useState } from 'react';
import { useLocation, useNavigate, useParams } from 'react-router-dom';
import AppShell from '../components/AppShell.jsx';
import AutomationTaskInfoDialog from '../components/AutomationTaskInfoDialog.jsx';
import WorkflowArtifactPreview from '../components/WorkflowArtifactPreview.jsx';
import WorkflowDesigner from '../components/WorkflowDesigner.jsx';
import WorkflowSentinelPanel from '../components/WorkflowSentinelPanel.jsx';
import { automationsApi, readCachedUser, templatesApi } from '../api/client.js';
import { normalizeTemplate, TASK_TEMPLATES } from '../data/templates.js';
import { localizeTemplate } from '../lib/templateCopy.js';
import {
  EDITOR_MODE_PROMPT,
  EDITOR_MODE_WORKFLOW,
  buildAutomationCreatePayload,
  resolveNewEditorMode,
  emptyWorkflowGraph,
  presetConditionsOf,
  symbolsToInput,
  templatePromptOf,
  validateAutomationEditorDraft,
  validateAutomationEditorState,
} from '../lib/automationCreatePayload.js';
import { fromSchedule } from '../lib/automationUtils.js';
import { normalizeNotifyChannel } from '../lib/channelUtils.js';
import { useTranslation } from '../lib/i18n.js';
import { resolveUserTimezone } from '../lib/time.js';
import { bindWorkflowCanvasHost, readWorkflowCanvasHost } from '../lib/workflowCanvasHost.js';
import {
  CANVAS_RUN_POLL_MS,
  cancelErrorKey,
  createdTaskId,
  detailHasArtifact,
  editorDirtySnapshot,
  isCanvasRunActive,
  isEditorDirty,
  pickLatestRun,
  previewRunRef,
  runHasArtifact,
  runRecordId,
} from '../lib/workflowCanvasRun.js';
import { createDefaultWorkflowGraph, deserializeGraph } from '../lib/workflowGraph.js';
import '../styles/automations.css';
import '../styles/automation-editor.css';

/** PATCH /automations/{id} forbids create-only extras such as source / output_contract. */
export const AUTOMATION_PATCH_FIELDS = [
  'name',
  'description',
  'task_type',
  'schedule_type',
  'schedule_value',
  'plan_type',
  'symbols',
  'enabled',
  'timezone',
  'prompt',
  'notify_channel',
  'params',
];

export function isWorkflowAutomation(task) {
  if (!task || typeof task !== 'object') return false;
  const type = String(task.task_type || '').trim().toLowerCase();
  const source = String(task.source || task.definition?.source || '').trim().toLowerCase();
  return type === 'workflow' || source === 'workflow';
}

export function workflowGraphFromTask(task) {
  const row = task && typeof task === 'object' ? task : {};
  const topParams = row.params && typeof row.params === 'object' ? row.params : null;
  const definitionParams = row.definition?.params && typeof row.definition.params === 'object'
    ? row.definition.params
    : null;
  const params = topParams || definitionParams || {};
  return deserializeGraph(params.workflow);
}

export function buildAutomationUpdatePayload(state) {
  const created = buildAutomationCreatePayload(state);
  const payload = {};
  AUTOMATION_PATCH_FIELDS.forEach((key) => {
    if (Object.hasOwn(created, key) && created[key] !== undefined) {
      payload[key] = created[key];
    }
  });
  return payload;
}

export function hydrateAutomationEditorState(task) {
  const row = task && typeof task === 'object' ? task : {};
  const sched = fromSchedule(row.schedule_type, row.schedule_value);
  const rawConditions = row.conditions ?? row.definition?.conditions;
  const conditions = rawConditions && typeof rawConditions === 'object' && !Array.isArray(rawConditions)
    ? rawConditions
    : {};
  const preset = Array.isArray(conditions.preset) ? conditions.preset : [];
  const workflow = isWorkflowAutomation(row);
  return {
    editorMode: workflow ? EDITOR_MODE_WORKFLOW : EDITOR_MODE_PROMPT,
    name: String(row.name || ''),
    description: String(row.description || ''),
    symbols: symbolsToInput(row.symbols),
    planType: row.plan_type === 'once' ? 'once' : (sched.planType || 'repeat'),
    freq: sched.freq,
    time: sched.time,
    weekdays: Array.isArray(sched.weekdays) && sched.weekdays.length ? [...sched.weekdays] : ['1'],
    cronExpr: sched.cronExpr,
    enabled: row.enabled !== false,
    notifyChannel: normalizeNotifyChannel(row.notify_channel) || '',
    prompt: String(row.prompt || ''),
    graph: workflowGraphFromTask(row),
    logic: conditions.logic || 'AND',
    action: conditions.action || 'brief',
    conds: Object.fromEntries(preset.filter(Boolean).map((key) => [String(key), true])),
    customCondition: String(conditions.custom || ''),
    template: null,
  };
}

function fillTemplateState(tpl) {
  const nextConditions = {};
  presetConditionsOf(tpl).forEach((condition, index) => {
    nextConditions[condition.key] = index < 2;
  });
  return {
    template: tpl,
    name: tpl.defaultName || tpl.title || '',
    description: tpl.defaultDesc || tpl.desc || '',
    planType: tpl.planType || 'repeat',
    freq: tpl.freq || 'daily',
    time: tpl.time || '09:30',
    weekdays: ['1'],
    cronExpr: '0 8 * * *',
    logic: 'AND',
    action: 'brief',
    conds: nextConditions,
    customCondition: '',
    symbols: symbolsToInput(tpl.symbols),
    prompt: templatePromptOf(tpl),
  };
}

function taskInfoFromState(state) {
  return {
    name: state.name,
    description: state.description,
    symbols: state.symbols,
    planType: state.planType,
    freq: state.freq,
    time: state.time,
    weekdays: state.weekdays,
    cronExpr: state.cronExpr,
    notifyChannel: state.notifyChannel,
    enabled: state.enabled,
  };
}

export default function AutomationEditor() {
  const navigate = useNavigate();
  const location = useLocation();
  const { id } = useParams();
  const isEdit = Boolean(id);
  const { t } = useTranslation();
  const [editorMode, setEditorMode] = useState(() => (
    isEdit ? EDITOR_MODE_PROMPT : resolveNewEditorMode(location.search)
  ));
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [symbols, setSymbols] = useState('');
  const [planType, setPlanType] = useState('repeat');
  const [freq, setFreq] = useState('daily');
  const [time, setTime] = useState('18:00');
  const [weekdays, setWeekdays] = useState(['1']);
  const [cronExpr, setCronExpr] = useState('0 8 * * *');
  const [enabled, setEnabled] = useState(true);
  const [notifyChannel, setNotifyChannel] = useState('');
  const [template, setTemplate] = useState(null);
  const [templates, setTemplates] = useState(TASK_TEMPLATES);
  const [logic, setLogic] = useState('AND');
  const [action, setAction] = useState('brief');
  const [conds, setConds] = useState({});
  const [customCondition, setCustomCondition] = useState('');
  const [prompt, setPrompt] = useState('');
  const [graph, setGraph] = useState(() => isEdit ? emptyWorkflowGraph() : createDefaultWorkflowGraph());
  const [error, setError] = useState('');
  const [dialogError, setDialogError] = useState('');
  const [toast, setToast] = useState('');
  const [saving, setSaving] = useState(false);
  const [infoOpen, setInfoOpen] = useState(false);
  const [infoDraft, setInfoDraft] = useState(null);
  const [loadingTask, setLoadingTask] = useState(isEdit);
  const [loadError, setLoadError] = useState('');
  const [runPending, setRunPending] = useState(false);
  const [running, setRunning] = useState(Boolean(location.state?.canvasRunning));
  const [hasArtifact, setHasArtifact] = useState(false);
  const [latestRun, setLatestRun] = useState(null);
  const [previewOpen, setPreviewOpen] = useState(false);
  const [runAfterSave, setRunAfterSave] = useState(false);
  const snapshotRef = useRef('');
  const [scriptFields, setScriptFields] = useState({});

  const timezone = resolveUserTimezone(readCachedUser());

  useEffect(() => {
    let cancelled = false;
    templatesApi.list()
      .then((data) => {
        const items = Array.isArray(data) ? data : data?.items;
        if (!cancelled && Array.isArray(items)) {
          setTemplates(items.map(normalizeTemplate).filter((item) => item.enabled !== false));
        }
      })
      .catch(() => {
        if (!cancelled) setTemplates(TASK_TEMPLATES);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!id) {
      setLoadingTask(false);
      setLoadError('');
      return undefined;
    }
    let cancelled = false;
    setLoadingTask(true);
    setLoadError('');
    automationsApi.get(id)
      .then((task) => {
        if (cancelled) return;
        const next = hydrateAutomationEditorState(task);
        setEditorMode(next.editorMode);
        setName(next.name);
        setDescription(next.description);
        setSymbols(next.symbols);
        setPlanType(next.planType);
        setFreq(next.freq);
        setTime(next.time);
        setWeekdays(next.weekdays);
        setCronExpr(next.cronExpr);
        setEnabled(next.enabled);
        setNotifyChannel(next.notifyChannel);
        setPrompt(next.prompt);
        setGraph(next.graph);
        setLogic(next.logic);
        setAction(next.action);
        setConds(next.conds);
        setCustomCondition(next.customCondition);
        setTemplate(next.template);
        snapshotRef.current = editorDirtySnapshot({ ...next, timezone });
        setError('');
      })
      .catch((err) => {
        if (cancelled) return;
        const notFound = Number(err?.status) === 404;
        setLoadError(notFound ? t('automations.editNotFound') : (err.message || t('automations.editLoadFailed')));
      })
      .finally(() => {
        if (!cancelled) setLoadingTask(false);
      });
    return () => {
      cancelled = true;
    };
  }, [id, t, timezone]);

  useEffect(() => {
    if (isEdit) return;
    setEditorMode(resolveNewEditorMode(location.search));
  }, [isEdit, location.search]);

  useEffect(() => {
    if (!id) {
      setLatestRun(null);
      setHasArtifact(false);
      if (!location.state?.canvasRunning) setRunning(false);
      return undefined;
    }
    let cancelled = false;
    automationsApi.listRuns({ task_id: id, limit: 1 })
      .then((data) => {
        if (cancelled) return;
        const run = pickLatestRun(data);
        setLatestRun(run);
        if (isCanvasRunActive(run)) setRunning(true);
        if (runHasArtifact(run)) setHasArtifact(true);
        else if (run && automationsApi.runDetail) {
          return automationsApi.runDetail(runRecordId(run)).then((detail) => {
            if (!cancelled) setHasArtifact(detailHasArtifact(detail) || runHasArtifact(run));
          }).catch(() => {});
        }
        return undefined;
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [id, location.state]);

  useEffect(() => {
    if (!id || !running) return undefined;
    let cancelled = false;
    let timer = 0;
    const poll = async () => {
      try {
        const data = await automationsApi.listRuns({ task_id: id, limit: 1 });
        if (cancelled) return;
        const run = pickLatestRun(data);
        setLatestRun(run);
        const active = isCanvasRunActive(run);
        if (!active) {
          setRunning(false);
          if (runHasArtifact(run)) {
            setHasArtifact(true);
            return;
          }
          if (run && automationsApi.runDetail) {
            try {
              const detail = await automationsApi.runDetail(runRecordId(run));
              if (!cancelled) setHasArtifact(detailHasArtifact(detail) || runHasArtifact(run));
            } catch {
              /* keep previous artifact flag */
            }
          }
          return;
        }
      } catch {
        /* keep polling until unmount or terminal status */
      }
      if (!cancelled) timer = window.setTimeout(poll, CANVAS_RUN_POLL_MS);
    };
    timer = window.setTimeout(poll, CANVAS_RUN_POLL_MS);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [id, running]);

  const goBack = () => navigate('/automations');

  const applyTemplate = (tpl) => {
    if (!tpl) {
      setTemplate(null);
      setConds({});
      setCustomCondition('');
      setLogic('AND');
      setAction('brief');
      return;
    }
    const next = fillTemplateState(tpl);
    setTemplate(next.template);
    setName(next.name);
    setDescription(next.description);
    setPlanType(next.planType);
    setFreq(next.freq);
    setTime(next.time);
    setWeekdays(next.weekdays);
    setCronExpr(next.cronExpr);
    setLogic(next.logic);
    setAction(next.action);
    setConds(next.conds);
    setCustomCondition(next.customCondition);
    setSymbols(next.symbols);
    setPrompt(next.prompt);
    setError('');
  };

  const collectState = (overrides = {}) => ({
    editorMode,
    name,
    description,
    symbols,
    timezone,
    planType,
    freq,
    time,
    weekdays,
    cronExpr,
    enabled,
    notifyChannel,
    template,
    logic,
    action,
    conds,
    customCondition,
    prompt,
    graph,
    ...overrides,
  });

  const applyTaskInfo = (form) => {
    setName(form.name);
    setDescription(form.description);
    setSymbols(form.symbols);
    setPlanType(form.planType);
    setFreq(form.freq);
    setTime(form.time);
    setWeekdays(form.weekdays);
    setCronExpr(form.cronExpr);
    setNotifyChannel(form.notifyChannel);
    setEnabled(form.enabled !== false);
  };

  const closeInfo = () => {
    if (saving) return;
    setInfoOpen(false);
    setDialogError('');
    setRunAfterSave(false);
  };

  const openInfo = ({ thenRun = false } = {}) => {
    if (loadingTask || loadError) return;
    const state = collectState();
    const draft = validateAutomationEditorDraft(state);
    if (!draft.ok) {
      setError(t(draft.errorKey));
      return;
    }
    setError('');
    setDialogError('');
    setRunAfterSave(Boolean(thenRun));
    setInfoDraft(taskInfoFromState(state));
    setInfoOpen(true);
  };

  const startRun = async (taskId) => {
    if (!taskId || runPending) return false;
    setRunPending(true);
    try {
      await automationsApi.run(taskId);
      setRunning(true);
      setToast(t('workflowRun.runStarted'));
      return true;
    } catch (err) {
      setToast(err.message || t('workflowRun.runFailed'));
      return false;
    } finally {
      setRunPending(false);
    }
  };

  const requestCancel = async () => {
    if (!id || runPending) return;
    setRunPending(true);
    try {
      await automationsApi.cancel(id);
    } catch (err) {
      setToast(err.message || t(cancelErrorKey(err)));
      if (Number(err?.status) === 409) setRunning(false);
    } finally {
      setRunPending(false);
    }
  };

  const requestRun = () => {
    if (runPending || saving || running || loadingTask || loadError) return;
    const state = collectState();
    const dirty = isEditorDirty(snapshotRef.current, state, { isNew: !isEdit });
    if (!dirty) {
      startRun(id);
      return;
    }
    if (!String(state.name || '').trim()) {
      openInfo({ thenRun: true });
      return;
    }
    const check = validateAutomationEditorState(state);
    if (!check.ok) {
      openInfo({ thenRun: true });
      return;
    }
    submit(taskInfoFromState(state), { stay: true });
  };

  const submit = async (form, options = {}) => {
    const state = collectState(form);
    const check = validateAutomationEditorState(state);
    if (!check.ok) {
      setDialogError(t(check.errorKey));
      return;
    }
    applyTaskInfo(form);
    setSaving(true);
    setDialogError('');
    const stay = Boolean(options.stay || runAfterSave);
    try {
      let taskId = id;
      if (isEdit) {
        await automationsApi.update(id, buildAutomationUpdatePayload(state));
      } else {
        const created = await automationsApi.create(buildAutomationCreatePayload(state));
        taskId = createdTaskId(created);
      }
      snapshotRef.current = editorDirtySnapshot(state);
      if (stay || runAfterSave) {
        setInfoOpen(false);
        setRunAfterSave(false);
        setSaving(false);
        const savedLabel = isEdit ? t('automations.editSaveOk') : t('autoEditor.saveOk');
        setToast(savedLabel);
        if (taskId) await startRun(taskId);
        if (!isEdit && taskId) navigate(`/automations/${encodeURIComponent(taskId)}/edit`, { replace: true, state: { canvasRunning: true } });
        return;
      }
      const savedLabel = isEdit ? t('automations.editSaveOk') : t('autoEditor.saveOk');
      setToast(`${savedLabel} · ${t('autoEditor.savedRedirectHint')}`);
      window.setTimeout(() => navigate('/automations'), 800);
    } catch (err) {
      setDialogError(err.message || (isEdit ? t('automations.updateFailed') : t('autoEditor.saveFailed')));
      setSaving(false);
    }
  };

  const saveDisabled = saving || loadingTask || Boolean(loadError);

  bindWorkflowCanvasHost({
    running,
    pending: runPending || saving,
    hasArtifact,
    onRun: requestRun,
    onCancel: requestCancel,
    onPreviewArtifact: () => setPreviewOpen(true),
    scriptFields,
  });

  return (
    <AppShell>
      <div className="page-wrap auto-editor">
        <header className="auto-editor-toolbar">
          <div className="auto-editor-mode" role="tablist" aria-label={t('autoEditor.modeHint')}>
            <button
              type="button"
              role="tab"
              aria-selected={editorMode === EDITOR_MODE_WORKFLOW}
              className={`auto-editor-mode-btn${editorMode === EDITOR_MODE_WORKFLOW ? ' is-on' : ''}`}
              onClick={() => setEditorMode(EDITOR_MODE_WORKFLOW)}
              disabled={saveDisabled}
            >
              {t('autoEditor.modeWorkflow')}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={editorMode === EDITOR_MODE_PROMPT}
              className={`auto-editor-mode-btn${editorMode === EDITOR_MODE_PROMPT ? ' is-on' : ''}`}
              onClick={() => setEditorMode(EDITOR_MODE_PROMPT)}
              disabled={saveDisabled}
            >
              {t('autoEditor.modePrompt')}
            </button>
          </div>
          <div className="auto-editor-toolbar-main">
            <h1 className="auto-editor-title">{t(isEdit ? 'automations.editTitle' : 'autoEditor.title')}</h1>
          </div>
          <div className="auto-editor-toolbar-actions">
            <button type="button" className="btn-secondary" onClick={goBack} disabled={saving}>
              {t('autoEditor.cancel')}
            </button>
            <button type="button" className="btn-primary" onClick={() => openInfo()} disabled={saveDisabled}>
              {saving ? t('autoEditor.saving') : t('autoEditor.save')}
            </button>
          </div>
        </header>
        {loadingTask && <div className="auto-editor-status" role="status">{t('common.loading')}</div>}
        {loadError && <div className="auth-error">{loadError}</div>}
        {error && <div className="auth-error">{error}</div>}

        {!loadingTask && !loadError && editorMode === EDITOR_MODE_PROMPT && (
          <section className="auto-editor-prompt-panel" aria-label={t('autoEditor.promptPanelTitle')}>
            <div className="auto-editor-prompt-toolbar">
              <div className="auto-editor-prompt-heading">
                <h2 className="auto-editor-section-title">{t('autoEditor.promptPanelTitle')}</h2>
                <p className="auto-editor-prompt-hint">{t('autoEditor.promptHint')}</p>
              </div>
              <div className="auto-editor-template-picker">
                <label className="field-label" htmlFor="auto-editor-template">
                  {t('autoEditor.templatePickerLabel')}
                </label>
                <div className="select-wrap">
                  <select
                    id="auto-editor-template"
                    className="input select-input"
                    value={template?.id || ''}
                    onChange={(event) => {
                      const next = templates.find((item) => String(item.id) === event.target.value);
                      applyTemplate(next || null);
                    }}
                  >
                    <option value="">{t('autoEditor.templateNone')}</option>
                    {templates.map((tpl) => {
                      const displayTpl = localizeTemplate(tpl, t);
                      return (
                        <option key={tpl.id} value={tpl.id}>
                          {displayTpl.title || tpl.id}
                        </option>
                      );
                    })}
                  </select>
                </div>
              </div>
            </div>
            <textarea
              id="auto-editor-prompt"
              className="input auto-editor-prompt-text"
              value={prompt}
              onChange={(event) => setPrompt(event.target.value)}
              placeholder={t('autoEditor.promptPlaceholder')}
            />
          </section>
        )}

        {!loadingTask && !loadError && editorMode === EDITOR_MODE_WORKFLOW && (
          <section className="auto-editor-workflow">
            <WorkflowDesigner value={graph} onChange={setGraph} />
            {isEdit && id && <WorkflowSentinelPanel taskId={id} api={automationsApi} compact
              onTestResult={(result) => setScriptFields(result?.scriptFields || {})}
              onUseField={(field) => readWorkflowCanvasHost().applyGateField?.(field)} />}
          </section>
        )}

        <AutomationTaskInfoDialog
          open={infoOpen}
          initial={infoDraft}
          saving={saving}
          error={dialogError}
          onClose={closeInfo}
          onConfirm={submit}
        />

        {previewOpen && latestRun && (
          <WorkflowArtifactPreview
            api={automationsApi}
            run={previewRunRef(latestRun)}
            onClose={() => setPreviewOpen(false)}
          />
        )}

        {toast && <div className="auto-toast">{toast}</div>}
      </div>
    </AppShell>
  );
}
