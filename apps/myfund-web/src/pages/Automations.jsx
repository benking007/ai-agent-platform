import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import AppShell from '../components/AppShell.jsx';
import AutomationCreateWizard from '../components/AutomationCreateWizard.jsx';
import AutomationDetailModal from '../components/AutomationDetailModal.jsx';
import AutomationStats from '../components/AutomationStats.jsx';
import ConfirmDialog from '../components/ConfirmDialog.jsx';
import { RunFixSchedulerButton, RunWarningBadge, RunWarningText } from '../components/RunWarningMark.jsx';
import SupplementModal from '../components/SupplementModal.jsx';
import TaskSchedulerModal from '../components/TaskSchedulerModal.jsx';
import { automationsApi, readCachedUser } from '../api/client.js';
import { resolveUserTimezone } from '../lib/time.js';
import { useTranslation } from '../lib/i18n.js';
import {
  BUILDING_POLL_INTERVAL_MS,
  MANUAL_RUN_POLL,
  RUNS_PAGE_SIZE,
  canMutateAutomation,
  canOpenAutomationDetail,
  canRebuildAutomation,
  canRunAutomation,
  fixScriptErrorMessage,
  fixScriptSuccessToast,
  formatRunTime,
  hasBuildingTasks,
  hasExecutingTasks,
  hasNotifyChannel,
  humanizeRejectedReason,
  isBuilding,
  isWaitingUser,
  isWaitingProposal,
  normalizeAutomationList,
  normalizeRunsPayload,
  runTaskDisplayName,
  runEffectiveStatus,
  runStatusLabel,
  runStatusTone,
  runTaskId,
  runsPageOffset,
  scheduleText,
  shouldStopManualRunPoll,
  taskStatusLabel,
  taskStatusTone,
  templateBadge,
  withExecutingFlag,
} from '../lib/automationUtils.js';
import '../styles/automations.css';

export default function Automations() {
  const navigate = useNavigate();
  const { t } = useTranslation();
  const [tab, setTab] = useState('tasks');
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [detail, setDetail] = useState(null);
  const [selectedTaskId, setSelectedTaskId] = useState(null);
  const [confirm, setConfirm] = useState(null);
  const [supplementRun, setSupplementRun] = useState(null);
  const [toast, setToast] = useState('');
  const [wizardOpen, setWizardOpen] = useState(false);

  const [runs, setRuns] = useState([]);
  const [runsTotal, setRunsTotal] = useState(0);
  const [runsPage, setRunsPage] = useState(0);
  const [runsLoading, setRunsLoading] = useState(false);
  const [runsError, setRunsError] = useState('');
  const [executingIds, setExecutingIds] = useState(() => new Set());
  const [fixingRunId, setFixingRunId] = useState(null);
  const [expandedWarningIds, setExpandedWarningIds] = useState(() => new Set());
  const pollTimersRef = useRef([]);

  const showToast = (text) => {
    setToast(text);
    window.setTimeout(() => setToast(''), 2800);
  };

  const loadTasks = useCallback(async ({ silent } = {}) => {
    if (!silent) {
      setLoading(true);
      setError('');
    }
    try {
      const data = await automationsApi.list();
      setRows(normalizeAutomationList(data));
      if (!silent) setError('');
    } catch (err) {
      if (!silent) {
        setError(err.message || t('automations.loadFailed'));
        setRows([]);
      }
    } finally {
      if (!silent) setLoading(false);
    }
  }, [t]);

  const loadRuns = useCallback(async (page = 0) => {
    setRunsLoading(true);
    setRunsError('');
    try {
      const { limit, offset } = runsPageOffset(page);
      const data = await automationsApi.listRuns({ limit, offset });
      const next = normalizeRunsPayload(data);
      setRuns(next.runs);
      setRunsTotal(next.total);
      setRunsPage(page);
    } catch (err) {
      setRunsError(err.message || t('automations.runsLoadFailed'));
      setRuns([]);
      setRunsTotal(0);
    } finally {
      setRunsLoading(false);
    }
  }, [t]);

  useEffect(() => {
    loadTasks();
  }, [loadTasks]);

  useEffect(() => {
    if (tab === 'runs') loadRuns(runsPage);
  }, [tab, loadRuns, runsPage]);

  const pollingTasks = hasBuildingTasks(rows) || hasExecutingTasks(rows);
  useEffect(() => {
    if (!pollingTasks) return undefined;
    const intervalId = window.setInterval(() => {
      loadTasks({ silent: true });
    }, BUILDING_POLL_INTERVAL_MS);
    return () => window.clearInterval(intervalId);
  }, [pollingTasks, loadTasks]);

  useEffect(() => () => {
    pollTimersRef.current.forEach((id) => {
      window.clearTimeout(id);
      window.clearInterval(id);
    });
    pollTimersRef.current = [];
  }, []);

  const startRunsPoll = useCallback((taskId, knownIds) => {
    if (taskId == null) {
      loadRuns(0);
      return;
    }
    setExecutingIds((prev) => {
      const next = new Set(prev);
      next.add(taskId);
      return next;
    });
    loadRuns(0);

    const known = knownIds instanceof Set ? knownIds : new Set(knownIds || []);
    let count = 0;
    let intervalId = 0;

    const stop = () => {
      if (intervalId) window.clearInterval(intervalId);
      setExecutingIds((prev) => {
        const next = new Set(prev);
        next.delete(taskId);
        return next;
      });
    };

    const delayId = window.setTimeout(() => {
      intervalId = window.setInterval(async () => {
        count += 1;
        try {
          const { limit, offset } = runsPageOffset(0);
          const data = await automationsApi.listRuns({ limit, offset });
          const next = normalizeRunsPayload(data);
          setRuns(next.runs);
          setRunsTotal(next.total);
          setRunsPage(0);
          if (shouldStopManualRunPoll({
            runs: next.runs,
            taskId,
            knownIds: known,
            count,
          })) {
            stop();
          }
        } catch {
          if (count >= MANUAL_RUN_POLL.maxTimes) stop();
        }
      }, MANUAL_RUN_POLL.intervalMs);
      pollTimersRef.current.push(intervalId);
    }, MANUAL_RUN_POLL.initialDelayMs);
    pollTimersRef.current.push(delayId);
  }, [loadRuns]);

  const openDetail = (row) => {
    if (!canOpenAutomationDetail(row)) return;
    setDetail(row);
  };

  const runFromCard = async (row) => {
    if (!canRunAutomation(row)) return;
    try {
      await automationsApi.run(row.id);
      const known = runs.filter((r) => Number(r.task_id) === Number(row.id)).map((r) => r.id);
      showToast(t('automations.runStarted'));
      setTab('runs');
      setRunsPage(0);
      startRunsPoll(row.id, known);
    } catch (err) {
      showToast(err.message || t('automations.runFailed'));
    }
  };

  const rebuildFromCard = async (row) => {
    if (!canRebuildAutomation(row)) return;
    try {
      await automationsApi.rebuild(row.id);
      showToast(t('automations.rebuildStarted'));
      await loadTasks({ silent: true });
    } catch (err) {
      showToast(err.message || t('automations.rebuildFailed'));
    }
  };

  const handleUpdated = (next) => {
    if (!next?.id) {
      loadTasks();
      return;
    }
    setRows((prev) => prev.map((r) => (r.id === next.id ? { ...r, ...next } : r)));
    setDetail((cur) => (cur && cur.id === next.id ? { ...cur, ...next } : cur));
  };

  const askDeleteTask = (row) => {
    setConfirm({
      title: t('automations.deleteTitle'),
      message: t('automations.deleteConfirmWithName', { name: row.name }),
      danger: true,
      confirmText: t('common.delete'),
      onConfirm: async () => {
        await automationsApi.remove(row.id);
        setRows((prev) => prev.filter((r) => r.id !== row.id));
        setDetail(null);
      },
    });
  };

  const toggleWarningExpand = (runId) => {
    setExpandedWarningIds((prev) => {
      const next = new Set(prev);
      if (next.has(runId)) next.delete(runId);
      else next.add(runId);
      return next;
    });
  };

  const fixScheduler = async (run) => {
    const taskId = runTaskId(run);
    if (taskId == null) {
      showToast(t('automations.fixScriptNoTask'));
      return;
    }
    setFixingRunId(run.id);
    try {
      const data = await automationsApi.fixScript(taskId);
      if (data?.fixed) {
        showToast(fixScriptSuccessToast(data, t));
        await loadRuns(runsPage);
      } else {
        showToast(fixScriptErrorMessage(data, t));
      }
    } catch (err) {
      showToast(fixScriptErrorMessage(err, t));
    } finally {
      setFixingRunId(null);
    }
  };

  const askDeleteRun = (run) => {
    setConfirm({
      title: t('automations.deleteRunTitle'),
      message: t('automations.deleteRunConfirm', { name: runTaskDisplayName(run, t) }),
      danger: true,
      confirmText: t('common.delete'),
      onConfirm: async () => {
        await automationsApi.deleteRun(run.id);
        await loadRuns(runsPage);
      },
    });
  };

  const pageCount = Math.max(1, Math.ceil(runsTotal / RUNS_PAGE_SIZE) || 1);
  const canPrev = runsPage > 0;
  const canNext = (runsPage + 1) * RUNS_PAGE_SIZE < runsTotal;
  return (
    <AppShell>
      <div className="page-wrap auto-page">
        <div className="dashboard-header">
          <div>
            <h1 className="page-title">{t('automations.title')}</h1>
            <p className="page-sub">{t('automations.subtitle')}</p>
          </div>
          <button type="button" className="btn-primary" onClick={() => setWizardOpen(true)}>
            + {t('automations.new')}
          </button>
        </div>

        <AutomationStats
          api={automationsApi}
          hintKey="automations.statsMemberHint"
          idPrefix="member-automation-stats"
        />

        <div className="auto-tabs-bar">
          <div className="auto-tabs" role="tablist">
            <button
              type="button"
              role="tab"
              aria-selected={tab === 'tasks'}
              className={`auto-tab${tab === 'tasks' ? ' is-on' : ''}`}
              onClick={() => setTab('tasks')}
            >
              {t('automations.title')}
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === 'runs'}
              className={`auto-tab${tab === 'runs' ? ' is-on' : ''}`}
              onClick={() => setTab('runs')}
            >
              {t('automations.runs')}
            </button>
          </div>
          {tab === 'runs' && (
            <button
              type="button"
              className="btn-secondary auto-tabs-refresh"
              onClick={() => loadRuns(runsPage)}
              disabled={runsLoading}
            >
              {runsLoading ? t('automations.refreshing') : t('common.refresh')}
            </button>
          )}
        </div>

        {tab === 'tasks' && (
          <>
            {error && <div className="sample-note" style={{ marginBottom: 12 }}>{error}</div>}
            {loading && rows.length === 0 && <div className="empty-state">{t('automations.loading')}</div>}
            {!loading && rows.length === 0 && !error && (
              <div className="auto-empty">
                <div className="empty-title">{t('automations.empty')}</div>
                <p>{t('automations.emptyHint')}</p>
                <button type="button" className="btn-primary" onClick={() => setWizardOpen(true)}>
                  + {t('automations.new')}
                </button>
              </div>
            )}
            {rows.length > 0 && (
              (() => {
                const buildingRows = rows.filter((r) => isBuilding(r));
                const rest = rows.filter((r) => !isBuilding(r));
                const active = rest.filter((r) => r.enabled);
                const paused = rest.filter((r) => !r.enabled);
                const renderGrid = (list) => (
                  <div className="auto-grid">
                    {list.map((raw) => {
                      const row = withExecutingFlag(raw, executingIds);
                      const tone = taskStatusTone(row);
                      const badge = templateBadge(row.task_type);
                      const building = isBuilding(row);
                      const locked = !canOpenAutomationDetail(row);
                      const canMutate = canMutateAutomation(row);
                      const canRun = canRunAutomation(row);
                      const lockTitle = building ? t('chat.taskBuilding') : undefined;
                      const runLockTitle = building ? t('chat.taskBuilding') : !canRun ? t('chat.buildFailed') : undefined;
                      return (
                        <article
                          key={row.id}
                          className={`auto-tofu${building ? ' is-building' : ''}${tone === 'failed' ? ' is-build-failed' : ''}`}
                          role="button"
                          tabIndex={locked ? -1 : 0}
                          aria-disabled={locked || undefined}
                          title={lockTitle}
                          onClick={() => openDetail(row)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter' || e.key === ' ') {
                              e.preventDefault();
                              openDetail(row);
                            }
                          }}
                        >
                          <div className="auto-tofu-top">
                            <h3 className="auto-tofu-title">{row.name}</h3>
                            <span className={`auto-status-badge is-${tone}`}>
                              {(building || row.executing) && (
                                <span className="auto-status-dots" aria-hidden="true">
                                  <i /><i /><i />
                                </span>
                              )}
                              {taskStatusLabel(row, t)}
                            </span>
                          </div>
                          {building && (
                            <p className="auto-tofu-building-hint">{t('automations.buildingHint')}</p>
                          )}
                          {tone === 'failed' && row.rejected_reason && (
                            <p className="auto-tofu-fail-reason" title={row.rejected_reason}>
                              {humanizeRejectedReason(row.rejected_reason, t)}
                            </p>
                          )}
                          <p className="auto-tofu-desc">{row.description || t('automations.noDescription')}</p>
                          <div className="auto-tofu-plan">{scheduleText(row, t)}</div>
                          {!hasNotifyChannel(row) && (
                            <div className="auto-notify-warning is-compact" role="status">
                              {t('automations.notifyMissing')}
                            </div>
                          )}
                          {badge && <span className="auto-tpl-badge">{badge}</span>}
                          <div className="auto-tofu-ops" onClick={(e) => e.stopPropagation()}>
                            <button
                              type="button"
                              className="btn-ghost"
                              onClick={() => setSelectedTaskId(row.id)}
                            >
                              {t('automations.scheduler')}
                            </button>
                            <button
                              type="button"
                              className="btn-ghost"
                              disabled={locked}
                              title={lockTitle}
                              onClick={() => openDetail(row)}
                            >
                              {t('common.details')}
                            </button>
                            <button
                              type="button"
                              className="btn-ghost"
                              disabled={!canMutate}
                              title={lockTitle}
                              onClick={() => openDetail(row)}
                            >
                              {t('common.edit')}
                            </button>
                            <button
                              type="button"
                              className="btn-ghost"
                              disabled={!canRun}
                              title={runLockTitle}
                              onClick={() => runFromCard(row)}
                            >
                              {t('automations.run')}
                            </button>
                            {canRebuildAutomation(row) && (
                              <button
                                type="button"
                                className="btn-ghost"
                                onClick={() => rebuildFromCard(row)}
                              >
                                {t('automations.rebuild')}
                              </button>
                            )}
                            <button
                              type="button"
                              className="btn-ghost"
                              disabled={!canMutate}
                              title={lockTitle}
                              onClick={() => askDeleteTask(row)}
                            >
                              {t('common.delete')}
                            </button>
                          </div>
                        </article>
                      );
                    })}
                  </div>
                );
                return (
                  <>
                    {buildingRows.length > 0 && (
                      <div className="auto-group">
                        <div className="auto-group-title">{t('automations.building')} <em>{buildingRows.length}</em></div>
                        {renderGrid(buildingRows)}
                      </div>
                    )}
                    {active.length > 0 && (
                      <div className="auto-group">
                        <div className="auto-group-title">{t('automations.checking')} <em>{active.length}</em></div>
                        {renderGrid(active)}
                      </div>
                    )}
                    {paused.length > 0 && (
                      <div className="auto-group">
                        <div className="auto-group-title">{t('automations.paused')} <em>{paused.length}</em></div>
                        {renderGrid(paused)}
                      </div>
                    )}
                  </>
                );
              })()
            )}
          </>
        )}

        {tab === 'runs' && (
          <>
            {runsError && <div className="sample-note" style={{ marginBottom: 12 }}>{runsError}</div>}
            {runsLoading && runs.length === 0 && <div className="empty-state">{t('automations.runsLoading')}</div>}
            {!runsLoading && runs.length === 0 && !runsError && (
              <div className="auto-empty">
                <div className="empty-title">{t('automations.noRuns')}</div>
                <p>{t('automations.noRunsHint')}</p>
              </div>
            )}
            {runs.length > 0 && (
              <div className="auto-table-card">
                <table className="auto-table">
                  <thead>
                    <tr>
                      <th>{t('automations.taskName')}</th>
                      <th>{t('automations.runTime')}</th>
                      <th>{t('automations.status')}</th>
                      <th>{t('automations.artifactFile')}</th>
                      <th>{t('common.actions')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {runs.map((run) => {
                      const effectiveStatus = runEffectiveStatus(run);
                      const tone = runStatusTone(effectiveStatus);
                      const badge = templateBadge(run.task_type);
                      const waiting = isWaitingUser(run);
                      const waitingProposal = isWaitingProposal(run);
                      const needsAction = waiting || waitingProposal;
                      return (
                        <tr key={run.id} className={needsAction ? (waitingProposal ? 'is-waiting-proposal' : 'is-waiting-user') : undefined}>
                          <td>
                            <div className="auto-run-name">{runTaskDisplayName(run, t)}</div>
                            {badge && <span className="auto-tpl-badge sm">{badge}</span>}
                          </td>
                          <td>{formatRunTime(run.started_at, resolveUserTimezone(readCachedUser()))}</td>
                          <td>
                            <div className="auto-run-status-wrap">
                              {needsAction ? (
                                <button
                                  type="button"
                                  className={`auto-run-status is-${tone}`}
                                  onClick={() => {
                                    const q = new URLSearchParams();
                                    q.set('path', run.output_path);
                                    if (run.id != null) q.set('run_id', String(run.id));
                                    navigate(`/artifacts?${q.toString()}`);
                                  }}
                                >
                                  {runStatusLabel(effectiveStatus, t)}
                                </button>
                              ) : (
                                <span className={`auto-run-status is-${tone}`}>
                                  {(tone === 'running' || tone === 'muted') && <i />}
                                  {runStatusLabel(effectiveStatus, t)}
                                </span>
                              )}
                              <RunWarningBadge run={run} />
                            </div>
                            <RunWarningText
                              run={run}
                              expanded={expandedWarningIds.has(run.id)}
                              onToggle={() => toggleWarningExpand(run.id)}
                            />
                          </td>
                          <td>
                            <span className="auto-output-name" title={run.output_path || ''}>
                              {run.output_name || run.output_path || '—'}
                            </span>
                          </td>
                          <td>
                            <div className="auto-run-ops">
                              {waiting && (
                                <button
                                  type="button"
                                  className="btn-ghost auto-run-confirm-btn"
                                  onClick={() => {
                                    const q = new URLSearchParams();
                                    q.set('path', run.output_path);
                                    if (run.id != null) q.set('run_id', String(run.id));
                                    navigate(`/artifacts?${q.toString()}`);
                                  }}
                                >
                                  {t('automations.goConfirm')}
                                </button>
                              )}
                              {waitingProposal && (
                                <button
                                  type="button"
                                  className="btn-ghost auto-run-confirm-btn"
                                  onClick={() => {
                                    const q = new URLSearchParams();
                                    q.set('path', run.output_path);
                                    if (run.id != null) q.set('run_id', String(run.id));
                                    navigate(`/artifacts?${q.toString()}`);
                                  }}
                                >
                                  {t('automations.goApprove')}
                                </button>
                              )}
                              {waiting && run.task_id != null && (
                                <button
                                  type="button"
                                  className="btn-secondary auto-run-supplement-btn"
                                  onClick={() => setSupplementRun(run)}
                                >
                                  {t('automations.askUserSupplement')}
                                </button>
                              )}
                              <RunFixSchedulerButton
                                run={run}
                                fixing={fixingRunId === run.id}
                                onFix={fixScheduler}
                              />
                              <button
                                type="button"
                                className="btn-ghost"
                                disabled={!run.output_path}
                                onClick={() => {
                                  const q = new URLSearchParams();
                                  q.set('path', run.output_path);
                                  if (run.id != null) q.set('run_id', String(run.id));
                                  navigate(`/artifacts?${q.toString()}`);
                                }}
                              >
                                {t('automations.viewResult')}
                              </button>
                              <button type="button" className="btn-ghost" onClick={() => askDeleteRun(run)}>
                                {t('common.delete')}
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
                <div className="auto-pager">
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={!canPrev || runsLoading}
                    onClick={() => setRunsPage((p) => Math.max(0, p - 1))}
                  >
                    {t('common.previous')}
                  </button>
                  <span className="auto-pager-info">
                    {runsPage + 1} / {pageCount}
                  </span>
                  <button
                    type="button"
                    className="btn-secondary"
                    disabled={!canNext || runsLoading}
                    onClick={() => setRunsPage((p) => p + 1)}
                  >
                    {t('common.next')}
                  </button>
                </div>
              </div>
            )}
          </>
        )}

        <AutomationCreateWizard
          open={wizardOpen}
          onClose={() => setWizardOpen(false)}
          onCreated={() => {
            setWizardOpen(false);
            loadTasks();
          }}
        />

        <TaskSchedulerModal
          open={selectedTaskId != null}
          task={rows.find((r) => Number(r.id) === Number(selectedTaskId)) || null}
          onClose={() => setSelectedTaskId(null)}
        />

        <AutomationDetailModal
          open={!!detail}
          row={detail}
          onClose={() => setDetail(null)}
          onUpdated={handleUpdated}
          onAskDelete={askDeleteTask}
          onRan={(_data, row) => {
            const taskId = row?.id;
            const known = runs.filter((r) => Number(r.task_id) === Number(taskId)).map((r) => r.id);
            setDetail(null);
            showToast(t('automations.runStarted'));
            setTab('runs');
            setRunsPage(0);
            startRunsPoll(taskId, known);
          }}
        />

        <SupplementModal
          open={!!supplementRun}
          run={supplementRun}
          onClose={() => setSupplementRun(null)}
          onSupplemented={({ toast: text, resp }) => {
            showToast(text);
            if (resp?.rerun_started) loadRuns(runsPage);
          }}
          onFailed={(message) => showToast(message)}
        />

        <ConfirmDialog
          open={!!confirm}
          title={confirm?.title || t('common.confirm')}
          message={confirm?.message || ''}
          confirmText={confirm?.confirmText || t('common.confirm')}
          danger={!!confirm?.danger}
          onClose={() => setConfirm(null)}
          onConfirm={confirm?.onConfirm || (async () => {})}
        />

        {toast && <div className="auto-toast">{toast}</div>}
      </div>
    </AppShell>
  );
}
