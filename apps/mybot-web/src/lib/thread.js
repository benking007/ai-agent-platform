import { translate } from './i18n.js';
import { parseIcon } from './botIcon.js';
import { parseMessageAttachments } from './messageAttachments.js';
import {
  shareMessagesFromRun,
  shareSessionIdForRun,
} from './shareSession.js';

const SCHEDULE_TYPES = new Set(['cron', 'interval', 'daily']);

const CONFIRM_REPLIES = new Set(['确认', '批准', '同意', '好的', '开始']);
const CANCEL_REPLIES = new Set(['取消', '拒绝', '忽略', '不要']);

export function extractJsonObject(text, start) {
  if (start < 0 || text[start] !== '{') return '';
  let depth = 0;
  let inStr = false;
  let esc = false;
  for (let i = start; i < text.length; i += 1) {
    const ch = text[i];
    if (inStr) {
      if (esc) esc = false;
      else if (ch === '\\') esc = true;
      else if (ch === '"') inStr = false;
      continue;
    }
    if (ch === '"') inStr = true;
    else if (ch === '{') depth += 1;
    else if (ch === '}') {
      depth -= 1;
      if (depth === 0) return text.slice(start, i + 1);
    }
  }
  return '';
}

function stripJsonBlock(text, start, blob) {
  let before = text.slice(0, start);
  let after = text.slice(start + blob.length);
  before = before.replace(/```(?:json)?[ \t]*\r?\n?$/i, '');
  after = after.replace(/^[ \t]*\r?\n?```(?:\w*)?[ \t]*/i, '');
  return `${before}${after}`.replace(/[ \t]+$/gm, '').replace(/\n{3,}/g, '\n\n').trim();
}

function lastMarkedObject(text, marker) {
  const raw = String(text || '');
  const idx = raw.lastIndexOf(marker);
  if (idx < 0) return null;
  const start = raw.lastIndexOf('{', idx);
  if (start < 0) return null;
  const blob = extractJsonObject(raw, start);
  if (!blob) return null;
  try {
    return { start, blob, parsed: JSON.parse(blob) };
  } catch {
    return null;
  }
}

export function splitAskUser(raw) {
  const text = String(raw || '');
  const found = lastMarkedObject(text, '"ask_user"');
  if (!found) return { text: text.trim(), ask: null };
  const payload = found.parsed && found.parsed.ask_user;
  if (!payload || !payload.question) return { text: text.trim(), ask: null };
  const choices = Array.isArray(payload.choices)
    ? payload.choices.map((item) => String(item))
    : [];
  return {
    text: stripJsonBlock(text, found.start, found.blob),
    ask: { question: String(payload.question), choices },
  };
}

export function extractProposal(raw) {
  const found = lastMarkedObject(String(raw || ''), '"proposal"');
  if (!found) return null;
  const payload = found.parsed && found.parsed.proposal;
  return normalizeProposal(payload, null, '');
}

export function normalizeProposal(payload, proposalId, status) {
  if (!payload || typeof payload !== 'object') return null;
  const name = String(payload.name || '').trim();
  const taskType = String(payload.task_type || '').trim();
  const scheduleType = String(payload.schedule_type || '').trim();
  const scheduleValue = String(payload.schedule_value || '').trim();
  if (!name || !taskType || !SCHEDULE_TYPES.has(scheduleType) || !scheduleValue) {
    return null;
  }
  const symbols = Array.isArray(payload.symbols)
    ? payload.symbols.map((item) => String(item).trim()).filter(Boolean)
    : [];
  const id = proposalId ?? payload.id ?? payload.proposal_id ?? null;
  return {
    id: id == null || id === '' ? null : id,
    name: name.slice(0, 128),
    task_type: taskType.slice(0, 64),
    schedule_type: scheduleType,
    schedule_value: scheduleValue.slice(0, 256),
    description: String(payload.description || '').trim().slice(0, 2000),
    symbols: symbols.slice(0, 200),
    timezone: String(payload.timezone || 'Asia/Shanghai').trim() || 'Asia/Shanghai',
    status: String(status || payload.status || 'pending_approval'),
    rejected_reason: String(payload.rejected_reason || '').trim(),
  };
}

export function proposalStatusHint({ status, selected, rejectedReason } = {}) {
  const value = String(status || '').toLowerCase();
  if (selected === '取消' || value === 'rejected' || value === 'ignored') {
    return '已取消';
  }
  if (value === 'failed') {
    const reason = String(rejectedReason || '').trim().slice(0, 80);
    return reason
      ? translate('chat.proposalFailedReason', { reason })
      : translate('chat.proposalFailed');
  }
  if (value === 'active') return '任务已创建并启动';
  return '已确认，任务开始创建';
}

export function buildingProposalIds(state) {
  return Object.values(state || {})
    .filter((item) => item?.id != null && String(item.status || '').toLowerCase() === 'building')
    .map((item) => Number(item.id))
    .filter((id) => Number.isFinite(id));
}

const READER_MIN_CHARS = 360;
const READER_HEADING_MIN_CHARS = 200;
const READER_MIN_HEADINGS = 2;
const EXCERPT_LIMIT = 96;
const LIBRARY_EXCERPT_LIMIT = 280;
const TITLE_LIMIT = 80;
const LIBRARY_MARK_OPEN = '<!--library_page ';
function clip(text, limit) {
  const value = String(text || '').replace(/\s+/g, ' ').trim();
  if (value.length <= limit) return value;
  return `${value.slice(0, limit - 1).trimEnd()}…`;
}

function plain(text) {
  return String(text || '').replace(/[*_`]+/g, '').trim();
}

function isHeadingLine(line) {
  return /^#{1,6}\s+\S/.test(String(line || '').trim());
}

export function extractHeadings(markdown) {
  const titles = [];
  const raw = String(markdown || '');
  const matcher = /^(#{1,6})\s+(.+?)\s*$/gm;
  let match = matcher.exec(raw);
  while (match) {
    const cleaned = plain(match[2]);
    if (cleaned) titles.push(cleaned);
    match = matcher.exec(raw);
  }
  return titles;
}

export function isLongForm(markdown) {
  const body = String(markdown || '').trim();
  if (!body) return false;
  const headings = extractHeadings(body);
  if (body.length >= READER_MIN_CHARS) return true;
  if (headings.length && body.length >= READER_HEADING_MIN_CHARS) return true;
  return headings.length >= READER_MIN_HEADINGS;
}

function firstParagraph(markdown) {
  for (const block of String(markdown || '').trim().split(/\n\s*\n/)) {
    const line = block.trim();
    if (!line || isHeadingLine(line.split('\n')[0] || '')) continue;
    if (line.startsWith('```')) continue;
    let first = line.split('\n')[0].trim();
    if (/^[-*>]/.test(first)) first = first.replace(/^[-*>]\s*/, '');
    const cleaned = plain(first);
    if (cleaned) return cleaned;
  }
  return '';
}

const MODULE_HEADING_RE = /^模块\s*[A-Za-z0-9]/i;
const TOC_BODY_LIMIT = 32;

function isModuleHeading(title) {
  return MODULE_HEADING_RE.test(String(title || '').trim());
}

function firstHeadingLevel(body) {
  const lines = String(body || '').trim().split('\n');
  if (!lines.length) return null;
  const match = /^(#{1,6})\s+(.+?)\s*$/.exec(lines[0].trim());
  if (!match) return null;
  return { level: match[1].length, title: plain(match[2]) };
}

function hasResearchH1(body) {
  const parsed = firstHeadingLevel(body);
  return Boolean(parsed && parsed.level === 1 && parsed.title && !isModuleHeading(parsed.title));
}

function reportTitleFallback() {
  return translate('chat.report');
}

function libraryTitleFallback() {
  return translate('chat.libraryPage');
}

function tocHeadingText() {
  return translate('chat.tocHeading');
}

function isTocHeadingTitle(title) {
  const value = plain(title);
  if (!value) return false;
  if (/^(?:目录|contents)$/i.test(value)) return true;
  return value.toLowerCase() === tocHeadingText().toLowerCase();
}

function bodyHasTocSection(body) {
  return String(body || '').split('\n').some((line) => {
    const match = /^##\s+(.+?)\s*$/.exec(line.trim());
    return Boolean(match && isTocHeadingTitle(match[1]));
  });
}

function localizeTocHeading(body) {
  const heading = tocHeadingText();
  return String(body || '').split('\n').map((line) => {
    const match = /^##\s+(.+?)\s*$/.exec(line.trim());
    if (!match || !isTocHeadingTitle(match[1]) || match[1].trim() === heading) return line;
    return `## ${heading}`;
  }).join('\n');
}

function tocBodyEntries(body) {
  const entries = [];
  const matcher = /^(#{1,6})\s+(.+?)\s*$/gm;
  let match = matcher.exec(String(body || ''));
  while (match) {
    const level = match[1].length;
    const title = plain(match[2]);
    if (level >= 2 && title && !isTocHeadingTitle(title)) entries.push(title);
    match = matcher.exec(body);
  }
  return entries;
}

function resolveReportTitle(body, reportTitle) {
  const fallback = reportTitleFallback();
  const explicit = clip(plain(reportTitle || ''), TITLE_LIMIT);
  if (explicit) return explicit || fallback;
  const parsed = firstHeadingLevel(body);
  if (parsed && parsed.level === 1 && parsed.title && !isModuleHeading(parsed.title)) {
    return clip(parsed.title, TITLE_LIMIT) || fallback;
  }
  return fallback;
}

function navigationToc(headings, title) {
  const items = [];
  for (const item of headings) {
    if (item === title || isTocHeadingTitle(item)) continue;
    items.push(item);
    if (items.length >= TOC_BODY_LIMIT) break;
  }
  return items;
}

function replaceLeadingH1(body, title) {
  const lines = String(body || '').split('\n');
  if (!lines.length) return `# ${title}`;
  if (/^#\s+\S/.test(lines[0])) {
    lines[0] = `# ${title}`;
    return lines.join('\n').trim();
  }
  return body;
}

export function ensureReaderReportBody(markdown, reportTitle = '') {
  const raw = String(markdown || '').trim();
  if (!raw || !isLongForm(raw)) return raw;
  const explicitTitle = clip(plain(reportTitle || ''), TITLE_LIMIT);
  const heading = tocHeadingText();
  let body = localizeTocHeading(raw);
  let title = explicitTitle || resolveReportTitle(body, '');
  let hasH1 = hasResearchH1(body);
  if (explicitTitle && hasH1) {
    const current = firstHeadingLevel(body);
    if (current && current.title !== explicitTitle) {
      body = replaceLeadingH1(body, explicitTitle);
    }
  }
  hasH1 = hasResearchH1(body);
  const hasToc = bodyHasTocSection(body);
  const tocEntries = tocBodyEntries(body);
  if (hasH1 && hasToc) return body;
  if (hasH1 && !hasToc && tocEntries.length) {
    const lines = body.split('\n');
    let insertAt = 1;
    while (insertAt < lines.length && !lines[insertAt].trim()) insertAt += 1;
    const block = [`## ${heading}`, '', ...tocEntries.slice(0, TOC_BODY_LIMIT).map((item) => `- ${item}`), ''];
    return [...lines.slice(0, insertAt), ...block, ...lines.slice(insertAt)].join('\n').trim();
  }
  if (!hasH1) {
    const parts = [`# ${title}`, ''];
    if (!hasToc && tocEntries.length) {
      parts.push(`## ${heading}`, '', ...tocEntries.slice(0, TOC_BODY_LIMIT).map((item) => `- ${item}`), '');
    }
    parts.push(body);
    return parts.join('\n').trim();
  }
  return body;
}

export function readerFromMarkdown(markdown, reportTitle = '') {
  const raw = String(markdown || '').trim();
  if (!isLongForm(raw)) return null;
  const body = ensureReaderReportBody(raw, reportTitle);
  const headings = extractHeadings(body);
  const title = resolveReportTitle(body, reportTitle);
  const excerpt = clip(firstParagraph(raw), EXCERPT_LIMIT);
  let toc = navigationToc(headings, title);
  if (!toc.length) {
    toc = headings.filter((item) => item !== title).slice(0, TOC_BODY_LIMIT);
  }
  return {
    type: 'reader',
    kind: 'report',
    title: clip(title, TITLE_LIMIT) || reportTitleFallback(),
    excerpt,
    toc,
    markdown: body,
  };
}

export function splitLibraryPageMarker(raw) {
  const text = String(raw || '');
  const start = text.lastIndexOf(LIBRARY_MARK_OPEN);
  let cleaned = text.replace(/<!--library_page_failed\s*-->/g, '');
  if (start < 0) return { text: cleaned.trim(), page: null };
  let jsonStart = start + LIBRARY_MARK_OPEN.length;
  while (jsonStart < text.length && /\s/.test(text[jsonStart])) jsonStart += 1;
  const blob = extractJsonObject(text, jsonStart);
  if (!blob) return { text: cleaned.trim(), page: null };
  const end = jsonStart + blob.length;
  const close = text.indexOf('-->', end);
  if (close < 0 || text.slice(end, close).trim()) return { text: cleaned.trim(), page: null };
  let page = null;
  try {
    const parsed = JSON.parse(blob);
    if (parsed && typeof parsed === 'object') page = parsed;
  } catch {
    page = null;
  }
  cleaned = `${text.slice(0, start)}${text.slice(close + 3)}`.replace(/<!--library_page_failed\s*-->/g, '');
  return { text: cleaned.trim(), page };
}

export function libraryReaderFromPage(page) {
  if (!page || typeof page !== 'object') return null;
  const libraryItemId = Number(page.id || page.library_item_id || page.libraryItemId);
  if (!Number.isInteger(libraryItemId) || libraryItemId <= 0) return null;
  const toc = Array.isArray(page.toc)
    ? page.toc.map((item) => String(item).trim()).filter(Boolean).slice(0, TOC_BODY_LIMIT)
    : [];
  return {
    type: 'reader',
    kind: 'library',
    title: clip(page.title || libraryTitleFallback(), TITLE_LIMIT) || libraryTitleFallback(),
    excerpt: clip(page.summary || page.excerpt || '', LIBRARY_EXCERPT_LIMIT),
    toc,
    markdown: '',
    libraryItemId,
  };
}

function isLibraryReader(reader) {
  return Boolean(reader && (reader.kind === 'library' || reader.libraryItemId));
}

export function normalizeReader(card) {
  if (!card || typeof card !== 'object') return null;
  if (String(card.type || '') !== 'reader') return null;
  const libraryItemId = Number(card.library_item_id || card.libraryItemId) || 0;
  const markdown = String(card.markdown || '').trim();
  if (!markdown && !libraryItemId) return null;
  const toc = Array.isArray(card.toc)
    ? card.toc.map((item) => String(item).trim()).filter(Boolean).slice(0, TOC_BODY_LIMIT)
    : [];
  const library = libraryItemId > 0 || String(card.kind || '') === 'library';
  return {
    type: 'reader',
    kind: String(card.kind || (library ? 'library' : 'report')),
    title: clip(card.title || (library ? libraryTitleFallback() : reportTitleFallback()), TITLE_LIMIT)
      || (library ? libraryTitleFallback() : reportTitleFallback()),
    excerpt: clip(card.excerpt || '', library ? LIBRARY_EXCERPT_LIMIT : EXCERPT_LIMIT),
    toc,
    markdown,
    libraryItemId: libraryItemId > 0 ? libraryItemId : null,
  };
}

export function readerFromCards(cards) {
  if (!Array.isArray(cards)) return null;
  for (const card of cards) {
    const reader = normalizeReader(card);
    if (reader) return reader;
  }
  return null;
}

const MICRO_INTENTS = new Set(['show', 'create', 'edit']);
const MICRO_APP_ID = /^[a-f0-9]{32}$/;
const MICRO_SHARE_PATH = /^\/micro-share\/[A-Za-z0-9_-]{1,256}$/;

function microAppView(app) {
  if (!app || typeof app !== 'object' || !MICRO_APP_ID.test(String(app.app_id || ''))) return null;
  const latest = app.latest_run && typeof app.latest_run === 'object' ? app.latest_run : null;
  return {
    app_id: String(app.app_id),
    title: clip(app.title || '', TITLE_LIMIT),
    summary: clip(app.summary || '', 280),
    phase: String(app.phase || ''),
    latest_version: Math.max(0, Number(app.latest_version) || 0),
    published_version: Math.max(0, Number(app.published_version) || 0),
    latest_run: latest ? { id: latest.id, status: String(latest.status || ''), error: latest.error || '', lifecycle: latest.lifecycle || null } : null,
    share_path: MICRO_SHARE_PATH.test(String(app.share_path || '')) ? app.share_path : '',
  };
}

/** run.micro_apps → cards the chat can render. Unknown shapes are dropped. */
export function microAppCardsFromRun(run) {
  const raw = Array.isArray(run?.micro_apps) ? run.micro_apps : [];
  const cards = [];
  for (const card of raw) {
    if (!card || card.type !== 'micro_app' || !MICRO_INTENTS.has(card.intent) || !card.card_id) continue;
    const app = card.app_id ? microAppView(card.app) : null;
    if (card.intent !== 'create' && !app && card.state !== 'deleted') continue;
    cards.push({
      cardId: String(card.card_id),
      intent: card.intent,
      prompt: clip(card.prompt || '', 2000),
      app,
      deleted: card.state === 'deleted',
    });
  }
  return cards;
}

export function allowsPageCard(run) {
  if (!run || typeof run !== 'object') return false;
  if (String(run.execution || '').toLowerCase() === 'expert') return true;
  return Boolean(normalizeDelivery(run.delivery));
}

// Composer watermark for the next question the user can send.
// First match wins:
// 1. run.follow_up / run.suggested_follow_up — string or {text|prompt|question}
// 2. run.cards[] with type "follow_up" or "suggested_follow_up"
// 3. trailing JSON {"follow_up":"..."} or {"follow_up":{"text":"..."}}
//    (stripped from the bubble, same as ask_user)
// 4. trailing prose 「你可以追问一句：…」 — the sentence stays in the bubble;
//    only the question after the colon becomes the placeholder.
// (1)–(3) are the structured hook. (4) covers the current free-text habit.
const FOLLOW_UP_CUE = '你可以追问一句';
const FOLLOW_UP_LIMIT = 200;
const FOLLOW_UP_CARD_TYPES = new Set(['follow_up', 'suggested_follow_up']);

function cleanFollowUpQuestion(raw) {
  let value = String(raw || '').replace(/\s+/g, ' ').trim();
  value = value.replace(/^(?:\*\*|__)+/, '').replace(/(?:\*\*|__)+$/, '').trim();
  value = value.replace(/^[「“"'『]+/, '').replace(/[」”"'』]+$/, '').trim();
  value = value.replace(/^(?:\*\*|__)+/, '').replace(/(?:\*\*|__)+$/, '').trim();
  if (!value || value.length > FOLLOW_UP_LIMIT) return '';
  if (!/[\p{L}\p{N}]/u.test(value)) return '';
  return value;
}

export function followUpText(payload) {
  if (typeof payload === 'string') return cleanFollowUpQuestion(payload);
  if (!payload || typeof payload !== 'object') return '';
  return cleanFollowUpQuestion(payload.text || payload.prompt || payload.question || '');
}

function questionFromCueLine(line) {
  const trimmed = String(line || '').trim();
  const idx = trimmed.lastIndexOf(FOLLOW_UP_CUE);
  if (idx < 0) return '';
  const before = trimmed.slice(0, idx).replace(/(?:\*\*|__)[ \t]*$/, '');
  if (before !== '' && !/[。！？!?][ \t]*$/.test(before)) return '';
  const after = trimmed.slice(idx + FOLLOW_UP_CUE.length).replace(/^(?:\*\*|__)/, '');
  const match = after.match(/^[ \t]*[:：][ \t]*(.+)$/);
  if (!match) return '';
  return cleanFollowUpQuestion(match[1]);
}

function lineIsCueOnly(line) {
  const trimmed = String(line || '').trim().replace(/^(?:\*\*|__)/, '').replace(/(?:\*\*|__)$/, '').trim();
  return /^你可以追问一句[ \t]*[:：][ \t]*$/.test(trimmed);
}

export function proseFollowUp(raw) {
  const text = String(raw || '').trim();
  if (!text) return '';
  const lines = text.split('\n');
  while (lines.length && !lines[lines.length - 1].trim()) lines.pop();
  if (!lines.length) return '';
  const onLast = questionFromCueLine(lines[lines.length - 1]);
  if (onLast) return onLast;
  if (lines.length >= 2 && lineIsCueOnly(lines[lines.length - 2])) {
    return cleanFollowUpQuestion(lines[lines.length - 1]);
  }
  return '';
}

function lastFollowUpObject(text) {
  const follow = lastMarkedObject(text, '"follow_up"');
  const suggested = lastMarkedObject(text, '"suggested_follow_up"');
  if (!follow) return suggested ? { found: suggested, key: 'suggested_follow_up' } : null;
  if (!suggested) return { found: follow, key: 'follow_up' };
  return follow.start >= suggested.start
    ? { found: follow, key: 'follow_up' }
    : { found: suggested, key: 'suggested_follow_up' };
}

export function splitFollowUp(raw) {
  const text = String(raw || '');
  const marked = lastFollowUpObject(text);
  if (!marked) return { text: text.trim(), followUp: proseFollowUp(text) };
  const stripped = stripJsonBlock(text, marked.found.start, marked.found.blob);
  const fromJson = followUpText(marked.found.parsed && marked.found.parsed[marked.key]);
  return { text: stripped, followUp: fromJson || proseFollowUp(stripped) };
}

export function followUpFromRun(run) {
  if (!run || typeof run !== 'object') return '';
  const explicit = run.follow_up != null && run.follow_up !== ''
    ? run.follow_up
    : run.suggested_follow_up;
  const direct = followUpText(explicit);
  if (direct) return direct;
  const cards = Array.isArray(run.cards) ? run.cards : [];
  for (let i = cards.length - 1; i >= 0; i -= 1) {
    const card = cards[i];
    if (!card || typeof card !== 'object') continue;
    if (!FOLLOW_UP_CARD_TYPES.has(String(card.type || ''))) continue;
    const question = followUpText(card.text || card.prompt || card.question || '');
    if (question) return question;
  }
  return '';
}

export function activeFollowUp(items) {
  const list = Array.isArray(items) ? items : [];
  for (let i = list.length - 1; i >= 0; i -= 1) {
    const item = list[i];
    if (!item) continue;
    // 到点唤醒没有用户气泡，但仍是新的一轮：不要把更早的追问芯片捞回来。
    // 这一轮自己的追问仍然有效。
    if (item.closesFollowUp) {
      if (item.role === 'bot') {
        const own = String(item.followUp || '').trim();
        if (own) return own;
      }
      return '';
    }
    if (item.role === 'status' || item.role === 'delivery') continue;
    if (item.role === 'user') return '';
    if (item.role !== 'bot') continue;
    const value = String(item.followUp || '').trim();
    if (value) return value;
  }
  return '';
}

function withFollowUp(item, followUp) {
  const value = String(followUp || '').trim();
  if (!value) return item;
  return { ...item, followUp: value };
}

export function splitStructured(raw, run = null) {
  const marked = splitLibraryPageMarker(raw);
  const askSplit = splitAskUser(marked.text);
  const fromRun = normalizeProposal(run?.proposal, run?.proposal_id, run?.proposal_status);
  const found = lastMarkedObject(askSplit.text, '"proposal"');
  const fromText = found ? normalizeProposal(found.parsed && found.parsed.proposal) : null;
  const proposal = fromRun || fromText;
  const afterProposal = fromText && found
    ? stripJsonBlock(askSplit.text, found.start, found.blob)
    : askSplit.text;
  const followSplit = splitFollowUp(afterProposal);
  const followUp = followUpFromRun(run) || followSplit.followUp;
  const approvalSplit = extractTaskApprovals(followSplit.text);
  const text = approvalSplit.text;
  const local = String(run?.execution || '').toLowerCase() === 'local';
  const fromCards = readerFromCards(run?.cards);
  const fromMarker = libraryReaderFromPage(marked.page);
  const library = (fromCards && isLibraryReader(fromCards) ? fromCards : null) || fromMarker;
  const legacy = library || local ? null : fromCards;
  const reportTitle = parseMessageAttachments(run?.user_message).text;
  const reader = library || legacy || (allowsPageCard(run) ? readerFromMarkdown(text, reportTitle) : null);
  return {
    text: reader && !isLibraryReader(reader) ? '' : text,
    ask: askSplit.ask,
    proposal,
    reader,
    followUp,
    taskApprovals: mergeTaskApprovals(run?.task_approvals, approvalSplit.cards),
  };
}

export function formatScheduleLabel(proposal = {}) {
  const type = String(proposal.schedule_type || '').trim();
  const value = String(proposal.schedule_value || '').trim();
  const tz = proposal.timezone || 'Asia/Shanghai';
  if (!type || !value) return '';
  if (type === 'interval') return translate('chat.scheduleInterval', { value, tz });
  if (type === 'daily' || (type === 'cron' && /^\d{1,2}:\d{2}$/.test(value))) {
    return translate('chat.scheduleDaily', { value, tz });
  }
  return translate('chat.scheduleRaw', { type, value, tz });
}

export function proposalReply(text) {
  const value = String(text || '').trim();
  if (CONFIRM_REPLIES.has(value)) return 'confirm';
  if (CANCEL_REPLIES.has(value)) return 'cancel';
  return '';
}

export function proposalCreatePayload(proposal, botId) {
  const body = {
    name: proposal.name,
    description: proposal.description || '',
    task_type: proposal.task_type,
    schedule_type: proposal.schedule_type,
    schedule_value: proposal.schedule_value,
    symbols: Array.isArray(proposal.symbols) ? proposal.symbols : [],
    timezone: proposal.timezone || 'Asia/Shanghai',
    enabled: false,
    status: 'pending_approval',
    proposal: {
      name: proposal.name,
      task_type: proposal.task_type,
      schedule_type: proposal.schedule_type,
      schedule_value: proposal.schedule_value,
      description: proposal.description || '',
      symbols: Array.isArray(proposal.symbols) ? proposal.symbols : [],
      timezone: proposal.timezone || 'Asia/Shanghai',
    },
  };
  const parsed = Number(botId);
  if (Number.isInteger(parsed) && parsed > 0) body.bot_id = parsed;
  return body;
}

const TASK_KIND_TITLE = {
  price_alert: '到价提醒',
  schedule: '定时任务',
  migrate: '迁移盯盘',
};

const TASK_APPROVAL_STATUSES = new Set([
  'pending',
  'approved',
  'consumed',
  'rejected',
  'cancelled',
  'confirmed',
  'expired',
  'submitting',
]);

const LEGACY_PRICE_ALERT = /秒检查|冷却\s*\d+|当前\s*bot|不调用模型|到价工作流|监控工作流|不是定时提示词|未命中不写提醒/;

function cadencePhrase(seconds, cool) {
  const span = Math.max(Number(seconds) || 0, 0);
  if (cool) {
    if (span >= 3600 && span % 3600 === 0) return `触发后 ${span / 3600} 小时内不再响`;
    if (span >= 60 && span % 60 === 0) return `触发后 ${span / 60} 分钟内不再响`;
    return `触发后 ${span} 秒内不再响`;
  }
  if (span >= 3600 && span % 3600 === 0) return `约每 ${span / 3600} 小时`;
  if (span >= 60 && span % 60 === 0) return `约每 ${span / 60} 分钟`;
  return `约每 ${span} 秒`;
}

function alertPublicName(label, symbol) {
  const raw = String(label || '').trim();
  const matched = String(symbol || '').match(/^(\d{5,6})\.(?:SH|SZ|HK)$/i);
  const bare = matched ? matched[1] : String(symbol || '');
  if (!raw) return bare;
  const folded = raw.toUpperCase().replace(/\s+/g, '');
  const aliases = new Set([String(symbol || '').toUpperCase().replace(/\s+/g, ''), bare.toUpperCase()]);
  if (matched) {
    aliases.add(`${bare.toUpperCase()}.SH`);
    aliases.add(`${bare.toUpperCase()}.SZ`);
    aliases.add(`${bare.toUpperCase()}.HK`);
  }
  return aliases.has(folded) ? bare : raw;
}

function legacyAlertCondition(text) {
  const band = text.match(/([\u4e00-\u9fffA-Za-z0-9.]+)\s*[（(]\s*([A-Za-z0-9.]+)\s*[）)]\s*(现价|涨跌幅|金银比)?离开\s*([0-9.]+)\s*[–-]\s*([0-9.]+)\s*([^（。]*)/);
  if (band) {
    const name = alertPublicName(band[1], band[2]);
    const subject = band[3] || '现价';
    const unit = String(band[6] || '').trim();
    const withUnit = (number) => (unit ? `${number} ${unit}` : number);
    const left = subject === '现价' ? '跌破' : '低于';
    const right = subject === '现价' ? '涨过' : '高于';
    return `${name} ${subject}${left} ${withUnit(band[4])}或${right} ${withUnit(band[5])}`;
  }
  const one = text.match(/([\u4e00-\u9fffA-Za-z0-9.]+)\s*[（(]\s*([A-Za-z0-9.]+)\s*[）)]\s*(现价|涨跌幅|金银比)(低于|高于|不高于|不低于|等于|不等于)\s*([^。]+)/);
  if (!one) return '';
  const name = alertPublicName(one[1], one[2]);
  const subject = one[3];
  const verbs = { 低于: '跌破', 高于: '涨过', 不高于: '跌到', 不低于: '涨到', 等于: '到', 不等于: '不再是' };
  const verb = subject === '现价' ? (verbs[one[4]] || one[4]) : one[4];
  return `${name} ${subject}${verb} ${one[5].trim()}`;
}

/** Old stored cards still say seconds and bot ids. Show the same sentence as a new alert. */
export function humanPriceAlertSummary(summary, kind = '') {
  const text = String(summary || '').trim();
  if (!text || !LEGACY_PRICE_ALERT.test(text)) return text;
  if (kind && kind !== 'price_alert') return text;
  const cond = legacyAlertCondition(text);
  const interval = text.match(/每\s*(\d+)\s*秒/);
  const cooldown = text.match(/冷却\s*(\d+)\s*秒/);
  if (!cond || !interval || !cooldown) return text;
  const when = text.includes('全天') ? '全天' : '只在交易时段';
  return `${cond}时提醒你，${when}、${cadencePhrase(interval[1])}看一次，${cadencePhrase(cooldown[1], true)}。`;
}

export function normalizeTaskApproval(raw, { requireFlag = false } = {}) {
  if (!raw || typeof raw !== 'object') return null;
  const id = Number(raw.approval_id ?? raw.id);
  if (!Number.isInteger(id) || id <= 0) return null;
  const typed = String(raw.type || '') === 'task_approval';
  const flagged = raw.approval_required === true || String(raw.code || '') === 'approval_required';
  const status = String(raw.status || 'pending').toLowerCase();
  if (requireFlag && !typed && !flagged) return null;
  if (!typed && !flagged && !TASK_APPROVAL_STATUSES.has(status)) return null;
  const kind = String(raw.kind || '');
  const summary = humanPriceAlertSummary(String(raw.summary || raw.message || raw.card_text || '').trim(), kind);
  const reuse = raw.reuse_task_id == null || raw.reuse_task_id === ''
    ? null
    : Number(raw.reuse_task_id);
  const taskId = raw.task_id == null || raw.task_id === '' ? null : Number(raw.task_id);
  return {
    type: 'task_approval',
    approval_id: id,
    kind,
    status,
    title: String(raw.title || TASK_KIND_TITLE[kind] || '任务确认'),
    summary,
    message: summary,
    reuse_task_id: Number.isInteger(reuse) && reuse > 0 ? reuse : null,
    task_id: Number.isInteger(taskId) && taskId > 0 ? taskId : null,
    choice: String(raw.choice || ''),
    created: raw.created === true,
  };
}

export function extractTaskApprovals(raw) {
  let text = String(raw || '');
  const cards = [];
  for (let n = 0; n < 8; n += 1) {
    const marked = lastMarkedObject(text, '"approval_required"')
      || lastMarkedObject(text, '"task_approval"');
    if (!marked) break;
    const card = normalizeTaskApproval(marked.parsed, { requireFlag: true });
    if (card) {
      cards.unshift(card);
      text = stripJsonBlock(text, marked.start, marked.blob);
      continue;
    }
    const primary = '"approval_required"';
    const alternate = '"task_approval"';
    const markerAt = text.indexOf(primary, marked.start);
    const altAt = text.indexOf(alternate, marked.start);
    const usePrimary = markerAt >= 0 && (altAt < 0 || markerAt <= altAt);
    const at = usePrimary ? markerAt : altAt;
    const marker = usePrimary ? primary : alternate;
    if (at < 0 || at >= marked.start + marked.blob.length) break;
    text = `${text.slice(0, at)}"skipped_marker"${text.slice(at + marker.length)}`;
  }
  return { text: text.trim(), cards };
}

export function mergeTaskApprovals(fromRun, fromText) {
  const out = [];
  const seen = new Set();
  [fromRun, fromText].forEach((list, index) => {
    (Array.isArray(list) ? list : []).forEach((raw) => {
      const card = normalizeTaskApproval(raw, { requireFlag: index > 0 });
      if (!card || seen.has(card.approval_id)) return;
      seen.add(card.approval_id);
      out.push(card);
    });
  });
  return out;
}

export function dedupeTaskApprovals(items) {
  const list = Array.isArray(items) ? items : [];
  const seen = new Set();
  const next = [];
  for (let i = list.length - 1; i >= 0; i -= 1) {
    const item = list[i];
    if (!Array.isArray(item?.taskApprovals)) {
      next.push(item);
      continue;
    }
    const kept = [];
    for (let j = item.taskApprovals.length - 1; j >= 0; j -= 1) {
      const card = item.taskApprovals[j];
      const id = Number(card?.approval_id);
      if (!Number.isInteger(id) || seen.has(id)) continue;
      seen.add(id);
      kept.push(card);
    }
    kept.reverse();
    if (
      item.role === 'bot'
      && !kept.length
      && !item.text
      && !item.ask
      && !item.proposal
      && !item.reader
    ) {
      continue;
    }
    next.push({ ...item, taskApprovals: kept });
  }
  next.reverse();
  return next;
}

export function taskApprovalOpen(card) {
  if (card?.created === true) return false;
  return String(card?.status || '').toLowerCase() === 'pending';
}

export function taskApprovalChoice(card) {
  const explicit = String(card?.choice || '').trim();
  if (explicit) return explicit;
  const status = String(card?.status || '').toLowerCase();
  if (status === 'rejected' || status === 'cancelled') return '取消';
  if (!status || status === 'pending' || status === 'submitting') return '';
  return '确认';
}

export function taskApprovalHint(card) {
  const status = String(card?.status || '').toLowerCase();
  if (status === 'submitting') return '正在提交';
  if (status === 'rejected' || status === 'cancelled') return '已取消，任务没有创建';
  if (status === 'expired') return '这条确认已失效';
  if (status === 'consumed' || status === 'approved' || status === 'confirmed') {
    return '已确认，任务已创建';
  }
  return '';
}

export function withTaskApprovalState(items, state) {
  if (!state || !Object.keys(state).length || !Array.isArray(items)) return items;
  return items.map((item) => {
    if (!Array.isArray(item?.taskApprovals) || !item.taskApprovals.length) return item;
    let changed = false;
    const taskApprovals = item.taskApprovals.map((card) => {
      const saved = state[card.approval_id] ?? state[String(card.approval_id)];
      if (!saved) return card;
      changed = true;
      return {
        ...card,
        status: saved.status || card.status,
        choice: saved.choice || card.choice || '',
      };
    });
    return changed ? { ...item, taskApprovals } : item;
  });
}

export function openConfirmTarget(items) {
  const list = Array.isArray(items) ? items : [];
  for (let i = list.length - 1; i >= 0; i -= 1) {
    const item = list[i];
    if (item?.role !== 'bot') continue;
    const cards = Array.isArray(item.taskApprovals) ? item.taskApprovals : [];
    for (let j = cards.length - 1; j >= 0; j -= 1) {
      if (taskApprovalOpen(cards[j])) return { kind: 'task', card: cards[j] };
    }
    if (item.proposal && !item.proposalAnswered) return { kind: 'proposal', item };
  }
  return null;
}

function proposalResolved(status) {
  const value = String(status || '').toLowerCase();
  if (!value || value === 'pending_approval') return '';
  if (value === 'rejected' || value === 'ignored') return 'cancel';
  return 'confirm';
}

/** 麦复AI专家头像，与服务端 DEFAULT_AGENT_ICON_URL 同一张脸。 */
export const EXPERT_AGENT_ICON = 'https://myfund.work/favicon.svg';

export function resolveAgentIcon(agent) {
  const icon = String(agent?.icon || '').trim();
  if (icon) return icon;
  if (String(agent?.kind || '').trim() === 'myfund_expert') return EXPERT_AGENT_ICON;
  return '';
}

function agentFace(agent, name) {
  const bot = agent?.bot;
  if (!bot || typeof bot !== 'object') return null;
  const icon = parseIcon(bot.icon);
  return {
    id: bot.id ?? null,
    name: String(bot.name || name || '').trim() || name,
    icon,
  };
}

export function normalizeDelivery(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const direction = String(raw.direction || '');
  if (direction !== 'to' && direction !== 'from') return null;
  const agent = raw.agent && typeof raw.agent === 'object' ? raw.agent : {};
  const name = String(agent.name || '').trim();
  if (!name) return null;
  const status = String(raw.status || '').trim();
  return {
    direction,
    call_id: String(raw.call_id || ''),
    selected: Boolean(raw.selected),
    status,
    agent: {
      id: agent.id ?? null,
      kind: String(agent.kind || '').trim(),
      name,
      icon: resolveAgentIcon(agent),
      open_url: String(agent.open_url || '').trim(),
      bot: agentFace(agent, name),
    },
  };
}

export function deliveriesForRun(run) {
  const listed = Array.isArray(run?.deliveries) ? run.deliveries : null;
  const source = listed || (run?.delivery ? [run.delivery] : []);
  const hops = source.map(normalizeDelivery).filter(Boolean);
  const peer = run?.peer;
  if (peer && String(peer.role || '') === 'inbound') {
    const inbound = normalizeDelivery({
      direction: 'from',
      call_id: peer.call_id,
      status: 'received',
      selected: false,
      agent: peer.agent,
    });
    const duplicate = inbound && hops.some((item) => (
      item.direction === inbound.direction && item.call_id === inbound.call_id
    ));
    if (inbound && !duplicate) hops.unshift(inbound);
  }
  return hops;
}

export function deliveryVerb(direction, status) {
  if (String(status || '') === 'failed') return '投递未完成';
  return String(direction || '') === 'to' ? '已发消息给' : '消息来自';
}

function isWorkbenchHost(hostname) {
  const host = String(hostname || '').toLowerCase();
  return host === 'myfund.work' || host === 'www.myfund.work';
}

// 目录 open_url 仍是工作台 / peer 页 fallback。pill 点击不走这里，改开站内对话流。
export function deliveryOpenUrl(delivery) {
  const agent = delivery && delivery.agent && typeof delivery.agent === 'object'
    ? delivery.agent
    : {};
  const raw = String(agent.open_url || '').trim();
  if (!raw) return '';
  const kind = String(agent.kind || '').trim();
  const callId = String(delivery?.call_id || '').trim();
  try {
    const url = new URL(raw);
    const appendCall = kind !== 'peer_bot' && isWorkbenchHost(url.hostname);
    if (appendCall && callId && !url.searchParams.get('expert_call_id')) {
      url.searchParams.set('expert_call_id', callId);
    }
    return url.toString();
  } catch {
    return raw;
  }
}

function deliveryItem(delivery) {
  return { role: 'delivery', delivery };
}

function peerTipKey(delivery) {
  // 一对 bot 共用一枚提示。专家投递不进这个键。
  const agent = delivery?.agent;
  if (!agent || String(agent.kind || '') !== 'peer_bot') return '';
  const bot = agent.bot && typeof agent.bot === 'object' ? agent.bot : null;
  if (bot && bot.id != null && String(bot.id) !== '') return `bot:${bot.id}`;
  if (agent.id != null && String(agent.id) !== '') return `agent:${agent.id}`;
  const name = String(agent.name || '').trim();
  return name ? `name:${name}` : '';
}

function collapsePeerTips(items) {
  // 时间线按时间升序。同一对 bot 只留最近一跳：
  // 还在投是「已发消息给」，对方回了是「消息来自」，失败是「投递未完成」。
  // 点开仍用这一跳的 call_id，进原来的 PeerThread。
  const latest = new Map();
  items.forEach((item, index) => {
    if (item?.role !== 'delivery') return;
    const key = peerTipKey(item.delivery);
    if (!key) return;
    latest.set(key, index);
  });
  if (!latest.size) return items;
  const keep = new Set(latest.values());
  return items.filter((item, index) => {
    if (item?.role !== 'delivery') return true;
    const key = peerTipKey(item.delivery);
    if (!key) return true;
    return keep.has(index);
  });
}

function withDeliveries(items, run) {
  const hops = deliveriesForRun(run);
  if (!hops.length) return items;
  const origin = String(run?.origin || '').trim().toLowerCase();
  const leadFrom = origin === 'peer' || origin === 'peer_reply';
  const toItems = hops.filter((item) => item.direction === 'to').map(deliveryItem);
  const fromItems = hops.filter((item) => item.direction === 'from').map(deliveryItem);
  const next = items.slice();
  const insertAt = next[0]?.role === 'user' ? 1 : 0;
  if (leadFrom) {
    next.splice(insertAt, 0, ...fromItems, ...toItems);
    return next;
  }
  // 只有 from、没有 to 时，沿用原来的位置（用户句后面）。
  // 两跳都在时，to 留在发送处，from 追加到本轮末尾，不改写已发提示。
  if (!toItems.length) {
    next.splice(insertAt, 0, ...fromItems);
    return next;
  }
  next.splice(insertAt, 0, ...toItems);
  next.push(...fromItems);
  return next;
}

function progressNotes(run) {
  const raw = Array.isArray(run?.progress_notes) ? run.progress_notes : [];
  return raw
    .filter((item) => item && typeof item === 'object' && String(item.text || '').trim())
    .map((item) => ({
      phase: String(item.phase || ''),
      kind: String(item.kind || ''),
      text: String(item.text).trim(),
    }));
}

function progressBubble(note) {
  const split = splitFollowUp(note.text);
  return withFollowUp({
    role: 'bot',
    text: split.text,
    ask: null,
    proposal: null,
    reader: null,
  }, split.followUp);
}

const WAKE_ORIGINS = new Set(['schedule', 'wake']);

export const INSUFFICIENT_POINTS_FAILURE = 'insufficient_points';

export function runFailureCode(run) {
  const code = String(run?.failure_code || '').trim().toLowerCase();
  if (code === INSUFFICIENT_POINTS_FAILURE) return INSUFFICIENT_POINTS_FAILURE;
  if (String(run?.status || '').trim().toLowerCase() === INSUFFICIENT_POINTS_FAILURE) {
    return INSUFFICIENT_POINTS_FAILURE;
  }
  const err = String(run?.error || '').trim();
  if (err.toLowerCase().startsWith(`${INSUFFICIENT_POINTS_FAILURE}:`)) {
    return INSUFFICIENT_POINTS_FAILURE;
  }
  return '';
}

function failedReplyItem(run) {
  if (runFailureCode(run) === INSUFFICIENT_POINTS_FAILURE) {
    return {
      role: 'insufficient_points',
      text: translate('chat.insufficientPointsTitle'),
      hint: translate('chat.insufficientPointsHint'),
      ask: null,
      proposal: null,
      reader: null,
    };
  }
  return {
    role: 'bot',
    text: translate('chat.incomplete'),
    ask: null,
    proposal: null,
    reader: null,
  };
}

function isScheduleWake(run) {
  return WAKE_ORIGINS.has(String(run?.origin || '').trim().toLowerCase());
}

function finishItems(items, run, wake) {
  if (wake && items[0]) items[0] = { ...items[0], closesFollowUp: true };
  return withDeliveries(items, run);
}

function hidesUserBubble(run) {
  const origin = String(run?.origin || '').trim().toLowerCase();
  // 定时/唤醒是任务说明。peer 是别的 bot 投进来的正文，不是这个对话里用户打的那一句。
  return isScheduleWake(run) || origin === 'peer' || origin === 'peer_reply';
}

function userItemForRun(run) {
  if (hidesUserBubble(run)) return null;
  const parsed = parseMessageAttachments(run?.user_message);
  if (!parsed.text && !parsed.images.length && !parsed.files.length) return null;
  const user = { role: 'user', text: parsed.text };
  if (parsed.images.length) user.images = parsed.images;
  if (parsed.files.length) user.files = parsed.files;
  return user;
}

export function itemsForRun(run) {
  const wake = isScheduleWake(run);
  const user = userItemForRun(run);
  const status = String(run?.status || '');
  const notes = progressNotes(run);
  const dispatch = notes.find((item) => item.phase === 'dispatch');
  const complete = notes.find((item) => item.phase === 'complete');
  // kind=readout 复用 complete 槽：成功后放在研报卡后面，当普通 bot 气泡。
  const isReadout = complete?.kind === 'readout';
  const readout = isReadout && status === 'succeeded' ? complete : null;
  const items = [];
  if (user) items.push(user);
  if (dispatch) items.push(progressBubble(dispatch));
  // 用户点了停止：撤掉思考行。半截正文留在气泡里，不再转圈。
  if (status === 'client_stopped') {
    const pendingCards = mergeTaskApprovals(run?.task_approvals, []);
    if (pendingCards.length) {
      items.push({
        role: 'bot',
        text: '',
        ask: null,
        proposal: null,
        reader: null,
        taskApprovals: pendingCards,
      });
    }
    const partial = String(run?.answer || '').trim();
    if (partial) {
      items.push({
        role: 'bot',
        text: partial,
        ask: null,
        proposal: null,
        reader: null,
      });
    }
    return finishItems(items, run, wake);
  }
  if (status === 'running' || status === 'queued' || status === 'client_stalled') {
    const pendingCards = mergeTaskApprovals(run?.task_approvals, []);
    if (pendingCards.length) {
      items.push({
        role: 'bot',
        text: '',
        ask: null,
        proposal: null,
        reader: null,
        taskApprovals: pendingCards,
      });
    }
    // client_stalled 只存在于展示副本：弱网收口后撤掉思考行，改成可重试的那一句。
    if (status === 'client_stalled') {
      items.push({ role: 'retry', text: String(run?.error || '网络不稳定，点重试') });
    } else {
      items.push({ role: 'status', text: '正在思考' });
    }
    return finishItems(items, run, wake);
  }
  if (complete && !isReadout) items.push(progressBubble(complete));
  const answer = String(run?.answer || '').trim();
  const split = splitStructured(answer, run);
  const microApps = microAppCardsFromRun(run);
  if (answer || (Array.isArray(run?.cards) && run.cards.length) || split.taskApprovals.length || microApps.length) {
    const shareSessionId = shareSessionIdForRun(run);
    const botItem = {
      role: 'bot',
      text: split.text,
      ask: split.ask,
      proposal: split.proposal,
      reader: split.reader,
    };
    if (status === 'failed' && answer) botItem.status = 'failed';
    if (split.taskApprovals.length) botItem.taskApprovals = split.taskApprovals;
    if (microApps.length) botItem.microApps = microApps;
    if (shareSessionId) {
      botItem.shareSessionId = shareSessionId;
      botItem.shareMessages = shareMessagesFromRun(run);
    }
    items.push(withFollowUp(botItem, split.followUp));
    if (readout) items.push(progressBubble(readout));
    if (status === 'failed' && !answer) {
      items.push(failedReplyItem(run));
    }
    return finishItems(items, run, wake);
  }
  if (readout) items.push(progressBubble(readout));
  if (status === 'failed') {
    items.push(failedReplyItem(run));
  }
  return finishItems(items, run, wake);
}

function markBlock(item, laterUser, laterUserText) {
  const next = { ...item };
  if (item.ask) {
    next.askAnswered = laterUser;
    next.askChoice = laterUser ? laterUserText : '';
  }
  if (item.proposal) {
    const fromStatus = proposalResolved(item.proposal.status);
    const fromReply = laterUser ? proposalReply(laterUserText) : '';
    const resolved = fromStatus || fromReply;
    next.proposalAnswered = Boolean(resolved);
    next.proposalChoice = resolved === 'cancel' ? '取消' : resolved === 'confirm' ? '确认' : '';
  }
  return next;
}

/** 乐观用户气泡能否撤下：历史最后一条用户句已经是这句（含附件个数）。 */
export function runsEchoPending(runs, pending = {}) {
  const text = pending?.text ?? '';
  const images = Array.isArray(pending?.images) ? pending.images : [];
  const files = Array.isArray(pending?.files) ? pending.files : [];
  if (!String(text || '').length && images.length === 0 && files.length === 0) return false;
  const items = threadItems(runs);
  const lastUser = [...items].reverse().find((item) => item.role === 'user');
  if (!lastUser) return false;
  return lastUser.text === text
    && (lastUser.images || []).length >= images.length
    && (lastUser.files || []).length >= files.length;
}

export function threadItems(runs, { withRunId = false } = {}) {
  const items = (Array.isArray(runs) ? runs : []).flatMap((run) => {
    const rows = itemsForRun(run);
    return withRunId ? rows.map((item) => ({ ...item, runId: Number(run.id) })) : rows;
  });
  let laterUser = false;
  let laterUserText = '';
  for (let i = items.length - 1; i >= 0; i -= 1) {
    const item = items[i];
    if (item.role === 'user') {
      laterUser = true;
      laterUserText = item.text;
    } else if (item.role === 'bot' && (item.ask || item.proposal)) {
      items[i] = markBlock(item, laterUser, laterUserText);
    }
  }
  return dedupeTaskApprovals(collapsePeerTips(items));
}

export function applyPendingChoice(items, pendingText) {
  const choice = String(pendingText || '').trim();
  if (!choice || !Array.isArray(items)) return items;
  const reply = proposalReply(choice);
  const next = items.slice();
  for (let i = next.length - 1; i >= 0; i -= 1) {
    const item = next[i];
    if (item.role !== 'bot') continue;
    if (item.proposal && !item.proposalAnswered && (reply || !item.ask)) {
      next[i] = {
        ...item,
        proposalAnswered: true,
        proposalChoice: reply === 'cancel' ? '取消' : '确认',
      };
      if (!item.ask) break;
    }
    if (item.ask && !item.askAnswered) {
      next[i] = { ...next[i], askAnswered: true, askChoice: choice };
      break;
    }
    if (item.proposal && !item.proposalAnswered) break;
  }
  return next;
}

export function lastOpenProposal(items) {
  const list = Array.isArray(items) ? items : [];
  for (let i = list.length - 1; i >= 0; i -= 1) {
    const item = list[i];
    if (item?.role === 'bot' && item.proposal && !item.proposalAnswered) return item;
  }
  return null;
}
