import { useEffect, useMemo, useState } from 'react';
import { automationsApi } from '../api/client.js';
import { highlightCode, langFromPath } from '../lib/highlight.js';
import { useTranslation } from '../lib/i18n.js';

function formatSize(n) {
  const size = Number(n) || 0;
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

export function buildFileTree(files) {
  const root = { name: '', path: '', dirs: {}, files: [] };
  for (const item of files || []) {
    const parts = String(item.path || '').split('/').filter(Boolean);
    if (!parts.length) continue;
    let node = root;
    for (let i = 0; i < parts.length - 1; i += 1) {
      const name = parts[i];
      const path = node.path ? `${node.path}/${name}` : name;
      if (!node.dirs[name]) node.dirs[name] = { name, path, dirs: {}, files: [] };
      node = node.dirs[name];
    }
    node.files.push({
      ...item,
      name: parts[parts.length - 1],
    });
  }
  return root;
}

function sortNames(a, b) {
  return a.localeCompare(b, 'zh-CN');
}

function TreeBranch({ node, selected, collapsed, onToggle, onSelect }) {
  const dirNames = Object.keys(node.dirs).sort(sortNames);
  const files = [...node.files].sort((a, b) => sortNames(a.name, b.name));
  return (
    <ul className="sched-tree-list">
      {dirNames.map((name) => {
        const child = node.dirs[name];
        const open = !collapsed.has(child.path);
        return (
          <li key={`d:${child.path}`}>
            <button
              type="button"
              className="sched-tree-node is-dir"
              onClick={() => onToggle(child.path)}
              aria-expanded={open}
            >
              <span className="sched-tree-caret">{open ? '▾' : '▸'}</span>
              <span className="sched-tree-name">{child.name}</span>
            </button>
            {open && (
              <TreeBranch
                node={child}
                selected={selected}
                collapsed={collapsed}
                onToggle={onToggle}
                onSelect={onSelect}
              />
            )}
          </li>
        );
      })}
      {files.map((file) => (
        <li key={`f:${file.path}`}>
          <button
            type="button"
            className={`sched-tree-node is-file${selected === file.path ? ' is-on' : ''}`}
            onClick={() => onSelect(file)}
          >
            <span className="sched-tree-caret sched-tree-caret-file" />
            <span className="sched-tree-name">{file.name}</span>
            <span className="sched-tree-size">{formatSize(file.size)}</span>
          </button>
        </li>
      ))}
    </ul>
  );
}

export default function TaskSchedulerModal({ open, task, onClose }) {
  const { t } = useTranslation();
  const taskId = task?.id;
  const taskName = task?.name || '';
  const [treeLoading, setTreeLoading] = useState(false);
  const [fileLoading, setFileLoading] = useState(false);
  const [treeError, setTreeError] = useState('');
  const [fileError, setFileError] = useState('');
  const [exists, setExists] = useState(true);
  const [files, setFiles] = useState([]);
  const [selected, setSelected] = useState('');
  const [content, setContent] = useState('');
  const [copied, setCopied] = useState(false);
  const [collapsed, setCollapsed] = useState(() => new Set());

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => {
      if (e.key === 'Escape') onClose?.();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  useEffect(() => {
    if (!open || taskId == null) {
      setTreeLoading(false);
      setFileLoading(false);
      setTreeError('');
      setFileError('');
      setExists(true);
      setFiles([]);
      setSelected('');
      setContent('');
      setCopied(false);
      setCollapsed(new Set());
      return undefined;
    }

    let cancelled = false;
    setTreeLoading(true);
    setTreeError('');
    setFileError('');
    setFiles([]);
    setSelected('');
    setContent('');
    setCollapsed(new Set());

    automationsApi
      .packageTree(taskId)
      .then((data) => {
        if (cancelled) return;
        setExists(Boolean(data?.exists));
        setFiles(Array.isArray(data?.files) ? data.files : []);
      })
      .catch((err) => {
        if (cancelled) return;
        setExists(true);
        setTreeError(err?.message || t('scheduler.directoryLoadFailed'));
      })
      .finally(() => {
        if (!cancelled) setTreeLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [open, taskId]);

  const tree = useMemo(() => buildFileTree(files), [files]);
  const highlighted = useMemo(
    () => highlightCode(content, langFromPath(selected)),
    [content, selected],
  );
  const lines = useMemo(() => String(content || '').split('\n'), [content]);

  const openFile = async (file) => {
    setSelected(file.path);
    setFileLoading(true);
    setFileError('');
    setCopied(false);
    try {
      const data = await automationsApi.packageFile(taskId, file.path);
      setContent(data?.content ?? '');
    } catch (err) {
      setContent('');
      setFileError(err?.message || t('scheduler.fileReadFailed'));
    } finally {
      setFileLoading(false);
    }
  };

  const toggleDir = (path) => {
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  };

  const copyPath = async () => {
    if (!selected) return;
    try {
      await navigator.clipboard.writeText(selected);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      setCopied(false);
    }
  };

  if (!open || !task) return null;

  const emptyPackage = !treeLoading && !treeError && !exists;

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-card sched-modal" onClick={(e) => e.stopPropagation()}>
        <button type="button" className="wl-close-circle" onClick={onClose} aria-label={t('common.close')}>
          ×
        </button>
        <div className="modal-header sched-modal-head">
          <h2 className="modal-title">{t('scheduler.title')} · {taskName}</h2>
        </div>

        {emptyPackage ? (
          <div className="sched-empty">
            <p>{t('scheduler.noPackage')}</p>
            <button type="button" className="btn-secondary" onClick={onClose}>
              {t('common.close')}
            </button>
          </div>
        ) : (
          <div className="sched-split">
            <aside className="sched-tree-pane">
              {treeLoading && <div className="sched-muted">{t('scheduler.directoryLoading')}</div>}
              {treeError && <div className="auth-error">{treeError}</div>}
              {!treeLoading && !treeError && (
                <TreeBranch
                  node={tree}
                  selected={selected}
                  collapsed={collapsed}
                  onToggle={toggleDir}
                  onSelect={openFile}
                />
              )}
            </aside>
            <section className="sched-preview-pane">
              <div className="sched-preview-bar">
                <span className="sched-preview-path">{selected || t('scheduler.selectFilePreview')}</span>
                {selected && (
                  <button type="button" className="btn-ghost sched-copy" onClick={copyPath}>
                    {copied ? t('chat.copied') : t('scheduler.copyPath')}
                  </button>
                )}
              </div>
              {fileLoading && <div className="sched-muted sched-preview-msg">{t('scheduler.fileLoading')}</div>}
              {!fileLoading && fileError && <div className="auth-error sched-preview-msg">{fileError}</div>}
              {!fileLoading && !fileError && selected && (
                <div className="sched-code" role="region" aria-label={t('scheduler.readOnlyPreview')}>
                  <div className="sched-gutter" aria-hidden="true">
                    {lines.map((_, idx) => (
                      <div key={idx} className="sched-ln">
                        {idx + 1}
                      </div>
                    ))}
                  </div>
                  <pre className="sched-pre">
                    <code dangerouslySetInnerHTML={{ __html: highlighted }} />
                  </pre>
                </div>
              )}
              {!fileLoading && !fileError && !selected && (
                <div className="sched-muted sched-preview-msg">{t('scheduler.selectFile')}</div>
              )}
            </section>
          </div>
        )}
      </div>
    </div>
  );
}
