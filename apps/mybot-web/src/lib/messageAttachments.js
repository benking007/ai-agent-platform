import { attachmentPreviewKind } from './attachmentPreview.js';
import { translate } from './i18n.js';

export const MAX_MESSAGE_ATTACHMENTS = 6;
export const VISIBLE_IMAGE_THUMBS = 2;

const IMAGE_MARK = /\[图片附件[:：]\s*([^\]\n]+)\]/g;
const FILE_MARK = /\[文件附件[:：]\s*([^\s\]]+)(?:\s+名称:([^\]]*))?\]/g;
const MARKER_LINE = /^\s*\[(?:图片附件|文件附件)[:：]/;

export function isImageFile(file) {
  return attachmentPreviewKind({ name: file?.name, type: file?.type }) === 'image';
}

export function fileIdFromMarkerPath(path) {
  const base = String(path || '').split(/[/\\]/).pop() || '';
  const id = base.replace(/\.[^.]+$/, '');
  return /^[0-9a-f]{32}$/i.test(id) ? id.toLowerCase() : '';
}

export function parseMessageAttachments(text) {
  const raw = String(text || '');
  const images = [];
  const files = [];
  for (const match of raw.matchAll(IMAGE_MARK)) {
    const path = String(match[1] || '').trim();
    const name = path.split(/[/\\]/).pop() || translate('attach.image');
    images.push({ id: fileIdFromMarkerPath(path), name, path });
  }
  for (const match of raw.matchAll(FILE_MARK)) {
    const path = String(match[1] || '').trim();
    const named = String(match[2] || '').trim();
    const name = named || path.split(/[/\\]/).pop() || translate('attach.file');
    files.push({ id: fileIdFromMarkerPath(path), name, path });
  }
  const visible = raw
    .split('\n')
    .filter((line) => !MARKER_LINE.test(line))
    .join('\n')
    .trim();
  return { text: visible, images, files };
}

export function visibleImageSlots(images) {
  const list = Array.isArray(images) ? images : [];
  if (list.length <= VISIBLE_IMAGE_THUMBS) {
    return list.map((item, index) => ({ item, index, overlay: 0 }));
  }
  return [
    { item: list[0], index: 0, overlay: 0 },
    { item: list[1], index: 1, overlay: list.length - VISIBLE_IMAGE_THUMBS },
  ];
}
