import { translate } from './i18n.js';

const IMAGE_EXTS = new Set(['png', 'jpg', 'jpeg', 'webp', 'gif']);

const TYPE_LABEL_KEYS = {
  link: 'library.page',
  image: 'library.image',
  text: 'library.text',
  csv: 'library.table',
  file: 'library.file',
};

const TYPE_LABELS = {
  markdown: 'Markdown',
  pdf: 'PDF',
  doc: 'Word',
  docx: 'Word',
  xls: 'Excel',
  xlsx: 'Excel',
  json: 'JSON',
};

export function libraryExt(item) {
  const given = String(item?.ext || '').toLowerCase().replace(/^\./, '');
  if (given) return given;
  if (String(item?.kind || '') === 'link') return '';
  const name = String(item?.title || '');
  const match = name.match(/\.([A-Za-z0-9]{1,8})$/);
  return match ? match[1].toLowerCase() : '';
}

export function libraryRowType(item) {
  const kind = String(item?.kind || '');
  const ext = libraryExt(item);
  if (kind === 'link') return 'link';
  if (kind === 'image' || IMAGE_EXTS.has(ext)) return 'image';
  if (ext === 'md' || ext === 'markdown') return 'markdown';
  if (ext === 'pdf') return 'pdf';
  if (ext === 'doc' || ext === 'docx' || ext === 'xls' || ext === 'xlsx') return ext;
  if (ext === 'txt') return 'text';
  if (ext === 'csv' || ext === 'tsv') return 'csv';
  if (ext === 'json') return 'json';
  return 'file';
}

export function libraryTypeLabel(type) {
  if (TYPE_LABEL_KEYS[type]) return translate(TYPE_LABEL_KEYS[type]);
  return TYPE_LABELS[type] || translate('library.item');
}

export function isBareUrl(value) {
  return /^https?:\/\//i.test(String(value || '').trim());
}

export function hostLabel(url) {
  try {
    const host = new URL(String(url || '')).hostname.replace(/^www\./i, '');
    return host || translate('library.link');
  } catch {
    return translate('library.link');
  }
}

export function libraryRowTitle(item) {
  const title = String(item?.title || '').trim();
  if (String(item?.kind || '') === 'link' || isBareUrl(title)) {
    if (title && !isBareUrl(title)) return title;
    return hostLabel(item?.url || title);
  }
  return title || translate('library.untitled');
}

export function libraryOpenMode(type) {
  if (type === 'image') return 'image';
  if (type === 'markdown') return 'markdown';
  if (type === 'link') return 'web';
  if (type === 'pdf') return 'pdf';
  if (type === 'doc' || type === 'docx' || type === 'xls' || type === 'xlsx') return 'office';
  if (type === 'text' || type === 'csv' || type === 'json') return 'text';
  return 'file';
}

export function libraryHoverUnavailable(type) {
  return type !== 'image' && type !== 'link';
}

export function safeHttpUrl(value) {
  try {
    const url = new URL(String(value || '').trim());
    if (url.protocol !== 'http:' && url.protocol !== 'https:') return '';
    return url.toString();
  } catch {
    return '';
  }
}

export function libraryMetaLine(item, timeText) {
  const author = String(item?.author || '').trim();
  const time = String(timeText || '').trim();
  return [author, time].filter(Boolean).join(' · ');
}

export function libraryAuthorInitial(author) {
  const text = String(author || '').trim();
  if (!text) return '';
  return Array.from(text)[0].toUpperCase();
}
