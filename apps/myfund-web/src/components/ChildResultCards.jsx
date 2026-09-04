import { useEffect, useId, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import {
  CHILD_CONFIDENCE_KEYS,
  CHILD_PARTIAL_HINT_KEY,
  CHILD_STATUS_KEYS,
  CHILD_SPINNER_CLASS,
  childResultCardView,
  childResultDataStatusText,
  childResultTokenTotal,
  isChildResultPartial,
  isChildResultRunning,
  isChildResultWarning,
  reduceChildResultModal,
  shouldRenderChildResultCards,
} from '../lib/childResultCard.js';
import { formatTraceClock } from '../lib/traceTiming.js';
import { useTranslation } from '../lib/i18n.js';

function statusLabel(status, t) {
  return t(CHILD_STATUS_KEYS[status] || CHILD_STATUS_KEYS.partial);
}

function confidenceLabel(confidence, t) {
  return t('chat.childConfidence', {
    value: t(CHILD_CONFIDENCE_KEYS[confidence] || CHILD_CONFIDENCE_KEYS.low),
  });
}

function ChildResultDetailModal({ card, onClose }) {
  const { t } = useTranslation();
  const titleId = useId();
  const duration = formatTraceClock(card.duration_ms);
  const tokenTotal = childResultTokenTotal(card);
  const dataStatusText = childResultDataStatusText(card);
  const warning = isChildResultWarning(card.status);
  const showPartialHint = isChildResultPartial(card.status);

  useEffect(() => {
    const onKey = (event) => {
      if (event.key === 'Escape') onClose?.();
    };
    window.addEventListener('keydown', onKey);
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => {
      window.removeEventListener('keydown', onKey);
      document.body.style.overflow = previousOverflow;
    };
  }, [onClose]);

  return (
    <div
      className="modal-overlay child-result-overlay"
      data-testid="child-result-modal-overlay"
      onClick={onClose}
    >
      <div
        className={`modal-card child-result-modal is-${card.status}`}
        data-testid="child-result-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="modal-header child-result-modal-head">
          <div>
            <h2 className="modal-title" id={titleId}>{t('chat.childResultTitle')}</h2>
            <p className="child-result-modal-label">{card.child_label}</p>
          </div>
          <button
            type="button"
            className="modal-close child-result-modal-close"
            data-testid="child-result-modal-close"
            onClick={onClose}
            aria-label={t('chat.childResultClose')}
          >
            ×
          </button>
        </div>

        {card.objective_summary ? (
          <section className="child-result-modal-section">
            <h3>{t('chat.childObjective')}</h3>
            <p>{card.objective_summary}</p>
          </section>
        ) : null}

        <section className="child-result-modal-section">
          <h3>{t('chat.childFindings')}</h3>
          {card.key_findings?.length ? (
            <ol className="child-result-modal-findings">
              {card.key_findings.map((finding, index) => (
                <li key={`${index}-${finding}`}>
                  <div className="markdown-body child-result-finding-md">
                    <ReactMarkdown remarkPlugins={[remarkGfm]}>{finding}</ReactMarkdown>
                  </div>
                </li>
              ))}
            </ol>
          ) : (
            <p className="child-result-empty">{t('chat.childNoFindings')}</p>
          )}
        </section>

        {showPartialHint ? (
          <section className="child-result-modal-section is-hint" data-testid="child-result-partial-hint">
            <p>{t(CHILD_PARTIAL_HINT_KEY)}</p>
            {dataStatusText ? (
              <p className="child-result-data-reason">{dataStatusText}</p>
            ) : null}
          </section>
        ) : null}

        {warning && dataStatusText ? (
          <section className="child-result-modal-section is-warning">
            <h3>{t('chat.childDataStatus')}</h3>
            <p>{dataStatusText}</p>
          </section>
        ) : null}

        {card.evidence_note ? (
          <section className="child-result-modal-section">
            <h3>{t('chat.childEvidence')}</h3>
            <p>{card.evidence_note}</p>
          </section>
        ) : null}

        <div className="child-result-meta" aria-label={t('chat.childResultMeta')}>
          <span className={`child-result-status is-${card.status}`}>
            {statusLabel(card.status, t)}
          </span>
          <span>{confidenceLabel(card.confidence, t)}</span>
          <span>{t('chat.childDuration', { value: duration || '0s' })}</span>
          <span>{t('chat.childTools', { count: card.tool_calls?.length || 0 })}</span>
          <span>{t('chat.childTokens', { count: tokenTotal })}</span>
        </div>
      </div>
    </div>
  );
}

function ChildRunningCard({ card }) {
  const { t } = useTranslation();
  const view = childResultCardView(card);
  const summary = view.previewText;

  return (
    <article
      className={view.className}
      data-testid="child-result-card"
      data-child-status="running"
      data-child-running="true"
      aria-label={`${t('chat.childSubAgent')} ${card.child_label || ''}`.trim()}
      aria-busy="true"
    >
      <div className="child-result-running" data-testid="child-result-running">
        <span className={view.spinnerClassName || CHILD_SPINNER_CLASS} aria-hidden="true" />
        <span className="child-result-preview-main">
          <span className="child-result-preview-title">
            <span className="child-result-preview-label">{card.child_label}</span>
            <span className="child-result-status is-running">{t('chat.childStatusRunning')}</span>
          </span>
          {summary ? (
            <span className="child-result-preview-summary">{summary}</span>
          ) : null}
        </span>
      </div>
    </article>
  );
}

export function ChildResultCard({ card }) {
  const { t } = useTranslation();
  const [modal, setModal] = useState(() => ({ open: false }));
  if (isChildResultRunning(card.status)) {
    return <ChildRunningCard card={card} />;
  }
  const view = childResultCardView(card, modal);
  const preview = view.previewText || t('chat.childPreviewPlaceholder');
  const duration = formatTraceClock(card.duration_ms);

  const closeModal = () => setModal((prev) => reduceChildResultModal(prev, { type: 'close' }));

  return (
    <>
      <article
        className={view.className}
        data-testid="child-result-card"
        data-child-status={card.status}
        data-child-preview="true"
      >
        <button
          type="button"
          className="child-result-preview"
          data-testid="child-result-preview"
          aria-haspopup="dialog"
          aria-expanded={modal.open}
          onClick={() => setModal((prev) => reduceChildResultModal(prev, { type: 'preview-click' }))}
        >
          <span className="child-result-glyph" aria-hidden="true">✦</span>
          <span className="child-result-preview-main">
            <span className="child-result-preview-title">
              <span className="child-result-preview-label">{card.child_label}</span>
              {view.showPreviewStatus ? (
                <span className={`child-result-status is-${view.status}`}>
                  {statusLabel(view.status, t)}
                </span>
              ) : null}
            </span>
            <span className="child-result-preview-summary">{preview}</span>
          </span>
          <span className="child-result-preview-meta">
            <span>{confidenceLabel(card.confidence, t)}</span>
            <span>{t('chat.childDuration', { value: duration || '0s' })}</span>
            <span className="child-result-preview-hint">{t('chat.childPreviewHint')}</span>
          </span>
        </button>
      </article>
      {modal.open ? (
        <ChildResultDetailModal card={card} onClose={closeModal} />
      ) : null}
    </>
  );
}

export function ChildResultCards({ cards = [] }) {
  const { t } = useTranslation();
  if (!shouldRenderChildResultCards(cards)) return null;
  return (
    <div className="child-result-list" data-testid="child-result-list" aria-label={t('chat.childSubAgent')}>
      {cards.map((card, index) => (
        <ChildResultCard
          key={card.card_key || `${card.child_label}-${index}`}
          card={card}
        />
      ))}
    </div>
  );
}

export default ChildResultCards;
