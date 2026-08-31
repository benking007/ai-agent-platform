import {
  hasRunWarning,
  runWarningText,
  truncateRunWarning,
} from '../lib/automationUtils.js';
import { useTranslation } from '../lib/i18n.js';

/** 黄色「预警」徽章，仅 success + warning 非空时渲染。不替代原有状态徽章。 */
export function RunWarningBadge({ run }) {
  const { t } = useTranslation();
  if (!hasRunWarning(run)) return null;
  return (
    <span className="auto-status-badge is-warning" title={runWarningText(run)}>
      {t('automations.warning')}
    </span>
  );
}

/** 预警文案：默认截断，hover 看全文，点击展开/收起。 */
export function RunWarningText({ run, expanded = false, onToggle }) {
  const warning = runWarningText(run);
  if (!hasRunWarning(run) || !warning) return null;
  const shown = expanded ? warning : truncateRunWarning(warning);
  const canToggle = warning.length > shown.length || expanded;
  return (
    <p
      className={`auto-run-warning${expanded ? ' is-open' : ''}`}
      title={warning}
      onClick={canToggle ? onToggle : undefined}
      onKeyDown={canToggle ? (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          onToggle?.();
        }
      } : undefined}
      role={canToggle ? 'button' : undefined}
      tabIndex={canToggle ? 0 : undefined}
    >
      {shown}
    </p>
  );
}

/** 次要按钮「修复调度器」，仅预警行渲染。 */
export function RunFixSchedulerButton({ run, fixing = false, disabled = false, onFix }) {
  const { t } = useTranslation();
  if (!hasRunWarning(run)) return null;
  return (
    <button
      type="button"
      className="btn-secondary auto-run-fix-btn"
      disabled={Boolean(fixing || disabled)}
      onClick={() => onFix?.(run)}
    >
      {fixing ? t('automations.fixingScheduler') : t('automations.fixScheduler')}
    </button>
  );
}
