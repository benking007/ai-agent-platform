import { isExecutionRunning } from '../lib/turnPlan.js';

export default function ExecutionLauncher({ plan, turns = [], expanded, connectionHint, language = 'zh', onClick, children }) {
  const running = isExecutionRunning(plan, turns.map(({ run, plan: turnPlan }) => ({ ...run, turn_plan: turnPlan })));
  return (
    <button type="button" className="execution-launcher" aria-label={language === 'en' ? 'Open work details' : '查看工作详情'} aria-controls="work-turn-execution" aria-expanded={expanded} onClick={onClick}>
      <span className={`execution-avatar${running ? ' is-working' : ''}`} aria-hidden="true">{children}</span>
      <span className={`execution-status-mark${running ? ' is-running' : ''}${connectionHint ? ' is-disconnected' : ''}`} aria-hidden="true">{connectionHint ? '!' : null}</span>
    </button>
  );
}
