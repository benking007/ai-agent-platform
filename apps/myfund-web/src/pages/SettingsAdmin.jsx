import { useCallback, useEffect, useState } from 'react';
import { automationAdminApi, readCachedUser, userApi } from '../api/client.js';
import AppShell from '../components/AppShell.jsx';
import { useTranslation } from '../lib/i18n.js';
import {
  NOTIFICATION_CONFIG_FIELDS,
  VALIDATION_CONTRACT_FIELDS,
  normalizeSettingsConfig,
  setValueAtPath,
  settingsConfigPayload,
  validateSettingsConfig,
  valueAtPath,
} from '../lib/settingsAdminConfig.js';
import '../styles/admin.css';
import '../styles/automations.css';
import '../styles/notifications.css';
import '../styles/settings-admin.css';

const TABS = [
  { id: 'validation', labelKey: 'admin.settingsValidationTab' },
  { id: 'notify', labelKey: 'admin.settingsNotifyTab' },
];

const VALIDATION_SECTIONS = [
  { id: 'limits', titleKey: 'admin.settingsLimitsTitle', hintKey: 'admin.settingsLimitsHint' },
  { id: 'tolerances', titleKey: 'admin.settingsTolerancesTitle', hintKey: 'admin.settingsTolerancesHint' },
  { id: 'quality', titleKey: 'admin.settingsQualityTitle', hintKey: 'admin.settingsQualityHint' },
  { id: 'artifact', titleKey: 'admin.settingsArtifactTitle', hintKey: 'admin.settingsArtifactHint' },
];

function storedRole() {
  const role = readCachedUser()?.role;
  return role === 'admin' || role === 'user' ? role : null;
}

function NumberField({ field, source, error, disabled, onChange }) {
  const { t } = useTranslation();
  const inputId = `admin-setting-${field.path.replaceAll('.', '-')}`;
  return (
    <label className="chat-gate-field" htmlFor={inputId}>
      <span className="field-label">{t(field.labelKey)}</span>
      <input
        id={inputId}
        className="input"
        type="number"
        min={field.min}
        max={field.max}
        step={field.step}
        value={valueAtPath(source, field.path) ?? ''}
        disabled={disabled}
        aria-invalid={Boolean(error)}
        onChange={(event) => onChange(field.path, event.target.value)}
      />
      <small className="ntf-hint">{t(field.hintKey)}</small>
      <small className={error ? 'ntf-field-error' : 'ntf-hint'}>
        {error || t(
          field.integer
            ? 'settings.automationIntegerRangeHint'
            : 'settings.automationNumberRangeHint',
          { min: field.min, max: field.max },
        )}
      </small>
    </label>
  );
}

export default function SettingsAdmin() {
  const { t } = useTranslation();
  const [role, setRole] = useState(storedRole);
  const [roleLoading, setRoleLoading] = useState(true);
  const [roleError, setRoleError] = useState('');
  const [activeTab, setActiveTab] = useState('validation');
  const [form, setForm] = useState(null);
  const [metadata, setMetadata] = useState(null);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [saveError, setSaveError] = useState('');
  const [notice, setNotice] = useState('');
  const [fieldErrors, setFieldErrors] = useState({});

  useEffect(() => {
    let cancelled = false;
    userApi.me()
      .then((user) => {
        if (cancelled) return;
        setRole(user.role === 'admin' ? 'admin' : 'user');
        setRoleError('');
      })
      .catch((error) => {
        if (cancelled) return;
        setRole(storedRole() || 'user');
        setRoleError(error.message || t('admin.roleRefreshFailed'));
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
    setLoadError('');
    setSaveError('');
    setNotice('');
    setFieldErrors({});
    try {
      const document = await automationAdminApi.getConfig();
      setForm(normalizeSettingsConfig(document?.config));
      setMetadata(document || null);
    } catch (error) {
      setLoadError(error.message || t('admin.settingsLoadFailed'));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    if (!roleLoading && role === 'admin') loadConfig();
  }, [loadConfig, role, roleLoading]);

  const updateValidation = (path, value) => {
    setForm((current) => ({
      ...current,
      validation_contract: setValueAtPath(current?.validation_contract, path, value),
    }));
    setFieldErrors((current) => ({ ...current, [`validation_contract.${path}`]: undefined }));
    setSaveError('');
    setNotice('');
  };

  const updateNotify = (path, value) => {
    setForm((current) => ({
      ...current,
      notify: setValueAtPath(current?.notify, path, value),
    }));
    setFieldErrors((current) => ({ ...current, [`notify.${path}`]: undefined }));
    setSaveError('');
    setNotice('');
  };

  const saveConfig = async () => {
    if (!form) return;
    const errors = validateSettingsConfig(form, t);
    if (Object.keys(errors).length) {
      setFieldErrors(errors);
      setSaveError(t('admin.settingsValidationFailed'));
      if (Object.keys(errors).some((key) => key.startsWith('validation_contract.'))) {
        setActiveTab('validation');
      } else {
        setActiveTab('notify');
      }
      return;
    }
    setSaving(true);
    setSaveError('');
    setNotice('');
    try {
      const document = await automationAdminApi.saveConfig(settingsConfigPayload(form));
      setForm(normalizeSettingsConfig(document?.config));
      setMetadata(document || null);
      setFieldErrors({});
      setNotice(t('admin.settingsSaved'));
    } catch (error) {
      setSaveError(error.message || t('admin.settingsSaveFailed'));
    } finally {
      setSaving(false);
    }
  };

  const busy = loading || saving;
  const metricUnitJson = JSON.stringify(
    form?.validation_contract?.numeric_tolerances?.by_metric_unit || {},
    null,
    2,
  );

  return (
    <AppShell>
      <div className="admin-page page-wrap settings-admin-page">
        {roleLoading ? (
          <div className="admin-state" role="status">{t('admin.checkingAdmin')}</div>
        ) : role !== 'admin' ? (
          <section className="admin-access-denied">
            <p className="admin-kicker">ADMIN ONLY</p>
            <h1 className="page-title">{t('admin.settingsAccessDenied')}</h1>
            <p>{t('admin.settingsAdminOnly')}</p>
            {roleError && <small>{roleError}</small>}
          </section>
        ) : (
          <>
            <header className="admin-page-head">
              <div>
                <p className="admin-kicker">RUNTIME SETTINGS</p>
                <h1 className="page-title">{t('admin.settingsTitle')}</h1>
                <p className="page-sub">{t('admin.settingsSubtitle')}</p>
              </div>
              <button type="button" className="btn-secondary" onClick={loadConfig} disabled={busy}>
                {t('common.refresh')}
              </button>
            </header>

            <div className="auto-tabs settings-admin-tabs" role="tablist" aria-label={t('admin.settingsTabsLabel')}>
              {TABS.map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={activeTab === tab.id}
                  className={`auto-tab${activeTab === tab.id ? ' is-on' : ''}`}
                  onClick={() => setActiveTab(tab.id)}
                >
                  {t(tab.labelKey)}
                </button>
              ))}
            </div>

            {loadError && <div className="chat-gate-banner settings-admin-banner is-error">{loadError}</div>}
            {loading && !form && <div className="admin-state" role="status">{t('admin.settingsLoading')}</div>}

            {form && (
              <section className="admin-panel settings-admin-panel">
                <div className="admin-panel-head chat-gate-panel-head">
                  <div>
                    <h2>{t(activeTab === 'validation' ? 'admin.settingsValidationTitle' : 'admin.settingsNotifyTitle')}</h2>
                    <p>{t(activeTab === 'validation' ? 'admin.settingsValidationHint' : 'admin.settingsNotifyHint')}</p>
                  </div>
                  <span className="admin-count">
                    {metadata?.updated_at
                      ? t('settings.automationUpdatedAt', { time: metadata.updated_at })
                      : t('settings.automationUsingDefaults')}
                  </span>
                </div>

                {!metadata?.storage_available && (
                  <div className="chat-gate-banner is-warning">{t('settings.automationStorageFallback')}</div>
                )}
                {saveError && <div className="chat-gate-banner is-error">{saveError}</div>}
                {notice && <div className="chat-gate-banner is-success">{notice}</div>}

                <div className="settings-admin-body">
                  {activeTab === 'validation' ? (
                    <div className="settings-admin-sections">
                      {VALIDATION_SECTIONS.map((section) => (
                        <section className="settings-admin-section" key={section.id}>
                          <div className="settings-admin-section-head">
                            <h3>{t(section.titleKey)}</h3>
                            <p>{t(section.hintKey)}</p>
                          </div>
                          <div className="chat-gate-grid">
                            {VALIDATION_CONTRACT_FIELDS
                              .filter((field) => field.section === section.id)
                              .map((field) => (
                                <NumberField
                                  key={field.path}
                                  field={field}
                                  source={form.validation_contract}
                                  error={fieldErrors[`validation_contract.${field.path}`]}
                                  disabled={saving}
                                  onChange={updateValidation}
                                />
                              ))}
                          </div>
                          {section.id === 'tolerances' && (
                            <div className="settings-admin-json">
                              <div>
                                <strong>{t('admin.settingsMetricUnitTitle')}</strong>
                                <p>{t('admin.settingsMetricUnitHint')}</p>
                              </div>
                              <pre aria-label={t('admin.settingsMetricUnitTitle')}>{metricUnitJson}</pre>
                            </div>
                          )}
                        </section>
                      ))}
                    </div>
                  ) : (
                    <div className="settings-admin-sections">
                      <section className="settings-admin-section">
                        <div className="chat-gate-grid">
                          {NOTIFICATION_CONFIG_FIELDS.map((field) => (
                            <NumberField
                              key={field.path}
                              field={field}
                              source={form.notify}
                              error={fieldErrors[`notify.${field.path}`]}
                              disabled={saving}
                              onChange={updateNotify}
                            />
                          ))}
                        </div>
                        <div className="admin-toggle-field settings-admin-toggle">
                          <span>
                            <strong>{t('admin.settingsNotifyFallback')}</strong>
                            <small>{t('admin.settingsNotifyFallbackHint')}</small>
                          </span>
                          <label className="switch ntf-toggle">
                            <input
                              type="checkbox"
                              checked={form.notify.cross_channel_fallback === true}
                              disabled={saving}
                              aria-label={t('admin.settingsNotifyFallback')}
                              onChange={(event) => updateNotify('cross_channel_fallback', event.target.checked)}
                            />
                            <span className="switch-slider" />
                          </label>
                        </div>
                      </section>
                    </div>
                  )}

                  <div className="chat-gate-actions settings-admin-actions">
                    <span className="ntf-hint">{t('admin.settingsEffectHint')}</span>
                    <button type="button" className="btn-primary" onClick={saveConfig} disabled={busy}>
                      {saving ? t('common.saving') : t('admin.settingsSave')}
                    </button>
                  </div>
                </div>
              </section>
            )}
          </>
        )}
      </div>
    </AppShell>
  );
}
