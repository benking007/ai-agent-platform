import { apiFetch, ApiError } from './client.js';

export async function generateChannelClaimCode(options = {}) {
  const response = await apiFetch('/user/channel-claim-code', { ...options, method: 'POST' });
  const data = response?.data;
  // Preserve leading zeroes and reject malformed success responses.
  if (response?.code !== 'ok' || typeof data?.code !== 'string'
      || !/^\d{6}$/.test(data.code) || !Number.isFinite(data.expires_in)
      || data.expires_in <= 0 || typeof data.expires_at !== 'string'
      || !Number.isFinite(Date.parse(data.expires_at))) {
    throw new ApiError('Invalid claim code response', 200, { code: 'INVALID_CLAIM_CODE_RESPONSE' });
  }
  return data;
}
