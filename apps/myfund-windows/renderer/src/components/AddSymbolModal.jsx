import { useEffect, useState } from 'react';
import { searchLocalApi } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';
import '../styles/watchlist.css';

const TYPE_LABEL_KEY = {
  metal: 'watchlist.metal',
  stock: 'watchlist.stock',
  fund: 'watchlist.fund',
  hk: 'watchlist.hk',
  us: 'watchlist.us',
};

export function typeBadge(type, market, translateLabel) {
  const t = String(type || '').toLowerCase();
  const label = (key, fallback) => translateLabel ? translateLabel(key) : fallback;
  if (TYPE_LABEL_KEY[t]) return label(TYPE_LABEL_KEY[t], t);
  const m = String(market || '').toLowerCase();
  if (m === 'hk' || m === 'hkex') return label('watchlist.hk', '港股');
  if (m === 'us' || m === 'nasdaq' || m === 'nyse') return label('watchlist.us', '美股');
  if (t === 'etf' || m === 'fund') return label('watchlist.fund', '基金');
  return type || label('watchlist.stock', '股票');
}

function SearchIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <circle cx="11" cy="11" r="6.5" stroke="currentColor" strokeWidth="1.6" />
      <path d="M16 16.5L21 21" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
    </svg>
  );
}

function isFundCode(value) {
  return /^\d{6}$/.test(String(value || '').trim());
}

export default function AddSymbolModal({ open, onClose, onAdd, type }) {
  const { t } = useTranslation();
  const isFund = type === 'fund';
  const [query, setQuery] = useState('');
  const [picked, setPicked] = useState(null);
  const [results, setResults] = useState([]);
  const [searching, setSearching] = useState(false);
  const [error, setError] = useState('');
  const [searchError, setSearchError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (!open) return undefined;
    setQuery('');
    setPicked(null);
    setResults([]);
    setError('');
    setSearchError('');
    setSubmitting(false);
    setSearching(false);
    return undefined;
  }, [open]);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  useEffect(() => {
    if (!open) return undefined;
    const q = query.trim();
    if (!q) {
      setResults([]);
      setSearching(false);
      setSearchError('');
      return undefined;
    }
    setSearching(true);
    setSearchError('');
    const t = setTimeout(async () => {
      try {
        const data = await searchLocalApi.search(q, 10, isFund ? 'fund' : undefined);
        const items = Array.isArray(data?.items) ? data.items : [];
        setResults(isFund ? items.filter((s) => String(s.type || '').toLowerCase() === 'fund') : items);
        setSearchError('');
      } catch (err) {
        setResults([]);
        const status = err?.status;
        if (status === 401) {
          setSearchError(err.message || t('auth.sessionExpired'));
        } else if (status === 0) {
          setSearchError(err.message || t('common.networkError'));
        } else {
          setSearchError(err.message || t('watchlist.searchFailed'));
        }
      } finally {
        setSearching(false);
      }
    }, 300);
    return () => clearTimeout(t);
  }, [query, open, isFund]);

  if (!open) return null;

  const typedFund = isFund && !picked && isFundCode(query);
  const canSubmit = !!picked || typedFund;

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!canSubmit) return;
    setError('');
    setSubmitting(true);
    try {
      await onAdd({
        symbol: picked?.code || query.trim(),
        name: picked?.name || '',
        type: isFund ? 'fund' : (picked?.type || 'stock'),
        market: picked?.market || (isFund ? 'CN' : ''),
        exchange: picked?.exchange || '',
      });
      onClose();
    } catch (err) {
      setError(err.message || t('watchlist.addFailed'));
      setSubmitting(false);
    }
  };

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-card wl-add-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <div>
            <h2 className="modal-title">{isFund ? t('watchlist.addFund') : t('watchlist.addStock')}</h2>
          </div>
          <button className="wl-close-circle" onClick={onClose} aria-label={t('common.close')} type="button">
            ×
          </button>
        </div>
        <p className="modal-desc">{isFund ? t('watchlist.addFundHint') : t('watchlist.addStockHint')}</p>

        {error && <div className="auth-error">{error}</div>}

        <form onSubmit={handleSubmit}>
          <label className="field-label" htmlFor="wl-symbol-input">
            {isFund ? t('watchlist.fundCode') : t('watchlist.stockCode')}
          </label>
          <div className="wl-search-wrap">
            <input
              id="wl-symbol-input"
              className="input wl-search-input"
              placeholder={t('watchlist.symbolSearchPlaceholder')}
              value={query}
              onChange={(e) => {
                setQuery(e.target.value);
                setPicked(null);
              }}
              autoFocus
              disabled={submitting}
            />
            <span className="wl-search-icon">
              <SearchIcon />
            </span>
          </div>

          {query.trim() && (
            <ul className="wl-suggest">
              {searching && results.length === 0 && !searchError && (
                <li className="wl-suggest-empty">{t('common.loading')}</li>
              )}
              {!searching && searchError && (
                <li className="wl-suggest-empty">{searchError}</li>
              )}
              {!searching && !searchError && results.length === 0 && (
                <li className="wl-suggest-empty">{t('watchlist.noMatches')}</li>
              )}
              {results.map((s) => {
                const on = picked?.code === s.code && picked?.exchange === s.exchange;
                return (
                  <li key={`${s.code}-${s.exchange || s.market || ''}`}>
                    <button
                      type="button"
                      className={`wl-suggest-row${on ? ' on' : ''}`}
                      onClick={() => setPicked(s)}
                    >
                      <div className="wl-suggest-top">
                        <strong>{s.code}</strong>
                        <span className="wl-type-badge">{typeBadge(s.type, s.market, t)}</span>
                        <span className="wl-exch">{s.exchange || s.market || ''}</span>
                      </div>
                      <div className="wl-suggest-name">{s.name || '—'}</div>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}

          <p className="modal-help">{isFund ? t('watchlist.supportedFunds') : t('watchlist.supportedSymbols')}</p>

          <div className="modal-actions">
            <button type="button" className="btn-secondary" onClick={onClose} disabled={submitting}>
              {t('common.cancel')}
            </button>
            <button type="submit" className="btn-primary" disabled={!canSubmit || submitting}>
              {submitting ? t('watchlist.adding') : isFund ? t('watchlist.addFund') : t('watchlist.addStock')}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
