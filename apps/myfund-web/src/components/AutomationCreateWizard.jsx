import { useEffect, useState } from 'react';
import { automationsApi, templatesApi } from '../api/client.js';
import { normalizeTemplate, TASK_TEMPLATES } from '../data/templates.js';
import { localizeTemplate } from '../lib/templateCopy.js';
import { toSchedule } from '../lib/automationUtils.js';
import { normalizeNotifyChannel } from '../lib/channelUtils.js';
import { useTranslation } from '../lib/i18n.js';
import NotifyChannelSelect from './NotifyChannelSelect.jsx';
import ScheduleFields from './ScheduleFields.jsx';

function presetConditionsOf(template) {
  const raw = template?.card_config?.conditions || template?.conditions || [];
  if (!Array.isArray(raw)) return [];
  return raw.filter((item) => item && item.key && item.key !== 'custom');
}

function templatePromptOf(template) {
  return String(template?.prompt ?? template?.preset_prompt ?? template?.template_prompt ?? '');
}

const ACTION_OPTIONS = [
  { value: 'brief', labelKey: 'automations.actionBrief' },
  { value: 'notify', labelKey: 'automations.actionNotify' },
];

export default function AutomationCreateWizard({
  open,
  initialTemplate = null,
  onClose,
  onCreated,
}) {
  const { t } = useTranslation();
  const [phase, setPhase] = useState('pick');
  const [mode, setMode] = useState(null);
  const [template, setTemplate] = useState(null);
  const [templates, setTemplates] = useState(TASK_TEMPLATES);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [planType, setPlanType] = useState('repeat');
  const [freq, setFreq] = useState('daily');
  const [time, setTime] = useState('18:00');
  const [weekdays, setWeekdays] = useState(['1']);
  const [cronExpr, setCronExpr] = useState('0 8 * * *');
  const [enabled, setEnabled] = useState(true);
  const [notifyChannel, setNotifyChannel] = useState('');
  const [logic, setLogic] = useState('AND');
  const [action, setAction] = useState('brief');
  const [conds, setConds] = useState({});
  const [customCondition, setCustomCondition] = useState('');
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);

  const reset = () => {
    setPhase('pick');
    setMode(null);
    setTemplate(null);
    setName('');
    setDescription('');
    setPlanType('repeat');
    setFreq('daily');
    setTime('18:00');
    setWeekdays(['1']);
    setCronExpr('0 8 * * *');
    setEnabled(true);
    setNotifyChannel('');
    setLogic('AND');
    setAction('brief');
    setConds({});
    setCustomCondition('');
    setError('');
    setSaving(false);
  };

  const fillFromTemplate = (tpl) => {
    setTemplate(tpl);
    setMode('template');
    setName(tpl.defaultName || tpl.title);
    setDescription(tpl.defaultDesc || tpl.desc || '');
    setPlanType(tpl.planType || 'repeat');
    setFreq(tpl.freq || 'daily');
    setTime(tpl.time || '09:30');
    setWeekdays(['1']);
    setCronExpr('0 8 * * *');
    setEnabled(true);
    setNotifyChannel('');
    setLogic('AND');
    setAction('brief');
    const nextConditions = {};
    presetConditionsOf(tpl).forEach((condition, index) => {
      nextConditions[condition.key] = index < 2;
    });
    setConds(nextConditions);
    setCustomCondition('');
    setPhase('form');
    setError('');
    setSaving(false);
  };

  useEffect(() => {
    if (open) {
      if (initialTemplate) fillFromTemplate(initialTemplate);
      else reset();
    }
    // 仅在打开瞬间复位，避免父组件重渲染把表单冲掉
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  useEffect(() => {
    if (!open || initialTemplate) return undefined;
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
  }, [initialTemplate, open]);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => {
      if (e.key === 'Escape') onClose?.();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open) return null;

  const startCustom = () => {
    setTemplate(null);
    setMode('custom');
    setName('');
    setDescription('');
    setPlanType('repeat');
    setFreq('daily');
    setTime('18:00');
    setWeekdays(['1']);
    setCronExpr('0 8 * * *');
    setEnabled(true);
    setNotifyChannel('');
    setLogic('AND');
    setAction('brief');
    setConds({});
    setCustomCondition('');
    setPhase('form');
    setError('');
  };

  const submit = async () => {
    if (!name.trim()) {
      setError(t('automations.taskNameRequired'));
      return;
    }
    if (freq === 'custom' && !String(cronExpr || '').trim()) {
      setError(t('automations.cronRequired'));
      return;
    }
    setSaving(true);
    setError('');
    // 手动录入统一归类为自定义类别；模板创建仍继承模板类型
    const taskType = template?.task_type ?? 'CUSTOM';
    try {
      const { schedule_type, schedule_value, plan_type } = toSchedule(planType, freq, time, weekdays, cronExpr);
      const templateConfig = template?.card_config || {};
      const templateParams = {
        ...(template?.var_defaults || {}),
        ...(templateConfig.params || {}),
        ...(template?.params || {}),
      };
      const conditionList = presetConditionsOf(template);
      const configuredConditions = templateConfig.conditions ?? template?.conditions;
      const selectedConditions = conditionList.length ? {
        logic,
        preset: conditionList.filter((condition) => conds[condition.key]).map((condition) => condition.key),
        custom: customCondition.trim(),
        action,
      } : (
        configuredConditions && (!Array.isArray(configuredConditions) || configuredConditions.length)
          ? configuredConditions
          : undefined
      );
      const symbols = Array.isArray(template?.symbols) ? template.symbols : [];
      const universe = template?.universe || templateConfig.universe;
      const params = {
        ...templateParams,
        ...(conditionList.length ? { condition_logic: logic, action } : {}),
      };
      const row = await automationsApi.create({
        name: name.trim(),
        description: description.trim(),
        task_type: taskType,
        symbols,
        schedule_type,
        schedule_value,
        plan_type: plan_type || planType,
        source: template?.creationSource || (template ? 'template' : 'custom'),
        ...(template ? { template_id: String(template.key || template.id) } : {}),
        ...(Object.keys(params).length ? { params } : {}),
        ...(selectedConditions ? { conditions: selectedConditions } : {}),
        ...(universe ? { universe } : {}),
        ...(templateConfig.required_dimensions || template?.required_dimensions
          ? { required_dimensions: templateConfig.required_dimensions || template.required_dimensions }
          : {}),
        ...(templateConfig.optional_dimensions || template?.optional_dimensions
          ? { optional_dimensions: templateConfig.optional_dimensions || template.optional_dimensions }
          : {}),
        ...(templateConfig.metrics || template?.metrics
          ? { metrics: templateConfig.metrics || template.metrics }
          : {}),
        ...(templateConfig.output_contract || template?.output_contract
          ? { output_contract: templateConfig.output_contract || template.output_contract }
          : {}),
        ...(templateConfig.data_plan || template?.data_plan
          ? { data_plan: templateConfig.data_plan || template.data_plan }
          : {}),
        ...(templateConfig.plugin || template?.plugin
          ? { plugin: templateConfig.plugin || template.plugin }
          : {}),
        enabled,
        notify_channel: normalizeNotifyChannel(notifyChannel),
        ...(template?.timezone ? { timezone: template.timezone } : {}),
      });
      onCreated?.(row);
      onClose?.();
    } catch (err) {
      setError(err.message || t('automations.createFailed'));
    } finally {
      setSaving(false);
    }
  };

  const title = phase === 'pick'
    ? t('automations.createTitle')
    : mode === 'template'
      ? `${t('automations.fromTemplate')}${template ? ` · ${template.id}` : ''}`
      : t('automations.customCreate');
  const templatePrompt = templatePromptOf(template);
  const conditionList = presetConditionsOf(template);

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-card auto-create-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">{title}</h2>
          <button type="button" className="wl-close-circle" onClick={onClose} aria-label={t('common.close')}>
            ×
          </button>
        </div>

        {phase === 'pick' && (
          <>
            <p className="wizard-lead">{t('automations.pickHint')}</p>
            <div className="auto-create-pick">
              <button type="button" className="auto-create-pick-card" onClick={() => setPhase('templates')}>
                <div className="auto-create-pick-kicker">{t('automations.recommended')}</div>
                <h3>{t('automations.fromTemplate')}</h3>
                <p>{t('automations.templateHint')}</p>
              </button>
              <button type="button" className="auto-create-pick-card" onClick={startCustom}>
                <div className="auto-create-pick-kicker">DIY</div>
                <h3>{t('automations.customCreate')}</h3>
                <p>{t('automations.customHint')}</p>
              </button>
            </div>
          </>
        )}

        {phase === 'templates' && (
          <>
            <p className="wizard-lead">{t('automations.selectTemplateHint')}</p>
            <div className="auto-tpl-list">
              {templates.map((tpl) => {
                const displayTpl = localizeTemplate(tpl, t);
                return (
                <button
                  key={tpl.id}
                  type="button"
                  className="auto-tpl-row"
                  onClick={() => fillFromTemplate(tpl)}
                >
                  <span className="auto-tpl-badge">{tpl.id}</span>
                  <span className="auto-tpl-copy">
                    <strong>{displayTpl.title}</strong>
                    <em>{displayTpl.desc}</em>
                  </span>
                  <span className="auto-tpl-plan">{displayTpl.scheduleHint || t('automations.daily')}</span>
                </button>
                );
              })}
            </div>
            <div className="modal-actions">
              <button type="button" className="btn-secondary" onClick={() => setPhase('pick')}>{t('common.back')}</button>
            </div>
          </>
        )}

        {phase === 'form' && (
          <>
            <p className="wizard-lead">
              {mode === 'template'
                ? t('automations.templatePrefillHint')
                : t('automations.customFormHint')}
            </p>
            {error && <div className="auth-error">{error}</div>}
            <div className="form-stack">
              <div className="field-block">
                <label className="field-label" htmlFor="acw-name">{t('automations.name')}</label>
                <input id="acw-name" className="input" value={name} onChange={(e) => setName(e.target.value)} />
              </div>
              <div className="field-block">
                <label className="field-label" htmlFor="acw-desc">{t('automations.shortDescription')}</label>
                <textarea
                  id="acw-desc"
                  className="input input-area"
                  rows={4}
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                />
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
                  <label className="field-label" htmlFor="acw-custom-condition">
                    {t('automations.customCondition')}
                  </label>
                  <input
                    id="acw-custom-condition"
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
                      <label className="field-label" htmlFor="acw-action">{t('automations.triggerAction')}</label>
                      <div className="select-wrap">
                        <select
                          id="acw-action"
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
              <NotifyChannelSelect
                id="acw-notify"
                value={notifyChannel}
                disabled={saving}
                onChange={(next) => setNotifyChannel(next || '')}
              />
              {!notifyChannel && (
                <p className="auto-notify-warning">{t('automations.notifyMissingCreateHint')}</p>
              )}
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
                idPrefix="acw"
              />
              <div className="field-block">
                <div className="field-switch">
                  <label className="field-label" htmlFor="acw-enabled" style={{ marginBottom: 0 }}>{t('automations.enabled')}</label>
                  <label className="switch">
                    <input
                      id="acw-enabled"
                      type="checkbox"
                      checked={enabled}
                      onChange={(e) => setEnabled(e.target.checked)}
                    />
                    <span className="switch-slider" />
                  </label>
                </div>
              </div>

              <div className="modal-actions">
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => setPhase(mode === 'template' ? 'templates' : 'pick')}
                  disabled={saving}
                >
                  {t('common.back')}
                </button>
                <button type="button" className="btn-primary" onClick={submit} disabled={saving}>
                  {saving ? t('automations.creating') : t('automations.createNow')}
                </button>
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
