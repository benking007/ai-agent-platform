import { readerFromCards, readerFromMarkdown } from './thread.js';
import { parseMessageAttachments } from './messageAttachments.js';

function idOf(value) { const id = Number(value); return Number.isSafeInteger(id) && id > 0 ? id : null; }

/** Keep the list and its cursor scoped to the current Bot, even after a stale response. */
export function analysisHistoryPage(data, botId, beforeId = null) {
  const bid = idOf(botId);
  const rows = (Array.isArray(data?.runs) ? data.runs : []).filter((run) => (
    bid !== null && idOf(run?.bot_id) === bid && idOf(run?.id) !== null
    && (beforeId === null || idOf(run.id) < beforeId)
  ));
  const nextCursor = rows.length ? Math.min(...rows.map((run) => idOf(run.id))) : null;
  const terminal = new Set(['succeeded', 'completed', 'partial', 'failed', 'cancelled', 'expired']);
  const items = rows.filter((run) => terminal.has(run.status) && analysisHistoryReader(run));
  return { items: mergeAnalysisHistory([], items), nextCursor, hasMore: Boolean(data?.has_more && nextCursor !== null) };
}

export function mergeAnalysisHistory(previous, incoming) {
  const unique = new Map();
  for (const run of [...(previous || []), ...(incoming || [])]) {
    const id = idOf(run?.id);
    if (id !== null) unique.set(id, run);
  }
  return [...unique.values()].sort((a, b) => Number(b.id) - Number(a.id));
}

export function analysisHistoryTitle(run, fallback = '分析记录') {
  const page = readerFromCards(run?.cards);
  const prompt = parseMessageAttachments(run?.user_message).text;
  return String(page?.title || prompt || fallback).trim().split('\n')[0].slice(0, 160) || fallback;
}

/** Open the actual owned Page; do not follow external expert delivery/session URLs. */
export function analysisHistoryReader(run, fallback = '分析记录') {
  for (const card of Array.isArray(run?.cards) ? run.cards : []) {
    const reader = readerFromCards([card]);
    if (!reader) continue;
    if (reader.libraryItemId != null && !idOf(reader.libraryItemId)) continue;
    return reader;
  }
  const markdown = typeof run?.answer === 'string' ? run.answer.trim() : '';
  if (!markdown) return null;
  const title = analysisHistoryTitle(run, fallback);
  return readerFromMarkdown(markdown, title) || { type: 'reader', kind: 'report', title, markdown, toc: [] };
}

/** An ended run is not necessarily a completed analysis. Never upgrade its outcome. */
export function analysisHistoryStatus(run, language = 'zh') {
  const outcome = run?.turn_plan?.outcome || run?.outcome || run?.status;
  const status = outcome === 'completed' ? 'succeeded' : outcome;
  const labels = {
    succeeded: ['已完成', 'Completed'], running: ['分析中', 'Analyzing'], planning: ['分析中', 'Analyzing'], finalizing: ['整理中', 'Preparing'],
    queued: ['等待中', 'Waiting'], paused: ['已暂停', 'Paused'], waiting_user: ['待确认', 'Awaiting confirmation'],
    cancelled: ['已停止', 'Stopped'], partial: ['已结束', 'Ended'], failed: ['已结束', 'Ended'], expired: ['已结束', 'Ended'],
  };
  return labels[status]?.[language === 'en' ? 1 : 0] || (language === 'en' ? 'Record' : '记录');
}
