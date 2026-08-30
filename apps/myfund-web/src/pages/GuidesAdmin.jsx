import { useCallback, useEffect, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import AppShell from '../components/AppShell.jsx';
import { guidesFilesApi, readCachedUser, userApi } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';
import '../styles/admin.css';

const GUIDE_NAMES = ['fund', 'stock', 'gold', 'bond', 'macro'];

function readStoredRole() {
  const user = readCachedUser();
  return user.role === 'admin' || user.role === 'user' ? user.role : null;
}

function normalizeItems(payload) {
  if (!Array.isArray(payload?.items)) throw new Error('分析框架列表响应格式无效');
  const byName = new Map(payload.items.map((item) => [item.name, item]));
  return GUIDE_NAMES.map((name) => {
    const item = byName.get(name) || {};
    return {
      name,
      file: String(item.file || `${name.toUpperCase()}_ANALYSIS_GUIDE.md`),
      bytes: Number(item.bytes) || 0,
    };
  });
}

function guideLabel(name, t) {
  return t(`admin.guide.${name}`);
}

function GuideFileStatus({ bytes }) {
  const { t } = useTranslation();
  return (
    <span className={`agents-file-status${bytes > 0 ? ' is-present' : ' is-missing'}`}>
      {bytes > 0 ? t('admin.guideFileBytes', { bytes }) : t('admin.guideFileMissing')}
    </span>
  );
}

export default function GuidesAdmin() {
  const { t } = useTranslation();
  const [role, setRole] = useState(readStoredRole);
  const [roleLoading, setRoleLoading] = useState(true);
  const [roleError, setRoleError] = useState('');
  const [items, setItems] = useState([]);
  const [selectedName, setSelectedName] = useState(null);
  const selectedRef = useRef(null);
  const [draft, setDraft] = useState('');
  const [savedContent, setSavedContent] = useState('');
  const [activeTab, setActiveTab] = useState('edit');
  const [loading, setLoading] = useState(false);
  const [reading, setReading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [listError, setListError] = useState('');
  const [notice, setNotice] = useState('');

  const loadGuide = useCallback(async (name) => {
    setReading(true);
    setListError('');
    try {
      const result = await guidesFilesApi.get(name);
      const content = typeof result?.content === 'string' ? result.content : '';
      setDraft(content);
      setSavedContent(content);
    } catch (error) {
      setListError(error.message || t('admin.guidesFilesLoadFailed'));
      setDraft('');
      setSavedContent('');
    } finally {
      setReading(false);
    }
  }, [t]);

  const loadFiles = useCallback(async () => {
    setLoading(true);
    setListError('');
    try {
      const nextItems = normalizeItems(await guidesFilesApi.list());
      setItems(nextItems);
      const nextName = selectedRef.current && GUIDE_NAMES.includes(selectedRef.current)
        ? selectedRef.current
        : nextItems[0]?.name || null;
      selectedRef.current = nextName;
      setSelectedName(nextName);
      if (nextName) await loadGuide(nextName);
    } catch (error) {
      setListError(error.message || t('admin.guidesFilesLoadFailed'));
      setItems([]);
      selectedRef.current = null;
      setSelectedName(null);
      setDraft('');
      setSavedContent('');
    } finally {
      setLoading(false);
    }
  }, [loadGuide, t]);

  useEffect(() => {
    let cancelled = false;
    const storedRole = readStoredRole();
    userApi.me()
      .then((remoteUser) => {
        if (cancelled) return;
        setRole(remoteUser.role === 'admin' || remoteUser.role === 'user'
          ? remoteUser.role
          : (storedRole || 'user'));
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
    return () => { cancelled = true; };
  }, [t]);

  useEffect(() => {
    if (!roleLoading && role === 'admin') loadFiles();
  }, [loadFiles, role, roleLoading]);

  const selected = items.find((item) => item.name === selectedName) || null;
  const dirty = draft !== savedContent;

  const selectFile = async (name) => {
    if (name === selectedName) return;
    if (dirty && !window.confirm(t('admin.guidesFilesUnsavedConfirm'))) return;
    selectedRef.current = name;
    setSelectedName(name);
    setActiveTab('edit');
    setNotice('');
    await loadGuide(name);
  };

  const saveFile = async () => {
    if (!selectedName || !dirty) return;
    setSaving(true);
    setListError('');
    setNotice('');
    try {
      const result = await guidesFilesApi.update(selectedName, draft);
      const content = typeof result?.content === 'string' ? result.content : draft;
      setDraft(content);
      setSavedContent(content);
      setItems((current) => current.map((item) => (
        item.name === selectedName ? { ...item, bytes: new TextEncoder().encode(content).length } : item
      )));
      setNotice(t('admin.guideFileSaved'));
    } catch (error) {
      setListError(error.message || t('admin.guideFileSaveFailed'));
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
            <h1 className="page-title">{t('admin.guidesFilesAccessDenied')}</h1>
            <p>{t('admin.guidesFilesAdminOnly')}</p>
            {roleError && <small>{roleError}</small>}
          </section>
        ) : (
          <>
            <header className="admin-page-head">
              <div>
                <p className="admin-kicker">ANALYSIS FRAMEWORKS</p>
                <h1 className="page-title">{t('admin.guidesFiles')}</h1>
                <p className="page-sub">{t('admin.guidesFilesSubtitle')}</p>
              </div>
              {selected && (
                <button type="button" className="btn-primary" disabled={saving || !dirty} onClick={saveFile}>
                  {saving ? t('common.saving') : t('admin.saveGuideFile')}
                </button>
              )}
            </header>

            {notice && <div className="admin-notice">{notice}</div>}
            {listError && <div className="auth-error admin-list-error">{listError}</div>}

            <div className="agents-files-layout">
              <section className="admin-panel agents-files-list-panel" aria-label={t('admin.guideFileList')}>
                <div className="admin-panel-head">
                  <div>
                    <h2>{t('admin.guideFileList')}</h2>
                    <p>{t('admin.guideFileListHint')}</p>
                  </div>
                  <span className="admin-count">{items.length}</span>
                </div>
                {loading ? (
                  <div className="admin-state">{t('admin.guidesFilesLoading')}</div>
                ) : (
                  <div className="agents-files-list">
                    {items.map((item) => (
                      <button
                        type="button"
                        key={item.name}
                        className={`agents-file-card${item.name === selectedName ? ' is-active' : ''}`}
                        onClick={() => selectFile(item.name)}
                      >
                        <span className="agents-file-card-title">{guideLabel(item.name, t)}</span>
                        <code>{item.file}</code>
                        <GuideFileStatus bytes={item.bytes} />
                      </button>
                    ))}
                  </div>
                )}
              </section>

              <section className="admin-panel agents-files-editor-panel" aria-label={t('admin.editGuideFile')}>
                {selected ? (
                  <>
                    <div className="agents-editor-head">
                      <div>
                        <p className="admin-kicker">{selected.file}</p>
                        <h2>{t('admin.editGuideFile')}</h2>
                      </div>
                      <div className="agents-editor-meta">
                        <GuideFileStatus bytes={selected.bytes} />
                        {dirty && <span className="agents-file-dirty">{t('admin.unsavedChanges')}</span>}
                      </div>
                    </div>
                    <div className="agents-editor-tabs" role="tablist" aria-label={t('admin.guideFileViewMode')}>
                      <button type="button" role="tab" aria-selected={activeTab === 'edit'} className={activeTab === 'edit' ? 'is-active' : ''} onClick={() => setActiveTab('edit')}>
                        {t('admin.editTab')}
                      </button>
                      <button type="button" role="tab" aria-selected={activeTab === 'preview'} className={activeTab === 'preview' ? 'is-active' : ''} onClick={() => setActiveTab('preview')}>
                        {t('admin.previewTab')}
                      </button>
                    </div>
                    {reading ? (
                      <div className="admin-state">{t('common.loading')}</div>
                    ) : activeTab === 'edit' ? (
                      <textarea className="agents-file-textarea" value={draft} aria-label={selected.file} spellCheck="false" onChange={(event) => setDraft(event.target.value)} />
                    ) : (
                      <div className="agents-file-preview markdown-body">
                        <ReactMarkdown remarkPlugins={[remarkGfm]}>{draft}</ReactMarkdown>
                      </div>
                    )}
                  </>
                ) : (
                  <div className="admin-editor-empty">
                    <h2>{t('admin.editGuideFile')}</h2>
                    <p>{t('admin.guideFileEditorEmptyHint')}</p>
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
