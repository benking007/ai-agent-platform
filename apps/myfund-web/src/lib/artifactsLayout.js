/** 产物页左树布局：宽度夹取 + 收起状态机 + 移动端默认收起。 */

export const ART_TREE_MIN = 200;
export const ART_TREE_MAX = 420;
export const ART_TREE_DEFAULT = 300;
export const ART_TREE_RAIL = 44;
export const ART_COLLAPSED_KEY = 'myfund.artifacts.collapsed';
export const ART_MOBILE_MQ = '(max-width: 767px)';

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

/** 文件路径的祖先目录，用于展开树。`a/b/c.md` → `['a', 'a/b']` */
export function ancestorDirPaths(filePath) {
  const parts = String(filePath || '').split('/').filter(Boolean);
  const out = [];
  for (let i = 1; i < parts.length; i += 1) {
    out.push(parts.slice(0, i).join('/'));
  }
  return out;
}
