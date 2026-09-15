import { useEffect, useRef, useState } from 'react';
import {
  RECHARGE_IFRAME_READY_MS,
  RECHARGE_IFRAME_REFERRER_POLICY,
  RECHARGE_TIERS,
  buildRechargeCheckoutUrl,
  yuanToPoints,
} from '../lib/rechargeCheckout.js';

export default function RechargeCheckoutModal({ username, t, onClose }) {
  const [checkoutUrl, setCheckoutUrl] = useState('');
  const [iframeFailed, setIframeFailed] = useState(false);
  const iframeReadyRef = useRef(false);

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
    iframeReadyRef.current = false;
    setCheckoutUrl('');
    setIframeFailed(false);
    onClose?.();
  };

  const markReady = () => {
    iframeReadyRef.current = true;
    setIframeFailed(false);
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
                onClick={() => setCheckoutUrl(buildRechargeCheckoutUrl(username, money))}
              >
                <span className="account-recharge-tier-amount">{t('account.rechargeTier', { amount: money })}</span>
                <span className="account-recharge-tier-points">{t('account.rechargeTierPoints', { n: yuanToPoints(money) })}</span>
              </button>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
