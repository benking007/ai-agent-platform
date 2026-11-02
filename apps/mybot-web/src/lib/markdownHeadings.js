import { translate } from './i18n.js';

/** Stable in-document heading ids for Reader anchor navigation. */

function plainHeadingTitle(raw) {
  return String(raw || '')
    .replace(/[*_`~]/g, '')
    .replace(/\s+/g, ' ')
    .trim();
}

export function slugifyHeadingTitle(title, used) {
  let base = plainHeadingTitle(title)
    .toLowerCase()
    .replace(/\s+/g, '-')
    .replace(/[^\w\u4e00-\u9fff-]+/g, '')
    .replace(/-+/g, '-')
    .replace(/^-|-$/g, '')
    .slice(0, 96);
  if (!base) base = 'section';
  let id = base;
  let n = 2;
  while (used.has(id)) {
    id = `${base}-${n}`;
    n += 1;
  }
  used.add(id);
  return id;
}

export function headingIdsInOrder(markdown) {
  const ids = [];
  const used = new Set();
  const body = String(markdown || '');
  const matcher = /^(#{1,6})\s+(.+?)\s*$/gm;
  let match = matcher.exec(body);
  while (match) {
    ids.push(slugifyHeadingTitle(plainHeadingTitle(match[2]), used));
    match = matcher.exec(body);
  }
  return ids;
}

/** Assign ids during parsing, so React retries and async product links cannot shift them. */
export function remarkHeadingIds(ids) {
  return () => (tree) => {
    let index = 0;
    function walk(node) {
      if (node.type === 'heading') {
        const id = ids[index++];
        node.data = { ...node.data, hProperties: { ...node.data?.hProperties, id } };
      }
      for (const child of node.children || []) walk(child);
    }
    walk(tree);
  };
}

export function headingIdByTitle(markdown, title) {
  const wanted = plainHeadingTitle(title);
  if (!wanted) return null;
  const used = new Set();
  const matcher = /^(#{1,6})\s+(.+?)\s*$/gm;
  let match = matcher.exec(String(markdown || ''));
  while (match) {
    const current = plainHeadingTitle(match[2]);
    const id = slugifyHeadingTitle(current, used);
    if (current === wanted) return id;
    match = matcher.exec(markdown);
  }
  return null;
}

function isInBodyTocHeading(line) {
  const match = /^##\s+(.+?)\s*$/i.exec(String(line || '').trim());
  if (!match) return false;
  const title = match[1].trim();
  if (title === '目录' || /^contents$/i.test(title)) return true;
  return title.toLowerCase() === translate('chat.tocHeading').trim().toLowerCase();
}

/** Remove the in-body TOC bullet block; Reader uses the On-this-page UI instead. */
export function stripInBodyTocSection(markdown) {
  const lines = String(markdown || '').split('\n');
  const out = [];
  let i = 0;
  while (i < lines.length) {
    const trimmed = lines[i].trim();
    if (isInBodyTocHeading(trimmed)) {
      i += 1;
      while (i < lines.length) {
        const line = lines[i].trim();
        if (!line) {
          i += 1;
          continue;
        }
        if (/^[-*+]\s+/.test(line)) {
          i += 1;
          continue;
        }
        break;
      }
      continue;
    }
    out.push(lines[i]);
    i += 1;
  }
  return out.join('\n').trim();
}

export const READER_HEADING_SCROLL_OFFSET = 12;

export function scrollContainerToElement(container, element, offset = READER_HEADING_SCROLL_OFFSET) {
  if (!container || !element) return;
  const containerTop = container.getBoundingClientRect().top;
  const elementTop = element.getBoundingClientRect().top;
  const next = container.scrollTop + (elementTop - containerTop) - offset;
  container.scrollTo({ top: Math.max(0, next), behavior: 'smooth' });
}

export function scrollReaderToHeadingId(container, id, offset = READER_HEADING_SCROLL_OFFSET) {
  if (!container || !id) return;
  const escaped = typeof CSS !== 'undefined' && CSS.escape ? CSS.escape(id) : id;
  const target = container.querySelector(`#${escaped}`);
  if (target) scrollContainerToElement(container, target, offset);
}
