import { useCallback, useEffect, useState } from 'react';
import {
  automationAdminApi,
  chatGateAdminApi,
  harnessAdminApi,
  modelsApi,
  readCachedUser,
  userApi,
} from '../api/client.js';
import AppShell from '../components/AppShell.jsx';
import { AutomationEngineConfigFields } from '../components/AutomationEngineConfigForm.jsx';
import MicroResearchConfigPanel from '../components/MicroResearchConfigPanel.jsx';
import {
  automationConfigPayload,
  enabledModelItems,
  validateAutomationNumberFields,
  withAutomationConfigDefaults,
} from '../lib/automationEngineConfig.js';
import {
  CHAT_GATE_FIELDS,
  changedChatGatePayload,
  normalizeChatGateConfig,
  validateChatGateForm,
} from '../lib/chatGateConfig.js';
import { loadHarnessDocuments } from '../lib/harnessConfig.js';
import { useTranslation } from '../lib/i18n.js';
import '../styles/admin.css';
import '../styles/harness.css';
import '../styles/notifications.css';

function readStoredRole() {
  const user = readCachedUser();
  return user.role === 'admin' || user.role === 'user' ? user.role : null;
}

export default function HarnessConfig() {
  const { t } = useTranslation();
  const [role, setRole] = useState(readStoredRole);
  const [roleLoading, setRoleLoading] = useState(true);
  const [roleError, setRoleError] = useState('');
  const [chatForm, setChatForm] = useState(null);
  const [chatOriginal, setChatOriginal] = useState(null);
  const [chatMeta, setChatMeta] = useState(null);
  const [automationForm, setAutomationForm] = useState(null);
  const [automationMeta, setAutomationMeta] = useState(null);
  const [toolGroups, setToolGroups] = useState([]);
  const [models, setModels] = useState([]);
  const [loading, setLoading] = useState(false);
  const [usedFallback, setUsedFallback] = useState(false);
  const [loadError, setLoadError] = useState('');
  const [chatSaving, setChatSaving] = useState(false);
  const [automationSaving, setAutomationSaving] = useState(false);
  const [chatError, setChatError] = useState('');
  const [automationError, setAutomationError] = useState('');
  const [chatNotice, setChatNotice] = useState('');
  const [automationNotice, setAutomationNotice] = useState('');
  const [chatFieldErrors, setChatFieldErrors] = useState({});
  const [automationFieldErrors, setAutomationFieldErrors] = useState({});
  const [microRefreshKey, setMicroRefreshKey] = useState(0);
  const [microBusy, setMicroBusy] = useState(false);

  useEffect(() => {
    let cancelled = false;
    userApi.me()
      .then((remoteUser) => {
        if (cancelled) return;
        setRole(remoteUser.role === 'admin' ? 'admin' : 'user');
        setRoleError('');
      })
      .catch((error) => {
        if (cancelled) return;
        setRole(readStoredRole() || 'user');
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
    setChatError('');
    setAutomationError('');
    setChatNotice('');
    setAutomationNotice('');
    setChatFieldErrors({});
    setAutomationFieldErrors({});
    try {
      const [documents, modelPayload] = await Promise.all([
        loadHarnessDocuments({
          getAggregate: harnessAdminApi.get,
          getChatGate: chatGateAdminApi.get,
          getAutomation: automationAdminApi.getConfig,
        }),
        modelsApi.list().catch(() => []),
      ]);
      const chatValues = normalizeChatGateConfig(documents.chatGate?.config);
      setChatForm(chatValues);
      setChatOriginal(chatValues);
      setChatMeta(documents.chatGate || null);
      setAutomationForm(withAutomationConfigDefaults(documents.automationEngine?.config));
      setAutomationMeta(documents.automationEngine || null);
      setToolGroups(documents.toolGroups);
      setModels(enabledModelItems(modelPayload));
      setUsedFallback(documents.usedFallback);
    } catch (error) {
      setLoadError(error.message || t('admin.harnessLoadFailed'));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    if (!roleLoading && role === 'admin') loadConfig();
  }, [loadConfig, role, roleLoading]);

  const setChatField = (key, value) => {
    setChatForm((current) => ({ ...current, [key]: value }));
    setChatFieldErrors((current) => ({ ...current, [key]: undefined }));
    setChatError('');
    setChatNotice('');
  };

  const setAutomationField = (key, value) => {
    setAutomationForm((current) => ({ ...current, [key]: value }));
    setAutomationFieldErrors((current) => ({ ...current, [key]: undefined }));
    setAutomationError('');
    setAutomationNotice('');
  };

  const setToolGroupEnabled = (name, enabled) => {
    setAutomationForm((current) => ({
      ...current,
      tool_groups: {
        ...(current?.tool_groups || {}),
        [name]: enabled,
      },
    }));
    setAutomationError('');
    setAutomationNotice('');
  };

  const saveChatConfig = async () => {
    const { errors, values } = validateChatGateForm(
      chatForm,
      (min, max) => t('admin.chatGateRangeError', { min, max }),
      {
        inputBudget: t('admin.chatInputBudgetOrderError'),
        outputBudget: t('admin.chatOutputBudgetOrderError'),
        childTimeout: t('admin.chatChildTimeoutOrderError'),
      },
    );
    if (Object.keys(errors).length) {
      setChatFieldErrors(errors);
      setChatError(t('admin.chatGateValidationFailed'));
      return;
    }
    const payload = changedChatGatePayload(values, chatOriginal);
    if (!Object.keys(payload).length) {
      setChatNotice(t('admin.chatGateNoChanges'));
      return;
    }
    setChatSaving(true);
    setChatError('');
    setChatNotice('');
    try {
      const document = await chatGateAdminApi.update(payload);
      const nextValues = normalizeChatGateConfig(document?.config);
      setChatForm(nextValues);
      setChatOriginal(nextValues);
      setChatMeta(document || null);
      setChatFieldErrors({});
      setChatNotice(t('admin.harnessMainSaved'));
    } catch (error) {
      setChatError(error.message || t('admin.harnessMainSaveFailed'));
    } finally {
      setChatSaving(false);
    }
  };

  const saveAutomationConfig = async () => {
    if (!automationForm) return;
    const errors = validateAutomationNumberFields(automationForm, t);
    if (Object.keys(errors).length) {
      setAutomationFieldErrors(errors);
      setAutomationError(t('settings.automationValidationFailed'));
      return;
    }
    setAutomationSaving(true);
    setAutomationError('');
    setAutomationNotice('');
    try {
      const document = await automationAdminApi.saveConfig(
        automationConfigPayload(automationForm),
      );
      setAutomationForm(withAutomationConfigDefaults(document?.config));
      setAutomationMeta(document || null);
      setAutomationFieldErrors({});
      setAutomationNotice(t('admin.harnessChildSaved'));
    } catch (error) {
      setAutomationError(error.message || t('admin.harnessChildSaveFailed'));
    } finally {
      setAutomationSaving(false);
    }
  };

  const busy = loading || chatSaving || automationSaving || microBusy;

  return (
    <AppShell>
      <div className="admin-page page-wrap harness-page">
        {roleLoading ? (
          <div className="admin-state" role="status">{t('admin.checkingAdmin')}</div>
        ) : role !== 'admin' ? (
          <section className="admin-access-denied">
            <p className="admin-kicker">ADMIN ONLY</p>
            <h1 className="page-title">{t('admin.harnessAccessDenied')}</h1>
            <p>{t('admin.harnessAdminOnly')}</p>
            {roleError && <small>{roleError}</small>}
          </section>
        ) : (
          <>
            <header className="admin-page-head">
              <div>
                <p className="admin-kicker">AGENT HARNESS</p>
                <h1 className="page-title">{t('admin.harnessTitle')}</h1>
                <p className="page-sub">{t('admin.harnessSubtitle')}</p>
              </div>
              <button type="button" className="btn-secondary" onClick={() => {
                loadConfig();
                setMicroRefreshKey((key) => key + 1);
              }} disabled={busy}>
                {t('common.refresh')}
              </button>
            </header>

            {usedFallback && (
              <div className="chat-gate-banner harness-page-banner is-info">
                {t('admin.harnessFallback')}
              </div>
            )}
            {loadError && (
              <div className="chat-gate-banner harness-page-banner is-error">{loadError}</div>
            )}
            {loading && !chatForm && !automationForm && (
              <div className="admin-state" role="status">{t('admin.harnessLoading')}</div>
            )}

            {chatForm && (
              <section className="admin-panel chat-gate-panel harness-section">
                <div className="admin-panel-head chat-gate-panel-head">
                  <div>
                    <p className="harness-section-index">A</p>
                    <h2>{t('admin.harnessMainSection')}</h2>
                    <p>{t('admin.harnessMainHint')}</p>
                  </div>
                  {chatMeta?.updated_at && (
                    <span className="admin-count">
                      {t('admin.chatGateUpdatedAt', { time: chatMeta.updated_at })}
                    </span>
                  )}
                </div>
                {!chatMeta?.storage_available && (
                  <div className="chat-gate-banner is-warning">
                    {t('admin.chatGateStorageUnavailable')}
                  </div>
                )}
                {chatMeta?.overridden_fields?.length > 0 && (
                  <div className="chat-gate-banner is-info">{t('admin.chatGateEnvOverride')}</div>
                )}
                {chatError && <div className="chat-gate-banner is-error">{chatError}</div>}
                {chatNotice && <div className="chat-gate-banner is-success">{chatNotice}</div>}
                <div className="chat-gate-form">
                  <div className="chat-gate-grid">
                    {CHAT_GATE_FIELDS.map(({ key, min, max, step = 1, labelKey, hintKey }) => {
                      const source = chatMeta?.sources?.[key] || 'default';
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
                            step={step}
                            value={chatForm[key] ?? ''}
                            disabled={chatSaving}
                            aria-invalid={Boolean(chatFieldErrors[key])}
                            onChange={(event) => setChatField(key, event.target.value)}
                          />
                          <small className="ntf-hint">{t(hintKey)}</small>
                          <small className={chatFieldErrors[key] ? 'ntf-field-error' : 'ntf-hint'}>
                            {chatFieldErrors[key] || t('admin.chatGateRangeHint', { min, max })}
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
                    <button
                      type="button"
                      className="btn-primary"
                      onClick={saveChatConfig}
                      disabled={chatSaving || loading}
                    >
                      {chatSaving ? t('common.saving') : t('admin.harnessSaveMain')}
                    </button>
                  </div>
                </div>
              </section>
            )}

            {automationForm && (
              <>
                <section className="admin-panel harness-section">
                  <div className="admin-panel-head chat-gate-panel-head">
                    <div>
                      <p className="harness-section-index">B</p>
                      <h2>{t('admin.harnessChildSection')}</h2>
                      <p>{t('admin.harnessChildHint')}</p>
                    </div>
                    {automationMeta?.updated_at && (
                      <span className="admin-count">
                        {t('settings.automationUpdatedAt', { time: automationMeta.updated_at })}
                      </span>
                    )}
                  </div>
                  {!automationMeta?.storage_available && (
                    <div className="chat-gate-banner is-warning">
                      {t('settings.automationStorageFallback')}
                    </div>
                  )}
                  {automationError && (
                    <div className="chat-gate-banner is-error">{automationError}</div>
                  )}
                  {automationNotice && (
                    <div className="chat-gate-banner is-success">{automationNotice}</div>
                  )}
                  <div className="harness-section-body">
                    <AutomationEngineConfigFields
                      form={automationForm}
                      models={models}
                      saving={automationSaving}
                      fieldErrors={automationFieldErrors}
                      onFieldChange={setAutomationField}
                    />
                  </div>
                </section>

                <section className="admin-panel harness-section harness-tools-section">
                  <div className="admin-panel-head chat-gate-panel-head">
                    <div>
                      <p className="harness-section-index">C</p>
                      <h2>{t('admin.harnessToolsSection')}</h2>
                      <p>{t('admin.harnessToolsHint')}</p>
                    </div>
                  </div>
                  <div className="harness-section-body">
                    <div className="chat-gate-effect-note harness-tool-scope-note">
                      <strong>{t('admin.harnessReadOnlyTitle')}</strong>
                      <span>{t('admin.harnessReadOnlyHint')}</span>
                    </div>
                    {toolGroups.length ? (
                      <div className="harness-tool-grid">
                        {toolGroups.map((group) => (
                          <article className="harness-tool-card" key={group.name}>
                            <div className="harness-tool-head">
                              <div>
                                <span className="harness-tool-label">
                                  {t('admin.harnessToolGroupLabel')}
                                </span>
                                <h3>{t(`settings.toolGroup.${group.name}`)}</h3>
                                <code>{group.name}</code>
                              </div>
                              <label className="harness-tool-toggle">
                                <span>
                                  {automationForm.tool_groups?.[group.name] !== false
                                    ? t('common.enable')
                                    : t('common.disable')}
                                </span>
                                <span className="switch ntf-toggle">
                                  <input
                                    type="checkbox"
                                    checked={automationForm.tool_groups?.[group.name] !== false}
                                    disabled={automationSaving}
                                    aria-label={t(`settings.toolGroup.${group.name}`)}
                                    onChange={(event) => setToolGroupEnabled(
                                      group.name,
                                      event.target.checked,
                                    )}
                                  />
                                  <span className="switch-slider" />
                                </span>
                              </label>
                            </div>
                            <p className="harness-tool-description">{group.description}</p>
                            <div className="harness-tool-members">
                              <span className="harness-tool-label">
                                {t('admin.harnessMembersLabel', { count: group.members.length })}
                              </span>
                              <div className="harness-member-list">
                                {group.members.map((member) => <code key={member}>{member}</code>)}
                              </div>
                            </div>
                          </article>
                        ))}
                      </div>
                    ) : (
                      <div className="admin-state">{t('admin.harnessNoToolGroups')}</div>
                    )}
                    <div className="chat-gate-actions harness-save-tools">
                      <span className="ntf-hint">
                        {automationMeta?.updated_at
                          ? t('settings.automationUpdatedAt', { time: automationMeta.updated_at })
                          : t('settings.automationUsingDefaults')}
                      </span>
                      <button
                        type="button"
                        className="btn-primary"
                        disabled={automationSaving || loading}
                        onClick={saveAutomationConfig}
                      >
                        {automationSaving ? t('common.saving') : t('admin.harnessSaveChild')}
                      </button>
                    </div>
                  </div>
                </section>
              </>
            )}
            <MicroResearchConfigPanel refreshKey={microRefreshKey} onBusyChange={setMicroBusy} />
          </>
        )}
      </div>
    </AppShell>
  );
}
