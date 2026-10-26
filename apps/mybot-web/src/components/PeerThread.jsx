import { useEffect, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { mybotsApi } from '../api.js';
import BotFace from './BotFace.jsx';
import { normalizePeerThread, peerThreadLabel } from '../lib/peerThread.js';

function DocIcon() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true">
      <path d="M7 3.8h7.2L19 8.6V20.2H7V3.8z" />
      <path d="M14.2 3.8V8.6H19" />
      <path d="M10 12.4h6M10 15.8h4.5" />
    </svg>
  );
}

function AgentMark({ icon, name }) {
  const [failed, setFailed] = useState(false);
  const mark = String(name || '?').slice(0, 1);
  if (icon && !failed) {
    return (
      <img
        src={icon}
        alt=""
        className="delivery-icon"
        onError={() => setFailed(true)}
      />
    );
  }
  return <span className="delivery-icon fallback" aria-hidden="true">{mark}</span>;
}

function ReportLink({ reader, onOpen }) {
  const toc = Array.isArray(reader.toc) ? reader.toc : [];
  return (
    <button
      type="button"
      className="page-card"
      onClick={() => onOpen(reader)}
      aria-label={`打开${reader.title || '研报'}`}
    >
      <h3 className="page-card-title">{reader.title}</h3>
      {reader.excerpt ? <p className="page-card-excerpt">{reader.excerpt}</p> : null}
      {toc.length ? (
        <div className="page-card-toc">
          <p className="page-card-toc-kicker">On this page</p>
          <ul>
            {toc.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        </div>
      ) : null}
      <div className="page-card-foot">
        <span className="page-card-doc">
          <DocIcon />
        </span>
        <span className="page-card-foot-copy">
          <span className="page-card-foot-title">{reader.title}</span>
          <span className="page-card-foot-sub">研报</span>
        </span>
      </div>
    </button>
  );
}

function PeerBubble({ text }) {
  if (!text) return null;
  return (
    <div className="bubble bot">
      <div className="markdown-body">
        <ReactMarkdown remarkPlugins={[remarkGfm]}>{text}</ReactMarkdown>
      </div>
    </div>
  );
}

export function PeerThreadSheet({
  bot,
  thread,
  loading = false,
  error = '',
  onClose,
  onOpenReader,
}) {
  const agent = thread?.agent || {};
  const agentName = agent.name || '助手';
  const botName = bot?.name || '';
  const messages = Array.isArray(thread?.messages) ? thread.messages : [];
  return (
    <div
      className="peer-shade"
      role="dialog"
      aria-modal="true"
      aria-label={`与${agentName}的对话`}
      onClick={onClose}
    >
      <div className="peer-sheet" onClick={(event) => event.stopPropagation()}>
        <header className="peer-top">
          <button type="button" className="icon-btn" aria-label="关闭对话" onClick={onClose}>
            ×
          </button>
          <div className="peer-heading">
            <strong>{agentName}</strong>
            <span>{botName ? `${botName} 与 ${agentName}` : '对话'} · 只读</span>
          </div>
        </header>
        <div className="peer-stream">
          {loading ? <p className="peer-status">正在打开对话</p> : null}
          {error ? <p className="error">{error}</p> : null}
          {!loading && !error && messages.length === 0 ? (
            <p className="peer-status">这条投递还没有可显示的往来</p>
          ) : null}
          {messages.map((message) => {
            if (message.kind === 'failed') {
              return (
                <p key={message.id} className="peer-failed" role="status" data-kind="failed">
                  {message.text}
                </p>
              );
            }
            const fromAgent = message.role === 'agent';
            const label = peerThreadLabel(message);
            return (
              <article
                key={message.id}
                className={`peer-turn ${fromAgent ? 'agent' : 'bot'}`}
                data-kind={message.kind}
              >
                <div className="peer-meta">
                  {fromAgent ? (
                    <AgentMark icon={agent.icon} name={agentName} />
                  ) : (
                    <BotFace bot={bot} name={botName} size="sm" animated={false} />
                  )}
                  <span>{label || (fromAgent ? agentName : botName)}</span>
                </div>
                {message.reader ? (
                  <ReportLink reader={message.reader} onOpen={onOpenReader} />
                ) : (
                  <PeerBubble text={message.text} />
                )}
              </article>
            );
          })}
        </div>
        {/* continuable 预留：本轮不放 composer，不能在对话流里继续追问同一 ExpertCall。 */}
        <p className="peer-readonly">本页只读</p>
      </div>
    </div>
  );
}

export default function PeerThread({ botId, bot, delivery, onClose, onOpenReader }) {
  const callId = String(delivery?.call_id || '').trim();
  const [loading, setLoading] = useState(Boolean(callId));
  const [error, setError] = useState(callId ? '' : '这条投递还没有对话记录');
  const [thread, setThread] = useState(null);

  useEffect(() => {
    if (!botId || !callId) {
      setLoading(false);
      setThread(null);
      setError('这条投递还没有对话记录');
      return undefined;
    }
    let cancelled = false;
    setLoading(true);
    setError('');
    mybotsApi.peerThread(botId, callId)
      .then((payload) => {
        if (cancelled) return;
        const next = normalizePeerThread(payload);
        if (!next) {
          setThread(null);
          setError('对话还没有准备好');
          return;
        }
        setThread(next);
      })
      .catch((err) => {
        if (cancelled) return;
        setThread(null);
        setError(err?.message || '对话打开失败');
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [botId, callId, delivery?.status, delivery?.direction]);

  return (
    <PeerThreadSheet
      bot={bot}
      thread={thread}
      loading={loading}
      error={error}
      onClose={onClose}
      onOpenReader={onOpenReader}
    />
  );
}
