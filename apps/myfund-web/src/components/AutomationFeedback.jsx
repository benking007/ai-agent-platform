import { useEffect, useState } from 'react';
import {
  FEEDBACK_COMMENT_MAX_LENGTH,
  buildFeedbackPayload,
  canSubmitFeedback,
  findRunFeedback,
  normalizeFeedbackEnvelope,
} from '../lib/automationFeedback.js';
import { useTranslation } from '../lib/i18n.js';

export default function AutomationFeedback({ api, taskId, runId }) {
  const { t } = useTranslation();
  const [helpful, setHelpful] = useState(null);
  const [comment, setComment] = useState('');
  const [submitted, setSubmitted] = useState(null);
  const [loading, setLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    setHelpful(null);
    setComment('');
    setSubmitted(null);
    setError('');
    if (!taskId || !runId || !api?.feedback) return undefined;
    let active = true;
    setLoading(true);
    api.feedback(taskId, 20)
      .then((payload) => {
        if (!active) return;
        const existing = findRunFeedback(normalizeFeedbackEnvelope(payload).recent, runId);
        if (existing) {
          setSubmitted(existing);
          setHelpful(typeof existing.helpful === 'boolean' ? existing.helpful : null);
          setComment(existing.comment || '');
        }
      })
      .catch(() => {
        // Loading prior feedback is advisory; keep the form usable.
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [api, taskId, runId]);

  if (!taskId || !runId || !api?.feedback || !api?.submitFeedback) return null;

  const submit = async () => {
    if (!canSubmitFeedback(helpful, comment)) return;
    setSubmitting(true);
    setError('');
    try {
      const payload = await api.submitFeedback(
        runId,
        buildFeedbackPayload(helpful, comment),
      );
      setSubmitted(payload?.feedback || buildFeedbackPayload(helpful, comment));
    } catch (err) {
      setError(err.message || t('automationFeedback.failed'));
    } finally {
      setSubmitting(false);
    }
  };

  if (submitted) {
    return (
      <section className="automation-feedback is-submitted" role="status">
        <strong>{t('automationFeedback.saved')}</strong>
        <span>{t('automationFeedback.savedHint')}</span>
        {Array.isArray(submitted.preferences) && submitted.preferences.length > 0 && (
          <div className="automation-feedback-preferences">
            {submitted.preferences.map((preference) => (
              <span key={preference}>{preference}</span>
            ))}
          </div>
        )}
      </section>
    );
  }

  return (
    <section className="automation-feedback" aria-busy={loading || submitting}>
      <div className="automation-feedback-head">
        <div>
          <strong>{t('automationFeedback.title')}</strong>
          <p>{t('automationFeedback.hint')}</p>
        </div>
        <div className="automation-feedback-rating" role="group" aria-label={t('automationFeedback.title')}>
          <button
            type="button"
            className={helpful === true ? 'is-on' : ''}
            aria-pressed={helpful === true}
            onClick={() => setHelpful(true)}
            disabled={submitting}
          >
            {t('automationFeedback.helpful')}
          </button>
          <button
            type="button"
            className={helpful === false ? 'is-on' : ''}
            aria-pressed={helpful === false}
            onClick={() => setHelpful(false)}
            disabled={submitting}
          >
            {t('automationFeedback.unhelpful')}
          </button>
        </div>
      </div>
      <div className="automation-feedback-comment">
        <input
          type="text"
          value={comment}
          maxLength={FEEDBACK_COMMENT_MAX_LENGTH}
          placeholder={t('automationFeedback.placeholder')}
          aria-label={t('automationFeedback.followUp')}
          onChange={(event) => setComment(event.target.value)}
          disabled={submitting}
        />
        <button
          type="button"
          className="btn-primary"
          onClick={submit}
          disabled={submitting || !canSubmitFeedback(helpful, comment)}
        >
          {submitting ? t('common.submitting') : t('common.submit')}
        </button>
      </div>
      {error && <div className="automation-feedback-error" role="alert">{error}</div>}
    </section>
  );
}
