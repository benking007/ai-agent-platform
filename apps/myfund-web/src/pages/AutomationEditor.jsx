import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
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
import { useTranslation } from '../lib/i18n.js';
import { resolveUserTimezone } from '../lib/time.js';
import '../styles/automations.css';
import '../styles/automation-editor.css';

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
      await automationsApi.create(buildAutomationCreatePayload(state));
      setToast(`${t('autoEditor.saveOk')} · ${t('autoEditor.savedRedirectHint')}`);
      window.setTimeout(() => navigate('/automations'), 800);
    } catch (err) {
      setDialogError(err.message || t('autoEditor.saveFailed'));
      setSaving(false);
    }
  };

  return (
    <AppShell>
      <div className="page-wrap auto-editor">
        <header className="auto-editor-toolbar">
          <button type="button" className="btn-secondary auto-editor-back" onClick={goBack}>
            {t('autoEditor.back')}
          </button>
          <div className="auto-editor-toolbar-main">
            <h1 className="auto-editor-title">{t('autoEditor.title')}</h1>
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
            >
              {t('autoEditor.modePrompt')}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={editorMode === EDITOR_MODE_WORKFLOW}
              className={`auto-editor-mode-btn${editorMode === EDITOR_MODE_WORKFLOW ? ' is-on' : ''}`}
              onClick={() => setEditorMode(EDITOR_MODE_WORKFLOW)}
            >
              {t('autoEditor.modeWorkflow')}
            </button>
          </div>
          <div className="auto-editor-toolbar-actions">
            <button type="button" className="btn-secondary" onClick={goBack} disabled={saving}>
              {t('autoEditor.cancel')}
            </button>
            <button type="button" className="btn-primary" onClick={openInfo} disabled={saving}>
              {saving ? t('autoEditor.saving') : t('autoEditor.save')}
            </button>
          </div>
        </header>
        <p className="auto-editor-mode-hint">{t('autoEditor.modeHint')}</p>
        {error && <div className="auth-error">{error}</div>}

        {editorMode === EDITOR_MODE_PROMPT && (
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

        {editorMode === EDITOR_MODE_WORKFLOW && (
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
