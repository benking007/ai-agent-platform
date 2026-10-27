// 待发送附件还在本地。预览跟资料库一样走 blob: URL，
// 不把 Authorization 或 token 写进 img / iframe / a 的地址。

export const PREVIEW_TEXT_CHARS = 8000;

const IMAGE_EXTS = new Set(['png', 'jpg', 'jpeg', 'webp', 'gif']);
const TEXT_EXTS = new Set(['txt', 'md', 'markdown', 'csv', 'tsv', 'json']);

export function attachmentBasename(name) {
  const base = String(name || '').trim().split(/[/\\]/).pop() || '';
  const cleaned = base.replace(/[\u0000-\u001f"]/g, '').trim();
  return cleaned || '附件';
}

export function attachmentExtension(name) {
  const base = attachmentBasename(name);
  const dot = base.lastIndexOf('.');
  if (dot <= 0 || dot === base.length - 1) return '';
  return base.slice(dot + 1).toLowerCase();
}

export function attachmentPreviewKind({ name, type } = {}) {
  const ext = attachmentExtension(name);
  const mime = String(type || '').toLowerCase().split(';')[0].trim();
  if (IMAGE_EXTS.has(ext) || mime.startsWith('image/')) return 'image';
  if (ext === 'pdf' || mime === 'application/pdf') return 'pdf';
  if (TEXT_EXTS.has(ext) || mime.startsWith('text/') || mime === 'application/json') return 'text';
  return 'binary';
}

export function attachmentTextRender(name) {
  const ext = attachmentExtension(name);
  return ext === 'md' || ext === 'markdown' ? 'markdown' : 'plain';
}

export function openBlobPreviewUrl(file, createObjectURL = URL.createObjectURL) {
  const url = String(createObjectURL(file) || '');
  if (!url.startsWith('blob:') || /authorization/i.test(url) || /[?&](?:access_)?token=/i.test(url)) {
    throw new Error('预览地址必须是不带凭证的 blob URL');
  }
  return url;
}

export async function readAttachmentText(file) {
  if (!file || typeof file.text !== 'function') {
    throw new Error('无法读取文件');
  }
  const text = String(await file.text());
  if (text.length <= PREVIEW_TEXT_CHARS) return { text, truncated: false };
  return { text: text.slice(0, PREVIEW_TEXT_CHARS), truncated: true };
}
