import { formatTraceClock } from '../lib/traceTiming.js';
import { mergeSpecialistEvents, specialistWaitingCount } from '../lib/subagentLive.js';
import { useTranslation } from '../lib/i18n.js';
import '../styles/subagents.css';

const STATUS_KEYS = {
  queued: 'chat.subagentQueued',
  running: 'chat.subagentRunning',
  completed: 'chat.subagentCompleted',
  failed: 'chat.subagentFailed',
};

function StatusGlyph({ status }) {
  if (status === 'running' || status === 'queued') {
    return <span className="subagent-status-spinner" aria-hidden="true" />;
  }
  return <span className="subagent-status-glyph" aria-hidden="true">{status === 'failed' ? '!' : '✓'}</span>;
}

export default function SubagentStatusCards({ events = [], live = false }) {
  const { t } = useTranslation();
  const cards = mergeSpecialistEvents(events);
  const waiting = specialistWaitingCount(cards);
  if (!cards.length) return null;
  return (
    <section className="subagent-status-section" data-testid="subagent-status-section">
      <div className="subagent-status-head">
        <span>{t('chat.subagentSection')}</span>
        <span>{t('chat.subagentCount', { count: cards.length })}</span>
      </div>
      <div className="subagent-status-grid">
        {cards.map((card) => (
          <article
            key={card.key}
            className={`subagent-status-card is-${card.status}${card.resultStatus === 'partial' ? ' is-partial' : ''}`}
            data-subagent-name={card.name}
            data-subagent-status={card.status}
          >
            <StatusGlyph status={card.status} />
            <div className="subagent-status-body">
              <div className="subagent-status-title">
                <strong>{card.displayName || card.name}</strong>
                <span>{t(STATUS_KEYS[card.status] || STATUS_KEYS.queued)}</span>
              </div>
              {(card.description || card.summary) && (
                <p title={card.summary || card.description}>{card.summary || card.description}</p>
              )}
              {(card.durationMs > 0 || card.toolCalls.length > 0) && (
                <small>
                  {card.durationMs > 0 ? formatTraceClock(card.durationMs) : ''}
                  {card.durationMs > 0 && card.toolCalls.length > 0 ? ' · ' : ''}
                  {card.toolCalls.length > 0 ? t('chat.subagentToolsUsed', { count: card.toolCalls.length }) : ''}
                </small>
              )}
            </div>
          </article>
        ))}
      </div>
      {live && (
        <div className="subagent-main-wait" role="status" aria-live="polite">
          <span className="subagent-wait-dots" aria-hidden="true"><i /><i /><i /></span>
          <span>{waiting > 0
            ? t('chat.mainAgentWaiting', { count: waiting })
            : t('chat.mainAgentDrafting')}</span>
        </div>
      )}
    </section>
  );
}
