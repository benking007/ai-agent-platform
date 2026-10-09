import { useEffect, useState } from 'react';
import { automationsApi } from '../api/client.js';
import {
  buildConfirmPayload,
  confirmSuccessToast,
  normalizeRunPending,
  runTaskDisplayName,
} from '../lib/automationUtils.js';
import { useTranslation } from '../lib/i18n.js';

function emptyDraft() {
  return { source: 'choice', selected: '', custom: '' };
}

export default function RunConfirmModal({ open, run, onClose, onConfirmed, onFailed }) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState(emptyDraft);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  const pending = normalizeRunPending(run);
  const choices = pending?.choices || [];
  const allowCustom = pending?.allow_custom ?? (!choices.length);
  const question = pending?.question || t('automationConfirm.question', { name: runTaskDisplayName(run) });

  useEffect(() => {
    if (!open) return undefined;
    setDraft(emptyDraft());
    setSaving(false);
    setError('');
    const onKey = (e) => {
      if (e.key === 'Escape') onClose?.();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose, run?.id]);

  if (!open || !run) return null;

  const answer = draft.source === 'custom'
    ? draft.custom.trim()
    : String(draft.selected || '').trim();
  const canSubmit = Boolean(answer) && !saving;

  const pickChoice = (value) => {
    setError('');
    setDraft((prev) => ({ ...prev, source: 'choice', selected: value }));
  };

  const pickCustom = () => {
    setError('');
    setDraft((prev) => ({ ...prev, source: 'custom' }));
  };

  const submit = async (rerun) => {
    if (!answer) {
      setError(t('automationConfirm.answerRequired'));
      return;
    }
    setSaving(true);
    setError('');
    try {
      const payload = buildConfirmPayload(answer, rerun);
      const resp = await automationsApi.confirmRun(run.id, payload);
      const started = rerun && resp?.rerun_started !== false;
      const toast = started
        ? confirmSuccessToast(true, resp?.skip_reason, t)
        : resp?.skip_reason
          ? t('automationConfirm.confirmedWithoutRerun', { reason: resp.skip_reason })
          : confirmSuccessToast(false, undefined, t);
      onConfirmed?.({ toast, rerun, resp });
      onClose?.();
    } catch (err) {
      const message = err.message || t('automationConfirm.failed');
      setError(message);
      onFailed?.(message);
      setSaving(false);
    }
  };

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-card wl-dialog auto-confirm-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">{question}</h2>
          <button type="button" className="wl-close-circle" onClick={onClose} aria-label={t('common.close')}>
            ×
          </button>
        </div>
        <p className="modal-desc">{t('automationConfirm.hint')}</p>

        {choices.length > 0 && (
          <div className="auto-confirm-choices" role="radiogroup" aria-label={t('automationConfirm.choices')}>
            {choices.map((choice) => {
              const checked = draft.source === 'choice' && draft.selected === choice;
              return (
                <label key={choice} className={`auto-confirm-choice${checked ? ' is-on' : ''}`}>
                  <input
                    type="radio"
                    name="run-confirm-choice"
                    value={choice}
                    checked={checked}
                    onChange={() => pickChoice(choice)}
                  />
                  <span>{choice}</span>
                </label>
              );
            })}
          </div>
        )}

        {allowCustom && (
          <label className={`auto-confirm-custom${draft.source === 'custom' ? ' is-on' : ''}`}>
            <input
              type="radio"
              name="run-confirm-choice"
              value="__custom__"
              checked={draft.source === 'custom'}
              onChange={pickCustom}
            />
            <span>{t('automationConfirm.customInput')}</span>
            <textarea
              className="input input-area"
              rows={3}
              placeholder={t('automationConfirm.inputPlaceholder')}
              value={draft.custom}
              onFocus={pickCustom}
              onChange={(e) => setDraft((prev) => ({ ...prev, source: 'custom', custom: e.target.value }))}
            />
          </label>
        )}

        {error && <div className="auth-error">{error}</div>}

        <div className="modal-actions auto-confirm-actions">
          <button
            type="button"
            className="btn-secondary"
            onClick={() => submit(false)}
            disabled={!canSubmit}
          >
            {saving ? t('common.submitting') : t('automationConfirm.confirmOnly')}
          </button>
          <button
            type="button"
            className="btn-primary"
            onClick={() => submit(true)}
            disabled={!canSubmit}
          >
            {saving ? t('common.submitting') : t('automationConfirm.confirmAndRerun')}
          </button>
        </div>
      </div>
    </div>
  );
}
