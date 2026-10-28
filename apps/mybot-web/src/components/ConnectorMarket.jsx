import { useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import { connectorsApi, notifyConnectionsChanged } from '../api.js';
import ConnectorIcon from '../lib/connectorIcons.jsx';
import {
  connectorAction,
  connectorActionLabel,
  connectorErrorCopy,
  connectorRecommendRank,
} from '../lib/connectorCopy.js';

function stop(event) {
  event.stopPropagation();
}

function badge(item) {
  if (item.connected) return '已连接';
  if (item.availability !== 'available') return '即将推出';
  return '未连接';
}

function secretLabel(item) {
  if (item?.slug === 'github') return '个人访问令牌';
  if (item?.auth === 'api_key') return 'API key';
  return 'MCP key';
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
    return `${item.name} ${item.summary} ${item.category}`.toLowerCase().includes(q);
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
  replacing,
  onSecret,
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
  const showSecret = (action === 'credential' || replacing) && !paste;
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
        {!showSecret && !oauth && !platform && !item.connected ? (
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

export default function ConnectorMarket({ open, onClose }) {
  const [items, setItems] = useState([]);
  const [connectedCount, setConnectedCount] = useState(0);
  const [loadError, setLoadError] = useState('');
  const [detail, setDetail] = useState(null);
  const [secret, setSecret] = useState('');
  const [detailError, setDetailError] = useState('');
  const [busySlug, setBusySlug] = useState('');
  const [replacing, setReplacing] = useState(false);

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
    if (!open && !detail) return undefined;
    const onKey = (event) => {
      if (event.key !== 'Escape') return;
      if (detail) {
        setDetail(null);
        return;
      }
      onClose?.();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, detail, onClose]);

  useEffect(() => {
    if (!open && !detail) return undefined;
    function onMessage(event) {
      if (event.origin !== window.location.origin) return;
      const data = event.data;
      if (!data || data.type !== 'connector-oauth') return;
      if (data.status === 'ok') {
        reload()
          .then(() => {
            notifyConnectionsChanged();
            setDetail(null);
            setDetailError('');
          })
          .catch((err) => setDetailError(connectorErrorCopy(err?.message)));
        return;
      }
      setDetailError(connectorErrorCopy(data.message || '授权没有完成，请重新连接。'));
    }
    window.addEventListener('message', onMessage);
    return () => window.removeEventListener('message', onMessage);
  }, [open, detail]);

  if (!open && !detail) return null;
  if (typeof document === 'undefined') return null;

  function openDetail(item) {
    setDetail(item);
    setSecret('');
    setDetailError('');
    setReplacing(false);
  }

  async function submit(event) {
    event.preventDefault();
    if (!detail) return;
    const value = secret.trim();
    if (!value) {
      const label = detail.paste_url
        ? '个人 MCP URL'
        : (detail.auth === 'api_key' ? 'API key' : 'MCP key');
      setDetailError(`请先粘贴 ${label}。`);
      return;
    }
    setBusySlug(detail.slug);
    setDetailError('');
    try {
      await connectorsApi.connect(detail.slug, value);
      setSecret('');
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
          items={items}
          connectedCount={connectedCount}
          loadError={loadError}
          busySlug={busySlug}
          onClose={onClose}
          onOpen={openDetail}
        />
      ) : null}
      {detail ? (
        <DetailDialog
          item={detail}
          busy={busySlug === detail.slug}
          error={detailError}
          secret={secret}
          replacing={replacing}
          onSecret={setSecret}
          onClose={() => setDetail(null)}
          onSubmit={submit}
          onDisconnect={() => { void disconnect(); }}
          onReplace={() => {
            setReplacing(true);
            setDetailError('');
            setSecret('');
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
