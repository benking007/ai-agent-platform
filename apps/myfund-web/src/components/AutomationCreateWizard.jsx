import { useEffect, useState } from 'react';
import { automationsApi, templatesApi } from '../api/client.js';
import { normalizeTemplate, TASK_TEMPLATES } from '../data/templates.js';
import { localizeTemplate } from '../lib/templateCopy.js';
import { toSchedule } from '../lib/automationUtils.js';
import { normalizeNotifyChannel } from '../lib/channelUtils.js';
import { useTranslation } from '../lib/i18n.js';
import NotifyChannelSelect from './NotifyChannelSelect.jsx';
import ScheduleFields from './ScheduleFields.jsx';

export default function AutomationCreateWizard({ open, onClose, onCreated }) {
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
    setError('');
    setSaving(false);
  };

  useEffect(() => {
    if (open) reset();
    // 仅在打开瞬间复位，避免父组件重渲染把表单冲掉
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  useEffect(() => {
    if (!open) return undefined;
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
  }, [open]);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => {
      if (e.key === 'Escape') onClose?.();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open) return null;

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
    setPhase('form');
    setError('');
  };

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
      const row = await automationsApi.create({
        name: name.trim(),
        description: description.trim(),
        task_type: taskType,
        symbols: [],
        schedule_type,
        schedule_value,
        plan_type: plan_type || planType,
        source: template ? 'template' : 'custom',
        ...(template ? { template_id: String(template.key || template.id) } : {}),
        ...(Object.keys(templateParams).length ? { params: templateParams } : {}),
        ...(templateConfig.conditions || template?.conditions
          ? { conditions: templateConfig.conditions || template.conditions }
          : {}),
        ...(templateConfig.universe || template?.universe
          ? { universe: templateConfig.universe || template.universe }
          : {}),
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
