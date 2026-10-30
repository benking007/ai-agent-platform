import { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { connectorsApi, notifyConnectionsChanged } from '../api.js';
import { useTranslation } from './PreferencesProvider.jsx';
import { translate } from '../lib/i18n.js';
import ConnectorIcon from '../lib/connectorIcons.jsx';
import {
  connectorAction,
  connectorActionLabel,
  connectorCategoryLabel,
  connectorErrorCopy,
  connectorRecommendRank,
  defaultGoogleSelection,
  googleInstallButton,
  googlePickerRows,
  googleSelectionPlan,
  isGoogleInstallMember,
  localizeConnector,
  marketEntries,
} from '../lib/connectorCopy.js';

function stop(event) {
  event.stopPropagation();
}

function badge(item) {
  if (item.install_group === 'google' && Array.isArray(item.members)) {
    const wireable = item.members.filter((row) => row.availability === 'available');
    const on = wireable.filter((row) => row.connected).length;
    if (on <= 0) return translate('connectors.disconnected');
    if (on >= wireable.length) return translate('connectors.connected');
    return translate('connectors.connectedPartial', { on, total: wireable.length });
  }
  if (item.connected) return translate('connectors.connected');
  if (item.availability !== 'available') return translate('connectors.soon');
  return translate('connectors.disconnected');
}

function secretLabel(item) {
  if (item?.credential_form === 'email_authcode') return translate('connectors.authCode');
  if (item?.slug === 'github') return translate('connectors.pat');
  if (item?.auth === 'api_key') return translate('connectors.apiKey');
  return translate('connectors.mcpKey');
}

function httpsLink(url) {
  try {
    const parsed = new URL(url);
    return parsed.protocol === 'https:' ? parsed.href : '';
  } catch {
    return '';
  }
}

function openAuthUrl(url) {
  const parsed = new URL(url);
  if (parsed.protocol !== 'https:' && parsed.protocol !== 'http:') {
    throw new Error(translate('connectors.invalidAuthUrl'));
  }
  // 授权页回跳后要 postMessage，不能加 noopener。
  const popup = window.open(parsed.href, 'connector-oauth', 'popup,width=520,height=720');
  if (!popup) throw new Error(translate('connectors.popupBlocked'));
}

function MarketDialog({
  items,
  connectedCount,
  loadError,
  busySlug,
  onClose,
  onOpen,
}) {
  const { t, language } = useTranslation();
  const [query, setQuery] = useState('');
  const [chip, setChip] = useState('all');
  const categories = useMemo(() => {
    const seen = [];
    items.forEach((item) => {
      if (item.category && !seen.includes(item.category)) seen.push(item.category);
    });
    return seen;
  }, [items]);
  const chips = [
    { id: 'all', label: t('connectors.all') },
    { id: 'featured', label: t('connectors.featured') },
    ...categories.map((name) => ({ id: name, label: connectorCategoryLabel(name, language) })),
  ];
  const q = query.trim().toLowerCase();
  const visible = items.filter((item) => {
    if (chip === 'featured' && item.availability !== 'available' && !item.connected) return false;
    if (chip !== 'all' && chip !== 'featured' && item.category !== chip) return false;
    if (!q) return true;
    const copy = localizeConnector(item, language);
    const memberNames = (item.members || []).map((row) => `${row.name} ${row.slug}`).join(' ');
    return `${copy.name} ${copy.summary} ${connectorCategoryLabel(item.category, language)} ${item.name} ${item.summary} ${item.category} ${memberNames}`.toLowerCase().includes(q);
  });
  const ranked = chip === 'featured'
    ? [...visible].sort((a, b) => connectorRecommendRank(a) - connectorRecommendRank(b))
    : visible;

  return (
    <div className="modal-overlay connector-market-overlay" onClick={onClose} data-testid="connector-market">
      <div
        className="modal-card connector-market"
        role="dialog"
        aria-modal="true"
        aria-labelledby="connector-market-title"
        onClick={stop}
      >
        <div className="modal-header">
          <h2 id="connector-market-title" className="modal-title">{t('connectors.title')}</h2>
          <button type="button" className="wl-close-circle" onClick={onClose} aria-label={t('common.close')}>
            ×
          </button>
        </div>
        <p className="modal-desc">
          {t('connectors.connectedLead', { count: connectedCount })}
        </p>
        <input
          className="input connector-search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder={t('connectors.search')}
          aria-label={t('connectors.search')}
        />
        <div className="connector-chips" role="tablist" aria-label={t('connectors.categories')}>
          {chips.map((item) => (
            <button
              key={item.id}
              type="button"
              role="tab"
              aria-selected={chip === item.id}
              className={`connector-chip${chip === item.id ? ' on' : ''}`}
              onClick={() => setChip(item.id)}
            >
              {item.label}
            </button>
          ))}
        </div>
        {loadError ? <p className="auth-error">{connectorErrorCopy(loadError, language)}</p> : null}
        {ranked.length === 0 ? (
          <p className="connector-empty">{t('connectors.empty')}</p>
        ) : (
          <div className="connector-grid">
            {ranked.map((item) => {
              const copy = localizeConnector(item, language);
              const label = connectorActionLabel(item);
              return (
                <article className="connector-card" key={item.slug} data-testid={`connector-card-${item.slug}`}>
                  <header>
                    <div className="connector-card-id">
                      <ConnectorIcon slug={item.slug} />
                      <h3>{copy.name}</h3>
                    </div>
                    <span className={`connector-badge${item.connected ? ' on' : ''}`}>{badge(item)}</span>
                  </header>
                  <p>{copy.summary}</p>
                  <div className="connector-meta">{connectorCategoryLabel(item.category, language)}</div>
                  <div className="connector-actions">
                    <button
                      type="button"
                      className="btn-primary connector-card-btn"
                      disabled={busySlug === item.slug}
                      aria-label={`${label} ${copy.name}`}
                      onClick={() => onOpen(item)}
                    >
                      {label}
                    </button>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
}

function DetailDialog({
  item: sourceItem,
  busy,
  error,
  secret,
  email,
  provider,
  replacing,
  onSecret,
  onEmail,
  onProvider,
  onClose,
  onSubmit,
  onDisconnect,
  onReplace,
  onRefresh,
  onAuthorize,
  onEnable,
}) {
  const { t, language } = useTranslation();
  const item = localizeConnector(sourceItem, language);
  const action = connectorAction(item);
  const paste = Boolean(item.paste_url);
  const mailbox = item.credential_form === 'email_authcode';
  const showSecret = (action === 'credential' || action === 'mailbox' || replacing) && !paste && !mailbox;
  const showMailbox = mailbox && (action === 'mailbox' || replacing);
  const showPaste = paste && (action === 'oauth' || replacing);
  const oauth = action === 'oauth';
  const platform = action === 'platform';
  const label = paste ? t('connectors.mcpUrl') : secretLabel(item);
  const title = item.connected && !replacing
    ? t('connectors.manageNamed', { name: item.name })
    : t('connectors.connectNamed', { name: item.name });

  return (
    <div className="modal-overlay connector-credential-overlay" onClick={onClose} data-testid="connector-credential">
      <div
        className="modal-card connector-credential"
        role="dialog"
        aria-modal="true"
        aria-labelledby="connector-credential-title"
        onClick={stop}
      >
        <div className="modal-header">
          <h2 id="connector-credential-title" className="modal-title">{title}</h2>
          <button type="button" className="wl-close-circle" onClick={onClose} aria-label={t('common.close')}>
            ×
          </button>
        </div>
        {item.connected && !replacing ? (
          <p className="modal-desc">
            {item.tool_count
              ? t('connectors.connectedTools', { name: item.name, count: item.tool_count })
              : t('connectors.connectedPlain', { name: item.name })}
          </p>
        ) : null}
        {showMailbox ? (
          <>
            <p className="modal-desc">
              {item.credential_hint || t('connectors.mailboxHint')}
            </p>
            {(item.help_links || []).map((link) => {
              const href = httpsLink(link.url);
              if (!href) return null;
              return (
                <p className="connector-docs" key={href}>
                  <a href={href} target="_blank" rel="noreferrer">{link.label}</a>
                </p>
              );
            })}
            <form onSubmit={onSubmit}>
              <label className="field-label" htmlFor="connector-email">{t('connectors.email')}</label>
              <input
                id="connector-email"
                className="input"
                type="email"
                name="connector-email"
                autoComplete="off"
                spellCheck={false}
                placeholder={item.email_placeholder || 'name@example.com'}
                aria-label={t('connectors.email')}
                data-testid="connector-email"
                value={email}
                onChange={(event) => onEmail(event.target.value)}
              />
              <label className="field-label connector-field" htmlFor="connector-authcode">{t('connectors.authCode')}</label>
              <input
                id="connector-authcode"
                className="input"
                type="password"
                name="connector-authcode"
                autoComplete="off"
                spellCheck={false}
                placeholder={t('connectors.authCodeOrPassword')}
                aria-label={t('connectors.authCode')}
                data-testid="connector-authcode"
                value={secret}
                onChange={(event) => onSecret(event.target.value)}
              />
              {(item.providers || []).length ? (
                <>
                  <label className="field-label connector-field" htmlFor="connector-provider">{t('connectors.provider')}</label>
                  <select
                    id="connector-provider"
                    className="input"
                    data-testid="connector-provider"
                    aria-label={t('connectors.provider')}
                    value={provider}
                    onChange={(event) => onProvider(event.target.value)}
                  >
                    {item.providers.map((option) => (
                      <option key={option.id} value={option.id}>{option.label}</option>
                    ))}
                  </select>
                </>
              ) : null}
              {error ? <p className="auth-error" data-testid="connector-error">{error}</p> : null}
              <div className="modal-actions">
                <button type="submit" className="btn-primary" disabled={busy || !secret.trim() || !email.trim()}>
                  {busy ? t('connectors.connecting') : t('connectors.connect')}
                </button>
              </div>
            </form>
          </>
        ) : null}
        {showSecret ? (
          <>
            <p className="modal-desc">
              {item.credential_hint || t('connectors.secretHint', { name: item.name, label })}
            </p>
            {item.docs_url ? (
              <p className="connector-docs">
                <a href={item.docs_url} target="_blank" rel="noreferrer">{t('connectors.howToGet', { label })}</a>
              </p>
            ) : null}
            <form onSubmit={onSubmit}>
              <label className="field-label" htmlFor="connector-secret">{label}</label>
              <input
                id="connector-secret"
                className="input"
                type="password"
                name="connector-secret"
                autoComplete="off"
                spellCheck={false}
                placeholder={t('connectors.pasteLabel', { label })}
                aria-label={label}
                data-testid="connector-token"
                value={secret}
                onChange={(event) => onSecret(event.target.value)}
              />
              {error ? <p className="auth-error" data-testid="connector-error">{error}</p> : null}
              <div className="modal-actions">
                <button type="submit" className="btn-primary" disabled={busy || !secret.trim()}>
                  {busy ? t('connectors.connecting') : t('connectors.connect')}
                </button>
              </div>
            </form>
          </>
        ) : null}
        {!showSecret && oauth ? (
          <>
            {item.summary ? <p className="modal-desc">{item.summary}</p> : null}
            <p className="modal-desc">
              {item.availability === 'available'
                ? (item.credential_hint || t('connectors.oauthReady'))
                : (item.credential_hint || t('connectors.oauthUnavailable'))}
            </p>
            {error && !showPaste ? <p className="auth-error">{error}</p> : null}
            <div className="modal-actions">
              {item.availability === 'available' ? (
                <button type="button" className="btn-ghost" onClick={onRefresh} disabled={busy}>
                  {t('connectors.refresh')}
                </button>
              ) : null}
              <button
                type="button"
                className="btn-primary"
                data-testid="connector-authorize"
                disabled={item.availability !== 'available' || busy}
                onClick={onAuthorize}
              >
                {item.availability === 'available' ? t('connectors.loginAuth') : t('connectors.soonShort')}
              </button>
            </div>
          </>
        ) : null}
        {showPaste ? (
          <form onSubmit={onSubmit}>
            <p className="modal-desc">{t('connectors.pasteUrlHint')}</p>
            {item.docs_url ? (
              <p className="connector-docs">
                <a href={item.docs_url} target="_blank" rel="noreferrer">{t('connectors.dingtalkDocs')}</a>
              </p>
            ) : null}
            <label className="field-label" htmlFor="connector-mcp-url">{t('connectors.mcpUrl')}</label>
            <input
              id="connector-mcp-url"
              className="input"
              type="password"
              name="connector-mcp-url"
              autoComplete="off"
              spellCheck={false}
              placeholder={t('connectors.pasteUrlPlaceholder')}
              aria-label={t('connectors.mcpUrl')}
              data-testid="connector-mcp-url"
              value={secret}
              onChange={(event) => onSecret(event.target.value)}
            />
            {error ? <p className="auth-error" data-testid="connector-error">{error}</p> : null}
            <div className="modal-actions">
              <button type="submit" className="btn-primary" disabled={busy || !secret.trim()}>
                {busy ? t('connectors.connecting') : t('connectors.pasteConnect')}
              </button>
            </div>
          </form>
        ) : null}
        {!showSecret && platform && !item.connected ? (
          <>
            <p className="modal-desc">
              {item.credential_hint || t('connectors.platformHint')}
            </p>
            {error ? <p className="auth-error" data-testid="connector-error">{error}</p> : null}
            <div className="modal-actions">
              <button
                type="button"
                className="btn-primary"
                data-testid="connector-enable"
                disabled={busy}
                onClick={onEnable}
              >
                {busy ? t('connectors.connecting') : t('connectors.enable')}
              </button>
            </div>
          </>
        ) : null}
        {!showSecret && !showMailbox && !oauth && !platform && !item.connected ? (
          <>
            <p className="modal-desc">{item.credential_hint || t('connectors.cannotConnect')}</p>
            <div className="modal-actions">
              <button type="button" className="btn-primary" disabled>{t('connectors.soonShort')}</button>
            </div>
          </>
        ) : null}
        {item.connected && !replacing ? (
          <>
            {error ? <p className="auth-error" data-testid="connector-error">{error}</p> : null}
            <div className="modal-actions">
              {item.auth === 'token' || item.auth === 'api_key' ? (
                <button type="button" className="btn-ghost" onClick={onReplace} disabled={busy}>
                  {t('connectors.replaceKey')}
                </button>
              ) : null}
              {item.auth === 'authcode' ? (
                <button type="button" className="btn-ghost" onClick={onReplace} disabled={busy}>
                  {t('connectors.replaceAuthCode')}
                </button>
              ) : null}
              {item.auth === 'oauth' ? (
                <button type="button" className="btn-ghost" onClick={onAuthorize} disabled={busy}>
                  {t('connectors.reauth')}
                </button>
              ) : null}
              {item.paste_url ? (
                <button type="button" className="btn-ghost" onClick={onReplace} disabled={busy}>
                  {t('connectors.replaceUrl')}
                </button>
              ) : null}
              <button type="button" className="btn-primary" onClick={onDisconnect} disabled={busy}>
                {busy ? t('connectors.disconnecting') : t('connectors.disconnect')}
              </button>
            </div>
          </>
        ) : null}
      </div>
    </div>
  );
}

function GoogleInstallDialog({
  members,
  busy,
  error,
  onClose,
  onInstall,
}) {
  const { t } = useTranslation();
  const rows = googlePickerRows(members);
  const [selected, setSelected] = useState(() => defaultGoogleSelection(rows));
  const plan = googleSelectionPlan(members, selected);
  const button = googleInstallButton(plan);

  function toggle(slug) {
    const row = rows.find((item) => item.slug === slug);
    if (!row?.available || busy) return;
    setSelected((current) => (
      current.includes(slug) ? current.filter((item) => item !== slug) : [...current, slug]
    ));
  }

  return (
    <div className="modal-overlay google-install-overlay" onClick={onClose} data-testid="google-install">
      <div
        className="modal-card google-install"
        role="dialog"
        aria-modal="true"
        aria-labelledby="google-install-title"
        onClick={stop}
      >
        <div className="modal-header">
          <h2 id="google-install-title" className="modal-title">{t('connectors.googleTitle')}</h2>
          <button type="button" className="wl-close-circle" onClick={onClose} aria-label={t('common.close')}>
            ×
          </button>
        </div>
        <p className="modal-desc">{t('connectors.googleReselect')}</p>
        <p className="modal-desc">{t('connectors.googleSequence')}</p>
        <div className="google-install-list">
          {rows.map((row) => {
            const on = row.available && selected.includes(row.slug);
            return (
              <div
                className={`google-install-row${row.available ? '' : ' off'}`}
                key={row.slug}
                data-testid={`google-app-${row.slug}`}
              >
                {row.available ? <ConnectorIcon slug={row.slug} size={36} /> : (
                  <span className="google-install-mark" aria-hidden="true">{t('connectors.unavailableMark')}</span>
                )}
                <div className="google-install-copy">
                  <strong>{row.name}</strong>
                  {row.reason ? <span>{row.reason}</span> : null}
                </div>
                <button
                  type="button"
                  className={`schedule-switch${on ? ' on' : ''}`}
                  aria-pressed={on}
                  aria-label={row.name}
                  data-testid={`google-app-toggle-${row.slug}`}
                  disabled={!row.available || busy}
                  onClick={() => toggle(row.slug)}
                />
              </div>
            );
          })}
        </div>
        {error ? <p className="auth-error" data-testid="google-install-error">{error}</p> : null}
        <div className="google-install-actions">
          <button
            type="button"
            className="btn-primary"
            data-testid="google-install-submit"
            disabled={button.disabled || busy}
            onClick={() => onInstall(selected)}
          >
            {busy ? t('connectors.installing') : t('connectors.installSelected')}
          </button>
        </div>
      </div>
    </div>
  );
}

export default function ConnectorMarket({ open, onClose }) {
  const { t, language } = useTranslation();
  const [items, setItems] = useState([]);
  const [connectedCount, setConnectedCount] = useState(0);
  const [loadError, setLoadError] = useState('');
  const [detail, setDetail] = useState(null);
  const [googleOpen, setGoogleOpen] = useState(false);
  const [pickerError, setPickerError] = useState('');
  const [secret, setSecret] = useState('');
  const [email, setEmail] = useState('');
  const [provider, setProvider] = useState('auto');
  const [detailError, setDetailError] = useState('');
  const [busySlug, setBusySlug] = useState('');
  const [replacing, setReplacing] = useState(false);
  const pendingOffRef = useRef([]);
  const entries = useMemo(() => marketEntries(items), [items, language]);

  async function reload() {
    const [catalog, mine] = await Promise.all([
      connectorsApi.catalog(),
      connectorsApi.connections(),
    ]);
    const next = catalog.items || [];
    setItems(next);
    setConnectedCount(Number(mine.connected_count) || 0);
    return next;
  }

  useEffect(() => {
    if (!open) return undefined;
    let cancelled = false;
    setLoadError('');
    reload().catch((err) => {
      if (!cancelled) setLoadError(err?.message || t('connectors.loadFailed'));
    });
    return () => {
      cancelled = true;
    };
  }, [open]);

  useEffect(() => {
    if (!open && !detail && !googleOpen) return undefined;
    const onKey = (event) => {
      if (event.key !== 'Escape') return;
      if (googleOpen) {
        setGoogleOpen(false);
        return;
      }
      if (detail) {
        setDetail(null);
        return;
      }
      onClose?.();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, detail, googleOpen, onClose]);

  useEffect(() => {
    if (!open && !detail && !googleOpen) return undefined;
    function onMessage(event) {
      if (event.origin !== window.location.origin) return;
      const data = event.data;
      if (!data || data.type !== 'connector-oauth') return;
      if (data.status === 'ok') {
        const offs = pendingOffRef.current;
        pendingOffRef.current = [];
        Promise.resolve()
          .then(async () => {
            for (const slug of offs) {
              await connectorsApi.disconnect(slug);
            }
            await reload();
            notifyConnectionsChanged();
            setGoogleOpen(false);
            setDetail(null);
            setDetailError('');
            setPickerError('');
          })
          .catch((err) => {
            const message = err?.message || t('connectors.authIncomplete');
            if (googleOpen) setPickerError(message);
            else setDetailError(message);
          });
        return;
      }
      pendingOffRef.current = [];
      const message = data.message || t('connectors.authIncomplete');
      if (googleOpen) setPickerError(message);
      else setDetailError(message);
      reload().catch(() => {});
    }
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, [open, detail, googleOpen]);

  if (!open && !detail && !googleOpen) return null;
  if (typeof document === 'undefined') return null;

  function openDetail(item) {
    if (item.install_group === 'google' && Array.isArray(item.members)) {
      setGoogleOpen(true);
      setPickerError('');
      setDetail(null);
      setReplacing(false);
      return;
    }
    setGoogleOpen(false);
    setDetail(item);
    setSecret('');
    setEmail('');
    setProvider('auto');
    setDetailError('');
    setReplacing(false);
  }

  async function installGoogle(selected) {
    const members = items.filter(isGoogleInstallMember);
    const plan = googleSelectionPlan(members, selected);
    const button = googleInstallButton(plan);
    if (button.disabled) return;
    setPickerError('');
    setBusySlug('google-apps');
    try {
      if (plan.connect.length) {
        pendingOffRef.current = plan.disconnect;
        const data = await connectorsApi.oauthStart(plan.connect[0], plan.connect);
        openAuthUrl(data?.auth_url || '');
        return;
      }
      for (const slug of plan.disconnect) {
        await connectorsApi.disconnect(slug);
      }
      await reload();
      notifyConnectionsChanged();
      setGoogleOpen(false);
    } catch (err) {
      pendingOffRef.current = [];
      setPickerError(err?.message || t('connectors.authNotStarted'));
    } finally {
      setBusySlug('');
    }
  }

  async function submit(event) {
    event.preventDefault();
    if (!detail) return;
    const value = secret.trim();
    const mailbox = detail.credential_form === 'email_authcode';
    if (mailbox && !email.trim()) {
      setDetailError(t('connectors.needEmail'));
      return;
    }
    if (!value) {
      const label = mailbox
        ? t('connectors.authCode')
        : (detail.paste_url
          ? t('connectors.mcpUrl')
          : (detail.auth === 'api_key' ? t('connectors.apiKey') : t('connectors.mcpKey')));
      setDetailError(mailbox ? t('connectors.needAuthCode') : t('connectors.needSecret', { label }));
      return;
    }
    setBusySlug(detail.slug);
    setDetailError('');
    try {
      await connectorsApi.connect(
        detail.slug,
        value,
        mailbox
          ? {
            email: email.trim(),
            ...((detail.providers || []).length ? { provider } : {}),
          }
          : undefined,
      );
      setSecret('');
      setEmail('');
      await reload();
      notifyConnectionsChanged();
      setDetail(null);
    } catch (err) {
      setDetailError(err?.message || t('connectors.error.requestFailed'));
    } finally {
      setBusySlug('');
    }
  }

  async function disconnect() {
    if (!detail) return;
    setBusySlug(detail.slug);
    setDetailError('');
    try {
      await connectorsApi.disconnect(detail.slug);
      await reload();
      notifyConnectionsChanged();
      setDetail(null);
    } catch (err) {
      setDetailError(err?.message || t('connectors.disconnectFailed'));
    } finally {
      setBusySlug('');
    }
  }

  async function enablePlatform() {
    if (!detail) return;
    setBusySlug(detail.slug);
    setDetailError('');
    try {
      await connectorsApi.connect(detail.slug, '');
      await reload();
      notifyConnectionsChanged();
      setDetail(null);
    } catch (err) {
      setDetailError(err?.message || t('connectors.error.requestFailed'));
    } finally {
      setBusySlug('');
    }
  }

  async function authorize() {
    if (!detail) return;
    setBusySlug(detail.slug);
    setDetailError('');
    try {
      const data = await connectorsApi.oauthStart(detail.slug);
      openAuthUrl(data?.auth_url || '');
    } catch (err) {
      setDetailError(err?.message || t('connectors.authNotStarted'));
    } finally {
      setBusySlug('');
    }
  }

  async function refreshDetail() {
    setDetailError('');
    try {
      const next = await reload();
      notifyConnectionsChanged();
      const fresh = next.find((item) => item.slug === detail?.slug);
      if (fresh?.connected) setDetail(null);
      else if (fresh) setDetail(fresh);
    } catch (err) {
      setDetailError(err?.message || t('connectors.error.requestFailed'));
    }
  }

  return createPortal(
    <div className="connector-portal">
      {open ? (
        <MarketDialog
          items={entries}
          connectedCount={connectedCount}
          loadError={loadError}
          busySlug={busySlug}
          onClose={onClose}
          onOpen={openDetail}
        />
      ) : null}
      {googleOpen ? (
        <GoogleInstallDialog
          members={items.filter(isGoogleInstallMember)}
          busy={busySlug === 'google-apps'}
          error={pickerError ? connectorErrorCopy(pickerError, language) : ''}
          onClose={() => setGoogleOpen(false)}
          onInstall={(slugs) => { void installGoogle(slugs); }}
        />
      ) : null}
      {detail ? (
        <DetailDialog
          item={detail}
          busy={busySlug === detail.slug}
          error={detailError ? connectorErrorCopy(detailError, language) : ''}
          secret={secret}
          email={email}
          provider={provider}
          replacing={replacing}
          onSecret={setSecret}
          onEmail={setEmail}
          onProvider={setProvider}
          onClose={() => setDetail(null)}
          onSubmit={submit}
          onDisconnect={() => { void disconnect(); }}
          onReplace={() => {
            setReplacing(true);
            setDetailError('');
            setSecret('');
            setEmail('');
            setProvider('auto');
          }}
          onRefresh={() => { void refreshDetail(); }}
          onAuthorize={() => { void authorize(); }}
          onEnable={() => { void enablePlatform(); }}
        />
      ) : null}
    </div>,
    document.body,
  );
}
