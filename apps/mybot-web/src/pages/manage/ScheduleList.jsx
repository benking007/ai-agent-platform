import ErrorNotice from '../../components/ErrorNotice.jsx';
import { useEffect, useState } from 'react';
import LazyDialog from '../../components/LazyDialog.jsx';
import { useOutletContext, useParams } from 'react-router-dom';
import { automationTheme } from '../../lib/automationTheme.js';
import { mybotsApi } from '../../api.js';
import { formatScheduleLabel } from '../../lib/thread.js';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import ManageScaffold from './ManageScaffold.jsx';
import RoutineWebhookPanel from './RoutineWebhookPanel.jsx';

const loadAutomationEditorDialog = () => import('../../features/automations/components/AutomationEditorDialog.jsx');

const CHANNEL_KEYS = {
  mybot: 'schedule.mybot',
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
  const { id: botId } = useParams();
  const { bots = [] } = useOutletContext();
  const themeStyle = automationTheme(bots.find((bot) => String(bot.id) === String(botId)));
  const [items, setItems] = useState([]);
  const [editingId, setEditingId] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [pendingId, setPendingId] = useState(null);
  const [webhookId, setWebhookId] = useState(null);

  useEffect(() => {
    if (!botId) return undefined;
    let cancelled = false;
    setLoading(true);
    mybotsApi.schedules(botId)
      .then((data) => {
        if (cancelled) return;
        setItems(Array.isArray(data?.items) ? data.items : []);
        setError('');
      })
      .catch((err) => {
        if (!cancelled) setError(err);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [botId, t, loadAttempt]);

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
      setError(err);
    } finally {
      setPendingId(null);
    }
  }

  return (
    <ManageScaffold
      title={t('manage.schedules')}
      backTo={`/${botId}/manage`}
    >
      {error ? <ErrorNotice error={error} pending={loading} onRetry={() => setLoadAttempt((value) => value + 1)} /> : null}
      {loading && !error ? <p className="manage-muted">{t('manage.loading')}</p> : null}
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
                <div className="schedule-actions">
                  <button type="button" className="schedule-edit" onClick={() => setEditingId(item.id)}>{t('schedule.advanced')}</button>
                  {item.plan_type === 'once' ? null : (
                    <button
                      type="button"
                      className="schedule-edit"
                      aria-expanded={webhookId === item.id ? 'true' : 'false'}
                      onClick={() => setWebhookId((current) => (current === item.id ? null : item.id))}
                    >
                      {t('routine.webhook')}
                    </button>
                  )}
                </div>
                {webhookId === item.id ? <RoutineWebhookPanel botId={botId} taskId={item.id} /> : null}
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
      {editingId != null ? <LazyDialog load={loadAutomationEditorDialog} title={t('schedule.advanced')} botId={botId} taskId={editingId} themeStyle={themeStyle} onClose={() => setEditingId(null)} onSaved={(saved) => setItems((current) => current.map((item) => String(item.id) === String(saved.id) ? { ...item, ...saved } : item))} /> : null}
    </ManageScaffold>
  );
}
