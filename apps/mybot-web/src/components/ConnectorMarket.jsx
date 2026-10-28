import { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { connectorsApi, notifyConnectionsChanged } from '../api.js';
import ConnectorIcon from '../lib/connectorIcons.jsx';
import {
  connectorAction,
  connectorActionLabel,
  connectorErrorCopy,
  connectorRecommendRank,
  defaultGoogleSelection,
  googleInstallButton,
  googlePickerRows,
  googleSelectionPlan,
  isGoogleInstallMember,
  marketEntries,
} from '../lib/connectorCopy.js';

function stop(event) {
  event.stopPropagation();
}

function badge(item) {
  if (item.install_group === 'google' && Array.isArray(item.members)) {
    const wireable = item.members.filter((row) => row.availability === 'available');
    const on = wireable.filter((row) => row.connected).length;
    if (on <= 0) return '未连接';
    if (on >= wireable.length) return '已连接';
    return `已连接 ${on}/${wireable.length}`;
  }
  if (item.connected) return '已连接';
  if (item.availability !== 'available') return '即将推出';
  return '未连接';
}

function secretLabel(item) {
  if (item?.credential_form === 'email_authcode') return '授权码';
  if (item?.slug === 'github') return '个人访问令牌';
  if (item?.auth === 'api_key') return 'API key';
  return 'MCP key';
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
    throw new Error('授权地址无效');
  }
  // 授权页回跳后要 postMessage，不能加 noopener。
  const popup = window.open(parsed.href, 'connector-oauth', 'popup,width=520,height=720');
  if (!popup) throw new Error('浏览器拦截了授权窗口，请允许弹窗后重试。');
}

function MarketDialog({
  items,
  connectedCount,
  loadError,
  busySlug,
  onClose,
  onOpen,
}) {
  const [query, setQuery] = useState('');
  const [chip, setChip] = useState('全部');
  const categories = useMemo(() => {
    const seen = [];
    items.forEach((item) => {
      if (item.category && !seen.includes(item.category)) seen.push(item.category);
    });
    return seen;
  }, [items]);
  const chips = ['全部', '推荐', ...categories];
  const q = query.trim().toLowerCase();
  const visible = items.filter((item) => {
    if (chip === '推荐' && item.availability !== 'available' && !item.connected) return false;
    if (chip !== '全部' && chip !== '推荐' && item.category !== chip) return false;
    if (!q) return true;
    const memberNames = (item.members || []).map((row) => `${row.name} ${row.slug}`).join(' ');
    return `${item.name} ${item.summary} ${item.category} ${memberNames}`.toLowerCase().includes(q);
  });
  const ranked = chip === '推荐'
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
          <h2 id="connector-market-title" className="modal-title">连接应用</h2>
          <button type="button" className="wl-close-circle" onClick={onClose} aria-label="关闭">
            ×
          </button>
        </div>
        <p className="modal-desc">
          已连接 {connectedCount} 个。连接属于当前账号，名下 bot 和专家调用共用。
        </p>
        <input
          className="input connector-search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="搜索应用"
          aria-label="搜索应用"
        />
        <div className="connector-chips" role="tablist" aria-label="应用分类">
          {chips.map((name) => (
            <button
              key={name}
              type="button"
              role="tab"
              aria-selected={chip === name}
              className={`connector-chip${chip === name ? ' on' : ''}`}
              onClick={() => setChip(name)}
            >
              {name}
            </button>
          ))}
        </div>
        {loadError ? <p className="auth-error">{loadError}</p> : null}
        {ranked.length === 0 ? (
          <p className="connector-empty">没有匹配的应用。</p>
        ) : (
          <div className="connector-grid">
            {ranked.map((item) => {
              const label = connectorActionLabel(item);
              return (
                <article className="connector-card" key={item.slug} data-testid={`connector-card-${item.slug}`}>
                  <header>
                    <div className="connector-card-id">
                      <ConnectorIcon slug={item.slug} />
                      <h3>{item.name}</h3>
                    </div>
                    <span className={`connector-badge${item.connected ? ' on' : ''}`}>{badge(item)}</span>
                  </header>
                  <p>{item.summary}</p>
                  <div className="connector-meta">{item.category}</div>
                  <div className="connector-actions">
                    <button
                      type="button"
                      className="btn-primary connector-card-btn"
                      disabled={busySlug === item.slug}
                      aria-label={`${label} ${item.name}`}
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
  item,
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
  const action = connectorAction(item);
  const paste = Boolean(item.paste_url);
  const mailbox = item.credential_form === 'email_authcode';
  const showSecret = (action === 'credential' || action === 'mailbox' || replacing) && !paste && !mailbox;
  const showMailbox = mailbox && (action === 'mailbox' || replacing);
  const showPaste = paste && (action === 'oauth' || replacing);
  const oauth = action === 'oauth';
  const platform = action === 'platform';
  const label = paste ? '个人 MCP URL' : secretLabel(item);
  const title = item.connected && !replacing ? `管理 ${item.name}` : `连接 ${item.name}`;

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
          <button type="button" className="wl-close-circle" onClick={onClose} aria-label="关闭">
            ×
          </button>
        </div>
        {item.connected && !replacing ? (
          <p className="modal-desc">
            {`${item.name} 已连接${item.tool_count ? `，当前露出 ${item.tool_count} 个工具` : ''}。断开后，名下 bot 和专家不能再调用这些工具。`}
          </p>
        ) : null}
        {showMailbox ? (
          <>
            <p className="modal-desc">
              {item.credential_hint || '填写邮箱地址和授权码。授权码只保存在当前账号，不会发信。'}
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
              <label className="field-label" htmlFor="connector-email">邮箱地址</label>
              <input
                id="connector-email"
                className="input"
                type="email"
                name="connector-email"
                autoComplete="off"
                spellCheck={false}
                placeholder={item.email_placeholder || 'name@example.com'}
                aria-label="邮箱地址"
                data-testid="connector-email"
                value={email}
                onChange={(event) => onEmail(event.target.value)}
              />
              <label className="field-label connector-field" htmlFor="connector-authcode">授权码</label>
              <input
                id="connector-authcode"
                className="input"
                type="password"
                name="connector-authcode"
                autoComplete="off"
                spellCheck={false}
                placeholder="授权码或应用专用密码"
                aria-label="授权码"
                data-testid="connector-authcode"
                value={secret}
                onChange={(event) => onSecret(event.target.value)}
              />
              {(item.providers || []).length ? (
                <>
                  <label className="field-label connector-field" htmlFor="connector-provider">服务商</label>
                  <select
                    id="connector-provider"
                    className="input"
                    data-testid="connector-provider"
                    aria-label="服务商"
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
                  {busy ? '连接中…' : '连接'}
                </button>
              </div>
            </form>
          </>
        ) : null}
        {showSecret ? (
          <>
            <p className="modal-desc">
              {item.credential_hint || `粘贴 ${item.name} 的 ${label}。密钥只保存在当前账号。`}
            </p>
            {item.docs_url ? (
              <p className="connector-docs">
                <a href={item.docs_url} target="_blank" rel="noreferrer">查看如何获取 {label}</a>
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
                placeholder={`粘贴 ${label}`}
                aria-label={label}
                data-testid="connector-token"
                value={secret}
                onChange={(event) => onSecret(event.target.value)}
              />
              {error ? <p className="auth-error" data-testid="connector-error">{error}</p> : null}
              <div className="modal-actions">
                <button type="submit" className="btn-primary" disabled={busy || !secret.trim()}>
                  {busy ? '连接中…' : '连接'}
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
                ? (item.credential_hint || '接下来会打开登录授权页面。完成后这个窗口会自动刷新连接状态。')
                : (item.credential_hint || '这个应用要通过登录授权连接，当前版本还不能发起授权。')}
            </p>
            {error && !showPaste ? <p className="auth-error">{error}</p> : null}
            <div className="modal-actions">
              {item.availability === 'available' ? (
                <button type="button" className="btn-ghost" onClick={onRefresh} disabled={busy}>
                  刷新状态
                </button>
              ) : null}
              <button
                type="button"
                className="btn-primary"
                data-testid="connector-authorize"
                disabled={item.availability !== 'available' || busy}
                onClick={onAuthorize}
              >
                {item.availability === 'available' ? '登录授权' : '即将支持'}
              </button>
            </div>
          </>
        ) : null}
        {showPaste ? (
          <form onSubmit={onSubmit}>
            <p className="modal-desc">也可以粘贴个人 MCP URL。地址里的 key 只保存在当前账号。</p>
            {item.docs_url ? (
              <p className="connector-docs">
                <a href={item.docs_url} target="_blank" rel="noreferrer">去钉钉 MCP 市场复制地址</a>
              </p>
            ) : null}
            <label className="field-label" htmlFor="connector-mcp-url">个人 MCP URL</label>
            <input
              id="connector-mcp-url"
              className="input"
              type="password"
              name="connector-mcp-url"
              autoComplete="off"
              spellCheck={false}
              placeholder="粘贴 https://mcp-gw.dingtalk.com/server/...?key="
              aria-label="个人 MCP URL"
              data-testid="connector-mcp-url"
              value={secret}
              onChange={(event) => onSecret(event.target.value)}
            />
            {error ? <p className="auth-error" data-testid="connector-error">{error}</p> : null}
            <div className="modal-actions">
              <button type="submit" className="btn-primary" disabled={busy || !secret.trim()}>
                {busy ? '连接中…' : '粘贴并连接'}
              </button>
            </div>
          </form>
        ) : null}
        {!showSecret && platform && !item.connected ? (
          <>
            <p className="modal-desc">
              {item.credential_hint || '这个应用使用当前账号，不用粘贴密钥。'}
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
                {busy ? '连接中…' : '启用'}
              </button>
            </div>
          </>
        ) : null}
        {!showSecret && !showMailbox && !oauth && !platform && !item.connected ? (
          <>
            <p className="modal-desc">{item.credential_hint || '这个应用还不能连接。'}</p>
            <div className="modal-actions">
              <button type="button" className="btn-primary" disabled>即将支持</button>
            </div>
          </>
        ) : null}
        {item.connected && !replacing ? (
          <>
            {error ? <p className="auth-error" data-testid="connector-error">{error}</p> : null}
            <div className="modal-actions">
              {item.auth === 'token' || item.auth === 'api_key' ? (
                <button type="button" className="btn-ghost" onClick={onReplace} disabled={busy}>
                  更换 key
                </button>
              ) : null}
              {item.auth === 'authcode' ? (
                <button type="button" className="btn-ghost" onClick={onReplace} disabled={busy}>
                  更换授权码
                </button>
              ) : null}
              {item.auth === 'oauth' ? (
                <button type="button" className="btn-ghost" onClick={onAuthorize} disabled={busy}>
                  重新授权
                </button>
              ) : null}
              {item.paste_url ? (
                <button type="button" className="btn-ghost" onClick={onReplace} disabled={busy}>
                  更换地址
                </button>
              ) : null}
              <button type="button" className="btn-primary" onClick={onDisconnect} disabled={busy}>
                {busy ? '断开中…' : '断开'}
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
          <h2 id="google-install-title" className="modal-title">选择要安装的 Google 插件</h2>
          <button type="button" className="wl-close-circle" onClick={onClose} aria-label="关闭">
            ×
          </button>
        </div>
        <p className="modal-desc">你可以随时在设置中重新选择</p>
        <p className="modal-desc">每个所选应用会在同一个窗口里依次完成 Google 登录。未选中的保持关闭。</p>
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
                  <span className="google-install-mark" aria-hidden="true">联</span>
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
            {busy ? '正在打开登录…' : '安装所选插件'}
          </button>
        </div>
      </div>
    </div>
  );
}

export default function ConnectorMarket({ open, onClose }) {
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
  const entries = useMemo(() => marketEntries(items), [items]);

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
      if (!cancelled) setLoadError(connectorErrorCopy(err?.message) || '连接应用加载失败');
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
            const message = connectorErrorCopy(err?.message);
            if (googleOpen) setPickerError(message);
            else setDetailError(message);
          });
        return;
      }
      pendingOffRef.current = [];
      const message = connectorErrorCopy(data.message || '授权没有完成，请重新连接。');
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
      setPickerError(connectorErrorCopy(err?.message || '授权没有开始'));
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
      setDetailError('请填写邮箱地址。');
      return;
    }
    if (!value) {
      const label = mailbox
        ? '授权码'
        : (detail.paste_url
          ? '个人 MCP URL'
          : (detail.auth === 'api_key' ? 'API key' : 'MCP key'));
      setDetailError(mailbox ? '请填写授权码或应用专用密码。' : `请先粘贴 ${label}。`);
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
      setDetailError(connectorErrorCopy(err?.message));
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
      setDetailError(connectorErrorCopy(err?.message || '断开失败'));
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
      setDetailError(connectorErrorCopy(err?.message));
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
      setDetailError(connectorErrorCopy(err?.message || '授权没有开始'));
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
      setDetailError(connectorErrorCopy(err?.message));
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
          error={pickerError}
          onClose={() => setGoogleOpen(false)}
          onInstall={(slugs) => { void installGoogle(slugs); }}
        />
      ) : null}
      {detail ? (
        <DetailDialog
          item={detail}
          busy={busySlug === detail.slug}
          error={detailError}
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
