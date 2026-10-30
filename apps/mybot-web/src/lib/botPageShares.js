import { mybotsApi, request } from '../api.js';
import { isFormalInvestSessionId } from './shareSession.js';
import { libraryExt } from './libraryPresentation.js';

const TOKEN = /^[A-Za-z0-9_-]{1,256}$/;
const SHARE_PATH = /^\/share\/[A-Za-z0-9_-]{1,256}$/;

function positiveId(value) {
  const id = Number(value);
  if (!Number.isSafeInteger(id) || id <= 0) throw new TypeError('Invalid Page share identifier');
  return id;
}

function ownerPath(botId, shareId) {
  const base = `/api/mybots/${positiveId(botId)}/page-shares`;
  return shareId == null ? base : `${base}/${positiveId(shareId)}`;
}

export const botPageSharesApi = {
  create: async (botId, libraryItemId) => request(ownerPath(botId), {
    method: 'POST', body: { library_item_id: positiveId(libraryItemId) },
  }),
  list: async (botId, { signal } = {}) => request(ownerPath(botId), { signal }),
  revoke: async (botId, shareId) => request(`${ownerPath(botId, shareId)}/revoke`, { method: 'POST', body: {} }),
  delete: async (botId, shareId) => request(ownerPath(botId, shareId), { method: 'DELETE' }),
  async publicRead(token, { signal } = {}) {
    if (!TOKEN.test(String(token || ''))) throw Object.assign(new Error('Share unavailable'), { status: 404 });
    // A public snapshot never needs the visitor's account token or session cookies.
    const response = await fetch(`/api/mybot-shares/${token}`, {
      headers: { Accept: 'application/json' },
      credentials: 'omit', cache: 'no-store', referrerPolicy: 'no-referrer', signal,
    });
    if (!response.ok) throw Object.assign(new Error('Share unavailable'), { status: response.status });
    return response.json();
  },
};

export function canShareBotLibraryItem(botId, item) {
  return Number.isSafeInteger(Number(botId)) && Number(botId) > 0
    && Number.isSafeInteger(Number(item?.id)) && Number(item.id) > 0
    && item.kind === 'file' && ['bot', 'upload'].includes(item.source)
    && ['md', 'markdown', 'txt'].includes(libraryExt(item));
}

/** Page readers must show the same full document as the server-side share snapshot. */
export async function readBotPageDocument(botId, itemId) {
  const blob = await mybotsApi.libraryFile(botId, itemId);
  return blob.text();
}

/** Only accept the backend's local public route, never an arbitrary URL or myfund origin. */
export function botPageShareUrl(resultOrPath, origin = globalThis.location?.origin) {
  const path = typeof resultOrPath === 'string' ? resultOrPath : resultOrPath?.share_path;
  if (typeof path !== 'string' || !SHARE_PATH.test(path)) return '';
  try {
    const base = new URL(String(origin || ''));
    if (!['https:', 'http:'].includes(base.protocol) || base.username || base.password) return '';
    return `${base.origin}${path}`;
  } catch {
    return '';
  }
}

/** Persisted Bot Pages take precedence over the legacy expert-conversation share flow. */
export function readerShareKind({ botId, libraryItemId, shareSessionId, shareMessages } = {}) {
  const itemId = Number(libraryItemId);
  if (Number.isSafeInteger(itemId) && itemId > 0) {
    return Number.isSafeInteger(Number(botId)) && Number(botId) > 0 ? 'page' : null;
  }
  return isFormalInvestSessionId(shareSessionId)
    && Array.isArray(shareMessages) && shareMessages.some((message) => message?.role === 'user')
    ? 'expert' : null;
}
