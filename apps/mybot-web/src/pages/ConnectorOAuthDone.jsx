import { useEffect, useState } from 'react';
import { useTranslation } from '../components/PreferencesProvider.jsx';
import { connectorErrorCopy } from '../lib/connectorCopy.js';

export default function ConnectorOAuthDone() {
  const { t } = useTranslation();
  const [status, setStatus] = useState('');
  const [message, setMessage] = useState('');

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const nextStatus = params.get('status') || 'error';
    const nextMessage = params.get('message') || '';
    const slug = params.get('slug') || '';
    setStatus(nextStatus);
    setMessage(nextMessage);
    try {
      if (window.opener && !window.opener.closed) {
        window.opener.postMessage(
          { type: 'connector-oauth', status: nextStatus, message: nextMessage, slug },
          window.location.origin,
        );
      }
    } catch {
      /* 弹窗被浏览器隔离时，用户仍可在原窗口刷新状态 */
    }
  }, []);

  const ok = status === 'ok';
  return (
    <div className="connector-oauth-done">
      <h1>{ok ? t('connectors.oauthDone') : t('connectors.oauthNotDone')}</h1>
      <p>{ok ? t('connectors.oauthClose') : (message ? connectorErrorCopy(message) : t('connectors.oauthRetry'))}</p>
    </div>
  );
}
