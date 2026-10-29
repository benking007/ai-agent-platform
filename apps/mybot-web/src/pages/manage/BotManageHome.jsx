import { useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { mybotsApi, setToken } from '../../api.js';
import BotFace from '../../components/BotFace.jsx';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import ManageScaffold from './ManageScaffold.jsx';

function RowIcon({ kind }) {
  if (kind === 'expert') {
    return (
      <span className="manage-row-icon" aria-hidden="true">
        {'<>'}
      </span>
    );
  }
  if (kind === 'memo') {
    return (
      <span className="manage-row-icon" aria-hidden="true">
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
          <path d="M7 3h8l4 4v14H7z" />
          <path d="M15 3v5h5" />
          <path d="M10 12h6M10 16h4" />
        </svg>
      </span>
    );
  }
  if (kind === 'schedule') {
    return (
      <span className="manage-row-icon" aria-hidden="true">
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
          <circle cx="12" cy="12" r="8" />
          <path d="M12 7v5l3 2" />
        </svg>
      </span>
    );
  }
  return (
    <span className="manage-row-icon" aria-hidden="true">
      <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
        <path d="M7 4h10v16H7z" />
        <path d="M10 8h6M10 12h6M10 16h4" />
      </svg>
    </span>
  );
}

function ManageRow({ to, kind, label, badge }) {
  return (
    <Link to={to} className="manage-row">
      <RowIcon kind={kind} />
      <span className="manage-row-label">{label}</span>
      {badge ? <span className="manage-row-badge">{badge}</span> : null}
      <span className="manage-row-chevron" aria-hidden="true">›</span>
    </Link>
  );
}

export default function BotManageHome() {
  const { t } = useTranslation();
  const { botId } = useParams();
  const navigate = useNavigate();
  const [bots, setBots] = useState([]);
  const [stats, setStats] = useState({ in_progress: 0, completed: 0 });
  const [scheduleEnabled, setScheduleEnabled] = useState(0);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [error, setError] = useState('');

  const bot = bots.find((item) => String(item.id) === String(botId));

  useEffect(() => {
    let cancelled = false;
    mybotsApi.list()
      .then((data) => {
        if (!cancelled) setBots(data.bots || []);
      })
      .catch((err) => {
        if (!cancelled) setError(err.message || t('manage.loadFailed'));
      });
    return () => {
      cancelled = true;
    };
  }, [botId]);

  useEffect(() => {
    if (!botId) return undefined;
    let cancelled = false;
    mybotsApi.expertCallStats(botId)
      .then((data) => {
        if (!cancelled) {
          setStats({
            in_progress: Number(data?.in_progress) || 0,
            completed: Number(data?.completed) || 0,
          });
        }
      })
      .catch(() => {
        if (!cancelled) setStats({ in_progress: 0, completed: 0 });
      });
    return () => {
      cancelled = true;
    };
  }, [botId]);

  useEffect(() => {
    if (!botId) return undefined;
    let cancelled = false;
    mybotsApi.schedules(botId)
      .then((data) => {
        if (!cancelled) setScheduleEnabled(Number(data?.enabled_count) || 0);
      })
      .catch(() => {
        if (!cancelled) setScheduleEnabled(0);
      });
    return () => {
      cancelled = true;
    };
  }, [botId]);

  function logout() {
    setToken('');
    navigate('/login', { replace: true });
  }

  const expertBadge = stats.in_progress > 0
    ? t('manage.inProgress', { count: stats.in_progress })
    : (stats.completed > 0 ? t('manage.completed', { count: stats.completed }) : null);

  return (
    <ManageScaffold
      botId={botId}
      bots={bots}
      title={t('manage.title')}
      backTo={`/${botId}`}
      drawerOpen={drawerOpen}
      onDrawerOpen={() => setDrawerOpen(true)}
      onDrawerClose={() => setDrawerOpen(false)}
      onLogout={logout}
    >
      {error ? <p className="error">{error}</p> : null}
      {bot ? (
        <div className="manage-profile">
          <BotFace bot={bot} size="lg" animated={false} />
          <h2 className="manage-bot-name">{bot.name}</h2>
          <Link to={`/${botId}/manage/edit`} className="manage-edit-link">
            {t('bot.edit')}
          </Link>
        </div>
      ) : (
        <p className="manage-muted">{t('manage.loading')}</p>
      )}
      <nav className="manage-menu" aria-label={t('manage.title')}>
        <ManageRow
          to={`/${botId}/manage/expert`}
          kind="expert"
          label={t('manage.expert')}
          badge={expertBadge}
        />
        <ManageRow
          to={`/${botId}/manage/schedules`}
          kind="schedule"
          label={t('manage.schedules')}
          badge={t('manage.enabledCount', { count: scheduleEnabled })}
        />
        <ManageRow
          to={`/${botId}/manage/library`}
          kind="library"
          label={t('manage.library')}
        />
        <ManageRow
          to={`/${botId}/manage/memos`}
          kind="memo"
          label={t('manage.memos')}
        />
      </nav>
    </ManageScaffold>
  );
}
