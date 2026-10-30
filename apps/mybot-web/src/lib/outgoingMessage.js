import { isImageFile } from './messageAttachments.js';

/** One user action owns one request ID, including upload / lost-response retries. */
export function createMessageAttempt() {
  const clientRequestId = globalThis.crypto?.randomUUID?.()
    || `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}-${Math.random().toString(36).slice(2)}`;
  return { clientRequestId, uploaded: [] };
}

/** Keep successful uploads on the attempt, even if a later upload or the POST fails. */
export async function sendMessageAttempt({
  attempt,
  text,
  files = [],
  upload,
  send,
  signal,
  onUploaded,
  uploadEmptyMessage = '附件上传失败',
}) {
  const uploaded = [];
  for (let index = 0; index < files.length; index += 1) {
    const item = files[index];
    let descriptor = attempt.uploaded[index];
    if (!descriptor) {
      const saved = await upload(item.file, { signal });
      const fileId = String(saved?.file_id || '').trim();
      if (!fileId) throw new Error(uploadEmptyMessage);
      descriptor = {
        id: fileId,
        kind: isImageFile(item.file) ? 'image' : 'file',
        name: item.name,
      };
      attempt.uploaded[index] = descriptor;
      onUploaded?.();
    }
    uploaded.push(descriptor);
  }
  return send(text, uploaded, { signal, clientRequestId: attempt.clientRequestId });
}
