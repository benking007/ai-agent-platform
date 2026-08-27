import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import AppShell from '../components/AppShell.jsx';
import AutomationCreateWizard from '../components/AutomationCreateWizard.jsx';
import AutomationDetailModal from '../components/AutomationDetailModal.jsx';
import ConfirmDialog from '../components/ConfirmDialog.jsx';
import SupplementModal from '../components/SupplementModal.jsx';
import TaskSchedulerModal from '../components/TaskSchedulerModal.jsx';
import { automationsApi } from '../api/client.js';
import {
  BUILDING_POLL_INTERVAL_MS,
  MANUAL_RUN_POLL,
  RUNS_PAGE_SIZE,
  canMutateAutomation,
  canOpenAutomationDetail,
  canRebuildAutomation,
  canRunAutomation,
  formatRunTime,
  hasBuildingTasks,
  isBuilding,
  isWaitingUser,
  isWaitingProposal,
  normalizeAutomationList,
  normalizeRunsPayload,
  runTaskDisplayName,
  runStatusLabel,
  runStatusTone,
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
  const [tab, setTab] = useState('tasks');
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [createOpen, setCreateOpen] = useState(false);
  const [detail, setDetail] = useState(null);
  const [selectedTaskId, setSelectedTaskId] = useState(null);
  const [confirm, setConfirm] = useState(null);
  const [supplementRun, setSupplementRun] = useState(null);
  const [toast, setToast] = useState('');

  const [runs, setRuns] = useState([]);
  const [runsTotal, setRunsTotal] = useState(0);
  const [runsPage, setRunsPage] = useState(0);
  const [runsLoading, setRunsLoading] = useState(false);
  const [runsError, setRunsError] = useState('');
  const [executingIds, setExecutingIds] = useState(() => new Set());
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
        setError(err.message || '任务列表加载失败');
        setRows([]);
      }
    } finally {
      if (!silent) setLoading(false);
    }
  }, []);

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
      setRunsError(err.message || '执行结果加载失败');
      setRuns([]);
      setRunsTotal(0);
    } finally {
      setRunsLoading(false);
    }
  }, []);

  useEffect(() => {
    loadTasks();
  }, [loadTasks]);

  useEffect(() => {
    if (tab === 'runs') loadRuns(runsPage);
  }, [tab, loadRuns, runsPage]);

  const pollingBuilding = hasBuildingTasks(rows);
  useEffect(() => {
    if (!pollingBuilding) return undefined;
    const intervalId = window.setInterval(() => {
      loadTasks({ silent: true });
    }, BUILDING_POLL_INTERVAL_MS);
    return () => window.clearInterval(intervalId);
  }, [pollingBuilding, loadTasks]);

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
      showToast('已开始执行，请稍候查看执行结果');
      setTab('runs');
      setRunsPage(0);
      startRunsPoll(row.id, known);
    } catch (err) {
      showToast(err.message || '立即运行失败');
    }
  };

  const rebuildFromCard = async (row) => {
    if (!canRebuildAutomation(row)) return;
    try {
      await automationsApi.rebuild(row.id);
      showToast('已重新开始构建，请稍候');
      await loadTasks({ silent: true });
    } catch (err) {
      showToast(err.message || '重建失败');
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
      title: '删除自动化',
      message: `确定删除「${row.name}」吗？此操作不可恢复。`,
      danger: true,
      confirmText: '删除',
      onConfirm: async () => {
        await automationsApi.remove(row.id);
        setRows((prev) => prev.filter((r) => r.id !== row.id));
        setDetail(null);
      },
    });
  };

  const askDeleteRun = (run) => {
    setConfirm({
      title: '删除执行记录',
      message: `确定删除「${runTaskDisplayName(run)}」的这次执行记录吗？`,
      danger: true,
      confirmText: '删除',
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
            <h1 className="page-title">自动化</h1>
            <p className="page-sub">定时执行非交互式研究任务，并查看每次运行结果。</p>
          </div>
          <button type="button" className="btn-primary" onClick={() => setCreateOpen(true)}>
            + 新建自动化
          </button>
        </div>

        <div className="auto-tabs-bar">
          <div className="auto-tabs" role="tablist">
            <button
              type="button"
              role="tab"
              aria-selected={tab === 'tasks'}
              className={`auto-tab${tab === 'tasks' ? ' is-on' : ''}`}
              onClick={() => setTab('tasks')}
            >
              自动化
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={tab === 'runs'}
              className={`auto-tab${tab === 'runs' ? ' is-on' : ''}`}
              onClick={() => setTab('runs')}
            >
              执行结果
            </button>
          </div>
          {tab === 'runs' && (
            <button
              type="button"
              className="btn-secondary auto-tabs-refresh"
              onClick={() => loadRuns(runsPage)}
              disabled={runsLoading}
            >
              {runsLoading ? '刷新中…' : '刷新'}
            </button>
          )}
        </div>

        {tab === 'tasks' && (
          <>
            {error && <div className="sample-note" style={{ marginBottom: 12 }}>{error}</div>}
            {loading && rows.length === 0 && <div className="empty-state">加载任务中…</div>}
            {!loading && rows.length === 0 && !error && (
              <div className="auto-empty">
                <div className="empty-title">暂无自动化任务</div>
                <p>从模板或自定义创建后，myfund 会按计划独立执行。</p>
                <button type="button" className="btn-primary" onClick={() => setCreateOpen(true)}>
                  + 新建自动化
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
                      const lockTitle = building ? '任务构建中' : undefined;
                      const runLockTitle = building ? '任务构建中' : !canRun ? '构建失败，不可执行' : undefined;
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
                              {building && (
                                <span className="auto-status-dots" aria-hidden="true">
                                  <i /><i /><i />
                                </span>
                              )}
                              {taskStatusLabel(row)}
                            </span>
                          </div>
                          {building && (
                            <p className="auto-tofu-building-hint">构建中，稍后自动生效</p>
                          )}
                          <p className="auto-tofu-desc">{row.description || '暂无描述'}</p>
                          <div className="auto-tofu-plan">{scheduleText(row)}</div>
                          {badge && <span className="auto-tpl-badge">{badge}</span>}
                          <div className="auto-tofu-ops" onClick={(e) => e.stopPropagation()}>
                            <button
                              type="button"
                              className="btn-ghost"
                              onClick={() => setSelectedTaskId(row.id)}
                            >
                              调度器
                            </button>
                            <button
                              type="button"
                              className="btn-ghost"
                              disabled={locked}
                              title={lockTitle}
                              onClick={() => openDetail(row)}
                            >
                              详情
                            </button>
                            <button
                              type="button"
                              className="btn-ghost"
                              disabled={!canMutate}
                              title={lockTitle}
                              onClick={() => openDetail(row)}
                            >
                              编辑
                            </button>
                            <button
                              type="button"
                              className="btn-ghost"
                              disabled={!canRun}
                              title={runLockTitle}
                              onClick={() => runFromCard(row)}
                            >
                              执行
                            </button>
                            {canRebuildAutomation(row) && (
                              <button
                                type="button"
                                className="btn-ghost"
                                onClick={() => rebuildFromCard(row)}
                              >
                                重建
                              </button>
                            )}
                            <button
                              type="button"
                              className="btn-ghost"
                              disabled={!canMutate}
                              title={lockTitle}
                              onClick={() => askDeleteTask(row)}
                            >
                              删除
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
                        <div className="auto-group-title">创建中 <em>{buildingRows.length}</em></div>
                        {renderGrid(buildingRows)}
                      </div>
                    )}
                    {active.length > 0 && (
                      <div className="auto-group">
                        <div className="auto-group-title">检测中 <em>{active.length}</em></div>
                        {renderGrid(active)}
                      </div>
                    )}
                    {paused.length > 0 && (
                      <div className="auto-group">
                        <div className="auto-group-title">已暂停 <em>{paused.length}</em></div>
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
            {runsLoading && runs.length === 0 && <div className="empty-state">加载执行结果中…</div>}
            {!runsLoading && runs.length === 0 && !runsError && (
              <div className="auto-empty">
                <div className="empty-title">暂无执行结果</div>
                <p>立即运行或等待计划触发后，记录会出现在这里。</p>
              </div>
            )}
            {runs.length > 0 && (
              <div className="auto-table-card">
                <table className="auto-table">
                  <thead>
                    <tr>
                      <th>任务名称</th>
                      <th>执行时间</th>
                      <th>状态</th>
                      <th>产物文件</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {runs.map((run) => {
                      const tone = runStatusTone(run.status);
                      const badge = templateBadge(run.task_type);
                      const waiting = isWaitingUser(run);
                      const waitingProposal = isWaitingProposal(run);
                      const needsAction = waiting || waitingProposal;
                      return (
                        <tr key={run.id} className={needsAction ? (waitingProposal ? 'is-waiting-proposal' : 'is-waiting-user') : undefined}>
                          <td>
                            <div className="auto-run-name">{runTaskDisplayName(run)}</div>
                            {badge && <span className="auto-tpl-badge sm">{badge}</span>}
                          </td>
                          <td>{formatRunTime(run.started_at)}</td>
                          <td>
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
                                {runStatusLabel(run.status)}
                              </button>
                            ) : (
                              <span className={`auto-run-status is-${tone}`}>
                                {(tone === 'running' || tone === 'muted') && <i />}
                                {runStatusLabel(run.status)}
                              </span>
                            )}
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
                                  去确认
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
                                  去批准
                                </button>
                              )}
                              {waiting && run.task_id != null && (
                                <button
                                  type="button"
                                  className="btn-secondary auto-run-supplement-btn"
                                  onClick={() => setSupplementRun(run)}
                                >
                                  askuser 补充
                                </button>
                              )}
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
                                查看结果
                              </button>
                              <button type="button" className="btn-ghost" onClick={() => askDeleteRun(run)}>
                                删除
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
                    上一页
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
                    下一页
                  </button>
                </div>
              </div>
            )}
          </>
        )}

        <AutomationCreateWizard
          open={createOpen}
          onClose={() => setCreateOpen(false)}
          onCreated={() => {
            loadTasks();
            showToast('任务已创建');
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
            showToast('已开始执行，请稍候查看执行结果');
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
          title={confirm?.title || '确认'}
          message={confirm?.message || ''}
          confirmText={confirm?.confirmText || '确定'}
          danger={!!confirm?.danger}
          onClose={() => setConfirm(null)}
          onConfirm={confirm?.onConfirm || (async () => {})}
        />

        {toast && <div className="auto-toast">{toast}</div>}
      </div>
    </AppShell>
  );
}
