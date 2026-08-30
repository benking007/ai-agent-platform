import { useCallback, useEffect, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import AppShell from '../components/AppShell.jsx';
import { hardRulesApi, readCachedUser, userApi } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';
import '../styles/admin.css';

function readStoredRole() {
  const user = readCachedUser();
  return user.role === 'admin' || user.role === 'user' ? user.role : null;
}

function FileStatus({ exists }) {
  const { t } = useTranslation();
  return (
    <span className={`agents-file-status ${exists ? 'is-present' : 'is-missing'}`}>
      {exists ? t('admin.agentFileExists') : t('admin.agentFileMissing')}
    </span>
  );
}

export default function HardRulesAdmin() {
  const { t } = useTranslation();
  const [role, setRole] = useState(readStoredRole);
  const [roleLoading, setRoleLoading] = useState(true);
  const [roleError, setRoleError] = useState('');
  const [exists, setExists] = useState(false);
  const [draft, setDraft] = useState('');
  const [savedContent, setSavedContent] = useState('');
  const [activeTab, setActiveTab] = useState('edit');
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const loadRules = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const result = await hardRulesApi.get();
      const content = typeof result?.content === 'string' ? result.content : '';
      setExists(Boolean(result?.exists));
      setDraft(content);
      setSavedContent(content);
    } catch (loadError) {
      setError(loadError.message || t('admin.hardRulesLoadFailed'));
      setExists(false);
      setDraft('');
      setSavedContent('');
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    let cancelled = false;
    userApi.me()
      .then((remoteUser) => {
        if (cancelled) return;
        const nextRole = remoteUser.role === 'admin' || remoteUser.role === 'user'
          ? remoteUser.role
          : (readStoredRole() || 'user');
        setRole(nextRole);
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

  useEffect(() => {
    if (!roleLoading && role === 'admin') loadRules();
  }, [loadRules, role, roleLoading]);

  const dirty = draft !== savedContent;

  const saveRules = async () => {
    if (!dirty) return;
    setSaving(true);
    setError('');
    setNotice('');
    try {
      const result = await hardRulesApi.update(draft);
      const content = typeof result?.content === 'string' ? result.content : draft;
      setExists(true);
      setDraft(content);
      setSavedContent(content);
      setNotice(t('admin.hardRulesSaved'));
    } catch (saveError) {
      setError(saveError.message || t('admin.hardRulesSaveFailed'));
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
            <h1 className="page-title">{t('admin.hardRulesAccessDenied')}</h1>
            <p>{t('admin.hardRulesAdminOnly')}</p>
            {roleError && <small>{roleError}</small>}
          </section>
        ) : (
          <>
            <header className="admin-page-head">
              <div>
                <p className="admin-kicker">HARD RULES</p>
                <h1 className="page-title">{t('admin.hardRules')}</h1>
                <p className="page-sub">{t('admin.hardRulesSubtitle')}</p>
              </div>
              <button type="button" className="btn-primary" disabled={saving || loading || !dirty} onClick={saveRules}>
                {saving ? t('common.saving') : t('admin.saveHardRules')}
              </button>
            </header>

            {notice && <div className="admin-notice">{notice}</div>}
            {error && <div className="auth-error admin-list-error">{error}</div>}

            <section className="admin-panel agents-files-editor-panel" aria-label={t('admin.hardRulesEditor')}>
              <div className="agents-editor-head">
                <div>
                  <p className="admin-kicker">HARD_RULES.md</p>
                  <h2>{t('admin.editHardRules')}</h2>
                </div>
                <div className="agents-editor-meta">
                  <FileStatus exists={exists} />
                  {dirty && <span className="agents-file-dirty">{t('admin.unsavedChanges')}</span>}
                </div>
              </div>
              <div className="agents-editor-tabs" role="tablist" aria-label={t('admin.hardRulesViewMode')}>
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === 'edit'}
                  className={activeTab === 'edit' ? 'is-active' : ''}
                  onClick={() => setActiveTab('edit')}
                >
                  {t('admin.editTab')}
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeTab === 'preview'}
                  className={activeTab === 'preview' ? 'is-active' : ''}
                  onClick={() => setActiveTab('preview')}
                >
                  {t('admin.previewTab')}
                </button>
              </div>
              {loading ? (
                <div className="admin-state">{t('admin.hardRulesLoading')}</div>
              ) : activeTab === 'edit' ? (
                <textarea
                  className="agents-file-textarea"
                  value={draft}
                  aria-label="HARD_RULES.md"
                  spellCheck="false"
                  onChange={(event) => setDraft(event.target.value)}
                />
              ) : (
                <div className="agents-file-preview markdown-body">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>{draft}</ReactMarkdown>
                </div>
              )}
            </section>
          </>
        )}
      </div>
    </AppShell>
  );
}
