import { useCallback, useEffect, useState } from 'react';
import AppShell from '../components/AppShell.jsx';
import { channelsApi } from '../api/client.js';
import {
  FEISHU_OAUTH_HINT,
  QQ_CREDENTIAL_HINT,
  WECHAT_QR_FALLBACK_HINT,
  WECHAT_WINDOW_HINT,
  addRecipient,
  apiErrorText,
  bindStatusLabel,
  bindingDisplayName,
  canSetAsDefault,
  channelStatus,
  channelStatusLabel,
  defaultChannelToastText,
  emailFormFromMeta,
  emptyEmailForm,
  emptyFeishuForm,
  emptyQqForm,
  enabledToastText,
  extractApiDetail,
  feishuFormFromMeta,
  isChannelConfigured,
  isSetDefaultDisabled,
  isToggleDisabled,
  mergeChannelCatalog,
  normalizeChannelList,
  qqFormFromMeta,
  removeRecipient,
  testToastText,
  toEmailConfig,
  toFeishuConfig,
  toQqConfig,
  validateEmailForm,
  validateFeishuForm,
  validateQqForm,
} from '../lib/channelUtils.js';
import '../styles/automations.css';
import '../styles/notifications.css';

const TABS = [{ id: 'notifications', label: '消息通知' }];

function PlatformIcon({ platform }) {
  const common = { width: 18, height: 18, viewBox: '0 0 18 18', fill: 'none', 'aria-hidden': true };
  if (platform === 'wechat') {
    return (
      <svg {...common} stroke="currentColor" strokeWidth="1.5">
        <path d="M4.2 8.2c0-2.2 2.2-4 5-4s5 1.8 5 4-2.2 4-5 4c-.4 0-.8 0-1.2-.1L5.2 13l.5-1.6A4.4 4.4 0 014.2 8.2z" strokeLinejoin="round" />
        <circle cx="7.4" cy="8.1" r=".6" fill="currentColor" stroke="none" />
        <circle cx="10.8" cy="8.1" r=".6" fill="currentColor" stroke="none" />
      </svg>
    );
  }
  if (platform === 'feishu') {
    return (
      <svg {...common} stroke="currentColor" strokeWidth="1.5">
        <path d="M5 4.5h8l-1.2 9H6.2L5 4.5z" strokeLinejoin="round" />
        <path d="M7 4.5V3.6A2 2 0 0111 3.6v.9" strokeLinecap="round" />
      </svg>
    );
  }
  if (platform === 'dingtalk') {
    return (
      <svg {...common} stroke="currentColor" strokeWidth="1.5">
        <path d="M9 3.2v6.2" strokeLinecap="round" />
        <path d="M6.2 6.6L9 9.4l2.8-2.8" strokeLinecap="round" strokeLinejoin="round" />
        <path d="M4.2 14.2h9.6" strokeLinecap="round" />
      </svg>
    );
  }
  if (platform === 'email') {
    return (
      <svg {...common} stroke="currentColor" strokeWidth="1.5">
        <rect x="3" y="4.5" width="12" height="9" rx="1.4" />
        <path d="M3.6 5.4L9 9.4l5.4-4" strokeLinejoin="round" />
      </svg>
    );
  }
  return (
    <svg {...common} stroke="currentColor" strokeWidth="1.5">
      <circle cx="9" cy="9" r="5.4" />
      <path d="M6.4 10.6c.8 1 1.7 1.4 2.6 1.4s1.8-.4 2.6-1.4" strokeLinecap="round" />
      <circle cx="7.2" cy="8" r=".7" fill="currentColor" stroke="none" />
      <circle cx="10.8" cy="8" r=".7" fill="currentColor" stroke="none" />
    </svg>
  );
}

function Toggle({ checked, disabled, onChange, label }) {
  return (
    <label className={`switch ntf-toggle${disabled ? ' is-disabled' : ''}`}>
      <input
        type="checkbox"
        checked={checked}
        disabled={disabled}
        aria-label={label}
        onChange={onChange}
      />
      <span className="switch-slider" />
    </label>
  );
}

function EmailForm({ form, errors, busy, onChange, onSave, onCancel }) {
  const set = (patch) => onChange({ ...form, ...patch });
  return (
    <form
      className="ntf-form"
      onSubmit={(e) => {
        e.preventDefault();
        onSave();
      }}
    >
      <div>
        <label className="field-label" htmlFor="ntf-smtp-host">SMTP 地址</label>
        <input id="ntf-smtp-host" className="input" value={form.smtpHost} onChange={(e) => set({ smtpHost: e.target.value })} required />
        {errors.smtpHost && <div className="ntf-field-error">{errors.smtpHost}</div>}
      </div>
      <div>
        <label className="field-label" htmlFor="ntf-smtp-port">SMTP 端口</label>
        <input id="ntf-smtp-port" className="input" type="number" min="1" max="65535" value={form.smtpPort} onChange={(e) => set({ smtpPort: e.target.value })} required />
        {errors.smtpPort && <div className="ntf-field-error">{errors.smtpPort}</div>}
      </div>
      <div className="ntf-switch-row">
        <label className="field-label" htmlFor="ntf-smtp-ssl">使用 SSL</label>
        <Toggle
          checked={!!form.useSSL}
          disabled={false}
          label="使用 SSL"
          onChange={() => set({ useSSL: !form.useSSL })}
        />
      </div>
      <div>
        <label className="field-label" htmlFor="ntf-from">发件地址</label>
        <input id="ntf-from" className="input" type="email" value={form.fromAddr} onChange={(e) => set({ fromAddr: e.target.value })} required />
        {errors.fromAddr && <div className="ntf-field-error">{errors.fromAddr}</div>}
      </div>
      <div>
        <label className="field-label" htmlFor="ntf-auth">授权码</label>
        <input id="ntf-auth" className="input" type="password" autoComplete="new-password" value={form.authCode} onChange={(e) => set({ authCode: e.target.value })} required />
        {errors.authCode && <div className="ntf-field-error">{errors.authCode}</div>}
      </div>
      <div>
        <div className="field-label">收件人</div>
        <div className="ntf-recipients">
          {form.recipients.map((addr, idx) => (
            <div key={`rcp-${idx}`} className="ntf-recipient">
              <input
                className="input"
                type="email"
                value={addr}
                required
                onChange={(e) => {
                  const next = form.recipients.slice();
                  next[idx] = e.target.value;
                  set({ recipients: next });
                }}
              />
              <button type="button" className="btn-ghost" onClick={() => set({ recipients: removeRecipient(form.recipients, idx) })}>
                删除
              </button>
            </div>
          ))}
        </div>
        {errors.recipients && <div className="ntf-field-error">{errors.recipients}</div>}
        <button type="button" className="btn-ghost" onClick={() => set({ recipients: addRecipient(form.recipients) })}>
          + 添加收件人
        </button>
      </div>
      <div className="ntf-actions">
        <button type="submit" className="btn-primary" disabled={busy}>{busy ? '保存中…' : '保存'}</button>
        <button type="button" className="btn-secondary" disabled={busy} onClick={onCancel}>取消</button>
      </div>
    </form>
  );
}

function FeishuForm({ form, errors, busy, platform, qr, onChange, onSave, onCancel }) {
  const set = (patch) => onChange({ ...form, ...patch });
  const isFeishu = platform === 'feishu';
  const oauth = isFeishu && form.mode === 'app_oauth';
  const qrDataUrl = String(qr?.qr_data_url || '').trim();
  const authorizeUrl = String(qr?.authorize_url || '').trim();
  const redirectUri = String(qr?.redirect_uri || '').trim();
  return (
    <form
      className="ntf-form"
      onSubmit={(e) => {
        e.preventDefault();
        onSave();
      }}
    >
      {isFeishu && (
        <div className="ntf-mode" role="group" aria-label="飞书绑定模式">
          <button
            type="button"
            className={`ntf-mode-btn${form.mode !== 'app_oauth' ? ' is-on' : ''}`}
            onClick={() => set({ mode: 'webhook' })}
          >
            Webhook
          </button>
          <button
            type="button"
            className={`ntf-mode-btn${oauth ? ' is-on' : ''}`}
            onClick={() => set({ mode: 'app_oauth' })}
          >
            扫码绑定
          </button>
        </div>
      )}
      {oauth ? (
        <>
          <p className="ntf-hint">{FEISHU_OAUTH_HINT}</p>
          <div>
            <label className="field-label" htmlFor="ntf-feishu-appid">App ID</label>
            <input id="ntf-feishu-appid" className="input" value={form.appId} onChange={(e) => set({ appId: e.target.value })} required />
            {errors.appId && <div className="ntf-field-error">{errors.appId}</div>}
          </div>
          <div>
            <label className="field-label" htmlFor="ntf-feishu-appsecret">App Secret</label>
            <input id="ntf-feishu-appsecret" className="input" type="password" autoComplete="new-password" value={form.appSecret} onChange={(e) => set({ appSecret: e.target.value })} required />
            {errors.appSecret && <div className="ntf-field-error">{errors.appSecret}</div>}
          </div>
          {qrDataUrl ? (
            <img className="ntf-qr-img" src={qrDataUrl} alt="飞书授权二维码" />
          ) : authorizeUrl ? (
            <a className="ntf-qr-link" href={authorizeUrl} target="_blank" rel="noreferrer">{authorizeUrl}</a>
          ) : null}
          {(qrDataUrl || authorizeUrl) && (
            <p className="ntf-hint">扫码授权后自动完成绑定{redirectUri ? `。回调：${redirectUri}` : ''}</p>
          )}
          {qr?.status === 'bound' && <div className="ntf-bind-status">绑定成功</div>}
        </>
      ) : (
        <>
          <div>
            <label className="field-label" htmlFor="ntf-feishu-hook">Webhook URL</label>
            <input id="ntf-feishu-hook" className="input" value={form.webhookUrl} onChange={(e) => set({ webhookUrl: e.target.value })} required />
            {errors.webhookUrl && <div className="ntf-field-error">{errors.webhookUrl}</div>}
          </div>
          <div>
            <label className="field-label" htmlFor="ntf-feishu-secret">签名密钥（可选）</label>
            <input id="ntf-feishu-secret" className="input" type="password" autoComplete="new-password" value={form.secret} onChange={(e) => set({ secret: e.target.value })} />
          </div>
        </>
      )}
      <div className="ntf-actions">
        <button type="submit" className="btn-primary" disabled={busy}>
          {busy ? '处理中…' : (oauth ? '保存并生成二维码' : '保存')}
        </button>
        <button type="button" className="btn-secondary" disabled={busy} onClick={onCancel}>取消</button>
      </div>
    </form>
  );
}

function QqForm({ form, errors, busy, onChange, onSave, onCancel }) {
  const set = (patch) => onChange({ ...form, ...patch });
  return (
    <form
      className="ntf-form"
      onSubmit={(e) => {
        e.preventDefault();
        onSave();
      }}
    >
      <p className="ntf-hint">{QQ_CREDENTIAL_HINT}</p>
      <div>
        <label className="field-label" htmlFor="ntf-qq-appid">AppID</label>
        <input id="ntf-qq-appid" className="input" value={form.appId} onChange={(e) => set({ appId: e.target.value })} required />
        {errors.appId && <div className="ntf-field-error">{errors.appId}</div>}
      </div>
      <div>
        <label className="field-label" htmlFor="ntf-qq-secret">ClientSecret</label>
        <input id="ntf-qq-secret" className="input" type="password" autoComplete="new-password" value={form.clientSecret} onChange={(e) => set({ clientSecret: e.target.value })} required />
        {errors.clientSecret && <div className="ntf-field-error">{errors.clientSecret}</div>}
      </div>
      <div>
        <label className="field-label" htmlFor="ntf-qq-group">群 openid</label>
        <input id="ntf-qq-group" className="input" value={form.groupOpenId} onChange={(e) => set({ groupOpenId: e.target.value })} required />
        {errors.groupOpenId && <div className="ntf-field-error">{errors.groupOpenId}</div>}
      </div>
      <div className="ntf-actions">
        <button type="submit" className="btn-primary" disabled={busy}>{busy ? '保存中…' : '保存'}</button>
        <button type="button" className="btn-secondary" disabled={busy} onClick={onCancel}>取消</button>
      </div>
    </form>
  );
}

function WechatBindPanel({ bind, busy, onRefresh, onClose }) {
  const qrUrl = String(bind?.qr_url || '').trim();
  const qrDataUrl = String(bind?.qr_data_url || '').trim();
  return (
    <div className="ntf-form ntf-bind">
      {bind?.error && <div className="ntf-field-error">{bind.error}</div>}
      {qrDataUrl ? (
        <img className="ntf-qr-img" src={qrDataUrl} alt="微信绑定二维码" />
      ) : qrUrl ? (
        <div className="ntf-qr-fallback">
          <div className="field-label">二维码地址</div>
          <p className="ntf-hint">{WECHAT_QR_FALLBACK_HINT}</p>
          <a className="ntf-qr-link" href={qrUrl} target="_blank" rel="noreferrer">
            {qrUrl}
          </a>
        </div>
      ) : null}
      <div className="ntf-bind-status">{bindStatusLabel(bind?.status)}</div>
      {bind?.status === 'confirmed' && bind?.displayName && (
        <p className="ntf-hint">已绑定。推送需在 30 分钟激活窗口内。</p>
      )}
      <div className="ntf-actions">
        <button type="button" className="btn-primary" disabled={busy} onClick={onRefresh}>
          {busy ? '处理中…' : bind?.status === 'expired' || bind?.error ? '重新获取' : '刷新二维码'}
        </button>
        <button type="button" className="btn-secondary" disabled={busy} onClick={onClose}>
          关闭
        </button>
      </div>
    </div>
  );
}

function ChannelCard({ item, configuring, busy, emailForm, feishuForm, qqForm, emailErrors, feishuErrors, qqErrors, bind, feishuQr, onToggle, onOpenConfig, onCloseConfig, onChangeEmail, onChangeFeishu, onChangeQq, onSave, onTest, onRefreshBind, onSetDefault }) {
  const configured = isChannelConfigured(item);
  const status = channelStatus({ configured, configuring });
  const displayName = bindingDisplayName(item);
  const badge = channelStatusLabel(status, displayName);
  const comingSoon = item.kind === 'coming_soon';

  return (
    <article className="ntf-card">
      <div className="ntf-card-top">
        <div className="ntf-card-ident">
          <span className="ntf-icon">
            <PlatformIcon platform={item.id} />
          </span>
          <div className="ntf-card-title-row">
            <h3 className="ntf-card-title">{item.name}</h3>
            {item.isDefault && <span className="ntf-default-badge">默认</span>}
          </div>
        </div>
        <span className={`ntf-badge${status === 'unconfigured' ? '' : ` is-${status}`}`}>{badge}</span>
      </div>

      {(comingSoon || item.kind === 'wechat' || item.kind === 'qq') && (
        <p className="ntf-hint">
          {item.kind === 'wechat'
            ? WECHAT_WINDOW_HINT
            : item.kind === 'qq'
              ? (item.credentialHint || QQ_CREDENTIAL_HINT)
              : item.comingSoonText}
        </p>
      )}

      {!comingSoon && !configuring && (
        <div className="ntf-actions">
          <button type="button" className="btn-secondary" onClick={onOpenConfig}>
            {item.kind === 'wechat'
              ? (configured ? '重新绑定' : '绑定微信')
              : (configured ? '修改配置' : '配置')}
          </button>
          {configured && (
            <button type="button" className="btn-secondary" disabled={busy} onClick={onTest}>
              测试通知
            </button>
          )}
          {canSetAsDefault(item) && (
            <button
              type="button"
              className="btn-ghost ntf-default-btn"
              disabled={isSetDefaultDisabled(item) || busy}
              onClick={onSetDefault}
            >
              设为默认
            </button>
          )}
        </div>
      )}

      {item.kind === 'email' && configuring && (
        <EmailForm
          form={emailForm}
          errors={emailErrors}
          busy={busy}
          onChange={onChangeEmail}
          onSave={onSave}
          onCancel={onCloseConfig}
        />
      )}
      {item.kind === 'webhook' && configuring && (
        <FeishuForm
          form={feishuForm}
          errors={feishuErrors}
          busy={busy}
          platform={item.id}
          qr={item.id === 'feishu' ? feishuQr : null}
          onChange={onChangeFeishu}
          onSave={onSave}
          onCancel={onCloseConfig}
        />
      )}
      {item.kind === 'qq' && configuring && (
        <QqForm
          form={qqForm}
          errors={qqErrors}
          busy={busy}
          onChange={onChangeQq}
          onSave={onSave}
          onCancel={onCloseConfig}
        />
      )}
      {item.kind === 'wechat' && configuring && (
        <WechatBindPanel
          bind={bind}
          busy={busy}
          onRefresh={onRefreshBind}
          onClose={onCloseConfig}
        />
      )}

      <div className="ntf-notify">
        <div className="ntf-notify-copy">
          <div className="setting-name">接收消息通知</div>
          <div className="setting-desc">{configured ? '开启后接收自动化任务通知' : '请先完成配置'}</div>
        </div>
        <Toggle
          checked={!!item.enabled}
          disabled={isToggleDisabled(item) || busy}
          label={`${item.name}接收消息通知`}
          onChange={onToggle}
        />
      </div>
    </article>
  );
}

export default function Settings() {
  const [tab, setTab] = useState('notifications');
  const [rows, setRows] = useState([]);
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [toast, setToast] = useState('');
  const [openId, setOpenId] = useState(null);
  const [busyId, setBusyId] = useState('');
  const [emailForm, setEmailForm] = useState(emptyEmailForm());
  const [feishuForm, setFeishuForm] = useState(emptyFeishuForm());
  const [qqForm, setQqForm] = useState(emptyQqForm());
  const [emailErrors, setEmailErrors] = useState({});
  const [feishuErrors, setFeishuErrors] = useState({});
  const [qqErrors, setQqErrors] = useState({});
  const [bindState, setBindState] = useState({ status: '', qr_url: '', qr_data_url: '', session: '', error: '', channelId: null, displayName: '' });
  const [feishuQr, setFeishuQr] = useState({ authorize_url: '', qr_data_url: '', redirect_uri: '', status: '' });
  const [feishuPoll, setFeishuPoll] = useState({ channelId: null, status: '' });

  const showToast = (text) => {
    setToast(text);
    window.setTimeout(() => setToast(''), 3200);
  };

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const data = await channelsApi.list();
      setRows(normalizeChannelList(data));
      setError('');
    } catch (err) {
      setRows([]);
      setError(apiErrorText(err, '渠道加载失败'));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const flag = params.get('feishu');
    if (flag === 'bound') showToast('绑定成功');
    else if (flag === 'failed') {
      const err = params.get('err');
      showToast(err ? `绑定失败（${err}）` : '绑定失败');
    }
    if (flag) {
      const url = new URL(window.location.href);
      url.searchParams.delete('feishu');
      url.searchParams.delete('err');
      window.history.replaceState({}, '', `${url.pathname}${url.search}`);
    }
  }, []);

  useEffect(() => {
    if (!bindState.channelId || !['wait', 'scaned'].includes(bindState.status)) return undefined;
    const timer = window.setInterval(async () => {
      try {
        const data = await channelsApi.bindStatus(bindState.channelId);
        const next = String(data?.status || '');
        setBindState((prev) => ({
          ...prev,
          status: next || prev.status,
          displayName: data?.display_name || prev.displayName,
          qr_url: data?.qr_url || prev.qr_url,
          qr_data_url: next === 'confirmed' ? '' : (data?.qr_data_url || prev.qr_data_url),
        }));
        if (next === 'confirmed') {
          showToast('微信已绑定');
          load();
        }
      } catch {
        // 轮询失败不打断，下一次再试
      }
    }, 2000);
    return () => window.clearInterval(timer);
  }, [bindState.channelId, bindState.status, load]);

  useEffect(() => {
    if (!feishuPoll.channelId || feishuPoll.status !== 'polling') return undefined;
    let n = 0;
    const timer = window.setInterval(async () => {
      n += 1;
      try {
        const data = await channelsApi.bindStatus(feishuPoll.channelId);
        if (String(data?.status || '') === 'bound') {
          const boundOpenId = data?.platform_user_id || 'open_id';
          showToast(`绑定成功（${boundOpenId}）`);
          setFeishuQr((prev) => ({ ...prev, status: 'bound' }));
          setFeishuPoll({ channelId: null, status: '' });
          load();
          return;
        }
      } catch {
        // 轮询失败不打断
      }
      if (n >= 20) setFeishuPoll({ channelId: null, status: '' });
    }, 3000);
    return () => window.clearInterval(timer);
  }, [feishuPoll.channelId, feishuPoll.status, load]);

  const cards = mergeChannelCatalog(rows);

  const startWechatBind = async (item) => {
    setBindState({ status: 'loading', qr_url: '', qr_data_url: '', session: '', error: '', channelId: item.channelId, displayName: '' });
    setBusyId(item.id);
    try {
      let channelId = item.channelId;
      if (!channelId) {
        const created = await channelsApi.create({ platform: 'wechat', config: {} });
        channelId = created.id;
        await load();
      }
      const started = await channelsApi.bindStart(channelId);
      setBindState({
        status: 'wait',
        qr_url: started.qr_url || '',
        qr_data_url: started.qr_data_url || '',
        session: started.session || '',
        error: '',
        channelId,
        displayName: '',
      });
    } catch (err) {
      setBindState({
        status: 'error',
        qr_url: '',
        qr_data_url: '',
        session: '',
        error: apiErrorText(err, '绑定启动失败'),
        channelId: item.channelId,
        displayName: '',
      });
    } finally {
      setBusyId('');
    }
  };

  const openConfig = (item) => {
    setOpenId(item.id);
    setEmailErrors({});
    setFeishuErrors({});
    setQqErrors({});
    if (item.kind === 'email') setEmailForm(emailFormFromMeta(item.config_meta));
    if (item.kind === 'webhook') {
      setFeishuForm(feishuFormFromMeta(item.config_meta));
      setFeishuQr({ authorize_url: '', qr_data_url: '', redirect_uri: '', status: '' });
      setFeishuPoll({ channelId: null, status: '' });
    }
    if (item.kind === 'qq') setQqForm(qqFormFromMeta(item.config_meta));
    if (item.kind === 'wechat') startWechatBind(item);
  };

  const saveChannel = async (item) => {
    let config;
    if (item.kind === 'email') {
      const result = validateEmailForm(emailForm);
      setEmailErrors(result.errors);
      if (!result.ok) return;
      config = toEmailConfig(emailForm);
    } else if (item.kind === 'webhook') {
      const result = validateFeishuForm(feishuForm, item.id);
      setFeishuErrors(result.errors);
      if (!result.ok) return;
      config = toFeishuConfig(feishuForm, item.id);
    } else if (item.kind === 'qq') {
      const result = validateQqForm(qqForm);
      setQqErrors(result.errors);
      if (!result.ok) return;
      config = toQqConfig(qqForm);
    } else {
      return;
    }

    setBusyId(item.id);
    try {
      let channelId = item.channelId;
      if (channelId) {
        await channelsApi.update(channelId, { config });
      } else {
        const created = await channelsApi.create({ platform: item.id, config });
        channelId = created.id;
      }
      if (item.id === 'feishu' && config.mode === 'app_oauth' && channelId) {
        const started = await channelsApi.bindStart(channelId);
        setFeishuQr({
          authorize_url: started.authorize_url || '',
          qr_data_url: started.qr_data_url || '',
          redirect_uri: started.redirect_uri || '',
          status: 'ready',
        });
        setFeishuPoll({ channelId, status: 'polling' });
        showToast('请使用飞书扫码授权');
        await load();
        return;
      }
      setOpenId(null);
      showToast('配置已保存');
      await load();
    } catch (err) {
      showToast(apiErrorText(err, '保存失败'));
    } finally {
      setBusyId('');
    }
  };

  const toggleEnabled = async (item) => {
    if (isToggleDisabled(item)) {
      if (item.kind !== 'coming_soon') openConfig(item);
      else showToast('该通道即将上线，请先完成配置');
      return;
    }
    const next = !item.enabled;
    setBusyId(item.id);
    try {
      await channelsApi.update(item.channelId, { enabled: next });
      showToast(enabledToastText(next));
      await load();
    } catch (err) {
      showToast(apiErrorText(err, '开关更新失败'));
    } finally {
      setBusyId('');
    }
  };

  const testChannel = async (item) => {
    if (!item.channelId) return;
    setBusyId(item.id);
    try {
      const data = await channelsApi.test(item.channelId);
      showToast(testToastText(true, extractApiDetail(data)));
    } catch (err) {
      showToast(testToastText(false, apiErrorText(err, '')));
    } finally {
      setBusyId('');
    }
  };

  const setDefaultChannel = async (item) => {
    if (isSetDefaultDisabled(item) || !item.channelId) return;
    setBusyId(item.id);
    try {
      await channelsApi.update(item.channelId, { is_default: true });
      showToast(defaultChannelToastText());
      await load();
    } catch (err) {
      showToast(apiErrorText(err, '设为默认失败'));
    } finally {
      setBusyId('');
    }
  };

  return (
    <AppShell>
      <div className="page-wrap ntf-page">
        <h1 className="page-title">设置</h1>
        <p className="page-sub">管理账号相关选项。消息通知用于接收自动化任务推送。</p>

        <div className="auto-tabs ntf-tabs">
          {TABS.map((t) => (
            <button
              key={t.id}
              type="button"
              className={`auto-tab${tab === t.id ? ' is-on' : ''}`}
              onClick={() => setTab(t.id)}
            >
              {t.label}
            </button>
          ))}
        </div>

        {tab === 'notifications' && (
          <>
            {error && <div className="sample-note ntf-load-error">{error}</div>}
            {loading && <p className="page-sub ntf-load-error">加载通道中…</p>}
            <div className="ntf-grid">
              {cards.map((item) => (
                <ChannelCard
                  key={item.id}
                  item={item}
                  configuring={openId === item.id}
                  busy={busyId === item.id}
                  emailForm={emailForm}
                  feishuForm={feishuForm}
                  qqForm={qqForm}
                  emailErrors={emailErrors}
                  feishuErrors={feishuErrors}
                  qqErrors={qqErrors}
                  bind={bindState}
                  feishuQr={feishuQr}
                  onToggle={() => toggleEnabled(item)}
                  onOpenConfig={() => openConfig(item)}
                  onCloseConfig={() => {
                    setOpenId(null);
                    setBindState({ status: '', qr_url: '', qr_data_url: '', session: '', error: '', channelId: null, displayName: '' });
                    setFeishuQr({ authorize_url: '', qr_data_url: '', redirect_uri: '', status: '' });
                    setFeishuPoll({ channelId: null, status: '' });
                  }}
                  onChangeEmail={setEmailForm}
                  onChangeFeishu={setFeishuForm}
                  onChangeQq={setQqForm}
                  onSave={() => saveChannel(item)}
                  onTest={() => testChannel(item)}
                  onRefreshBind={() => startWechatBind(item)}
                  onSetDefault={() => setDefaultChannel(item)}
                />
              ))}
            </div>
          </>
        )}
      </div>
      {toast && <div className="auto-toast">{toast}</div>}
    </AppShell>
  );
}
