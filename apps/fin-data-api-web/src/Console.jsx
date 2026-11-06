import { useEffect, useState } from 'react';
import { Link, NavLink, useLocation } from 'react-router-dom';
import { request } from './api.js';
import { Copy, ErrorNotice, Icon, Modal, date } from './components.jsx';

export function SignIn() {
  const { pathname, search } = useLocation();
  const returnTo = pathname.startsWith('/console') ? pathname + search : '/console/keys';
  return (
    <main className="signin card">
      <div className="signin-icon">
        <Icon type="key" />
      </div>
      <h1>进入开发者控制台</h1>
      <p>使用你的 Invstbot 账号管理 API Key 和查看用量。</p>
      <a className="button primary" href={`/console-api/login?return_to=${encodeURIComponent(returnTo)}`}>
        使用 Invstbot 账号登录
        <Icon />
      </a>
      <Link className="text-link" to="/docs">
        先浏览接口文档
      </Link>
    </main>
  );
}

export default function Console({
  session,
  sessionLoading,
  sessionError,
  refreshSession,
  onLogout,
  onKey,
}) {
  const [items, setItems] = useState([]);
  const [usage, setUsage] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [dialog, setDialog] = useState(null);
  const [secret, setSecret] = useState(null);
  const [grace, setGrace] = useState(24);
  const { pathname } = useLocation();
  const showUsage = pathname.endsWith('/usage');
  async function reload() {
    setLoading(true);
    setError(null);
    try {
      const [keys, stats] = await Promise.all([
        request('/console-api/keys'),
        request('/console-api/usage'),
      ]);
      setItems(keys.items || []);
      setUsage(stats);
    } catch (failure) {
      setError(failure);
      if (failure.status === 401) refreshSession();
    } finally {
      setLoading(false);
    }
  }
  useEffect(() => {
    if (session) void reload();
  }, [session]);
  async function mutate(path, method, body) {
    setBusy(true);
    setError(null);
    try {
      const result = await request(path, { method, body, csrf: session.csrf_token });
      setDialog(null);
      setName('');
      if (result.api_key) setSecret(result.api_key);
      await reload();
    } catch (failure) {
      setError(failure);
      if (failure.status === 401) refreshSession();
    } finally {
      setBusy(false);
    }
  }
  if (sessionLoading)
    return (
      <p className="empty" role="status">
        正在读取账号…
      </p>
    );
  if (!session)
    return (
      <>
        <ErrorNotice error={sessionError} retry={refreshSession} />
        <SignIn />
      </>
    );
  return (
    <div className="console-layout">
      <aside className="console-sidebar">
        <p className="eyebrow">开发者控制台</p>
        <NavLink className={({ isActive }) => (isActive ? 'active' : '')} to="/console/keys">
          API Key
        </NavLink>
        <NavLink className={({ isActive }) => (isActive ? 'active' : '')} to="/console/usage">
          用量与配额
        </NavLink>
        <div className="account">
          <strong>{session.user.display_name || session.user.username}</strong>
          <span>{session.user.email}</span>
          <button className="text-button" onClick={onLogout}>
            退出登录
          </button>
        </div>
      </aside>
      <main className="console-content">
        <div className="page-heading">
          <p className="eyebrow">{showUsage ? 'Usage' : 'Access keys'}</p>
          <h1>{showUsage ? '用量与配额' : 'API Key'}</h1>
          <p>
            {showUsage
              ? '查看当日配额与最近七天的调用情况。'
              : '为你的应用创建专属密钥，随时轮换或吊销。'}
          </p>
        </div>
        <ErrorNotice error={error} retry={reload} />
        {loading ? (
          <p className="muted" role="status">
            正在加载…
          </p>
        ) : showUsage ? (
          <Usage usage={usage} />
        ) : (
          <>
            <form
              className="key-create card"
              onSubmit={(event) => {
                event.preventDefault();
                if (name.trim()) void mutate('/console-api/keys', 'POST', { name: name.trim() });
              }}
            >
              <label htmlFor="key-name">新密钥名称</label>
              <div>
                <input
                  id="key-name"
                  maxLength={80}
                  placeholder="例如 我的研究应用"
                  value={name}
                  onChange={(event) => setName(event.target.value)}
                  required
                />
                <button className="button primary" disabled={busy || !name.trim()}>
                  创建密钥
                  <Icon />
                </button>
              </div>
              <p className="help">完整密钥仅在创建或轮换后显示一次。</p>
            </form>
            <div className="table-scroll keys-table">
              <table>
                <thead>
                  <tr>
                    <th>名称与前缀</th>
                    <th>状态</th>
                    <th>创建时间</th>
                    <th>最后使用</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {items.map((key) => (
                    <tr key={key.id}>
                      <td data-label="名称与前缀">
                        <strong>{key.name}</strong>
                        <code>{key.prefix}…</code>
                      </td>
                      <td data-label="状态">
                        <span className={`badge ${key.status === 'active' ? 'success' : ''}`}>
                          {key.revoked_at || key.status === 'revoked'
                            ? '已吊销'
                            : key.status === 'expired'
                              ? '已过期'
                              : key.expires_at
                                ? '宽限中'
                                : '有效'}
                        </span>
                        {key.expires_at && !key.revoked_at ? (
                          <span className="help">{date(key.expires_at)} 到期</span>
                        ) : null}
                      </td>
                      <td data-label="创建时间">{date(key.created_at)}</td>
                      <td data-label="最后使用">{date(key.last_used_at)}</td>
                      <td data-label="操作">
                        <div className="row-actions">
                          <button
                            className="text-button"
                            disabled={busy || key.status !== 'active'}
                            onClick={() => {
                              setGrace(24);
                              setDialog({ mode: 'rotate', key });
                            }}
                          >
                            轮换
                          </button>
                          <button
                            className="text-button danger"
                            disabled={busy || key.status !== 'active'}
                            onClick={() => setDialog({ mode: 'revoke', key })}
                          >
                            吊销
                          </button>
                        </div>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {!items.length ? (
                <p className="empty">还没有 API Key，创建一个即可开始调用。</p>
              ) : null}
            </div>
          </>
        )}
        {dialog ? (
          <Modal
            title={dialog.mode === 'rotate' ? '轮换 API Key' : '吊销 API Key'}
            onClose={() => {
              if (!busy) setDialog(null);
            }}
          >
            <p>{dialog.key.name}</p>
            {dialog.mode === 'rotate' ? (
              <>
                <label htmlFor="rotation-grace">旧密钥宽限期</label>
                <select
                  id="rotation-grace"
                  value={grace}
                  onChange={(event) => setGrace(Number(event.target.value))}
                >
                  <option value={0}>立即停用</option>
                  <option value={24}>24 小时</option>
                  <option value={72}>72 小时</option>
                </select>
                <p className="help">新密钥立即生效。宽限期结束后旧密钥停止使用。</p>
              </>
            ) : (
              <p>吊销后，该密钥的后续请求将被拒绝。</p>
            )}
            <div className="modal-actions">
              <button className="button" disabled={busy} onClick={() => setDialog(null)}>
                取消
              </button>
              <button
                className={`button ${dialog.mode === 'rotate' ? 'primary' : 'destructive'}`}
                disabled={busy}
                onClick={() =>
                  mutate(
                    `/console-api/keys/${encodeURIComponent(dialog.key.id)}${dialog.mode === 'rotate' ? '/rotate' : ''}`,
                    dialog.mode === 'rotate' ? 'POST' : 'DELETE',
                    dialog.mode === 'rotate' ? { grace_hours: grace } : undefined,
                  )
                }
              >
                {busy ? '处理中…' : dialog.mode === 'rotate' ? '创建新密钥' : '确认吊销'}
              </button>
            </div>
          </Modal>
        ) : null}
        {secret ? (
          <Modal title="保存你的 API Key" onClose={() => setSecret(null)}>
            <p>请现在复制并妥善保存。关闭后，列表中仅显示密钥前缀。</p>
            <div className="secret-value">
              <code>{secret}</code>
              <Copy value={secret} label="复制密钥" />
            </div>
            <div className="modal-actions">
              <button className="button" onClick={() => setSecret(null)}>
                已保存，关闭
              </button>
              <button
                className="button primary"
                onClick={() => {
                  onKey(secret);
                  setSecret(null);
                }}
              >
                用于本次试调
                <Icon />
              </button>
            </div>
          </Modal>
        ) : null}
      </main>
    </div>
  );
}

function Usage({ usage }) {
  if (!usage) return null;
  const max = Math.max(1, ...(usage.days || []).map((day) => day.total));
  return (
    <>
      <div className="usage-metrics">
        {[
          ['当日额度', usage.entitlement?.daily_units ?? usage.daily_limit],
          ['已用额度', usage.entitlement?.used_units ?? usage.used],
          ['剩余额度', usage.entitlement?.remaining_units ?? usage.remaining],
        ].map(([label, value]) => (
          <div className="card" key={label}>
            <span>{label}</span>
            <strong>{Number(value || 0).toLocaleString('zh-CN')}</strong>
          </div>
        ))}
      </div>
      <p className="help">
        {date(usage.reset_at)} 重置 · {usage.timezone || 'Asia/Shanghai'}
        {usage.reserved ? ` · ${usage.reserved} 次请求处理中` : ''}
      </p>
      <section className="card usage-chart">
        <h2>近七天调用</h2>
        <div className="chart">
          {(usage.days || []).map((day) => (
            <div className="chart-column" key={day.date}>
              <span>{day.total}</span>
              <div className="bar-track">
                <div
                  style={{ height: `${Math.max(day.total ? 3 : 0, (day.total / max) * 100)}%` }}
                />
              </div>
              <span>{day.date.slice(5)}</span>
            </div>
          ))}
        </div>
        <p className="help">总调用量包含成功和失败请求。成功请求按接口标示的 x1 / x2 / x5 / x10 消耗额度，失败不扣额度。</p>
      </section>
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              <th>接口</th>
              <th>成功</th>
              <th>失败</th>
              <th>总请求</th>
            </tr>
          </thead>
          <tbody>
            {(usage.operations || []).map((operation) => (
              <tr key={operation.operationId}>
                <td>
                  <code>{operation.operationId}</code>
                </td>
                <td>{operation.successful}</td>
                <td>{operation.failed}</td>
                <td>{operation.total}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {!usage.operations?.length ? (
          <p className="empty">使用 API 后，接口调用记录会显示在这里。</p>
        ) : null}
      </div>
    </>
  );
}
