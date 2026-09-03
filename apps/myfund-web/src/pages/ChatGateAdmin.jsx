import { useCallback, useEffect, useState } from 'react';
import { chatGateAdminApi, readCachedUser, userApi } from '../api/client.js';
import AppShell from '../components/AppShell.jsx';
import {
  CHAT_GATE_FIELDS,
  changedChatGatePayload,
  normalizeChatGateConfig,
  validateChatGateForm,
} from '../lib/chatGateConfig.js';
import { useTranslation } from '../lib/i18n.js';
import '../styles/admin.css';

function readStoredRole() {
  const user = readCachedUser();
  return user.role === 'admin' || user.role === 'user' ? user.role : null;
}

export default function ChatGateAdmin() {
  const { t } = useTranslation();
  const [role, setRole] = useState(readStoredRole);
  const [roleLoading, setRoleLoading] = useState(true);
  const [roleError, setRoleError] = useState('');
  const [form, setForm] = useState(null);
  const [original, setOriginal] = useState(null);
  const [meta, setMeta] = useState(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [fieldErrors, setFieldErrors] = useState({});

  useEffect(() => {
    let cancelled = false;
    userApi.me()
      .then((remoteUser) => {
        if (cancelled) return;
        setRole(remoteUser.role === 'admin' ? 'admin' : 'user');
        setRoleError('');
      })
      .catch((loadError) => {
        if (cancelled) return;
        setRole(readStoredRole() || 'user');
        setRoleError(loadError.message || t('admin.roleRefreshFailed'));
      })
      .finally(() => {
        if (!cancelled) setRoleLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [t]);

  const loadConfig = useCallback(async () => {
    setLoading(true);
    setError('');
    setNotice('');
    setFieldErrors({});
    try {
      const document = await chatGateAdminApi.get();
      const values = normalizeChatGateConfig(document?.config);
      setForm(values);
      setOriginal(values);
      setMeta(document || null);
    } catch (loadError) {
      setError(loadError.message || t('admin.chatGateLoadFailed'));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    if (!roleLoading && role === 'admin') loadConfig();
  }, [loadConfig, role, roleLoading]);

  const setField = (key, value) => {
    setForm((current) => ({ ...current, [key]: value }));
    setFieldErrors((current) => ({ ...current, [key]: undefined }));
    setError('');
    setNotice('');
  };

  const save = async () => {
    const { errors, values } = validateChatGateForm(
      form,
      (min, max) => t('admin.chatGateRangeError', { min, max }),
    );
    if (Object.keys(errors).length) {
      setFieldErrors(errors);
      setError(t('admin.chatGateValidationFailed'));
      return;
    }
    const payload = changedChatGatePayload(values, original);
    if (!Object.keys(payload).length) {
      setNotice(t('admin.chatGateNoChanges'));
      return;
    }
    setSaving(true);
    setError('');
    setNotice('');
    try {
      const document = await chatGateAdminApi.update(payload);
      const nextValues = normalizeChatGateConfig(document?.config);
      setForm(nextValues);
      setOriginal(nextValues);
      setMeta(document || null);
      setFieldErrors({});
      setNotice(t('admin.chatGateSaved'));
    } catch (saveError) {
      setError(saveError.message || t('admin.chatGateSaveFailed'));
    } finally {
      setSaving(false);
    }
  };

  return (
    <AppShell>
      <div className="admin-page page-wrap">
        {roleLoading ? (
          <div className="admin-state" role="status">{t('admin.checkingAdmin')}</div>
        ) : role !== 'admin' ? (
          <section className="admin-access-denied">
            <p className="admin-kicker">ADMIN ONLY</p>
            <h1 className="page-title">{t('admin.chatGateAccessDenied')}</h1>
            <p>{t('admin.chatGateAdminOnly')}</p>
            {roleError && <small>{roleError}</small>}
          </section>
        ) : (
          <>
            <header className="admin-page-head">
              <div>
                <p className="admin-kicker">INVEST CHAT</p>
                <h1 className="page-title">{t('admin.chatGateTitle')}</h1>
                <p className="page-sub">{t('admin.chatGateSubtitle')}</p>
              </div>
              <button type="button" className="btn-secondary" onClick={loadConfig} disabled={loading || saving}>
                {t('common.refresh')}
              </button>
            </header>

            <section className="admin-panel chat-gate-panel">
              <div className="admin-panel-head chat-gate-panel-head">
                <div>
                  <h2>{t('admin.chatGateEffectiveTitle')}</h2>
                  <p>{t('admin.chatGateEffectiveHint')}</p>
                </div>
                {meta?.updated_at && <span className="admin-count">{t('admin.chatGateUpdatedAt', { time: meta.updated_at })}</span>}
              </div>

              {!meta?.storage_available && form && (
                <div className="chat-gate-banner is-warning">{t('admin.chatGateStorageUnavailable')}</div>
              )}
              {meta?.overridden_fields?.length > 0 && (
                <div className="chat-gate-banner is-info">{t('admin.chatGateEnvOverride')}</div>
              )}
              {error && <div className="chat-gate-banner is-error">{error}</div>}
              {notice && <div className="chat-gate-banner is-success">{notice}</div>}

              {loading && !form ? (
                <div className="admin-state" role="status">{t('admin.chatGateLoading')}</div>
              ) : form && (
                <div className="chat-gate-form">
                  <div className="chat-gate-grid">
                    {CHAT_GATE_FIELDS.map(({ key, min, max, labelKey, hintKey }) => {
                      const source = meta?.sources?.[key] || 'default';
                      return (
                        <label className="chat-gate-field" key={key}>
                          <span className="chat-gate-field-head">
                            <span className="field-label">{t(labelKey)}</span>
                            <span className={`chat-gate-source is-${source}`}>
                              {t(`admin.chatGateSource.${source}`)}
                            </span>
                          </span>
                          <input
                            className="input"
                            type="number"
                            min={min}
                            max={max}
                            step="1"
                            value={form[key] ?? ''}
                            disabled={saving}
                            aria-invalid={Boolean(fieldErrors[key])}
                            onChange={(event) => setField(key, event.target.value)}
                          />
                          <small className="ntf-hint">{t(hintKey)}</small>
                          <small className={fieldErrors[key] ? 'ntf-field-error' : 'ntf-hint'}>
                            {fieldErrors[key] || t('admin.chatGateRangeHint', { min, max })}
                          </small>
                        </label>
                      );
                    })}
                  </div>
                  <div className="chat-gate-effect-note">
                    <strong>{t('admin.chatGateEffectTitle')}</strong>
                    <span>{t('admin.chatGateEffectHint')}</span>
                  </div>
                  <div className="chat-gate-actions">
                    <span className="ntf-hint">{t('admin.chatGateAuditHint')}</span>
                    <button type="button" className="btn-primary" onClick={save} disabled={saving || loading}>
                      {saving ? t('common.saving') : t('admin.chatGateSave')}
                    </button>
                  </div>
                </div>
              )}
            </section>
          </>
        )}
      </div>
    </AppShell>
  );
}
