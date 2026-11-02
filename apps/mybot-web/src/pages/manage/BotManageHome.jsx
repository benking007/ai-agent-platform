import { useEffect, useRef, useState } from 'react';
import { Link, useNavigate, useOutletContext, useParams, useSearchParams } from 'react-router-dom';
import { mybotsApi } from '../../api.js';
import BotFace from '../../components/BotFace.jsx';
import DeleteBotDialog from '../../components/DeleteBotDialog.jsx';
import AnalysisHistoryDialog from '../../components/AnalysisHistoryDialog.jsx';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import ManageScaffold from './ManageScaffold.jsx';
import LazyDialog from '../../components/LazyDialog.jsx';
import { botSkillsLoadingShell } from '../../components/lazyDialogShells.js';
import { automationTheme } from '../../lib/automationTheme.js';
import { botSkillsApi } from '../../features/skills/api.js';
import { agreementCount, workAgreementText } from '../../lib/workAgreement.js';
import { botSharePageText } from '../../lib/botSharePageStrings.js';
const loadSkillsDialog = () => import('../../features/skills/SkillsDialog.jsx');

function RowIcon({ kind }) {
  if (kind === 'role') {
    return <span className="manage-row-icon" aria-hidden="true"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"><circle cx="12" cy="8" r="4" /><path d="M4 21a8 8 0 0 1 16 0M18 3h4M20 1v4" /></svg></span>;
  }
  if (kind === 'shares') {
    return <span className="manage-row-icon" aria-hidden="true"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"><circle cx="18" cy="5" r="3" /><circle cx="6" cy="12" r="3" /><circle cx="18" cy="19" r="3" /><path d="m8.6 10.5 6.8-4M8.6 13.5l6.8 4" /></svg></span>;
  }
  if (kind === 'skills') {
    return (
      <span className="manage-row-icon" aria-hidden="true">
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round">
          <path d="m12 3 9 9-9 9-9-9z" />
        </svg>
      </span>
    );
  }
  if (kind === 'analysis') {
    return (
      <span className="manage-row-icon" aria-hidden="true">
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"><path d="M4 5h16v14H4zM8 15v-3M12 15V9M16 15v-5" /></svg>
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

function ManageRow({ to, onClick, kind, label, badge, buttonRef }) {
  const Tag = to ? Link : 'button';
  return (
    <Tag {...(to ? { to } : { type: 'button', onClick })} ref={buttonRef} className="manage-row">
      <RowIcon kind={kind} />
      <span className="manage-row-label">{label}</span>
      {badge ? <span className="manage-row-badge">{badge}</span> : null}
      <span className="manage-row-chevron" aria-hidden="true">›</span>
    </Tag>
  );
}

export default function BotManageHome() {
  const { t, language } = useTranslation();
  const { id: botId } = useParams();
  const { bots, removeBot, directoryError } = useOutletContext();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const analysisHistoryOpen = searchParams.get('analysis') === 'history';
  const historyTriggerRef = useRef(null);
  const historyAnchorRef = useRef(null);
  const [skillsOpen, setSkillsOpen] = useState(false);
  const [skillCount, setSkillCount] = useState(0);
  const [skillsRevision, setSkillsRevision] = useState(0);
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
        setDeleteError(err.status === 409 ? t('bot.deleteBusy') : err);
      }
    } finally {
      deleteLockRef.current = false;
      if (generation === deleteGenerationRef.current) setDeleting(false);
    }
  }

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

  useEffect(() => { const controller = new AbortController(); botSkillsApi(botId).list(controller.signal).then((data) => { if (!controller.signal.aborted) setSkillCount(data.enabled_count || 0); }).catch(() => {}); return () => controller.abort(); }, [botId, skillsRevision]);

  function setAnalysisHistoryOpen(open) {
    setSearchParams((previous) => {
      const next = new URLSearchParams(previous);
      if (open) next.set('analysis', 'history');
      else next.delete('analysis');
      return next;
    }, { replace: true });
  }

  return (
    <ManageScaffold
      title={t('manage.title')}
      backTo={`/${botId}`}
      centered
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
      <nav className="manage-menu" aria-label={t('manage.title')} ref={historyAnchorRef}>
        <ManageRow to={`/${botId}/manage/work-agreement`} kind="role" label={workAgreementText(language, 'title')} badge={workAgreementText(language, 'count', { count: agreementCount(bot?.work_agreement) })} />
        <ManageRow
          onClick={() => setAnalysisHistoryOpen(true)}
          buttonRef={historyTriggerRef}
          kind="analysis"
          label={t('manage.analysisHistory')}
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
        <ManageRow
          onClick={() => setSkillsOpen(true)}
          kind="skills"
          label={t('skills.title')}
          badge={t('skills.count', { count: skillCount })}
        />
        <ManageRow to={`/${botId}/manage/shares`} kind="shares" label={botSharePageText(language, 'title')} />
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
      {bot && analysisHistoryOpen ? <AnalysisHistoryDialog key={botId} botId={botId} anchorRef={historyAnchorRef} triggerRef={historyTriggerRef} onClose={() => setAnalysisHistoryOpen(false)} /> : null}
      {bot && skillsOpen ? <LazyDialog load={loadSkillsDialog} Fallback={botSkillsLoadingShell} title={t('skills.title')} botId={botId} themeStyle={automationTheme(bot)} onClose={() => setSkillsOpen(false)} onChanged={() => setSkillsRevision((value) => value + 1)} /> : null}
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
