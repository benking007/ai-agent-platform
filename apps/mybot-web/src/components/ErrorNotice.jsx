import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { setToken } from '../api.js';
import { describeError } from '../lib/errorNotice.js';
import { useTranslation } from './PreferencesProvider.jsx';

function FailureIcon({ kind }) {
  return (
    <svg viewBox="0 0 32 32" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {kind === 'network' || kind === 'offline' ? <>
        <path d="M5 12a17 17 0 0 1 22 0M9 17a11 11 0 0 1 14 0M13 22a5 5 0 0 1 6 0" />
        <path d="m6 5 21 22" /><circle cx="16" cy="27" r=".8" fill="currentColor" stroke="none" />
      </> : kind === 'session' || kind === 'permission' ? <>
        <rect x="7" y="14" width="18" height="14" rx="4" /><path d="M11 14V9a5 5 0 0 1 10 0v5M16 20v3" />
      </> : <>
        <path d="M9 25H8a6 6 0 0 1-1-12 9 9 0 0 1 17-3 7.5 7.5 0 0 1 1 15h-2" />
        <path d="M16 16v5M16 26h.01" />
      </>}
    </svg>
  );
}

export default function ErrorNotice({ error, onRetry, onDismiss, onRelogin, pending = false, variant = 'inline', sessionRecovery = true, testId, retryLabel }) {
  const { t, language } = useTranslation();
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const [retryError, setRetryError] = useState(null);
  const [offline, setOffline] = useState(() => globalThis.navigator?.onLine === false);
  const mounted = useRef(false);
  const lock = useRef(false);
  useEffect(() => {
    mounted.current = true;
    const sync = () => setOffline(globalThis.navigator?.onLine === false);
    window.addEventListener('online', sync);
    window.addEventListener('offline', sync);
    return () => {
      mounted.current = false;
      window.removeEventListener('online', sync);
      window.removeEventListener('offline', sync);
    };
  }, []);
  useEffect(() => { setRetryError(null); }, [error]);
  if (!error) return null;
  const copy = describeError(retryError || error, language, { offline, sessionRecovery });
  const waiting = busy || pending;
  async function retry() {
    if (lock.current || waiting) return;
    lock.current = true;
    setBusy(true);
    try { await onRetry(); } catch (err) { if (mounted.current) setRetryError(err); }
    finally { lock.current = false; if (mounted.current) setBusy(false); }
  }
  function login() {
    if (onRelogin) onRelogin();
    else { setToken(''); navigate('/login', { replace: true }); }
  }
  return (
    <section className={`error-notice error-notice--${variant}`} role="alert" aria-busy={waiting} data-testid={testId}>
      <span className="error-notice-icon"><FailureIcon kind={copy.kind} /></span>
      <div className="error-notice-body">
        <h3 className="error-notice-title">{copy.title}</h3>
        <p className="error-notice-description">{copy.description}</p>
        {onRetry || copy.requiresLogin ? (
          <div className="error-notice-actions">
            <button type="button" className="error-notice-retry" disabled={waiting} onClick={copy.requiresLogin ? login : retry}>
              {!copy.requiresLogin ? <svg className={waiting ? 'is-spinning' : ''} width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M20 7v5h-5M4 17v-5h5" /><path d="M6.1 7a7 7 0 0 1 11.6-1L20 9M4 15l2.3 3A7 7 0 0 0 17.9 17" /></svg> : null}
              {copy.requiresLogin ? t('error.login') : waiting ? t('error.retrying') : retryLabel || t('error.retry')}
            </button>
          </div>
        ) : null}
        {copy.detail ? <details className="error-notice-details"><summary>{t('error.details')}</summary><code>{copy.detail}</code></details> : null}
      </div>
      {onDismiss ? <button type="button" className="error-notice-dismiss" aria-label={t('error.dismiss')} onClick={onDismiss} disabled={waiting}>×</button> : null}
    </section>
  );
}
