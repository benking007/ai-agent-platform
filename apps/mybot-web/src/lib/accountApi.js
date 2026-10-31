import { getToken, request, uploadRequest } from '../api.js';
import { accountTransactionsQuery, normalizeAccountProfile } from './accountSettings.js';

export const ACCOUNT_PROFILE_UPDATED = 'mybot:profile-updated';
let profileSession = '';
let profileSnapshot = null;

export function readAccountProfile() {
  if (profileSession !== getToken()) return null;
  return profileSnapshot;
}

function rememberProfile(data, session) {
  const normalized = normalizeAccountProfile(data);
  // Do not deliver a previous account's response to a still-mounted caller.
  if (session !== getToken()) throw new DOMException('Account session changed', 'AbortError');
  profileSession = session;
  profileSnapshot = normalized;
  if (typeof window !== 'undefined') window.dispatchEvent(new CustomEvent(ACCOUNT_PROFILE_UPDATED, { detail: normalized }));
  return normalized;
}

async function boundedCall(action, { signal } = {}) {
  const controller = new AbortController();
  const abort = () => controller.abort(signal?.reason);
  if (signal?.aborted) abort();
  else signal?.addEventListener('abort', abort, { once: true });
  const timer = setTimeout(() => controller.abort(), 15000);
  try { return await action(controller.signal); }
  finally { clearTimeout(timer); signal?.removeEventListener('abort', abort); }
}

export const accountApi = {
  profile(options = {}) {
    const session = getToken();
    return boundedCall((signal) => request('/api/user/me', { signal }), options).then((data) => rememberProfile(data, session));
  },
  patch(body, options = {}) {
    const session = getToken();
    return boundedCall((signal) => request('/api/user/me', { method: 'PATCH', body, signal }), options).then((data) => rememberProfile(data, session));
  },
  async uploadAvatar(file, options = {}) {
    await boundedCall((signal) => uploadRequest('/api/user/avatar', file, { signal }), options);
    return accountApi.profile(options);
  },
  password: (body, options = {}) => boundedCall((signal) => request('/api/user/password', { method: 'PUT', body, signal }), options),
  emailRequest: (body, options = {}) => boundedCall((signal) => request('/api/user/email/request', { method: 'POST', body, signal }), options),
  emailVerify: (body, options = {}) => boundedCall((signal) => request('/api/user/email/verify', { method: 'POST', body, signal }), options),
  points: (options = {}) => boundedCall((signal) => request('/api/user/points', { signal }), options),
  transactions: (filters = {}, options = {}) => boundedCall((signal) => request(`/api/user/points/transactions?${accountTransactionsQuery(filters)}`, { signal }), options),
};

export { accountAvatarSrc } from './accountSettings.js';
