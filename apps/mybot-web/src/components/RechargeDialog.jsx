import { accountSettingsText } from '../lib/accountSettingsStrings.js';
import { RECHARGE_TIERS, buildAccountCheckoutUrl } from '../lib/accountSettings.js';
import { useEffect, useRef, useState } from 'react';
import SettingsModalFrame from './SettingsModalFrame.jsx';
import '../settings.css';

function Status({ message, error = false }) {
  return message ? (
    <p className={`settings-feedback${error ? ' error' : ''}`} role={error ? 'alert' : 'status'}>
      {message}
    </p>
  ) : null;
}

export function RechargeDialog({ username, text, onClose, onRefresh }) {
  const [checkoutUrl, setCheckoutUrl] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const [loaded, setLoaded] = useState(false);
  const aliveRef = useRef(true);
  useEffect(() => {
    aliveRef.current = true;
    return () => { aliveRef.current = false; };
  }, []);
  async function choose(amount) {
    if (busy) return;
    setError(false);
    const bridge = window.myfundDesktop;
    if (!bridge?.openCheckout) {
      setLoaded(false);
      setCheckoutUrl(buildAccountCheckoutUrl(username, amount));
      return;
    }
    setBusy(true);
    try {
      const result = await bridge.openCheckout({ username, money: amount });
      if (!result?.opened) throw new Error();
      if (aliveRef.current) {
        onRefresh?.();
        onClose();
      }
    } catch {
      if (aliveRef.current) setError(true);
    } finally {
      if (aliveRef.current) setBusy(false);
    }
  }
  return (
    <SettingsModalFrame
      title={text('rechargeTitle')}
      closeLabel={text('close')}
      onClose={() => { onRefresh?.(); onClose(); }}
      className="settings-checkout-layer"
      busy={busy}
    >
      {checkoutUrl ? (
        <div className="settings-checkout">
          <iframe
            title={text('rechargeTitle')}
            src={checkoutUrl}
            referrerPolicy="no-referrer-when-downgrade"
            onLoad={() => setLoaded(true)}
            onError={() => { setLoaded(true); setError(true); }}
          />
          {!loaded ? <p className="settings-help" role="status">{text('checkoutLoading')}</p> : null}
          <p className="settings-help">
            {text('checkoutHint')}
            {' '}
            <a href={checkoutUrl} target="_blank" rel="noopener noreferrer">{text('checkoutFallback')}</a>
          </p>
        </div>
      ) : (
        <>
          <p className="settings-help">{text('rechargeHint')}</p>
          <div className="settings-recharge-tiers">
            {RECHARGE_TIERS.map((amount) => (
              <button key={amount} type="button" disabled={busy || !username} onClick={() => choose(amount)}>
                <strong>¥{amount}</strong>
                <span>{(amount * 200).toLocaleString()} {text('rechargePoints')}</span>
              </button>
            ))}
          </div>
        </>
      )}
      <Status error message={error ? text('rechargeFailed') : ''} />
    </SettingsModalFrame>
  );
}

export function useAccountRechargeText(language) {
  return (key) => accountSettingsText(language, key);
}
