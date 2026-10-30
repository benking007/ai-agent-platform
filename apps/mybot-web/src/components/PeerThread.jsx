import ErrorNotice from './ErrorNotice.jsx';
import { useEffect, useState } from 'react';
import { mybotsApi } from '../api.js';
import { useTranslation } from './PreferencesProvider.jsx';
import { localizeChrome } from '../lib/i18n.js';
import { BotMarkdown } from '../lib/markdown.jsx';
import { normalizePeerThread, peerThreadLabel } from '../lib/peerThread.js';
import { isFormalInvestSessionId } from '../lib/shareSession.js';

function DocIcon() {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" aria-hidden="true">
      <rect x="3.5" y="2.5" width="17" height="19" rx="3" fill="var(--doc-paper)" stroke="var(--doc-stroke)" />
      <path d="M14 2.8v5.2h5" fill="none" stroke="var(--doc-stroke)" strokeWidth="1.2" />
      <rect x="7.2" y="13.2" width="2.1" height="5" rx="0.6" fill="#f5a524" />
      <rect x="10.6" y="11" width="2.1" height="7.2" rx="0.6" fill="#3b82f6" />
      <rect x="14" y="14.4" width="2.1" height="3.8" rx="0.6" fill="#22a06b" />
    </svg>
  );
}

function ReportLink({ reader, shareSessionId, onOpen }) {
  const { t, language } = useTranslation();
  const toc = Array.isArray(reader.toc) ? reader.toc : [];
  const title = localizeChrome(reader.title, language) || t('chat.page');
  return (
    <button
      type="button"
      className="page-card"
      onClick={() => onOpen({
        reader,
        shareSessionId: shareSessionId || '',
        shareMessages: [],
      })}
      aria-label={t('chat.openPage', { title })}
    >
      <h3 className="page-card-title">{title}</h3>
      {reader.excerpt ? <p className="page-card-excerpt">{reader.excerpt}</p> : null}
      {toc.length ? (
        <div className="page-card-toc">
          <p className="page-card-toc-kicker">{t('chat.onThisPage')}</p>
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
          <span className="page-card-foot-title">{title}</span>
          <span className="page-card-foot-sub">{t('chat.page')}</span>
        </span>
      </div>
    </button>
  );
}

function PeerBubble({ text, bots, onOpenBot }) {
  if (!text) return null;
  return (
    <div className="bubble bot">
      <BotMarkdown text={text} bots={bots} onOpenBot={onOpenBot} />
    </div>
  );
}

export function PeerThreadSheet({
  bot,
  bots = null,
  thread,
  loading = false,
  error = '',
  onRetry,
  onClose,
  onOpenReader,
  onOpenBot,
}) {
  const { t, language } = useTranslation();
  const agent = thread?.agent || {};
  const agentName = agent.name || t('chat.assistant');
  const botName = bot?.name || 'Bot';
  const title = `${botName} ↔ ${agentName}`;
  const messages = Array.isArray(thread?.messages) ? thread.messages : [];
  const shareSessionId = isFormalInvestSessionId(thread?.session_id) ? thread.session_id : '';
  return (
    <section className="peer-pane" aria-label={title}>
      <header className="peer-top">
        <div className="peer-title">
          <strong>{botName}</strong>
          <span className="peer-swap" aria-hidden="true">↔</span>
          <strong>{agentName}</strong>
        </div>
      </header>
      <div className="peer-stream">
        {loading && !error ? <p className="peer-status">{t('chat.openingThread')}</p> : null}
        {error ? <ErrorNotice error={error} onRetry={onRetry} pending={loading} variant={messages.length ? 'inline' : 'empty'} /> : null}
        {!loading && !error && messages.length === 0 ? (
          <p className="peer-status">{t('chat.emptyThread')}</p>
        ) : null}
        {messages.map((message) => {
          if (message.kind === 'failed') {
            return (
              <div key={message.id} className="peer-failed" data-kind="failed">
                <ErrorNotice error={message.text} />
              </div>
            );
          }
          const fromAgent = message.role === 'agent';
          return (
            <article
              key={message.id}
              className={`peer-turn ${fromAgent ? 'agent' : 'bot'}`}
              data-kind={message.kind}
              aria-label={peerThreadLabel(message) || undefined}
            >
              {message.text ? (
                <PeerBubble text={message.text} bots={bots} onOpenBot={onOpenBot} />
              ) : null}
              {message.reader ? (
                <ReportLink
                  reader={message.reader}
                  shareSessionId={shareSessionId}
                  onOpen={onOpenReader}
                />
              ) : null}
            </article>
          );
        })}
      </div>
      {/* continuable 预留：本轮不放 composer，不能在对话流里继续追问同一 ExpertCall。 */}
      <footer className="peer-foot">
        <button type="button" className="peer-close" aria-label={t('chat.closeThread')} onClick={onClose}>
          {t('chat.closeThread')}
        </button>
      </footer>
    </section>
  );
}

export default function PeerThread({ botId, bot, bots = null, delivery, onClose, onOpenReader, onOpenBot }) {
  const { t } = useTranslation();
  const callId = String(delivery?.call_id || '').trim();
  const [loading, setLoading] = useState(Boolean(callId));
  const [error, setError] = useState(callId ? '' : t('peer.noRecord'));
  const [thread, setThread] = useState(null);
  const [loadAttempt, setLoadAttempt] = useState(0);

  useEffect(() => {
    if (!botId || !callId) {
      setLoading(false);
      setThread(null);
      setError(t('peer.noRecord'));
      return undefined;
    }
    let cancelled = false;
    setLoading(true);
    mybotsApi.peerThread(botId, callId)
      .then((payload) => {
        if (cancelled) return;
        const next = normalizePeerThread(payload);
        if (!next) {
          setThread(null);
          setError(t('peer.notReady'));
          return;
        }
        setThread(next);
        setError('');
      })
      .catch((err) => {
        if (cancelled) return;
        setThread(null);
        setError(err);
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [botId, callId, delivery?.status, delivery?.direction, t, loadAttempt]);

  return (
    <PeerThreadSheet
      bot={bot}
      bots={bots}
      thread={thread}
      loading={loading}
      error={error}
      onRetry={botId && callId ? () => setLoadAttempt((value) => value + 1) : undefined}
      onClose={onClose}
      onOpenReader={onOpenReader}
      onOpenBot={onOpenBot}
    />
  );
}
