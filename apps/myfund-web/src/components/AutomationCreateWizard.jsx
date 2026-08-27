import { useEffect, useState } from 'react';
import { automationsApi } from '../api/client.js';
import { TASK_TEMPLATES } from '../data/templates.js';
import { toSchedule } from '../lib/automationUtils.js';
import { appendChannelHint, normalizeNotifyChannel, platformDisplayName } from '../lib/channelUtils.js';
import NotifyChannelSelect from './NotifyChannelSelect.jsx';
import ScheduleFields from './ScheduleFields.jsx';

export default function AutomationCreateWizard({ open, onClose, onCreated }) {
  const [phase, setPhase] = useState('pick');
  const [mode, setMode] = useState(null);
  const [template, setTemplate] = useState(null);
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [planType, setPlanType] = useState('repeat');
  const [freq, setFreq] = useState('daily');
  const [time, setTime] = useState('18:00');
  const [weekdays, setWeekdays] = useState(['1']);
  const [cronExpr, setCronExpr] = useState('0 8 * * *');
  const [enabled, setEnabled] = useState(true);
  const [notifyChannel, setNotifyChannel] = useState('');
  const [promptText, setPromptText] = useState('');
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
    setPromptText('');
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
    setPromptText('');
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
    setPromptText('');
    setPhase('form');
    setError('');
  };

  const changeNotifyChannel = (next) => {
    const platform = next || '';
    setNotifyChannel(platform);
    setPromptText((prev) => appendChannelHint(prev, platform ? platformDisplayName(platform) : ''));
  };

  const submit = async () => {
    if (!name.trim()) {
      setError('请填写任务名称');
      return;
    }
    if (freq === 'custom' && !String(cronExpr || '').trim()) {
      setError('请填写 cron 表达式');
      return;
    }
    setSaving(true);
    setError('');
    let prompt = '';
    let promptFailed = false;
    try {
      const data = await automationsApi.generate({
        name: name.trim(),
        description: description.trim(),
        task_type: template?.task_type,
        symbols: [],
      });
      prompt = data?.prompt || '';
    } catch {
      promptFailed = true;
      prompt = '';
    }
    try {
      const { schedule_type, schedule_value } = toSchedule(planType, freq, time, weekdays, cronExpr);
      const channelLabel = notifyChannel ? platformDisplayName(notifyChannel) : '';
      const hinted = appendChannelHint(prompt || promptText, channelLabel);
      const row = await automationsApi.create({
        name: name.trim(),
        description: description.trim(),
        prompt: hinted,
        task_type: template?.task_type,
        symbols: [],
        schedule_type,
        schedule_value,
        enabled,
        notify_channel: normalizeNotifyChannel(notifyChannel),
      });
      onCreated?.(row, { promptFailed });
      onClose?.();
    } catch (err) {
      setError(err.message || '创建失败');
    } finally {
      setSaving(false);
    }
  };

  const title = phase === 'pick'
    ? '新建自动化'
    : mode === 'template'
      ? `从模板创建${template ? ` · ${template.id}` : ''}`
      : '自定义创建';

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-card auto-create-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">{title}</h2>
          <button type="button" className="wl-close-circle" onClick={onClose} aria-label="关闭">
            ×
          </button>
        </div>

        {phase === 'pick' && (
          <>
            <p className="wizard-lead">选择从模板起步，或完全自定义任务说明。</p>
            <div className="auto-create-pick">
              <button type="button" className="auto-create-pick-card" onClick={() => setPhase('templates')}>
                <div className="auto-create-pick-kicker">推荐</div>
                <h3>从模板创建</h3>
                <p>W1–W6 内置研究任务，预填名称、说明与推荐计划。</p>
              </button>
              <button type="button" className="auto-create-pick-card" onClick={startCustom}>
                <div className="auto-create-pick-kicker">DIY</div>
                <h3>自定义创建</h3>
                <p>自己写名称与简要说明，确认后立即创建。</p>
              </button>
            </div>
          </>
        )}

        {phase === 'templates' && (
          <>
            <p className="wizard-lead">点选一张模板，进入预填表单。</p>
            <div className="auto-tpl-list">
              {TASK_TEMPLATES.map((tpl) => (
                <button
                  key={tpl.id}
                  type="button"
                  className="auto-tpl-row"
                  onClick={() => fillFromTemplate(tpl)}
                >
                  <span className="auto-tpl-badge">{tpl.id}</span>
                  <span className="auto-tpl-copy">
                    <strong>{tpl.title}</strong>
                    <em>{tpl.desc}</em>
                  </span>
                  <span className="auto-tpl-plan">{tpl.scheduleHint || '每天'}</span>
                </button>
              ))}
            </div>
            <div className="modal-actions">
              <button type="button" className="btn-secondary" onClick={() => setPhase('pick')}>返回</button>
            </div>
          </>
        )}

        {phase === 'form' && (
          <>
            <p className="wizard-lead">
              {mode === 'template'
                ? '已按模板预填，可修改后立即创建。'
                : '填写名称、说明与计划后立即创建。'}
            </p>
            {error && <div className="auth-error">{error}</div>}
            <div className="form-stack">
              <div className="field-block">
                <label className="field-label" htmlFor="acw-name">名称</label>
                <input id="acw-name" className="input" value={name} onChange={(e) => setName(e.target.value)} />
              </div>
              <div className="field-block">
                <label className="field-label" htmlFor="acw-desc">简要说明</label>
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
                onChange={changeNotifyChannel}
              />
              <div className="field-block">
                <label className="field-label" htmlFor="acw-prompt">任务提示词</label>
                <textarea
                  id="acw-prompt"
                  className="input input-area auto-prompt-textarea"
                  rows={6}
                  value={promptText}
                  onChange={(e) => setPromptText(e.target.value)}
                  placeholder="创建时会自动生成提示词；选定渠道后会在末尾追加推送行。"
                />
              </div>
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
                  <label className="field-label" htmlFor="acw-enabled" style={{ marginBottom: 0 }}>启用自动化</label>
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
                  返回
                </button>
                <button type="button" className="btn-primary" onClick={submit} disabled={saving}>
                  {saving ? '任务创建者正在撰写提示词…' : '立即创建'}
                </button>
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
