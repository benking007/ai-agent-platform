import { useCallback, useEffect, useState } from 'react';
import ErrorNotice from '../../components/ErrorNotice.jsx';
import { microAppsApi } from '../../lib/microAppsApi.js';
import MicroSandbox from './MicroSandbox.jsx';
import './microResearch.css';

/** Owner preview of one immutable saved version, pinned to that version's data permissions. */
export default function MicroAppPreview({ appId, version, copy }) {
  const [runtime, setRuntime] = useState(null);
  const [error, setError] = useState(null);
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    let alive = true;
    setRuntime(null); setError(null);
    microAppsApi.versionRuntime(appId, version, { signal: controller.signal })
      .then((result) => { if (alive) setRuntime(result); })
      .catch((failure) => { if (alive) setError(failure); });
    return () => { alive = false; controller.abort(); };
  }, [appId, version, attempt]);
  const loadData = useCallback((body, options) => microAppsApi.versionData(appId, version, body, options), [appId, version]);
  if (error) return <ErrorNotice error={error} onRetry={() => setAttempt((value) => value + 1)} />;
  if (!runtime) return <div className="micro-chat-card-loading" role="status"><span className="micro-spinner" />{copy.running}</div>;
  return <MicroSandbox runtime={runtime} loadData={loadData} copy={copy} />;
}
