const LINK_LABEL_MAX = 56;

function flattenText(node) {
  if (node == null || typeof node === 'boolean') return '';
  if (typeof node === 'string' || typeof node === 'number') return String(node);
  if (Array.isArray(node)) return node.map(flattenText).join('');
  if (node?.props?.children != null) return flattenText(node.props.children);
  return '';
}

function clipLabel(value) {
  const text = String(value || '').trim();
  if (!text) return '';
  if (text.length <= LINK_LABEL_MAX) return text;
  return `${text.slice(0, LINK_LABEL_MAX - 1).trimEnd()}…`;
}

function isBareUrlLabel(text, href) {
  const label = String(text || '').trim();
  const url = String(href || '').trim();
  if (!label || !url) return false;
  if (label === url) return true;
  try {
    if (decodeURIComponent(label) === url || label === decodeURIComponent(url)) return true;
  } catch {
    /* ignore malformed escape sequences */
  }
  return /^https?:\/\//i.test(label);
}

export function markdownLinkLabel(href, children) {
  const url = String(href ?? '').trim();
  const childText = flattenText(children).trim();
  if (childText && !isBareUrlLabel(childText, url)) {
    return clipLabel(childText);
  }
  try {
    const host = new URL(url).hostname.replace(/^www\./i, '');
    if (host) return host;
  } catch {
    /* not an absolute URL */
  }
  return clipLabel(url);
}
