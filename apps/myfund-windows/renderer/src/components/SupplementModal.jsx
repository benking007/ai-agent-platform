import { useEffect, useState } from 'react';
import { automationsApi } from '../api/client.js';
import {
  SUPPLEMENT_MAX_LEN,
  buildSupplementPayload,
  runTaskDisplayName,
  supplementSuccessToast,
} from '../lib/automationUtils.js';
import { useTranslation } from '../lib/i18n.js';

export default function SupplementModal({ open, run, onClose, onSupplemented, onFailed }) {
  const { t } = useTranslation();
  const [content, setContent] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!open) return undefined;
    setContent('');
    setSaving(false);
    setError('');
    const onKey = (e) => {
      if (e.key === 'Escape') onClose?.();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose, run?.id]);

  if (!open || !run) return null;

  const trimmed = content.trim();
  const canSubmit = Boolean(trimmed) && trimmed.length <= SUPPLEMENT_MAX_LEN && !saving;
  const title = `askuser 补充 · ${runTaskDisplayName(run)}`;

  const submit = async (rerun) => {
    if (!trimmed) {
      setError(t('automationSupplement.required'));
      return;
    }
    if (trimmed.length > SUPPLEMENT_MAX_LEN) {
      setError(t('automationSupplement.maxLength', { count: SUPPLEMENT_MAX_LEN }));
      return;
    }
    setSaving(true);
    setError('');
    try {
      const payload = buildSupplementPayload(content, rerun);
      const resp = await automationsApi.supplementTask(run.task_id, payload);
      const started = rerun && resp?.rerun_started !== false;
      const toast = started
        ? supplementSuccessToast(true, resp?.skip_reason)
        : resp?.skip_reason
          ? t('automationSupplement.running')
          : supplementSuccessToast(false, undefined, t);
      onSupplemented?.({ toast, rerun, resp });
      onClose?.();
    } catch (err) {
      const message = err.message || t('automationSupplement.failed');
      setError(message);
      onFailed?.(message);
      setSaving(false);
    }
  };

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-card wl-dialog auto-supplement-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">{t('automationSupplement.title')}</h2>
          <button type="button" className="wl-close-circle" onClick={onClose} aria-label={t('common.close')}>
            ×
          </button>
        </div>
        <p className="modal-desc">{t('automationSupplement.hint')}</p>
        <p className="auto-supplement-task">{title}</p>
        <textarea
          className="input input-area auto-supplement-textarea"
          rows={5}
          maxLength={SUPPLEMENT_MAX_LEN}
          placeholder={t('automationSupplement.placeholder')}
          value={content}
          onChange={(e) => {
            setError('');
            setContent(e.target.value.slice(0, SUPPLEMENT_MAX_LEN));
          }}
        />
        <div className="auto-supplement-count">
          {content.length}/{SUPPLEMENT_MAX_LEN}
        </div>

        {error && <div className="auth-error">{error}</div>}

        <div className="modal-actions auto-confirm-actions">
          <button
            type="button"
            className="btn-secondary"
            onClick={() => submit(false)}
            disabled={!canSubmit}
          >
            {saving ? t('common.submitting') : t('automationSupplement.onlySupplement')}
          </button>
          <button
            type="button"
            className="btn-primary"
            onClick={() => submit(true)}
            disabled={!canSubmit}
          >
            {saving ? t('common.submitting') : t('automationSupplement.supplementAndRerun')}
          </button>
        </div>
      </div>
    </div>
  );
}
