import { useEffect, useState } from 'react';
import { useTranslation } from '../lib/i18n.js';
import {
  fetchAutomationSignals,
  formatDurationMs,
  runWatchTest,
} from '../lib/workflowScheduler.js';
import '../styles/workflow-designer.css';

export default function WorkflowSentinelPanel({
  taskId,
  api,
  compact = false,
}) {
  const { t } = useTranslation();
  const [signals, setSignals] = useState([]);
  const [signalsUnavailable, setSignalsUnavailable] = useState(false);
  const [testing, setTesting] = useState(false);
  const [testState, setTestState] = useState({ unavailable: false, result: null, error: '' });

  useEffect(() => {
    if (!taskId || typeof api?.signals !== 'function') {
      setSignals([]);
      setSignalsUnavailable(true);
      return undefined;
    }
    let cancelled = false;
    fetchAutomationSignals(taskId, (id) => api.signals(id)).then((next) => {
      if (cancelled) return;
      setSignals(next.signals);
      setSignalsUnavailable(next.unavailable);
    });
    return () => { cancelled = true; };
  }, [api, taskId]);

  const testWatch = async () => {
    if (!taskId || testing || typeof api?.testWatch !== 'function') return;
    setTesting(true);
    const next = await runWatchTest(taskId, (id) => api.testWatch(id));
    setTestState(next);
    setTesting(false);
  };

  return (
    <section className={`auto-sentinel-panel${compact ? ' is-compact' : ''}`} aria-label={t('automations.signalsTitle')}>
      <div className="auto-sentinel-head">
        <strong>{t('automations.signalsTitle')}</strong>
        <button
          type="button"
          className="btn-secondary"
          disabled={!taskId || testing}
          onClick={testWatch}
        >
          {testing ? t('workflowNode.watchTestRunning') : t('automations.watchTest')}
        </button>
      </div>
      {testState.unavailable && <p className="auto-sentinel-hint">{t('workflowNode.watchTestUnavailable')}</p>}
      {testState.error && <p className="auto-sentinel-error">{testState.error || t('workflowNode.watchTestFailed')}</p>}
      {testState.result && (
        <div className={`auto-sentinel-test${testState.result.hit ? ' is-hit' : ' is-miss'}`}>
          <strong>{testState.result.hit ? t('workflowNode.watchTestHit') : t('workflowNode.watchTestMiss')}</strong>
          {testState.result.reason && <span>{testState.result.reason}</span>}
          {testState.result.durationMs > 0 && <small>{formatDurationMs(testState.result.durationMs)}</small>}
        </div>
      )}
      {!testState.result && !testState.unavailable && !testState.error && (
        <p className="auto-sentinel-hint">{t('workflowNode.watchTestIdle')}</p>
      )}
      {signalsUnavailable && <p className="auto-sentinel-hint">{t('automations.signalsUnavailable')}</p>}
      {!signalsUnavailable && signals.length === 0 && (
        <p className="auto-sentinel-hint">{t('automations.signalsEmpty')}</p>
      )}
      {signals.length > 0 && (
        <table className="auto-sentinel-table">
          <thead>
            <tr>
              <th>{t('automations.signalTime')}</th>
              <th>{t('automations.signalNode')}</th>
              <th>{t('automations.signalReason')}</th>
              <th>{t('automations.signalCount')}</th>
            </tr>
          </thead>
          <tbody>
            {signals.map((signal, index) => (
              <tr key={`${signal.time}-${signal.node}-${index}`}>
                <td>{signal.time || '—'}</td>
                <td>{signal.node || '—'}</td>
                <td>{signal.reason || '—'}</td>
                <td>{signal.count}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
