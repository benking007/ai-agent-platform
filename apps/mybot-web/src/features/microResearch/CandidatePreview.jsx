import { useCallback, useEffect, useState } from 'react';
import { microAppsApi } from '../../lib/microAppsApi.js';
import ErrorNotice from '../../components/ErrorNotice.jsx';
import MicroSandbox from './MicroSandbox.jsx';

export default function CandidatePreview({ appId, runId, copy }) {
  const [runtime, setRuntime] = useState(null);
  const [error, setError] = useState(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setRuntime(null); setError(null);
    microAppsApi.candidateRuntime(appId, runId, { signal: controller.signal })
      .then((next) => { if (!controller.signal.aborted) setRuntime(next); })
      .catch((failure) => { if (!controller.signal.aborted) setError(failure); });
    return () => controller.abort();
  }, [appId, runId, attempt]);
  const loadData = useCallback((body, options) => microAppsApi.candidateData(appId, runId, body, options), [appId, runId]);
  return <section className="micro-candidate-preview" aria-label={copy.candidatePreview}>
    <header><div><h3>{copy.candidatePreview}</h3><p className="micro-help">{copy.candidatePrivate}</p></div><button type="button" className="micro-button" disabled={!runtime && !error} onClick={() => setAttempt((value) => value + 1)}>{copy.refresh}</button></header>
    {error && <ErrorNotice error={error} onRetry={() => setAttempt((value) => value + 1)} />}
    {!runtime && !error && <div className="micro-runtime-loading" role="status">{copy.running}</div>}
    {runtime && <MicroSandbox runtime={runtime} loadData={loadData} copy={copy} />}
  </section>;
}
