import { useCallback, useEffect, useState } from 'react';
import { useLocation } from 'react-router-dom';
import AppShell from '../components/AppShell.jsx';
import ConfirmDialog from '../components/ConfirmDialog.jsx';
import ChannelClaimCode from '../components/ChannelClaimCode.jsx';
import { channelsApi, readCachedUser, sharesApi, userApi } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';
import { isShareActive, normalizeShareList } from '../lib/shareLogic.js';
import { formatUserTime, resolveUserTimezone } from '../lib/time.js';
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

const TABS = [
  { id: 'notifications', labelKey: 'settings.notifications' },
  { id: 'persona', labelKey: 'settings.persona' },
  { id: 'shares', labelKey: 'settings.shares' },
  { id: 'claim-code', labelKey: 'settings.claimCode.title' },
];

function personaFromUser(user) {
  const value = user?.preferences?.agent_persona;
  return typeof value === 'string' ? value : '';
}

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
  if (platform === 'telegram') {
    return (
      <svg {...common} stroke="currentColor" strokeWidth="1.5">
        <path d="M3.2 8.6l11.4-4.6-2.8 10.4-3.4-3.2-3.2 1.6.8-3.6 6.4-5.4z" strokeLinejoin="round" />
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
  const { t } = useTranslation();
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
        <label className="field-label" htmlFor="ntf-smtp-host">{t('settings.smtpHost')}</label>
        <input id="ntf-smtp-host" className="input" value={form.smtpHost} onChange={(e) => set({ smtpHost: e.target.value })} required />
        {errors.smtpHost && <div className="ntf-field-error">{errors.smtpHost}</div>}
      </div>
      <div>
        <label className="field-label" htmlFor="ntf-smtp-port">{t('settings.smtpPort')}</label>
        <input id="ntf-smtp-port" className="input" type="number" min="1" max="65535" value={form.smtpPort} onChange={(e) => set({ smtpPort: e.target.value })} required />
        {errors.smtpPort && <div className="ntf-field-error">{errors.smtpPort}</div>}
      </div>
      <div className="ntf-switch-row">
        <label className="field-label" htmlFor="ntf-smtp-ssl">{t('settings.useSsl')}</label>
        <Toggle
          checked={!!form.useSSL}
          disabled={false}
          label={t('settings.useSsl')}
          onChange={() => set({ useSSL: !form.useSSL })}
        />
      </div>
      <div>
        <label className="field-label" htmlFor="ntf-from">{t('settings.fromAddress')}</label>
        <input id="ntf-from" className="input" type="email" value={form.fromAddr} onChange={(e) => set({ fromAddr: e.target.value })} required />
        {errors.fromAddr && <div className="ntf-field-error">{errors.fromAddr}</div>}
      </div>
      <div>
        <label className="field-label" htmlFor="ntf-auth">{t('settings.authCode')}</label>
        <input id="ntf-auth" className="input" type="password" autoComplete="new-password" value={form.authCode} onChange={(e) => set({ authCode: e.target.value })} required />
        {errors.authCode && <div className="ntf-field-error">{errors.authCode}</div>}
      </div>
      <div>
        <div className="field-label">{t('settings.recipients')}</div>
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
                {t('common.delete')}
              </button>
            </div>
          ))}
        </div>
        {errors.recipients && <div className="ntf-field-error">{errors.recipients}</div>}
        <button type="button" className="btn-ghost" onClick={() => set({ recipients: addRecipient(form.recipients) })}>
          + {t('settings.addRecipient')}
        </button>
      </div>
      <div className="ntf-actions">
        <button type="submit" className="btn-primary" disabled={busy}>{busy ? t('common.saving') : t('common.save')}</button>
        <button type="button" className="btn-secondary" disabled={busy} onClick={onCancel}>{t('common.cancel')}</button>
      </div>
    </form>
  );
}

function FeishuForm({ form, errors, busy, platform, qr, onChange, onSave, onCancel }) {
  const { t } = useTranslation();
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
        <div className="ntf-mode" role="group" aria-label={t('settings.bindMode')}>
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
            {t('settings.scanBind')}
          </button>
        </div>
      )}
      {oauth ? (
        <>
          <p className="ntf-hint">{t('settings.feishuOauthHint')}</p>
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
            <img className="ntf-qr-img" src={qrDataUrl} alt={t('settings.feishuQrAlt')} />
          ) : authorizeUrl ? (
            <a className="ntf-qr-link" href={authorizeUrl} target="_blank" rel="noreferrer">{authorizeUrl}</a>
          ) : null}
          {(qrDataUrl || authorizeUrl) && (
            <p className="ntf-hint">{t('settings.qrHint')}{redirectUri ? ` ${t('settings.callback')}: ${redirectUri}` : ''}</p>
          )}
          {qr?.status === 'bound' && <div className="ntf-bind-status">{t('settings.bound')}</div>}
        </>
      ) : (
        <>
          <div>
            <label className="field-label" htmlFor="ntf-feishu-hook">Webhook URL</label>
            <input id="ntf-feishu-hook" className="input" value={form.webhookUrl} onChange={(e) => set({ webhookUrl: e.target.value })} required />
            {errors.webhookUrl && <div className="ntf-field-error">{errors.webhookUrl}</div>}
          </div>
          <div>
            <label className="field-label" htmlFor="ntf-feishu-secret">{t('settings.optionalSecret')}</label>
            <input id="ntf-feishu-secret" className="input" type="password" autoComplete="new-password" value={form.secret} onChange={(e) => set({ secret: e.target.value })} />
          </div>
        </>
      )}
      <div className="ntf-actions">
        <button type="submit" className="btn-primary" disabled={busy}>
          {busy ? t('settings.processing') : (oauth ? t('settings.saveAndQr') : t('common.save'))}
        </button>
        <button type="button" className="btn-secondary" disabled={busy} onClick={onCancel}>{t('common.cancel')}</button>
      </div>
    </form>
  );
}

function QqForm({ form, errors, busy, onChange, onSave, onCancel }) {
  const { t } = useTranslation();
  const set = (patch) => onChange({ ...form, ...patch });
  return (
    <form
      className="ntf-form"
      onSubmit={(e) => {
        e.preventDefault();
        onSave();
      }}
    >
      <p className="ntf-hint">{t('settings.qqCredentialHint')}</p>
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
        <label className="field-label" htmlFor="ntf-qq-group">{t('settings.groupOpenId')}</label>
        <input id="ntf-qq-group" className="input" value={form.groupOpenId} onChange={(e) => set({ groupOpenId: e.target.value })} required />
        {errors.groupOpenId && <div className="ntf-field-error">{errors.groupOpenId}</div>}
      </div>
      <div className="ntf-actions">
        <button type="submit" className="btn-primary" disabled={busy}>{busy ? t('common.saving') : t('common.save')}</button>
        <button type="button" className="btn-secondary" disabled={busy} onClick={onCancel}>{t('common.cancel')}</button>
      </div>
    </form>
  );
}

function WechatBindPanel({ bind, busy, onRefresh, onClose }) {
  const { t } = useTranslation();
  const qrUrl = String(bind?.qr_url || '').trim();
  const qrDataUrl = String(bind?.qr_data_url || '').trim();
  return (
    <div className="ntf-form ntf-bind">
      {bind?.error && <div className="ntf-field-error">{bind.error}</div>}
      {qrDataUrl ? (
        <img className="ntf-qr-img" src={qrDataUrl} alt={t('settings.wechatQrAlt')} />
      ) : qrUrl ? (
        <div className="ntf-qr-fallback">
          <div className="field-label">{t('settings.qrAddress')}</div>
          <p className="ntf-hint">{t('settings.wechatQrFallbackHint')}</p>
          <a className="ntf-qr-link" href={qrUrl} target="_blank" rel="noreferrer">
            {qrUrl}
          </a>
        </div>
      ) : null}
      <div className="ntf-bind-status">{bindStatusLabel(bind?.status, t)}</div>
      {bind?.status === 'confirmed' && bind?.displayName && (
        <p className="ntf-hint">{t('settings.wechatBoundHint')}</p>
      )}
      <div className="ntf-actions">
        <button type="button" className="btn-primary" disabled={busy} onClick={onRefresh}>
          {busy ? t('settings.processing') : bind?.status === 'expired' || bind?.error ? t('settings.getQrAgain') : t('settings.refreshQr')}
        </button>
        <button type="button" className="btn-secondary" disabled={busy} onClick={onClose}>
          {t('common.close')}
        </button>
      </div>
    </div>
  );
}

function TelegramConnectPanel({ state, busy, tokenValue, onTokenChange, onStart, onClose }) {
  const { t } = useTranslation();
  const deeplink = String(state?.deeplink || '').trim();
  const statusText = state?.status === 'confirmed'
    ? t('settings.telegramConnectConfirmed')
    : state?.status === 'error'
      ? (state?.error || t('settings.telegramConnectFailed'))
      : state?.status === 'wait'
        ? t('settings.telegramConnectWait')
        : '';
  return (
    <div className="ntf-form ntf-bind">
      {state?.error && state?.status !== 'error' && <div className="ntf-field-error">{state.error}</div>}
      <div>
        <label className="field-label" htmlFor="ntf-telegram-token">{t('settings.telegramTokenLabel')}</label>
        <input
          id="ntf-telegram-token"
          className="input"
          type="text"
          placeholder={t('settings.telegramTokenPlaceholder')}
          value={tokenValue}
          onChange={(e) => onTokenChange(e.target.value)}
        />
      </div>
      {deeplink ? (
        <p className="ntf-hint">
          {t('settings.telegramBotLinkLabel')}
          <a className="ntf-qr-link" href={deeplink} target="_blank" rel="noreferrer">
            {deeplink}
          </a>
        </p>
      ) : null}
      {statusText ? <div className="ntf-bind-status">{statusText}</div> : null}
      <div className="ntf-actions">
        <button type="button" className="btn-primary" disabled={busy} onClick={onStart}>
          {busy ? t('settings.processing') : t('settings.telegramConnectStart')}
        </button>
        <button type="button" className="btn-secondary" disabled={busy} onClick={onClose}>
          {t('common.close')}
        </button>
      </div>
    </div>
  );
}

function ScanConnectPanel({ bind, busy, onRefresh, onClose, prefix = 'qq' }) {
  const { t } = useTranslation();
  const qrUrl = String(bind?.qr_url || '').trim();
  const qrDataUrl = String(bind?.qr_data_url || '').trim();
  const failed = ['expired', 'error', 'denied'].includes(String(bind?.status || ''));
  const statusText = bind?.status === 'confirmed'
    ? t(`settings.${prefix}ConnectConfirmed`)
    : failed
      ? t(`settings.${prefix}ConnectExpired`)
      : t(`settings.${prefix}ConnectWait`);
  return (
    <div className="ntf-form ntf-bind">
      {bind?.error && <div className="ntf-field-error">{bind.error}</div>}
      {qrDataUrl ? (
        <img className="ntf-qr-img" src={qrDataUrl} alt={t(`settings.${prefix}QrAlt`)} />
      ) : qrUrl ? (
        <div className="ntf-qr-fallback">
          <div className="field-label">{t('settings.qrAddress')}</div>
          <a className="ntf-qr-link" href={qrUrl} target="_blank" rel="noreferrer">
            {qrUrl}
          </a>
        </div>
      ) : null}
      <div className="ntf-bind-status">{statusText}</div>
      <p className="ntf-hint">{t(`settings.${prefix}ConnectHint`)}</p>
      <div className="ntf-actions">
        <button type="button" className="btn-primary" disabled={busy} onClick={onRefresh}>
          {busy ? t('settings.processing') : failed ? t('settings.getQrAgain') : t('settings.refreshQr')}
        </button>
        <button type="button" className="btn-secondary" disabled={busy} onClick={onClose}>
          {t('common.close')}
        </button>
      </div>
    </div>
  );
}

function ChannelCard({ item, configuring, busy, emailForm, feishuForm, qqForm, emailErrors, feishuErrors, qqErrors, bind, feishuQr, qqBind, feishuConnect, telegramConnect, telegramToken, onToggle, onOpenConfig, onCloseConfig, onChangeEmail, onChangeFeishu, onChangeQq, onSave, onTest, onRefreshBind, onQqConnect, onQqConnectClose, onFeishuConnect, onFeishuConnectClose, onTelegramConnect, onTelegramTokenChange, onTelegramConnectStart, onTelegramConnectClose, onSetDefault }) {
  const { t } = useTranslation();
  const configured = isChannelConfigured(item);
  const status = channelStatus({ configured, configuring });
  const displayName = bindingDisplayName(item);
  const badge = channelStatusLabel(status, displayName, t);
  const comingSoon = item.kind === 'coming_soon';
  const name = t(`settings.platform.${item.id}`);

  return (
    <article className="ntf-card">
      <div className="ntf-card-top">
        <div className="ntf-card-ident">
          <span className="ntf-icon">
            <PlatformIcon platform={item.id} />
          </span>
          <div className="ntf-card-title-row">
            <h3 className="ntf-card-title">{name}</h3>
            {item.isDefault && <span className="ntf-default-badge">{t('common.default')}</span>}
          </div>
        </div>
        <span className={`ntf-badge${status === 'unconfigured' ? '' : ` is-${status}`}`}>{badge}</span>
      </div>

      {(comingSoon || item.kind === 'wechat' || item.kind === 'qq' || item.id === 'feishu' || item.kind === 'telegram' || item.kind === 'email' || item.id === 'dingtalk') && (
        <p className="ntf-hint">
          {item.kind === 'wechat'
            ? t('settings.wechatWindowHint')
            : item.kind === 'qq'
              ? t('settings.qqCredentialHint')
              : item.kind === 'email'
                ? t('settings.emailCredentialHint')
                : item.id === 'feishu'
                  ? t('settings.feishuCredentialHint')
                  : item.id === 'dingtalk'
                    ? t('settings.dingtalkCredentialHint')
                    : item.kind === 'telegram'
                      ? t('settings.telegramCredentialHint')
                      : item.comingSoonText}
        </p>
      )}

      {!comingSoon && !configuring && (
        <div className="ntf-actions">
          {item.kind === 'qq' && (
            <button type="button" className="btn-secondary" disabled={busy} onClick={onQqConnect}>
              {t('settings.qqConnect')}
            </button>
          )}
          {item.id === 'feishu' && (
            <button type="button" className="btn-secondary" disabled={busy} onClick={onFeishuConnect}>
              {t('settings.feishuConnect')}
            </button>
          )}
          {item.kind === 'telegram' && (
            <button type="button" className="btn-secondary" disabled={busy} onClick={onTelegramConnect}>
              {t('settings.telegramConnect')}
            </button>
          )}
          <button type="button" className="btn-secondary" onClick={onOpenConfig}>
            {item.kind === 'wechat'
              ? (configured ? t('settings.rebind') : t('settings.bindWechat'))
              : (configured ? t('settings.editConfiguration') : t('settings.configure'))}
          </button>
          {configured && (
            <button type="button" className="btn-secondary" disabled={busy} onClick={onTest}>
              {t('settings.test')}
            </button>
          )}
          {canSetAsDefault(item) && (
            <button
              type="button"
              className="btn-ghost ntf-default-btn"
              disabled={isSetDefaultDisabled(item) || busy}
              onClick={onSetDefault}
            >
              {t('settings.setDefault')}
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
      {item.kind === 'qq' && !configuring && qqBind?.channelId && qqBind.channelId === item.channelId && (
        <ScanConnectPanel bind={qqBind} busy={busy} onRefresh={onQqConnect} onClose={onQqConnectClose} prefix="qq" />
      )}
      {item.id === 'feishu' && !configuring && feishuConnect?.channelId && feishuConnect.channelId === item.channelId && (
        <ScanConnectPanel
          bind={feishuConnect}
          busy={busy}
          onRefresh={onFeishuConnect}
          onClose={onFeishuConnectClose}
          prefix="feishu"
        />
      )}
      {item.kind === 'telegram' && !configuring && telegramConnect?.channelId && telegramConnect.channelId === item.channelId && (
        <TelegramConnectPanel
          state={telegramConnect}
          busy={busy}
          tokenValue={telegramToken}
          onTokenChange={onTelegramTokenChange}
          onStart={onTelegramConnectStart}
          onClose={onTelegramConnectClose}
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
          <div className="setting-name">{t('settings.receiveNotifications')}</div>
          <div className="setting-desc">{configured ? t('settings.receiveNotificationsHint') : t('settings.configureFirst')}</div>
        </div>
        <Toggle
          checked={!!item.enabled}
          disabled={isToggleDisabled(item) || busy}
          label={`${name} ${t('settings.receiveNotifications')}`}
          onChange={onToggle}
        />
      </div>
    </article>
  );
}

export default function Settings() {
  const { t, language } = useTranslation();
  const location = useLocation();
  const [tab, setTab] = useState(() => location.hash === '#claim-code' ? 'claim-code' : 'notifications');
  useEffect(() => {
    if (location.hash === '#claim-code') setTab('claim-code');
  }, [location]);
  const [persona, setPersona] = useState(() => personaFromUser(readCachedUser()));
  const [personaLoading, setPersonaLoading] = useState(false);
  const [personaSaving, setPersonaSaving] = useState(false);
  const [personaError, setPersonaError] = useState('');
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
  const [qqBind, setQqBind] = useState({ status: '', qr_url: '', qr_data_url: '', error: '', channelId: null, appId: '' });
  const [feishuConnect, setFeishuConnect] = useState({ status: '', qr_url: '', qr_data_url: '', error: '', channelId: null });
  const [telegramConnect, setTelegramConnect] = useState({
    status: '',
    bot_username: '',
    deeplink: '',
    chat_id: '',
    display_name: '',
    error: '',
    channelId: null,
  });
  const [telegramToken, setTelegramToken] = useState('');
  const [feishuQr, setFeishuQr] = useState({ authorize_url: '', qr_data_url: '', redirect_uri: '', status: '' });
  const [feishuPoll, setFeishuPoll] = useState({ channelId: null, status: '' });
  const [shares, setShares] = useState([]);
  const [sharesLoading, setSharesLoading] = useState(false);
  const [sharesError, setSharesError] = useState('');
  const [closingShare, setClosingShare] = useState(null);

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
      setError(apiErrorText(err, t('settings.loadFailed')));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    load();
  }, [load]);

  const loadShares = useCallback(async () => {
    setSharesLoading(true);
    try {
      const data = await sharesApi.list();
      setShares(normalizeShareList(data));
      setSharesError('');
    } catch (err) {
      setShares([]);
      setSharesError(apiErrorText(err, t('settings.sharesLoadFailed')));
    } finally {
      setSharesLoading(false);
    }
  }, [t]);

  useEffect(() => {
    if (tab === 'shares') loadShares();
  }, [tab, loadShares]);

  useEffect(() => {
    let cancelled = false;
    setPersonaLoading(true);
    userApi.me()
      .then((user) => {
        if (!cancelled) {
          setPersona(personaFromUser(user));
          setPersonaError('');
        }
      })
      .catch((err) => {
        if (!cancelled) setPersonaError(apiErrorText(err, t('settings.personaLoadFailed')));
      })
      .finally(() => {
        if (!cancelled) setPersonaLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [t]);

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const flag = params.get('feishu');
    if (flag === 'bound') showToast(t('settings.bound'));
    else if (flag === 'failed') {
      const err = params.get('err');
      showToast(err ? t('settings.bindFailedWithReason', { reason: err }) : t('settings.bindFailed'));
    }
    if (flag) {
      const url = new URL(window.location.href);
      url.searchParams.delete('feishu');
      url.searchParams.delete('err');
      window.history.replaceState({}, '', `${url.pathname}${url.search}`);
    }
  }, [t]);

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
          showToast(t('settings.wechatBound'));
          load();
        }
      } catch {
        // 轮询失败不打断，下一次再试
      }
    }, 2000);
    return () => window.clearInterval(timer);
  }, [bindState.channelId, bindState.status, load, t]);

  useEffect(() => {
    if (!qqBind.channelId || qqBind.status !== 'wait') return undefined;
    const timer = window.setInterval(async () => {
      try {
        const data = await channelsApi.qqConnectStatus(qqBind.channelId);
        const next = String(data?.status || '');
        setQqBind((prev) => ({
          ...prev,
          status: next || prev.status,
          appId: data?.app_id || prev.appId,
          qr_data_url: next === 'confirmed' ? '' : prev.qr_data_url,
        }));
        if (next === 'confirmed') {
          showToast(t('settings.qqConnectConfirmed'));
          load();
        }
      } catch {
        // 轮询失败不打断，下一次再试
      }
    }, 2000);
    return () => window.clearInterval(timer);
  }, [qqBind.channelId, qqBind.status, load, t]);

  useEffect(() => {
    if (!feishuConnect.channelId || feishuConnect.status !== 'wait') return undefined;
    const timer = window.setInterval(async () => {
      try {
        const data = await channelsApi.feishuConnectStatus(feishuConnect.channelId);
        const next = String(data?.status || '');
        setFeishuConnect((prev) => ({
          ...prev,
          status: next || prev.status,
          qr_data_url: next === 'confirmed' ? '' : prev.qr_data_url,
        }));
        if (next === 'confirmed') {
          showToast(t('settings.feishuConnectConfirmed'));
          load();
        }
      } catch {
        // 轮询失败不打断，下一次再试
      }
    }, 5000);
    return () => window.clearInterval(timer);
  }, [feishuConnect.channelId, feishuConnect.status, load, t]);

  useEffect(() => {
    if (!telegramConnect.channelId || telegramConnect.status !== 'wait') return undefined;
    const timer = window.setInterval(async () => {
      try {
        const data = await channelsApi.telegramConnectStatus(telegramConnect.channelId);
        const next = String(data?.status || '');
        if (next === 'confirmed') {
          setTelegramConnect((prev) => ({
            ...prev,
            status: 'confirmed',
            chat_id: data?.chat_id || prev.chat_id,
            display_name: data?.display_name || prev.display_name,
          }));
          showToast(t('settings.telegramConnectConfirmed'));
          load();
        } else if (next === 'error') {
          setTelegramConnect((prev) => ({
            ...prev,
            status: 'error',
            error: data?.message || prev.error || t('settings.telegramConnectFailed'),
          }));
        }
      } catch {
        // 轮询失败不打断，下一次再试
      }
    }, 3000);
    return () => window.clearInterval(timer);
  }, [telegramConnect.channelId, telegramConnect.status, load, t]);

  useEffect(() => {
    if (!feishuPoll.channelId || feishuPoll.status !== 'polling') return undefined;
    let n = 0;
    const timer = window.setInterval(async () => {
      n += 1;
      try {
        const data = await channelsApi.bindStatus(feishuPoll.channelId);
        if (String(data?.status || '') === 'bound') {
          const boundOpenId = data?.platform_user_id || 'open_id';
          showToast(t('settings.bindSuccessWithId', { id: boundOpenId }));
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
  }, [feishuPoll.channelId, feishuPoll.status, load, t]);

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
        error: apiErrorText(err, t('settings.bindStartFailed')),
        channelId: item.channelId,
        displayName: '',
      });
    } finally {
      setBusyId('');
    }
  };

  const startQqConnect = async (item) => {
    setQqBind({ status: 'loading', qr_url: '', qr_data_url: '', error: '', channelId: item.channelId, appId: '' });
    setBusyId(item.id);
    try {
      let channelId = item.channelId;
      if (!channelId) {
        const created = await channelsApi.create({ platform: 'qq', config: {} });
        channelId = created.id;
        await load();
      }
      const started = await channelsApi.qqConnectStart(channelId);
      setQqBind({
        status: 'wait',
        qr_url: started.qr_url || '',
        qr_data_url: started.qr_data_url || '',
        error: '',
        channelId,
        appId: '',
      });
    } catch (err) {
      setQqBind({
        status: 'error',
        qr_url: '',
        qr_data_url: '',
        error: apiErrorText(err, t('settings.qqConnectFailed')),
        channelId: item.channelId,
        appId: '',
      });
    } finally {
      setBusyId('');
    }
  };

  const startFeishuConnect = async (item) => {
    setFeishuConnect({ status: 'loading', qr_url: '', qr_data_url: '', error: '', channelId: item.channelId });
    setBusyId(item.id);
    try {
      let channelId = item.channelId;
      if (!channelId) {
        const created = await channelsApi.create({ platform: 'feishu', config: {} });
        channelId = created.id;
        await load();
      }
      const started = await channelsApi.feishuConnectStart(channelId);
      setFeishuConnect({
        status: 'wait',
        qr_url: started.qr_url || '',
        qr_data_url: started.qr_data_url || '',
        error: '',
        channelId,
      });
    } catch (err) {
      setFeishuConnect({
        status: 'error',
        qr_url: '',
        qr_data_url: '',
        error: apiErrorText(err, t('settings.feishuConnectFailed')),
        channelId: item.channelId,
      });
    } finally {
      setBusyId('');
    }
  };

  const emptyTelegramConnect = (channelId = null) => ({
    status: '',
    bot_username: '',
    deeplink: '',
    chat_id: '',
    display_name: '',
    error: '',
    channelId,
  });

  const openTelegramConnect = async (item) => {
    setBusyId(item.id);
    try {
      let channelId = item.channelId;
      if (!channelId) {
        const created = await channelsApi.create({ platform: 'telegram', config: {} });
        channelId = created.id;
        await load();
      }
      setTelegramConnect(emptyTelegramConnect(channelId));
    } catch (err) {
      const message = apiErrorText(err, t('settings.telegramConnectFailed'));
      showToast(message);
      setTelegramConnect({
        ...emptyTelegramConnect(item.channelId),
        status: 'error',
        error: message,
      });
    } finally {
      setBusyId('');
    }
  };

  const startTelegramConnect = async (item) => {
    setBusyId(item.id);
    try {
      let channelId = item.channelId || telegramConnect.channelId;
      if (!channelId) {
        const created = await channelsApi.create({ platform: 'telegram', config: {} });
        channelId = created.id;
        await load();
      }
      const started = await channelsApi.telegramConnectStart(channelId, telegramToken);
      setTelegramConnect({
        status: 'wait',
        bot_username: started.bot_username || '',
        deeplink: started.deeplink || '',
        chat_id: '',
        display_name: '',
        error: '',
        channelId,
      });
    } catch (err) {
      setTelegramConnect({
        status: 'error',
        bot_username: '',
        deeplink: '',
        chat_id: '',
        display_name: '',
        error: apiErrorText(err, t('settings.telegramConnectFailed')),
        channelId: item.channelId || telegramConnect.channelId,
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
    if (item.kind === 'telegram') {
      setOpenId(null);
      openTelegramConnect(item);
    }
  };

  const saveChannel = async (item) => {
    let config;
    if (item.kind === 'email') {
      const result = validateEmailForm(emailForm, t);
      setEmailErrors(result.errors);
      if (!result.ok) return;
      config = toEmailConfig(emailForm);
    } else if (item.kind === 'webhook') {
      const result = validateFeishuForm(feishuForm, item.id, t);
      setFeishuErrors(result.errors);
      if (!result.ok) return;
      config = toFeishuConfig(feishuForm, item.id);
    } else if (item.kind === 'qq') {
      const result = validateQqForm(qqForm, t);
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
        showToast(t('settings.feishuScanHint'));
        await load();
        return;
      }
      setOpenId(null);
      showToast(t('settings.configurationSaved'));
      await load();
    } catch (err) {
      showToast(apiErrorText(err, t('common.operationFailed')));
    } finally {
      setBusyId('');
    }
  };

  const toggleEnabled = async (item) => {
    if (isToggleDisabled(item)) {
      if (item.kind !== 'coming_soon') openConfig(item);
      else showToast(t('settings.comingSoonHint'));
      return;
    }
    const next = !item.enabled;
    setBusyId(item.id);
    try {
      await channelsApi.update(item.channelId, { enabled: next });
      showToast(enabledToastText(next, t));
      await load();
    } catch (err) {
      showToast(apiErrorText(err, t('settings.toggleFailed')));
    } finally {
      setBusyId('');
    }
  };

  const testChannel = async (item) => {
    if (!item.channelId) return;
    setBusyId(item.id);
    try {
      const data = await channelsApi.test(item.channelId);
      showToast(testToastText(true, extractApiDetail(data), t));
    } catch (err) {
      showToast(testToastText(false, apiErrorText(err, ''), t));
    } finally {
      setBusyId('');
    }
  };

  const setDefaultChannel = async (item) => {
    if (isSetDefaultDisabled(item) || !item.channelId) return;
    setBusyId(item.id);
    try {
      await channelsApi.update(item.channelId, { is_default: true });
      showToast(defaultChannelToastText(t));
      await load();
    } catch (err) {
      showToast(apiErrorText(err, t('settings.defaultFailed')));
    } finally {
      setBusyId('');
    }
  };

  const closeShare = async () => {
    const token = closingShare?.token;
    if (!token) return;
    try {
      await sharesApi.close(token);
      setShares((prev) => prev.map((row) => (
        row.token === token ? { ...row, status: 'closed' } : row
      )));
    } catch (err) {
      throw new Error(apiErrorText(err, t('settings.sharesCloseFailed')));
    }
  };

  const savePersona = async () => {
    setPersonaSaving(true);
    setPersonaError('');
    try {
      const value = persona.trim();
      const result = await userApi.patchPreferences({
        agent_persona: value || null,
      });
      setPersona(personaFromUser(result));
      showToast(t('settings.personaSaved'));
    } catch (err) {
      setPersonaError(apiErrorText(err, t('settings.personaSaveFailed')));
    } finally {
      setPersonaSaving(false);
    }
  };

  return (
    <AppShell>
      <div className="page-wrap ntf-page">
        <h1 className="page-title">{t('settings.title')}</h1>
        <p className="page-sub">{t('settings.subtitle')}</p>

        <div className="auto-tabs ntf-tabs">
          {TABS.map((tabItem) => (
            <button
              key={tabItem.id}
              type="button"
              className={`auto-tab${tab === tabItem.id ? ' is-on' : ''}`}
              onClick={() => setTab(tabItem.id)}
            >
              {t(tabItem.labelKey)}
            </button>
          ))}
        </div>

        {tab === 'claim-code' && <ChannelClaimCode />}
        {tab === 'notifications' && (
          <>
            {error && <div className="sample-note ntf-load-error">{error}</div>}
            {loading && <p className="page-sub ntf-load-error">{t('settings.loadingChannels')}</p>}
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
                  qqBind={qqBind}
                  feishuConnect={feishuConnect}
                  telegramConnect={telegramConnect}
                  telegramToken={telegramToken}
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
                  onQqConnect={() => startQqConnect(item)}
                  onQqConnectClose={() => setQqBind({ status: '', qr_url: '', qr_data_url: '', error: '', channelId: null, appId: '' })}
                  onFeishuConnect={() => startFeishuConnect(item)}
                  onFeishuConnectClose={() => setFeishuConnect({ status: '', qr_url: '', qr_data_url: '', error: '', channelId: null })}
                  onTelegramConnect={() => openTelegramConnect(item)}
                  onTelegramTokenChange={setTelegramToken}
                  onTelegramConnectStart={() => startTelegramConnect(item)}
                  onTelegramConnectClose={() => {
                    setTelegramConnect({
                      status: '',
                      bot_username: '',
                      deeplink: '',
                      chat_id: '',
                      display_name: '',
                      error: '',
                      channelId: null,
                    });
                    setTelegramToken('');
                  }}
                  onSetDefault={() => setDefaultChannel(item)}
                />
              ))}
            </div>
          </>
        )}
        {tab === 'persona' && (
          <section className="ntf-card settings-persona-card">
            <div className="ntf-card-top">
              <div>
                <h2 className="ntf-card-title">{t('settings.personaTitle')}</h2>
                <p className="ntf-hint">{t('settings.personaHint')}</p>
              </div>
            </div>
            <div className="ntf-form">
              <label className="field-label" htmlFor="agent-persona">
                {t('settings.personaLabel')}
              </label>
              <textarea
                id="agent-persona"
                className="input"
                rows="8"
                maxLength="2000"
                value={persona}
                placeholder={t('settings.personaPlaceholder')}
                aria-describedby="agent-persona-hint"
                disabled={personaLoading || personaSaving}
                onChange={(event) => setPersona(event.target.value)}
              />
              <p id="agent-persona-hint" className="ntf-hint">
                {t('settings.personaLength', { count: persona.length })}
              </p>
              {personaError && <div className="ntf-field-error">{personaError}</div>}
              <div className="ntf-actions">
                <button type="button" className="btn-primary" disabled={personaLoading || personaSaving} onClick={savePersona}>
                  {personaSaving ? t('common.saving') : t('settings.savePersona')}
                </button>
              </div>
            </div>
          </section>
        )}
        {tab === 'shares' && (
          <section className="ntf-card settings-shares-card">
            <div className="ntf-card-top">
              <div>
                <h2 className="ntf-card-title">{t('settings.sharesTitle')}</h2>
                <p className="ntf-hint">{t('settings.sharesHint')}</p>
              </div>
            </div>
            {sharesError && <div className="sample-note ntf-load-error">{sharesError}</div>}
            {sharesLoading && <p className="page-sub ntf-load-error">{t('common.loading')}</p>}
            {!sharesLoading && !shares.length && !sharesError && (
              <p className="ntf-hint">{t('settings.sharesEmpty')}</p>
            )}
            {shares.length > 0 && (
              <ul className="settings-shares-list">
                {shares.map((row) => {
                  const active = isShareActive(row.status);
                  const created = formatUserTime(row.created_at, {
                    language,
                    timezone: resolveUserTimezone(readCachedUser()),
                    style: 'compact',
                  });
                  return (
                    <li key={row.token || row.title} className="settings-share-row">
                      <div className="settings-share-copy">
                        <div className="setting-name">{row.title || t('chat.share.untitledTurn')}</div>
                        <div className="setting-desc">
                          {t('settings.sharesCreated', { time: created || '—' })}
                          {' · '}
                          {active ? t('settings.sharesStatusActive') : t('settings.sharesStatusClosed')}
                          {' · '}
                          {t('settings.sharesMessageCount', { count: row.message_count })}
                        </div>
                      </div>
                      <button
                        type="button"
                        className="btn-secondary"
                        disabled={!active}
                        onClick={() => setClosingShare(row)}
                      >
                        {active ? t('settings.sharesClose') : t('settings.sharesClosed')}
                      </button>
                    </li>
                  );
                })}
              </ul>
            )}
          </section>
        )}
      </div>
      <ConfirmDialog
        open={!!closingShare}
        title={t('settings.sharesCloseConfirmTitle')}
        message={t('settings.sharesCloseConfirm')}
        confirmText={t('settings.sharesClose')}
        danger
        onClose={() => setClosingShare(null)}
        onConfirm={closeShare}
      />
      {toast && <div className="auto-toast">{toast}</div>}
    </AppShell>
  );
}
