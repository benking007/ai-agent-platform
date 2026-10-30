import { useEffect, useRef, useState } from 'react';
import { Link, useNavigate, useOutletContext, useParams } from 'react-router-dom';
import { mybotsApi } from '../../api.js';
import BotFace from '../../components/BotFace.jsx';
import DeleteBotDialog from '../../components/DeleteBotDialog.jsx';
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
  const { id: botId } = useParams();
  const { bots, removeBot, directoryError } = useOutletContext();
  const navigate = useNavigate();
  const [stats, setStats] = useState({ in_progress: 0, completed: 0 });
  const [scheduleEnabled, setScheduleEnabled] = useState(0);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState('');
  const deleteButtonRef = useRef(null);
  const deleteLockRef = useRef(false);
  const deleteGenerationRef = useRef(0);

  const bot = bots.find((item) => String(item.id) === String(botId));

  useEffect(() => {
    deleteGenerationRef.current += 1;
    setConfirmDelete(false);
    setDeleting(false);
    setDeleteError('');
    return () => { deleteGenerationRef.current += 1; };
  }, [botId]);

  async function deleteBot() {
    if (!confirmDelete || deleteLockRef.current || !bot) return;
    deleteLockRef.current = true;
    setDeleting(true);
    setDeleteError('');
    const generation = deleteGenerationRef.current;
    try {
      await mybotsApi.delete(botId);
      removeBot(botId);
      if (generation !== deleteGenerationRef.current) return;
      const remaining = bots.filter((item) => String(item.id) !== String(botId));
      navigate(remaining[0] ? `/${remaining[0].id}` : '/new', { replace: true });
    } catch (err) {
      if (generation === deleteGenerationRef.current) {
        setDeleteError(t(err.status === 409 ? 'bot.deleteBusy' : 'bot.deleteFailed'));
      }
    } finally {
      deleteLockRef.current = false;
      if (generation === deleteGenerationRef.current) setDeleting(false);
    }
  }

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

  const expertBadge = stats.in_progress > 0
    ? t('manage.inProgress', { count: stats.in_progress })
    : (stats.completed > 0 ? t('manage.completed', { count: stats.completed }) : null);

  return (
    <ManageScaffold
      title={t('manage.title')}
      backTo={`/${botId}`}
    >
      <div className="manage-profile" aria-busy={!bot && !directoryError}>
        <div className="manage-profile-avatar">
          {bot ? <BotFace bot={bot} size="lg" animated={false} /> : (
            <span className="manage-skeleton manage-skeleton-avatar" aria-hidden="true" />
          )}
        </div>
        <h2 className="manage-bot-name" title={bot?.name} aria-hidden={!bot}>
          {bot ? <span className="manage-bot-name-text">{bot.name}</span> : <span className="manage-skeleton manage-skeleton-name" />}
        </h2>
        {bot ? (
          <Link to={`/${botId}/manage/edit`} className="manage-edit-link">
            {t('bot.edit')}
          </Link>
        ) : (
          <span className="manage-edit-link manage-edit-placeholder" aria-hidden="true">
            {t('bot.edit')}
          </span>
        )}
      </div>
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
      <button
        type="button"
        className="manage-delete-bot"
        disabled={!bot}
        aria-hidden={!bot}
        ref={deleteButtonRef}
        onClick={() => { if (bot) { setDeleteError(''); setConfirmDelete(true); } }}
      >
        {t('bot.delete')}
      </button>
      {bot && confirmDelete ? (
        <DeleteBotDialog
          bot={bot}
          busy={deleting}
          error={deleteError}
          triggerRef={deleteButtonRef}
          onCancel={() => { if (!deleteLockRef.current) setConfirmDelete(false); }}
          onConfirm={() => { void deleteBot(); }}
        />
      ) : null}
    </ManageScaffold>
  );
}
