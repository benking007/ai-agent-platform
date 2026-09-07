import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { extractAskUser, isAskUserAnswered } from '../lib/askUser.js';
import { extractTodoItems, resolveTodoStepStates } from '../lib/todoPlan.js';
import { formatTraceClock, totalDurationMs } from '../lib/traceTiming.js';
import { Link } from 'react-router-dom';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import {
  artifactsApi,
  automationsApi,
  chatApi,
  factorsApi,
  readCachedUser,
} from '../api/client.js';
import {
  classifyEvents,
  extractChildCompleteCards,
  formatCollapsedHead,
  formatTraceLine,
} from '../traceEvents.js';
import ChildResultCards from './ChildResultCards.jsx';
import FactorPickerModal from './FactorPickerModal.jsx';
import SubagentStatusCards from './SubagentStatusCards.jsx';
import CommandBar from './CommandBar.jsx';
import { friendlyArtifactErrorKey } from '../lib/artifactsLayout.js';
import { formatUserTime, resolveUserTimezone } from '../lib/time.js';
import { translate, useTranslation } from '../lib/i18n.js';
import {
  CURRENT_TURN_STICKY_TOP_PX,
  MESSAGE_AUTO_SCROLL_THRESHOLD_PX,
  USER_MESSAGE_COLLAPSE_LINE_THRESHOLD,
  USER_MESSAGE_SUMMARY_LINES,
  getCurrentUserMessageIndex,
  isMessageListNearBottom,
  isUserMessageOverflowing,
} from '../lib/chatStreamLayout.js';
import { mergeSpecialistEvents, toolStepState } from '../lib/subagentLive.js';
import {
  applySubagentHint,
  getSubagentHintFragment,
  matchSubagentHints,
  moveSubagentHintSelection,
} from '../lib/chatAnswerStream.js';
import {
  FACTOR_PRESENTATION,
  FALLBACK_FACTORS,
  composerSegmentsToText,
  factorDisplayName,
  getFactorHintFragment,
  insertFactorSegment,
  matchFactorHints,
  normalizeFactorCatalog,
  textToComposerSegments,
  updateTrailingTextSegment,
} from '../lib/factorComposer.js';
import '../styles/analysis-artifact.css';

const PROPOSAL_STATUS_LABEL = {
  pending_approval: 'chat.statusPending',
  active: 'chat.statusActive',
  rejected: 'chat.statusRejected',
  paused: 'automations.paused',
  draft: 'common.unknown',
  completed: 'automations.created',
  building: 'chat.statusBuilding',
  failed: 'automations.failed',
};

const SCHEDULER_LIVE = false;
const SUBAGENT_COMMAND_MENU_ID = 'chat-subagent-command-menu';
const FACTOR_COMMAND_MENU_ID = 'chat-factor-command-menu';
const FALLBACK_FACTOR_CATALOG = normalizeFactorCatalog({ items: FALLBACK_FACTORS });
let factorCatalogPromise;

function loadFactorCatalog() {
  if (!factorCatalogPromise) {
    factorCatalogPromise = factorsApi.list()
      .then(normalizeFactorCatalog)
      .catch((error) => {
        factorCatalogPromise = null;
        throw error;
      });
  }
  return factorCatalogPromise;
}

function factorMenuDescription(factor, t) {
  const key = FACTOR_PRESENTATION[factor.factor_key]?.summaryKey;
  return (key ? t(key) : '') || factor.description || t('chat.factorDescriptionFallback');
}

function extractJsonObject(text, start) {
  if (start < 0 || start >= text.length || text[start] !== '{') return '';
  let depth = 0;
  let inStr = false;
  let escape = false;
  for (let i = start; i < text.length; i += 1) {
    const ch = text[i];
    if (inStr) {
      if (escape) escape = false;
      else if (ch === '\\') escape = true;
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

function stripMarkedJson(text, marker) {
  const raw = String(text || '');
  const idx = raw.lastIndexOf(marker);
  if (idx < 0) return raw;
  const blob = extractJsonObject(raw, idx);
  if (!blob) {
    return raw.slice(0, idx).replace(/```(?:json)?\s*$/i, '').trim();
  }
  return `${raw.slice(0, idx)}${raw.slice(idx + blob.length)}`
    .replace(/```(?:json)?\s*$/i, '')
    .trim();
}

const IMAGE_MARK_RE = /\[图片附件[:：]\s*([^\]]+)\]/g;
const FILE_MARK_RE = /\[文件附件[:：]\s*([^\]]+)\]/g;
const UUID_FILE_RE = /([0-9a-f]{32})\.[a-z0-9]+$/i;

export function parseAttachmentMarkers(content) {
  const raw = String(content || '');
  const images = [];
  const files = [];
  let match;
  IMAGE_MARK_RE.lastIndex = 0;
  while ((match = IMAGE_MARK_RE.exec(raw))) {
    const path = match[1].trim();
    const base = path.split('/').pop() || path;
    const idMatch = base.match(UUID_FILE_RE);
    images.push({ path, name: base, id: idMatch ? idMatch[1] : '' });
  }
  FILE_MARK_RE.lastIndex = 0;
  while ((match = FILE_MARK_RE.exec(raw))) {
    const blob = match[1].trim();
    const nameMatch = blob.match(/名称:(.+)$/);
    const path = blob.replace(/\s*名称:.+$/, '').trim();
    const base = (nameMatch && nameMatch[1]) || path.split('/').pop() || path;
    const idMatch = (path.split('/').pop() || '').match(UUID_FILE_RE);
    files.push({ path, name: base, id: idMatch ? idMatch[1] : '' });
  }
  const text = raw.replace(/\[(?:图片|文件)附件[:：][^\]]*\]/g, '').trim();
  return { text, images, files };
}

function AuthThumb({ fileId, alt, className }) {
  const { t } = useTranslation();
  const [src, setSrc] = useState('');
  useEffect(() => {
    if (!fileId) return undefined;
    let url = '';
    let cancelled = false;
    chatApi.fileBlob(fileId).then((blob) => {
      if (cancelled) return;
      url = URL.createObjectURL(blob);
      setSrc(url);
    }).catch(() => {});
    return () => {
      cancelled = true;
      if (url) URL.revokeObjectURL(url);
    };
  }, [fileId]);
  if (!src) return <span className="msg-attach-fallback">{alt || t('chat.image')}</span>;
  return <img className={className || 'msg-attach-thumb'} src={src} alt={alt || ''} />;
}

function resolveUserMessageParts(message) {
  const parsed = parseAttachmentMarkers(message?.content);
  const live = Array.isArray(message?.attachments) ? message.attachments : [];
  const liveImages = live.filter((attachment) => attachment.kind === 'image');
  const liveFiles = live.filter((attachment) => attachment.kind !== 'image');
  return {
    images: liveImages.length
      ? liveImages
      : parsed.images.map((image) => ({ ...image, previewUrl: '' })),
    files: liveFiles.length ? liveFiles : parsed.files,
    text: live.length
      ? String(message?.content || '').replace(/\[(?:图片|文件)附件[:：][^\]]*\]/g, '').trim()
      : parsed.text,
  };
}

function UserMessageContent({ message, collapsed, measureRef }) {
  const { t } = useTranslation();
  const { images, files, text } = resolveUserMessageParts(message);
  return (
    <div className="msg-user-card-content">
      {images.length > 0 && (
        <div className="msg-attach-row">
          {images.map((img, idx) => (
            img.previewUrl
              ? <img key={img.id || img.previewUrl || idx} className="msg-attach-thumb" src={img.previewUrl} alt={img.name || t('chat.image')} />
              : <AuthThumb key={img.id || idx} fileId={img.id} alt={img.name || t('chat.image')} />
          ))}
        </div>
      )}
      {files.length > 0 && (
        <div className="msg-attach-files">
          {files.map((f, idx) => (
            <span key={f.id || f.name || idx} className="msg-attach-file">📁 {f.name || t('chat.file')}</span>
          ))}
        </div>
      )}
      {text ? (
        <div className="msg-user-text-wrap">
          <div className={`msg-user-text${collapsed ? ' is-summary' : ''}`}>{text}</div>
          <div ref={measureRef} className="msg-user-text-measure" aria-hidden="true">{text}</div>
        </div>
      ) : null}
    </div>
  );
}

function UserMessageChevron() {
  return (
    <svg
      className="msg-user-fold-chevron"
      viewBox="0 0 16 16"
      fill="none"
      aria-hidden="true"
    >
      <path
        d="M5.75 3.5 10.25 8l-4.5 4.5"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

function UserMessageCard({
  message,
  index,
  isCurrent,
  isPinned,
  expanded,
  onExpandedChange,
  registerCard,
}) {
  const { t } = useTranslation();
  const measureRef = useRef(null);
  const cardRef = useRef(null);
  const [foldable, setFoldable] = useState(false);
  const text = resolveUserMessageParts(message).text;
  const collapsed = foldable && !expanded;

  const setCardRef = useCallback((node) => {
    cardRef.current = node;
    registerCard(index, node);
  }, [index, registerCard]);

  useLayoutEffect(() => {
    const measureNode = measureRef.current;
    if (!measureNode || !text) {
      setFoldable(false);
      return undefined;
    }

    const measure = () => {
      const lineHeight = Number.parseFloat(window.getComputedStyle(measureNode).lineHeight);
      setFoldable(isUserMessageOverflowing(
        measureNode.scrollHeight,
        lineHeight,
        USER_MESSAGE_COLLAPSE_LINE_THRESHOLD,
      ));
    };

    measure();
    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', measure);
      return () => window.removeEventListener('resize', measure);
    }
    const observer = new ResizeObserver(measure);
    observer.observe(measureNode);
    return () => observer.disconnect();
  }, [text]);

  useEffect(() => {
    if (expanded && !foldable) onExpandedChange(false);
  }, [expanded, foldable, onExpandedChange]);

  const toggle = () => onExpandedChange(!expanded);
  const handleClick = (event) => {
    if (!foldable || event.target.closest?.('a, button, input, textarea, select, [role="button"]')) return;
    const selection = window.getSelection?.();
    if (selection && !selection.isCollapsed && cardRef.current?.contains(selection.anchorNode)) return;
    toggle();
  };
  const actionLabel = expanded ? t('chat.collapseMessage') : t('chat.expandMessage');

  return (
    <article
      ref={setCardRef}
      className={`msg msg-user${isCurrent ? ' is-current' : ''}${isPinned ? ' is-pinned' : ''}`}
      style={{
        '--current-turn-sticky-top': `${CURRENT_TURN_STICKY_TOP_PX}px`,
        '--user-message-summary-lines': USER_MESSAGE_SUMMARY_LINES,
      }}
      data-message-index={index}
    >
      <div
        className={`msg-user-card${foldable ? ' is-foldable' : ''}${expanded ? ' is-expanded' : ''}${collapsed ? ' is-collapsed' : ''}`}
        onClick={handleClick}
        data-testid="user-message-card"
      >
        <UserMessageContent message={message} collapsed={collapsed} measureRef={measureRef} />
        {foldable && (
          <button
            type="button"
            className="msg-user-fold"
            aria-expanded={expanded}
            title={actionLabel}
            onClick={toggle}
          >
            <UserMessageChevron />
            <span>{actionLabel}</span>
          </button>
        )}
      </div>
    </article>
  );
}

function artifactFromEvents(events) {
  for (const event of [...(events || [])].reverse()) {
    if (event?.kind === 'artifact' && event.md_rel && event.html_rel) {
      return {
        title: event.title || '分析报告',
        md_rel: event.md_rel,
        html_rel: event.html_rel,
      };
    }
  }
  return null;
}

export function extractArtifactMeta(message) {
  if (message?.artifact?.md_rel && message?.artifact?.html_rel) {
    return message.artifact;
  }
  return artifactFromEvents(message?.events);
}

const SOURCE_HEADING_RE = /^\s{0,3}(?:#{1,6}\s*)?(?:\*\*)?主要公开来源\s*[:：]?\s*(?:\*\*)?\s*$/;
const MARKDOWN_HEADING_RE = /^\s{0,3}#{1,6}\s+/;

function splitMarkdownSources(markdown) {
  const lines = String(markdown || '').replace(/\r\n/g, '\n').split('\n');
  const start = lines.findIndex((line) => SOURCE_HEADING_RE.test(line));
  if (start < 0) return { body: String(markdown || ''), sources: '' };
  let end = lines.length;
  for (let i = start + 1; i < lines.length; i += 1) {
    if (MARKDOWN_HEADING_RE.test(lines[i])) {
      end = i;
      break;
    }
  }
  return {
    body: [...lines.slice(0, start), ...lines.slice(end)].join('\n').trim(),
    sources: lines.slice(start + 1, end).join('\n').trim(),
  };
}

function ArtifactMarkdown({ content }) {
  const { t } = useTranslation();
  const { body, sources } = splitMarkdownSources(content);
  return (
    <div className="analysis-artifact-markdown markdown-body">
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{body}</ReactMarkdown>
      {sources && (
        <details className="analysis-source-card" open>
          <summary>{t('chat.publicSources')}</summary>
          <div className="analysis-source-list">
            <ReactMarkdown remarkPlugins={[remarkGfm]}>{sources}</ReactMarkdown>
          </div>
        </details>
      )}
    </div>
  );
}

function ArtifactDownload({ path, label }) {
  const { t } = useTranslation();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const download = async () => {
    if (!path || busy) return;
    setBusy(true);
    setError('');
    try {
      const blob = await artifactsApi.fetchBlob(path);
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = objectUrl;
      anchor.download = String(path).split('/').pop() || 'analysis-artifact';
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
    } catch (downloadError) {
      setError(t(friendlyArtifactErrorKey(downloadError, { fallback: 'chat.artifactDownloadFailed' })));
    } finally {
      setBusy(false);
    }
  };

  return (
    <span className="analysis-artifact-download-wrap">
      <button type="button" className="analysis-artifact-download" onClick={download} disabled={busy}>
        {busy ? t('common.loading') : label}
      </button>
      {error && <span className="analysis-artifact-inline-error">{error}</span>}
    </span>
  );
}

function AnalysisArtifactCard({ artifact }) {
  const { t } = useTranslation();
  const [tab, setTab] = useState('md');
  const [expanded, setExpanded] = useState(false);
  const [markdown, setMarkdown] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [htmlSrc, setHtmlSrc] = useState('');
  const [htmlError, setHtmlError] = useState('');
  const [htmlLoading, setHtmlLoading] = useState(false);
  const mdPath = artifact?.md_rel || '';
  const htmlPath = artifact?.html_rel || '';
  const iframeRef = useRef(null);

  // HTML iframe 高度自适应内容：未展开 clamp(420, 900)，展开 clamp(800, 4200)
  const resizeHtml = useCallback((isExpanded) => {
    const el = iframeRef.current;
    if (!el) return;
    try {
      const doc = el.contentDocument;
      if (doc && doc.body) {
        const h = Math.min(Math.max(doc.body.scrollHeight, isExpanded ? 800 : 420), isExpanded ? 6000 : 1400);
        el.style.height = `${h}px`;
      }
    } catch {
      /* 跨源兜底：保持 CSS 高度 */
    }
  }, []);

  useEffect(() => {
    if (tab === 'html') resizeHtml(expanded);
  }, [tab, expanded, resizeHtml, htmlSrc]);

  useEffect(() => {
    if (!htmlPath) return undefined;
    let cancelled = false;
    let objectUrl = '';
    const controller = new AbortController();
    setHtmlLoading(true);
    setHtmlError('');
    setHtmlSrc('');
    artifactsApi.fetchBlob(htmlPath, { signal: controller.signal })
      .then((blob) => {
        objectUrl = URL.createObjectURL(blob);
        if (cancelled) {
          URL.revokeObjectURL(objectUrl);
          return;
        }
        setHtmlSrc(objectUrl);
      })
      .catch((err) => {
        if (!cancelled) setHtmlError(t(friendlyArtifactErrorKey(err)));
      })
      .finally(() => {
        if (!cancelled) setHtmlLoading(false);
      });
    return () => {
      cancelled = true;
      controller.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [htmlPath, t]);

  useEffect(() => {
    let cancelled = false;
    setTab('md');
    setExpanded(false);
    setMarkdown('');
    setError('');
    if (!mdPath) return undefined;
    setLoading(true);
    artifactsApi.read(mdPath)
      .then((data) => {
        if (!cancelled) setMarkdown(typeof data?.content === 'string' ? data.content : '');
      })
      .catch((readError) => {
        if (!cancelled) {
          setError(t(friendlyArtifactErrorKey(readError, { fallback: 'chat.artifactReadFailed' })));
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => { cancelled = true; };
  }, [mdPath, t]);

  if (!mdPath || !htmlPath) return null;
  return (
    <section className="analysis-artifact-card" aria-label={t('chat.analysisArtifact')}>
      <div className="analysis-artifact-head">
        <div className="analysis-artifact-title-wrap">
          <span className="analysis-artifact-kicker">{t('chat.analysisArtifact')}</span>
          <h4 className="analysis-artifact-title">{artifact.title || t('chat.analysisReport')}</h4>
          <div className="analysis-artifact-badges" aria-label={t('chat.artifactTypes')}>
            <span className="analysis-artifact-badge">MD</span>
            <span className="analysis-artifact-badge">HTML</span>
          </div>
        </div>
        <Link
          className="analysis-artifact-open"
          to={`/artifacts?path=${encodeURIComponent(mdPath)}`}
        >
          {t('chat.openArtifact')}
        </Link>
      </div>

      <div className="analysis-artifact-tabs" role="tablist" aria-label={t('chat.artifactPreviewMode')}>
        <button type="button" role="tab" aria-selected={tab === 'md'} className={tab === 'md' ? 'is-active' : ''} onClick={() => setTab('md')}>
          {t('chat.markdownPreview')}
        </button>
        <button type="button" role="tab" aria-selected={tab === 'html'} className={tab === 'html' ? 'is-active' : ''} onClick={() => setTab('html')}>
          {t('chat.htmlPreview')}
        </button>
      </div>

      <div className={`analysis-artifact-preview${tab === 'html' && expanded ? ' is-expanded' : ''}`}>
        {tab === 'md' ? (
          loading ? <div className="analysis-artifact-state">{t('common.loading')}</div>
            : error ? <div className="analysis-artifact-error">{error}</div>
              : <ArtifactMarkdown content={markdown} />
        ) : htmlLoading ? (
          <div className="analysis-artifact-state">{t('common.loading')}</div>
        ) : htmlError ? (
          <div className="analysis-artifact-error">{htmlError}</div>
        ) : (
          <iframe
            key={htmlSrc || htmlPath}
            ref={iframeRef}
            className="analysis-artifact-iframe"
            src={htmlSrc}
            title={artifact.title || t('chat.htmlPreview')}
            sandbox="allow-same-origin"
            onLoad={() => {
              try {
                const doc = iframeRef.current?.contentDocument;
                const text = String(doc?.body?.innerText || '').trim();
                if (text.startsWith('{') && /"detail"\s*:/.test(text)) {
                  setHtmlError(t(friendlyArtifactErrorKey({ message: text })));
                  setHtmlSrc('');
                  return;
                }
              } catch {
                /* keep CSS height */
              }
              resizeHtml(expanded);
            }}
          />
        )}
      </div>

      <div className="analysis-artifact-actions">
        <ArtifactDownload path={mdPath} label={t('chat.downloadMarkdown')} />
        <ArtifactDownload path={htmlPath} label={t('chat.downloadHtml')} />
        {tab === 'html' && (
          <button type="button" className="analysis-artifact-expand" onClick={() => setExpanded((value) => !value)}>
            {expanded ? t('chat.collapseHtml') : t('chat.expandHtml')}
          </button>
        )}
      </div>
    </section>
  );
}

export function stripProposalJson(text) {
  return stripMarkedJson(text, '{"proposal"');
}

export function stripStructuredJson(text) {
  return stripProposalJson(stripMarkedJson(text, '{"ask_user"'));
}

export function extractProposalMeta(message) {
  if (message?.proposal_id) {
    return {
      id: message.proposal_id,
      proposal: message.proposal || {},
      status: message.proposal_status || 'pending_approval',
    };
  }
  const events = Array.isArray(message?.events) ? message.events : [];
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const ev = events[i];
    if (ev && ev.proposal_id) {
      return {
        id: ev.proposal_id,
        proposal: ev.proposal || {},
        status: ev.status || 'pending_approval',
      };
    }
  }
  return null;
}

export { extractAskUser, isAskUserAnswered } from '../lib/askUser.js';

export function extractClarification(message) {
  return extractAskUser(message);
}

export { extractTodoItems, parseTodoItems, resolveTodoStepStates } from '../lib/todoPlan.js';

export function formatScheduleLabel(proposal = {}, language = 'zh') {
  const type = String(proposal.schedule_type || '').trim();
  const value = String(proposal.schedule_value || '').trim();
  const tz = proposal.timezone || 'Asia/Shanghai';
  if (!type || !value) return '';
  if (type === 'interval') {
    const m = value.match(/^(\d+)\s*(m|min|mins|minute|minutes|h|hr|hour|hours|d|day|days)?$/i);
    if (m) {
      const n = m[1];
      const unit = (m[2] || 'm').toLowerCase();
      if (unit.startsWith('h')) return translate('chat.scheduleEveryHour', { n, timezone: tz }, language);
      if (unit.startsWith('d')) return translate('chat.scheduleEveryDay', { n, timezone: tz }, language);
      return translate('chat.scheduleEveryMinute', { n, timezone: tz }, language);
    }
    return translate('chat.scheduleEvery', { value, timezone: tz }, language);
  }
  if (type === 'daily' || (type === 'cron' && /^\d{1,2}:\d{2}$/.test(value))) {
    return translate('chat.scheduleDaily', { value, timezone: tz }, language);
  }
  if (type === 'cron') return `${value} · ${tz}`;
  return `${type} ${value} · ${tz}`;
}

export function formatCreatedAt(raw, language = 'zh') {
  return formatUserTime(raw, {
    timezone: resolveUserTimezone(readCachedUser()),
    language,
    style: 'full',
  });
}

export function formatRuntimeSchedule(proposal = {}, language = 'zh') {
  const friendly = formatScheduleLabel(proposal, language);
  if (friendly) return translate('chat.schedule', { value: friendly }, language);
  const created = formatCreatedAt(proposal.created_at, language);
  return created
    ? translate('chat.schedule', { value: `${translate('chat.scheduleWaiting', {}, language)} · ${created}` }, language)
    : translate('chat.schedule', { value: translate('chat.scheduleWaiting', {}, language) }, language);
}

function visibleEvents(events) {
  return (Array.isArray(events) ? events : []).filter((ev) => {
    const kind = ev?.kind || ev?.type;
    return kind !== 'proposal' && kind !== 'clarification' && kind !== 'ask_user' && kind !== 'todo' && kind !== 'todo_step' && kind !== 'child_started' && kind !== 'child_complete' && kind !== 'subagent_queued' && kind !== 'subagent_started' && kind !== 'subagent_terminal' && kind !== 'answer_delta' && kind !== 'answer_reset';
  });
}

function ExternalIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path d="M6 3.5H3.5A1.5 1.5 0 002 5v7.5A1.5 1.5 0 003.5 14H11a1.5 1.5 0 001.5-1.5V9.5M9.5 2H14v4.5M8 8l6-6" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function CopyIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <rect x="5.2" y="5.2" width="8" height="8" rx="1.4" stroke="currentColor" strokeWidth="1.4" />
      <path d="M3.2 10.2V3.8A1.2 1.2 0 014.4 2.6h6.4" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" />
    </svg>
  );
}

function CardGlyph() {
  return (
    <span className="proposal-card-glyph" aria-hidden="true">
      <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
        <rect x="2.2" y="2.2" width="11.6" height="11.6" rx="3" stroke="currentColor" strokeWidth="1.3" />
        <path d="M5 8h6M8 5v6" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" />
      </svg>
    </span>
  );
}

function IconBtn({ label, onClick, href }) {
  const { t } = useTranslation();
  const inner = (
    <>
      {label === 'copy' ? <CopyIcon /> : <ExternalIcon />}
      <span className="sr-only">{label === 'copy' ? t('chat.copy') : t('chat.openTask')}</span>
    </>
  );
  if (href) {
    return (
      <a className="proposal-icon-btn" href={href} target="_blank" rel="noreferrer" title={t('chat.openTask')}>
        {inner}
      </a>
    );
  }
  return (
    <button type="button" className="proposal-icon-btn" onClick={onClick} title={t('chat.copyTaskText')}>
      {inner}
    </button>
  );
}

function ClarificationCard({ clarification, disabled = false, onReply }) {
  const { t } = useTranslation();
  const [custom, setCustom] = useState('');
  const [busy, setBusy] = useState(false);
  const choices = clarification.choices || [];
  const allowCustom = clarification.allow_custom !== false;

  const send = async (text) => {
    const value = String(text || '').trim();
    if (!value || disabled || busy) return;
    setBusy(true);
    try {
      await Promise.resolve(onReply(value, { ask_user_answer: value }));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className={`proposal-card ask-card${disabled ? ' answered' : ''}`} data-testid="ask-user-card">
      <div className="proposal-card-head">
        <div className="proposal-card-title-row">
          <CardGlyph />
          <h4 className="proposal-card-title">{t('chat.askUserTitle')}</h4>
        </div>
      </div>
      <p className="proposal-card-desc ask-card-question">{clarification.question}</p>
      {choices.length > 0 && (
        <div className="ask-card-choices">
          {choices.map((c) => (
            <button
              key={c}
              type="button"
              className="ask-card-choice"
              disabled={disabled || busy}
              onClick={() => send(c)}
            >
              {c}
            </button>
          ))}
        </div>
      )}
      {allowCustom && (
        <form
          className="ask-card-custom"
          onSubmit={(e) => {
            e.preventDefault();
            send(custom);
            setCustom('');
          }}
        >
          <input
            type="text"
            value={custom}
            disabled={disabled || busy}
            placeholder={t('chat.customReply')}
            onChange={(e) => setCustom(e.target.value)}
          />
          <button type="submit" className="btn-secondary" disabled={disabled || busy || !custom.trim()}>
            {t('chat.send')}
          </button>
        </form>
      )}
    </div>
  );
}

function TodoCheckIcon() {
  return (
    <svg width="12" height="12" viewBox="0 0 12 12" fill="none" aria-hidden="true">
      <path d="M2.2 6.2l2.6 2.6 5-5.2" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function todoStateLabel(state, t) {
  if (state === 'running') return t('chat.todoStepRunning');
  if (state === 'done') return t('chat.todoStepDone');
  if (state === 'pending') return t('chat.todoStepPending');
  return '';
}

function TodoPlan({ items = [], stepStates = [] }) {
  const { t } = useTranslation();
  const [open, setOpen] = useState(true);
  if (!items.length) return null;
  return (
    <div className="todo-plan" data-testid="todo-plan">
      <button
        type="button"
        className={`todo-plan-toggle${open ? ' open' : ''}`}
        onClick={() => setOpen((v) => !v)}
      >
        <span className="todo-plan-chevron">›</span>
        <span>{t('chat.todoPlan')}</span>
        <span className="todo-plan-count">
          {t('chat.todoDone', {
            done: stepStates.filter((s) => s === 'done').length,
            total: items.length,
          })}
        </span>
      </button>
      {open && (
        <ol className="todo-plan-list">
          {items.map((step, idx) => {
            const state = stepStates[idx] || 'static';
            return (
              <li
                key={`${idx}-${step}`}
                className={`todo-plan-item is-${state}`}
                data-todo-step={idx + 1}
                data-todo-state={state}
                aria-label={todoStateLabel(state, t) || undefined}
              >
                <span className={`todo-plan-idx is-${state}`} aria-hidden="true">
                  {state === 'done' ? <TodoCheckIcon /> : state === 'running' ? null : idx + 1}
                </span>
                <span className="todo-plan-text">{step}</span>
              </li>
            );
          })}
        </ol>
      )}
    </div>
  );
}

function RuntimeCard({ proposal = {} }) {
  const { t, language } = useTranslation();
  const name = proposal.name || t('chat.autoTask');
  const schedule = formatRuntimeSchedule(proposal, language);
  const running = SCHEDULER_LIVE
    ? t('chat.runningTask')
    : t('chat.schedulerPending');
  return (
    <div className="proposal-card run-card">
      <div className="proposal-card-head">
        <div className="proposal-card-title-row">
          <CardGlyph />
          <h4 className="proposal-card-title">{name}</h4>
        </div>
        <IconBtn href="/automations" label="link" />
      </div>
      <div className="proposal-card-plan">{schedule}</div>
      <p className="proposal-card-desc">{running}</p>
    </div>
  );
}

function ProposalCard({ proposalId, proposal = {}, initialStatus = 'pending_approval' }) {
  const { t, language } = useTranslation();
  const [status, setStatus] = useState(initialStatus);
  const [task, setTask] = useState(proposal);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    setStatus(initialStatus);
    setTask((prev) => ({ ...prev, ...proposal }));
  }, [initialStatus, proposalId, proposal]);

  useEffect(() => {
    if (!proposalId) return undefined;
    let cancelled = false;
    automationsApi
      .get(proposalId)
      .then((row) => {
        if (cancelled || !row) return;
        if (row.status) setStatus(row.status);
        setTask((prev) => ({ ...prev, ...row, ...(row.proposal || {}) }));
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [proposalId]);

  // 构建中（building）详情接口返回 409，改走列表接口轮询直至 active/failed
  useEffect(() => {
    if (!proposalId || status !== 'building') return undefined;
    let cancelled = false;
    const timer = setInterval(() => {
      automationsApi
        .list()
        .then((list) => {
          const row = Array.isArray(list)
            ? list.find((x) => Number(x.id) === Number(proposalId))
            : null;
          if (!row || cancelled) return;
          if (row.status !== 'building') setStatus(row.status);
          setTask((prev) => ({ ...prev, ...row, ...(row.proposal || {}) }));
        })
        .catch(() => {});
    }, 5000);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [proposalId, status]);

  const run = async (fn, next) => {
    if (!proposalId || busy) return;
    setBusy(true);
    setError('');
    try {
      const row = await fn(proposalId);
      setStatus(row?.status || next);
      if (row) setTask((prev) => ({ ...prev, ...row, ...(row.proposal || {}) }));
    } catch (err) {
      setError(err.message || t('chat.actionFailed'));
    } finally {
      setBusy(false);
    }
  };

  const pending = status === 'pending_approval';
  const enabled = status === 'active';
  const rejected = status === 'rejected';
  const tz = task.timezone || proposal.timezone || 'Asia/Shanghai';
  const name = task.name || proposal.name || t('chat.autoProposal');
  const description = task.description || proposal.description || '';

  const copyText = async () => {
    const lines = [
      name,
      t(PROPOSAL_STATUS_LABEL[status] || 'common.unknown'),
      t('chat.customPlan', { timezone: tz }),
      description,
    ].filter(Boolean);
    try {
      await navigator.clipboard.writeText(lines.join('\n'));
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      setError(t('chat.copyFailed'));
    }
  };

  return (
    <>
      <div className={`proposal-card${rejected ? ' rejected' : ''}${enabled ? ' enabled' : ''}`} data-testid="proposal-card">
        <div className="proposal-card-head">
          <div className="proposal-card-title-row">
            <CardGlyph />
            <h4 className="proposal-card-title">{name}</h4>
          </div>
          <div className="proposal-card-meta">
            <span className={`status-badge${pending || rejected ? ' pending muted' : ''}${enabled ? ' enabled' : ''}`}>
              {t(PROPOSAL_STATUS_LABEL[status] || 'common.unknown')}
            </span>
            {enabled && (
              <>
                <IconBtn href="/automations" label="link" />
                <IconBtn label="copy" onClick={copyText} />
              </>
            )}
          </div>
        </div>
        <div className="proposal-card-plan">{t('chat.customPlan', { timezone: tz })}</div>
        {description && <p className="proposal-card-desc">{description}</p>}
        {copied && <div className="proposal-copied">{t('chat.copied')}</div>}
        {pending && (
          <div className="proposal-card-actions">
            <button
              type="button"
              className="btn-primary"
              disabled={busy}
              onClick={() => run(automationsApi.approve, 'active')}
            >
              {t('chat.approve')}
            </button>
            <button
              type="button"
              className="btn-secondary"
              disabled={busy}
              onClick={() => run(automationsApi.reject, 'rejected')}
            >
              {t('chat.reject')}
            </button>
          </div>
        )}
        {error && <div className="sample-note" style={{ marginTop: 10 }}>{error}</div>}
      </div>
      {enabled && <RuntimeCard proposal={{ ...proposal, ...task }} />}
    </>
  );
}

export { formatCollapsedHead, formatTraceLine, classifyEvents } from '../traceEvents.js';

export function formatReasonLine(raw) {
  return formatTraceLine(raw);
}

export { formatTraceClock } from '../lib/traceTiming.js';

function WandIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <path
        d="M2.2 13.8l5.4-5.4M9.4 2.4l.7 1.8 1.8.7-1.8.7-.7 1.8-.7-1.8-1.8-.7 1.8-.7.7-1.8z"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}

function TraceRow({ item }) {
  const { t } = useTranslation();
  const category = item.kind === 'reason' ? 'reason' : item.category;
  const categoryKey = category === 'inject'
    ? 'chat.traceInject'
    : category === 'tool'
      ? 'chat.traceToolUse'
      : 'chat.traceReason';
  const text = item.action || (item.kind === 'reason' ? t('chat.analyzing') : t('chat.queryQuote'));
  const icon = category === 'reason' ? '💭' : category === 'inject' ? '📚' : item.icon || '🔍';
  const dur = formatTraceClock(item.durationMs);
  const stepState = item.kind === 'reason' && !item.status ? 'completed' : toolStepState(item);
  return (
    <div
      className={`msg-trace-row msg-trace-enter is-${stepState}`}
      data-trace-category={category}
      data-trace-status={stepState}
      title={text}
    >
      <span className="msg-trace-row-category">{t(categoryKey)}</span>
      <span className="msg-trace-row-icon" aria-hidden="true">{icon}</span>
      <span className="msg-trace-row-text">{text}</span>
      {dur ? <span className="msg-trace-row-dur">{dur}</span> : null}
      <span className="msg-trace-row-state" aria-label={t(stepState === 'failed' ? 'chat.toolFailed' : stepState === 'running' ? 'chat.toolRunning' : 'chat.toolCompleted')}>
        {stepState === 'failed' ? '!' : stepState === 'running' ? '…' : '✓'}
      </span>
    </div>
  );
}

const TRACE_RENDER_LIMIT = 200;

function AssistantTrace({ events, fallbackLines = [], live = false, onInteraction }) {
  const { t } = useTranslation();
  const raw = events?.length ? events : fallbackLines;
  const todoItems = extractTodoItems(raw);
  const stepStates = resolveTodoStepStates(todoItems, raw, { live });
  const childCards = extractChildCompleteCards(raw, t);
  const specialistCards = mergeSpecialistEvents(raw);
  const source = visibleEvents(raw);
  const classified = classifyEvents(source, t);
  const hiddenCount = Math.max(0, classified.items.length - TRACE_RENDER_LIMIT);
  const items = hiddenCount
    ? classified.items.slice(-TRACE_RENDER_LIMIT)
    : classified.items;
  const { latest } = classified;
  const [open, setOpen] = useState(false);
  const foldable = items.length > 1;
  const latestLine = latest ? (latest.collapsed || formatCollapsedHead(latest, undefined, t)) : '';
  const clock = formatTraceClock(totalDurationMs(items));

  if (!items.length && !latestLine && !todoItems.length && !childCards.length && !specialistCards.length) {
    if (!live) return null;
    return (
      <div className="msg-status-line is-live">
        <WandIcon />
        <span>{t('chat.analyzing')}</span>
      </div>
    );
  }

  const head = (
    <span className={`trace-head${live ? ' is-live' : ''}`} data-testid="trace-dynamic">
      {live ? <span className="trace-live-dot" aria-hidden="true" /> : null}
      {latestLine ? (
        <span key={latestLine} className="trace-latest trace-latest-enter">{latestLine}</span>
      ) : null}
      {clock ? <span className="trace-clock">{clock}</span> : null}
    </span>
  );

  return (
    <>
      <TodoPlan items={todoItems} stepStates={stepStates} />
      <ChildResultCards cards={childCards} />
      <SubagentStatusCards events={raw} live={live} />
      {items.length || latestLine ? <div className="msg-trace">
        {foldable ? (
          <button
            type="button"
            className={`msg-trace-toggle${open ? ' open' : ''}${live ? ' is-live' : ''}`}
            title={t('chat.expandSteps')}
            onClick={() => {
              onInteraction?.();
              setOpen((v) => !v);
            }}
          >
            <span className="msg-trace-chevron">›</span>
            {head}
          </button>
        ) : (
          <div className="msg-trace-toggle static">{head}</div>
        )}
        {open && (
          <div className="msg-trace-list">
            {hiddenCount > 0 ? (
              <div className="msg-trace-collapsed" data-testid="trace-collapsed">
                {t('chat.traceCollapsed', { count: hiddenCount })}
              </div>
            ) : null}
            {items.map((it, i) => (
              <TraceRow key={`${it.kind}-${it.label || it.text}-${i}`} item={it} />
            ))}
          </div>
        )}
      </div> : null}
    </>
  );
}

function AtCommandIcon({ automation = false }) {
  return (
    <span className="chat-at-command-icon" aria-hidden="true">
      {automation ? (
        <svg viewBox="0 0 20 20" fill="none">
          <path d="M10 3.25v13.5M3.25 10h13.5" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" />
        </svg>
      ) : (
        <svg viewBox="0 0 20 20" fill="none">
          <circle cx="10" cy="8" r="3.25" stroke="currentColor" strokeWidth="1.5" />
          <path d="M4.4 16c.8-2.45 2.67-3.68 5.6-3.68s4.8 1.23 5.6 3.68" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
        </svg>
      )}
    </span>
  );
}

function FactorCommandIcon({ more = false }) {
  return (
    <span className="chat-at-command-icon chat-factor-command-icon" aria-hidden="true">
      {more ? (
        <svg viewBox="0 0 20 20" fill="none">
          <circle cx="5" cy="10" r="1.4" fill="currentColor" />
          <circle cx="10" cy="10" r="1.4" fill="currentColor" />
          <circle cx="15" cy="10" r="1.4" fill="currentColor" />
        </svg>
      ) : <span>#</span>}
    </span>
  );
}

export default function ChatStream({
  messages = [],
  onSend,
  disabled = false,
  diagnosing = false,
  statusLines = [],
  liveAnswer = '',
  draft: draftProp,
  onDraftChange,
  showComposer = true,
  model,
  onModelChange,
  sessionId = null,
  running = false,
  onStop,
}) {
  const { t } = useTranslation();
  const [innerDraft, setInnerDraft] = useState('');
  const [availableSubagents, setAvailableSubagents] = useState([]);
  const draft = draftProp !== undefined ? draftProp : innerDraft;
  const setDraft = onDraftChange || setInnerDraft;
  const [composerSegments, setComposerSegments] = useState(() => textToComposerSegments(draft));
  const [factorCatalog, setFactorCatalog] = useState(FALLBACK_FACTOR_CATALOG);
  const [factorPickerOpen, setFactorPickerOpen] = useState(false);
  const [composerFocusNonce, setComposerFocusNonce] = useState(0);
  const subagentHintFragment = getSubagentHintFragment(draft);
  const subagentHints = matchSubagentHints(draft, availableSubagents);
  const factorHintFragment = getFactorHintFragment(draft);
  const factorHints = matchFactorHints(draft, factorCatalog);
  const commandMenuItems = [
    ...subagentHints
      .filter((item) => String(item.name).toLowerCase() !== 'auto')
      .map((item) => ({ ...item, kind: 'subagent' })),
    {
      kind: 'automation',
      name: 'auto',
      display_name: t('chat.createAutomationCommand'),
      description: t('chat.createAutomationCommandDescription'),
    },
  ];
  const listRef = useRef(null);
  const autoFollowMessagesRef = useRef(true);
  const composerRef = useRef(null);
  const composerInputRef = useRef(null);
  const commandMenuRef = useRef(null);
  const factorMenuRef = useRef(null);
  const userCardRefs = useRef(new Map());
  const [expandedUserIndex, setExpandedUserIndex] = useState(null);
  const [currentTurnPinned, setCurrentTurnPinned] = useState(false);
  const [dismissedCommandDraft, setDismissedCommandDraft] = useState(null);
  const [activeCommandIndex, setActiveCommandIndex] = useState(0);
  const [dismissedFactorDraft, setDismissedFactorDraft] = useState(null);
  const [activeFactorIndex, setActiveFactorIndex] = useState(0);
  const commandMenuOpen = !disabled
    && subagentHintFragment !== null
    && factorHintFragment === null
    && !factorPickerOpen
    && dismissedCommandDraft !== draft;
  const factorMenuOpen = !disabled
    && factorHintFragment !== null
    && subagentHintFragment === null
    && !factorPickerOpen
    && dismissedFactorDraft !== draft;
  const resolvedActiveCommandIndex = Math.min(activeCommandIndex, commandMenuItems.length - 1);
  const resolvedActiveFactorIndex = Math.min(activeFactorIndex, factorHints.length);
  const activeMenuId = factorMenuOpen
    ? FACTOR_COMMAND_MENU_ID
    : (commandMenuOpen ? SUBAGENT_COMMAND_MENU_ID : undefined);
  const activeMenuOptionId = factorMenuOpen
    ? (resolvedActiveFactorIndex === factorHints.length
      ? `${FACTOR_COMMAND_MENU_ID}-more`
      : `${FACTOR_COMMAND_MENU_ID}-option-${resolvedActiveFactorIndex}`)
    : (commandMenuOpen
      ? `${SUBAGENT_COMMAND_MENU_ID}-option-${resolvedActiveCommandIndex}`
      : undefined);
  const currentUserIndex = getCurrentUserMessageIndex(messages);

  const updateAutoFollow = useCallback((list) => {
    if (!list) return;
    autoFollowMessagesRef.current = isMessageListNearBottom(
      list.scrollTop,
      list.clientHeight,
      list.scrollHeight,
      MESSAGE_AUTO_SCROLL_THRESHOLD_PX,
    );
  }, []);

  const suspendAutoFollow = useCallback(() => {
    autoFollowMessagesRef.current = false;
  }, []);

  const registerUserCard = useCallback((index, node) => {
    if (node) userCardRefs.current.set(index, node);
    else userCardRefs.current.delete(index);
  }, []);

  const setUserMessageExpanded = useCallback((index, nextExpanded) => {
    setExpandedUserIndex(nextExpanded ? index : null);
  }, []);

  useEffect(() => {
    autoFollowMessagesRef.current = true;
    setExpandedUserIndex(null);
  }, [sessionId]);

  useEffect(() => {
    let cancelled = false;
    chatApi.subagents()
      .then((payload) => {
        if (!cancelled) setAvailableSubagents(Array.isArray(payload?.items) ? payload.items : []);
      })
      .catch(() => {
        if (!cancelled) setAvailableSubagents([]);
      });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    let cancelled = false;
    loadFactorCatalog()
      .then((items) => {
        if (!cancelled) setFactorCatalog(items);
      })
      .catch(() => {
        if (!cancelled) setFactorCatalog(FALLBACK_FACTOR_CATALOG);
      });
    return () => { cancelled = true; };
  }, []);

  useEffect(() => {
    const nextDraft = String(draft || '');
    setComposerSegments((current) => (
      composerSegmentsToText(current) === nextDraft
        ? current
        : textToComposerSegments(nextDraft)
    ));
  }, [draft]);

  useEffect(() => {
    setActiveCommandIndex(0);
  }, [draft, commandMenuItems.length]);

  useEffect(() => {
    setActiveFactorIndex(0);
  }, [draft, factorHints.length]);

  useEffect(() => {
    if (!commandMenuOpen) return undefined;
    const handleOutsidePointerDown = (event) => {
      if (!composerRef.current?.contains(event.target)) setDismissedCommandDraft(draft);
    };
    document.addEventListener('pointerdown', handleOutsidePointerDown, true);
    return () => document.removeEventListener('pointerdown', handleOutsidePointerDown, true);
  }, [commandMenuOpen, draft]);

  useEffect(() => {
    if (!factorMenuOpen) return undefined;
    const handleOutsidePointerDown = (event) => {
      if (!composerRef.current?.contains(event.target)) setDismissedFactorDraft(draft);
    };
    document.addEventListener('pointerdown', handleOutsidePointerDown, true);
    return () => document.removeEventListener('pointerdown', handleOutsidePointerDown, true);
  }, [factorMenuOpen, draft]);

  useEffect(() => {
    if (!commandMenuOpen) return;
    commandMenuRef.current
      ?.querySelector(`[data-command-index="${resolvedActiveCommandIndex}"]`)
      ?.scrollIntoView({ block: 'nearest' });
  }, [commandMenuOpen, resolvedActiveCommandIndex]);

  useEffect(() => {
    if (!factorMenuOpen) return;
    factorMenuRef.current
      ?.querySelector(`[data-factor-index="${resolvedActiveFactorIndex}"]`)
      ?.scrollIntoView({ block: 'nearest' });
  }, [factorMenuOpen, resolvedActiveFactorIndex]);

  useEffect(() => {
    if (expandedUserIndex === null) return undefined;
    const handleOutsidePointerDown = (event) => {
      const expandedCard = userCardRefs.current.get(expandedUserIndex);
      if (!expandedCard?.contains(event.target)) setExpandedUserIndex(null);
    };
    document.addEventListener('pointerdown', handleOutsidePointerDown, true);
    return () => document.removeEventListener('pointerdown', handleOutsidePointerDown, true);
  }, [expandedUserIndex]);

  useLayoutEffect(() => {
    const list = listRef.current;
    const currentCard = userCardRefs.current.get(currentUserIndex);
    if (!list || !currentCard || currentUserIndex < 0) {
      setCurrentTurnPinned(false);
      return undefined;
    }

    let animationFrame = 0;
    const updatePinnedState = () => {
      animationFrame = 0;
      const listRect = list.getBoundingClientRect();
      const cardRect = currentCard.getBoundingClientRect();
      const stickyTop = Number.parseFloat(window.getComputedStyle(currentCard).top) || 0;
      const pinLine = listRect.top + stickyTop;
      const pinned = list.scrollTop > 0
        && cardRect.top <= pinLine + 1
        && cardRect.bottom > pinLine + 1;
      setCurrentTurnPinned((previous) => (previous === pinned ? previous : pinned));
    };
    const schedulePinnedUpdate = () => {
      if (animationFrame) return;
      animationFrame = window.requestAnimationFrame(updatePinnedState);
    };

    updatePinnedState();
    list.addEventListener('scroll', schedulePinnedUpdate, { passive: true });
    window.addEventListener('resize', schedulePinnedUpdate);
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(schedulePinnedUpdate);
    observer?.observe(list);
    observer?.observe(currentCard);
    return () => {
      list.removeEventListener('scroll', schedulePinnedUpdate);
      window.removeEventListener('resize', schedulePinnedUpdate);
      observer?.disconnect();
      if (animationFrame) window.cancelAnimationFrame(animationFrame);
    };
  }, [currentUserIndex, messages.length]);

  useEffect(() => {
    const list = listRef.current;
    if (!list || !autoFollowMessagesRef.current) return;
    list.scrollTop = list.scrollHeight;
    updateAutoFollow(list);
  }, [messages, statusLines, diagnosing, updateAutoFollow]);

  const commitComposerSegments = useCallback((nextSegments) => {
    setComposerSegments(nextSegments);
    setDraft(composerSegmentsToText(nextSegments));
  }, [setDraft]);

  const closeFactorPicker = useCallback(() => {
    setFactorPickerOpen(false);
    setDismissedFactorDraft(draft);
    setComposerFocusNonce((current) => current + 1);
  }, [draft]);

  const submit = (text, attachments, extras = {}) => {
    const sent = onSend(text, attachments, extras);
    setComposerSegments(textToComposerSegments(''));
    setDraft('');
    return sent;
  };

  const selectCommandMenuItem = (item) => {
    const nextSegments = updateTrailingTextSegment(
      composerSegments,
      (value) => getSubagentHintFragment(value) !== null,
      (value) => applySubagentHint(value, item.name),
    );
    commitComposerSegments(nextSegments);
    setDismissedCommandDraft(draft);
    setComposerFocusNonce((current) => current + 1);
  };

  const selectFactor = (factor) => {
    const nextSegments = insertFactorSegment(composerSegments, factor);
    commitComposerSegments(nextSegments);
    setDismissedFactorDraft(draft);
    setFactorPickerOpen(false);
    setComposerFocusNonce((current) => current + 1);
  };

  const openFactorPicker = () => {
    setDismissedFactorDraft(draft);
    setFactorPickerOpen(true);
  };

  const dismissComposerMenus = () => {
    setDismissedCommandDraft(draft);
    setDismissedFactorDraft(draft);
  };

  const handleCommandMenuKeyDown = (event) => {
    if (factorMenuOpen) {
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        setActiveFactorIndex((current) => (
          moveSubagentHintSelection(current, event.key, factorHints.length + 1)
        ));
        return;
      }
      if (event.key === 'Enter') {
        event.preventDefault();
        if (resolvedActiveFactorIndex === factorHints.length) openFactorPicker();
        else selectFactor(factorHints[resolvedActiveFactorIndex]);
        return;
      }
      if (event.key === 'Escape') {
        event.preventDefault();
        setDismissedFactorDraft(draft);
      }
      return;
    }
    if (!commandMenuOpen) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      setActiveCommandIndex((current) => (
        moveSubagentHintSelection(current, event.key, commandMenuItems.length)
      ));
      return;
    }
    if (event.key === 'Enter') {
      event.preventDefault();
      selectCommandMenuItem(commandMenuItems[resolvedActiveCommandIndex]);
      return;
    }
    if (event.key === 'Escape') {
      event.preventDefault();
      setDismissedCommandDraft(draft);
    }
  };

  return (
    <div className="chat-stream" data-testid="chat-stream">
      <div
        className="chat-messages"
        ref={listRef}
        data-testid="chat-messages"
        onScroll={(event) => updateAutoFollow(event.currentTarget)}
      >
        <div className="chat-messages-content">
          {messages.length === 0 && !diagnosing && (
            <div className="empty-state" data-testid="chat-empty-state">
              <div className="empty-title">{t('chat.startBreakdown')}</div>
              <div>{t('chat.startHint')}</div>
            </div>
          )}

          {messages.map((m, i) => (
            m.role === 'user' ? (
              <UserMessageCard
                key={`user-${i}`}
                message={m}
                index={i}
                isCurrent={i === currentUserIndex}
                isPinned={i === currentUserIndex && currentTurnPinned}
                expanded={expandedUserIndex === i}
                onExpandedChange={(nextExpanded) => setUserMessageExpanded(i, nextExpanded)}
                registerCard={registerUserCard}
              />
            ) : (
              <div key={`assistant-${i}`} className="msg msg-assistant">
                <AssistantTrace events={m.events} onInteraction={suspendAutoFollow} />
                {m.content && (
                  <div className="msg-body markdown-body">
                    <ReactMarkdown remarkPlugins={[remarkGfm]}>
                      {stripStructuredJson(m.content)}
                    </ReactMarkdown>
                  </div>
                )}
                {(() => {
                  const clar = extractAskUser(m);
                  const answered = isAskUserAnswered(m, messages.slice(i + 1));
                  if (!clar) return null;
                  return (
                    <ClarificationCard
                      key={`ask-${i}-${clar.question}`}
                      clarification={clar}
                      disabled={disabled || answered}
                      onReply={(value, extras) => submit(value, undefined, {
                        ...extras,
                        forceSessionId: m.session_id || sessionId,
                      })}
                    />
                  );
                })()}
                {(() => {
                  const meta = extractProposalMeta(m);
                  if (!meta) return null;
                  return (
                    <ProposalCard
                      proposalId={meta.id}
                      proposal={meta.proposal}
                      initialStatus={meta.status}
                    />
                  );
                })()}
                {(() => {
                  const artifact = extractArtifactMeta(m);
                  return artifact ? <AnalysisArtifactCard artifact={artifact} /> : null;
                })()}
              </div>
            )
          ))}

          {diagnosing && (
            <div className="msg msg-assistant">
              <AssistantTrace events={statusLines} fallbackLines={statusLines} live onInteraction={suspendAutoFollow} />
              {liveAnswer && (
                <div className="msg-body markdown-body chat-live-answer" data-testid="chat-live-answer" aria-live="polite">
                  <ReactMarkdown remarkPlugins={[remarkGfm]}>{stripStructuredJson(liveAnswer)}</ReactMarkdown>
                </div>
              )}
            </div>
          )}
        </div>
      </div>

      {showComposer && (
        <div className="chat-composer" ref={composerRef}>
          {factorMenuOpen && (
            <div
              ref={factorMenuRef}
              id={FACTOR_COMMAND_MENU_ID}
              className="chat-at-command-menu chat-factor-command-menu"
              data-testid="chat-factor-command-menu"
              role="listbox"
              aria-label={t('chat.factorMenu')}
            >
              {factorHints.map((factor, index) => {
                const description = factorMenuDescription(factor, t);
                const optionId = `${FACTOR_COMMAND_MENU_ID}-option-${index}`;
                return (
                  <button
                    key={factor.factor_key}
                    id={optionId}
                    type="button"
                    tabIndex={-1}
                    className={`chat-at-command-option chat-factor-command-option${index === resolvedActiveFactorIndex ? ' is-active' : ''}`}
                    data-factor-index={index}
                    data-testid={`chat-factor-command-${factor.factor_key}`}
                    role="option"
                    aria-selected={index === resolvedActiveFactorIndex}
                    onMouseEnter={() => setActiveFactorIndex(index)}
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={() => selectFactor(factor)}
                  >
                    <FactorCommandIcon />
                    <span className="chat-at-command-copy">
                      <span className="chat-at-command-heading">
                        <span className="chat-at-command-title">{factorDisplayName(factor)}</span>
                        <span className="chat-at-command-name">#{factor.factor_key}</span>
                      </span>
                      <span className="chat-at-command-description" title={description}>{description}</span>
                    </span>
                  </button>
                );
              })}
              <button
                id={`${FACTOR_COMMAND_MENU_ID}-more`}
                type="button"
                tabIndex={-1}
                className={`chat-at-command-option chat-factor-command-option chat-factor-more${resolvedActiveFactorIndex === factorHints.length ? ' is-active' : ''}`}
                data-factor-index={factorHints.length}
                data-testid="chat-factor-command-more"
                role="option"
                aria-selected={resolvedActiveFactorIndex === factorHints.length}
                onMouseEnter={() => setActiveFactorIndex(factorHints.length)}
                onMouseDown={(event) => event.preventDefault()}
                onClick={openFactorPicker}
              >
                <FactorCommandIcon more />
                <span className="chat-at-command-copy">
                  <span className="chat-at-command-title">{t('chat.moreFactors')}</span>
                  <span className="chat-at-command-description">{t('chat.moreFactorsDescription')}</span>
                </span>
              </button>
            </div>
          )}
          {commandMenuOpen && (
            <div
              ref={commandMenuRef}
              id={SUBAGENT_COMMAND_MENU_ID}
              className="chat-at-command-menu"
              data-testid="chat-at-command-menu"
              role="listbox"
              aria-label={t('chat.commandMenu')}
            >
              {commandMenuItems.map((item, index) => {
                const title = item.display_name || item.name;
                const description = item.description || t('chat.subagentCommandFallback');
                const optionId = `${SUBAGENT_COMMAND_MENU_ID}-option-${index}`;
                return (
                  <button
                    key={`${item.kind}-${item.name}`}
                    id={optionId}
                    type="button"
                    tabIndex={-1}
                    className={`chat-at-command-option${index === resolvedActiveCommandIndex ? ' is-active' : ''}${item.kind === 'automation' ? ' is-automation' : ''}`}
                    data-command-index={index}
                    data-testid={`chat-at-command-${item.name}`}
                    role="option"
                    aria-selected={index === resolvedActiveCommandIndex}
                    onMouseEnter={() => setActiveCommandIndex(index)}
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={() => selectCommandMenuItem(item)}
                  >
                    <AtCommandIcon automation={item.kind === 'automation'} />
                    <span className="chat-at-command-copy">
                      <span className="chat-at-command-heading">
                        <span className="chat-at-command-title">{title}</span>
                        <span className="chat-at-command-name">@{item.name}</span>
                      </span>
                      <span className="chat-at-command-description" title={description}>{description}</span>
                    </span>
                  </button>
                );
              })}
            </div>
          )}
          <CommandBar
            variant="dock"
            segments={composerSegments}
            onSegmentsChange={commitComposerSegments}
            focusNonce={composerFocusNonce}
            focusTarget="last"
            onSubmit={submit}
            placeholder={t('chat.subagentPlaceholder')}
            disabled={disabled}
            model={model}
            onModelChange={onModelChange}
            running={running}
            onStop={onStop}
            inputRef={composerInputRef}
            inputAriaControls={activeMenuId}
            inputAriaExpanded={factorMenuOpen || commandMenuOpen}
            inputAriaActiveDescendant={activeMenuOptionId}
            onInputFocus={() => {
              if (subagentHintFragment !== null) setDismissedCommandDraft(null);
              if (factorHintFragment !== null) setDismissedFactorDraft(null);
            }}
            onInputBlur={dismissComposerMenus}
            onInputKeyDown={handleCommandMenuKeyDown}
          />
        </div>
      )}
      {factorPickerOpen ? (
        <FactorPickerModal
          factors={factorCatalog}
          onClose={closeFactorPicker}
          onSelect={selectFactor}
        />
      ) : null}
    </div>
  );
}
