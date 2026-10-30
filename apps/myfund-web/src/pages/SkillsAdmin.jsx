import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import AppShell from '../components/AppShell.jsx';
import SharedSkillsAdmin from '../components/SharedSkillsAdmin.jsx';
import { readCachedUser, skillsFilesApi, userApi } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';
import {
  clampSkillsListWidth,
  filterSkills,
  highlightLanguage,
  highlightSource,
  normalizeSkills,
  readSkillsListWidthPref,
  skillFileKey,
  skillsListWidthFromDrag,
  utf8Bytes,
  writeSkillsListWidthPref,
} from '../lib/skillsAdmin.js';
import '../styles/admin.css';

function readStoredRole() {
  const user = readCachedUser();
  return user.role === 'admin' || user.role === 'user' ? user.role : null;
}

function SkillFileStatus({ bytes }) {
  const { t } = useTranslation();
  return (
    <span className={`agents-file-status${bytes > 0 ? ' is-present' : ' is-missing'}`}>
      {t('admin.skillsFileBytes', { bytes })}
    </span>
  );
}

function HighlightEditor({ value, filename, ariaLabel, onChange }) {
  const preRef = useRef(null);
  const taRef = useRef(null);
  const lang = highlightLanguage(filename);
  const html = `${highlightSource(value, lang)}\n`;

  const syncScroll = () => {
    if (!preRef.current || !taRef.current) return;
    preRef.current.scrollTop = taRef.current.scrollTop;
    preRef.current.scrollLeft = taRef.current.scrollLeft;
  };

  return (
    <div className="skills-highlight-editor" data-testid="skills-highlight-editor">
      <pre
        ref={preRef}
        className="skills-highlight-pre"
        aria-hidden="true"
        dangerouslySetInnerHTML={{ __html: html }}
      />
      <textarea
        ref={taRef}
        className="skills-highlight-textarea"
        value={value}
        aria-label={ariaLabel}
        spellCheck="false"
        onChange={(event) => onChange(event.target.value)}
        onScroll={syncScroll}
      />
    </div>
  );
}

export default function SkillsAdmin() {
  const { t } = useTranslation();
  const [role, setRole] = useState(readStoredRole);
  const [roleLoading, setRoleLoading] = useState(true);
  const [roleError, setRoleError] = useState('');
  const [items, setItems] = useState([]);
  const [query, setQuery] = useState('');
  const [expanded, setExpanded] = useState({});
  const [selectedSkill, setSelectedSkill] = useState(null);
  const [selectedFile, setSelectedFile] = useState(null);
  const selectedRef = useRef({ skill: null, file: null });
  const [draft, setDraft] = useState('');
  const [savedContent, setSavedContent] = useState('');
  const [activeTab, setActiveTab] = useState('edit');
  const [loading, setLoading] = useState(false);
  const [reading, setReading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [listError, setListError] = useState('');
  const [notice, setNotice] = useState('');
  const layoutRef = useRef(null);
  const widthRef = useRef(280);
  const dragRef = useRef(null);
  const [listWidth, setListWidth] = useState(280);
  const [dragging, setDragging] = useState(false);

  const applyListWidth = useCallback((width) => {
    const containerWidth = layoutRef.current?.getBoundingClientRect().width;
    const next = clampSkillsListWidth(width, containerWidth);
    widthRef.current = next;
    setListWidth(next);
    return next;
  }, []);

  useEffect(() => {
    applyListWidth(readSkillsListWidthPref(
      typeof window !== 'undefined' ? window.localStorage : undefined,
      layoutRef.current?.getBoundingClientRect().width,
    ));
  }, [applyListWidth]);

  useEffect(() => {
    const onResize = () => applyListWidth(widthRef.current);
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, [applyListWidth]);

  const loadFile = useCallback(async (skill, file) => {
    setReading(true);
    setListError('');
    try {
      const result = await skillsFilesApi.get(skill, file);
      const content = typeof result?.content === 'string' ? result.content : '';
      setDraft(content);
      setSavedContent(content);
    } catch (error) {
      setListError(error.message || t('admin.skillsFilesLoadFailed'));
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
      const nextItems = normalizeSkills(await skillsFilesApi.list());
      setItems(nextItems);
      const current = selectedRef.current;
      const stillThere = nextItems.some((item) => (
        item.name === current.skill && item.files.some((file) => file.file === current.file)
      ));
      if (stillThere) {
        setExpanded((prev) => ({ ...prev, [current.skill]: true }));
        await loadFile(current.skill, current.file);
      }
    } catch (error) {
      setListError(error.message || t('admin.skillsFilesLoadFailed'));
      setItems([]);
      selectedRef.current = { skill: null, file: null };
      setSelectedSkill(null);
      setSelectedFile(null);
      setDraft('');
      setSavedContent('');
    } finally {
      setLoading(false);
    }
  }, [loadFile, t]);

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

  const visibleItems = useMemo(() => filterSkills(items, query), [items, query]);
  const selected = items
    .find((item) => item.name === selectedSkill)
    ?.files.find((file) => file.file === selectedFile) || null;
  const dirty = draft !== savedContent;
  const draftBytes = utf8Bytes(draft);

  const toggleSkill = (name) => {
    setExpanded((prev) => ({ ...prev, [name]: !prev[name] }));
  };

  const selectFile = async (skill, file) => {
    if (skill === selectedSkill && file === selectedFile) return;
    if (dirty && !window.confirm(t('admin.skillsFilesUnsavedConfirm'))) return;
    selectedRef.current = { skill, file };
    setSelectedSkill(skill);
    setSelectedFile(file);
    setExpanded((prev) => ({ ...prev, [skill]: true }));
    setActiveTab('edit');
    setNotice('');
    await loadFile(skill, file);
  };

  const saveFile = async () => {
    if (!selectedSkill || !selectedFile || !dirty) return;
    setSaving(true);
    setListError('');
    setNotice('');
    try {
      const result = await skillsFilesApi.update(selectedSkill, selectedFile, draft);
      const content = typeof result?.content === 'string' ? result.content : draft;
      const bytes = Number(result?.bytes) || utf8Bytes(content);
      setDraft(content);
      setSavedContent(content);
      setItems((current) => current.map((item) => {
        if (item.name !== selectedSkill) return item;
        const files = item.files.map((file) => (
          file.file === selectedFile ? { ...file, bytes } : file
        ));
        return {
          ...item,
          files,
          bytes_total: files.reduce((sum, file) => sum + (Number(file.bytes) || 0), 0),
        };
      }));
      setNotice(t('admin.skillsFileSaved'));
    } catch (error) {
      setListError(error.message || t('admin.skillsFileSaveFailed'));
    } finally {
      setSaving(false);
    }
  };

  const onResizeStart = (event) => {
    event.preventDefault();
    dragRef.current = { startWidth: listWidth, startX: event.clientX };
    setDragging(true);
    document.body.classList.add('skills-is-resizing');
  };

  useEffect(() => {
    if (!dragging) return undefined;
    const onMove = (event) => {
      const next = skillsListWidthFromDrag({
        startWidth: dragRef.current.startWidth,
        startX: dragRef.current.startX,
        clientX: event.clientX,
        containerWidth: layoutRef.current?.getBoundingClientRect().width,
      });
      applyListWidth(next);
    };
    const onUp = () => {
      setDragging(false);
      document.body.classList.remove('skills-is-resizing');
      writeSkillsListWidthPref(
        typeof window !== 'undefined' ? window.localStorage : undefined,
        widthRef.current,
      );
    };
    window.addEventListener('mousemove', onMove);
    window.addEventListener('mouseup', onUp);
    return () => {
      window.removeEventListener('mousemove', onMove);
      window.removeEventListener('mouseup', onUp);
      document.body.classList.remove('skills-is-resizing');
    };
  }, [applyListWidth, dragging]);

  return (
    <AppShell>
      <div className="admin-page page-wrap">
        {roleLoading ? (
          <div className="admin-state" role="status">{t('admin.checkingAdmin')}</div>
        ) : role !== 'admin' ? (
          <section className="admin-access-denied">
            <p className="admin-kicker">ADMIN ONLY</p>
            <h1 className="page-title">{t('admin.skillsFilesAccessDenied')}</h1>
            <p>{t('admin.skillsFilesAdminOnly')}</p>
            {roleError && <small>{roleError}</small>}
          </section>
        ) : (
          <>
            <header className="admin-page-head">
              <div>
                <p className="admin-kicker">SKILLS</p>
                <h1 className="page-title">{t('admin.skillsFiles')}</h1>
                <p className="page-sub">{t('admin.skillsFilesSubtitle')}</p>
              </div>
              {selected && (
                <button type="button" className="btn-primary" disabled={saving || !dirty} onClick={saveFile}>
                  {saving ? t('common.saving') : t('admin.saveSkillsFile')}
                </button>
              )}
            </header>

            <SharedSkillsAdmin />

            {notice && <div className="admin-notice">{notice}</div>}
            {listError && <div className="auth-error admin-list-error">{listError}</div>}

            <div
              ref={layoutRef}
              className={`agents-files-layout skills-files-layout${dragging ? ' is-dragging' : ''}`}
              data-testid="skills-files-layout"
              style={{ '--skills-list-width': `${listWidth}px` }}
            >
              <section className="admin-panel agents-files-list-panel" aria-label={t('admin.skillsFileList')}>
                <div className="admin-panel-head">
                  <div>
                    <h2>{t('admin.skillsFileList')}</h2>
                    <p>{t('admin.skillsFileListHint')}</p>
                  </div>
                  <span className="admin-count">{visibleItems.length}</span>
                </div>
                <div className="skills-search-wrap">
                  <input
                    className="input"
                    type="search"
                    value={query}
                    data-testid="skills-search"
                    aria-label={t('admin.skillsFileSearch')}
                    placeholder={t('admin.skillsFileSearchPlaceholder')}
                    onChange={(event) => setQuery(event.target.value)}
                  />
                </div>
                {loading ? (
                  <div className="admin-state">{t('admin.skillsFilesLoading')}</div>
                ) : visibleItems.length === 0 ? (
                  <div className="admin-state">
                    {items.length === 0 ? t('admin.skillsFileEmpty') : t('admin.skillsFileNoMatch')}
                  </div>
                ) : (
                  <div className="skills-files-list">
                    {visibleItems.map((item) => {
                      const isOpen = Boolean(expanded[item.name] || (query && item.files.some((file) => (
                        file.file.toLowerCase().includes(query.trim().toLowerCase())
                      ))));
                      return (
                        <div key={item.name} className="skills-tree-item">
                          <button
                            type="button"
                            className={`agents-file-card skills-skill-card${item.name === selectedSkill ? ' is-open' : ''}`}
                            onClick={() => toggleSkill(item.name)}
                            aria-expanded={isOpen}
                          >
                            <span className={`skills-tree-chevron${isOpen ? ' is-open' : ''}`} aria-hidden="true">›</span>
                            <span className="agents-file-card-title">{item.name}</span>
                            <code>{t('admin.skillsFileCount', { count: item.files.length })}</code>
                            <SkillFileStatus bytes={item.bytes_total} />
                          </button>
                          {isOpen && (
                            <div className="skills-file-children">
                              {item.files.map((file) => {
                                const active = item.name === selectedSkill && file.file === selectedFile;
                                return (
                                  <button
                                    type="button"
                                    key={skillFileKey(item.name, file.file)}
                                    className={`agents-file-card skills-file-card${active ? ' is-active' : ''}`}
                                    onClick={() => selectFile(item.name, file.file)}
                                  >
                                    <code>{file.file}</code>
                                    <SkillFileStatus bytes={file.bytes} />
                                  </button>
                                );
                              })}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </section>

              <div
                className="skills-resize-handle"
                data-testid="skills-resize-handle"
                role="separator"
                aria-orientation="vertical"
                aria-label={t('admin.skillsFilesResize')}
                onMouseDown={onResizeStart}
              />

              <section className="admin-panel agents-files-editor-panel" aria-label={t('admin.editSkillsFile')}>
                {selected ? (
                  <>
                    <div className="agents-editor-head">
                      <div>
                        <p className="admin-kicker">{selectedSkill}/{selectedFile}</p>
                        <h2>{t('admin.editSkillsFile')}</h2>
                      </div>
                      <div className="agents-editor-meta">
                        <SkillFileStatus bytes={dirty ? draftBytes : selected.bytes} />
                        {dirty && <span className="agents-file-dirty">{t('admin.unsavedChanges')}</span>}
                      </div>
                    </div>
                    <div className="agents-editor-tabs" role="tablist" aria-label={t('admin.skillsFileViewMode')}>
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
                      <HighlightEditor
                        value={draft}
                        filename={selectedFile}
                        ariaLabel={`${selectedSkill}/${selectedFile}`}
                        onChange={setDraft}
                      />
                    ) : (
                      <div className="agents-file-preview markdown-body">
                        <ReactMarkdown remarkPlugins={[remarkGfm]}>{draft}</ReactMarkdown>
                      </div>
                    )}
                  </>
                ) : (
                  <div className="admin-editor-empty">
                    <h2>{t('admin.editSkillsFile')}</h2>
                    <p>{t('admin.skillsFileEditorEmptyHint')}</p>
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
