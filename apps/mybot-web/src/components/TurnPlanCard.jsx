import { useId, useState } from 'react';
import { isTurnPlanTerminal, turnPlanProgress } from '../lib/turnPlan.js';

const TASK_LABELS = {
  pending: ['待执行', 'Pending'], in_progress: ['进行中', 'In progress'], running: ['进行中', 'In progress'],
  completed: ['已验收', 'Validated'], done: ['已验收', 'Validated'], blocked: ['受阻', 'Blocked'],
  waiting_user: ['等待你确认', 'Waiting for you'], failed: ['未完成', 'Not completed'],
  not_applicable: ['不适用', 'Not applicable'], cancelled: ['已取消', 'Cancelled'], interrupted: ['待恢复', 'Interrupted'],
};
const PHASE_LABELS = {
  queued: ['排队中', 'Queued'], planning: ['规划中', 'Planning'], running: ['执行中', 'Working'],
  finalizing: ['整理结果', 'Finalizing'], paused: ['已暂停', 'Paused'], waiting_user: ['等待你确认', 'Waiting for you'],
  completed: ['已完成', 'Completed'], partial: ['阶段性结果', 'Partial result'], failed: ['未完成', 'Not completed'],
  cancelled: ['已停止', 'Stopped'], expired: ['已过期', 'Expired'],
};

function text(value) {
  if (typeof value === 'string') return value;
  if (value && typeof value === 'object') return String(value.message || value.reason || value.title || value.name || value.receipt_id || value.id || '');
  return '';
}

export default function TurnPlanCard({ plan, language = 'zh', onControl, onSteer, onBeforeToggle }) {
  const english = language === 'en';
  const label = (zh, en) => english ? en : zh;
  const local = (labels, key) => labels[key]?.[english ? 1 : 0] || label('状态待同步', 'Awaiting status');
  const panelId = useId();
  const terminal = isTurnPlanTerminal(plan);
  const [expandedChoice, setExpandedChoice] = useState(null);
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [focusWithin, setFocusWithin] = useState(false);
  // Finishing in the background must not hide a keyboard user's focused item.
  const expanded = expandedChoice ?? (!terminal || focusWithin);
  const progress = turnPlanProgress(plan);
  const state = plan.outcome || plan.phase;
  const revisions = Array.isArray(plan.revisions) ? plan.revisions : Array.isArray(plan.history) ? plan.history : [];

  async function control(action) {
    if (busy || !onControl) return;
    setBusy(action);
    setError('');
    try { await onControl(plan, action); }
    catch (err) { setError(String(err?.message || label('操作未确认，请刷新后重试', 'Action unconfirmed. Refresh and retry.'))); }
    finally { setBusy(''); }
  }

  return (
    <section className={`turn-plan-card${terminal ? ' is-terminal' : ''}`} data-run-id={plan.run_id} aria-label={label('本轮工作计划', 'Work plan for this turn')}>
      <button
        type="button"
        className="turn-plan-toggle"
        aria-expanded={expanded}
        aria-controls={panelId}
        onClick={() => { onBeforeToggle?.(); setExpandedChoice(!expanded); }}
      >
        <svg className={expanded ? 'is-open' : ''} width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true"><path d="m9 5 7 7-7 7" /></svg>
        <span className="turn-plan-heading">{label('工作计划', 'Work plan')}</span>
        <span className={`turn-plan-phase phase-${state}`}>{local(PHASE_LABELS, state)}</span>
        <span className="turn-plan-count">{progress.completed}/{progress.total} {label('已验收', 'validated')}</span>
      </button>
      <div id={panelId} className="turn-plan-body" hidden={!expanded} onFocusCapture={() => setFocusWithin(true)} onBlurCapture={(event) => { if (!event.currentTarget.contains(event.relatedTarget)) setFocusWithin(false); }}>
        {plan.goal ? <p className="turn-plan-goal">{text(plan.goal)}</p> : null}
        <ol className="turn-plan-tasks">
          {plan.tasks.map((task) => (
            <li key={task.task_id} className={`turn-plan-task task-${task.status}`}>
              <span className="turn-plan-task-mark" aria-hidden="true">{['completed', 'done'].includes(task.status) ? '✓' : ['blocked', 'failed', 'waiting_user', 'interrupted'].includes(task.status) ? '!' : '·'}</span>
              <div className="turn-plan-task-content">
                <div className="turn-plan-task-top"><span>{task.title}</span><span className="turn-plan-task-state">{local(TASK_LABELS, task.status)}</span></div>
                {text(task.blocker) ? <p className="turn-plan-blocker">{text(task.blocker)}</p> : null}
                {(task.acceptance?.length || task.validation?.checks?.length || task.evidence_refs?.length || task.depends_on?.length) ? (
                  <details className="turn-plan-task-details">
                    <summary>{label('验收依据与依赖', 'Criteria and dependencies')}</summary>
                    {Array.isArray(task.acceptance) && task.acceptance.length ? <ul>{task.acceptance.map((item, index) => <li key={index}>{text(item)}</li>)}</ul> : null}
                    {Array.isArray(task.validation?.checks) && task.validation.checks.length ? <ul>{task.validation.checks.map((check, index) => <li key={index}>{text(check)}</li>)}</ul> : null}
                    {task.depends_on?.length ? <p>{label('依赖：', 'Depends on: ')}{task.depends_on.map((key) => plan.tasks.find((candidate) => candidate.task_id === key)?.title || key).join(' · ')}</p> : null}
                    {task.evidence_refs?.length ? <p className="turn-plan-evidence">{label('证据引用：', 'Evidence: ')}{task.evidence_refs.map(text).filter(Boolean).join(' · ')}</p> : null}
                  </details>
                ) : null}
              </div>
            </li>
          ))}
        </ol>
        {progress.blocked > 0 ? <p className="turn-plan-limit">{label('未解决项保留在计划中，不代表已完成。', 'Unresolved items remain open; delivery does not mark them complete.')}</p> : null}
        <div className="turn-plan-meta">
          <span>{label('计划', 'Plan')} v{plan.plan_version} · {label('目标', 'Goal')} {plan.goal_revision}</span>
          {revisions.length ? (
            <details><summary>{label('变更记录', 'Revision history')}</summary><ul>{revisions.map((revision, index) => <li key={`${revision.plan_version}-${index}`}>v{revision.plan_version} {text(revision.reason || revision.revision_reason)}{revision.created_at ? <time dateTime={revision.created_at}> · {String(revision.created_at).slice(0, 19).replace('T', ' ')}</time> : null}</li>)}</ul></details>
          ) : plan.revision_reason ? <span>{text(plan.revision_reason)}</span> : null}
        </div>
      </div>
      {!terminal && onControl ? (
        <div className="turn-plan-controls">
          {plan.phase !== 'queued' ? <button type="button" disabled={Boolean(busy)} onClick={() => control(['paused', 'waiting_user'].includes(plan.phase) ? 'resume' : 'pause')}>{busy === 'pause' || busy === 'resume' ? label('确认中…', 'Confirming…') : ['paused', 'waiting_user'].includes(plan.phase) ? label('继续', 'Resume') : label('暂停', 'Pause')}</button> : null}
          {plan.phase !== 'queued' && onSteer ? <button type="button" disabled={Boolean(busy)} onClick={() => onSteer(plan)}>{label('补充当前任务', 'Add to this task')}</button> : null}
          <button type="button" disabled={Boolean(busy)} onClick={() => control('cancel')}>{busy === 'cancel' ? label('确认中…', 'Confirming…') : label('停止', 'Stop')}</button>
        </div>
      ) : null}
      {error ? <p className="turn-plan-error" role="alert">{error}</p> : null}
    </section>
  );
}
