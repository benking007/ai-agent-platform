import { useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import AppShell from '../components/AppShell.jsx';
import AutomationTaskInfoDialog from '../components/AutomationTaskInfoDialog.jsx';
import WorkflowDesigner from '../components/WorkflowDesigner.jsx';
import { automationsApi, readCachedUser, templatesApi } from '../api/client.js';
import { normalizeTemplate, TASK_TEMPLATES } from '../data/templates.js';
import { localizeTemplate } from '../lib/templateCopy.js';
import {
  EDITOR_MODE_PROMPT,
  EDITOR_MODE_WORKFLOW,
  buildAutomationCreatePayload,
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
import { deserializeGraph } from '../lib/workflowGraph.js';
import '../styles/automations.css';
import '../styles/automation-editor.css';

/** PATCH /automations/{id} forbids create-only extras such as source / plan_type / output_contract. */
export const AUTOMATION_PATCH_FIELDS = [
  'name',
  'description',
  'task_type',
  'schedule_type',
  'schedule_value',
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
  const { id } = useParams();
  const isEdit = Boolean(id);
  const { t } = useTranslation();
  const [editorMode, setEditorMode] = useState(EDITOR_MODE_PROMPT);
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
  const [graph, setGraph] = useState(() => emptyWorkflowGraph());
  const [error, setError] = useState('');
  const [dialogError, setDialogError] = useState('');
  const [toast, setToast] = useState('');
  const [saving, setSaving] = useState(false);
  const [infoOpen, setInfoOpen] = useState(false);
  const [infoDraft, setInfoDraft] = useState(null);
  const [loadingTask, setLoadingTask] = useState(isEdit);
  const [loadError, setLoadError] = useState('');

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
  }, [id, t]);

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
  };

  const openInfo = () => {
    if (loadingTask || loadError) return;
    const state = collectState();
    const draft = validateAutomationEditorDraft(state);
    if (!draft.ok) {
      setError(t(draft.errorKey));
      return;
    }
    setError('');
    setDialogError('');
    setInfoDraft(taskInfoFromState(state));
    setInfoOpen(true);
  };

  const submit = async (form) => {
    const state = collectState(form);
    const check = validateAutomationEditorState(state);
    if (!check.ok) {
      setDialogError(t(check.errorKey));
      return;
    }
    applyTaskInfo(form);
    setSaving(true);
    setDialogError('');
    try {
      if (isEdit) {
        await automationsApi.update(id, buildAutomationUpdatePayload(state));
      } else {
        await automationsApi.create(buildAutomationCreatePayload(state));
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

  return (
    <AppShell>
      <div className="page-wrap auto-editor">
        <header className="auto-editor-toolbar">
          <button type="button" className="btn-secondary auto-editor-back" onClick={goBack}>
            {t('autoEditor.back')}
          </button>
          <div className="auto-editor-toolbar-main">
            <h1 className="auto-editor-title">{t(isEdit ? 'automations.editTitle' : 'autoEditor.title')}</h1>
            <p className={`auto-editor-name is-readonly${name.trim() ? '' : ' is-empty'}`}>
              {name.trim() || t('autoEditor.namePlaceholder')}
            </p>
          </div>
          <div className="auto-editor-mode" role="tablist" aria-label={t('autoEditor.modeHint')}>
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
          </div>
          <div className="auto-editor-toolbar-actions">
            <button type="button" className="btn-secondary" onClick={goBack} disabled={saving}>
              {t('autoEditor.cancel')}
            </button>
            <button type="button" className="btn-primary" onClick={openInfo} disabled={saveDisabled}>
              {saving ? t('autoEditor.saving') : t('autoEditor.save')}
            </button>
          </div>
        </header>
        <p className="auto-editor-mode-hint">{t(isEdit ? 'automations.editHint' : 'autoEditor.modeHint')}</p>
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

        {toast && <div className="auto-toast">{toast}</div>}
      </div>
    </AppShell>
  );
}
