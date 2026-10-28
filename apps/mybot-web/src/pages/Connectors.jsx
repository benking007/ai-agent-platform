import { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { connectorsApi, mybotsApi, notifyConnectionsChanged, setToken } from '../api.js';
import { useBotActivity } from '../components/BotActivityProvider.jsx';
import BotRail from '../components/BotRail.jsx';

function badge(item) {
  if (item.availability !== 'available') return '即将推出';
  if (item.connected) return '已连接';
  return '未连接';
}

export default function Connectors() {
  const navigate = useNavigate();
  const { markFocused } = useBotActivity();
  const [bots, setBots] = useState([]);
  const [items, setItems] = useState([]);
  const [connectedCount, setConnectedCount] = useState(0);
  const [token, setTokenValue] = useState('');
  const [busySlug, setBusySlug] = useState('');
  const [error, setError] = useState('');
  const [drawerOpen, setDrawerOpen] = useState(false);

  useEffect(() => {
    markFocused(null);
  }, [markFocused]);

  useEffect(() => {
    mybotsApi.list()
      .then((data) => setBots(data.bots || []))
      .catch(() => {});
  }, []);

  async function reload() {
    const [catalog, mine] = await Promise.all([
      connectorsApi.catalog(),
      connectorsApi.connections(),
    ]);
    setItems(catalog.items || []);
    setConnectedCount(Number(mine.connected_count) || 0);
  }

  useEffect(() => {
    reload().catch((err) => setError(err.message || '连接应用加载失败'));
  }, []);

  function logout() {
    setToken('');
    navigate('/login', { replace: true });
  }

  async function connect(event, slug) {
    event.preventDefault();
    setBusySlug(slug);
    setError('');
    try {
      const saved = await connectorsApi.connect(slug, token.trim());
      setTokenValue('');
      setConnectedCount(Number(saved.connected_count) || 0);
      await reload();
      notifyConnectionsChanged();
    } catch (err) {
      setError(err.message || '连接失败');
    } finally {
      setBusySlug('');
    }
  }

  async function disconnect(slug) {
    setBusySlug(slug);
    setError('');
    try {
      const saved = await connectorsApi.disconnect(slug);
      setConnectedCount(Number(saved.connected_count) || 0);
      await reload();
      notifyConnectionsChanged();
    } catch (err) {
      setError(err.message || '断开失败');
    } finally {
      setBusySlug('');
    }
  }

  const mine = items.filter((item) => item.connected);

  return (
    <div className="app-shell chat-shell editor">
      <div className="chat-body">
        <BotRail
          bots={bots}
          marketActive
          open={drawerOpen}
          onClose={() => setDrawerOpen(false)}
          onLogout={logout}
        />
        <div className="chat-main editor-main">
          <button
            type="button"
            className="rail-toggle"
            aria-label="会话列表"
            onClick={() => setDrawerOpen(true)}
          >
            ☰
          </button>
          <div className="editor-body">
            <div className="connector-page">
              <div>
                <h1>连接应用</h1>
                <p className="connector-lead">
                  已连接 {connectedCount} 个。连接属于当前账号，名下 bot 和专家调用共用。
                  投研数据以内置行情和基金工具为准，Tushare 只补它们覆盖不到的缺口。
                </p>
              </div>
              {error ? <p className="error">{error}</p> : null}
              <section>
                <h2>我的连接</h2>
                {mine.length === 0 ? (
                  <p className="connector-empty">还没有连接。可以在下面用 token 连接 Tushare。</p>
                ) : (
                  <div className="connector-list">
                    {mine.map((item) => (
                      <div className="connector-mine" key={item.slug}>
                        <div>
                          <strong>{item.name}</strong>
                          <div className="connector-meta">
                            {item.category} · {item.tool_count} 个缺口工具
                          </div>
                        </div>
                        <button
                          type="button"
                          disabled={busySlug === item.slug}
                          onClick={() => { void disconnect(item.slug); }}
                        >
                          断开
                        </button>
                      </div>
                    ))}
                  </div>
                )}
              </section>
              <section>
                <h2>应用市场</h2>
                <div className="connector-grid">
                  {items.map((item) => {
                    const live = item.availability === 'available' && item.auth === 'token';
                    return (
                      <article className="connector-card" key={item.slug}>
                        <header>
                          <h3>{item.name}</h3>
                          <span className={`connector-badge${item.connected ? ' on' : ''}`}>
                            {badge(item)}
                          </span>
                        </header>
                        <p>{item.summary}</p>
                        <div className="connector-meta">{item.category}</div>
                        {live && !item.connected ? (
                          <form className="connector-token" onSubmit={(event) => { void connect(event, item.slug); }}>
                            <input
                              type="password"
                              name="connector-token"
                              autoComplete="off"
                              spellCheck={false}
                              placeholder="Tushare token"
                              value={token}
                              onChange={(event) => setTokenValue(event.target.value)}
                              aria-label="Tushare token"
                            />
                            <button type="submit" className="primary" disabled={busySlug === item.slug || !token.trim()}>
                              连接
                            </button>
                          </form>
                        ) : null}
                        {live && item.connected ? (
                          <div className="connector-actions">
                            <button
                              type="button"
                              disabled={busySlug === item.slug}
                              onClick={() => { void disconnect(item.slug); }}
                            >
                              断开
                            </button>
                          </div>
                        ) : null}
                        {!live ? (
                          <div className="connector-actions">
                            <button type="button" disabled>即将推出</button>
                          </div>
                        ) : null}
                      </article>
                    );
                  })}
                </div>
              </section>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
