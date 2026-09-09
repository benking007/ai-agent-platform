import { api, ApiError } from './client.js';

/** 公开分享：不带 Authorization，任何人可凭 token 只读访问。 */
export const shareApi = {
  publicGet(token) {
    const value = String(token || '').trim();
    if (!value) {
      return Promise.reject(new ApiError('share_not_found_or_closed', 404, {
        detail: 'share_not_found_or_closed',
      }));
    }
    return api.get(`/public/share/${encodeURIComponent(value)}`, { auth: false });
  },
};
