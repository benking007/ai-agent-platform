import { isExecutionRunning } from '../lib/turnPlan.js';
import { isExecutionPending } from '../lib/executionView.js';

export default function ExecutionLauncher({ plan, turns = [], pending = false, expanded, connectionHint, language = 'zh', onClick, children }) {
  const runs = turns.map(({ run, plan: turnPlan }) => ({ ...run, turn_plan: turnPlan }));
  if (!isExecutionPending(plan, runs, pending)) return null;
  const running = isExecutionRunning(plan, runs) || (pending && !plan && !isExecutionPending(null, runs));
  return (
    <button type="button" className="execution-launcher" aria-label={language === 'en' ? 'Open work details' : '查看工作详情'} aria-controls="work-turn-execution" aria-expanded={expanded} onClick={onClick}>
      <span className={`execution-avatar${running ? ' is-working' : ''}`} aria-hidden="true">{children}</span>
      <span className={`execution-status-mark${running ? ' is-running' : ''}${connectionHint ? ' is-disconnected' : ''}`} aria-hidden="true">{connectionHint ? '!' : null}</span>
    </button>
  );
}
