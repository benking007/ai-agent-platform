import { parseBeijingTime } from './time.js';

export const SKILLPUBS_STORE_URL = 'https://skillpay.alipay.com/public/myfund';
export const SKILLPUBS_CLAIM_URL = '/settings#claim-code';

export function channelEmptyState(items, meta = {}) {
  if (items.length) return null;
  if (Number(meta.unclaimed_installs) > 0) return 'unclaimed';
  // Optional integration field: unclaimed_installs alone cannot distinguish
  // first use from an already claimed device with no watches.
  if (Number(meta.claimed_installs) > 0) return 'no-task';
  return 'first-use';
}

export function channelRows(payload) {
  if (!Array.isArray(payload?.items)) throw new Error('Invalid channel list');
  return [...payload.items].sort((a, b) => (
    (parseBeijingTime(b.channel?.created_at)?.getTime() || 0)
    - (parseBeijingTime(a.channel?.created_at)?.getTime() || 0)
  ));
}

export function channelIntervalText(value, t) {
  const seconds = Number(value);
  if (!Number.isFinite(seconds) || seconds <= 0) return '—';
  if (seconds % 3600 === 0) return t('automations.channelEveryHours', { count: seconds / 3600 });
  if (seconds % 60 === 0) return t('automations.channelEveryMinutes', { count: seconds / 60 });
  return t('automations.channelEverySeconds', { count: seconds });
}

export function channelNotifyCount(channel, now = new Date()) {
  // The contract supplies an already normalized daily count. If a backend also
  // includes notify_date, honor its Shanghai day boundary rather than local TZ.
  const today = new Date(now.getTime() + 8 * 3600000).toISOString().slice(0, 10);
  if (channel.notify_date && channel.notify_date !== today) return 0;
  return Math.max(0, Number(channel.notify_count_today) || 0);
}
