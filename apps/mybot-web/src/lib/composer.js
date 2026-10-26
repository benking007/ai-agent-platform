// Placeholder is never copied into the textarea value. An empty draft
// still sends the suggestion; any real typed text replaces it.

export function composerPlaceholder({ botName, suggestion } = {}) {
  const follow = String(suggestion || '').trim();
  if (follow) return follow;
  const name = String(botName || '').trim();
  return name ? `给${name}发消息` : '发一条消息';
}

export function composerCanSend({
  draft,
  suggestion,
  hasBot,
  sending,
  enabled = true,
} = {}) {
  if (!hasBot || sending) return false;
  if (String(draft || '').trim()) return true;
  if (!enabled) return false;
  return Boolean(String(suggestion || '').trim());
}

export function composerSendText({ draft, suggestion } = {}) {
  const typed = String(draft || '').trim();
  if (typed) return typed;
  return String(suggestion || '').trim();
}
