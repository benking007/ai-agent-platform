import { useEffect, useState } from 'react';

export default function ConnectorOAuthDone() {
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
      <h1>{ok ? '授权完成' : '授权没有完成'}</h1>
      <p>{ok ? '可以关闭这个窗口，连接状态会回到应用里。' : (message || '请回到连接应用后重试。')}</p>
    </div>
  );
}
