import { useCallback, useEffect, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import AppShell from '../components/AppShell.jsx';
import {
  agentsFilesApi,
  readCachedUser,
  userApi,
} from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';
import {
  FILE_ROLES,
  normalizeItems,
  roleDescKey,
  roleLabelKey,
} from '../lib/agentsFilesAdmin.js';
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

export default function AgentsFilesAdmin() {
  const { t } = useTranslation();
  const [role, setRole] = useState(readStoredRole);
  const [roleLoading, setRoleLoading] = useState(true);
  const [roleError, setRoleError] = useState('');
  const [items, setItems] = useState([]);
  const [selectedRole, setSelectedRole] = useState(null);
  const selectedRoleRef = useRef(null);
  const [draft, setDraft] = useState('');
  const [savedContent, setSavedContent] = useState('');
  const [activeTab, setActiveTab] = useState('edit');
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [listError, setListError] = useState('');
  const [notice, setNotice] = useState('');

  const loadFiles = useCallback(async () => {
    setLoading(true);
    setListError('');
    try {
      const nextItems = normalizeItems(await agentsFilesApi.list());
      setItems(nextItems);
      const nextRole = selectedRoleRef.current && FILE_ROLES.includes(selectedRoleRef.current)
        ? selectedRoleRef.current
        : nextItems[0]?.role || null;
      selectedRoleRef.current = nextRole;
      setSelectedRole(nextRole);
      const selected = nextItems.find((item) => item.role === nextRole);
      const content = selected?.content ?? '';
      setDraft(content);
      setSavedContent(content);
    } catch (error) {
      setListError(error.message || t('admin.agentsFilesLoadFailed'));
      setItems([]);
      selectedRoleRef.current = null;
      setSelectedRole(null);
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
    if (!roleLoading && role === 'admin') loadFiles();
  }, [loadFiles, role, roleLoading]);

  const selected = items.find((item) => item.role === selectedRole) || null;
  const dirty = draft !== savedContent;

  const selectFile = (nextRole) => {
    if (nextRole === selectedRole) return;
    if (dirty && !window.confirm(t('admin.agentsFilesUnsavedConfirm'))) return;
    const next = items.find((item) => item.role === nextRole);
    const content = next?.content ?? '';
    selectedRoleRef.current = nextRole;
    setSelectedRole(nextRole);
    setDraft(content);
    setSavedContent(content);
    setActiveTab('edit');
    setNotice('');
  };

  const saveFile = async () => {
    if (!selectedRole || !dirty) return;
    setSaving(true);
    setListError('');
    setNotice('');
    try {
      const result = await agentsFilesApi.update(selectedRole, draft);
      const content = typeof result?.content === 'string' ? result.content : draft;
      setDraft(content);
      setSavedContent(content);
      setItems((current) => current.map((item) => (
        item.role === selectedRole ? { ...item, exists: true, content } : item
      )));
      setNotice(t('admin.agentFileSaved'));
    } catch (error) {
      setListError(error.message || t('admin.agentFileSaveFailed'));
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
            <h1 className="page-title">{t('admin.agentsFilesAccessDenied')}</h1>
            <p>{t('admin.agentsFilesAdminOnly')}</p>
            {roleError && <small>{roleError}</small>}
          </section>
        ) : (
          <>
            <header className="admin-page-head">
              <div>
                <p className="admin-kicker">AGENT CONSTRAINTS</p>
                <h1 className="page-title">{t('admin.agentsFiles')}</h1>
                <p className="page-sub">{t('admin.agentsFilesSubtitle')}</p>
              </div>
              {selected && (
                <button type="button" className="btn-primary" disabled={saving || !dirty} onClick={saveFile}>
                  {saving ? t('common.saving') : t('admin.saveAgentFile')}
                </button>
              )}
            </header>

            {notice && <div className="admin-notice">{notice}</div>}
            {listError && <div className="auth-error admin-list-error">{listError}</div>}

            <div className="agents-files-layout">
              <section className="admin-panel agents-files-list-panel" aria-label={t('admin.agentFileList')}>
                <div className="admin-panel-head">
                  <div>
                    <h2>{t('admin.agentFileList')}</h2>
                    <p>{t('admin.agentFileListHint')}</p>
                  </div>
                  <span className="admin-count">{items.length}</span>
                </div>
                {loading ? (
                  <div className="admin-state">{t('admin.agentsFilesLoading')}</div>
                ) : (
                  <div className="agents-files-list">
                    {items.map((item) => {
                      const labelKey = roleLabelKey(item.role);
                      return (
                        <button
                          type="button"
                          key={item.role}
                          className={`agents-file-card${item.role === selectedRole ? ' is-active' : ''}`}
                          onClick={() => selectFile(item.role)}
                        >
                          <span className="agents-file-card-title">
                            {labelKey ? t(labelKey) : item.role}
                          </span>
                          <code>{item.file}</code>
                          <FileStatus exists={item.exists} />
                        </button>
                      );
                    })}
                  </div>
                )}
              </section>

              <section className="admin-panel agents-files-editor-panel" aria-label={t('admin.editAgentFile')}>
                {selected ? (
                  <>
                    <div className="agents-editor-head">
                      <div>
                        <p className="admin-kicker">{selected.file}</p>
                        <h2>{t('admin.editAgentFile')}</h2>
                        {roleDescKey(selected.role) && (
                          <p className="page-sub">{t(roleDescKey(selected.role))}</p>
                        )}
                      </div>
                      <div className="agents-editor-meta">
                        <FileStatus exists={selected.exists} />
                        {dirty && <span className="agents-file-dirty">{t('admin.unsavedChanges')}</span>}
                      </div>
                    </div>
                    <div className="agents-editor-tabs" role="tablist" aria-label={t('admin.agentFileViewMode')}>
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
                    {activeTab === 'edit' ? (
                      <textarea
                        className="agents-file-textarea"
                        value={draft}
                        aria-label={selected.file}
                        spellCheck="false"
                        onChange={(event) => setDraft(event.target.value)}
                      />
                    ) : (
                      <div className="agents-file-preview markdown-body">
                        <ReactMarkdown remarkPlugins={[remarkGfm]}>{draft}</ReactMarkdown>
                      </div>
                    )}
                  </>
                ) : (
                  <div className="admin-editor-empty">
                    <h2>{t('admin.editAgentFile')}</h2>
                    <p>{t('admin.agentFileEditorEmptyHint')}</p>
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
