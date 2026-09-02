import { useCallback, useEffect, useState } from 'react';
import { readCachedUser } from '../api/client.js';
import { formatRunTime } from '../lib/automationUtils.js';
import { useTranslation } from '../lib/i18n.js';
import { resolveUserTimezone } from '../lib/time.js';

export default function AutomationStats({
  api,
  hintKey,
  idPrefix = 'automation-stats',
  titleKey = 'automations.statsTitle',
}) {
  const { t } = useTranslation();
  const [statsType, setStatsType] = useState('');
  const [taskTypes, setTaskTypes] = useState([]);
  const [stats, setStats] = useState(null);
  const [statsLoading, setStatsLoading] = useState(false);
  const [statsError, setStatsError] = useState('');
  const [failedOpen, setFailedOpen] = useState(false);
  const [failedRuns, setFailedRuns] = useState([]);
  const [failedLoading, setFailedLoading] = useState(false);
  const [failedError, setFailedError] = useState('');
  const [logModal, setLogModal] = useState(null);
  const [toast, setToast] = useState('');

  const showToast = (text) => {
    setToast(text);
    window.setTimeout(() => setToast(''), 2800);
  };

  const loadStats = useCallback(async () => {
    setStatsLoading(true);
    setStatsError('');
    try {
      const data = await api.stats({ type: statsType || undefined });
      setStats(data);
      const returnedTypes = Array.isArray(data?.by_type)
        ? data.by_type.map((item) => item?.type).filter(Boolean)
        : [];
      setTaskTypes((current) => {
        if (!statsType) return returnedTypes;
        return Array.from(new Set([...current, statsType, ...returnedTypes]));
      });
    } catch (error) {
      setStatsError(error.message || t('automations.statsLoadFailed'));
    } finally {
      setStatsLoading(false);
    }
  }, [api, statsType, t]);

  useEffect(() => {
    loadStats();
  }, [loadStats]);

  const toggleFailedRuns = async () => {
    if (failedOpen) {
      setFailedOpen(false);
      return;
    }
    setFailedOpen(true);
    setFailedLoading(true);
    setFailedError('');
    try {
      const data = await api.failedRuns(50);
      setFailedRuns(Array.isArray(data?.runs) ? data.runs : []);
    } catch (error) {
      setFailedError(error.message || t('automations.failedRunsLoadFailed'));
    } finally {
      setFailedLoading(false);
    }
  };

  const viewFailedLog = async (run) => {
    setLogModal({ run, loading: true, log: '', error: '' });
    try {
      const data = await api.runLog(run.run_id);
      setLogModal({ run, loading: false, log: data?.log || '', error: '' });
    } catch (error) {
      setLogModal({
        run,
        loading: false,
        log: '',
        error: error.message || t('automations.logLoadFailed'),
      });
    }
  };

  const copyFailedLog = async () => {
    if (!logModal?.log) return;
    try {
      await navigator.clipboard.writeText(logModal.log);
      showToast(t('automations.logCopied'));
    } catch {
      showToast(t('automations.logCopyFailed'));
    }
  };

  const visibleFailedRuns = statsType
    ? failedRuns.filter((run) => run.type === statsType)
    : failedRuns;
  const selectId = `${idPrefix}-type`;

  return (
    <>
      <section className="auto-admin-stats">
        <div className="auto-admin-stats-head">
          <div>
            <h2>{t(titleKey)}</h2>
            <p>{t(hintKey)}</p>
          </div>
          <div className="auto-admin-stats-filter">
            <label htmlFor={selectId}>{t('automations.statsType')}</label>
            <select
              id={selectId}
              className="input"
              value={statsType}
              onChange={(event) => {
                setStatsType(event.target.value);
                setFailedOpen(false);
              }}
            >
              <option value="">{t('automations.statsAllTypes')}</option>
              {taskTypes.map((type) => (
                <option key={type} value={type}>{type}</option>
              ))}
            </select>
            <button type="button" className="btn-secondary" disabled={statsLoading} onClick={loadStats}>
              {t('common.refresh')}
            </button>
          </div>
        </div>
        {statsError && <div className="sample-note auto-admin-stats-error">{statsError}</div>}
        <div className="auto-admin-stat-grid" aria-busy={statsLoading}>
          <article className="auto-admin-stat-card">
            <span>{t('automations.statsTaskTotal')}</span>
            <strong>{stats?.task_total ?? '—'}</strong>
          </article>
          <article className="auto-admin-stat-card is-success">
            <span>{t('automations.statsTodaySuccess')}</span>
            <strong>{stats?.today_success ?? '—'}</strong>
          </article>
          <button type="button" className="auto-admin-stat-card is-failed" onClick={toggleFailedRuns}>
            <span>{t('automations.statsTodayFailed')}</span>
            <strong>{stats?.today_failed ?? '—'}</strong>
            <small>{t(failedOpen ? 'automations.collapseFailedRuns' : 'automations.expandFailedRuns')}</small>
          </button>
          <article className="auto-admin-stat-card is-running">
            <span>{t('automations.statsTodayRunning')}</span>
            <strong>{stats?.today_running ?? '—'}</strong>
          </article>
        </div>

        {failedOpen && (
          <div className="auto-admin-failed-list">
            <div className="auto-admin-failed-title">
              <strong>{t('automations.failedRunsTitle')}</strong>
              <span>{t('automations.failedRunsCount', { count: visibleFailedRuns.length })}</span>
            </div>
            {failedLoading && <div className="empty-state">{t('common.loading')}</div>}
            {failedError && <div className="sample-note">{failedError}</div>}
            {!failedLoading && !failedError && visibleFailedRuns.length === 0 && (
              <div className="empty-state">{t('automations.noFailedRunsToday')}</div>
            )}
            {!failedLoading && visibleFailedRuns.map((run) => (
              <div key={run.run_id} className="auto-admin-failed-row">
                <div>
                  <strong>{run.task_name || t('automations.deletedTask')}</strong>
                  <span>
                    {run.type || '—'} · {formatRunTime(run.time, resolveUserTimezone(readCachedUser()))}
                  </span>
                  <p>{run.error || t('automations.noFailureError')}</p>
                </div>
                <button type="button" className="btn-secondary" onClick={() => viewFailedLog(run)}>
                  {t('automations.viewLog')}
                </button>
              </div>
            ))}
          </div>
        )}
      </section>

      {logModal && (
        <div className="modal-overlay" onClick={() => setLogModal(null)}>
          <div className="modal-card wl-dialog auto-log-modal" onClick={(event) => event.stopPropagation()}>
            <div className="modal-header">
              <div>
                <h2 className="modal-title">{t('automations.failureLogTitle')}</h2>
                <p className="modal-desc">
                  {logModal.run?.task_name || t('automations.deletedTask')} · #{logModal.run?.run_id}
                </p>
              </div>
              <button type="button" className="wl-close-circle" onClick={() => setLogModal(null)} aria-label={t('common.close')}>
                ×
              </button>
            </div>
            {logModal.loading && <div className="empty-state">{t('automations.logLoading')}</div>}
            {logModal.error && <div className="auth-error">{logModal.error}</div>}
            {!logModal.loading && !logModal.error && (
              <pre className="auto-log-text">{logModal.log || t('automations.noLog')}</pre>
            )}
            <div className="modal-actions">
              <button type="button" className="btn-secondary" onClick={() => setLogModal(null)}>
                {t('common.close')}
              </button>
              <button type="button" className="btn-primary" disabled={!logModal.log} onClick={copyFailedLog}>
                {t('automations.copyLog')}
              </button>
            </div>
          </div>
        </div>
      )}

      {toast && <div className="auto-toast">{toast}</div>}
    </>
  );
}
