import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import AppShell from '../components/AppShell.jsx';
import NotifyChannelSelect from '../components/NotifyChannelSelect.jsx';
import ScheduleFields from '../components/ScheduleFields.jsx';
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
  validateAutomationEditorState,
} from '../lib/automationCreatePayload.js';
import { useTranslation } from '../lib/i18n.js';
import { resolveUserTimezone } from '../lib/time.js';
import '../styles/automations.css';
import '../styles/automation-editor.css';

const ACTION_OPTIONS = [
  { value: 'brief', labelKey: 'automations.actionBrief' },
  { value: 'notify', labelKey: 'automations.actionNotify' },
];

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
  const [graph, setGraph] = useState(() => emptyWorkflowGraph());
  const [error, setError] = useState('');
  const [toast, setToast] = useState('');
  const [saving, setSaving] = useState(false);

  const timezone = resolveUserTimezone(readCachedUser());
  const templatePrompt = templatePromptOf(template);
  const conditionList = presetConditionsOf(template);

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
    setError('');
  };

  const collectState = () => ({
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
    graph,
  });

  const submit = async () => {
    const state = collectState();
    const check = validateAutomationEditorState(state);
    if (!check.ok) {
      setError(t(check.errorKey));
      return;
    }
    setSaving(true);
    setError('');
    try {
      await automationsApi.create(buildAutomationCreatePayload(state));
      setToast(`${t('autoEditor.saveOk')} · ${t('autoEditor.savedRedirectHint')}`);
      window.setTimeout(() => navigate('/automations'), 800);
    } catch (err) {
      setError(err.message || t('autoEditor.saveFailed'));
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
            <input
              id="auto-editor-name"
              className="input auto-editor-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={t('autoEditor.namePlaceholder')}
            />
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
            <button type="button" className="btn-primary" onClick={submit} disabled={saving}>
              {saving ? t('autoEditor.saving') : t('autoEditor.save')}
            </button>
          </div>
        </header>
        <p className="auto-editor-mode-hint">{t('autoEditor.modeHint')}</p>
        {error && <div className="auth-error">{error}</div>}

        <section className="auto-editor-shared" aria-label={t('autoEditor.scheduleSection')}>
          <div className="field-block">
            <label className="field-label" htmlFor="auto-editor-desc">{t('automations.shortDescription')}</label>
            <textarea
              id="auto-editor-desc"
              className="input input-area"
              rows={3}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder={t('autoEditor.descPlaceholder')}
            />
          </div>
          <div className="field-block">
            <label className="field-label" htmlFor="auto-editor-symbols">{t('autoEditor.symbolsLabel')}</label>
            <input
              id="auto-editor-symbols"
              className="input"
              value={symbols}
              onChange={(e) => setSymbols(e.target.value)}
              placeholder="600519, 000001"
            />
          </div>
          <div className="auto-editor-schedule">
            <h2 className="auto-editor-section-title">{t('autoEditor.scheduleSection')}</h2>
            <ScheduleFields
              planType={planType}
              setPlanType={setPlanType}
              freq={freq}
              setFreq={setFreq}
              time={time}
              setTime={setTime}
              weekdays={weekdays}
              setWeekdays={setWeekdays}
              cronExpr={cronExpr}
              setCronExpr={setCronExpr}
              idPrefix="auto-editor"
            />
          </div>
          <NotifyChannelSelect
            id="auto-editor-notify"
            value={notifyChannel}
            disabled={saving}
            onChange={(next) => setNotifyChannel(next || '')}
          />
          {!notifyChannel && (
            <p className="auto-notify-warning">{t('automations.notifyMissingCreateHint')}</p>
          )}
          <div className="field-block">
            <div className="field-switch">
              <label className="field-label" htmlFor="auto-editor-enabled" style={{ marginBottom: 0 }}>
                {t('automations.enabled')}
              </label>
              <label className="switch">
                <input
                  id="auto-editor-enabled"
                  type="checkbox"
                  checked={enabled}
                  onChange={(e) => setEnabled(e.target.checked)}
                />
                <span className="switch-slider" />
              </label>
            </div>
          </div>
        </section>

        {editorMode === EDITOR_MODE_PROMPT && (
          <section className="auto-editor-prompt form-stack">
            <div className="field-block">
              <label className="field-label" htmlFor="auto-editor-template">{t('automations.fromTemplate')}</label>
              <div className="select-wrap">
                <select
                  id="auto-editor-template"
                  className="input select-input"
                  value={template?.id || ''}
                  onChange={(e) => {
                    const next = templates.find((item) => String(item.id) === e.target.value);
                    applyTemplate(next || null);
                  }}
                >
                  <option value="">{t('automations.customCreate')}</option>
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
            {templatePrompt.trim() && (
              <details className="auto-template-prompt" open>
                <summary>
                  <span>{t('automations.templatePrompt')}</span>
                  <small>{t('automations.templatePromptReadonly')}</small>
                </summary>
                <div className="auto-template-prompt-copy" role="textbox" aria-readonly="true">
                  {templatePrompt}
                </div>
              </details>
            )}
            {conditionList.length > 0 && (
              <div className="field-block auto-create-conditions">
                <span className="field-label">{t('automations.conditions')}</span>
                <p className="modal-help">{t('automations.conditionsHint')}</p>
                <div className="cond-list">
                  {conditionList.map((condition) => (
                    <label key={condition.key} className={`cond-item${conds[condition.key] ? ' on' : ''}`}>
                      <input
                        type="checkbox"
                        checked={!!conds[condition.key]}
                        onChange={() => setConds((current) => ({
                          ...current,
                          [condition.key]: !current[condition.key],
                        }))}
                      />
                      <span>{condition.label || condition.key}</span>
                    </label>
                  ))}
                </div>
                <label className="field-label" htmlFor="auto-editor-custom-condition">
                  {t('automations.customCondition')}
                </label>
                <input
                  id="auto-editor-custom-condition"
                  className="input"
                  value={customCondition}
                  onChange={(e) => setCustomCondition(e.target.value)}
                  placeholder={t('automations.customConditionPlaceholder')}
                />
                <div className="auto-create-condition-options">
                  <div>
                    <span className="field-label">{t('automations.logic')}</span>
                    <div className="logic-row">
                      {['AND', 'OR'].map((value) => (
                        <button
                          key={value}
                          type="button"
                          className={`logic-btn${logic === value ? ' active' : ''}`}
                          onClick={() => setLogic(value)}
                        >
                          {value}
                        </button>
                      ))}
                    </div>
                  </div>
                  <div>
                    <label className="field-label" htmlFor="auto-editor-action">{t('automations.triggerAction')}</label>
                    <div className="select-wrap">
                      <select
                        id="auto-editor-action"
                        className="input select-input"
                        value={action}
                        onChange={(e) => setAction(e.target.value)}
                      >
                        {ACTION_OPTIONS.map((option) => (
                          <option key={option.value} value={option.value}>{t(option.labelKey)}</option>
                        ))}
                      </select>
                    </div>
                  </div>
                </div>
              </div>
            )}
          </section>
        )}

        {editorMode === EDITOR_MODE_WORKFLOW && (
          <section className="auto-editor-workflow">
            <WorkflowDesigner value={graph} onChange={setGraph} />
          </section>
        )}

        {toast && <div className="auto-toast">{toast}</div>}
      </div>
    </AppShell>
  );
}
