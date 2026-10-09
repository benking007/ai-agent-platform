import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { dictionaries } from './i18n.js';
import {
  EMAIL_RE,
  PLATFORMS,
  QQ_CREDENTIAL_HINT,
  TELEGRAM_CREDENTIAL_HINT,
  WECHAT_QR_FALLBACK_HINT,
  WECHAT_WINDOW_HINT,
  addRecipient,
  apiErrorText,
  bindStatusLabel,
  bindingDisplayName,
  channelStatus,
  channelStatusLabel,
  emailFormFromMeta,
  emptyEmailForm,
  emptyFeishuForm,
  emptyQqForm,
  enabledToastText,
  extractApiDetail,
  feishuFormFromMeta,
  isChannelConfigured,
  isToggleDisabled,
  mergeChannelCatalog,
  normalizeChannelList,
  normalizeNotifyChannel,
  normalizePlatform,
  platformDisplayName,
  qqFormFromMeta,
  removeRecipient,
  stripChannelHint,
  appendChannelHint,
  canSetAsDefault,
  configuredNotifyOptions,
  defaultChannelToastText,
  isDefaultFlag,
  isSetDefaultDisabled,
  testToastText,
  toEmailConfig,
  toFeishuConfig,
  toQqConfig,
  validateEmailForm,
  validateFeishuForm,
  validateQqForm,
} from './channelUtils.js';

describe('catalog + merge', () => {
  it('keeps six platforms in UI order', () => {
    assert.deepEqual(PLATFORMS.map((p) => p.id), ['wechat', 'feishu', 'dingtalk', 'email', 'qq', 'telegram']);
    assert.equal(PLATFORMS.find((p) => p.id === 'wechat').kind, 'wechat');
    assert.equal(PLATFORMS.find((p) => p.id === 'dingtalk').kind, 'webhook');
    assert.match(WECHAT_WINDOW_HINT, /30 分钟激活窗口/);
    assert.doesNotMatch(WECHAT_WINDOW_HINT, /绑定功能即将上线/);
    assert.match(WECHAT_QR_FALLBACK_HINT, /未能生成二维码/);
    assert.equal(PLATFORMS.find((p) => p.id === 'qq').kind, 'qq');
    assert.match(QQ_CREDENTIAL_HINT, /扫码连接/);
    assert.equal(PLATFORMS.find((p) => p.id === 'qq').credentialHint, QQ_CREDENTIAL_HINT);
    assert.equal(PLATFORMS.find((p) => p.id === 'telegram').kind, 'telegram');
    assert.match(TELEGRAM_CREDENTIAL_HINT, /Bot Token/);
    assert.equal(PLATFORMS.find((p) => p.id === 'telegram').credentialHint, TELEGRAM_CREDENTIAL_HINT);
    assert.equal(PLATFORMS.find((p) => p.id === 'telegram').name, 'Telegram');
  });

  it('normalizes list envelopes and platform keys', () => {
    assert.equal(normalizePlatform(' Feishu '), 'feishu');
    assert.deepEqual(normalizeChannelList([{ id: 1 }]), [{ id: 1 }]);
    assert.deepEqual(normalizeChannelList({ items: [{ id: 2 }] }), [{ id: 2 }]);
    assert.deepEqual(normalizeChannelList({ channels: [{ id: 3 }] }), [{ id: 3 }]);
    assert.deepEqual(normalizeChannelList(null), []);
  });

  it('merges API rows onto the six-card catalog', () => {
    const cards = mergeChannelCatalog([
      { id: 'c1', platform: 'email', enabled: true, bindings: [{ display_name: 'me@a.com' }], config_meta: { smtpHost: 'smtp.a.com' } },
    ]);
    assert.equal(cards.length, 6);
    const email = cards.find((c) => c.id === 'email');
    assert.equal(email.name, '邮件');
    assert.equal(email.channelId, 'c1');
    assert.equal(email.enabled, true);
    assert.equal(email.config_meta.smtpHost, 'smtp.a.com');
    assert.equal(cards.find((c) => c.id === 'wechat').channelId, null);
    assert.equal(isChannelConfigured(email), true);
    assert.equal(isToggleDisabled(cards[0]), true);
    const wechatBound = mergeChannelCatalog([
      { id: 9, platform: 'wechat', enabled: true, bindings: [{ display_name: '张三' }] },
    ]).find((c) => c.id === 'wechat');
    assert.equal(isChannelConfigured(wechatBound), true);
    const wechatEmpty = mergeChannelCatalog([
      { id: 9, platform: 'wechat', enabled: false, bindings: [] },
    ]).find((c) => c.id === 'wechat');
    assert.equal(isChannelConfigured(wechatEmpty), false);
    const qqBound = mergeChannelCatalog([
      { id: 3, platform: 'qq', enabled: true, bindings: [{ display_name: 'g1' }], config_meta: { has_group_openid: true } },
    ]).find((c) => c.id === 'qq');
    assert.equal(isChannelConfigured(qqBound), true);
    const qqEmpty = mergeChannelCatalog([
      { id: 4, platform: 'qq', enabled: false, bindings: [], config_meta: {} },
    ]).find((c) => c.id === 'qq');
    assert.equal(isChannelConfigured(qqEmpty), false);
    const feishuOauthReady = mergeChannelCatalog([
      { id: 5, platform: 'feishu', enabled: false, bindings: [], config_meta: { mode: 'app_oauth' } },
    ]).find((c) => c.id === 'feishu');
    assert.equal(isChannelConfigured(feishuOauthReady), false);
    const feishuOauthBound = mergeChannelCatalog([
      { id: 6, platform: 'feishu', enabled: true, bindings: [{ display_name: '李四' }], config_meta: { mode: 'app_oauth' } },
    ]).find((c) => c.id === 'feishu');
    assert.equal(isChannelConfigured(feishuOauthBound), true);
    const telegramReady = mergeChannelCatalog([
      { id: 7, platform: 'telegram', enabled: true, bindings: [], config_meta: { has_chat_id: true, chat_id: '123' } },
    ]).find((c) => c.id === 'telegram');
    assert.equal(isChannelConfigured(telegramReady), true);
    const telegramEmpty = mergeChannelCatalog([
      { id: 8, platform: 'telegram', enabled: false, bindings: [], config_meta: { has_bot_token: true, has_chat_id: false } },
    ]).find((c) => c.id === 'telegram');
    assert.equal(isChannelConfigured(telegramEmpty), false);
    const telegramNoChannel = mergeChannelCatalog([]).find((c) => c.id === 'telegram');
    assert.equal(isChannelConfigured(telegramNoChannel), false);
  });

  it('keeps telegram settings keys paired in zh/en', () => {
    const keys = [
      'settings.platform.telegram',
      'settings.telegramConnect',
      'settings.telegramCredentialHint',
      'settings.telegramTokenLabel',
      'settings.telegramTokenPlaceholder',
      'settings.telegramConnectStart',
      'settings.telegramConnectWait',
      'settings.telegramConnectConfirmed',
      'settings.telegramConnectFailed',
      'settings.telegramBotLinkLabel',
    ];
    for (const key of keys) {
      assert.equal(typeof dictionaries.zh[key], 'string', key);
      assert.equal(typeof dictionaries.en[key], 'string', key);
      assert.ok(dictionaries.zh[key].trim(), key);
      assert.ok(dictionaries.en[key].trim(), key);
    }
    assert.equal(dictionaries.zh['settings.telegramCredentialHint'], TELEGRAM_CREDENTIAL_HINT);
  });
});

describe('status + binding label', () => {
  it('maps 未配置 / 已绑定 / 配置中', () => {
    assert.equal(channelStatus({ configured: false, configuring: false }), 'unconfigured');
    assert.equal(channelStatus({ configured: true, configuring: false }), 'bound');
    assert.equal(channelStatus({ configured: true, configuring: true }), 'configuring');
    assert.equal(channelStatusLabel('unconfigured'), '未配置');
    assert.equal(channelStatusLabel('configuring'), '配置中');
    assert.equal(channelStatusLabel('bound', '张三'), '已绑定');
    assert.equal(channelStatusLabel('bound', ''), '已绑定');
  });

  it('prefers binding display_name then email meta', () => {
    assert.equal(
      bindingDisplayName({ bindings: [{ display_name: '飞书群' }], config_meta: { fromAddr: 'a@b.com' } }),
      '飞书群',
    );
    assert.equal(bindingDisplayName({ bindings: [], config_meta: { fromAddr: 'a@b.com' } }), 'a@b.com');
    assert.equal(bindingDisplayName({ bindings: [], config_meta: {} }), '');
  });
});

describe('email form', () => {
  it('requires every field and valid recipients', () => {
    const empty = validateEmailForm(emptyEmailForm());
    assert.equal(empty.ok, false);
    assert.ok(empty.errors.smtpHost);
    assert.ok(empty.errors.fromAddr);
    assert.ok(empty.errors.authCode);
    assert.ok(empty.errors.recipients);

    const badPort = validateEmailForm({
      smtpHost: 'smtp.qq.com',
      smtpPort: '0',
      fromAddr: 'a@b.com',
      authCode: 'x',
      recipients: ['c@d.com'],
    });
    assert.equal(badPort.ok, false);
    assert.ok(badPort.errors.smtpPort);

    const ok = validateEmailForm({
      smtpHost: 'smtp.qq.com',
      smtpPort: '465',
      fromAddr: 'a@b.com',
      authCode: 'code',
      recipients: ['c@d.com'],
    });
    assert.equal(ok.ok, true);
    assert.deepEqual(ok.errors, {});
    assert.equal(EMAIL_RE.test('a@b.com'), true);
  });

  it('builds config and hydrates from redacted meta', () => {
    const form = emailFormFromMeta({
      smtpHost: 'smtp.qq.com',
      smtpPort: 587,
      useSSL: false,
      fromAddr: 'a@b.com',
      recipients: ['c@d.com'],
      authCode: '****',
    });
    assert.equal(form.authCode, '');
    assert.equal(form.smtpPort, '587');
    assert.equal(form.useSSL, false);
    const cfg = toEmailConfig({
      ...form,
      authCode: 'secret',
    });
    assert.deepEqual(cfg, {
      smtpHost: 'smtp.qq.com',
      smtpPort: 587,
      useSSL: false,
      fromAddr: 'a@b.com',
      authCode: 'secret',
      recipients: ['c@d.com'],
    });
  });

  it('adds and removes recipients, keeping at least one slot', () => {
    assert.deepEqual(addRecipient(['a@b.com']), ['a@b.com', '']);
    assert.deepEqual(removeRecipient(['a@b.com', 'c@d.com'], 0), ['c@d.com']);
    assert.deepEqual(removeRecipient(['only'], 0), ['']);
  });
});

describe('feishu form', () => {
  it('requires https webhook; secret is optional', () => {
    assert.equal(validateFeishuForm(emptyFeishuForm()).ok, false);
    assert.equal(validateFeishuForm({ webhookUrl: 'http://hook' }).ok, false);
    const ok = validateFeishuForm({ webhookUrl: 'https://open.feishu.cn/hook/x', secret: '' });
    assert.equal(ok.ok, true);
    assert.deepEqual(toFeishuConfig({ webhookUrl: ' https://open.feishu.cn/hook/x ', secret: '  ' }), {
      mode: 'webhook',
      webhookUrl: 'https://open.feishu.cn/hook/x',
    });
    assert.deepEqual(toFeishuConfig({ webhookUrl: 'https://open.feishu.cn/hook/x', secret: 's1' }), {
      mode: 'webhook',
      webhookUrl: 'https://open.feishu.cn/hook/x',
      secret: 's1',
    });
    assert.equal(feishuFormFromMeta({ webhook_url: 'https://open.feishu.cn/hook/x' }).webhookUrl, 'https://open.feishu.cn/hook/x');
    assert.equal(feishuFormFromMeta({ webhook_url: 'https://open.feishu.cn/hook/x' }).mode, 'webhook');
  });

  it('oauth mode requires appId/appSecret', () => {
    assert.equal(validateFeishuForm({ mode: 'app_oauth', appId: '', appSecret: '' }).ok, false);
    assert.equal(validateFeishuForm({ mode: 'app_oauth', appId: 'cli', appSecret: '' }).ok, false);
    const ok = validateFeishuForm({ mode: 'app_oauth', appId: 'cli', appSecret: 'sec' });
    assert.equal(ok.ok, true);
    assert.deepEqual(toFeishuConfig({ mode: 'app_oauth', appId: ' cli ', appSecret: ' sec ' }), {
      mode: 'app_oauth',
      appId: 'cli',
      appSecret: 'sec',
    });
    const form = feishuFormFromMeta({ mode: 'app_oauth', app_id: 'cli-1', has_app_secret: true });
    assert.equal(form.mode, 'app_oauth');
    assert.equal(form.appId, 'cli-1');
    assert.equal(form.appSecret, '');
    assert.equal(validateFeishuForm({ mode: 'app_oauth', appId: '', appSecret: '' }, 'dingtalk').ok, false);
  });
});

describe('qq form', () => {
  it('requires appId / clientSecret / groupOpenId', () => {
    assert.equal(validateQqForm(emptyQqForm()).ok, false);
    assert.equal(validateQqForm({ appId: 'a', clientSecret: '', groupOpenId: 'g' }).ok, false);
    const ok = validateQqForm({ appId: 'app', clientSecret: 'sec', groupOpenId: 'grp' });
    assert.equal(ok.ok, true);
    assert.deepEqual(toQqConfig({ appId: ' app ', clientSecret: ' sec ', groupOpenId: ' grp ' }), {
      appId: 'app',
      clientSecret: 'sec',
      groupOpenId: 'grp',
    });
    const form = qqFormFromMeta({ app_id: 'app-1', group_openid: 'g-1', has_client_secret: true });
    assert.equal(form.appId, 'app-1');
    assert.equal(form.clientSecret, '');
    assert.equal(form.groupOpenId, 'g-1');
  });
});

describe('toast helpers', () => {
  it('formats test / enabled / api error text', () => {
    assert.equal(testToastText(true, ''), '测试通知已发送');
    assert.equal(testToastText(true, 'ok'), '测试通知已发送：ok');
    assert.equal(testToastText(false, 'timeout'), '测试通知失败：timeout');
    assert.equal(testToastText(false, ''), '测试通知失败');
    assert.equal(enabledToastText(true), '已开启接收消息通知');
    assert.equal(enabledToastText(false), '已关闭接收消息通知');
    assert.equal(extractApiDetail({ message: 'boom' }), 'boom');
    assert.equal(apiErrorText({ message: '网络请求失败' }, '保存失败'), '网络请求失败');
    assert.equal(apiErrorText({ data: { detail: 'smtp 拒绝' } }, '保存失败'), 'smtp 拒绝');
    assert.equal(apiErrorText(null, '保存失败'), '保存失败');
    assert.equal(extractApiDetail({ sent: [{ error: '窗口已过期' }] }), '窗口已过期');
    assert.equal(bindStatusLabel('wait'), '等待扫码');
    assert.equal(bindStatusLabel('confirmed'), '绑定成功');
    assert.equal(bindStatusLabel('expired'), '二维码已过期，请重新绑定');
  });
});

describe('default channel + notify options', () => {
  it('treats 1/true/"1" as default flag', () => {
    assert.equal(isDefaultFlag(1), true);
    assert.equal(isDefaultFlag(true), true);
    assert.equal(isDefaultFlag('1'), true);
    assert.equal(isDefaultFlag(0), false);
    assert.equal(isDefaultFlag(false), false);
    assert.equal(isDefaultFlag(undefined), false);
  });

  it('merges is_default onto catalog cards', () => {
    const cards = mergeChannelCatalog([
      { id: 'c1', platform: 'email', enabled: 1, is_default: 1, bindings: [], config_meta: {} },
      { id: 'c2', platform: 'feishu', enabled: true, is_default: 0, bindings: [], config_meta: { webhookUrl: 'https://x' } },
    ]);
    assert.equal(cards.find((c) => c.id === 'email').isDefault, true);
    assert.equal(cards.find((c) => c.id === 'feishu').isDefault, false);
    assert.equal(cards.find((c) => c.id === 'wechat').isDefault, false);
  });

  it('maps platform ids to display names', () => {
    assert.equal(platformDisplayName('wechat'), '微信');
    assert.equal(platformDisplayName('feishu'), '飞书');
    assert.equal(platformDisplayName('dingtalk'), '钉钉');
    assert.equal(platformDisplayName('email'), '邮件');
    assert.equal(platformDisplayName('qq'), 'QQ');
    assert.equal(platformDisplayName('telegram'), 'Telegram');
    assert.equal(platformDisplayName(''), '');
  });

  it('set-default only for configured + enabled; greys current default', () => {
    const cards = mergeChannelCatalog([
      { id: 'c1', platform: 'email', enabled: true, is_default: 1, bindings: [], config_meta: {} },
      { id: 'c2', platform: 'feishu', enabled: false, is_default: 0, bindings: [], config_meta: {} },
    ]);
    const email = cards.find((c) => c.id === 'email');
    const feishu = cards.find((c) => c.id === 'feishu');
    const wechat = cards.find((c) => c.id === 'wechat');
    assert.equal(canSetAsDefault(email), true);
    assert.equal(isSetDefaultDisabled(email), true);
    assert.equal(canSetAsDefault(feishu), false);
    assert.equal(isSetDefaultDisabled(feishu), true);
    assert.equal(canSetAsDefault(wechat), false);
    const feishuOn = mergeChannelCatalog([
      { id: 'c2', platform: 'feishu', enabled: true, is_default: 0, bindings: [], config_meta: {} },
    ]).find((c) => c.id === 'feishu');
    assert.equal(canSetAsDefault(feishuOn), true);
    assert.equal(isSetDefaultDisabled(feishuOn), false);
  });

  it('dropdown options are configured + enabled platforms', () => {
    const opts = configuredNotifyOptions([
      { id: 'c1', platform: 'email', enabled: true, bindings: [], config_meta: {} },
      { id: 'c2', platform: 'wechat', enabled: true, bindings: [], config_meta: {} },
      { id: 'c3', platform: 'feishu', enabled: false, bindings: [], config_meta: {} },
      { id: 'c4', platform: 'qq', enabled: true, bindings: [{ display_name: 'g1' }], config_meta: { has_group_openid: true } },
    ]);
    assert.deepEqual(opts.map((o) => o.value), ['email', 'qq']);
    assert.deepEqual(opts.map((o) => o.label), ['邮件', 'QQ']);
    assert.equal(normalizeNotifyChannel(''), null);
    assert.equal(normalizeNotifyChannel('  Feishu  '), 'feishu');
    assert.equal(normalizeNotifyChannel(null), null);
    assert.equal(defaultChannelToastText(), '已设为默认通知渠道');
  });
});

describe('appendChannelHint / stripChannelHint', () => {
  it('appends a hint line and is idempotent', () => {
    assert.equal(appendChannelHint('', '飞书'), '（推送渠道：飞书）');
    assert.equal(appendChannelHint('每日复盘', '飞书'), '每日复盘\n（推送渠道：飞书）');
    assert.equal(
      appendChannelHint('每日复盘\n（推送渠道：飞书）', '飞书'),
      '每日复盘\n（推送渠道：飞书）',
    );
  });

  it('replaces an existing hint when the channel changes', () => {
    assert.equal(
      appendChannelHint('每日复盘\n（推送渠道：飞书）', '微信'),
      '每日复盘\n（推送渠道：微信）',
    );
  });

  it('strips the hint line when channel is cleared', () => {
    assert.equal(appendChannelHint('每日复盘\n（推送渠道：飞书）', ''), '每日复盘');
    assert.equal(stripChannelHint('每日复盘\n（推送渠道：飞书）\n'), '每日复盘');
    assert.equal(stripChannelHint('（推送渠道：邮件）'), '');
    assert.equal(appendChannelHint('每日复盘', null), '每日复盘');
  });
});
