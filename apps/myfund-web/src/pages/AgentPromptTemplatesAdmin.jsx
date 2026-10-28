import { useCallback, useEffect, useRef, useState } from 'react';
import AppShell from '../components/AppShell.jsx';
import {
  agentPromptTemplatesApi,
  readCachedUser,
  userApi,
} from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';
import {
  applicableTypesError,
  draftsEqual,
  findPlaceholders,
  normalizeTemplate,
  normalizeTemplates,
  parseApplicableTypes,
  templateDraft,
} from '../lib/agentPromptTemplatesAdmin.js';
import '../styles/admin.css';

function readStoredRole() {
  const user = readCachedUser();
  return user.role === 'admin' || user.role === 'user' ? user.role : null;
}

const emptyDraft = templateDraft(null);

export default function AgentPromptTemplatesAdmin() {
  const { t } = useTranslation();
  const [role, setRole] = useState(readStoredRole);
  const [roleLoading, setRoleLoading] = useState(true);
  const [roleError, setRoleError] = useState('');
  const [forbidden, setForbidden] = useState('');
  const [items, setItems] = useState([]);
  const [selectedKey, setSelectedKey] = useState(null);
  const selectedKeyRef = useRef(null);
  const [draft, setDraft] = useState(emptyDraft);
  const [saved, setSaved] = useState(emptyDraft);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [listError, setListError] = useState('');
  const [notice, setNotice] = useState('');

  const applySelection = useCallback((nextItems, preferredKey) => {
    const stillThere = preferredKey && nextItems.some((item) => item.key === preferredKey);
    const preferred = nextItems.find((item) => item.key === 'mybot_local_system');
    const nextKey = stillThere
      ? preferredKey
      : (preferred?.key || nextItems[0]?.key || null);
    const selected = nextItems.find((item) => item.key === nextKey) || null;
    const nextDraft = templateDraft(selected);
    selectedKeyRef.current = nextKey;
    setSelectedKey(nextKey);
    setDraft(nextDraft);
    setSaved(nextDraft);
  }, []);

  const loadTemplates = useCallback(async () => {
    setLoading(true);
    setListError('');
    setForbidden('');
    try {
      const nextItems = normalizeTemplates(await agentPromptTemplatesApi.list());
      setItems(nextItems);
      applySelection(nextItems, selectedKeyRef.current);
    } catch (error) {
      setItems([]);
      applySelection([], null);
      if (error?.status === 403) {
        setForbidden(error.message || t('admin.agentPromptTemplatesAdminOnly'));
        return;
      }
      setListError(error.message || t('admin.agentPromptTemplatesLoadFailed'));
    } finally {
      setLoading(false);
    }
  }, [applySelection, t]);

  useEffect(() => {
    let cancelled = false;
    const storedRole = readStoredRole();
    userApi.me()
      .then((remoteUser) => {
        if (cancelled) return;
        const nextRole = remoteUser.role === 'admin' || remoteUser.role === 'user'
          ? remoteUser.role
          : (storedRole || 'user');
        setRole(nextRole);
        setRoleError('');
      })
      .catch((error) => {
        if (cancelled) return;
        setRole(storedRole || 'user');
        setRoleError(error.message || t('admin.roleRefreshFailed'));
      })
      .finally(() => {
        if (!cancelled) setRoleLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [t]);

  useEffect(() => {
    if (!roleLoading && role === 'admin') loadTemplates();
  }, [loadTemplates, role, roleLoading]);

  const selected = items.find((item) => item.key === selectedKey) || null;
  const dirty = !draftsEqual(draft, saved);
  const placeholders = findPlaceholders(draft.template_body);

  const selectTemplate = (nextKey) => {
    if (nextKey === selectedKey) return;
    if (dirty && !window.confirm(t('admin.agentPromptTemplatesUnsavedConfirm'))) return;
    const next = items.find((item) => item.key === nextKey) || null;
    const nextDraft = templateDraft(next);
    selectedKeyRef.current = nextKey;
    setSelectedKey(nextKey);
    setDraft(nextDraft);
    setSaved(nextDraft);
    setNotice('');
    setListError('');
  };

  const saveTemplate = async () => {
    if (!selectedKey || !dirty) return;
    const name = draft.name.trim();
    const templateBody = draft.template_body;
    const types = parseApplicableTypes(draft.applicable_types);
    if (!name) {
      setListError(t('admin.agentPromptTemplateNameRequired'));
      return;
    }
    if (!templateBody.trim()) {
      setListError(t('admin.agentPromptTemplateBodyRequired'));
      return;
    }
    const typeError = applicableTypesError(types);
    if (typeError === 'required') {
      setListError(t('admin.agentPromptTemplateTypesRequired'));
      return;
    }
    if (typeError === 'invalid') {
      setListError(t('admin.agentPromptTemplateTypesInvalid'));
      return;
    }
    setSaving(true);
    setListError('');
    setNotice('');
    try {
      const result = await agentPromptTemplatesApi.update(selectedKey, {
        name,
        template_body: templateBody,
        enabled: Boolean(draft.enabled),
        applicable_types: types,
      });
      const savedItem = normalizeTemplate(result) || {
        ...selected,
        name,
        template_body: templateBody.trim(),
        enabled: Boolean(draft.enabled),
        applicable_types: types,
        version: (selected?.version || 0) + 1,
      };
      const nextDraft = templateDraft(savedItem);
      setDraft(nextDraft);
      setSaved(nextDraft);
      setItems((current) => current.map((item) => (
        item.key === selectedKey ? { ...item, ...savedItem } : item
      )));
      setNotice(t('admin.agentPromptTemplateSaved'));
    } catch (error) {
      if (error?.status === 403) {
        setForbidden(error.message || t('admin.agentPromptTemplatesAdminOnly'));
        return;
      }
      setListError(error.message || t('admin.agentPromptTemplatesSaveFailed'));
    } finally {
      setSaving(false);
    }
  };

  const accessDenied = role !== 'admin' || Boolean(forbidden);

  return (
    <AppShell>
      <div className="admin-page page-wrap">
        {roleLoading ? (
          <div className="admin-state" role="status">{t('admin.checkingAdmin')}</div>
        ) : accessDenied ? (
          <section className="admin-access-denied">
            <p className="admin-kicker">ADMIN ONLY</p>
            <h1 className="page-title">{t('admin.agentPromptTemplatesAccessDenied')}</h1>
            <p>{forbidden || t('admin.agentPromptTemplatesAdminOnly')}</p>
            {roleError && <small>{roleError}</small>}
          </section>
        ) : (
          <>
            <header className="admin-page-head">
              <div>
                <p className="admin-kicker">PROMPT TEMPLATES</p>
                <h1 className="page-title">{t('admin.agentPromptTemplates')}</h1>
                <p className="page-sub">{t('admin.agentPromptTemplatesSubtitle')}</p>
              </div>
              {selected && (
                <button type="button" className="btn-primary" disabled={saving || !dirty} onClick={saveTemplate}>
                  {saving ? t('common.saving') : t('admin.saveAgentPromptTemplate')}
                </button>
              )}
            </header>

            {notice && <div className="admin-notice">{notice}</div>}
            {listError && <div className="auth-error admin-list-error">{listError}</div>}

            <div className="agents-files-layout">
              <section className="admin-panel agents-files-list-panel" aria-label={t('admin.agentPromptTemplateList')}>
                <div className="admin-panel-head">
                  <div>
                    <h2>{t('admin.agentPromptTemplateList')}</h2>
                    <p>{t('admin.agentPromptTemplateListHint')}</p>
                  </div>
                  <span className="admin-count">{items.length}</span>
                </div>
                {loading ? (
                  <div className="admin-state">{t('admin.agentPromptTemplatesLoading')}</div>
                ) : items.length === 0 ? (
                  <div className="admin-state">{t('admin.agentPromptTemplatesEmpty')}</div>
                ) : (
                  <div className="agents-files-list">
                    {items.map((item) => (
                      <button
                        type="button"
                        key={item.key}
                        className={`agents-file-card${item.key === selectedKey ? ' is-active' : ''}`}
                        onClick={() => selectTemplate(item.key)}
                      >
                        <span className="agents-file-card-title">{item.name}</span>
                        <code>{item.key}</code>
                        <span className={`admin-badge ${item.enabled ? 'is-success' : 'is-muted'}`}>
                          {item.enabled ? t('settings.enabled') : t('settings.disabled')}
                        </span>
                      </button>
                    ))}
                  </div>
                )}
              </section>

              <section className="admin-panel agents-files-editor-panel" aria-label={t('admin.editAgentPromptTemplate')}>
                {selected ? (
                  <>
                    <div className="agents-editor-head">
                      <div>
                        <p className="admin-kicker">{selected.key}</p>
                        <h2>{t('admin.editAgentPromptTemplate')}</h2>
                      </div>
                      <div className="agents-editor-meta">
                        <span className={`admin-badge ${draft.enabled ? 'is-success' : 'is-muted'}`}>
                          {draft.enabled ? t('settings.enabled') : t('settings.disabled')}
                        </span>
                        <span>{t('admin.agentPromptTemplateVersion')} {selected.version}</span>
                        {dirty && <span className="agents-file-dirty">{t('admin.unsavedChanges')}</span>}
                      </div>
                    </div>
                    <div className="agent-prompt-fields">
                      <label className="field-block">
                        <span className="field-label">{t('admin.agentPromptTemplateName')}</span>
                        <input
                          className="input"
                          value={draft.name}
                          aria-label={t('admin.agentPromptTemplateName')}
                          onChange={(event) => setDraft((current) => ({ ...current, name: event.target.value }))}
                        />
                      </label>
                      <label className="field-block">
                        <span className="field-label">{t('admin.agentPromptTemplateTypes')}</span>
                        <input
                          className="input"
                          value={draft.applicable_types}
                          aria-label={t('admin.agentPromptTemplateTypes')}
                          onChange={(event) => setDraft((current) => ({
                            ...current,
                            applicable_types: event.target.value,
                          }))}
                        />
                        <small className="admin-field-help">{t('admin.agentPromptTemplateTypesHint')}</small>
                      </label>
                      <div className="admin-toggle-field">
                        <div>
                          <strong>{t('admin.agentPromptTemplateEnabled')}</strong>
                          <small>{t('admin.agentPromptTemplateEnabledHint')}</small>
                        </div>
                        <label className="admin-switch">
                          <input
                            type="checkbox"
                            checked={draft.enabled}
                            aria-label={t('admin.agentPromptTemplateEnabled')}
                            onChange={(event) => setDraft((current) => ({
                              ...current,
                              enabled: event.target.checked,
                            }))}
                          />
                          <span className="admin-switch-track" aria-hidden="true" />
                        </label>
                      </div>
                    </div>
                    <p className="agent-prompt-hint">{t('admin.agentPromptTemplatePlaceholderHint')}</p>
                    {placeholders.length > 0 && (
                      <p className="agent-prompt-hint">
                        {t('admin.agentPromptTemplatePlaceholders')}
                        {' '}
                        {placeholders.map((name) => `{{${name}}}`).join(' ')}
                      </p>
                    )}
                    <textarea
                      className="agents-file-textarea"
                      value={draft.template_body}
                      aria-label={t('admin.agentPromptTemplateBody')}
                      spellCheck="false"
                      onChange={(event) => setDraft((current) => ({
                        ...current,
                        template_body: event.target.value,
                      }))}
                    />
                  </>
                ) : (
                  <div className="admin-editor-empty">
                    <h2>{t('admin.editAgentPromptTemplate')}</h2>
                    <p>{t('admin.agentPromptTemplateEditorEmpty')}</p>
                  </div>
                )}
              </section>
            </div>
          </>
        )}
      </div>
    </AppShell>
  );
}
