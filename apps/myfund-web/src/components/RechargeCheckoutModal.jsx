import { useEffect, useRef, useState } from 'react';
import {
  RECHARGE_IFRAME_READY_MS,
  RECHARGE_IFRAME_REFERRER_POLICY,
  RECHARGE_TIERS,
  buildRechargeCheckoutUrl,
  yuanToPoints,
} from '../lib/rechargeCheckout.js';

export default function RechargeCheckoutModal({ username, t, onClose, desktopCheckout }) {
  const [checkoutUrl, setCheckoutUrl] = useState('');
  const [iframeFailed, setIframeFailed] = useState(false);
  const iframeReadyRef = useRef(false);
  const openingRef = useRef(false);
  const closedRef = useRef(false);
  const [desktopOpening, setDesktopOpening] = useState(false);
  const [desktopError, setDesktopError] = useState(false);

  useEffect(() => {
    closedRef.current = false;
    return () => { closedRef.current = true; };
  }, []);

  useEffect(() => {
    if (!checkoutUrl) return undefined;
    iframeReadyRef.current = false;
    setIframeFailed(false);
    const timer = window.setTimeout(() => {
      if (!iframeReadyRef.current) setIframeFailed(true);
    }, RECHARGE_IFRAME_READY_MS);
    return () => window.clearTimeout(timer);
  }, [checkoutUrl]);

  const handleClose = () => {
    closedRef.current = true;
    iframeReadyRef.current = false;
    setCheckoutUrl('');
    setIframeFailed(false);
    onClose?.();
  };

  const markReady = () => {
    iframeReadyRef.current = true;
    setIframeFailed(false);
  };
  const chooseTier = async money => {
    const bridge = typeof window !== 'undefined' ? window.myfundDesktop : undefined;
    if (!bridge && !desktopCheckout) { setCheckoutUrl(buildRechargeCheckoutUrl(username, money)); return; }
    if (openingRef.current) return;
    openingRef.current = true;
    setDesktopOpening(true);
    setDesktopError(false);
    try {
      const open = desktopCheckout || bridge.openCheckout;
      const result = await open({ username, money });
      if (!result?.opened) throw new Error('Checkout did not open');
      if (!closedRef.current) { closedRef.current = true; onClose?.(); }
    } catch {
      if (!closedRef.current) setDesktopError(true);
    } finally {
      openingRef.current = false;
      if (!closedRef.current) setDesktopOpening(false);
    }
  };

  return (
    <div className="modal-overlay" onClick={handleClose}>
      <div
        className={`modal-card account-recharge-modal${checkoutUrl ? ' is-checkout' : ''}`}
        role="dialog"
        aria-modal="true"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="modal-header">
          <h2 className="modal-title">{t('account.rechargeTitle')}</h2>
          <button type="button" className="modal-close" onClick={handleClose} aria-label={t('common.close')}>×</button>
        </div>
        <p className="modal-desc">{t('account.rechargeDescription')}</p>
        {checkoutUrl ? (
          <div className="account-recharge-checkout">
            <iframe
              className="account-recharge-iframe"
              title={t('account.rechargeIframeTitle')}
              src={checkoutUrl}
              referrerPolicy={RECHARGE_IFRAME_REFERRER_POLICY}
              onLoad={markReady}
              onError={() => setIframeFailed(true)}
            />
            {iframeFailed && (
              <p className="account-recharge-iframe-hint" role="status">{t('account.rechargeIframeFailed')}</p>
            )}
          </div>
        ) : (
          <div className="account-recharge-tiers">
            {RECHARGE_TIERS.map((money) => (
              <button
                key={money}
                type="button"
                className="btn-secondary account-recharge-tier"
                onClick={() => chooseTier(money)}
                disabled={desktopOpening}
              >
                <span className="account-recharge-tier-amount">{t('account.rechargeTier', { amount: money })}</span>
                <span className="account-recharge-tier-points">{t('account.rechargeTierPoints', { n: yuanToPoints(money) })}</span>
              </button>
            ))}
          </div>
        )}
        {desktopOpening && <p role="status">{t('account.rechargeDesktopOpening')}</p>}
        {desktopError && <p role="alert">{t('account.rechargeDesktopFailed')}</p>}
      </div>
    </div>
  );
}
