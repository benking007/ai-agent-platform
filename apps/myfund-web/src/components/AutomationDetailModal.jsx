import { useEffect, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { automationsApi } from '../api/client.js';
import {
  canMutateAutomation,
  canRunAutomation,
  displayPromptText,
  fromSchedule,
  isBuilding,
  isConflictError,
  scheduleText,
  taskStatusLabel,
  taskStatusTone,
  templateBadge,
  toSchedule,
} from '../lib/automationUtils.js';
import { appendChannelHint, normalizeNotifyChannel, platformDisplayName } from '../lib/channelUtils.js';
import NotifyChannelSelect from './NotifyChannelSelect.jsx';
import ScheduleFields from './ScheduleFields.jsx';

const EMPTY_PROMPT_HINT = '暂无任务提示词（可从模板或自定义生成）';

function hydrateForm(row) {
  const sched = fromSchedule(row?.schedule_type, row?.schedule_value);
  return {
    name: row?.name || '',
    description: row?.description || '',
    promptText: row?.prompt || '',
    notifyChannel: normalizeNotifyChannel(row?.notify_channel) || '',
    ...sched,
  };
}

export default function AutomationDetailModal({
  open,
  row,
  onClose,
  onUpdated,
  onRan,
  onAskDelete,
}) {
  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState(() => hydrateForm(row));
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [running, setRunning] = useState(false);

  useEffect(() => {
    if (!open) return;
    setEditing(false);
    setForm(hydrateForm(row));
    setError('');
    setSaving(false);
    setRunning(false);
  }, [open, row]);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => {
      if (e.key === 'Escape') onClose?.();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open || !row) return null;

  const tone = taskStatusTone(row);
  const badge = templateBadge(row.task_type);
  const promptView = displayPromptText(row.prompt, row.description);
  const paused = tone === 'paused';
  const building = isBuilding(row);
  const canMutate = canMutateAutomation(row);
  const canRun = canRunAutomation(row);
  const lockTitle = building ? '任务构建中' : !canRun ? '构建失败，不可执行' : undefined;

  const patchForm = (partial) => setForm((prev) => ({ ...prev, ...partial }));

  const save = async () => {
    if (!form.name.trim()) {
      setError('请填写任务名称');
      return;
    }
    setSaving(true);
    setError('');
    try {
      const { schedule_type, schedule_value } = toSchedule(
        form.planType,
        form.freq,
        form.time,
        form.weekdays,
        form.cronExpr,
      );
      const next = await automationsApi.update(row.id, {
        name: form.name.trim(),
        description: form.description.trim(),
        prompt: form.promptText,
        schedule_type,
        schedule_value,
        notify_channel: normalizeNotifyChannel(form.notifyChannel),
      });
      onUpdated?.(next);
      setEditing(false);
    } catch (err) {
      if (isConflictError(err)) setError(building ? '任务构建中' : err.message || '保存失败');
      else setError(err.message || '保存失败');
    } finally {
      setSaving(false);
    }
  };

  const toggleEnabled = async () => {
    setSaving(true);
    setError('');
    try {
      const next = await automationsApi.update(row.id, { enabled: !row.enabled });
      onUpdated?.(next);
    } catch (err) {
      if (isConflictError(err)) setError(building ? '任务构建中' : err.message || '更新失败');
      else setError(err.message || '更新失败');
    } finally {
      setSaving(false);
    }
  };

  const runNow = async () => {
    setRunning(true);
    setError('');
    try {
      const data = await automationsApi.run(row.id);
      onRan?.(data, row);
    } catch (err) {
      if (isConflictError(err)) setError(building ? '任务构建中' : '任务正在运行中');
      else if (Number(err?.status) === 404) setError(err.message || '任务不存在');
      else setError(err.message || '立即运行失败');
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-card auto-detail-modal" onClick={(e) => e.stopPropagation()}>
        <button type="button" className="wl-close-circle" onClick={onClose} aria-label="关闭">
          ×
        </button>
        <div className="modal-header auto-detail-head">
          <div className="auto-detail-head-main">
            {editing ? (
              <input
                className="input auto-detail-name-input"
                value={form.name}
                onChange={(e) => patchForm({ name: e.target.value })}
              />
            ) : (
              <h2 className="modal-title">{row.name}</h2>
            )}
            <span className={`auto-status-badge is-${tone}`}>{taskStatusLabel(row)}</span>
          </div>
          {badge && <div className="auto-detail-tpl"><span className="auto-tpl-badge">{badge}</span></div>}
        </div>

        {error && <div className="auth-error">{error}</div>}

        {editing ? (
          <div className="form-stack">
            <div className="field-block">
              <label className="field-label" htmlFor="ad-desc">描述</label>
              <textarea
                id="ad-desc"
                className="input input-area"
                rows={3}
                value={form.description}
                onChange={(e) => patchForm({ description: e.target.value })}
              />
            </div>
            <NotifyChannelSelect
              id="ad-notify"
              value={form.notifyChannel}
              disabled={saving}
              onChange={(next) => {
                const platform = next || '';
                const label = platform ? platformDisplayName(platform) : '';
                setForm((prev) => ({
                  ...prev,
                  notifyChannel: platform,
                  promptText: appendChannelHint(prev.promptText, label),
                }));
              }}
            />
            <div className="field-block">
              <label className="field-label" htmlFor="ad-prompt">任务提示词</label>
              <textarea
                id="ad-prompt"
                className="input input-area auto-prompt-textarea"
                rows={12}
                value={form.promptText}
                onChange={(e) => patchForm({ promptText: e.target.value })}
                placeholder={EMPTY_PROMPT_HINT}
              />
            </div>
            <ScheduleFields
              planType={form.planType}
              setPlanType={(v) => patchForm({ planType: v })}
              freq={form.freq}
              setFreq={(v) => patchForm({ freq: v })}
              time={form.time}
              setTime={(v) => patchForm({ time: v })}
              weekdays={form.weekdays}
              setWeekdays={(updater) => {
                const next = typeof updater === 'function' ? updater(form.weekdays) : updater;
                patchForm({ weekdays: next });
              }}
              cronExpr={form.cronExpr}
              setCronExpr={(v) => patchForm({ cronExpr: v })}
              idPrefix="ad"
            />
          </div>
        ) : (
          <>
            <div className="auto-prompt-view">
              {promptView ? (
                <div className="auto-prompt-block markdown-body">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>{promptView}</ReactMarkdown>
                </div>
              ) : (
                <div className="auto-prompt-empty">{EMPTY_PROMPT_HINT}</div>
              )}
            </div>
            <div className="auto-detail-plan">
              <div className="field-label">执行计划</div>
              <div className="summary-value">{scheduleText(row)}</div>
            </div>
          </>
        )}

        <div className="auto-detail-actions">
          <button
            type="button"
            className="btn-primary"
            onClick={runNow}
            disabled={!canRun || running || saving}
            title={!canRun ? lockTitle : undefined}
          >
            {running ? '触发中…' : '立即运行'}
          </button>
          <button
            type="button"
            className="btn-secondary"
            onClick={toggleEnabled}
            disabled={!canMutate || saving}
            title={building ? '任务构建中' : undefined}
          >
            {paused ? '启用' : '暂停'}
          </button>
          {editing ? (
            <button type="button" className="btn-secondary" onClick={save} disabled={!canMutate || saving}>
              {saving ? '保存中…' : '保存'}
            </button>
          ) : (
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setEditing(true)}
              disabled={!canMutate}
              title={building ? '任务构建中' : undefined}
            >
              编辑
            </button>
          )}
          <button
            type="button"
            className="btn-danger-outline"
            onClick={() => onAskDelete?.(row)}
            disabled={!canMutate}
            title={building ? '任务构建中' : undefined}
          >
            删除
          </button>
        </div>
      </div>
    </div>
  );
}
