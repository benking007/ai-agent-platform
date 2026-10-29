// Placeholder is never copied into the textarea value. An empty draft
// still sends the suggestion; any real typed text replaces it.
import { translate } from './i18n.js';

export function composerPlaceholder({ botName, suggestion, language } = {}) {
  const follow = String(suggestion || '').trim();
  if (follow) return follow;
  const name = String(botName || '').trim();
  if (name) return translate('composer.messageTo', { name }, language);
  return translate('composer.sendMessage', {}, language);
}

function attachmentNames(attachments) {
  return (Array.isArray(attachments) ? attachments : [])
    .map((item) => String(item?.name || item?.filename || '').trim())
    .filter(Boolean);
}

/**
 * 这一轮还在飞（在飞 run、直播、刚发出的占位、重试接流）时，输入条主按钮是停止。
 * 提案/审批确认也会把 sending 打上，那不是生成，不能换成停止。
 */
export function composerShowsStop({
  running = false,
  liveBusy = false,
  pending = false,
  retrying = false,
} = {}) {
  return Boolean(running || liveBusy || pending || retrying);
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

// IME 组字/选词时的 Enter：isComposing，或 keyCode/which 229（含原生事件上的同等标志）。
// 这类按键是输入法确认候选，不是用户要发送。
export function isComposerImeComposing(event) {
  if (!event) return false;
  const native = event.nativeEvent || event;
  return Boolean(
    event.isComposing
    || native.isComposing
    || event.keyCode === 229
    || native.keyCode === 229
    || event.which === 229
    || native.which === 229,
  );
}

// Enter 发送；Shift+Enter 换行（不拦截，交给 textarea）。
// 组字中的 Enter 直接忽略：不 preventDefault，也不发送。
// 不要求 Ctrl/Cmd。组字结束后的普通 Enter（isComposing 假且 keyCode 不是 229）仍发送。
export function applyComposerEnter(event, send) {
  if (!event || event.key !== 'Enter' || event.shiftKey) return false;
  if (isComposerImeComposing(event)) return false;
  if (typeof event.preventDefault === 'function') event.preventDefault();
  if (typeof send === 'function') send();
  return true;
}
