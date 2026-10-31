export const AVATAR_COLORS = ['#111111', '#5B5BD6', '#0C7C86', '#B45309', '#B42318', '#8B5CF6', '#047857', '#DB2777'];
export const AUTO_TIMEZONE = '__auto__';
export const CUSTOM_TIMEZONE = '__custom__';
export const COMMON_TIMEZONES = ['Asia/Shanghai', 'UTC', 'America/New_York', 'Europe/London', 'Asia/Tokyo', 'Australia/Sydney'];
export const RECHARGE_TIERS = [25, 50, 100];
export const ACCOUNT_PAGE_SIZE = 10;

export function normalizeAccountProfile(user = {}) {
  const source = user && typeof user === 'object' ? user : {};
  const displayName = String(source.display_name || source.name || source.username || '');
  return { ...source, display_name: displayName, email: String(source.email || ''), username: String(source.username || ''),
    avatar_type: source.avatar_type === 'image' ? 'image' : 'text',
    avatar_text: Array.from(String(source.avatar_text || displayName || 'U')).slice(0, 2).join(''),
    avatar_color: /^#[0-9a-f]{6}$/i.test(source.avatar_color || '') ? source.avatar_color : AVATAR_COLORS[0],
    google_sub: source.google_sub || null, has_password: source.has_password !== false,
    preferences: source.preferences && typeof source.preferences === 'object' && !Array.isArray(source.preferences) ? source.preferences : {},
  };
}

// Profile writes deliberately exclude email, credentials and unrelated preferences.
// Email changes have their own verification flow; preferences merge server-side.
export function buildAccountProfilePatch(profile = {}) {
  const value = normalizeAccountProfile(profile);
  const name = value.display_name.trim();
  const text = value.avatar_text.trim();
  if (!name || (value.avatar_type === 'text' && !text)) throw new Error('profile_required');
  return { display_name: name, avatar_type: value.avatar_type, avatar_text: text || Array.from(name).slice(0, 2).join(''), avatar_color: value.avatar_color };
}

export function accountAvatarSrc(profile) {
  if (profile?.avatar_type !== 'image') return '';
  // The authenticated avatar route is the only image source returned by /user/me.
  // Never put the bearer token or arbitrary backend filesystem URLs in an img URL.
  const raw = String(profile.avatar_url || '');
  if (raw.split('?')[0] !== '/api/user/avatar') return '';
  const qs = new URLSearchParams(String(profile.avatar_file_qs || ''));
  const params = new URLSearchParams();
  for (const key of ['uid', 'exp', 'sig', 'p']) if (qs.has(key)) params.set(key, qs.get(key));
  if (params.get('p') !== 'avatar' || !params.get('uid') || !params.get('exp') || !params.get('sig')) return '';
  if (profile.avatar_updated_at) params.set('v', String(profile.avatar_updated_at));
  return `/api/user/avatar?${params}`;
}

export function validateAccountPassword({ old_password = '', new_password = '', confirm = '' }, hasPassword = true) {
  if ((hasPassword && !old_password) || !new_password || !confirm) return 'passwordRequired';
  if (new_password.length < 8 || new_password.length > 128 || !/[A-Za-z]/.test(new_password) || !/\d/.test(new_password)) return 'passwordPolicy';
  if (new_password !== confirm) return 'passwordMismatch';
  return '';
}

export function browserTimezone() {
  try { return Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Shanghai'; }
  catch { return 'Asia/Shanghai'; }
}

export function validTimezone(value) {
  if (typeof value !== 'string' || !value.trim() || value.length > 64) return false;
  try { new Intl.DateTimeFormat('en', { timeZone: value.trim() }); return true; }
  catch { return false; }
}

export function timezoneChoiceFor(timezone) {
  if (!timezone) return AUTO_TIMEZONE;
  return COMMON_TIMEZONES.includes(timezone) ? timezone : CUSTOM_TIMEZONE;
}

export function resolveTimezoneSelection(choice, custom, detected = browserTimezone()) {
  const value = choice === AUTO_TIMEZONE ? detected : choice === CUSTOM_TIMEZONE ? String(custom || '').trim() : choice;
  if (!validTimezone(value)) throw new Error('timezoneInvalid');
  return value;
}

export function normalizePointSummary(data = {}) {
  return Object.fromEntries(['balance', 'total_granted', 'total_consumed', 'recharge_total'].map((key) => [key, Number.isFinite(Number(data?.[key])) ? Number(data[key]) : 0]));
}

export function normalizePointTransactions(data = {}) {
  const items = Array.isArray(data) ? data : Array.isArray(data?.items) ? data.items : [];
  return { items, total: Number.isFinite(Number(data?.total)) ? Math.max(0, Number(data.total)) : items.length };
}

export function accountTransactionsQuery(filters = {}) {
  const params = new URLSearchParams();
  for (const key of ['type', 'date_from', 'date_to', 'min_points', 'max_points', 'page', 'page_size']) {
    if (filters[key] != null && String(filters[key]) !== '') params.set(key, String(filters[key]));
  }
  return params.toString();
}

export function buildAccountCheckoutUrl(username, money) {
  if (!String(username || '').trim() || !RECHARGE_TIERS.includes(Number(money))) throw new Error('checkoutInvalid');
  const params = new URLSearchParams({ gid: '20096', money: String(Number(money)), ex: String(username) });
  return `https://by.1234500000.com/myfund/10171SZfcSHmZJUq?${params}`;
}

export function formatAccountTime(value, timezone, language = 'zh') {
  if (!value) return '—';
  let text = String(value).trim();
  // Matches MyFund account timestamps: unqualified SQL timestamps are Beijing time.
  if (/^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?$/.test(text)) text = `${text.replace(' ', 'T')}+08:00`;
  const date = new Date(text);
  if (Number.isNaN(date.getTime())) return '—';
  return new Intl.DateTimeFormat(language === 'en' ? 'en-US' : 'zh-CN', { dateStyle: 'medium', timeStyle: 'short', timeZone: validTimezone(timezone) ? timezone : 'Asia/Shanghai' }).format(date);
}
