import { describeError } from '../../../lib/errorNotice.js';
import { readLanguage } from '../../../lib/preferences.js';

/** 消息通道设置页：目录合并、状态徽标、邮件 / 飞书表单校验。 */

export const WECHAT_WINDOW_HINT =
  '微信机器人推送有 30 分钟激活窗口：你最后一次给机器人发消息后的 30 分钟内才能收到主动推送；长时间无互动推送会失败，给机器人发一句话即可恢复。';

export const WECHAT_QR_FALLBACK_HINT =
  '未能生成二维码图片。请复制下方地址，用微信打开或交给可扫码工具生成二维码。';

export const QQ_CREDENTIAL_HINT =
  '点「扫码连接」用手机 QQ 扫码即可（可当场创建机器人，自动获取 AppID / AppSecret）；也可手动填写群 openid。';

export const FEISHU_OAUTH_HINT =
  '扫码授权后自动完成绑定。飞书开放平台「安全设置 → 重定向 URL」须填写后端回调地址（生产须公网 HTTPS）。';

export const TELEGRAM_CREDENTIAL_HINT =
  '在 Telegram 里用 @BotFather 创建机器人拿到 Bot Token，填进来后自动识别会话。';

export const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export const BIND_STATUS_LABEL = {
  wait: '等待扫码',
  scaned: '已扫码，请在手机上确认',
  confirmed: '绑定成功',
  expired: '二维码已过期，请重新绑定',
  loading: '正在获取二维码…',
  ready: '等待扫码授权',
  bound: '绑定成功',
};

const BIND_STATUS_KEY = {
  wait: 'settings.bindWaitingScan',
  scaned: 'settings.bindScanned',
  confirmed: 'settings.bound',
  expired: 'settings.bindExpired',
  loading: 'settings.qrLoading',
  ready: 'settings.waitingAuthorization',
  bound: 'settings.bound',
};

export const PLATFORMS = [
  { id: 'wechat', name: '微信', kind: 'wechat', comingSoonText: WECHAT_WINDOW_HINT },
  { id: 'feishu', name: '飞书', kind: 'webhook' },
  { id: 'dingtalk', name: '钉钉', kind: 'webhook' },
  { id: 'email', name: '邮件', kind: 'email' },
  { id: 'qq', name: 'QQ', kind: 'qq', credentialHint: QQ_CREDENTIAL_HINT },
  { id: 'telegram', name: 'Telegram', kind: 'telegram', credentialHint: TELEGRAM_CREDENTIAL_HINT },
];

export function normalizePlatform(raw) {
  return String(raw || '').trim().toLowerCase();
}

export function isDefaultFlag(value) {
  return value === true || value === 1 || value === '1';
}

export function normalizeChannelList(data) {
  if (Array.isArray(data)) return data;
  if (data && Array.isArray(data.items)) return data.items;
  if (data && Array.isArray(data.channels)) return data.channels;
  return [];
}

export function mergeChannelCatalog(rows) {
  const list = normalizeChannelList(rows);
  const byPlatform = new Map();
  for (const row of list) {
    const platform = normalizePlatform(row?.platform || row?.channel_type);
    if (platform) byPlatform.set(platform, row);
  }
  return PLATFORMS.map((meta) => {
    const row = byPlatform.get(meta.id) || null;
    return {
      ...meta,
      channel: row,
      channelId: row?.id ?? null,
      enabled: Boolean(row?.enabled),
      isDefault: isDefaultFlag(row?.is_default),
      bindings: Array.isArray(row?.bindings) ? row.bindings : [],
      config_meta: row?.config_meta && typeof row.config_meta === 'object' ? row.config_meta : {},
    };
  });
}

export function isChannelConfigured(item) {
  if (!item?.channelId) return false;
  if (item.kind === 'coming_soon' || item.kind === 'wechat') return item.bindings.length > 0;
  if (item.id === 'feishu' && item.config_meta?.mode === 'app_oauth') {
    return item.bindings.length > 0;
  }
  if (item.kind === 'qq') {
    return (
      item.bindings.length > 0 ||
      Boolean(item.config_meta?.has_group_openid) ||
      Boolean(item.config_meta?.has_user_openid)
    );
  }
  if (item.kind === 'telegram') {
    return Boolean(item.config_meta?.has_chat_id);
  }
  return true;
}

export function bindStatusLabel(status, translateLabel) {
  const key = String(status || '').trim();
  if (translateLabel && BIND_STATUS_KEY[key]) return translateLabel(BIND_STATUS_KEY[key]);
  return BIND_STATUS_LABEL[key] || key;
}

export function isToggleDisabled(item) {
  return !isChannelConfigured(item);
}

export function channelStatus({ configured, configuring }) {
  if (configuring) return 'configuring';
  if (configured) return 'bound';
  return 'unconfigured';
}

export function shortDisplayName(name, max = 20) {
  const s = String(name || '').trim();
  if (s.length <= max) return s;
  return `…${s.slice(-(max - 1))}`;
}

export function channelStatusLabel(status, displayName, translateLabel) {
  if (translateLabel) {
    if (status === 'configuring') return translateLabel('settings.configuring');
    if (status === 'bound') return translateLabel('settings.bound');
    return translateLabel('settings.channelNotConfigured');
  }
  if (status === 'configuring') return '配置中';
  if (status === 'bound') return '已绑定';
  return '未配置';
}

export function bindingDisplayName(item) {
  const first = item?.bindings?.find((b) => b && String(b.display_name || '').trim());
  if (first?.display_name) return String(first.display_name).trim();
  const meta = item?.config_meta || {};
  if (meta.fromAddr) return String(meta.fromAddr).trim();
  if (meta.smtpHost) return String(meta.smtpHost).trim();
  if (meta.group_openid) return String(meta.group_openid).trim();
  if (meta.app_id) return String(meta.app_id).trim();
  return '';
}

export function emptyEmailForm() {
  return {
    smtpHost: '',
    smtpPort: '465',
    useSSL: true,
    fromAddr: '',
    authCode: '',
    recipients: [''],
  };
}

export function emailFormFromMeta(meta) {
  const m = meta && typeof meta === 'object' ? meta : {};
  const rec = Array.isArray(m.recipients) && m.recipients.length
    ? m.recipients.map((r) => String(r ?? ''))
    : [''];
  return {
    smtpHost: String(m.smtpHost || ''),
    smtpPort: m.smtpPort != null && m.smtpPort !== '' ? String(m.smtpPort) : '465',
    useSSL: m.useSSL !== false,
    fromAddr: String(m.fromAddr || ''),
    authCode: '',
    recipients: rec,
  };
}

export function validateEmailForm(form, translateLabel) {
  const msg = (key, fallback, values) => (translateLabel ? translateLabel(key, values) : fallback);
  const errors = {};
  if (!String(form?.smtpHost || '').trim()) errors.smtpHost = msg('settings.emailSmtpRequired', '请填写 SMTP 地址');
  const port = Number(form?.smtpPort);
  if (!Number.isInteger(port) || port < 1 || port > 65535) errors.smtpPort = msg('settings.emailPortInvalid', '请填写有效端口');
  if (!EMAIL_RE.test(String(form?.fromAddr || '').trim())) errors.fromAddr = msg('settings.emailFromInvalid', '请填写有效发件地址');
  if (!String(form?.authCode || '').trim()) errors.authCode = msg('settings.emailAuthRequired', '请填写授权码');
  const recipients = (form?.recipients || []).map((r) => String(r).trim());
  if (!recipients.length || recipients.some((r) => !r)) errors.recipients = msg('settings.recipientRequired', '每位收件人必填');
  else if (recipients.some((r) => !EMAIL_RE.test(r))) errors.recipients = msg('settings.recipientInvalid', '收件人邮箱格式不正确');
  return { ok: Object.keys(errors).length === 0, errors };
}

export function toEmailConfig(form) {
  return {
    smtpHost: String(form.smtpHost || '').trim(),
    smtpPort: Number(form.smtpPort),
    useSSL: Boolean(form.useSSL),
    fromAddr: String(form.fromAddr || '').trim(),
    authCode: String(form.authCode || '').trim(),
    recipients: (form.recipients || []).map((r) => String(r).trim()),
  };
}

export function emptyFeishuForm() {
  return { mode: 'webhook', webhookUrl: '', secret: '', appId: '', appSecret: '' };
}

export function feishuFormFromMeta(meta) {
  const m = meta && typeof meta === 'object' ? meta : {};
  return {
    mode: String(m.mode || 'webhook') === 'app_oauth' ? 'app_oauth' : 'webhook',
    webhookUrl: String(m.webhookUrl || m.webhook_url || ''),
    secret: '',
    appId: String(m.app_id || m.appId || ''),
    appSecret: '',
  };
}

export function validateFeishuForm(form, platform, translateLabel) {
  const msg = (key, fallback) => (translateLabel ? translateLabel(key) : fallback);
  const errors = {};
  if (platform !== 'dingtalk' && form?.mode === 'app_oauth') {
    if (!String(form?.appId || '').trim()) errors.appId = msg('settings.appIdRequired', '请填写 App ID');
    if (!String(form?.appSecret || '').trim()) errors.appSecret = msg('settings.appSecretRequired', '请填写 App Secret');
    return { ok: Object.keys(errors).length === 0, errors };
  }
  const url = String(form?.webhookUrl || '').trim();
  if (!url) errors.webhookUrl = msg('settings.webhookRequired', '请填写 Webhook URL');
  else if (!/^https:\/\//i.test(url)) errors.webhookUrl = msg('settings.webhookHttps', 'Webhook URL 须以 https:// 开头');
  return { ok: Object.keys(errors).length === 0, errors };
}

export function toFeishuConfig(form, platform) {
  if (platform !== 'dingtalk' && form?.mode === 'app_oauth') {
    return {
      mode: 'app_oauth',
      appId: String(form.appId || '').trim(),
      appSecret: String(form.appSecret || '').trim(),
    };
  }
  const config = {
    mode: 'webhook',
    webhookUrl: String(form.webhookUrl || '').trim(),
  };
  const secret = String(form.secret || '').trim();
  if (secret) config.secret = secret;
  return config;
}

export function emptyQqForm() {
  return { appId: '', clientSecret: '', groupOpenId: '' };
}

export function qqFormFromMeta(meta) {
  const m = meta && typeof meta === 'object' ? meta : {};
  return {
    appId: String(m.app_id || m.appId || ''),
    clientSecret: '',
    groupOpenId: String(m.group_openid || m.groupOpenId || ''),
  };
}

export function validateQqForm(form, translateLabel) {
  const msg = (key, fallback) => (translateLabel ? translateLabel(key) : fallback);
  const errors = {};
  if (!String(form?.appId || '').trim()) errors.appId = msg('settings.appIdRequired', '请填写 AppID');
  if (!String(form?.clientSecret || '').trim()) errors.clientSecret = msg('settings.clientSecretRequired', '请填写 ClientSecret');
  if (!String(form?.groupOpenId || '').trim()) errors.groupOpenId = msg('settings.groupOpenIdRequired', '请填写群 openid');
  return { ok: Object.keys(errors).length === 0, errors };
}

export function toQqConfig(form) {
  return {
    appId: String(form.appId || '').trim(),
    clientSecret: String(form.clientSecret || '').trim(),
    groupOpenId: String(form.groupOpenId || '').trim(),
  };
}

export function addRecipient(recipients) {
  return [...(recipients || []), ''];
}

export function removeRecipient(recipients, index) {
  const next = (recipients || []).filter((_, i) => i !== index);
  return next.length ? next : [''];
}

export function extractApiDetail(data) {
  if (data == null) return '';
  if (typeof data === 'string') return data;
  if (typeof data !== 'object') return String(data);
  if (typeof data.detail === 'string' && data.detail) return data.detail;
  if (data.detail && typeof data.detail === 'object') {
    const nested = data.detail.message || data.detail.error;
    if (nested) return String(nested);
  }
  if (data.message) return String(data.message);
  if (data.error) return String(data.error);
  if (Array.isArray(data.sent) && data.sent[0]?.error) return String(data.sent[0].error);
  return '';
}

export function testToastText(ok, detail, translateLabel) {
  const extra = String(detail || '').trim();
  if (translateLabel) return translateLabel(ok ? 'settings.testSent' : 'settings.testFailed', { detail: extra ? `: ${extra}` : '' });
  if (ok) return extra ? `测试通知已发送：${extra}` : '测试通知已发送';
  return extra ? `测试通知失败：${extra}` : '测试通知失败';
}

export function enabledToastText(enabled, translateLabel) {
  if (translateLabel) return translateLabel(enabled ? 'settings.notificationsEnabled' : 'settings.notificationsDisabled');
  return enabled ? '已开启接收消息通知' : '已关闭接收消息通知';
}

export function apiErrorText(err, fallback) {
  if (!err) return fallback;
  return describeError(err, readLanguage()).description || fallback;
}

export function platformDisplayName(platform) {
  const id = normalizePlatform(platform);
  if (!id) return '';
  const meta = PLATFORMS.find((p) => p.id === id);
  return meta?.name || id;
}

export function canSetAsDefault(item) {
  return Boolean(item?.channelId) && isChannelConfigured(item) && Boolean(item.enabled);
}

export function isSetDefaultDisabled(item) {
  return !canSetAsDefault(item) || Boolean(item?.isDefault);
}

export function configuredNotifyOptions(rows) {
  return mergeChannelCatalog(rows)
    .filter((item) => isChannelConfigured(item) && item.enabled)
    .map((item) => ({ value: item.id, label: item.name }));
}

export function normalizeNotifyChannel(value) {
  const id = normalizePlatform(value);
  return id || null;
}

export function defaultChannelToastText(translateLabel) {
  if (translateLabel) return translateLabel('settings.defaultChannelSaved');
  return '已设为默认通知渠道';
}

const CHANNEL_HINT_RE = /(?:\r?\n)?[ \t]*（推送渠道：[^\n）]*）[ \t]*/g;

export function stripChannelHint(text) {
  return String(text || '')
    .replace(CHANNEL_HINT_RE, '')
    .replace(/[ \t]+$/gm, '')
    .replace(/\n{3,}/g, '\n\n')
    .replace(/\s+$/, '');
}

export function appendChannelHint(text, channelName) {
  const stripped = stripChannelHint(text);
  const name = String(channelName || '').trim();
  if (!name) return stripped;
  const line = `（推送渠道：${name}）`;
  return stripped ? `${stripped}\n${line}` : line;
}
