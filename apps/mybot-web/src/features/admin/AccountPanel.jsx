import { useEffect, useState } from 'react';
import { adminText } from '../../lib/adminPayload.js';
import { adminApi } from './adminApi.js';
import { Block, Status, useBusy } from './ui.jsx';

export default function AccountPanel({ language }) {
  const text = (zh, en) => adminText(language, zh, en);
  const [stats, setStats] = useState(null);
  const [users, setUsers] = useState([]);
  const [total, setTotal] = useState(0);
  const [query, setQuery] = useState('');
  const [maintenance, setMaintenance] = useState(false);
  const [loadError, setLoadError] = useState('');
  const { busy, error, ok, run } = useBusy();

  async function load(nextQuery = query) {
    const [statsBody, usersBody, flag] = await Promise.all([
      adminApi.userStats().catch((err) => ({ error: err.message || '统计加载失败' })),
      adminApi.users({ q: nextQuery, limit: 50, offset: 0 }).catch((err) => ({ error: err.message || '用户加载失败' })),
      adminApi.maintenance(),
    ]);
    setStats(statsBody?.error ? null : statsBody);
    setUsers(usersBody?.items || []);
    setTotal(Number(usersBody?.total || 0));
    setMaintenance(Boolean(flag?.enabled));
    const problems = [statsBody?.error, usersBody?.error].filter(Boolean);
    if (problems.length) throw new Error(problems.join('；'));
  }

  useEffect(() => {
    let live = true;
    load().catch((err) => { if (live) setLoadError(err.message || '加载失败'); });
    return () => { live = false; };
  }, []);

  return (
    <div className="admin-stack">
      <Block title={text('账号与角色', 'Accounts and roles')} hint={text('改角色、停用账号、加减积分。自己的积分仍在账号弹层里。', 'Change roles, disable accounts, and adjust points. Personal points stay in the account dialog.')}>
        {loadError ? <p className="admin-error" role="alert">{loadError}</p> : null}
        <Status error={error} ok={ok} />
        {stats ? (
          <dl className="admin-stats">
            <div><dt>{text('用户', 'Users')}</dt><dd>{stats.total_users}</dd></div>
            <div><dt>{text('今日新增', 'New today')}</dt><dd>{stats.today_new}</dd></div>
            <div><dt>{text('启用', 'Enabled')}</dt><dd>{stats.active_users}</dd></div>
            <div><dt>{text('停用', 'Disabled')}</dt><dd>{stats.disabled_users}</dd></div>
            <div><dt>{text('管理员', 'Admins')}</dt><dd>{stats.admin_count}</dd></div>
          </dl>
        ) : null}
        <form className="admin-row" onSubmit={(event) => { event.preventDefault(); run(() => load(query), text('已刷新', 'Refreshed')); }}>
          <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder={text('用户名或邮箱', 'Username or email')} aria-label={text('搜索用户', 'Search users')} />
          <button type="submit" disabled={busy}>{text('搜索', 'Search')}</button>
          {loadError ? null : <span className="admin-muted">{text(`共 ${total} 人`, `${total} people`)}</span>}
        </form>
        <div className="admin-table-wrap">
          <table className="admin-table">
            <thead>
              <tr>
                <th>ID</th>
                <th>{text('用户', 'User')}</th>
                <th>{text('角色', 'Role')}</th>
                <th>{text('状态', 'Status')}</th>
                <th>{text('积分', 'Points')}</th>
              </tr>
            </thead>
            <tbody>
              {users.map((user) => (
                <tr key={user.id}>
                  <td>{user.id}</td>
                  <td>{user.username}<span className="admin-muted">{user.email || text('无邮箱', 'No email')}</span></td>
                  <td>
                    <select aria-label={`${user.username} role`} value={user.role} disabled={busy} onChange={(event) => run(async () => { await adminApi.patchUser(user.id, { role: event.target.value }); await load(); }, text('角色已更新', 'Role updated'))}>
                      <option value="user">user</option>
                      <option value="admin">admin</option>
                    </select>
                  </td>
                  <td>
                    <button type="button" disabled={busy} onClick={() => run(async () => { await adminApi.patchUser(user.id, { enabled: user.enabled ? 0 : 1 }); await load(); }, text('状态已更新', 'Status updated'))}>
                      {user.enabled ? text('停用', 'Disable') : text('启用', 'Enable')}
                    </button>
                  </td>
                  <td>
                    <PointsAdjust user={user} busy={busy} text={text} onSave={(delta, note) => run(async () => { await adminApi.points(user.id, { delta, note }); await load(); }, text('积分已调整', 'Points adjusted'))} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Block>
      <Block title={text('维护开关', 'Maintenance')} hint={text('打开后普通请求进入维护状态。', 'When on, ordinary requests enter maintenance.')}>
        <button type="button" disabled={busy} onClick={() => run(async () => { const next = await adminApi.setMaintenance(!maintenance); setMaintenance(Boolean(next?.enabled)); }, maintenance ? text('已关闭维护', 'Maintenance off') : text('已打开维护', 'Maintenance on'))}>
          {maintenance ? text('关闭维护', 'Turn maintenance off') : text('打开维护', 'Turn maintenance on')}
        </button>
      </Block>
    </div>
  );
}

function PointsAdjust({ user, busy, text, onSave }) {
  const [delta, setDelta] = useState('');
  const [note, setNote] = useState('');
  return (
    <form className="admin-row" onSubmit={(event) => { event.preventDefault(); const amount = Number(delta); if (!Number.isInteger(amount) || amount === 0) return; onSave(amount, note.trim() || undefined); setDelta(''); }}>
      <span>{user.points ?? '—'}</span>
      <input value={delta} onChange={(event) => setDelta(event.target.value)} inputMode="numeric" placeholder="+/-" aria-label={`${user.username} points`} />
      <input value={note} onChange={(event) => setNote(event.target.value)} placeholder={text('备注', 'Note')} aria-label={`${user.username} note`} />
      <button type="submit" disabled={busy}>{text('调整', 'Adjust')}</button>
    </form>
  );
}
