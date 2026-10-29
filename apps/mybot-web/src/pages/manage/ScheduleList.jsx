import { useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { mybotsApi, setToken } from '../../api.js';
import { formatScheduleLabel } from '../../lib/thread.js';
import { myfundAutomationsUrl } from '../../lib/myfundAutomations.js';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import ManageScaffold from './ManageScaffold.jsx';

const CHANNEL_KEYS = {
  wechat: 'schedule.wechat',
  feishu: 'schedule.feishu',
  dingtalk: 'schedule.dingtalk',
  email: 'schedule.email',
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

function channelLabel(code, t) {
  const key = String(code || '').trim().toLowerCase();
  if (!key) return '';
  if (key === 'qq') return 'QQ';
  if (key === 'telegram') return 'Telegram';
  return CHANNEL_KEYS[key] ? t(CHANNEL_KEYS[key]) : key;
}

export default function ScheduleList() {
  const { t } = useTranslation();
  const { botId } = useParams();
  const navigate = useNavigate();
  const [bots, setBots] = useState([]);
  const [items, setItems] = useState([]);
  const [channels, setChannels] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [pendingId, setPendingId] = useState(null);
  const [drawerOpen, setDrawerOpen] = useState(false);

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
        if (!cancelled) setError(err.message || t('chat.loadFailed'));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [botId, t]);

  function logout() {
    setToken('');
    navigate('/login', { replace: true });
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
      setError(err.message || t('schedule.updateFailed'));
    } finally {
      setPendingId(null);
    }
  }

  return (
    <ManageScaffold
      botId={botId}
      bots={bots}
      title={t('manage.schedules')}
      backTo={`/${botId}/manage`}
      drawerOpen={drawerOpen}
      onDrawerOpen={() => setDrawerOpen(true)}
      onDrawerClose={() => setDrawerOpen(false)}
      onLogout={logout}
    >
      <div className="schedule-toolbar">
        <a
          className="schedule-advanced"
          href={myfundAutomationsUrl()}
          target="_blank"
          rel="noreferrer"
        >
          {t('schedule.advanced')}
        </a>
      </div>
      {error ? <p className="error">{error}</p> : null}
      {loading ? <p className="manage-muted">{t('manage.loading')}</p> : null}
      {!loading && !error && items.length === 0 ? (
        <div className="manage-placeholder">
          <p>{t('schedule.emptyTitle')}</p>
          <p className="manage-muted">{t('schedule.emptyHint')}</p>
        </div>
      ) : null}
      <ul className="schedule-list">
        {items.map((item) => {
          const label = scheduleText(item);
          const detail = detailText(item);
          const notify = channelLabel(item.notify_channel, t);
          return (
            <li key={item.id} className="schedule-row">
              <div className="schedule-copy">
                <div className="schedule-title">
                  {item.name || t('schedule.untitled')}
                  {item.plan_type === 'once' ? <span className="schedule-once">{t('schedule.once')}</span> : null}
                </div>
                {label ? <div className="schedule-label">{label}</div> : null}
                {detail ? <p className="schedule-prompt">{detail}</p> : null}
                {notify ? <div className="schedule-notify">{t('schedule.notify', { channel: notify })}</div> : null}
                <a
                  className="schedule-edit"
                  href={myfundAutomationsUrl(item.id)}
                  target="_blank"
                  rel="noreferrer"
                >
                  {t('schedule.advanced')}
                </a>
              </div>
              <button
                type="button"
                className={item.enabled ? 'schedule-switch on' : 'schedule-switch'}
                role="switch"
                aria-checked={item.enabled ? 'true' : 'false'}
                aria-label={item.enabled ? t('schedule.turnOff') : t('schedule.turnOn')}
                disabled={pendingId === item.id}
                onClick={() => toggle(item)}
              />
            </li>
          );
        })}
      </ul>
      {channels.length > 0 ? (
        <section className="schedule-channels" aria-label={t('schedule.channels')}>
          <h2>{t('schedule.channels')}</h2>
          <p className="schedule-channel-note">{t('schedule.channelNote')}</p>
          <ul className="schedule-list">
            {channels.map((channel) => (
              <li key={channel.id} className="schedule-channel-row">
                <span className="schedule-title">{channel.label || channel.platform}</span>
                <span className="schedule-label">
                  {channel.kind === 'webhook' ? 'Webhook' : 'IM'}
                  {' · '}
                  {channel.enabled ? t('schedule.on') : t('schedule.off')}
                </span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </ManageScaffold>
  );
}
