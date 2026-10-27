import { useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { mybotsApi, setToken } from '../../api.js';
import { formatScheduleLabel } from '../../lib/thread.js';
import { myfundAutomationsUrl } from '../../lib/myfundAutomations.js';
import ManageScaffold from './ManageScaffold.jsx';

const CHANNEL_LABELS = {
  wechat: '微信',
  feishu: '飞书',
  dingtalk: '钉钉',
  qq: 'QQ',
  telegram: 'Telegram',
  email: '邮件',
};

function scheduleText(item) {
  return formatScheduleLabel({
    schedule_type: item?.schedule_type,
    schedule_value: item?.schedule_value,
    timezone: item?.timezone,
  });
}

function detailText(item) {
  const prompt = String(item?.prompt || '').trim();
  if (prompt) return prompt;
  return String(item?.description || '').trim();
}

function channelLabel(code) {
  const key = String(code || '').trim().toLowerCase();
  if (!key) return '';
  return CHANNEL_LABELS[key] || key;
}

export default function ScheduleList() {
  const { botId } = useParams();
  const navigate = useNavigate();
  const [bots, setBots] = useState([]);
  const [items, setItems] = useState([]);
  const [channels, setChannels] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [pendingId, setPendingId] = useState(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [draft, setDraft] = useState('');
  const [creating, setCreating] = useState(false);

  useEffect(() => {
    let cancelled = false;
    mybotsApi.list()
      .then((data) => {
        if (!cancelled) setBots(data.bots || []);
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (!botId) return undefined;
    let cancelled = false;
    setLoading(true);
    mybotsApi.schedules(botId)
      .then((data) => {
        if (cancelled) return;
        setItems(Array.isArray(data?.items) ? data.items : []);
        setChannels(Array.isArray(data?.notify_channels) ? data.notify_channels : []);
        setError('');
      })
      .catch((err) => {
        if (!cancelled) setError(err.message || '加载失败');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [botId]);

  function logout() {
    setToken('');
    navigate('/login', { replace: true });
  }

  async function createSchedule(event) {
    event.preventDefault();
    const text = draft.trim();
    if (!text || creating || !botId) return;
    setCreating(true);
    setError('');
    try {
      const created = await mybotsApi.createSchedule(botId, { text });
      setItems((prev) => [created, ...prev.filter((row) => row.id !== created.id)]);
      setDraft('');
    } catch (err) {
      setError(err.message || '创建失败');
    } finally {
      setCreating(false);
    }
  }

  async function toggle(item) {
    if (!item || pendingId != null) return;
    const next = !item.enabled;
    setPendingId(item.id);
    setError('');
    setItems((prev) => prev.map((row) => (
      row.id === item.id ? { ...row, enabled: next } : row
    )));
    try {
      const saved = await mybotsApi.updateSchedule(botId, item.id, { enabled: next });
      setItems((prev) => prev.map((row) => (row.id === item.id ? { ...row, ...saved } : row)));
    } catch (err) {
      setItems((prev) => prev.map((row) => (
        row.id === item.id ? { ...row, enabled: item.enabled } : row
      )));
      setError(err.message || '更新失败');
    } finally {
      setPendingId(null);
    }
  }

  return (
    <ManageScaffold
      botId={botId}
      bots={bots}
      title="定时任务"
      backTo={`/${botId}/manage`}
      drawerOpen={drawerOpen}
      onDrawerOpen={() => setDrawerOpen(true)}
      onDrawerClose={() => setDrawerOpen(false)}
      onLogout={logout}
    >
      <form className="schedule-create" onSubmit={createSchedule}>
        <input
          value={draft}
          placeholder="例如：每天早上 9 点提醒我看自选"
          maxLength={500}
          onChange={(event) => setDraft(event.target.value)}
          aria-label="用一句话创建定时任务"
        />
        <button type="submit" disabled={creating || !draft.trim()}>
          {creating ? '创建中…' : '创建'}
        </button>
      </form>
      <div className="schedule-toolbar">
        <a
          className="schedule-advanced"
          href={myfundAutomationsUrl()}
          target="_blank"
          rel="noreferrer"
        >
          高级编辑
        </a>
      </div>
      {error ? <p className="error">{error}</p> : null}
      {loading ? <p className="manage-muted">加载中…</p> : null}
      {!loading && !error && items.length === 0 ? (
        <div className="manage-placeholder">
          <p>还没有定时任务</p>
          <p className="manage-muted">写一句时间，或在对话里让 bot 创建。</p>
        </div>
      ) : null}
      <ul className="schedule-list">
        {items.map((item) => {
          const label = scheduleText(item);
          const detail = detailText(item);
          const notify = channelLabel(item.notify_channel);
          return (
            <li key={item.id} className="schedule-row">
              <div className="schedule-copy">
                <div className="schedule-title">
                  {item.name || '未命名任务'}
                  {item.plan_type === 'once' ? <span className="schedule-once">一次</span> : null}
                </div>
                {label ? <div className="schedule-label">{label}</div> : null}
                {detail ? <p className="schedule-prompt">{detail}</p> : null}
                {notify ? <div className="schedule-notify">通知 · {notify}</div> : null}
                <a
                  className="schedule-edit"
                  href={myfundAutomationsUrl(item.id)}
                  target="_blank"
                  rel="noreferrer"
                >
                  高级编辑
                </a>
              </div>
              <button
                type="button"
                className={item.enabled ? 'schedule-switch on' : 'schedule-switch'}
                role="switch"
                aria-checked={item.enabled ? 'true' : 'false'}
                aria-label={item.enabled ? '关闭定时任务' : '开启定时任务'}
                disabled={pendingId === item.id}
                onClick={() => toggle(item)}
              />
            </li>
          );
        })}
      </ul>
      {channels.length > 0 ? (
        <section className="schedule-channels" aria-label="通知渠道">
          <h2>通知渠道</h2>
          <p className="schedule-channel-note">沿用已绑定的 IM / Webhook，这里不会新建触发器。</p>
          <ul className="schedule-list">
            {channels.map((channel) => (
              <li key={channel.id} className="schedule-channel-row">
                <span className="schedule-title">{channel.label || channel.platform}</span>
                <span className="schedule-label">
                  {channel.kind === 'webhook' ? 'Webhook' : 'IM'}
                  {' · '}
                  {channel.enabled ? '已开启' : '未开启'}
                </span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </ManageScaffold>
  );
}
