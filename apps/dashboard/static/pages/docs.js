/**
 * Docs page - recursive document browser and multi-format preview.
 */

let docsCurrentPath = '';

const DOCS_ROOT_PATH = '';
const DOCS_DEFAULT_EXPANDED_NAMES = new Set(['workspace', '.agim-workspaces', 'scripts']);
const DOCS_MARKDOWN_EXTENSIONS = new Set(['.md', '.markdown']);
const DOCS_TEXT_EXTENSIONS = new Set([
  '.txt', '.log', '.sh', '.py', '.js', '.ts', '.json', '.yaml', '.yml', '.html', '.css',
]);
const DOCS_LANGUAGE_BY_EXT = {
  '.sh': 'bash',
  '.py': 'python',
  '.js': 'javascript',
  '.ts': 'typescript',
  '.json': 'json',
  '.yaml': 'yaml',
  '.yml': 'yaml',
  '.html': 'xml',
  '.css': 'css',
};

const docsState = {
  initialized: false,
  currentPath: DOCS_ROOT_PATH,
  selectedPath: DOCS_ROOT_PATH,
  selectedType: 'dir',
  expandedPaths: new Set([DOCS_ROOT_PATH]),
  listCache: new Map(),
  listPromises: new Map(),
  fileCache: new Map(),
  filePromises: new Map(),
  entryByPath: new Map(),
};

async function loadDocs() {
  ensureDocsStyles();

  const treeEl = getDocTreeEl();
  const previewEl = getDocPreviewEl();
  if (!treeEl || !previewEl) return;

  if (docsState.initialized && docsState.listCache.has(DOCS_ROOT_PATH)) {
    renderDocBrowser();
    return;
  }

  docsState.initialized = true;
  treeEl.innerHTML = '<div class="loading"><span class="spinner"></span>加载目录...</div>';
  previewEl.innerHTML = '<div class="doc-preview-empty">加载目录...</div>';

  try {
    const rootData = await ensureDirectoryLoaded(DOCS_ROOT_PATH);
    docsState.currentPath = DOCS_ROOT_PATH;
    docsState.selectedPath = DOCS_ROOT_PATH;
    docsState.selectedType = 'dir';
    docsState.expandedPaths.add(DOCS_ROOT_PATH);
    renderDocBrowser();

    const defaultDirs = rootData.entries.filter((entry) =>
      entry.type === 'dir' && DOCS_DEFAULT_EXPANDED_NAMES.has(entry.name)
    );
    await Promise.all(defaultDirs.map(async (entry) => {
      docsState.expandedPaths.add(entry.path);
      try {
        await ensureDirectoryLoaded(entry.path);
      } catch (error) {
        console.warn('Failed to preload docs directory:', entry.path, error);
      }
    }));
    renderDocBrowser();
  } catch (error) {
    treeEl.innerHTML = `<p style="color:var(--danger);padding:12px;font-size:13px">加载失败: ${escapeHtml(error.message)}</p>`;
    previewEl.innerHTML = `<div class="doc-preview-empty">加载失败: ${escapeHtml(error.message)}</div>`;
  }
}

async function loadDocTree(subPath) {
  await selectDirectory(subPath || DOCS_ROOT_PATH, { expandOnly: true });
}

async function loadDocContent(filePath, fileEntry) {
  const path = normalizePath(filePath);
  const entry = normalizeEntry(fileEntry || docsState.entryByPath.get(path) || { path, name: basename(path), type: 'file' }, dirname(path));

  docsState.selectedPath = path;
  docsState.selectedType = 'file';
  docsState.currentPath = dirname(path);
  docsCurrentPath = docsState.currentPath;
  renderDocTree();

  if (!isPreviewSupported(entry)) {
    renderUnsupportedFile(entry);
    return;
  }

  renderFileLoading(entry);

  try {
    const file = await ensureFileLoaded(path, entry);
    renderFilePreview(file);
    renderDocTree();
  } catch (error) {
    renderFileError(entry, error);
  }
}

async function selectDirectory(path, options) {
  const opts = options || {};
  const normalizedPath = normalizePath(path);
  const isExpanded = docsState.expandedPaths.has(normalizedPath);

  docsState.currentPath = normalizedPath;
  docsState.selectedPath = normalizedPath;
  docsState.selectedType = 'dir';
  docsCurrentPath = normalizedPath;

  if (opts.toggle && normalizedPath !== DOCS_ROOT_PATH && isExpanded) {
    docsState.expandedPaths.delete(normalizedPath);
  } else {
    docsState.expandedPaths.add(normalizedPath);
  }

  renderDocBrowser();

  try {
    await ensureDirectoryLoaded(normalizedPath);
    renderDocBrowser();
  } catch (error) {
    renderDirectoryError(normalizedPath, error);
    renderDocTree();
  }
}

function renderDocBrowser() {
  renderDocTree();
  if (docsState.selectedType === 'file') {
    const cachedFile = docsState.fileCache.get(docsState.selectedPath);
    if (cachedFile) renderFilePreview(cachedFile);
    return;
  }
  renderDirectoryPanel(docsState.currentPath);
}

function renderDocTree() {
  const treeEl = getDocTreeEl();
  if (!treeEl) return;

  const fragment = document.createDocumentFragment();
  const rootEntry = { name: 'root', path: DOCS_ROOT_PATH, type: 'dir' };
  fragment.appendChild(createTreeRow(rootEntry, 0));

  if (docsState.expandedPaths.has(DOCS_ROOT_PATH)) {
    appendTreeChildren(fragment, DOCS_ROOT_PATH, 1);
  }

  treeEl.replaceChildren(fragment);
}

function appendTreeChildren(parent, path, depth) {
  const normalizedPath = normalizePath(path);
  const directoryData = docsState.listCache.get(normalizedPath);
  const loading = docsState.listPromises.has(normalizedPath);

  if (loading && !directoryData) {
    parent.appendChild(createTreeStatusRow('加载中...', depth));
    return;
  }

  if (!directoryData) return;

  const entries = sortEntries(directoryData.entries);
  if (!entries.length && depth > 0) {
    parent.appendChild(createTreeStatusRow('目录为空', depth));
    return;
  }

  entries.forEach((entry) => {
    parent.appendChild(createTreeRow(entry, depth));
    if (entry.type === 'dir' && docsState.expandedPaths.has(entry.path)) {
      appendTreeChildren(parent, entry.path, depth + 1);
    }
  });
}

function createTreeRow(entry, depth) {
  const isDir = entry.type === 'dir';
  const row = document.createElement('button');
  row.type = 'button';
  row.className = `doc-tree-item doc-tree-row ${isDir ? 'dir' : 'file'}`;
  row.dataset.path = entry.path;
  row.style.paddingLeft = `${8 + depth * 14}px`;
  row.classList.toggle('active', docsState.selectedType === entry.type && docsState.selectedPath === entry.path);

  const arrow = document.createElement('span');
  arrow.className = 'doc-tree-arrow';
  arrow.textContent = isDir ? (docsState.expandedPaths.has(entry.path) ? '▼' : '▶') : '';
  row.appendChild(arrow);

  const icon = document.createElement('span');
  icon.className = 'doc-tree-icon';
  icon.textContent = isDir ? '📁' : '📄';
  row.appendChild(icon);

  const name = document.createElement('span');
  name.className = 'doc-tree-name';
  name.title = entry.name;
  name.textContent = entry.name;
  row.appendChild(name);

  if (!isDir && entry.size != null) {
    const meta = document.createElement('span');
    meta.className = 'doc-tree-meta';
    meta.textContent = formatSize(entry.size);
    row.appendChild(meta);
  }

  row.addEventListener('click', () => {
    if (isDir) {
      selectDirectory(entry.path, { toggle: true });
    } else {
      loadDocContent(entry.path, entry);
    }
  });

  return row;
}

function createTreeStatusRow(text, depth) {
  const row = document.createElement('div');
  row.className = 'doc-tree-status';
  row.style.paddingLeft = `${30 + depth * 14}px`;
  row.textContent = text;
  return row;
}

function renderDirectoryPanel(path) {
  const normalizedPath = normalizePath(path);
  const directoryData = docsState.listCache.get(normalizedPath);

  if (!directoryData) {
    renderPreviewShell(buildBreadcrumbs(null, normalizedPath), '目录', createLoadingNode('加载目录...'));
    return;
  }

  const body = document.createElement('div');
  const entries = sortEntries(directoryData.entries);

  if (!entries.length) {
    const empty = document.createElement('div');
    empty.className = 'doc-preview-empty doc-empty-inline';
    empty.textContent = '目录为空';
    body.appendChild(empty);
  } else {
    const list = document.createElement('div');
    list.className = 'doc-file-list';
    entries.forEach((entry) => list.appendChild(createFileListRow(entry)));
    body.appendChild(list);
  }

  const dirCount = entries.filter((entry) => entry.type === 'dir').length;
  const fileCount = entries.filter((entry) => entry.type === 'file').length;
  renderPreviewShell(
    buildBreadcrumbs(directoryData, normalizedPath),
    `${dirCount} 个目录 · ${fileCount} 个文件`,
    body
  );
}

function createFileListRow(entry) {
  const row = document.createElement('button');
  row.type = 'button';
  row.className = `doc-list-row ${entry.type === 'dir' ? 'dir' : 'file'}`;

  const main = document.createElement('span');
  main.className = 'doc-list-main';

  const icon = document.createElement('span');
  icon.className = 'doc-list-icon';
  icon.textContent = entry.type === 'dir' ? '📁' : '📄';
  main.appendChild(icon);

  const name = document.createElement('span');
  name.className = 'doc-list-name';
  name.title = entry.name;
  name.textContent = entry.name;
  main.appendChild(name);

  const size = document.createElement('span');
  size.className = 'doc-list-size';
  size.textContent = entry.type === 'file' && entry.size != null ? formatSize(entry.size) : '—';

  const modified = document.createElement('span');
  modified.className = 'doc-list-modified';
  modified.textContent = formatModified(entry.modified);

  row.append(main, size, modified);
  row.addEventListener('click', () => {
    if (entry.type === 'dir') {
      selectDirectory(entry.path, { expandOnly: true });
    } else {
      loadDocContent(entry.path, entry);
    }
  });

  return row;
}

function renderFileLoading(entry) {
  renderPreviewShell(buildFileBreadcrumbs(null, entry), '文件', createLoadingNode('加载文件...'));
}

function renderFilePreview(file) {
  const body = document.createElement('div');
  const ext = getExtension(file.name || file.path);
  const content = file.content == null ? '' : String(file.content);

  if (DOCS_MARKDOWN_EXTENSIONS.has(ext)) {
    const markdown = document.createElement('div');
    markdown.className = 'md-preview doc-md-preview';
    markdown.innerHTML = renderMarkdown(content);
    body.appendChild(markdown);
    renderPreviewShell(buildFileBreadcrumbs(file, file), buildFileMeta(file), body);
    enhanceMarkdownTables();
    highlightMarkdownCodeBlocks();
    return;
  }

  if (ext === '.csv') {
    body.innerHTML = renderCsv(content);
    renderPreviewShell(buildFileBreadcrumbs(file, file), buildFileMeta(file), body);
    return;
  }

  if (DOCS_TEXT_EXTENSIONS.has(ext)) {
    body.innerHTML = renderTextWithLineNumbers(content, ext);
    renderPreviewShell(buildFileBreadcrumbs(file, file), buildFileMeta(file), body);
    return;
  }

  renderUnsupportedFile(file);
}

function renderUnsupportedFile(entry) {
  const file = normalizeFileData(entry || {}, entry ? entry.path : '', entry || {});
  const body = document.createElement('div');
  body.className = 'doc-unsupported';
  body.innerHTML = `
    <div class="doc-unsupported-icon">📄</div>
    <h4>暂不支持预览</h4>
    <dl>
      <dt>名称</dt><dd>${escapeHtml(file.name || basename(file.path) || '未知文件')}</dd>
      <dt>大小</dt><dd>${file.size != null ? escapeHtml(formatSize(file.size)) : '—'}</dd>
      <dt>类型</dt><dd>${escapeHtml(describeFileType(file))}</dd>
    </dl>
  `;
  renderPreviewShell(buildFileBreadcrumbs(file, file), buildFileMeta(file), body);
}

function renderFileError(entry, error) {
  const body = document.createElement('div');
  body.className = 'doc-error-box';
  body.textContent = `读取失败: ${error.message}`;
  renderPreviewShell(buildFileBreadcrumbs(null, entry), '文件', body);
}

function renderDirectoryError(path, error) {
  const body = document.createElement('div');
  body.className = 'doc-error-box';
  body.textContent = `加载失败: ${error.message}`;
  renderPreviewShell(buildBreadcrumbs(null, path), '目录', body);
}

function renderPreviewShell(crumbs, metaText, bodyNode) {
  const previewEl = getDocPreviewEl();
  if (!previewEl) return;

  const header = document.createElement('div');
  header.className = 'doc-preview-header';

  const breadcrumb = document.createElement('nav');
  breadcrumb.className = 'doc-breadcrumb';
  breadcrumb.setAttribute('aria-label', '当前路径');
  crumbs.forEach((crumb, index) => {
    if (index > 0) {
      const separator = document.createElement('span');
      separator.className = 'doc-breadcrumb-separator';
      separator.textContent = '>';
      breadcrumb.appendChild(separator);
    }

    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = crumb.name;
    button.title = crumb.path || 'root';
    button.className = 'doc-breadcrumb-item';
    button.addEventListener('click', () => {
      if (crumb.type === 'file') {
        loadDocContent(crumb.path);
      } else {
        selectDirectory(crumb.path || DOCS_ROOT_PATH, { expandOnly: true });
      }
    });
    breadcrumb.appendChild(button);
  });

  const meta = document.createElement('div');
  meta.className = 'doc-preview-meta';
  meta.textContent = metaText || '';

  header.append(breadcrumb, meta);

  const body = document.createElement('div');
  body.className = 'doc-browser-main';
  body.appendChild(bodyNode);

  previewEl.replaceChildren(header, body);
}

function createLoadingNode(text) {
  const loading = document.createElement('div');
  loading.className = 'loading doc-loading';
  loading.innerHTML = `<span class="spinner"></span>${escapeHtml(text)}`;
  return loading;
}

async function ensureDirectoryLoaded(path) {
  const normalizedPath = normalizePath(path);
  if (docsState.listCache.has(normalizedPath)) return docsState.listCache.get(normalizedPath);
  if (docsState.listPromises.has(normalizedPath)) return docsState.listPromises.get(normalizedPath);

  const promise = fetchDocList(normalizedPath).finally(() => {
    docsState.listPromises.delete(normalizedPath);
  });
  docsState.listPromises.set(normalizedPath, promise);
  return promise;
}

async function fetchDocList(path) {
  const resp = await fetch(`/api/docs/list?path=${encodeURIComponent(path)}`);
  const data = await readJsonResponse(resp);
  if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);

  const directoryData = normalizeListData(data, path);
  docsState.listCache.set(directoryData.path, directoryData);
  return directoryData;
}

async function ensureFileLoaded(path, entry) {
  const normalizedPath = normalizePath(path);
  if (docsState.fileCache.has(normalizedPath)) return docsState.fileCache.get(normalizedPath);
  if (docsState.filePromises.has(normalizedPath)) return docsState.filePromises.get(normalizedPath);

  const promise = fetchDocFile(normalizedPath, entry).finally(() => {
    docsState.filePromises.delete(normalizedPath);
  });
  docsState.filePromises.set(normalizedPath, promise);
  return promise;
}

async function fetchDocFile(path, entry) {
  const resp = await fetch(`/api/docs/read?path=${encodeURIComponent(path)}`);
  const data = await readJsonResponse(resp);
  if (!resp.ok) throw new Error(data.error || `HTTP ${resp.status}`);

  const file = normalizeFileData(data, path, entry);
  docsState.fileCache.set(file.path, file);
  docsState.entryByPath.set(file.path, file);
  return file;
}

async function readJsonResponse(resp) {
  const text = await resp.text();
  if (!text) return {};
  try {
    return JSON.parse(text);
  } catch (error) {
    return { error: text || error.message };
  }
}

function normalizeListData(data, requestedPath) {
  const path = normalizePath(data.path === '/' ? requestedPath : (data.path || requestedPath));
  const rawEntries = Array.isArray(data.files)
    ? data.files
    : (Array.isArray(data.items) ? data.items : []);
  const entries = rawEntries
    .map((item) => normalizeEntry(item, path))
    .filter((entry) => entry.name);

  return {
    path,
    entries,
    count: Number.isFinite(Number(data.count)) ? Number(data.count) : entries.length,
    breadcrumb: data.breadcrumb || data.breadcrumbs || null,
  };
}

function normalizeEntry(item, parentPath) {
  const raw = item || {};
  const rawType = String(raw.type || '').toLowerCase();
  const type = rawType === 'dir' || rawType === 'directory' || raw.is_dir ? 'dir' : 'file';
  const rawPath = raw.path || raw.relpath || raw.relative_path || joinPath(parentPath, raw.name || '');
  const path = normalizePath(rawPath);
  const name = raw.name || basename(path);
  const entry = {
    ...raw,
    type,
    path,
    name,
    size: raw.size ?? raw.bytes ?? raw.length ?? null,
    modified: raw.modified ?? raw.mtime ?? raw.updated_at ?? raw.updatedAt ?? null,
    mime: raw.mime ?? raw.mime_type ?? raw.content_type ?? raw.file_type ?? null,
  };
  docsState.entryByPath.set(path, entry);
  return entry;
}

function normalizeFileData(data, path, entry) {
  const raw = data || {};
  const baseEntry = entry || {};
  const normalizedPath = normalizePath(raw.path || baseEntry.path || path);
  const content = raw.content ?? raw.text ?? raw.body ?? '';
  const file = {
    ...baseEntry,
    ...raw,
    type: 'file',
    path: normalizedPath,
    name: raw.name || baseEntry.name || basename(normalizedPath),
    content,
    size: baseEntry.size ?? raw.size ?? raw.bytes ?? String(content).length,
    modified: baseEntry.modified ?? raw.modified ?? raw.mtime ?? raw.updated_at ?? raw.updatedAt ?? null,
    mime: raw.mime ?? raw.mime_type ?? raw.content_type ?? baseEntry.mime ?? null,
    breadcrumb: raw.breadcrumb || raw.breadcrumbs || baseEntry.breadcrumb || null,
  };
  return file;
}

function sortEntries(entries) {
  return [...(entries || [])].sort((a, b) => {
    if (a.type !== b.type) return a.type === 'dir' ? -1 : 1;
    return String(a.name || '').localeCompare(String(b.name || ''), 'zh-CN', { numeric: true, sensitivity: 'base' });
  });
}

function buildBreadcrumbs(directoryData, fallbackPath) {
  const raw = directoryData ? directoryData.breadcrumb : null;
  return normalizeBreadcrumbs(raw, fallbackPath, null);
}

function buildFileBreadcrumbs(fileData, fileEntry) {
  const file = fileData || fileEntry || {};
  const raw = file.breadcrumb || file.breadcrumbs || null;
  return normalizeBreadcrumbs(raw, dirname(file.path || ''), file);
}

function normalizeBreadcrumbs(raw, fallbackPath, tailFile) {
  let crumbs = [];

  if (Array.isArray(raw) && raw.length) {
    let current = '';
    crumbs = raw.map((item, index) => {
      if (typeof item === 'string') {
        const name = item || 'root';
        if (index === 0 && (name === 'root' || name === '/')) {
          return { name: 'root', path: DOCS_ROOT_PATH, type: 'dir' };
        }
        current = joinPath(current, name);
        return { name, path: current, type: 'dir' };
      }
      const name = item.name || item.label || item.title || basename(item.path || '') || 'root';
      const type = item.type === 'file' ? 'file' : 'dir';
      const itemPath = item.path == null ? joinPath(current, name) : normalizePath(item.path);
      current = type === 'file' ? dirname(itemPath) : itemPath;
      return { name, path: itemPath, type };
    });
  } else {
    crumbs = [{ name: 'root', path: DOCS_ROOT_PATH, type: 'dir' }];
    const parts = splitPath(fallbackPath);
    let current = '';
    parts.forEach((part) => {
      current = joinPath(current, part);
      crumbs.push({ name: part, path: current, type: 'dir' });
    });
  }

  if (!crumbs.length || crumbs[0].path !== DOCS_ROOT_PATH) {
    crumbs.unshift({ name: 'root', path: DOCS_ROOT_PATH, type: 'dir' });
  } else if (!crumbs[0].name || crumbs[0].name === '/') {
    crumbs[0].name = 'root';
  }

  if (tailFile && tailFile.path) {
    const filePath = normalizePath(tailFile.path);
    const last = crumbs[crumbs.length - 1];
    if (!last || normalizePath(last.path) !== filePath) {
      crumbs.push({ name: tailFile.name || basename(filePath), path: filePath, type: 'file' });
    } else {
      last.type = 'file';
    }
  }

  return crumbs.map((crumb) => ({
    name: crumb.name || (crumb.path ? basename(crumb.path) : 'root'),
    path: normalizePath(crumb.path),
    type: crumb.type === 'file' ? 'file' : 'dir',
  }));
}

function isPreviewSupported(entry) {
  const ext = getExtension(entry.name || entry.path);
  return DOCS_MARKDOWN_EXTENSIONS.has(ext) || DOCS_TEXT_EXTENSIONS.has(ext) || ext === '.csv';
}

function renderTextWithLineNumbers(content, ext) {
  const language = DOCS_LANGUAGE_BY_EXT[ext] || '';
  const lines = String(content).replace(/\r\n?/g, '\n').split('\n');
  const html = lines.map((line, index) => {
    const lineHtml = line ? highlightCodeLine(line, language) : '&nbsp;';
    return `<span class="doc-code-line"><span class="doc-line-no">${index + 1}</span><span class="doc-line-code">${lineHtml}</span></span>`;
  }).join('');
  const languageClass = language ? ` language-${language}` : '';
  return `<pre class="doc-code-pre"><code class="hljs${languageClass}">${html}</code></pre>`;
}

function highlightCodeLine(line, language) {
  if (window.hljs && language && window.hljs.getLanguage && window.hljs.getLanguage(language)) {
    try {
      return window.hljs.highlight(line, { language, ignoreIllegals: true }).value;
    } catch (error) {
      console.warn('highlight.js failed:', error);
    }
  }
  return escapeHtml(line);
}

function highlightMarkdownCodeBlocks() {
  if (!window.hljs || !window.hljs.highlightElement) return;
  document.querySelectorAll('#doc-preview .doc-md-preview pre code').forEach((code) => {
    try {
      window.hljs.highlightElement(code);
    } catch (error) {
      console.warn('highlight.js failed:', error);
    }
  });
}

function renderCsv(content) {
  const rows = parseCsv(content);
  if (!rows.length) return '<div class="doc-preview-empty doc-empty-inline">CSV 为空</div>';

  const header = rows[0];
  const bodyRows = rows.slice(1);
  const thead = `<thead><tr>${header.map((cell) => `<th>${escapeHtml(cell)}</th>`).join('')}</tr></thead>`;
  const tbody = `<tbody>${bodyRows.map((row) =>
    `<tr>${header.map((_, index) => `<td>${escapeHtml(row[index] || '')}</td>`).join('')}</tr>`
  ).join('')}</tbody>`;
  return `<div class="doc-csv-wrap"><table class="doc-csv-table">${thead}${tbody}</table></div>`;
}

function parseCsv(content) {
  const rows = [];
  let row = [];
  let cell = '';
  let inQuotes = false;
  const text = String(content || '').replace(/\r\n?/g, '\n');

  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    const next = text[i + 1];
    if (ch === '"') {
      if (inQuotes && next === '"') {
        cell += '"';
        i++;
      } else {
        inQuotes = !inQuotes;
      }
    } else if (ch === ',' && !inQuotes) {
      row.push(cell);
      cell = '';
    } else if (ch === '\n' && !inQuotes) {
      row.push(cell);
      rows.push(row);
      row = [];
      cell = '';
    } else {
      cell += ch;
    }
  }

  row.push(cell);
  rows.push(row);
  return rows.filter((r) => r.length > 1 || r[0] !== '');
}

function enhanceMarkdownTables() {
  document.querySelectorAll('#doc-preview .doc-md-preview table').forEach((table) => {
    if (table.parentElement && table.parentElement.classList.contains('md-table-wrap')) return;
    const wrap = document.createElement('div');
    wrap.className = 'md-table-wrap';
    table.parentNode.insertBefore(wrap, table);
    wrap.appendChild(table);
  });
}

function buildFileMeta(file) {
  const parts = [];
  if (file.size != null) parts.push(formatSize(file.size));
  const modified = formatModified(file.modified);
  if (modified !== '—') parts.push(modified);
  parts.push(describeFileType(file));
  return parts.join(' · ');
}

function describeFileType(file) {
  if (file.mime) return file.mime;
  const ext = getExtension(file.name || file.path);
  if (DOCS_MARKDOWN_EXTENSIONS.has(ext)) return 'Markdown';
  if (ext === '.csv') return 'CSV';
  if (DOCS_TEXT_EXTENSIONS.has(ext)) return ext.slice(1).toUpperCase() || '文本';
  return ext ? ext.slice(1).toUpperCase() : '未知类型';
}

function formatModified(value) {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value);
  return date.toLocaleString('zh-CN', { hour12: false });
}

function getExtension(name) {
  const base = String(name || '').toLowerCase();
  const dot = base.lastIndexOf('.');
  return dot >= 0 ? base.slice(dot) : '';
}

function basename(path) {
  const parts = splitPath(path);
  return parts.length ? parts[parts.length - 1] : 'root';
}

function dirname(path) {
  const parts = splitPath(path);
  parts.pop();
  return parts.join('/');
}

function splitPath(path) {
  const normalized = normalizePath(path);
  return normalized ? normalized.split('/').filter(Boolean) : [];
}

function joinPath(parent, child) {
  const p = normalizePath(parent);
  const c = String(child || '').replace(/^\/+|\/+$/g, '');
  if (!p) return c;
  if (!c) return p;
  return `${p}/${c}`;
}

function normalizePath(path) {
  const raw = String(path || '').trim().replace(/\\/g, '/');
  if (!raw || raw === '/' || raw === '.') return DOCS_ROOT_PATH;
  return raw.replace(/^\/+|\/+$/g, '');
}

function getDocTreeEl() {
  return document.getElementById('doc-tree');
}

function getDocPreviewEl() {
  return document.getElementById('doc-preview');
}

function ensureDocsStyles() {
  if (document.getElementById('docs-browser-dynamic-style')) return;
  const style = document.createElement('style');
  style.id = 'docs-browser-dynamic-style';
  style.textContent = `
    .doc-preview { padding: 0; display: flex; flex-direction: column; min-width: 0; }
    .doc-preview-header {
      position: sticky; top: 0; z-index: 2; display: flex; align-items: center; justify-content: space-between;
      gap: 12px; padding: 12px 18px; border-bottom: 1px solid var(--border); background: var(--bg-card);
    }
    .doc-breadcrumb { display: flex; align-items: center; gap: 6px; min-width: 0; flex-wrap: wrap; }
    .doc-breadcrumb-item {
      border: 0; background: transparent; color: var(--text); cursor: pointer; font: inherit; font-size: 13px;
      padding: 3px 4px; border-radius: var(--radius-sm); max-width: 220px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }
    .doc-breadcrumb-item:hover { background: var(--bg-hover); color: var(--accent); }
    .doc-breadcrumb-separator { color: var(--text-muted); font-size: 12px; }
    .doc-preview-meta { color: var(--text-muted); font-size: 12px; white-space: nowrap; }
    .doc-browser-main { padding: 16px 20px 24px; min-width: 0; }
    .doc-tree-row { min-height: 30px; padding-right: 8px; }
    .doc-tree-arrow { width: 14px; flex: 0 0 14px; color: var(--text-muted); font-size: 11px; }
    .doc-tree-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .doc-tree-meta { margin-left: auto; flex: 0 0 auto; color: var(--text-muted); font-size: 10px; }
    .doc-tree-status { color: var(--text-muted); font-size: 12px; padding: 4px 8px; }
    .doc-file-list { border: 1px solid var(--border); border-radius: var(--radius-sm); overflow: hidden; }
    .doc-list-row {
      display: grid; grid-template-columns: minmax(0, 1fr) 110px 180px; align-items: center; gap: 12px;
      width: 100%; min-height: 38px; border: 0; border-bottom: 1px solid var(--border); background: transparent;
      color: var(--text); cursor: pointer; font: inherit; font-size: 13px; padding: 0 12px; text-align: left;
    }
    .doc-list-row:last-child { border-bottom: 0; }
    .doc-list-row:hover { background: var(--bg-hover); }
    .doc-list-main { display: flex; align-items: center; gap: 8px; min-width: 0; }
    .doc-list-icon { width: 20px; flex: 0 0 20px; }
    .doc-list-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .doc-list-size, .doc-list-modified { color: var(--text-muted); font-size: 12px; white-space: nowrap; }
    .doc-code-pre {
      margin: 0; overflow: auto; border: 1px solid var(--border); border-radius: var(--radius-sm);
      background: var(--bg-subtle, var(--bg-hover)); padding: 10px 0; line-height: 1.45; font-size: 12px;
    }
    .doc-code-line { display: grid; grid-template-columns: 4.5em minmax(0, 1fr); min-height: 1.45em; }
    .doc-line-no { color: var(--text-muted); text-align: right; user-select: none; padding: 0 10px 0 8px; border-right: 1px solid var(--border); }
    .doc-line-code { white-space: pre; padding: 0 12px; min-width: max-content; }
    .doc-csv-wrap { overflow: auto; border: 1px solid var(--border); border-radius: var(--radius-sm); }
    .doc-csv-table { border-collapse: collapse; width: 100%; min-width: 560px; font-size: 13px; }
    .doc-csv-table th, .doc-csv-table td { border-bottom: 1px solid var(--border); padding: 7px 10px; text-align: left; white-space: nowrap; }
    .doc-csv-table th { position: sticky; top: 0; background: var(--bg-card); font-weight: 600; }
    .doc-unsupported, .doc-error-box { border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 20px; background: var(--bg-subtle, var(--bg-hover)); }
    .doc-unsupported-icon { font-size: 28px; margin-bottom: 8px; }
    .doc-unsupported h4 { margin: 0 0 14px; font-size: 15px; }
    .doc-unsupported dl { display: grid; grid-template-columns: 72px minmax(0, 1fr); gap: 8px 12px; margin: 0; font-size: 13px; }
    .doc-unsupported dt { color: var(--text-muted); }
    .doc-unsupported dd { margin: 0; min-width: 0; overflow-wrap: anywhere; }
    .doc-error-box { color: var(--danger); }
    .doc-empty-inline { min-height: 160px; }
    .doc-loading { padding: 24px; }
    @media (max-width: 760px) {
      .doc-layout { grid-template-columns: 1fr; height: auto; }
      .doc-tree { max-height: 320px; }
      .doc-preview { min-height: 420px; }
      .doc-preview-header { align-items: flex-start; flex-direction: column; }
      .doc-list-row { grid-template-columns: minmax(0, 1fr); gap: 2px; padding: 8px 12px; }
      .doc-list-size, .doc-list-modified { padding-left: 28px; }
    }
  `;
  document.head.appendChild(style);
}

// Markdown renderer (security-hardened). Raw HTML is escaped before markdown rewrites.
const _SAFE_URL = /^(?:https?:|mailto:|\/|#|[^:]+$)/i;

function _safeUrl(raw) {
  const url = String(raw || '').trim();
  return _SAFE_URL.test(url) ? url : '';
}

function escapeHtml(str) {
  return String(str == null ? '' : str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function renderMarkdown(md) {
  if (!md) return '';
  const protectedBlocks = [];
  const protect = (html) => {
    const token = `@@DOCS_MD_BLOCK_${protectedBlocks.length}@@`;
    protectedBlocks.push(html);
    return token;
  };
  let html = escapeHtml(md);

  html = html.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_, lang, code) => {
    const className = lang ? ` class="language-${escapeHtml(lang)}"` : '';
    return protect(`<pre><code${className}>${code.trim()}</code></pre>`);
  });
  html = html.replace(/`([^`\n]+)`/g, (_, code) => protect(`<code>${code}</code>`));
  html = html.replace(/^###### (.+)$/gm, '<h6>$1</h6>');
  html = html.replace(/^##### (.+)$/gm, '<h5>$1</h5>');
  html = html.replace(/^#### (.+)$/gm, '<h4>$1</h4>');
  html = html.replace(/^### (.+)$/gm, '<h3>$1</h3>');
  html = html.replace(/^## (.+)$/gm, '<h2>$1</h2>');
  html = html.replace(/^# (.+)$/gm, '<h1>$1</h1>');
  html = html.replace(/\*\*\*(.+?)\*\*\*/g, '<strong><em>$1</em></strong>');
  html = html.replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  html = html.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
  html = html.replace(/!\[([^\]]*)\]\(([^)]+)\)/g, (m, alt, url) => {
    const safe = _safeUrl(url);
    if (!safe) return alt;
    return `<img src="${safe}" alt="${alt}" loading="lazy">`;
  });
  html = html.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (m, label, url) => {
    const safe = _safeUrl(url);
    if (!safe) return label;
    return `<a href="${safe}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  });
  html = html.replace(/^---$/gm, '<hr>');
  html = html.replace(/^\*\*\*$/gm, '<hr>');
  html = html.replace(/^&gt; (.+)$/gm, '<blockquote>$1</blockquote>');
  html = html.replace(/<\/blockquote>\n<blockquote>/g, '\n');
  html = renderMarkdownTables(html);
  html = html.replace(/^(\s*)[-*] (.+)$/gm, '<li>$2</li>');
  html = html.replace(/((?:<li>.*<\/li>\n?)+)/g, '<ul>$1</ul>');
  html = html.replace(/^\d+\. (.+)$/gm, '<li>$1</li>');
  html = html.replace(/^(?!<[a-z/!])(.+)$/gm, '<p>$1</p>');
  html = html.replace(/<p>\s*<\/p>/g, '');
  protectedBlocks.forEach((block, index) => {
    html = html.replace(`@@DOCS_MD_BLOCK_${index}@@`, block);
  });

  return html;
}

function renderMarkdownTables(html) {
  const lines = html.split('\n');
  const out = [];
  const isPipe = (line) => /^\|.*\|\s*$/.test(line);
  const isSep = (line) => {
    const cells = line.replace(/^\|/, '').replace(/\|\s*$/, '').split('|');
    return cells.length > 0 && cells.every((cell) => /^\s*:?-{3,}:?\s*$/.test(cell));
  };
  const splitRow = (line) =>
    line.replace(/^\|/, '').replace(/\|\s*$/, '').split('|').map((cell) => cell.trim());

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (!isPipe(line.trim())) {
      out.push(line);
      continue;
    }

    const block = [];
    while (i < lines.length && isPipe(lines[i].trim())) {
      block.push(lines[i].trim());
      i++;
    }
    i--;

    let headRow = null;
    let bodyStart = 0;
    if (block.length >= 2 && isSep(block[1])) {
      headRow = block[0];
      bodyStart = 2;
    }

    let table = '<table>';
    if (headRow) {
      table += '<thead><tr>' + splitRow(headRow).map((cell) => `<th>${cell}</th>`).join('') + '</tr></thead>';
    }
    table += '<tbody>';
    for (let j = bodyStart; j < block.length; j++) {
      if (isSep(block[j])) continue;
      table += '<tr>' + splitRow(block[j]).map((cell) => `<td>${cell}</td>`).join('') + '</tr>';
    }
    table += '</tbody></table>';
    out.push(table);
  }

  return out.join('\n');
}

function formatSize(bytes) {
  const value = Number(bytes);
  if (!Number.isFinite(value) || value <= 0) return '0 B';
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  if (value < 1024 * 1024 * 1024) return `${(value / (1024 * 1024)).toFixed(1)} MB`;
  return `${(value / (1024 * 1024 * 1024)).toFixed(1)} GB`;
}

window.renderMarkdown = renderMarkdown;
