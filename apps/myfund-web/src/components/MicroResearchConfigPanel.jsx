import { useCallback, useEffect, useState } from 'react';
import { microResearchAdminApi } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';
import MicroResearchQualityConfig from './MicroResearchQualityConfig.jsx';
import {
  MICRO_RESEARCH_FIELDS,
  microResearchConfigPayload,
  microResearchFormValues,
  normalizeMicroResearchDocument,
  validateMicroResearchForm,
} from '../lib/microResearchConfig.js';

// Mount only inside the Harness page's verified administrator branch. Loading
// stays independent of the main/child aggregate and has its own retry state.
export default function MicroResearchConfigPanel({ refreshKey = 0, onBusyChange }) {
  const { t } = useTranslation();
  const [document, setDocument] = useState(null);
  const [form, setForm] = useState(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [fieldErrors, setFieldErrors] = useState({});
  const [retryKey, setRetryKey] = useState(0);
  const [qualityBusy, setQualityBusy] = useState(true);

  const acceptDocument = useCallback((payload) => {
    const next = normalizeMicroResearchDocument(payload);
    setDocument(next);
    setForm(microResearchFormValues(next.config));
    setFieldErrors({});
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError('');
    setNotice('');
    microResearchAdminApi.get({ signal: controller.signal })
      .then((payload) => {
        if (!controller.signal.aborted) acceptDocument(payload);
      })
      .catch((loadError) => {
        if (controller.signal.aborted) return;
        setError(loadError instanceof TypeError
          ? t('admin.microResearchInvalidResponse')
          : loadError.message || t('admin.microResearchLoadFailed'));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [acceptDocument, refreshKey, retryKey, t]);

  useEffect(() => {
    onBusyChange?.(loading || saving || qualityBusy);
    return () => onBusyChange?.(false);
  }, [loading, saving, qualityBusy, onBusyChange]);

  const setField = (key, value) => {
    setForm((current) => ({ ...current, [key]: value }));
    setFieldErrors((current) => ({ ...current, [key]: undefined }));
    setError('');
    setNotice('');
  };

  const saveConfig = async (restoreDefaults = false) => {
    if (!document) return;
    const { errors, values } = validateMicroResearchForm(
      restoreDefaults ? microResearchFormValues(document.defaults) : form,
      document.bounds,
      t,
    );
    setFieldErrors(errors);
    if (Object.keys(errors).length) {
      setError(t('admin.chatGateValidationFailed'));
      return;
    }
    const payload = microResearchConfigPayload(values, document.config, { restoreDefaults });
    if (!Object.keys(payload).length) {
      setError('');
      setNotice(t('admin.chatGateNoChanges'));
      return;
    }
    setSaving(true);
    setError('');
    setNotice('');
    try {
      acceptDocument(await microResearchAdminApi.update(payload));
      setNotice(t(restoreDefaults ? 'admin.microResearchDefaultsSaved' : 'admin.microResearchSaved'));
    } catch (saveError) {
      setError(saveError instanceof TypeError
        ? t('admin.microResearchInvalidResponse')
        : saveError.message || t('admin.microResearchSaveFailed'));
    } finally {
      setSaving(false);
    }
  };

  const busy = loading || saving;

  return (
    <section className="admin-panel chat-gate-panel harness-section micro-research-panel" aria-labelledby="micro-research-config-title">
      <div className="admin-panel-head chat-gate-panel-head">
        <div>
          <p className="harness-section-index">D</p>
          <h2 id="micro-research-config-title">{t('admin.microResearchTitle')}</h2>
          <p>{t('admin.microResearchHint')}</p>
        </div>
        <button type="button" className="btn-secondary" disabled={busy || qualityBusy} onClick={() => setRetryKey((key) => key + 1)}>
          {t('common.refresh')}
        </button>
      </div>
      {error && <div className="chat-gate-banner is-error" role="alert">{error}</div>}
      {notice && <div className="chat-gate-banner is-success" role="status">{notice}</div>}
      {loading && <div className="admin-state" role="status">{t('admin.microResearchLoading')}</div>}
      {document && form && (
        <form className="chat-gate-form" onSubmit={(event) => { event.preventDefault(); saveConfig(); }} noValidate>
          <div className="micro-research-meta">
            <span className={`chat-gate-source is-${document.source === 'db' ? 'db' : 'default'}`}>
              {t(`admin.chatGateSource.${document.source === 'db' ? 'db' : 'default'}`)}
            </span>
            {document.updated_at && <span>{t('admin.chatGateUpdatedAt', { time: document.updated_at })}</span>}
            {document.updated_by && <span>{t('admin.microResearchUpdatedBy', { name: document.updated_by })}</span>}
          </div>
          <div className="chat-gate-grid">
            {MICRO_RESEARCH_FIELDS.map(({ key, labelKey, hintKey, divisor = 1 }) => {
              const { min, max } = document.bounds[key];
              const hintId = `micro-research-${key}-hint`;
              const errorId = `micro-research-${key}-error`;
              return (
                <label className="chat-gate-field" key={key}>
                  <span className="field-label">{t(labelKey)}</span>
                  <input
                    className="input"
                    name={key}
                    type="number"
                    min={min / divisor}
                    max={max / divisor}
                    step={divisor === 60 ? 'any' : 1}
                    value={form[key] ?? ''}
                    disabled={busy}
                    aria-invalid={Boolean(fieldErrors[key])}
                    aria-describedby={`${hintId}${fieldErrors[key] ? ` ${errorId}` : ''}`}
                    onChange={(event) => setField(key, event.target.value)}
                  />
                  <small className="ntf-hint" id={hintId}>{t(hintKey)}</small>
                  <small className="ntf-hint">{t('admin.microResearchDefaultValue', { value: document.defaults[key] / divisor })}</small>
                  <small className={fieldErrors[key] ? 'ntf-field-error' : 'ntf-hint'} id={errorId}>
                    {fieldErrors[key] || t(divisor === 60 ? 'admin.microResearchMinutesRange' : 'admin.chatGateRangeHint', {
                      min: min / divisor, max: max / divisor,
                    })}
                  </small>
                </label>
              );
            })}
          </div>
          <div className="chat-gate-effect-note">
            <strong>{t('admin.chatGateEffectTitle')}</strong>
            <span>{t('admin.microResearchEffect')}</span>
          </div>
          <div className="chat-gate-actions micro-research-actions">
            <span className="ntf-hint">{t('admin.microResearchAuditHint')}</span>
            <div className="micro-research-buttons">
              <button type="button" className="btn-secondary" disabled={busy} onClick={() => saveConfig(true)}>
                {t('admin.microResearchRestoreDefaults')}
              </button>
              <button type="submit" className="btn-primary" disabled={busy}>
                {saving ? t('common.saving') : t('admin.microResearchSave')}
              </button>
            </div>
          </div>
        </form>
      )}
      <MicroResearchQualityConfig refreshKey={`${refreshKey}:${retryKey}`} onBusyChange={setQualityBusy} />
    </section>
  );
}
