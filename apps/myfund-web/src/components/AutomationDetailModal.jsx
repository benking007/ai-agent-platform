import { useEffect, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { automationsApi } from '../api/client.js';
import {
  canMutateAutomation,
  canRunAutomation,
  creatorInferredSymbols,
  displayPromptText,
  fromSchedule,
  hasNotifyChannel,
  humanizeRejectedReason,
  isBuilding,
  isConflictError,
  scheduleText,
  taskStatusLabel,
  taskStatusTone,
  templateBadge,
  toSchedule,
} from '../lib/automationUtils.js';
import { appendChannelHint, normalizeNotifyChannel, platformDisplayName } from '../lib/channelUtils.js';
import { normalizeFeedbackEnvelope } from '../lib/automationFeedback.js';
import { useTranslation } from '../lib/i18n.js';
import NotifyChannelSelect from './NotifyChannelSelect.jsx';
import ScheduleFields from './ScheduleFields.jsx';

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
  const { t } = useTranslation();
  const [editing, setEditing] = useState(false);
  const [form, setForm] = useState(() => hydrateForm(row));
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [running, setRunning] = useState(false);
  const [confirmingSymbols, setConfirmingSymbols] = useState(false);
  const [versions, setVersions] = useState([]);
  const [currentVersion, setCurrentVersion] = useState(0);
  const [versionsLoading, setVersionsLoading] = useState(false);
  const [versionsError, setVersionsError] = useState('');
  const [rollingBack, setRollingBack] = useState(null);
  const [feedbackPreferences, setFeedbackPreferences] = useState([]);

  useEffect(() => {
    if (!open) return;
    setEditing(false);
    setForm(hydrateForm(row));
    setError('');
    setSaving(false);
    setRunning(false);
    setConfirmingSymbols(false);
    setRollingBack(null);
    setFeedbackPreferences([]);
    setCurrentVersion(Number(row?.definition_version || 0));
  }, [open, row]);

  useEffect(() => {
    if (!open || !row?.id) return undefined;
    let active = true;
    setVersionsLoading(true);
    setVersionsError('');
    automationsApi.versions(row.id)
      .then((data) => {
        if (active) {
          setVersions(Array.isArray(data?.versions) ? data.versions : []);
          setCurrentVersion(Number(data?.current_version || 0));
        }
      })
      .catch((err) => {
        if (active) setVersionsError(err.message || t('automations.versionsLoadFailed'));
      })
      .finally(() => {
        if (active) setVersionsLoading(false);
      });
    return () => {
      active = false;
    };
  }, [open, row?.id, row?.definition_version]);

  useEffect(() => {
    if (!open || !row?.id) return undefined;
    let active = true;
    automationsApi.feedback(row.id, 20)
      .then((data) => {
        if (active) setFeedbackPreferences(normalizeFeedbackEnvelope(data).preferences);
      })
      .catch(() => {
        if (active) setFeedbackPreferences([]);
      });
    return () => {
      active = false;
    };
  }, [open, row?.id]);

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
  const lockTitle = building ? t('chat.taskBuilding') : !canRun ? t('chat.buildFailed') : undefined;
  const inferredSymbols = creatorInferredSymbols(row);
  const creatorUnresolved = Array.isArray(row.creator_unresolved)
    ? row.creator_unresolved.filter((item) => item?.field !== 'parameters.通知渠道')
    : [];
  const notifyConfigured = hasNotifyChannel(row);

  const patchForm = (partial) => setForm((prev) => ({ ...prev, ...partial }));

  const save = async () => {
    if (!form.name.trim()) {
      setError(t('automations.taskNameRequired'));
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
      if (isConflictError(err)) setError(building ? t('chat.taskBuilding') : err.message || t('automations.saveFailed'));
      else setError(err.message || t('automations.saveFailed'));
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
      if (isConflictError(err)) setError(building ? t('chat.taskBuilding') : err.message || t('automations.updateFailed'));
      else setError(err.message || t('automations.updateFailed'));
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
      if (isConflictError(err)) setError(building ? t('chat.taskBuilding') : t('chat.taskRunning'));
      else if (Number(err?.status) === 404) setError(err.message || t('chat.taskMissing'));
      else setError(err.message || t('automations.runFailed'));
    } finally {
      setRunning(false);
    }
  };

  const confirmSymbols = async () => {
    setConfirmingSymbols(true);
    setError('');
    try {
      const next = await automationsApi.confirmInferredSymbols(row.id);
      onUpdated?.(next);
    } catch (err) {
      setError(err.message || t('automations.inferredSymbolsConfirmFailed'));
    } finally {
      setConfirmingSymbols(false);
    }
  };

  const rollbackVersion = async (version) => {
    if (!window.confirm(t('automations.versionRollbackConfirm', { version }))) return;
    setRollingBack(version);
    setError('');
    try {
      const result = await automationsApi.rollback(
        row.id,
        version,
        currentVersion || undefined,
      );
      setCurrentVersion(Number(result.task?.definition_version || 0));
      onUpdated?.(result.task);
      try {
        const history = await automationsApi.versions(row.id);
        setVersions(Array.isArray(history?.versions) ? history.versions : []);
        setCurrentVersion(Number(history?.current_version || 0));
      } catch (historyError) {
        setVersionsError(historyError.message || t('automations.versionsLoadFailed'));
      }
    } catch (err) {
      setError(err.message || t('automations.versionRollbackFailed'));
    } finally {
      setRollingBack(null);
    }
  };

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-card auto-detail-modal" onClick={(e) => e.stopPropagation()}>
        <button type="button" className="wl-close-circle" onClick={onClose} aria-label={t('common.close')}>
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
            <span className={`auto-status-badge is-${tone}`}>
              {row.status === 'running' && (
                <span className="auto-status-dots" aria-hidden="true">
                  <i /><i /><i />
                </span>
              )}
              {taskStatusLabel(row, t)}
            </span>
          </div>
          {badge && <div className="auto-detail-tpl"><span className="auto-tpl-badge">{badge}</span></div>}
          {tone === 'failed' && row.rejected_reason && (
            <p className="auto-tofu-fail-reason" title={row.rejected_reason}>
              {humanizeRejectedReason(row.rejected_reason, t)}
            </p>
          )}
        </div>

        {error && <div className="auth-error">{error}</div>}

        {inferredSymbols && (
          <section className="auto-creator-meta">
            <div>
              <strong>{t('automations.inferredSymbols')}</strong>
              <div className="auto-symbol-list">
                {inferredSymbols.symbols.map((symbol) => <code key={symbol}>{symbol}</code>)}
              </div>
              <p>
                {inferredSymbols.status === 'confirmed'
                  ? t('automations.inferredSymbolsConfirmed')
                  : t('automations.inferredSymbolsPending')}
              </p>
            </div>
            {inferredSymbols.pendingSymbols.length > 0 && (
              <button
                type="button"
                className="btn-secondary"
                disabled={!canMutate || confirmingSymbols}
                onClick={confirmSymbols}
              >
                {confirmingSymbols
                  ? t('automations.inferredSymbolsConfirming')
                  : t('automations.inferredSymbolsConfirm')}
              </button>
            )}
          </section>
        )}

        {creatorUnresolved.length > 0 && (
          <section className="auto-creator-unresolved">
            <strong>{t('automations.creatorUnresolved')}</strong>
            <ul>
              {creatorUnresolved.map((item, index) => (
                <li key={`${item?.field || 'field'}-${index}`}>
                  {item?.field ? `${item.field}：` : ''}{item?.reason || t('automations.creatorUnresolvedDefault')}
                </li>
              ))}
            </ul>
          </section>
        )}

        {!editing && !notifyConfigured && (
          <section className="auto-notify-warning" role="status">
            <strong>{t('automations.notifyMissing')}</strong>
            <span>{t('automations.notifyMissingDetailHint')}</span>
          </section>
        )}

        {editing ? (
          <div className="form-stack">
            <div className="field-block">
              <label className="field-label" htmlFor="ad-desc">{t('automations.description')}</label>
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
            {!form.notifyChannel && (
              <p className="auto-notify-warning">{t('automations.notifyMissingEditHint')}</p>
            )}
            <div className="field-block">
              <label className="field-label" htmlFor="ad-prompt">{t('automations.prompt')}</label>
              <textarea
                id="ad-prompt"
                className="input input-area auto-prompt-textarea"
                rows={12}
                value={form.promptText}
                onChange={(e) => patchForm({ promptText: e.target.value })}
                placeholder={t('automations.noPrompt')}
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
                <div className="auto-prompt-empty">{t('automations.noPrompt')}</div>
              )}
            </div>
            <div className="auto-detail-plan">
              <div className="field-label">{t('automations.plan')}</div>
              <div className="summary-value">{scheduleText(row, t)}</div>
            </div>
          </>
        )}

        {!editing && (
          feedbackPreferences.length > 0 && (
            <section className="auto-feedback-preference-summary">
              <strong>{t('automationFeedback.preferencesTitle')}</strong>
              <p>{t('automationFeedback.preferencesHint')}</p>
              <div className="automation-feedback-preferences">
                {feedbackPreferences.map((preference) => (
                  <span key={preference}>{preference}</span>
                ))}
              </div>
            </section>
          )
        )}

        {!editing && (
          <section className="auto-version-history">
            <div className="auto-version-head">
              <strong>{t('automations.versionHistory')}</strong>
              <span>
                {t('automations.versionCurrent', {
                  version: currentVersion,
                })}
              </span>
            </div>
            {versionsLoading && (
              <p className="auto-version-empty">{t('automations.versionsLoading')}</p>
            )}
            {!versionsLoading && versionsError && (
              <p className="auto-version-error">{versionsError}</p>
            )}
            {!versionsLoading && !versionsError && versions.length === 0 && (
              <p className="auto-version-empty">{t('automations.noVersions')}</p>
            )}
            {!versionsLoading && !versionsError && versions.length > 0 && (
              <div className="auto-version-list">
                {versions.map((item) => (
                  <div className="auto-version-row" key={item.id || item.version}>
                    <div>
                      <strong>v{item.version}</strong>
                      {item.is_current && (
                        <span className="auto-version-current">
                          {t('automations.currentVersionBadge')}
                        </span>
                      )}
                      <p>{item.change_note || t('automations.versionNoNote')}</p>
                      <small>{item.created_at} · {item.created_by}</small>
                    </div>
                    {!item.is_current && (
                      <button
                        type="button"
                        className="btn-secondary auto-version-rollback"
                        disabled={!canMutate || rollingBack != null}
                        onClick={() => rollbackVersion(item.version)}
                      >
                        {rollingBack === item.version
                          ? t('automations.versionRollingBack')
                          : t('automations.versionRollback')}
                      </button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </section>
        )}

        <div className="auto-detail-actions">
          <button
            type="button"
            className="btn-primary"
            onClick={runNow}
            disabled={!canRun || running || saving}
            title={!canRun ? lockTitle : undefined}
          >
            {running ? t('automations.triggering') : t('automations.runNow')}
          </button>
          <button
            type="button"
            className="btn-secondary"
            onClick={toggleEnabled}
            disabled={!canMutate || saving}
            title={building ? t('chat.taskBuilding') : undefined}
          >
            {paused ? t('automations.enable') : t('automations.pause')}
          </button>
          {editing ? (
            <button type="button" className="btn-secondary" onClick={save} disabled={!canMutate || saving}>
              {saving ? t('automations.saving') : t('automations.save')}
            </button>
          ) : (
            <button
              type="button"
              className="btn-secondary"
              onClick={() => setEditing(true)}
              disabled={!canMutate}
              title={building ? t('chat.taskBuilding') : undefined}
            >
              {t('automations.edit')}
            </button>
          )}
          <button
            type="button"
            className="btn-danger-outline"
            onClick={() => onAskDelete?.(row)}
            disabled={!canMutate}
            title={building ? t('chat.taskBuilding') : undefined}
          >
            {t('common.delete')}
          </button>
        </div>
      </div>
    </div>
  );
}
