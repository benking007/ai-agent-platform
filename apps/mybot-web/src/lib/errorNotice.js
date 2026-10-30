import { dictionaries, localizeChrome, translate } from './i18n.js';

export function errorStatus(error) {
  const explicit = Number(error?.status || error?.statusCode);
  if (explicit >= 400 && explicit <= 599) return explicit;
  const message = String(error?.message || error || '');
  const match = message.match(/(?:HTTP\s*|status(?:\s+code)?\s*[:=]?\s*|(?:request|请求)\s*(?:failed|失败)?\s*[（(])(4\d{2}|5\d{2})/i);
  return match ? Number(match[1]) : 0;
}

function publicMessage(value, language) {
  const text = String(value || '').trim();
  if (!text || text.length > 240) return '';
  if (/<\/?[a-z!]|Traceback|SQLSTATE|\b(?:Exception|TypeError|SyntaxError|ReferenceError)\b|^\s*[\[{]|\bat .+\.[jt]sx?:\d|Internal Server Error|Request failed|请求失败|Failed to fetch|NetworkError|Load failed/i.test(text)) return '';
  const key = Object.keys(dictionaries.zh).find((name) => dictionaries.zh[name] === text || dictionaries.en[name] === text);
  const localized = key ? translate(key, {}, language) : localizeChrome(text, language);
  // Unknown backend copy should not switch the language of the interface.
  if (language === 'en' && /[\u3400-\u9fff]/.test(localized)) return '';
  if (language !== 'en' && !/[\u3400-\u9fff]/.test(localized)) return '';
  return localized;
}

/** Describe a failure without exposing proxy HTML, stack traces or internal JSON. */
export function describeError(error, language = 'zh', { offline = false, sessionRecovery = true } = {}) {
  const status = errorStatus(error);
  const raw = String(error?.message || error || '');
  const connectionFailure = /Failed to fetch|NetworkError|network request failed|Load failed|network.*(?:lost|error|unstable)|网络|连接.*(?:中断|断开)|ERR_(?:NETWORK|CONNECTION|INTERNET)/i.test(raw) || error?.recoverableNetwork;
  let kind = 'action';
  if (offline && (connectionFailure || status >= 500 || status === 408)) kind = 'offline';
  else if (status === 401 && sessionRecovery) kind = 'session';
  else if (status === 403) kind = 'permission';
  else if (status === 404) kind = 'missing';
  else if (status === 429) kind = 'rate';
  else if (status === 408 || status === 504 || /timed?\s*out|timeout|超时/i.test(raw)) kind = 'timeout';
  else if (status >= 500 || /Internal Server Error|Bad Gateway|Service Unavailable/i.test(raw)) kind = 'server';
  else if (connectionFailure) kind = 'network';
  else if (status === 400 || status === 422 || (status === 401 && !sessionRecovery)) kind = 'validation';
  const safe = publicMessage(raw, language);
  const description = (kind === 'action' || kind === 'validation') && safe
    ? safe
    : translate(`error.${kind}Description`, {}, language);
  const detail = status ? `HTTP ${status}` : ['network', 'offline', 'timeout'].includes(kind) ? 'NETWORK_ERROR' : '';
  return {
    kind,
    status,
    title: translate(`error.${kind}Title`, {}, language),
    description,
    detail,
    requiresLogin: kind === 'session',
  };
}
