import { useEffect, useState } from 'react';
import { automationsApi } from '../api/client.js';
import {
  FREQ_OPTIONS,
  PLAN_OPTIONS,
  WEEKDAYS,
  toSchedule,
} from '../lib/automationUtils.js';

export { toSchedule } from '../lib/automationUtils.js';

const ACTION_OPTIONS = [
  { value: 'brief', label: '生成解读提醒' },
  { value: 'notify', label: '仅推送通知' },
];

function scheduleSummary({ planType, freq, time, weekdays, cronExpr, enabled }) {
  const freqLabel = FREQ_OPTIONS.find((f) => f.value === freq)?.label || freq;
  const { schedule_type, schedule_value } = toSchedule(planType, freq, time, weekdays, cronExpr);
  let when = `${freqLabel} ${time}`;
  if (freq === 'weekly') {
    const labels = WEEKDAYS.filter((d) => (weekdays || []).includes(d.value)).map((d) => d.label);
    when = `每周 ${labels.join('、') || '周一'} ${time}`;
  } else if (freq === '30m') {
    when = '每 30 分钟';
  } else if (freq === 'hourly') {
    when = '每小时第 0 分';
  } else if (freq === 'custom') {
    when = `cron ${schedule_value}`;
  } else if (planType === 'once') {
    when = `单次 ${time}`;
  }
  return { when, schedule_type, schedule_value, enabled };
}

export default function TaskWizard({ open, template, onClose, onCreated }) {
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
    (template.conditions || []).forEach((c, i) => {
      next[c.key] = i < 2;
    });
    setConds(next);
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
  const showFreq = planType === 'repeat';
  const showTime = planType === 'once' || freq === 'daily' || freq === 'weekly';
  const showWeekly = showFreq && freq === 'weekly';
  const showInterval30 = showFreq && freq === '30m';
  const showHourly = showFreq && freq === 'hourly';
  const showCustom = showFreq && freq === 'custom';

  const buildDescription = () => {
    if (!isW3) return description.trim();
    const picked = (template.conditions || []).filter((c) => conds[c.key]).map((c) => c.label);
    const extra = picked.length
      ? `\n触发条件（${logic}）：${picked.join(` ${logic} `)}。动作：${
          ACTION_OPTIONS.find((a) => a.value === action)?.label || action
        }。`
      : '';
    return `${description.trim()}${extra}`;
  };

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
      setError('请填写 cron 表达式');
      return;
    }
    setSaving(true);
    try {
      const { schedule_type, schedule_value } = toSchedule(planType, freq, time, weekdays, cronExpr);
      const row = await automationsApi.create({
        name: name.trim() || template.defaultName,
        description: buildDescription(),
        task_type: template.task_type,
        schedule_type,
        schedule_value,
        symbols: Array.isArray(template.symbols) ? template.symbols : [],
        enabled,
        timezone: template.timezone || 'Asia/Shanghai',
      });
      setCreated(row);
      setStep('success');
      onCreated?.(row);
    } catch (err) {
      setError(err.message || '创建失败');
    } finally {
      setSaving(false);
    }
  };

  const goNext = (e) => {
    e.preventDefault();
    if (!name.trim()) {
      setError('请填写任务名称');
      return;
    }
    if (isW3 && step === 'form') {
      setError('');
      setStep('conditions');
      return;
    }
    submit();
  };

  const freqLabel = FREQ_OPTIONS.find((f) => f.value === freq)?.label || freq;
  const planLabel = PLAN_OPTIONS.find((p) => p.value === planType)?.label || planType;
  const summary = scheduleSummary({ planType, freq, time, weekdays, cronExpr, enabled });

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className={`modal-card wizard-card${step === 'success' ? ' wizard-success' : ''}`} onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <div>
            <h2 className="modal-title">
              {step === 'success' ? created?.name || name : step === 'conditions' ? '条件配置' : '创建自动化'}
            </h2>
            {step === 'success' && <span className="status-badge">已创建</span>}
          </div>
          <button className="modal-close" onClick={onClose} aria-label="关闭">
            ×
          </button>
        </div>

        {step === 'form' && (
          <>
            <p className="wizard-lead">
              myfund 会独立执行这个任务，不会等待输入或审批。
            </p>
            {error && <div className="auth-error">{error}</div>}
            <form onSubmit={goNext} className="form-stack">
              <div className="field-block">
                <label className="field-label" htmlFor="wiz-name">名称</label>
                <input id="wiz-name" className="input" value={name} onChange={(e) => setName(e.target.value)} />
              </div>
              <div className="field-block">
                <label className="field-label" htmlFor="wiz-desc">任务说明</label>
                <textarea
                  id="wiz-desc"
                  className="input input-area"
                  rows={5}
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                />
                <p className="modal-help">请写成无需追问即可独立完成的完整任务。</p>
              </div>
              <div className="field-block">
                <label className="field-label" htmlFor="wiz-plan">计划类型</label>
                <div className="select-wrap">
                  <select id="wiz-plan" className="input select-input" value={planType} onChange={(e) => setPlanType(e.target.value)}>
                    {PLAN_OPTIONS.map((o) => (
                      <option key={o.value} value={o.value}>{o.label}</option>
                    ))}
                  </select>
                </div>
              </div>
              {showFreq && (
                <div className="field-block">
                  <label className="field-label" htmlFor="wiz-freq">执行频率</label>
                  <div className="select-wrap">
                    <select id="wiz-freq" className="input select-input" value={freq} onChange={(e) => setFreq(e.target.value)}>
                      {FREQ_OPTIONS.map((o) => (
                        <option key={o.value} value={o.value}>{o.label}</option>
                      ))}
                    </select>
                  </div>
                </div>
              )}
              {showWeekly && (
                <div className="field-block">
                  <span className="field-label">星期几</span>
                  <div className="chip-row">
                    {WEEKDAYS.map((d) => (
                      <button
                        key={d.value}
                        type="button"
                        className={`chip${weekdays.includes(d.value) ? ' on' : ''}`}
                        onClick={() => toggleDay(d.value)}
                      >
                        {d.label}
                      </button>
                    ))}
                  </div>
                </div>
              )}
              {showTime && (
                <div className="field-block">
                  <label className="field-label" htmlFor="wiz-time">时间</label>
                  <div className="time-wrap">
                    <input id="wiz-time" className="input" type="time" value={time} onChange={(e) => setTime(e.target.value)} />
                  </div>
                  <p className="modal-help">时区固定 Asia/Shanghai。</p>
                </div>
              )}
              {showInterval30 && (
                <div className="field-block">
                  <label className="field-label" htmlFor="wiz-start">开始时间（可选）</label>
                  <div className="time-wrap">
                    <input id="wiz-start" className="input" type="time" value={startTime} onChange={(e) => setStartTime(e.target.value)} />
                  </div>
                  <p className="modal-help">每 30 分钟执行一次。开始时间仅作说明，调度按 interval=30m。</p>
                </div>
              )}
              {showHourly && (
                <p className="modal-help">每小时第 0 分执行（interval=1h）。时区 Asia/Shanghai。</p>
              )}
              {showCustom && (
                <div className="field-block">
                  <label className="field-label" htmlFor="wiz-cron">cron 表达式</label>
                  <input
                    id="wiz-cron"
                    className="input"
                    value={cronExpr}
                    onChange={(e) => setCronExpr(e.target.value)}
                    placeholder="0 8 * * *"
                  />
                  <p className="modal-help">五段 cron（分 时 日 月 周），时区固定 Asia/Shanghai。</p>
                </div>
              )}
              <div className="field-block">
                <div className="field-switch">
                  <label className="field-label" htmlFor="wiz-enabled" style={{ marginBottom: 0 }}>启用自动化</label>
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
                <button type="button" className="btn-secondary" onClick={onClose}>取消</button>
                <button type="submit" className="btn-primary" disabled={saving}>
                  {isW3 ? '下一步：条件' : saving ? '创建中…' : '创建任务'}
                </button>
              </div>
            </form>
          </>
        )}

        {step === 'conditions' && (
          <>
            <p className="wizard-lead">满足以下条件时触发，可用 AND / OR 组合。</p>
            {error && <div className="auth-error">{error}</div>}
            <div className="cond-list">
              {(template.conditions || []).map((c) => (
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
              <span className="field-label">逻辑连接</span>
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
              <label className="field-label" htmlFor="wiz-action">触发动作</label>
              <div className="select-wrap">
                <select id="wiz-action" className="input select-input" value={action} onChange={(e) => setAction(e.target.value)}>
                  {ACTION_OPTIONS.map((o) => (
                    <option key={o.value} value={o.value}>{o.label}</option>
                  ))}
                </select>
              </div>
            </div>
            <div className="modal-actions">
              <button type="button" className="btn-secondary" onClick={() => setStep('form')}>返回</button>
              <button type="button" className="btn-primary" onClick={submit} disabled={saving}>
                {saving ? '创建中…' : '创建任务'}
              </button>
            </div>
          </>
        )}

        {step === 'success' && (
          <>
            <p className="wizard-lead">
              已创建{created?.enabled === false ? '（未启用）' : ''}，可在「自动化」页查看。{summary.when} · Asia/Shanghai
            </p>
            <div className="summary-block">
              <div className="field-label">任务说明</div>
              <p className="summary-text">{created?.description || description}</p>
            </div>
            <div className="summary-grid">
              <div>
                <div className="field-label">计划类型</div>
                <div className="summary-value">{planLabel}</div>
              </div>
              <div>
                <div className="field-label">执行频率</div>
                <div className="summary-value">{freqLabel}{showTime ? ` ${time}` : ''}</div>
              </div>
            </div>
            <div className="modal-actions">
              <button type="button" className="btn-primary" onClick={onClose}>完成</button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
