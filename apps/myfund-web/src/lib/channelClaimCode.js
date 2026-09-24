export function claimCodeDeadline(data, now = Date.now()) {
  return Math.min(Date.parse(data.expires_at), now + data.expires_in * 1000);
}

export function claimCodeSecondsLeft(deadline, now = Date.now()) {
  return Math.max(0, Math.ceil((deadline - now) / 1000));
}

export function formatClaimCodeTime(seconds) {
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}

export function claimCodeErrorKey(error) {
  if (error?.status === 401) return 'settings.claimCode.authRequired';
  if (error?.status === 429) return 'settings.claimCode.rateLimited';
  if (error?.data?.code === 'CHANNEL_IDENTITY_DISABLED') return 'settings.claimCode.disabled';
  if (error?.data?.code === 'AUTH_UNAVAILABLE' || error?.status === 403) return 'settings.claimCode.authUnavailable';
  if (error?.status === 503) return 'settings.claimCode.unavailable';
  return 'settings.claimCode.failed';
}
