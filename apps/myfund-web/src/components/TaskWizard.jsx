import { useEffect, useState } from 'react';
import { automationsApi } from '../api/client.js';
import {
  FREQ_OPTIONS,
  PLAN_OPTIONS,
  WEEKDAYS,
  toSchedule,
} from '../lib/automationUtils.js';
import { useTranslation } from '../lib/i18n.js';

export { toSchedule } from '../lib/automationUtils.js';

function presetConditionsOf(template) {
  const raw = template?.card_config?.conditions || template?.conditions || [];
  if (!Array.isArray(raw)) return [];
  return raw.filter((item) => item && item.key && item.key !== 'custom');
}

const ACTION_OPTIONS = [
  { value: 'brief', labelKey: 'automations.actionBrief' },
  { value: 'notify', labelKey: 'automations.actionNotify' },
];

function scheduleSummary({ planType, freq, time, weekdays, cronExpr, enabled }, translateLabel) {
  const freqOption = FREQ_OPTIONS.find((f) => f.value === freq);
  const freqLabel = freqOption ? translateLabel(freqOption.labelKey) : freq;
  const { schedule_type, schedule_value } = toSchedule(planType, freq, time, weekdays, cronExpr);
  let when = `${freqLabel} ${time}`;
  if (freq === 'weekly') {
    const labels = WEEKDAYS.filter((d) => (weekdays || []).includes(d.value)).map((d) => translateLabel(d.labelKey));
    when = `${translateLabel('automations.weekly')} ${labels.join(translateLabel('common.listSeparator')) || translateLabel('automations.mon')} ${time}`;
  } else if (freq === '30m') {
    when = translateLabel('automations.every30m');
  } else if (freq === 'hourly') {
    when = translateLabel('automations.hourlyZeroMinute');
  } else if (freq === 'custom') {
    when = translateLabel('automations.cronSchedule', { value: schedule_value, timezone: '' }).replace(/ · $/, '');
  } else if (planType === 'once') {
    when = `${translateLabel('automations.once')} ${time}`;
  }
  return { when, schedule_type, schedule_value, enabled };
}

export default function TaskWizard({ open, template, onClose, onCreated }) {
  const { t } = useTranslation();
  const [step, setStep] = useState('form');
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [planType, setPlanType] = useState('repeat');
  const [freq, setFreq] = useState('daily');
  const [time, setTime] = useState('08:30');
  const [startTime, setStartTime] = useState('');
  const [weekdays, setWeekdays] = useState(['1']);
  const [cronExpr, setCronExpr] = useState('0 8 * * *');
  const [enabled, setEnabled] = useState(true);
  const [logic, setLogic] = useState('AND');
  const [action, setAction] = useState('brief');
  const [conds, setConds] = useState({});
  const [customCondition, setCustomCondition] = useState('');
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [created, setCreated] = useState(null);

  useEffect(() => {
    if (!open || !template) return;
    setStep('form');
    setName(template.defaultName || template.title);
    setDescription(template.defaultDesc || '');
    setPlanType(template.planType || 'repeat');
    setFreq(template.freq || 'daily');
    setTime(template.time || (template.id === 'W6' ? '08:30' : '09:30'));
    setStartTime('');
    setWeekdays(['1']);
    setCronExpr('0 8 * * *');
    setEnabled(true);
    setLogic('AND');
    setAction('brief');
    const next = {};
    presetConditionsOf(template).forEach((c, i) => {
      next[c.key] = i < 2;
    });
    setConds(next);
    setCustomCondition('');
    setError('');
    setSaving(false);
    setCreated(null);
  }, [open, template]);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open || !template) return null;

  const isW3 = template.task_type === 'W3_CONDITION';
  const conditionList = presetConditionsOf(template);
  const rawConditions = template.card_config?.conditions || template.conditions || [];
  const hasConditions = isW3 || conditionList.length > 0 || (Array.isArray(rawConditions) && rawConditions.length > 0);
  const showFreq = planType === 'repeat';
  const showTime = planType === 'once' || freq === 'daily' || freq === 'weekly';
  const showWeekly = showFreq && freq === 'weekly';
  const showInterval30 = showFreq && freq === '30m';
  const showHourly = showFreq && freq === 'hourly';
  const showCustom = showFreq && freq === 'custom';

  const toggleDay = (value) => {
    setWeekdays((prev) => {
      if (prev.includes(value)) {
        const next = prev.filter((d) => d !== value);
        return next.length ? next : prev;
      }
      return [...prev, value];
    });
  };

  const submit = async () => {
    setError('');
    if (showCustom && !String(cronExpr || '').trim()) {
      setError(t('automations.cronRequired'));
      return;
    }
    setSaving(true);
    try {
      const { schedule_type, schedule_value, plan_type } = toSchedule(planType, freq, time, weekdays, cronExpr);
      const preset = conditionList.filter((c) => conds[c.key]).map((c) => c.key);
      const custom = customCondition.trim();
      const conditions = hasConditions ? {
        logic,
        preset,
        custom,
        action,
      } : undefined;
      const templateConfig = template.card_config || {};
      const symbols = Array.isArray(template.symbols) ? template.symbols : [];
      const defaultParams = {
        ...(template.var_defaults || {}),
        ...(templateConfig.params || {}),
        ...(template.params || {}),
      };
      const params = {
        ...defaultParams,
        ...(conditions ? { condition_logic: logic, action } : {}),
      };
      const universe = template.universe || templateConfig.universe || {
        mode: symbols.length ? 'snapshot' : 'dynamic',
        asset_type: template.task_type?.startsWith('F') ? 'fund' : 'stock',
        ...(symbols.length ? { symbols } : { ref: 'watchlist' }),
      };
      const row = await automationsApi.create({
        name: name.trim() || template.defaultName,
        description: description.trim(),
        task_type: template.task_type,
        schedule_type,
        schedule_value,
        plan_type: plan_type || planType,
        source: 'watchlist',
        template_id: String(template.key || template.id),
        symbols,
        universe,
        ...(Object.keys(params).length ? { params } : {}),
        ...(templateConfig.required_dimensions || template.required_dimensions
          ? { required_dimensions: templateConfig.required_dimensions || template.required_dimensions }
          : {}),
        ...(templateConfig.optional_dimensions || template.optional_dimensions
          ? { optional_dimensions: templateConfig.optional_dimensions || template.optional_dimensions }
          : {}),
        ...(templateConfig.metrics || template.metrics
          ? { metrics: templateConfig.metrics || template.metrics }
          : {}),
        ...(templateConfig.output_contract || template.output_contract
          ? { output_contract: templateConfig.output_contract || template.output_contract }
          : {}),
        ...(templateConfig.data_plan || template.data_plan
          ? { data_plan: templateConfig.data_plan || template.data_plan }
          : {}),
        ...(templateConfig.plugin || template.plugin
          ? { plugin: templateConfig.plugin || template.plugin }
          : {}),
        enabled,
        timezone: template.timezone || 'Asia/Shanghai',
        ...(conditions ? { conditions } : {}),
      });
      setCreated(row);
      setStep('success');
      onCreated?.(row);
    } catch (err) {
      setError(err.message || t('automations.createFailed'));
    } finally {
      setSaving(false);
    }
  };

  const goNext = (e) => {
    e.preventDefault();
    if (!name.trim()) {
      setError(t('automations.taskNameRequired'));
      return;
    }
    if (hasConditions && step === 'form') {
      setError('');
      setStep('conditions');
      return;
    }
    submit();
  };

  const freqOption = FREQ_OPTIONS.find((f) => f.value === freq);
  const planOption = PLAN_OPTIONS.find((p) => p.value === planType);
  const freqLabel = freqOption ? t(freqOption.labelKey) : freq;
  const planLabel = planOption ? t(planOption.labelKey) : planType;
  const summary = scheduleSummary({ planType, freq, time, weekdays, cronExpr, enabled }, t);

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className={`modal-card wizard-card${step === 'success' ? ' wizard-success' : ''}`} onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <div>
            <h2 className="modal-title">
              {step === 'success' ? created?.name || name : step === 'conditions' ? t('automations.conditions') : t('automations.createTitle')}
            </h2>
            {step === 'success' && <span className="status-badge">{t('automations.created')}</span>}
          </div>
          <button className="modal-close" onClick={onClose} aria-label={t('common.close')}>
            ×
          </button>
        </div>

        {step === 'form' && (
          <>
            <p className="wizard-lead">
              {t('automations.independentHint')}
            </p>
            {error && <div className="auth-error">{error}</div>}
            <form onSubmit={goNext} className="form-stack">
              <div className="field-block">
                <label className="field-label" htmlFor="wiz-name">{t('automations.name')}</label>
                <input id="wiz-name" className="input" value={name} onChange={(e) => setName(e.target.value)} />
              </div>
              <div className="field-block">
                <label className="field-label" htmlFor="wiz-desc">{t('automations.description')}</label>
                <textarea
                  id="wiz-desc"
                  className="input input-area"
                  rows={5}
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                />
                <p className="modal-help">{t('automations.descriptionHint')}</p>
              </div>
              <div className="field-block">
                <label className="field-label" htmlFor="wiz-plan">{t('automations.scheduleType')}</label>
                <div className="select-wrap">
                  <select id="wiz-plan" className="input select-input" value={planType} onChange={(e) => setPlanType(e.target.value)}>
                    {PLAN_OPTIONS.map((o) => (
                      <option key={o.value} value={o.value}>{t(o.labelKey)}</option>
                    ))}
                  </select>
                </div>
              </div>
              {showFreq && (
                <div className="field-block">
                  <label className="field-label" htmlFor="wiz-freq">{t('automations.frequency')}</label>
                  <div className="select-wrap">
                    <select id="wiz-freq" className="input select-input" value={freq} onChange={(e) => setFreq(e.target.value)}>
                      {FREQ_OPTIONS.map((o) => (
                        <option key={o.value} value={o.value}>{t(o.labelKey)}</option>
                      ))}
                    </select>
                  </div>
                </div>
              )}
              {showWeekly && (
                <div className="field-block">
                  <span className="field-label">{t('automations.weekdays')}</span>
                  <div className="chip-row">
                    {WEEKDAYS.map((d) => (
                      <button
                        key={d.value}
                        type="button"
                        className={`chip${weekdays.includes(d.value) ? ' on' : ''}`}
                        onClick={() => toggleDay(d.value)}
                      >
                        {t(d.labelKey)}
                      </button>
                    ))}
                  </div>
                </div>
              )}
              {showTime && (
                <div className="field-block">
                  <label className="field-label" htmlFor="wiz-time">{t('automations.time')}</label>
                  <div className="time-wrap">
                    <input id="wiz-time" className="input" type="time" value={time} onChange={(e) => setTime(e.target.value)} />
                  </div>
                  <p className="modal-help">{t('automations.timezoneHint')}</p>
                </div>
              )}
              {showInterval30 && (
                <div className="field-block">
                  <label className="field-label" htmlFor="wiz-start">{t('automations.startTimeOptional')}</label>
                  <div className="time-wrap">
                    <input id="wiz-start" className="input" type="time" value={startTime} onChange={(e) => setStartTime(e.target.value)} />
                  </div>
                  <p className="modal-help">{t('automations.startTimeHint')}</p>
                </div>
              )}
              {showHourly && (
                <p className="modal-help">{t('automations.hourlyHint')}</p>
              )}
              {showCustom && (
                <div className="field-block">
                  <label className="field-label" htmlFor="wiz-cron">{t('automations.cron')}</label>
                  <input
                    id="wiz-cron"
                    className="input"
                    value={cronExpr}
                    onChange={(e) => setCronExpr(e.target.value)}
                    placeholder="0 8 * * *"
                  />
                  <p className="modal-help">{t('automations.cronHint')}</p>
                </div>
              )}
              <div className="field-block">
                <div className="field-switch">
                  <label className="field-label" htmlFor="wiz-enabled" style={{ marginBottom: 0 }}>{t('automations.enabled')}</label>
                  <label className="switch">
                    <input
                      id="wiz-enabled"
                      type="checkbox"
                      checked={enabled}
                      onChange={(e) => setEnabled(e.target.checked)}
                    />
                    <span className="switch-slider" />
                  </label>
                </div>
              </div>
              <div className="modal-actions">
                <button type="button" className="btn-secondary" onClick={onClose}>{t('common.cancel')}</button>
                <button type="submit" className="btn-primary" disabled={saving}>
                  {hasConditions ? t('automations.nextConditions') : saving ? t('automations.creating') : t('automations.createTask')}
                </button>
              </div>
            </form>
          </>
        )}

        {step === 'conditions' && (
          <>
            <p className="wizard-lead">{t('automations.conditionsHint')}</p>
            {error && <div className="auth-error">{error}</div>}
            <div className="cond-list">
              {conditionList.map((c) => (
                <label key={c.key} className={`cond-item${conds[c.key] ? ' on' : ''}`}>
                  <input
                    type="checkbox"
                    checked={!!conds[c.key]}
                    onChange={() => setConds((prev) => ({ ...prev, [c.key]: !prev[c.key] }))}
                  />
                  <span>{c.label}</span>
                </label>
              ))}
            </div>
            <div className="field-block">
              <label className="field-label" htmlFor="wiz-custom-cond">{t('automations.customCondition')}</label>
              <input
                id="wiz-custom-cond"
                className="input"
                value={customCondition}
                onChange={(e) => setCustomCondition(e.target.value)}
                placeholder={t('automations.customConditionPlaceholder')}
              />
            </div>
            <div className="field-block">
              <span className="field-label">{t('automations.logic')}</span>
              <div className="logic-row">
                {['AND', 'OR'].map((v) => (
                  <button
                    key={v}
                    type="button"
                    className={`logic-btn${logic === v ? ' active' : ''}`}
                    onClick={() => setLogic(v)}
                  >
                    {v}
                  </button>
                ))}
              </div>
            </div>
            <div className="field-block">
              <label className="field-label" htmlFor="wiz-action">{t('automations.triggerAction')}</label>
              <div className="select-wrap">
                <select id="wiz-action" className="input select-input" value={action} onChange={(e) => setAction(e.target.value)}>
                  {ACTION_OPTIONS.map((o) => (
                    <option key={o.value} value={o.value}>{t(o.labelKey)}</option>
                  ))}
                </select>
              </div>
            </div>
            <div className="modal-actions">
              <button type="button" className="btn-secondary" onClick={() => setStep('form')}>{t('common.back')}</button>
              <button type="button" className="btn-primary" onClick={submit} disabled={saving}>
                {saving ? t('automations.creating') : t('automations.createTask')}
              </button>
            </div>
          </>
        )}

        {step === 'success' && (
          <>
            <p className="wizard-lead">
              {t('automations.createdHint')}{created?.enabled === false ? ` (${t('automations.disabledParenthetical')})` : ''} {summary.when} · Asia/Shanghai
            </p>
            <div className="summary-block">
              <div className="field-label">{t('automations.description')}</div>
              <p className="summary-text">{created?.description || description}</p>
            </div>
            <div className="summary-grid">
              <div>
                <div className="field-label">{t('automations.scheduleType')}</div>
                <div className="summary-value">{planLabel}</div>
              </div>
              <div>
                <div className="field-label">{t('automations.frequency')}</div>
                <div className="summary-value">{freqLabel}{showTime ? ` ${time}` : ''}</div>
              </div>
            </div>
            <div className="modal-actions">
              <button type="button" className="btn-primary" onClick={onClose}>{t('automations.finish')}</button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
