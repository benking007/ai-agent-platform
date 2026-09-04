import { useCallback, useEffect, useRef, useState } from 'react';
import { extractAskUser, isAskUserAnswered } from '../lib/askUser.js';
import { extractTodoItems, resolveTodoStepStates } from '../lib/todoPlan.js';
import { formatTraceClock, totalDurationMs } from '../lib/traceTiming.js';
import { Link } from 'react-router-dom';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { artifactsApi, automationsApi, chatApi, readCachedUser } from '../api/client.js';
import {
  classifyEvents,
  extractChildCompleteCards,
  formatCollapsedHead,
  formatTraceLine,
  humanToolName,
  looksLikeJson,
  minifyTracePayload,
  reasonSummary,
  splitTracePayload,
} from '../traceEvents.js';
import CommandBar from './CommandBar.jsx';
import { formatUserTime, resolveUserTimezone } from '../lib/time.js';
import { translate, useTranslation } from '../lib/i18n.js';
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

function UserBubble({ message }) {
  const { t } = useTranslation();
  const parsed = parseAttachmentMarkers(message?.content);
  const live = Array.isArray(message?.attachments) ? message.attachments : [];
  const liveImages = live.filter((a) => a.kind === 'image');
  const liveFiles = live.filter((a) => a.kind !== 'image');
  const images = liveImages.length
    ? liveImages
    : parsed.images.map((img) => ({ ...img, previewUrl: '' }));
  const files = liveFiles.length ? liveFiles : parsed.files;
  const text = live.length ? String(message?.content || '').replace(/\[(?:图片|文件)附件[:：][^\]]*\]/g, '').trim() : parsed.text;
  return (
    <div className="msg-bubble">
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
      {text ? text : null}
    </div>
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
      const response = await fetch(artifactsApi.fileUrl(path));
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const blob = await response.blob();
      const objectUrl = URL.createObjectURL(blob);
      const anchor = document.createElement('a');
      anchor.href = objectUrl;
      anchor.download = String(path).split('/').pop() || 'analysis-artifact';
      document.body.appendChild(anchor);
      anchor.click();
      anchor.remove();
      window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
    } catch (downloadError) {
      setError(downloadError.message || t('chat.artifactDownloadFailed'));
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
  }, [tab, expanded, resizeHtml]);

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
        if (!cancelled) setError(readError.message || t('chat.artifactReadFailed'));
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
        ) : (
          <iframe
            key={htmlPath}
            ref={iframeRef}
            className="analysis-artifact-iframe"
            src={artifactsApi.fileUrl(htmlPath)}
            title={artifact.title || t('chat.htmlPreview')}
            sandbox="allow-same-origin"
            onLoad={() => resizeHtml(expanded)}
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
    return kind !== 'proposal' && kind !== 'clarification' && kind !== 'ask_user' && kind !== 'todo' && kind !== 'todo_step' && kind !== 'child_complete';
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

const CHILD_STATUS_KEYS = {
  success: 'chat.childStatusSuccess',
  partial: 'chat.childStatusPartial',
  timeout: 'chat.childStatusTimeout',
};

const CHILD_CONFIDENCE_KEYS = {
  high: 'chat.childConfidenceHigh',
  medium: 'chat.childConfidenceMedium',
  low: 'chat.childConfidenceLow',
};

function ChildResultCard({ card }) {
  const { t } = useTranslation();
  const duration = formatTraceClock(card.duration_ms);
  const tokenTotal = Number(card.token_usage?.input_tokens || 0)
    + Number(card.token_usage?.output_tokens || 0);
  return (
    <article
      className={`child-result-card is-${card.status}`}
      data-testid="child-result-card"
      data-child-status={card.status}
    >
      <header className="child-result-head">
        <span className="child-result-glyph" aria-hidden="true">✦</span>
        <div className="child-result-title-block">
          <h4>{card.child_label}</h4>
          {card.objective_summary ? <p>{card.objective_summary}</p> : null}
        </div>
      </header>
      {card.key_findings.length ? (
        <ul className="child-result-findings">
          {card.key_findings.map((finding, index) => (
            <li key={`${index}-${finding}`}>{finding}</li>
          ))}
        </ul>
      ) : (
        <p className="child-result-empty">{t('chat.childNoFindings')}</p>
      )}
      <div className="child-result-meta" aria-label={t('chat.childResultMeta')}>
        <span className={`child-result-status is-${card.status}`}>
          {t(CHILD_STATUS_KEYS[card.status] || CHILD_STATUS_KEYS.partial)}
        </span>
        <span>{t('chat.childConfidence', { value: t(CHILD_CONFIDENCE_KEYS[card.confidence] || CHILD_CONFIDENCE_KEYS.low) })}</span>
        <span>{t('chat.childDuration', { value: duration || '0s' })}</span>
        <span>{t('chat.childTools', { count: card.tool_calls.length })}</span>
        <span>{t('chat.childTokens', { count: tokenTotal })}</span>
      </div>
      {card.evidence_note ? <p className="child-result-evidence">{card.evidence_note}</p> : null}
    </article>
  );
}

function ChildResultCards({ cards = [] }) {
  if (!cards.length) return null;
  return (
    <div className="child-result-list" data-testid="child-result-list">
      {cards.map((card, index) => (
        <ChildResultCard
          key={`${card.child_label}-${card.objective_summary}-${index}`}
          card={card}
        />
      ))}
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

function formatCompactParams(detail) {
  const s = minifyTracePayload(detail);
  if (!s) return '';
  try {
    const obj = JSON.parse(s);
    if (obj && typeof obj === 'object') {
      return JSON.stringify(obj).replace(/"([^"]+)":/g, '$1:').replace(/,/g, ', ');
    }
  } catch {
    // 非 JSON 原样
  }
  return s;
}

function opRowPayload(item) {
  const fromDetail = splitTracePayload(item.detail);
  if (fromDetail.payload) return fromDetail.payload;
  const fromText = splitTracePayload(item.text);
  return fromText.payload || (looksLikeJson(item.detail) ? item.detail : '');
}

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

function TraceThinkRow({ item }) {
  const { t } = useTranslation();
  const full = item.detail || item.text;
  const summary = reasonSummary(full) || full || t('chat.analyzing');
  return (
    <div className="msg-trace-think msg-trace-enter" title={full}>
      <span className="msg-trace-think-icon" aria-hidden="true">{item.icon || '✨'}</span>
      <span className="msg-trace-think-text">{summary}</span>
    </div>
  );
}

function TraceOpRow({ item }) {
  const { t } = useTranslation();
  const split = splitTracePayload(item.detail || item.text);
  const name = humanToolName(item.label, item.text, t) || split.title || t('chat.queryQuote');
  const payload = opRowPayload(item);
  const params = formatCompactParams(payload || (looksLikeJson(item.detail) ? item.detail : ''));
  const stacked = Boolean(params && looksLikeJson(payload || params));
  const dur = formatTraceClock(item.durationMs);
  const title = item.detail || item.text;
  return (
    <div
      className={`msg-trace-op msg-trace-enter${stacked ? ' has-payload' : ''}`}
      data-trace-op={name}
      title={title}
    >
      <span className="msg-trace-op-icon" aria-hidden="true">{item.icon || '🔍'}</span>
      <div className="msg-trace-op-body">
        <div className="msg-trace-op-name">{name}</div>
        {params ? (
          <div className={stacked ? 'msg-trace-op-payload' : 'msg-trace-op-params'} data-testid="trace-op-payload">
            {params}
          </div>
        ) : null}
      </div>
      {dur ? <span className="msg-trace-op-dur">{dur}</span> : null}
    </div>
  );
}

const TRACE_RENDER_LIMIT = 200;

function AssistantTrace({ events, fallbackLines = [], live = false }) {
  const { t } = useTranslation();
  const raw = events?.length ? events : fallbackLines;
  const todoItems = extractTodoItems(raw);
  const stepStates = resolveTodoStepStates(todoItems, raw, { live });
  const childCards = extractChildCompleteCards(raw, t);
  const source = visibleEvents(raw);
  const classified = classifyEvents(source, t);
  const hiddenCount = Math.max(0, classified.items.length - TRACE_RENDER_LIMIT);
  const items = hiddenCount
    ? classified.items.slice(-TRACE_RENDER_LIMIT)
    : classified.items;
  const { reasoning, operations, latest } = classified;
  const [open, setOpen] = useState(false);
  const [opPulse, setOpPulse] = useState(false);
  const prevOpN = useRef(0);
  const reasonN = reasoning.length;
  const opN = operations.length;
  const foldable = items.length > 1;
  const latestLine = latest ? (latest.collapsed || formatCollapsedHead(latest, undefined, t)) : '';
  const clock = formatTraceClock(totalDurationMs(items));
  const topics = [];
  const seenTopics = new Set();
  for (const op of operations) {
    const name = humanToolName(op.label, op.text, t);
    if (!name || seenTopics.has(name)) continue;
    seenTopics.add(name);
    topics.push(name);
  }

  useEffect(() => {
    if (opN > prevOpN.current) {
      setOpPulse(true);
      const timer = window.setTimeout(() => setOpPulse(false), 420);
      prevOpN.current = opN;
      return () => window.clearTimeout(timer);
    }
    prevOpN.current = opN;
    return undefined;
  }, [opN]);

  if (!items.length && !latestLine && !todoItems.length && !childCards.length) {
    if (!live) return null;
    return (
      <div className="msg-status-line">
        <WandIcon />
        <span>{t('chat.analyzing')}</span>
      </div>
    );
  }

  const head = (
    <span className="trace-head" data-testid="trace-dynamic">
      {latestLine ? (
        <span key={latestLine} className="trace-latest trace-latest-enter">{latestLine}</span>
      ) : null}
      {topics.length > 0 && (
        <span className="trace-topics">
          {topics.slice(0, 3).map((name) => (
            <span key={name} className="trace-topic" data-trace-topic={name}>{`#${name}`}</span>
          ))}
        </span>
      )}
      <span className="trace-counts">
        <span>{t('chat.reasoningCount', { count: reasonN })}</span>
        <span className="trace-count-sep"> · </span>
        <span className={opPulse ? 'trace-count-num is-pulse' : 'trace-count-num'} data-op-count={opN}>
          {t('chat.operationCount', { count: opN })}
        </span>
        {clock ? (
          <>
            <span className="trace-count-sep"> · </span>
            <span>{clock}</span>
          </>
        ) : null}
      </span>
    </span>
  );

  return (
    <>
      <TodoPlan items={todoItems} stepStates={stepStates} />
      <ChildResultCards cards={childCards} />
      {items.length || latestLine ? <div className="msg-trace">
        {foldable ? (
          <button
            type="button"
            className={`msg-trace-toggle${open ? ' open' : ''}`}
            title={t('chat.expandSteps')}
            onClick={() => setOpen((v) => !v)}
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
              it.kind === 'op'
                ? <TraceOpRow key={`${it.kind}-${it.label || it.text}-${i}`} item={it} />
                : <TraceThinkRow key={`${it.kind}-${it.text}-${i}`} item={it} />
            ))}
          </div>
        )}
      </div> : null}
    </>
  );
}

export default function ChatStream({
  messages = [],
  onSend,
  disabled = false,
  diagnosing = false,
  statusLines = [],
  contextChips = [],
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
  const draft = draftProp !== undefined ? draftProp : innerDraft;
  const setDraft = onDraftChange || setInnerDraft;
  const showAutoHint = String(draft || '').trim().toLowerCase().startsWith('@auto');
  const listRef = useRef(null);

  useEffect(() => {
    if (!listRef.current) return;
    listRef.current.scrollTop = listRef.current.scrollHeight;
  }, [messages, statusLines, diagnosing]);

  const submit = (text, attachments, extras = {}) => {
    const sent = onSend(text, attachments, extras);
    setDraft('');
    return sent;
  };

  return (
    <div className="chat-stream" data-testid="chat-stream">
      <div className="chat-messages" ref={listRef} data-testid="chat-messages">
        {messages.length === 0 && !diagnosing && (
          <div className="empty-state" data-testid="chat-empty-state">
            <div className="empty-title">{t('chat.startBreakdown')}</div>
            <div>{t('chat.startHint')}</div>
          </div>
        )}

        {messages.map((m, i) => (
          m.role === 'user' ? (
            <div key={`user-${i}`} className="msg msg-user">
              <UserBubble message={m} />
            </div>
          ) : (
            <div key={`assistant-${i}`} className="msg msg-assistant">
              <AssistantTrace events={m.events} />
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
            <AssistantTrace events={statusLines} fallbackLines={statusLines} live />
          </div>
        )}
      </div>

      {showComposer && (
        <div className="chat-composer">
          <CommandBar
            variant="dock"
            value={draft}
            onChange={setDraft}
            onSubmit={submit}
            placeholder={t('chat.autoPlaceholder')}
            disabled={disabled}
            model={model}
            onModelChange={onModelChange}
            running={running}
            onStop={onStop}
          />
          {showAutoHint && (
            <div className="msg-status-line" style={{ margin: '6px 4px 0' }}>
              {t('chat.autoHint')}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
