const LINK_LABEL_MAX = 56;
const EMAIL_SOURCE = '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\\.[A-Za-z]{2,}';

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

export function isMailtoHref(href) {
  return /^mailto:/i.test(String(href || '').trim());
}

function mailAddress(href) {
  const raw = String(href || '').trim().replace(/^mailto:/i, '').split('?')[0];
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}

function isPlausibleEmail(email) {
  const at = String(email || '').lastIndexOf('@');
  if (at <= 0) return false;
  const local = email.slice(0, at);
  const domain = email.slice(at + 1);
  if (!local || !domain) return false;
  if (local.startsWith('.') || local.endsWith('.') || local.includes('..')) return false;
  if (domain.startsWith('.') || domain.endsWith('.') || domain.endsWith('-') || domain.includes('..')) return false;
  if (domain.startsWith('-')) return false;
  return true;
}

function emailMatches(text) {
  return [...String(text ?? '').matchAll(new RegExp(EMAIL_SOURCE, 'g'))]
    .filter((match) => isPlausibleEmail(match[0]));
}

export function splitEmailSegments(text) {
  const value = String(text ?? '');
  const matches = emailMatches(value);
  if (!matches.length) return [{ type: 'text', value }];
  const parts = [];
  let last = 0;
  for (const match of matches) {
    const start = match.index ?? 0;
    const email = match[0];
    const schemeAt = start - 7;
    const hasScheme = schemeAt >= last
      && value.slice(Math.max(0, schemeAt), start).toLowerCase() === 'mailto:';
    const from = hasScheme ? schemeAt : start;
    if (from > last) parts.push({ type: 'text', value: value.slice(last, from) });
    parts.push({ type: 'email', value: email });
    last = start + email.length;
  }
  if (last < value.length) parts.push({ type: 'text', value: value.slice(last) });
  return parts.length ? parts : [{ type: 'text', value }];
}

function emailNodesFromText(value) {
  return splitEmailSegments(value).map((part) => (
    part.type === 'email'
      ? {
        type: 'link',
        url: `mailto:${part.value}`,
        children: [{ type: 'text', value: part.value }],
      }
      : { type: 'text', value: part.value }
  ));
}

const SKIP_EMAIL_TYPES = new Set(['code', 'inlineCode', 'link', 'linkReference', 'definition']);

function rewriteEmailText(node) {
  if (!node || typeof node !== 'object') return;
  if (SKIP_EMAIL_TYPES.has(node.type)) return;
  if (!Array.isArray(node.children)) return;
  node.children = node.children.flatMap((child) => {
    if (child?.type === 'text') return emailNodesFromText(child.value);
    rewriteEmailText(child);
    return [child];
  });
}

export function remarkMailtoEmails() {
  return function transform(tree) {
    rewriteEmailText(tree);
  };
}

export function markdownLinkLabel(href, children) {
  const url = String(href ?? '').trim();
  const childText = flattenText(children).trim();
  if (isMailtoHref(url)) {
    const address = mailAddress(url);
    if (childText && childText !== address && !/^mailto:/i.test(childText)) {
      return clipLabel(childText);
    }
    return clipLabel(address || childText);
  }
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
