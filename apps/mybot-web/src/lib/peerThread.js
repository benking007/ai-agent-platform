/** 站内 bot↔代理对话流。本轮只读；continuable 即使服务端将来放开，UI 仍先关掉。 */

import { translate } from './i18n.js';
import { resolveAgentIcon } from './thread.js';

export const PEER_FAILED_TEXT = '投递未完成';

const KINDS = new Set(['brief', 'progress', 'reply', 'readout', 'failed']);

function clip(value) {
  return String(value || '').trim();
}

function normalizeReader(raw) {
  if (!raw || typeof raw !== 'object') return null;
  if (String(raw.type || '') !== 'reader') return null;
  const libraryItemId = Number(raw.library_item_id || raw.libraryItemId) || 0;
  const markdown = clip(raw.markdown);
  if (!markdown && !libraryItemId) return null;
  const library = libraryItemId > 0 || clip(raw.kind) === 'library';
  const toc = Array.isArray(raw.toc)
    ? raw.toc.map((item) => clip(item)).filter(Boolean).slice(0, library ? 32 : 5)
    : [];
  return {
    type: 'reader',
    kind: clip(raw.kind) || (library ? 'library' : 'report'),
    title: clip(raw.title) || (library ? '资料页' : '分析报告'),
    excerpt: clip(raw.excerpt),
    toc,
    markdown,
    libraryItemId: libraryItemId > 0 ? libraryItemId : null,
  };
}

function normalizeMessage(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const kind = clip(raw.kind);
  if (!KINDS.has(kind)) return null;
  if (kind === 'failed') {
    return {
      id: clip(raw.id) || 'failed',
      role: 'system',
      kind: 'failed',
      text: PEER_FAILED_TEXT,
    };
  }
  const reader = kind === 'reply' ? normalizeReader(raw.reader) : null;
  const library = Boolean(reader && (reader.kind === 'library' || reader.libraryItemId));
  const text = reader && !library ? '' : clip(raw.text);
  if (kind === 'reply' && !text && !reader) return null;
  if (kind !== 'reply' && !text) return null;
  return {
    id: clip(raw.id) || kind,
    role: kind === 'reply' ? 'agent' : 'bot',
    kind,
    phase: clip(raw.phase),
    text,
    summary: clip(raw.summary),
    reader,
    brief_source: clip(raw.brief_source),
  };
}

export function normalizePeerThread(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const callId = clip(raw.call_id);
  if (!callId) return null;
  const agent = raw.agent && typeof raw.agent === 'object' ? raw.agent : {};
  const name = clip(agent.name);
  let messages = (Array.isArray(raw.messages) ? raw.messages : [])
    .map(normalizeMessage)
    .filter(Boolean);
  const failed = clip(raw.status) === 'failed' || messages.some((item) => item.kind === 'failed');
  if (failed) {
    messages = messages.filter((item) => item.role !== 'agent' && item.kind !== 'reply');
    if (!messages.some((item) => item.kind === 'failed')) {
      messages.push({
        id: 'failed',
        role: 'system',
        kind: 'failed',
        text: PEER_FAILED_TEXT,
      });
    }
  }
  return {
    call_id: callId,
    run_id: raw.run_id ?? null,
    session_id: clip(raw.session_id),
    readonly: true,
    continuable: false,
    status: clip(raw.status),
    agent: {
      id: agent.id ?? null,
      kind: clip(agent.kind),
      name: name || '助手',
      icon: resolveAgentIcon(agent),
      open_url: clip(agent.open_url),
    },
    messages,
  };
}

export function peerThreadLabel(message) {
  if (!message) return '';
  if (message.kind === 'brief') return translate('peer.brief');
  if (message.kind === 'progress') return translate('peer.progress');
  if (message.kind === 'readout') return translate('peer.readout');
  if (message.kind === 'failed') return translate('chat.deliveryFailed');
  return '';
}
