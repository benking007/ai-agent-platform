import { useCallback, useEffect, useMemo, useState } from 'react';
import { readCachedUser } from '../api/client.js';
import { formatRunTime, taskTypeLabel } from '../lib/automationUtils.js';
import { useTranslation } from '../lib/i18n.js';
import { resolveUserTimezone } from '../lib/time.js';
import AutomationRunDetailModal from './AutomationRunDetailModal.jsx';

const RUNS_PAGE_SIZE = 20;
const RUNS_FETCH_LIMIT = 50;

function shanghaiDateInputValue(value = new Date()) {
  return new Date(value).toLocaleDateString('en-CA', { timeZone: 'Asia/Shanghai' });
}

export default function AutomationStats({
  api,
  hintKey,
  idPrefix = 'automation-stats',
  titleKey = 'automations.statsTitle',
}) {
  const { t } = useTranslation();
  const [statsType, setStatsType] = useState('');
  const [statsDate, setStatsDate] = useState(() => shanghaiDateInputValue());
  const [taskTypes, setTaskTypes] = useState([]);
  const [stats, setStats] = useState(null);
  const [statsLoading, setStatsLoading] = useState(false);
  const [statsError, setStatsError] = useState('');
  const [listKind, setListKind] = useState(null);
  const [listRuns, setListRuns] = useState([]);
  const [listLoading, setListLoading] = useState(false);
  const [listError, setListError] = useState('');
  const [listPage, setListPage] = useState(1);
  const [detailRun, setDetailRun] = useState(null);

  const query = useMemo(() => ({
    type: statsType || undefined,
    date: statsDate || 'today',
  }), [statsDate, statsType]);

  const todayValue = shanghaiDateInputValue();
  const dateLabel = statsDate && statsDate !== todayValue
    ? statsDate
    : t('automations.statsTodayLabel');

  const loadStats = useCallback(async () => {
    setStatsLoading(true);
    setStatsError('');
    try {
      const data = await api.stats(query);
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
  }, [api, query, statsType, t]);

  useEffect(() => {
    loadStats();
  }, [loadStats]);

  useEffect(() => {
    if (!listKind) return undefined;
    let cancelled = false;
    setListLoading(true);
    setListError('');
    const loader = listKind === 'success' ? api.successRuns : api.failedRuns;
    loader({ ...query, limit: RUNS_FETCH_LIMIT })
      .then((data) => {
        if (cancelled) return;
        setListRuns(Array.isArray(data?.runs) ? data.runs : []);
        setListPage(1);
      })
      .catch((error) => {
        if (cancelled) return;
        setListError(
          error.message
          || t(listKind === 'success' ? 'automations.successRunsLoadFailed' : 'automations.failedRunsLoadFailed'),
        );
      })
      .finally(() => {
        if (!cancelled) setListLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [api, listKind, query, t]);

  const toggleRuns = (kind) => {
    setListKind((current) => (current === kind ? null : kind));
  };

  const totalPages = Math.max(1, Math.ceil(listRuns.length / RUNS_PAGE_SIZE));
  const page = Math.min(listPage, totalPages);
  const visibleRuns = listRuns.slice((page - 1) * RUNS_PAGE_SIZE, page * RUNS_PAGE_SIZE);
  const selectId = `${idPrefix}-type`;
  const dateId = `${idPrefix}-date`;

  return (
    <>
      <section className="auto-admin-stats">
        <div className="auto-admin-stats-head">
          <div>
            <h2>{t(titleKey)}</h2>
            <p>{t(hintKey)}</p>
          </div>
          <div className="auto-admin-stats-filter">
            <label htmlFor={dateId}>{t('automations.statsDate')}</label>
            <input
              id={dateId}
              type="date"
              className="input"
              value={statsDate}
              onChange={(event) => {
                setStatsDate(event.target.value || shanghaiDateInputValue());
                setListKind(null);
              }}
            />
            <label htmlFor={selectId}>{t('automations.statsType')}</label>
            <select
              id={selectId}
              className="input"
              value={statsType}
              onChange={(event) => {
                setStatsType(event.target.value);
                setListKind(null);
              }}
            >
              <option value="">{t('automations.statsAllTypes')}</option>
              {taskTypes.map((type) => (
                <option key={type} value={type}>{taskTypeLabel(type, t)}</option>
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
          <button
            type="button"
            className={`auto-admin-stat-card is-success${listKind === 'success' ? ' is-open' : ''}`}
            onClick={() => toggleRuns('success')}
          >
            <span>{t('automations.statsDateSuccess', { date: dateLabel })}</span>
            <strong>{stats?.today_success ?? '—'}</strong>
            <small>
              {t(listKind === 'success' ? 'automations.collapseSuccessRuns' : 'automations.expandSuccessRuns')}
            </small>
          </button>
          <button
            type="button"
            className={`auto-admin-stat-card is-failed${listKind === 'failed' ? ' is-open' : ''}`}
            onClick={() => toggleRuns('failed')}
          >
            <span>{t('automations.statsDateFailed', { date: dateLabel })}</span>
            <strong>{stats?.today_failed ?? '—'}</strong>
            <small>
              {t(listKind === 'failed' ? 'automations.collapseFailedRuns' : 'automations.expandFailedRuns')}
            </small>
          </button>
          <article className="auto-admin-stat-card is-running">
            <span>{t('automations.statsDateRunning', { date: dateLabel })}</span>
            <strong>{stats?.today_running ?? '—'}</strong>
          </article>
        </div>

        {listKind && (
          <div className="auto-admin-failed-list">
            <div className="auto-admin-failed-title">
              <strong>
                {t(
                  listKind === 'success' ? 'automations.successRunsTitle' : 'automations.failedRunsTitleDated',
                  { date: dateLabel },
                )}
              </strong>
              <span>{t('automations.failedRunsCount', { count: listRuns.length })}</span>
            </div>
            {listLoading && <div className="empty-state">{t('common.loading')}</div>}
            {listError && <div className="sample-note">{listError}</div>}
            {!listLoading && !listError && visibleRuns.length === 0 && (
              <div className="empty-state">
                {t(listKind === 'success' ? 'automations.noSuccessRuns' : 'automations.noFailedRuns')}
              </div>
            )}
            {!listLoading && visibleRuns.map((run) => (
              <div key={run.run_id} className={`auto-admin-failed-row is-${listKind}`}>
                <div>
                  <strong>{run.task_name || t('automations.deletedTask')}</strong>
                  <span>
                    {taskTypeLabel(run.type, t)} · {formatRunTime(run.time, resolveUserTimezone(readCachedUser()))}
                  </span>
                  <p>
                    {listKind === 'failed'
                      ? (run.error || t('automations.noFailureError'))
                      : (run.warning || t('automations.noSuccessNote'))}
                  </p>
                </div>
                <button type="button" className="btn-secondary" onClick={() => setDetailRun(run)}>
                  {t('automations.viewDetail')}
                </button>
              </div>
            ))}
            {!listLoading && listRuns.length > RUNS_PAGE_SIZE && (
              <div className="transaction-pagination auto-admin-runs-pager">
                <button
                  type="button"
                  className="btn-ghost"
                  disabled={page <= 1}
                  onClick={() => setListPage((value) => Math.max(1, value - 1))}
                >
                  {t('common.previous')}
                </button>
                <span>{t('common.page', { page })} / {totalPages}</span>
                <button
                  type="button"
                  className="btn-ghost"
                  disabled={page >= totalPages}
                  onClick={() => setListPage((value) => Math.min(totalPages, value + 1))}
                >
                  {t('common.next')}
                </button>
              </div>
            )}
          </div>
        )}
      </section>

      {detailRun && (
        <AutomationRunDetailModal
          api={api}
          run={detailRun}
          onClose={() => setDetailRun(null)}
        />
      )}
    </>
  );
}
