// Placeholder is never copied into the textarea value. An empty draft
// still sends the suggestion; any real typed text replaces it.

export function composerPlaceholder({ botName, suggestion } = {}) {
  const follow = String(suggestion || '').trim();
  if (follow) return follow;
  const name = String(botName || '').trim();
  return name ? `给${name}发消息` : '发一条消息';
}

function attachmentNames(attachments) {
  return (Array.isArray(attachments) ? attachments : [])
    .map((item) => String(item?.name || item?.filename || '').trim())
    .filter(Boolean);
}

export function composerCanSend({
  draft,
  suggestion,
  hasBot,
  sending,
  inFlight = false,
  enabled = true,
  attachments,
} = {}) {
  // 上一回合还在思考时不能再发，避免叠出第二行「正在思考」。
  if (!hasBot || sending || inFlight) return false;
  if (String(draft || '').trim()) return true;
  if (attachmentNames(attachments).length > 0 && enabled) return true;
  if (!enabled) return false;
  return Boolean(String(suggestion || '').trim());
}

export function composerSendText({ draft, suggestion } = {}) {
  const typed = String(draft || '').trim();
  if (typed) return typed;
  return String(suggestion || '').trim();
}

export function composerOutgoingText({ draft, suggestion } = {}) {
  // 附件走上传 id，不把「附件：文件名」写进发给模型的正文。
  return composerSendText({ draft, suggestion });
}
