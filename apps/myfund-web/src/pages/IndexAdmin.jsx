import { useCallback, useEffect, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import AppShell from '../components/AppShell.jsx';
import { indexFilesApi, readCachedUser, userApi } from '../api/client.js';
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

export default function IndexAdmin() {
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

  const loadIndex = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const result = await indexFilesApi.get();
      const content = typeof result?.content === 'string' ? result.content : '';
      setExists(Boolean(result?.exists));
      setDraft(content);
      setSavedContent(content);
    } catch (loadError) {
      setError(loadError.message || t('admin.indexFileLoadFailed'));
      setExists(false);
      setDraft('');
      setSavedContent('');
    } finally {
      setLoading(false);
    }
  }, [t]);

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
      .catch((loadError) => {
        if (cancelled) return;
        setRole(storedRole || 'user');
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
    if (!roleLoading && role === 'admin') loadIndex();
  }, [loadIndex, role, roleLoading]);

  const dirty = draft !== savedContent;

  const saveIndex = async () => {
    if (!dirty) return;
    setSaving(true);
    setError('');
    setNotice('');
    try {
      const result = await indexFilesApi.update(draft);
      const content = typeof result?.content === 'string' ? result.content : draft;
      setExists(true);
      setDraft(content);
      setSavedContent(content);
      setNotice(t('admin.indexFileSaved'));
    } catch (saveError) {
      setError(saveError.message || t('admin.indexFileSaveFailed'));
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
            <h1 className="page-title">{t('admin.indexFilesAccessDenied')}</h1>
            <p>{t('admin.indexFilesAdminOnly')}</p>
            {roleError && <small>{roleError}</small>}
          </section>
        ) : (
          <>
            <header className="admin-page-head">
              <div>
                <p className="admin-kicker">FIN_DATA_INDEX.md</p>
                <h1 className="page-title">{t('admin.indexFiles')}</h1>
                <p className="page-sub">{t('admin.indexFilesSubtitle')}</p>
              </div>
              <button type="button" className="btn-primary" disabled={saving || loading || !dirty} onClick={saveIndex}>
                {saving ? t('common.saving') : t('admin.saveIndexFile')}
              </button>
            </header>

            {notice && <div className="admin-notice">{notice}</div>}
            {error && <div className="auth-error admin-list-error">{error}</div>}

            <section className="admin-panel agents-files-editor-panel" aria-label={t('admin.indexFileEditor')}>
              <div className="agents-editor-head">
                <div>
                  <p className="admin-kicker">FIN_DATA_INDEX.md</p>
                  <h2>{t('admin.editIndexFile')}</h2>
                </div>
                <div className="agents-editor-meta">
                  <FileStatus exists={exists} />
                  {dirty && <span className="agents-file-dirty">{t('admin.unsavedChanges')}</span>}
                </div>
              </div>
              <div className="agents-editor-tabs" role="tablist" aria-label={t('admin.indexFileViewMode')}>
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
                <div className="admin-state">{t('admin.indexFileLoading')}</div>
              ) : activeTab === 'edit' ? (
                <textarea
                  className="agents-file-textarea"
                  value={draft}
                  aria-label="FIN_DATA_INDEX.md"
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
