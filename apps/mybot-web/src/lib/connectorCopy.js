import { translate } from './i18n.js';

export function connectorErrorCopy(raw) {
  const text = String(raw || '').trim();
  const compact = text.replace(/\s+/g, '').toLowerCase();
  if (!text || /failed to fetch|networkerror|load failed/i.test(text)) return translate('connectors.unavailable');
  if (compact.includes('missing_token') || compact.includes('missingtoken')) return translate('connectors.missingToken');
  if (
    text.includes('40101')
    || compact.includes('token不对')
    || compact.includes('invalid_token')
    || compact.includes('invalidtoken')
    || text.includes('token 无效')
  ) return translate('connectors.invalidToken');
  if (compact.includes('access_denied') || text.includes('已拒绝授权')) {
    return translate('connectors.accessDenied');
  }
  if (text.startsWith('{') || text.startsWith('[')) return translate('connectors.unavailable');
  return text;
}

export function connectorRecommendRank(item) {
  const slug = String(item?.slug || '');
  if (slug === 'dingtalk' || slug === 'dingdoc' || slug === 'dingtable') return 0;
  if (
    slug === 'google-apps'
    || slug === 'google'
    || slug === 'gsheets'
    || slug === 'gmail'
    || item?.install_group === 'google'
  ) return 1;
  return 2;
}

// 目录里能接上的 Google MCP。日历不在目录中，不在这里发明一条。
export const GOOGLE_INSTALL_ORDER = ['gmail', 'google', 'gsheets'];

export const GOOGLE_CONTACTS_ROW = {
  slug: 'gcontacts',
  name: 'Google 通讯录',
  available: false,
  connected: false,
  reason: '还没有官方远程 MCP，暂不能安装',
};

function googleContactsRow() {
  return {
    ...GOOGLE_CONTACTS_ROW,
    name: translate('connectors.googleContacts'),
    reason: translate('connectors.googleContactsReason'),
  };
}

export function isGoogleInstallMember(item) {
  const slug = String(item?.slug || '');
  if (!slug || slug === 'google-apps') return false;
  return item?.install_group === 'google' || GOOGLE_INSTALL_ORDER.includes(slug);
}

function googleMemberSort(a, b) {
  const rank = (slug) => {
    const index = GOOGLE_INSTALL_ORDER.indexOf(slug);
    return index === -1 ? GOOGLE_INSTALL_ORDER.length : index;
  };
  const diff = rank(a?.slug) - rank(b?.slug);
  if (diff) return diff;
  return String(a?.slug || '').localeCompare(String(b?.slug || ''));
}

export function marketEntries(items) {
  const list = Array.isArray(items) ? items : [];
  const members = list.filter(isGoogleInstallMember).slice().sort(googleMemberSort);
  if (!members.length) return list.slice();
  const wireable = members.filter((item) => item.availability === 'available');
  const connected = wireable.filter((item) => item.connected).length;
  const entry = {
    slug: 'google-apps',
    name: 'Google',
    summary: translate('connectors.googleSummary'),
    category: members[0].category || translate('connectors.office'),
    auth: 'oauth',
    availability: wireable.length ? 'available' : 'stub',
    connected: connected > 0,
    install_group: 'google',
    members,
  };
  const out = [];
  let placed = false;
  list.forEach((item) => {
    if (isGoogleInstallMember(item)) {
      if (!placed) {
        out.push(entry);
        placed = true;
      }
      return;
    }
    out.push(item);
  });
  return out;
}

export function googlePickerRows(members) {
  const rows = (Array.isArray(members) ? members : [])
    .filter(isGoogleInstallMember)
    .slice()
    .sort(googleMemberSort)
    .map((item) => ({
      slug: item.slug,
      name: item.name || item.slug,
      available: item.availability === 'available',
      connected: Boolean(item.connected),
      reason: item.availability === 'available'
        ? ''
        : (String(item.credential_hint || '').trim() || translate('connectors.cannotInstall')),
    }));
  if (!rows.some((row) => row.slug === GOOGLE_CONTACTS_ROW.slug)) {
    rows.push(googleContactsRow());
  }
  return rows;
}

export function defaultGoogleSelection(rows) {
  const available = (rows || []).filter((row) => row.available);
  if (!available.some((row) => row.connected)) return available.map((row) => row.slug);
  return available.filter((row) => row.connected).map((row) => row.slug);
}

export function googleSelectionPlan(members, selectedSlugs) {
  const wireable = (Array.isArray(members) ? members : [])
    .filter((item) => isGoogleInstallMember(item) && item.availability === 'available');
  const allowed = new Set(wireable.map((item) => item.slug));
  const selected = [];
  (selectedSlugs || []).forEach((slug) => {
    if (allowed.has(slug) && !selected.includes(slug)) selected.push(slug);
  });
  const connected = wireable.filter((item) => item.connected).map((item) => item.slug);
  const connect = [];
  GOOGLE_INSTALL_ORDER.forEach((slug) => {
    if (selected.includes(slug) && !connected.includes(slug)) connect.push(slug);
  });
  selected.forEach((slug) => {
    if (!connected.includes(slug) && !connect.includes(slug)) connect.push(slug);
  });
  const disconnect = connected.filter((slug) => !selected.includes(slug));
  return { connect, disconnect };
}

export function googleInstallButton(plan) {
  const connect = plan?.connect || [];
  const disconnect = plan?.disconnect || [];
  return {
    label: translate('connectors.installSelected'),
    disabled: connect.length === 0 && disconnect.length === 0,
  };
}

export function connectorAction(item) {
  if (item?.connected) return 'manage';
  const auth = String(item?.auth || '');
  if (auth === 'platform' && item?.availability === 'available') return 'platform';
  if (auth === 'authcode' && item?.availability === 'available') return 'mailbox';
  if (auth === 'oauth' || auth === 'url') return 'oauth';
  if ((auth === 'token' || auth === 'api_key') && item?.availability === 'available') {
    return 'credential';
  }
  return 'soon';
}

export function connectorActionLabel(item) {
  const action = connectorAction(item);
  if (action === 'manage') return translate('connectors.manage');
  if (action === 'soon') return translate('connectors.soon');
  return translate('connectors.connect');
}
