import { useEffect, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { automationsApi, chatApi } from '../api/client.js';
import {
  classifyEvents,
  formatCollapsedHead,
  formatTraceLine,
  reasonSummary,
  stripTracePrefix,
} from '../traceEvents.js';
import CommandBar from './CommandBar.jsx';

const PROPOSAL_STATUS_LABEL = {
  pending_approval: '待批准',
  active: '已启用',
  rejected: '已拒绝',
  paused: '已暂停',
  draft: '草稿',
  completed: '已完成',
  building: '创建中',
  failed: '构建失败',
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
  if (!src) return <span className="msg-attach-fallback">{alt || '图片'}</span>;
  return <img className={className || 'msg-attach-thumb'} src={src} alt={alt || ''} />;
}

function UserBubble({ message }) {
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
              ? <img key={img.id || img.previewUrl || idx} className="msg-attach-thumb" src={img.previewUrl} alt={img.name || '图片'} />
              : <AuthThumb key={img.id || idx} fileId={img.id} alt={img.name || '图片'} />
          ))}
        </div>
      )}
      {files.length > 0 && (
        <div className="msg-attach-files">
          {files.map((f, idx) => (
            <span key={f.id || f.name || idx} className="msg-attach-file">📁 {f.name || '文件'}</span>
          ))}
        </div>
      )}
      {text ? text : null}
    </div>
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

export function extractClarification(message) {
  if (message?.clarification && message.clarification.question) {
    return {
      question: message.clarification.question,
      choices: Array.isArray(message.clarification.choices) ? message.clarification.choices : [],
      allow_custom: message.clarification.allow_custom !== false,
    };
  }
  const events = Array.isArray(message?.events) ? message.events : [];
  for (let i = events.length - 1; i >= 0; i -= 1) {
    const ev = events[i];
    if (ev && (ev.kind === 'clarification' || ev.question)) {
      const question = ev.question || ev.text;
      if (!question) continue;
      return {
        question,
        choices: Array.isArray(ev.choices) ? ev.choices : [],
        allow_custom: ev.allow_custom !== false,
      };
    }
  }
  return null;
}

export function formatScheduleLabel(proposal = {}) {
  const type = String(proposal.schedule_type || '').trim();
  const value = String(proposal.schedule_value || '').trim();
  const tz = proposal.timezone || 'Asia/Shanghai';
  if (!type || !value) return '';
  if (type === 'interval') {
    const m = value.match(/^(\d+)\s*(m|min|mins|minute|minutes|h|hr|hour|hours|d|day|days)?$/i);
    if (m) {
      const n = m[1];
      const unit = (m[2] || 'm').toLowerCase();
      if (unit.startsWith('h')) return `每 ${n} 小时 · ${tz}`;
      if (unit.startsWith('d')) return `每 ${n} 天 · ${tz}`;
      return `每 ${n} 分钟 · ${tz}`;
    }
    return `每 ${value} · ${tz}`;
  }
  if (type === 'daily' || (type === 'cron' && /^\d{1,2}:\d{2}$/.test(value))) {
    return `每天 ${value} · ${tz}`;
  }
  if (type === 'cron') return `${value} · ${tz}`;
  return `${type} ${value} · ${tz}`;
}

export function formatCreatedAt(raw) {
  if (!raw) return '';
  const s = String(raw).trim();
  const iso = /[zZ]|[+-]\d{2}:?\d{2}$/.test(s)
    ? s
    : s.includes('T')
      ? `${s}Z`
      : `${s.replace(' ', 'T')}Z`;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return s;
  const fmt = new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai',
    year: 'numeric',
    month: 'numeric',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  });
  const map = Object.fromEntries(fmt.formatToParts(d).map((p) => [p.type, p.value]));
  return `${map.year}年${Number(map.month)}月${Number(map.day)}日 ${map.hour}:${map.minute} UTC+8`;
}

export function formatRuntimeSchedule(proposal = {}) {
  const friendly = formatScheduleLabel(proposal);
  if (friendly) return `定时：${friendly}`;
  const created = formatCreatedAt(proposal.created_at);
  return created
    ? `定时：等待计划执行（调度器待上线） · ${created}`
    : '定时：等待计划执行（调度器待上线）';
}

function visibleEvents(events) {
  return (Array.isArray(events) ? events : []).filter((ev) => {
    const kind = ev?.kind || ev?.type;
    return kind !== 'proposal' && kind !== 'clarification';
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
  const inner = (
    <>
      {label === 'copy' ? <CopyIcon /> : <ExternalIcon />}
      <span className="sr-only">{label === 'copy' ? '复制' : '打开任务页'}</span>
    </>
  );
  if (href) {
    return (
      <a className="proposal-icon-btn" href={href} target="_blank" rel="noreferrer" title="打开任务页">
        {inner}
      </a>
    );
  }
  return (
    <button type="button" className="proposal-icon-btn" onClick={onClick} title="复制卡片文本">
      {inner}
    </button>
  );
}

function ClarificationCard({ clarification, disabled = false, onReply }) {
  const [custom, setCustom] = useState('');
  const [busy, setBusy] = useState(false);
  const choices = clarification.choices || [];
  const allowCustom = clarification.allow_custom !== false;

  const send = (text) => {
    const value = String(text || '').trim();
    if (!value || disabled || busy) return;
    setBusy(true);
    onReply(value);
  };

  return (
    <div className={`ask-card${disabled ? ' answered' : ''}`}>
      <div className="ask-card-question">{clarification.question}</div>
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
            placeholder="自定义答复"
            onChange={(e) => setCustom(e.target.value)}
          />
          <button type="submit" className="btn-secondary" disabled={disabled || busy || !custom.trim()}>
            发送
          </button>
        </form>
      )}
    </div>
  );
}

function RuntimeCard({ proposal = {} }) {
  const name = proposal.name || '自动化任务';
  const schedule = formatRuntimeSchedule(proposal);
  const running = SCHEDULER_LIVE
    ? 'myfund 正在运行这个自动化任务。'
    : '等待调度器上线';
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
      setError(err.message || '操作失败');
    } finally {
      setBusy(false);
    }
  };

  const pending = status === 'pending_approval';
  const enabled = status === 'active';
  const rejected = status === 'rejected';
  const tz = task.timezone || proposal.timezone || 'Asia/Shanghai';
  const name = task.name || proposal.name || '自动化提案';
  const description = task.description || proposal.description || '';

  const copyText = async () => {
    const lines = [
      name,
      PROPOSAL_STATUS_LABEL[status] || status,
      `自定义计划 · ${tz}`,
      description,
    ].filter(Boolean);
    try {
      await navigator.clipboard.writeText(lines.join('\n'));
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      setError('复制失败');
    }
  };

  return (
    <>
      <div className={`proposal-card${rejected ? ' rejected' : ''}${enabled ? ' enabled' : ''}`}>
        <div className="proposal-card-head">
          <div className="proposal-card-title-row">
            <CardGlyph />
            <h4 className="proposal-card-title">{name}</h4>
          </div>
          <div className="proposal-card-meta">
            <span className={`status-badge${pending || rejected ? ' pending muted' : ''}${enabled ? ' enabled' : ''}`}>
              {PROPOSAL_STATUS_LABEL[status] || status}
            </span>
            {enabled && (
              <>
                <IconBtn href="/automations" label="link" />
                <IconBtn label="copy" onClick={copyText} />
              </>
            )}
          </div>
        </div>
        <div className="proposal-card-plan">自定义计划 · {tz}</div>
        {description && <p className="proposal-card-desc">{description}</p>}
        {copied && <div className="proposal-copied">已复制</div>}
        {pending && (
          <div className="proposal-card-actions">
            <button
              type="button"
              className="btn-primary"
              disabled={busy}
              onClick={() => run(automationsApi.approve, 'active')}
            >
              批准
            </button>
            <button
              type="button"
              className="btn-secondary"
              disabled={busy}
              onClick={() => run(automationsApi.reject, 'rejected')}
            >
              拒绝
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

export function formatTraceClock(ms) {
  if (ms == null || !Number.isFinite(Number(ms)) || Number(ms) < 0) return '';
  const n = Number(ms);
  if (n < 1000) return `${Math.max(1, Math.round(n))}ms`;
  if (n < 60_000) return `${Math.round(n / 1000)}s`;
  const m = Math.floor(n / 60_000);
  const s = Math.round((n % 60_000) / 1000);
  return `${m}m${String(s).padStart(2, '0')}s`;
}

function formatCompactParams(detail) {
  const s = String(detail || '').trim();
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

function humanToolName(label, text) {
  const low = String(label || '').toLowerCase();
  if (/call_agent|subagent|子代理/i.test(label || '')) return '子代理并行分析';
  if (/research|研报/i.test(low)) return '分析研报';
  if (/news|资讯|flash/i.test(low)) return '检索资讯';
  if (/web_search|(?:^|_)search/i.test(low)) return '检索资讯';
  if (/web_fetch|fetch/i.test(low)) return '读取网页';
  if (/moneyflow|资金流/i.test(low)) return '查询资金流';
  if (/hk_kline|(?:^|_)kline|日k/i.test(low)) return '查询日K';
  if (/quote|行情|realtime/i.test(low)) return '查询行情';
  if (/fund_nav|etf|净值/i.test(low)) return '查询基金';
  if (/dossier|综述/i.test(low)) return '查询综述';
  if (/catalog|目录/i.test(low)) return '查询目录';
  const fromText = stripTracePrefix(text);
  const verb = fromText.split(/\s+/)[0];
  return verb || '查询';
}

function totalDurationMs(items) {
  const stamps = (items || [])
    .map((it) => Number(it.ts))
    .filter((n) => Number.isFinite(n) && n > 0);
  if (stamps.length >= 2) {
    const minTs = Math.min(...stamps);
    const maxEnd = items.reduce((acc, it) => {
      const t = Number(it.ts) || 0;
      const d = Number(it.durationMs) || 0;
      return Math.max(acc, t + d);
    }, minTs);
    return Math.max(0, maxEnd - minTs);
  }
  const sum = (items || []).reduce((acc, it) => acc + (Number(it.durationMs) || 0), 0);
  return sum > 0 ? sum : 0;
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
  const full = item.detail || item.text;
  const summary = reasonSummary(full) || full || '分析中…';
  return (
    <div className="msg-trace-think" title={full}>
      <span className="msg-trace-think-icon" aria-hidden="true">{item.icon || '✨'}</span>
      <span className="msg-trace-think-text">{summary}</span>
    </div>
  );
}

function TraceOpRow({ item }) {
  const name = humanToolName(item.label, item.text);
  const params = formatCompactParams(item.detail);
  const dur = formatTraceClock(item.durationMs);
  const title = item.detail || item.text;
  return (
    <div className="msg-trace-op" title={title}>
      <span className="msg-trace-op-icon" aria-hidden="true">{item.icon || '🔍'}</span>
      <div className="msg-trace-op-body">
        <div className="msg-trace-op-name">{name}</div>
        {params ? <div className="msg-trace-op-params">{params}</div> : null}
      </div>
      {dur ? <span className="msg-trace-op-dur">{dur}</span> : null}
    </div>
  );
}

function AssistantTrace({ events, fallbackLines = [], live = false }) {
  const source = visibleEvents(events?.length ? events : fallbackLines);
  const { items, reasoning, operations, latest } = classifyEvents(source);
  const [open, setOpen] = useState(false);
  const reasonN = reasoning.length;
  const opN = operations.length;
  const foldable = items.length > 1;
  const latestLine = latest ? (latest.collapsed || formatCollapsedHead(latest)) : '';
  const clock = formatTraceClock(totalDurationMs(items));
  const countBits = [`推理 ${reasonN}`, `操作 ${opN}`];
  if (clock) countBits.push(clock);

  if (!items.length && !latestLine) {
    if (!live) return null;
    return (
      <div className="msg-status-line">
        <WandIcon />
        <span>推理 · 分析中…</span>
      </div>
    );
  }

  const head = (
    <span className="trace-head">
      <span className="trace-latest">{latestLine}</span>
      <span className="trace-counts">{countBits.join(' · ')}</span>
    </span>
  );

  return (
    <div className="msg-trace">
      {foldable ? (
        <button
          type="button"
          className={`msg-trace-toggle${open ? ' open' : ''}`}
          title="展开全部步骤"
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
          {items.map((it, i) => (
            it.kind === 'op'
              ? <TraceOpRow key={`${it.kind}-${it.label || it.text}-${i}`} item={it} />
              : <TraceThinkRow key={`${it.kind}-${it.text}-${i}`} item={it} />
          ))}
        </div>
      )}
    </div>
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
}) {
  const [innerDraft, setInnerDraft] = useState('');
  const draft = draftProp !== undefined ? draftProp : innerDraft;
  const setDraft = onDraftChange || setInnerDraft;
  const listRef = useRef(null);

  useEffect(() => {
    if (!listRef.current) return;
    listRef.current.scrollTop = listRef.current.scrollHeight;
  }, [messages, statusLines, diagnosing]);

  const submit = (text, attachments) => {
    onSend(text, attachments);
    setDraft('');
  };

  return (
    <div className="chat-stream">
      <div className="chat-messages" ref={listRef}>
        {messages.length === 0 && !diagnosing && (
          <div className="empty-state">
            <div className="empty-title">开始一次拆解</div>
            <div>输入股票或基金代码，myfund 会给出分段解读报告。</div>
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
                const clar = extractClarification(m);
                const answered = messages.slice(i + 1).some((x) => x.role === 'user');
                if (!clar) return null;
                return (
                  <ClarificationCard
                    clarification={clar}
                    disabled={disabled || answered}
                    onReply={submit}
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
            disabled={disabled}
            model={model}
            onModelChange={onModelChange}
          />
        </div>
      )}
    </div>
  );
}
