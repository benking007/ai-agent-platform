import { useEffect, useId, useMemo, useRef, useState } from 'react';
import {
  FACTOR_PRESENTATION,
  factorBilingualLabels,
  filterFactorCatalog,
} from '../lib/factorComposer.js';
import { useTranslation } from '../lib/i18n.js';

function factorSummary(factor, t) {
  const key = FACTOR_PRESENTATION[factor.factor_key]?.summaryKey;
  return (key ? t(key) : '') || factor.description || t('chat.factorDescriptionFallback');
}

function factorUsage(factor, t) {
  const plain = typeof factor?.usage_plain === 'string' && factor.usage_plain.trim()
    ? factor.usage_plain.trim()
    : '';
  if (plain) return plain;
  const key = FACTOR_PRESENTATION[factor.factor_key]?.usageKey;
  return (key ? t(key) : '') || t('chat.factorUsageFallback');
}

export default function FactorPickerModal({ factors, onClose, onSelect }) {
  const { t, language } = useTranslation();
  const titleId = useId();
  const searchRef = useRef(null);
  const [query, setQuery] = useState('');
  const filteredFactors = useMemo(
    () => filterFactorCatalog(factors, query),
    [factors, query],
  );

  useEffect(() => {
    searchRef.current?.focus();
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    const handleKeyDown = (event) => {
      if (event.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('keydown', handleKeyDown);
      document.body.style.overflow = previousOverflow;
    };
  }, [onClose]);

  return (
    <div
      className="modal-overlay factor-picker-overlay"
      data-testid="factor-picker-overlay"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <section
        className="modal-card factor-picker-modal"
        data-testid="factor-picker-modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
      >
        <div className="modal-header factor-picker-head">
          <div>
            <h2 className="modal-title" id={titleId}>{t('chat.factorPickerTitle')}</h2>
            <span className="factor-picker-count">
              {t('chat.factorPickerCount', { shown: filteredFactors.length, total: factors.length })}
            </span>
          </div>
          <button type="button" className="modal-close" onClick={onClose} aria-label={t('common.close')}>×</button>
        </div>
        <p className="modal-desc factor-picker-desc">{t('chat.factorPickerDescription')}</p>
        <label className="factor-picker-search">
          <span className="sr-only">{t('chat.factorSearch')}</span>
          <input
            ref={searchRef}
            type="search"
            value={query}
            placeholder={t('chat.factorSearchPlaceholder')}
            onChange={(event) => setQuery(event.target.value)}
          />
        </label>
        <div className="factor-picker-list" role="listbox" aria-label={t('chat.factorPickerTitle')}>
          {filteredFactors.length ? filteredFactors.map((factor) => {
            const labels = factorBilingualLabels(factor, language);
            const description = labels.primaryDescription || factorSummary(factor, t);
            return (
              <button
                key={factor.factor_key}
                type="button"
                className="factor-picker-option"
                data-testid={`factor-picker-option-${factor.factor_key}`}
                role="option"
                aria-selected="false"
                onClick={() => onSelect(factor)}
              >
                <span className="factor-picker-option-head">
                  <span className="factor-picker-option-name">
                    {labels.primaryName}
                    {labels.secondaryName ? (
                      <span className="factor-picker-option-name-alt">{labels.secondaryName}</span>
                    ) : null}
                  </span>
                  <span className="factor-picker-option-key">#{factor.factor_key}</span>
                </span>
                <span className="factor-picker-option-description">{description}</span>
                <span className="factor-picker-usage">
                  <strong>{t('chat.factorUsageLabel')}</strong>
                  <span>{factorUsage(factor, t)}</span>
                </span>
              </button>
            );
          }) : (
            <p className="factor-picker-empty" data-testid="factor-picker-empty">
              {t('chat.factorSearchEmpty')}
            </p>
          )}
        </div>
      </section>
    </div>
  );
}
