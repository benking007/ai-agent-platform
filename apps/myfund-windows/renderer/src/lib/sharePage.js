/** 公开分享页的纯函数：视图判定、消息归一化、回主站地址。 */

export function thinkText(message) {
  const raw = message?.think;
  if (raw == null) return '';
  return String(raw).trim();
}

export function shouldShowThink(message) {
  return message?.role === 'assistant' && Boolean(thinkText(message));
}

export function normalizeShareMessages(messages) {
  if (!Array.isArray(messages)) return [];
  return messages
    .filter((item) => item && (item.role === 'user' || item.role === 'assistant'))
    .map((item) => ({
      role: item.role,
      content: item.content == null ? '' : String(item.content),
      think: thinkText(item),
    }));
}

export function describeShareMessage(message) {
  return {
    role: message?.role,
    showThink: shouldShowThink(message),
    thinkCollapsedByDefault: true,
    renderMarkdown: message?.role === 'assistant' && Boolean(message?.content),
  };
}

export function resolveShareView({ loading, share, error } = {}) {
  if (loading) return 'loading';
  if (error || !share) return 'not_found';
  return 'ready';
}

/**
 * 回 myfund 主页：同域用相对 `/`（不进登录页）；否则用 origin + '/'。
 */
export function shareHomeHref(locationLike) {
  const loc = locationLike || (typeof window !== 'undefined' ? window.location : null);
  if (!loc) return '/';
  const origin = String(loc.origin || '').replace(/\/$/, '');
  if (!origin) return '/';
  try {
    const home = `${origin}/`;
    const currentOrigin = new URL(loc.href || home, home).origin;
    if (currentOrigin === new URL(home).origin) return '/';
    return home;
  } catch {
    return '/';
  }
}
