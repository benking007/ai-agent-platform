import { useEffect, useState } from 'react';
import NotifyChannelSelect from './NotifyChannelSelect.jsx';
import ScheduleFields from './ScheduleFields.jsx';
import { useTranslation } from '../lib/i18n.js';

const EMPTY_INFO = {
  name: '',
  description: '',
  symbols: '',
  planType: 'repeat',
  freq: 'daily',
  time: '18:00',
  weekdays: ['1'],
  cronExpr: '0 8 * * *',
  notifyChannel: '',
  enabled: true,
};

function mergeInfo(initial) {
  const src = initial && typeof initial === 'object' ? initial : {};
  return {
    ...EMPTY_INFO,
    ...src,
    weekdays: Array.isArray(src.weekdays) && src.weekdays.length ? [...src.weekdays] : [...EMPTY_INFO.weekdays],
    enabled: src.enabled !== false,
  };
}

export default function AutomationTaskInfoDialog({
  open,
  initial,
  saving = false,
  error = '',
  onClose,
  onConfirm,
}) {
  const { t } = useTranslation();
  const [form, setForm] = useState(EMPTY_INFO);
  const [localError, setLocalError] = useState('');

  useEffect(() => {
    if (!open) return;
    setForm(mergeInfo(initial));
    setLocalError('');
  }, [open]);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (event) => {
      if (event.key === 'Escape' && !saving) onClose?.();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose, saving]);

  if (!open) return null;

  const patch = (key, value) => {
    setForm((current) => ({ ...current, [key]: value }));
  };

  const confirm = async () => {
    if (!String(form.name || '').trim()) {
      setLocalError(t('autoEditor.nameRequired'));
      return;
    }
    setLocalError('');
    await onConfirm?.(form);
  };

  const message = localError || error;

  return (
    <div
      className="modal-overlay auto-task-info-overlay"
      onClick={() => { if (!saving) onClose?.(); }}
    >
      <div
        className="modal-card auto-task-info-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="auto-task-info-title"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="modal-header">
          <h2 id="auto-task-info-title" className="modal-title">{t('autoEditor.taskInfoTitle')}</h2>
          <button
            type="button"
            className="wl-close-circle"
            onClick={onClose}
            disabled={saving}
            aria-label={t('common.close')}
          >
            ×
          </button>
        </div>
        <p className="modal-desc">{t('autoEditor.taskInfoHint')}</p>
        {message && <div className="auth-error">{message}</div>}
        <div className="auto-task-info-body">
          <div className="field-block">
            <label className="field-label" htmlFor="auto-task-info-name">{t('autoEditor.taskNameLabel')}</label>
            <input
              id="auto-task-info-name"
              className="input"
              value={form.name}
              onChange={(event) => patch('name', event.target.value)}
              placeholder={t('autoEditor.namePlaceholder')}
              disabled={saving}
            />
          </div>
          <div className="field-block">
            <label className="field-label" htmlFor="auto-task-info-desc">{t('autoEditor.taskDescLabel')}</label>
            <textarea
              id="auto-task-info-desc"
              className="input input-area"
              rows={3}
              value={form.description}
              onChange={(event) => patch('description', event.target.value)}
              placeholder={t('autoEditor.descPlaceholder')}
              disabled={saving}
            />
          </div>
          <div className="field-block">
            <label className="field-label" htmlFor="auto-task-info-symbols">{t('autoEditor.taskSymbolsLabel')}</label>
            <input
              id="auto-task-info-symbols"
              className="input"
              value={form.symbols}
              onChange={(event) => patch('symbols', event.target.value)}
              placeholder="600519, 000001"
              disabled={saving}
            />
          </div>
          <div className="auto-task-info-schedule" aria-label={t('autoEditor.taskScheduleLabel')}>
            <h3 className="auto-editor-section-title">{t('autoEditor.taskScheduleLabel')}</h3>
            <ScheduleFields
              planType={form.planType}
              setPlanType={(value) => patch('planType', value)}
              freq={form.freq}
              setFreq={(value) => patch('freq', value)}
              time={form.time}
              setTime={(value) => patch('time', value)}
              weekdays={form.weekdays}
              setWeekdays={(value) => setForm((current) => ({
                ...current,
                weekdays: typeof value === 'function' ? value(current.weekdays) : value,
              }))}
              cronExpr={form.cronExpr}
              setCronExpr={(value) => patch('cronExpr', value)}
              idPrefix="auto-task-info"
            />
          </div>
          <div className="auto-task-info-notify" aria-label={t('autoEditor.taskNotifyLabel')}>
            <NotifyChannelSelect
              id="auto-task-info-notify"
              value={form.notifyChannel}
              disabled={saving}
              onChange={(next) => patch('notifyChannel', next || '')}
            />
            {!form.notifyChannel && (
              <p className="auto-notify-warning">{t('automations.notifyMissingCreateHint')}</p>
            )}
          </div>
          <div className="field-block">
            <div className="field-switch">
              <label className="field-label" htmlFor="auto-task-info-enabled">
                {t('autoEditor.taskEnabledLabel')}
              </label>
              <label className="switch">
                <input
                  id="auto-task-info-enabled"
                  type="checkbox"
                  checked={form.enabled}
                  disabled={saving}
                  onChange={(event) => patch('enabled', event.target.checked)}
                />
                <span className="switch-slider" />
              </label>
            </div>
          </div>
        </div>
        <div className="modal-actions">
          <button type="button" className="btn-secondary" onClick={onClose} disabled={saving}>
            {t('autoEditor.taskInfoCancel')}
          </button>
          <button type="button" className="btn-primary" onClick={confirm} disabled={saving}>
            {saving ? t('autoEditor.saving') : t('autoEditor.taskInfoConfirm')}
          </button>
        </div>
      </div>
    </div>
  );
}
