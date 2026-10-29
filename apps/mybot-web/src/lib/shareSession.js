const FORMAL_SESSION_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function isFormalInvestSessionId(sessionId) {
  return FORMAL_SESSION_RE.test(String(sessionId || '').trim());
}

export function shareSessionIdFromOpenUrl(openUrl) {
  const raw = String(openUrl || '').trim();
  if (!raw) return '';
  try {
    const sid = new URL(raw).searchParams.get('session_id') || '';
    return isFormalInvestSessionId(sid) ? sid : '';
  } catch {
    return '';
  }
}

export function shareSessionIdForRun(run) {
  const delivery = run?.delivery;
  const openUrl = delivery?.agent?.open_url;
  return shareSessionIdFromOpenUrl(openUrl);
}

/** 公开分享页在 myfund 主站。mybot 公开站上生成的链接仍落到 https://myfund.work。 */
const MYBOT_PUBLIC_HOSTS = new Set(['invstbot.com', 'www.invstbot.com']);

export function sharePublicOrigin(win = typeof window !== 'undefined' ? window : null) {
  const location = win?.location;
  if (!location) return '';
  const { origin, hostname } = location;
  const host = String(hostname || '').toLowerCase();
  if (MYBOT_PUBLIC_HOSTS.has(host)) {
    return 'https://myfund.work';
  }
  if (host === 'localhost' || host === '127.0.0.1') {
    return origin;
  }
  return origin;
}

export function shareMessagesFromRun(run) {
  const user = String(run?.user_message || '').trim();
  if (!user) return [];
  const messages = [{ role: 'user', content: user }];
  const answer = String(run?.answer || '').trim();
  if (answer) messages.push({ role: 'assistant', content: answer });
  return messages;
}
