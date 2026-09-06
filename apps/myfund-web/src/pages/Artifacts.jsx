import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import AppShell from '../components/AppShell.jsx';
import AutomationFeedback from '../components/AutomationFeedback.jsx';
import RunConfirmCard from '../components/RunConfirmCard.jsx';
import RunProposalCard from '../components/RunProposalCard.jsx';
import { RunFixSchedulerButton, RunWarningBadge, RunWarningText } from '../components/RunWarningMark.jsx';
import { artifactsApi, automationsApi } from '../api/client.js';
import {
  artifactOutputName,
  fixScriptErrorMessage,
  fixScriptSuccessToast,
  hasRunWarning,
  isWaitingProposal,
  isWaitingUser,
  normalizeRunPending,
  normalizeRunProposal,
  runTaskId,
  stripAskUserBlock,
  stripProposalBlock,
} from '../lib/automationUtils.js';
import {
  ANALYSIS_KIND,
  ART_MOBILE_MQ,
  ART_TREE_DEFAULT,
  AUTOMATION_KIND,
  ancestorDirPaths,
  artifactCrumbs,
  artifactKindOf,
  collapsedAfterViewportChange,
  emptyArtifactsMessageKey,
  filterTreeByKind,
  findTreeNode,
  friendlyArtifactErrorKey,
  resolveArtifactPath,
  treeNodeChrome,
  treeNodePaddingLeft,
  treeWidthFromDrag,
  initialCollapsed,
  pairedArtifactPath,
  readArtifactsPathQuery,
  readKindTabPref,
  selectKindTab,
  shouldPersistCollapsed,
  shouldShowResizeHandle,
  stripPathQuery,
  treeWidthPx,
  writeCollapsedPref,
} from '../lib/artifactsLayout.js';
import { useTranslation } from '../lib/i18n.js';
import '../styles/artifacts.css';
import '../styles/automations.css';

function readArtifactsRunIdQuery(search) {
  const raw = String(search || '');
  const q = new URLSearchParams(raw.startsWith('?') ? raw.slice(1) : raw);
  const n = Number(q.get('run_id'));
  return Number.isInteger(n) && n > 0 ? n : null;
}

function stripRunIdQuery(search) {
  const raw = String(search || '');
  const q = new URLSearchParams(raw.startsWith('?') ? raw.slice(1) : raw);
  q.delete('run_id');
  const next = q.toString();
  return next ? `?${next}` : '';
}

const CODE_EXTS = new Set(['txt', 'json', 'csv', 'js', 'ts', 'py', 'css']);
const MD_EXTS = new Set(['md', 'markdown']);
const HTML_EXTS = new Set(['html', 'htm']);
const IMG_EXTS = new Set(['png', 'jpg', 'jpeg', 'webp']);

function extOf(name = '') {
  const i = name.lastIndexOf('.');
  return i >= 0 ? name.slice(i + 1).toLowerCase() : '';
}

function fmtMtime(ts) {
  if (ts == null || ts === '') return '';
  const n = Number(ts);
  const d = new Date(n < 1e12 ? n * 1000 : n);
  if (Number.isNaN(d.getTime())) return '';
  const pad = (x) => String(x).padStart(2, '0');
  return `${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function fmtSize(n) {
  const x = Number(n);
  if (!Number.isFinite(x) || x < 0) return '';
  if (x < 1024) return `${x} B`;
  if (x < 1024 * 1024) return `${(x / 1024).toFixed(1)} KB`;
  return `${(x / (1024 * 1024)).toFixed(1)} MB`;
}

function FileGlyph({ ext, dir }) {
  if (dir) {
    return (
      <svg className="art-glyph" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4">
        <path d="M2.5 4.5h4L8 6h5.5v6.5h-11V4.5z" strokeLinejoin="round" />
      </svg>
    );
  }
  const label = (ext || '·').slice(0, 3).toUpperCase();
  return <span className={`art-ext art-ext-${ext || 'bin'}`}>{label}</span>;
}

function ArtifactFileDownload({ path, label }) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const download = async () => {
    if (!path || busy) return;
    setBusy(true);
    setError('');
    try {
      const blob = await artifactsApi.fetchBlob(path);
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = objectUrl;
      anchor.download = String(path).split('/').pop() || 'artifact';
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
    } catch (err) {
      setError(t(friendlyArtifactErrorKey(err)));
    } finally {
      setBusy(false);
    }
  };

  return (
    <span className="art-download-wrap">
      <button type="button" className="art-download-btn" onClick={download} disabled={busy}>
        {busy ? t('common.loading') : label}
      </button>
      {error ? <span className="art-download-error">{error}</span> : null}
    </span>
  );
}

function HtmlPreview({ file }) {
  const { t } = useTranslation();
  const [src, setSrc] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;
    let objectUrl = '';
    const controller = new AbortController();
    setLoading(true);
    setError('');
    setSrc('');
    artifactsApi.fetchBlob(file.path, { signal: controller.signal })
      .then((blob) => {
        objectUrl = URL.createObjectURL(blob);
        if (cancelled) {
          URL.revokeObjectURL(objectUrl);
          return;
        }
        setSrc(objectUrl);
      })
      .catch((err) => {
        if (!cancelled) setError(t(friendlyArtifactErrorKey(err)));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [file.path, t]);

  if (loading) return <div className="art-preview-empty">{t('artifacts.loading')}</div>;
  if (error) return <div className="art-preview-empty art-preview-error">{error}</div>;
  return (
    <iframe
      className="art-preview-html"
      sandbox="allow-same-origin"
      src={src}
      title={file.name}
      onLoad={(e) => {
        try {
          const doc = e.currentTarget.contentDocument;
          if (!doc) return;
          const text = String(doc.body?.innerText || '').trim();
          if (text.startsWith('{') && /"detail"\s*:/.test(text)) {
            setError(t(friendlyArtifactErrorKey({ message: text })));
            setSrc('');
            return;
          }
          if (doc.body) {
            const h = Math.min(Math.max(doc.body.scrollHeight, 420), 5200);
            e.currentTarget.style.height = `${h}px`;
          }
        } catch {
          /* cross-origin 兜底：保持 CSS min-height */
        }
      }}
    />
  );
}

function ArtifactImage({ file, onImageError }) {
  const { t } = useTranslation();
  const [src, setSrc] = useState('');

  useEffect(() => {
    let cancelled = false;
    let objectUrl = '';
    const controller = new AbortController();
    setSrc('');
    artifactsApi.fetchBlob(file.path, { signal: controller.signal })
      .then((blob) => {
        objectUrl = URL.createObjectURL(blob);
        if (cancelled) {
          URL.revokeObjectURL(objectUrl);
          return;
        }
        setSrc(objectUrl);
      })
      .catch((error) => {
        if (!cancelled) onImageError?.(t(friendlyArtifactErrorKey(error)));
      });
    return () => {
      cancelled = true;
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [file.path, onImageError, t]);

  if (!src) return <div className="art-preview-empty">{t('artifacts.loading')}</div>;
  return (
    <div className="art-preview-img-wrap">
      <img
        className="art-preview-img"
        src={src}
        alt={file.name}
        onError={() => onImageError?.(t('artifacts.loadFailed'))}
      />
    </div>
  );
}

function TreeNode({ node, depth, selected, expanded, onPick, onToggle }) {
  const isDir = node.type === 'dir';
  const open = expanded.has(node.path);
  const ext = extOf(node.name);
  const chrome = treeNodeChrome(node);
  return (
    <div>
      <button
        type="button"
        className={`art-node${chrome.leaf ? ' is-leaf' : ''}${selected === node.path ? ' is-on' : ''}`}
        style={{ paddingLeft: treeNodePaddingLeft(depth) }}
        onClick={() => {
          if (isDir) onToggle(node.path);
          onPick(node);
        }}
      >
        {chrome.expandable ? (
          <span className={`art-chevron${open ? ' open' : ''}`}>›</span>
        ) : null}
        <FileGlyph ext={ext} dir={isDir} />
        <span className="art-node-main">
          <span className="art-node-name">{node.name}</span>
          {node.mtime != null && (
            <span className="art-node-mtime">{fmtMtime(node.mtime)}</span>
          )}
        </span>
      </button>
      {isDir && open && (node.children || []).map((child) => (
        <TreeNode
          key={child.path}
          node={child}
          depth={depth + 1}
          selected={selected}
          expanded={expanded}
          onPick={onPick}
          onToggle={onToggle}
        />
      ))}
    </div>
  );
}

function PreviewBody({ file, read, onImageError }) {
  const { t } = useTranslation();
  const ext = (read?.ext || extOf(file?.name || '')).toLowerCase();
  if (read?.isBinary || IMG_EXTS.has(ext)) {
    return <ArtifactImage file={file} onImageError={onImageError} />;
  }
  if (MD_EXTS.has(ext)) {
    return (
      <div className="art-preview-md markdown-body">
        <ReactMarkdown remarkPlugins={[remarkGfm]}>
          {stripAskUserBlock(stripProposalBlock(read.content || ''))}
        </ReactMarkdown>
      </div>
    );
  }
  if (HTML_EXTS.has(ext)) {
    return <HtmlPreview file={file} />;
  }
  if (CODE_EXTS.has(ext)) {
    return <pre className="art-code">{read.content || ''}</pre>;
  }
  return <div className="art-preview-empty">{t('artifacts.unsupported')}</div>;
}

function useMobileArtifacts() {
  const [mobile, setMobile] = useState(() => (
    typeof window !== 'undefined' && window.matchMedia(ART_MOBILE_MQ).matches
  ));
  useEffect(() => {
    const mql = window.matchMedia(ART_MOBILE_MQ);
    const onChange = () => setMobile(mql.matches);
    mql.addEventListener('change', onChange);
    return () => mql.removeEventListener('change', onChange);
  }, []);
  return mobile;
}

export default function Artifacts() {
  const { t } = useTranslation();
  const location = useLocation();
  const navigate = useNavigate();
  const pendingPathRef = useRef(readArtifactsPathQuery(location.search));
  const [tree, setTree] = useState({ root: 'artifacts', children: [] });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [kindTab, setKindTab] = useState(() => readKindTabPref(
    typeof window !== 'undefined' ? window.localStorage : undefined,
  ));
  const [selected, setSelected] = useState(null);
  const [read, setRead] = useState(null);
  const [reading, setReading] = useState(false);
  const [expanded, setExpanded] = useState(() => new Set());
  const mobile = useMobileArtifacts();
  const [collapsed, setCollapsed] = useState(() => initialCollapsed({
    isMobile: typeof window !== 'undefined' && window.matchMedia(ART_MOBILE_MQ).matches,
    storage: typeof window !== 'undefined' ? window.localStorage : undefined,
  }));
  const [treeWidth, setTreeWidth] = useState(ART_TREE_DEFAULT);
  const draggingRef = useRef(false);
  const dragStartRef = useRef({ x: 0, w: ART_TREE_DEFAULT });
  const [confirmRun, setConfirmRun] = useState(null);
  const [toast, setToast] = useState('');
  const [fixingRunId, setFixingRunId] = useState(null);
  const [warningExpanded, setWarningExpanded] = useState(false);

  const runIdQuery = useMemo(
    () => readArtifactsRunIdQuery(location.search),
    [location.search],
  );

  const showToast = useCallback((text) => {
    setToast(text);
    window.setTimeout(() => setToast(''), 2800);
  }, []);

  const fixScheduler = useCallback(async (run) => {
    const taskId = runTaskId(run);
    if (taskId == null) {
      showToast(t('automations.fixScriptNoTask'));
      return;
    }
    setFixingRunId(run.id);
    try {
      const data = await automationsApi.fixScript(taskId);
      if (data?.fixed) {
        showToast(fixScriptSuccessToast(data, t));
      } else {
        showToast(fixScriptErrorMessage(data, t));
      }
    } catch (err) {
      showToast(fixScriptErrorMessage(err, t));
    } finally {
      setFixingRunId(null);
    }
  }, [showToast, t]);

  useEffect(() => {
    setCollapsed(collapsedAfterViewportChange({
      isMobile: mobile,
      storage: window.localStorage,
    }));
  }, [mobile]);

  const setCollapsedAndMaybePersist = useCallback((next) => {
    setCollapsed(next);
    if (shouldPersistCollapsed({ isMobile: mobile })) {
      writeCollapsedPref(window.localStorage, next);
    }
  }, [mobile]);

  const loadTree = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const data = await artifactsApi.tree();
      const next = data && Array.isArray(data.children) ? data : { root: 'artifacts', children: [] };
      setTree(next);
      setExpanded((prev) => {
        if (prev.size > 0) return prev;
        return new Set(
          (next.children || []).filter((n) => n.type === 'dir').map((n) => n.path),
        );
      });
    } catch (err) {
      setError(t(friendlyArtifactErrorKey(err, { fallback: 'artifacts.treeLoadFailed' })));
      setTree({ root: 'artifacts', children: [] });
    } finally {
      setLoading(false);
    }
  }, [t]);

  const pick = useCallback(async (node, { keepRunId = false } = {}) => {
    if (!keepRunId && readArtifactsRunIdQuery(location.search) != null) {
      const nextSearch = stripRunIdQuery(location.search);
      if (location.search !== nextSearch) {
        navigate({ pathname: location.pathname, search: nextSearch }, { replace: true });
      }
    }
    setSelected(node);
    setRead(null);
    setConfirmRun(null);
    if (!node || node.type === 'dir') return;
    setReading(true);
    setError('');
    try {
      const data = await artifactsApi.read(node.path);
      setRead(data);
    } catch (err) {
      setError(t(friendlyArtifactErrorKey(err, { fallback: 'artifacts.readFailed' })));
      setRead(null);
    } finally {
      setReading(false);
    }
  }, [location.pathname, location.search, navigate, t]);

  useEffect(() => {
    loadTree();
  }, [loadTree]);

  useEffect(() => {
    const path = pendingPathRef.current;
    if (!path || loading) return;
    const node = resolveArtifactPath(tree.children, path);
    if (node) {
      const nextTab = selectKindTab({
        tab: artifactKindOf(node),
        selected: node,
        persist: true,
        storage: window.localStorage,
      });
      setKindTab(nextTab.tab);
      setExpanded((prev) => {
        const next = new Set(prev);
        ancestorDirPaths(node.path).forEach((p) => next.add(p));
        if (node.type === 'dir') next.add(node.path);
        return next;
      });
      pick(node, { keepRunId: true });
    } else {
      setError((prev) => prev || t('artifacts.notFound', { path }));
    }
    pendingPathRef.current = '';
    const nextSearch = stripPathQuery(location.search);
    if (location.search !== nextSearch) {
      navigate({ pathname: location.pathname, search: nextSearch }, { replace: true });
    }
  }, [loading, tree, pick, navigate, location.pathname, location.search, t]);

  useEffect(() => {
    if (!selected || selected.type !== 'file') {
      setConfirmRun(null);
      return undefined;
    }
    const outputName = selected.name || artifactOutputName(selected.path);
    if (runIdQuery == null && !outputName) {
      setConfirmRun(null);
      return undefined;
    }
    let cancelled = false;
    const query = runIdQuery != null
      ? { run_id: runIdQuery }
      : { output_name: outputName };
    (async () => {
      try {
        const data = await automationsApi.lookupRun(query);
        const run = data?.run ?? null;
        if (!cancelled) setConfirmRun(run);
      } catch {
        if (!cancelled) setConfirmRun(null);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [selected, runIdQuery]);

  useEffect(() => {
    setWarningExpanded(false);
  }, [confirmRun?.id]);

  useEffect(() => () => {
    document.body.classList.remove('art-is-resizing');
  }, []);

  const toggle = useCallback((path) => {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });
  }, []);

  const crumbs = useMemo(() => artifactCrumbs(selected?.path), [selected]);

  const goCrumb = (path) => {
    if (!path) {
      setSelected(null);
      setRead(null);
      return;
    }
    const node = resolveArtifactPath(tree.children, path);
    if (node) {
      const nextTab = selectKindTab({
        tab: artifactKindOf(node),
        selected: node,
        persist: true,
        storage: window.localStorage,
      });
      setKindTab(nextTab.tab);
      pick(node);
    }
  };

  const switchKindTab = (tab) => {
    const next = selectKindTab({
      tab,
      selected,
      persist: true,
      storage: window.localStorage,
    });
    setKindTab(next.tab);
    if (!next.selected) {
      setSelected(null);
      setRead(null);
      setError('');
    }
  };

  const stopResize = useCallback((el, pointerId) => {
    draggingRef.current = false;
    document.body.classList.remove('art-is-resizing');
    if (el && pointerId != null && el.hasPointerCapture?.(pointerId)) {
      el.releasePointerCapture(pointerId);
    }
  }, []);

  const onResizePointerDown = (e) => {
    if (!shouldShowResizeHandle({ collapsed, isMobile: mobile })) return;
    if (e.pointerType === 'touch') return;
    e.preventDefault();
    draggingRef.current = true;
    dragStartRef.current = { x: e.clientX, w: treeWidth };
    e.currentTarget.setPointerCapture(e.pointerId);
    document.body.classList.add('art-is-resizing');
  };

  const onResizePointerMove = (e) => {
    if (!draggingRef.current) return;
    setTreeWidth(treeWidthFromDrag({
      startWidth: dragStartRef.current.w,
      startX: dragStartRef.current.x,
      clientX: e.clientX,
    }));
  };

  const onResizePointerUp = (e) => {
    stopResize(e.currentTarget, e.pointerId);
  };

  const children = useMemo(
    () => filterTreeByKind(tree.children || [], kindTab),
    [tree.children, kindTab],
  );
  const empty = !loading && children.length === 0;
  const fileSelected = selected && selected.type === 'file';
  const pairPath = fileSelected ? pairedArtifactPath(selected.path) : '';
  const pairNode = pairPath ? findTreeNode(tree.children, pairPath) : null;
  const downloadItems = fileSelected
    ? [
      {
        path: selected.path,
        label: HTML_EXTS.has(extOf(selected.name))
          ? t('chat.downloadHtml')
          : MD_EXTS.has(extOf(selected.name))
            ? t('chat.downloadMarkdown')
            : t('artifacts.download'),
      },
      ...(pairNode
        ? [{
          path: pairNode.path,
          label: HTML_EXTS.has(extOf(pairNode.name))
            ? t('chat.downloadHtml')
            : t('chat.downloadMarkdown'),
        }]
        : []),
    ]
    : [];
  const confirmPending = normalizeRunPending(confirmRun);
  const runProposal = normalizeRunProposal(confirmRun);
  const proposalStatus = String(confirmRun?.proposal_status || '').toLowerCase();
  const showConfirmCard = isWaitingUser(confirmRun) && confirmPending != null;
  const showProposalCard = isWaitingProposal(confirmRun) && runProposal != null;
  const showProposalDone = proposalStatus === 'applied' || proposalStatus === 'ignored';
  const showConfirmDone = String(confirmRun?.status || '').toLowerCase() === 'confirmed'
    && !showProposalDone;
  const showHandle = shouldShowResizeHandle({ collapsed, isMobile: mobile });
  const showTree = !mobile || !collapsed;
  const showTreeList = !collapsed || mobile;
  const asideWidth = treeWidthPx({ collapsed, isMobile: mobile, width: treeWidth });

  return (
    <AppShell>
      <div className="art-page page-wrap">
        <div className="art-header">
          <div className="art-header-lead">
            {mobile && collapsed && (
              <button
                type="button"
                className="art-icon-btn"
                aria-label={t('common.openDirectory')}
                onClick={() => setCollapsedAndMaybePersist(false)}
              >
                <FileGlyph dir />
              </button>
            )}
            <div>
              <h1 className="page-title">{t('artifacts.title')}</h1>
              {crumbs.length > 0 ? (
                <nav className="art-crumb" aria-label={t('artifacts.path')}>
                  {crumbs.map((c, i) => (
                    <span key={`${c.path}-${i}`}>
                      {i > 0 && <span className="art-crumb-sep">/</span>}
                      <button type="button" onClick={() => goCrumb(c.path)}>
                        {c.label}
                      </button>
                    </span>
                  ))}
                </nav>
              ) : null}
            </div>
          </div>
          <button type="button" className="art-refresh" onClick={loadTree} disabled={loading}>
            {t('artifacts.refresh')}
          </button>
        </div>

        {error && <div className="art-error">{error}</div>}

        <div
          className={[
            'art-body',
            mobile ? 'is-mobile' : '',
            collapsed ? 'is-collapsed' : '',
            mobile && !collapsed ? 'is-drawer-open' : '',
          ].filter(Boolean).join(' ')}
        >
          {mobile && !collapsed && (
            <button
              type="button"
              className="art-mask"
              aria-label={t('common.closeDirectory')}
              onClick={() => setCollapsedAndMaybePersist(true)}
            />
          )}

          {showTree && (
            <aside
              className={`art-tree${collapsed && !mobile ? ' is-rail' : ''}`}
              style={asideWidth != null ? { width: asideWidth } : undefined}
            >
              <div className="art-tree-bar">
                {collapsed && !mobile && (
                  <button
                    type="button"
                    className="art-icon-btn"
                    aria-label={t('common.expandDirectory')}
                    onClick={() => setCollapsedAndMaybePersist(false)}
                  >
                    <FileGlyph dir />
                  </button>
                )}
                <button
                  type="button"
                  className="art-icon-btn"
                  aria-label={collapsed ? t('common.expandDirectory') : t('common.collapseDirectory')}
                  onClick={() => setCollapsedAndMaybePersist(!collapsed)}
                >
                  {collapsed ? '»' : '«'}
                </button>
              </div>
              {showTreeList && (
                <div className="art-kind-tabs" role="tablist" aria-label={t('artifacts.kindTabs')}>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={kindTab === ANALYSIS_KIND}
                    className={`art-kind-tab${kindTab === ANALYSIS_KIND ? ' is-on' : ''}`}
                    onClick={() => switchKindTab(ANALYSIS_KIND)}
                  >
                    {t('artifacts.tabAnalysis')}
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={kindTab === AUTOMATION_KIND}
                    className={`art-kind-tab${kindTab === AUTOMATION_KIND ? ' is-on' : ''}`}
                    onClick={() => switchKindTab(AUTOMATION_KIND)}
                  >
                    {t('artifacts.tabAutomation')}
                  </button>
                </div>
              )}
              {showTreeList && (
                <div className="art-tree-list">
                  {loading && (
                    <div className="art-skel">
                      <i /><i /><i /><i /><i />
                    </div>
                  )}
                  {!loading && empty && (
                    <div className="art-tree-empty">{t(emptyArtifactsMessageKey(kindTab))}</div>
                  )}
                  {!loading && !empty && children.map((node) => (
                    <TreeNode
                      key={node.path}
                      node={node}
                      depth={0}
                      selected={selected?.path}
                      expanded={expanded}
                      onPick={pick}
                      onToggle={toggle}
                    />
                  ))}
                </div>
              )}
            </aside>
          )}

          {showHandle && (
            <div
              className="art-resize"
              role="separator"
              aria-orientation="vertical"
              aria-label={t('artifacts.directoryWidth')}
              aria-valuemin={200}
              aria-valuemax={420}
              aria-valuenow={treeWidth}
              onPointerDown={onResizePointerDown}
              onPointerMove={onResizePointerMove}
              onPointerUp={onResizePointerUp}
              onPointerCancel={onResizePointerUp}
              onLostPointerCapture={onResizePointerUp}
            />
          )}

          <section className="art-preview">
            {!fileSelected && (
              <div className="art-preview-empty">{t('artifacts.selectFile')}</div>
            )}
            {fileSelected && (
              <>
                <div className="art-preview-head">
                  <div>
                    <div className="art-preview-title">{selected.name}</div>
                    <div className="art-preview-meta">
                      {fmtMtime(selected.mtime)}
                      {selected.size != null ? ` · ${fmtSize(selected.size)}` : ''}
                    </div>
                  </div>
                  {downloadItems.length > 0 && (
                    <div className="art-preview-actions">
                      {downloadItems.map((item) => (
                        <ArtifactFileDownload key={item.path} path={item.path} label={item.label} />
                      ))}
                    </div>
                  )}
                </div>
                <div className="art-preview-scroll">
                  {showConfirmCard && (
                    <RunConfirmCard
                      run={confirmRun}
                      pending={confirmPending}
                      onConfirmed={({ toast: text, answer }) => {
                        showToast(text);
                        setConfirmRun((prev) => (prev ? {
                          ...prev,
                          status: 'confirmed',
                          confirm_answer: answer,
                          pending: null,
                        } : prev));
                      }}
                    />
                  )}
                  {showProposalCard && (
                    <RunProposalCard
                      run={confirmRun}
                      proposal={runProposal}
                      onResolved={({ toast: text, proposalStatus: nextStatus }) => {
                        showToast(text);
                        setConfirmRun((prev) => (prev ? {
                          ...prev,
                          status: 'confirmed',
                          proposal_status: nextStatus,
                        } : prev));
                      }}
                    />
                  )}
                  {showConfirmDone && (
                    <div className="art-confirm-done">
                      {t('artifacts.confirm', { answer: confirmRun.confirm_answer || '—' })}
                    </div>
                  )}
                  {showProposalDone && (
                    <div className="art-confirm-done art-proposal-done">
                      {proposalStatus === 'ignored' ? t('chat.ignored') : t('chat.applied')}
                    </div>
                  )}
                  {hasRunWarning(confirmRun) && (
                    <div className="art-confirm-done auto-run-warning-card">
                      <div className="auto-run-status-wrap">
                        <RunWarningBadge run={confirmRun} />
                      </div>
                      <RunWarningText
                        run={confirmRun}
                        expanded={warningExpanded}
                        onToggle={() => setWarningExpanded((v) => !v)}
                      />
                      <div className="auto-run-ops">
                        <RunFixSchedulerButton
                          run={confirmRun}
                          fixing={fixingRunId === confirmRun.id}
                          onFix={fixScheduler}
                        />
                      </div>
                    </div>
                  )}
                  <div className="art-preview-body">
                    {HTML_EXTS.has(extOf(selected.name)) ? (
                      <HtmlPreview file={selected} />
                    ) : reading ? (
                      <div className="art-preview-empty">{t('artifacts.loading')}</div>
                    ) : read ? (
                      <PreviewBody
                        file={selected}
                        read={read}
                        onImageError={(msg) => setError(msg)}
                      />
                    ) : error ? (
                      <div className="art-preview-empty art-preview-error">{error}</div>
                    ) : null}
                  </div>
                  {confirmRun?.task_id != null && confirmRun?.id != null && (
                    <AutomationFeedback
                      api={automationsApi}
                      taskId={confirmRun.task_id}
                      runId={confirmRun.id}
                    />
                  )}
                </div>
              </>
            )}
          </section>
        </div>
        {toast && <div className="auto-toast">{toast}</div>}
      </div>
    </AppShell>
  );
}
