/** 产物页左树布局：宽度夹取 + 收起状态机 + 移动端默认收起。 */

export const ART_TREE_MIN = 200;
export const ART_TREE_MAX = 420;
export const ART_TREE_DEFAULT = 300;
export const ART_TREE_RAIL = 44;
export const ART_COLLAPSED_KEY = 'myfund.artifacts.collapsed';
export const ART_KIND_TAB_KEY = 'myfund.artifacts.kindTab';
export const ART_MOBILE_MQ = '(max-width: 767px)';
export const ANALYSIS_KIND = 'analysis';
export const AUTOMATION_KIND = 'automation';
export const ANALYSIS_DIR = 'analyses';
export const ART_KIND_TABS = [ANALYSIS_KIND, AUTOMATION_KIND];

export function clampTreeWidth(width) {
  const n = Number(width);
  if (!Number.isFinite(n)) return ART_TREE_DEFAULT;
  return Math.min(ART_TREE_MAX, Math.max(ART_TREE_MIN, Math.round(n)));
}

/** pointermove：以 pointerdown 时的宽度 + Δx 计算，再夹到 200–420。 */
export function treeWidthFromDrag({ startWidth, startX, clientX }) {
  return clampTreeWidth(Number(startWidth) + (Number(clientX) - Number(startX)));
}

export function readCollapsedPref(storage) {
  try {
    const v = storage?.getItem?.(ART_COLLAPSED_KEY);
    if (v === '1' || v === 'true') return true;
    if (v === '0' || v === 'false') return false;
  } catch {
    /* private mode / disabled storage */
  }
  return false;
}

export function writeCollapsedPref(storage, collapsed) {
  try {
    storage?.setItem?.(ART_COLLAPSED_KEY, collapsed ? '1' : '0');
  } catch {
    /* ignore quota / private mode */
  }
}

/** 初始态：视口 < 768 强制收起，桌面读 localStorage（移动端不覆盖）。 */
export function initialCollapsed({ isMobile, storage }) {
  if (isMobile) return true;
  return readCollapsedPref(storage);
}

/** matchMedia 切换后：进入移动端默认收起；回到桌面恢复保存值。 */
export function collapsedAfterViewportChange({ isMobile, storage }) {
  if (isMobile) return true;
  return readCollapsedPref(storage);
}

export function shouldPersistCollapsed({ isMobile }) {
  return !isMobile;
}

export function shouldShowResizeHandle({ collapsed, isMobile }) {
  return !collapsed && !isMobile;
}

export function treeWidthPx({ collapsed, isMobile, width }) {
  if (isMobile) return undefined;
  if (collapsed) return ART_TREE_RAIL;
  return clampTreeWidth(width);
}

/** 从 location.search 读 ?path=（产物定位）。 */
export function readArtifactsPathQuery(search) {
  const raw = String(search || '');
  const q = new URLSearchParams(raw.startsWith('?') ? raw.slice(1) : raw);
  return String(q.get('path') || '').trim();
}

/** 去掉 path 参数，保留其余 query。 */
export function stripPathQuery(search) {
  const raw = String(search || '');
  const q = new URLSearchParams(raw.startsWith('?') ? raw.slice(1) : raw);
  q.delete('path');
  const next = q.toString();
  return next ? `?${next}` : '';
}

/**
 * 产物页标题下的面包屑：不含根「产物」项。
 * 首页（无选中路径）返回空数组，调用方应整段不渲染，避免与大标题重复。
 */
export function artifactCrumbs(selectedPath) {
  const parts = String(selectedPath || '').replace(/\\/g, '/').split('/').filter(Boolean);
  const items = [];
  let acc = '';
  for (const part of parts) {
    acc = acc ? `${acc}/${part}` : part;
    items.push({ label: part, path: acc });
  }
  return items;
}

/** 文件路径的祖先目录，用于展开树。`a/b/c.md` → `['a', 'a/b']` */
export function ancestorDirPaths(filePath) {
  const parts = String(filePath || '').split('/').filter(Boolean);
  const out = [];
  for (let i = 1; i < parts.length; i += 1) {
    out.push(parts.slice(0, i).join('/'));
  }
  return out;
}

export function normalizeKindTab(value) {
  return value === AUTOMATION_KIND ? AUTOMATION_KIND : ANALYSIS_KIND;
}

export function readKindTabPref(storage) {
  try {
    const value = storage?.getItem?.(ART_KIND_TAB_KEY);
    if (value === ANALYSIS_KIND || value === AUTOMATION_KIND) return value;
  } catch {
    /* private mode / disabled storage */
  }
  return ANALYSIS_KIND;
}

export function writeKindTabPref(storage, tab) {
  try {
    storage?.setItem?.(ART_KIND_TAB_KEY, normalizeKindTab(tab));
  } catch {
    /* ignore quota / private mode */
  }
}

/** 优先用后端 kind；缺省时按 analyses/ 目录回退。 */
export function artifactKindOf(node) {
  const kind = String(node?.kind || '').toLowerCase();
  if (kind === ANALYSIS_KIND || kind === AUTOMATION_KIND) return kind;
  const top = String(node?.path || '').replace(/\\/g, '/').split('/').filter(Boolean)[0] || '';
  return top === ANALYSIS_DIR ? ANALYSIS_KIND : AUTOMATION_KIND;
}

export function findTreeNode(nodes, path) {
  for (const node of nodes || []) {
    if (node.path === path) return node;
    const hit = findTreeNode(node.children, path);
    if (hit) return hit;
  }
  return null;
}

function normalizeArtifactPath(path) {
  return String(path || '').replace(/\\/g, '/').replace(/^\/+|\/+$/g, '');
}

function isAnalysesRootDir(node) {
  return node?.type === 'dir' && normalizeArtifactPath(node.path) === ANALYSIS_DIR;
}

/**
 * 定位产物节点。精确匹配优先；无目录前缀时再试 analyses/<file>。
 * 选中项 path 仍是后端契约（analyses/<file>），仅兼容展示层平铺后的短链。
 */
export function resolveArtifactPath(nodes, path) {
  const raw = normalizeArtifactPath(path);
  if (!raw) return null;
  const exact = findTreeNode(nodes, raw);
  if (exact) return exact;
  if (!raw.includes('/')) return findTreeNode(nodes, `${ANALYSIS_DIR}/${raw}`);
  return null;
}

function collectKindNodes(nodes, want, flattenAnalysesRoot) {
  const out = [];
  for (const node of nodes || []) {
    if (!node) continue;
    const nodeKind = artifactKindOf(node);
    if (nodeKind === want) {
      const next = { ...node };
      if (Array.isArray(node.children)) {
        next.children = collectKindNodes(node.children, want, false);
      }
      if (flattenAnalysesRoot && isAnalysesRootDir(node)) {
        out.push(...(next.children || []));
        continue;
      }
      out.push(next);
      continue;
    }
    if (node.type === 'dir' && Array.isArray(node.children)) {
      const children = collectKindNodes(node.children, want, flattenAnalysesRoot);
      if (!children.length) continue;
      if (flattenAnalysesRoot && isAnalysesRootDir(node)) {
        out.push(...children);
      } else {
        out.push({ ...node, children });
      }
    }
  }
  return out;
}

/**
 * 按 kind 过滤同一棵 tree。
 * analysis：递归保留 kind=analysis；根级 analyses 单目录展开为 children 平铺
 * （更深子目录仍保留目录行）。automation：根级文件平铺，目录行不变。
 */
export function filterTreeByKind(nodes, kind) {
  const want = normalizeKindTab(kind);
  return collectKindNodes(nodes, want, want === ANALYSIS_KIND);
}

/** 文件/空目录不占 expander 列；仅有子节点的目录显示箭头。 */
export function treeNodeChrome(node) {
  const isDir = node?.type === 'dir';
  const expandable = isDir && Array.isArray(node?.children) && node.children.length > 0;
  return {
    expandable,
    leaf: !expandable,
    expanderClass: expandable ? 'art-chevron' : '',
  };
}

export function treeNodePaddingLeft(depth = 0) {
  const n = Number(depth);
  const d = Number.isFinite(n) && n > 0 ? Math.floor(n) : 0;
  return 8 + d * 12;
}

/** 切换 tab：跨 kind 的选中项清空，同 kind 保留。 */
export function selectKindTab({ tab, selected, persist = false, storage } = {}) {
  const next = normalizeKindTab(tab);
  if (persist) writeKindTabPref(storage, next);
  const keep = selected && artifactKindOf(selected) === next ? selected : null;
  return { tab: next, selected: keep };
}

export function kindTabForNode(node) {
  return node ? artifactKindOf(node) : ANALYSIS_KIND;
}

export function emptyArtifactsMessageKey(kind) {
  return normalizeKindTab(kind) === AUTOMATION_KIND
    ? 'artifacts.emptyAutomation'
    : 'artifacts.emptyAnalysis';
}

export function pairedArtifactPath(path) {
  const raw = String(path || '');
  const index = raw.lastIndexOf('.');
  if (index < 0) return '';
  const ext = raw.slice(index + 1).toLowerCase();
  const stem = raw.slice(0, index);
  if (ext === 'md' || ext === 'markdown') return `${stem}.html`;
  if (ext === 'html' || ext === 'htm') return `${stem}.md`;
  return '';
}

export const ARTIFACT_HTML_EXTS = new Set(['html', 'htm']);
export const ARTIFACT_MD_EXTS = new Set(['md', 'markdown']);
export const ARTIFACT_PREVIEW_HTML = 'html';
export const ARTIFACT_PREVIEW_MARKDOWN = 'markdown';
export const ARTIFACT_PREVIEW_SOURCE = 'source';
export const HTML_PREVIEW_MIN_HEIGHT = 420;
export const HTML_PREVIEW_MAX_HEIGHT = 5200;
export const HTML_PREVIEW_MODAL_MIN_HEIGHT = 280;
export const HTML_PREVIEW_MODAL_MAX_HEIGHT = 420;

/** 取路径最后一段的小写扩展名（`dir/a.HTML` → `html`）。 */
export function artifactExtOf(path = '') {
  const name = String(path).split('/').pop() || '';
  const index = name.lastIndexOf('.');
  return index >= 0 ? name.slice(index + 1).toLowerCase() : '';
}

export function isHtmlArtifact(path) {
  return ARTIFACT_HTML_EXTS.has(artifactExtOf(path));
}

export function isMarkdownArtifact(path) {
  return ARTIFACT_MD_EXTS.has(artifactExtOf(path));
}

/** 运行详情 / 产物预览分支：md → markdown，html/htm → html，其余 → source。 */
export function selectArtifactPreviewKind(path) {
  if (isMarkdownArtifact(path)) return ARTIFACT_PREVIEW_MARKDOWN;
  if (isHtmlArtifact(path)) return ARTIFACT_PREVIEW_HTML;
  return ARTIFACT_PREVIEW_SOURCE;
}

/** iframe 高度：夹到 [min, max]，非法高度回落 min。 */
export function clampHtmlPreviewHeight(
  scrollHeight,
  minHeight = HTML_PREVIEW_MIN_HEIGHT,
  maxHeight = HTML_PREVIEW_MAX_HEIGHT,
) {
  const lo = Number(minHeight);
  const hi = Number(maxHeight);
  const min = Number.isFinite(lo) ? lo : HTML_PREVIEW_MIN_HEIGHT;
  const max = Number.isFinite(hi) ? Math.max(hi, min) : Math.max(HTML_PREVIEW_MAX_HEIGHT, min);
  const h = Number(scrollHeight);
  if (!Number.isFinite(h)) return min;
  return Math.min(Math.max(h, min), max);
}

export function looksLikeRawJsonError(text) {
  const value = String(text || '').trim();
  if (!value) return false;
  if (!((value.startsWith('{') && value.endsWith('}')) || (value.startsWith('[') && value.endsWith(']')))) {
    return false;
  }
  try {
    const parsed = JSON.parse(value);
    return Boolean(parsed && typeof parsed === 'object' && ('detail' in parsed || 'error' in parsed || 'message' in parsed));
  } catch {
    return /"detail"\s*:/.test(value);
  }
}

export function artifactErrorStatus(err) {
  const status = Number(err?.status);
  if (Number.isFinite(status) && status > 0) return status;
  const message = String(err?.message || err || '');
  const http = /HTTP\s+(\d{3})/i.exec(message);
  if (http) return Number(http[1]);
  return 0;
}

/** 401 → 鉴权过期；404/JSON 原文/其它失败 → 加载失败（不回传后端 JSON）。 */
export function friendlyArtifactErrorKey(err, options = {}) {
  const fallback = options.fallback || 'artifacts.loadFailed';
  const status = artifactErrorStatus(err);
  const message = String(err?.message || err || '');
  if (
    status === 401
    || /not authenticated|unauthorized|鉴权过期|登录已过期/i.test(message)
  ) {
    return 'artifacts.authExpired';
  }
  if (looksLikeRawJsonError(message)) return fallback;
  return fallback;
}
