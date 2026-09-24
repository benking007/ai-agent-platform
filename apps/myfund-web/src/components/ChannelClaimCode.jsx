import { useEffect, useRef, useState } from 'react';
import ConfirmDialog from './ConfirmDialog.jsx';
import { generateChannelClaimCode } from '../api/channelClaimApi.js';
import { claimCodeDeadline, claimCodeErrorKey, claimCodeSecondsLeft, formatClaimCodeTime } from '../lib/channelClaimCode.js';
import { copyTextToClipboard } from '../lib/shareLogic.js';
import { useTranslation } from '../lib/i18n.js';
import '../styles/channel-claim-code.css';

export default function ChannelClaimCode() {
  const { t } = useTranslation();
  const [claim, setClaim] = useState(null);
  const [seconds, setSeconds] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const [copyStatus, setCopyStatus] = useState('');
  const [confirmOpen, setConfirmOpen] = useState(false);
  const requestRef = useRef(null);
  const codeRef = useRef(null);
  const expired = Boolean(claim) && seconds === 0;

  useEffect(() => () => requestRef.current?.abort(), []);

  useEffect(() => {
    if (!claim) return undefined;
    const update = () => {
      const left = claimCodeSecondsLeft(claim.deadline);
      setSeconds(left);
      if (!left) setCopyStatus('');
    };
    update();
    const timer = window.setInterval(update, 1000);
    // Background tabs may throttle timers; recompute from the deadline on return.
    document.addEventListener('visibilitychange', update);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', update);
    };
  }, [claim]);

  const generate = async () => {
    if (requestRef.current) return;
    const controller = new AbortController();
    requestRef.current = controller;
    setBusy(true);
    setError(null);
    setCopyStatus('');
    // A lost response may still have invalidated the old code on the server.
    setClaim(null);
    try {
      const data = await generateChannelClaimCode({ signal: controller.signal });
      if (controller.signal.aborted) return;
      const deadline = claimCodeDeadline(data);
      setClaim({ code: data.code, deadline });
      setSeconds(claimCodeSecondsLeft(deadline));
    } catch (err) {
      if (!controller.signal.aborted) setError(err);
    } finally {
      if (!controller.signal.aborted) setBusy(false);
      if (requestRef.current === controller) requestRef.current = null;
    }
  };

  const copy = async () => {
    if (!claim || !claimCodeSecondsLeft(claim.deadline)) {
      setSeconds(0);
      setCopyStatus('');
      return;
    }
    const copied = await copyTextToClipboard(claim.code);
    if (!copied) {
      codeRef.current?.focus();
      codeRef.current?.select();
      codeRef.current?.setSelectionRange(0, 6);
    }
    setCopyStatus(copied ? 'settings.claimCode.copied' : 'settings.claimCode.copyFallback');
  };

  const detail = typeof error?.data?.detail === 'string' ? error.data.detail : '';

  return (
    <section className="ntf-card claim-code-card" aria-labelledby="claim-code-title">
      <h2 id="claim-code-title" className="ntf-card-title">{t('settings.claimCode.title')}</h2>
      <p className="ntf-hint">{t('settings.claimCode.intro')}</p>

      {claim && (
        <div className={`claim-code-display${expired ? ' is-expired' : ''}`}>
          <input
            ref={codeRef}
            className="claim-code-value"
            aria-label={t('settings.claimCode.title')}
            aria-describedby="claim-code-expiry"
            value={claim.code}
            readOnly
            autoComplete="off"
            spellCheck={false}
          />
          <p id="claim-code-expiry" role={expired ? 'status' : 'timer'}>
            {expired ? t('settings.claimCode.expired') : t('settings.claimCode.remaining', { time: formatClaimCodeTime(seconds) })}
          </p>
        </div>
      )}

      {error && (
        <div className="auth-error claim-code-error" role="alert">
          <p>{t(claimCodeErrorKey(error))}</p>
          {detail && <p>{detail}</p>}
        </div>
      )}

      <div className="claim-code-actions">
        <button
          type="button"
          className="btn-primary"
          disabled={busy}
          onClick={() => claim ? setConfirmOpen(true) : generate()}
        >
          {t(busy ? 'settings.claimCode.generating' : claim ? 'settings.claimCode.regenerate' : 'settings.claimCode.generate')}
        </button>
        {claim && (
          <button type="button" className="btn-secondary" disabled={busy || expired} onClick={copy}>
            {t('settings.claimCode.copy')}
          </button>
        )}
      </div>
      <p className="ntf-hint claim-code-copy-status" role="status">{copyStatus ? t(copyStatus) : ''}</p>

      <div className="claim-code-instructions">
        <h3>{t('settings.claimCode.instructions')}</h3>
        <p>{t('settings.claimCode.commandHint')}</p>
        <code>claim --code &lt;{t('settings.claimCode.placeholder')}&gt;</code>
        <p>{t('settings.claimCode.validity')}</p>
        <p>{t('settings.claimCode.installLimit')}</p>
        <p>{t('settings.claimCode.regenerateHint')}</p>
      </div>

      <ConfirmDialog
        open={confirmOpen}
        title={t('settings.claimCode.regenerate')}
        message={t('settings.claimCode.confirm')}
        confirmText={t('settings.claimCode.regenerate')}
        onClose={() => setConfirmOpen(false)}
        onConfirm={async () => {
          setConfirmOpen(false);
          await generate();
        }}
      />
    </section>
  );
}
