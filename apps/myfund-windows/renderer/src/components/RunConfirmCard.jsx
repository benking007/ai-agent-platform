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

export default function RunConfirmCard({ run, pending: pendingProp, onConfirmed }) {
  const { t } = useTranslation();
  const [draft, setDraft] = useState(emptyDraft);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  const pending = pendingProp || normalizeRunPending(run);
  const choices = pending?.choices || [];
  const allowCustom = pending?.allow_custom ?? (!choices.length);
  const question = pending?.question || t('automationConfirm.question', { name: runTaskDisplayName(run) });

  useEffect(() => {
    setDraft(emptyDraft());
    setSaving(false);
    setError('');
  }, [run?.id]);

  if (!run) return null;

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
        ? t('automationConfirm.rerunning')
        : resp?.skip_reason
          ? t('automationConfirm.confirmedWithoutRerun', { reason: resp.skip_reason })
          : confirmSuccessToast(false, undefined, t);
      onConfirmed?.({ toast, rerun, resp, answer });
    } catch (err) {
      setError(err.message || t('automationConfirm.failed'));
      setSaving(false);
    }
  };

  return (
    <div className="art-confirm-card">
      <div className="art-confirm-card-main">
        <h3 className="art-confirm-card-title">{question}</h3>
        <p className="art-confirm-card-desc">{t('automationConfirm.hint')}</p>

        {choices.length > 0 && (
          <div className="auto-confirm-choices" role="radiogroup" aria-label={t('automationConfirm.choices')}>
            {choices.map((choice) => {
              const checked = draft.source === 'choice' && draft.selected === choice;
              return (
                <label key={choice} className={`auto-confirm-choice${checked ? ' is-on' : ''}`}>
                  <input
                    type="radio"
                    name={`art-run-confirm-${run.id}`}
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
              name={`art-run-confirm-${run.id}`}
              value="__custom__"
              checked={draft.source === 'custom'}
              onChange={pickCustom}
            />
            <span>{t('automationConfirm.customInput')}</span>
            <textarea
              className="input input-area art-confirm-card-input"
              rows={2}
              placeholder={t('automationConfirm.inputPlaceholder')}
              value={draft.custom}
              onFocus={pickCustom}
              onChange={(e) => setDraft((prev) => ({ ...prev, source: 'custom', custom: e.target.value }))}
            />
          </label>
        )}
      </div>

      <div className="art-confirm-card-dock">
        {error && <div className="art-confirm-card-error">{error}</div>}
        <div className="art-confirm-card-actions">
          <button
            type="button"
            className="btn-primary"
            onClick={() => submit(true)}
            disabled={!canSubmit}
          >
            {saving ? t('common.submitting') : t('automationConfirm.confirmAndRerun')}
          </button>
          <button
            type="button"
            className="btn-secondary"
            onClick={() => submit(false)}
            disabled={!canSubmit}
          >
            {saving ? t('common.submitting') : t('automationConfirm.confirmOnly')}
          </button>
        </div>
      </div>
    </div>
  );
}
