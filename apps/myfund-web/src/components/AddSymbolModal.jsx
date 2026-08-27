import { useEffect, useState } from 'react';
import { searchLocalApi } from '../api/client.js';
import '../styles/watchlist.css';

const TYPE_LABEL = {
  stock: '股票',
  fund: '基金',
  hk: '港股',
  us: '美股',
};

export function typeBadge(type, market) {
  const t = String(type || '').toLowerCase();
  if (TYPE_LABEL[t]) return TYPE_LABEL[t];
  const m = String(market || '').toLowerCase();
  if (m === 'hk' || m === 'hkex') return '港股';
  if (m === 'us' || m === 'nasdaq' || m === 'nyse') return '美股';
  if (t === 'etf' || m === 'fund') return '基金';
  return type || '股票';
}

function SearchIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <circle cx="11" cy="11" r="6.5" stroke="currentColor" strokeWidth="1.6" />
      <path d="M16 16.5L21 21" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
    </svg>
  );
}

export default function AddSymbolModal({ open, onClose, onAdd }) {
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
        const data = await searchLocalApi.search(q, 10);
        setResults(Array.isArray(data?.items) ? data.items : []);
        setSearchError('');
      } catch (err) {
        setResults([]);
        const status = err?.status;
        if (status === 401) {
          setSearchError(err.message || '登录已失效，请重新登录');
        } else if (status === 0) {
          setSearchError(err.message || '网络请求失败');
        } else {
          setSearchError(err.message || '搜索失败，请稍后重试');
        }
      } finally {
        setSearching(false);
      }
    }, 300);
    return () => clearTimeout(t);
  }, [query, open]);

  if (!open) return null;

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!picked) return;
    setError('');
    setSubmitting(true);
    try {
      await onAdd({
        symbol: picked.code,
        name: picked.name || '',
        type: picked.type || 'stock',
        market: picked.market || '',
        exchange: picked.exchange || '',
      });
      onClose();
    } catch (err) {
      setError(err.message || '添加失败，请稍后再试');
      setSubmitting(false);
    }
  };

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-card wl-add-modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <div>
            <h2 className="modal-title">添加股票</h2>
          </div>
          <button className="wl-close-circle" onClick={onClose} aria-label="关闭" type="button">
            ×
          </button>
        </div>
        <p className="modal-desc">将股票代码保存到当前列表。</p>

        {error && <div className="auth-error">{error}</div>}

        <form onSubmit={handleSubmit}>
          <label className="field-label" htmlFor="wl-symbol-input">
            股票代码
          </label>
          <div className="wl-search-wrap">
            <input
              id="wl-symbol-input"
              className="input wl-search-input"
              placeholder="输入代码或名称"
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
                <li className="wl-suggest-empty">搜索中…</li>
              )}
              {!searching && searchError && (
                <li className="wl-suggest-empty">{searchError}</li>
              )}
              {!searching && !searchError && results.length === 0 && (
                <li className="wl-suggest-empty">没有匹配的标的</li>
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
                        <span className="wl-type-badge">{typeBadge(s.type, s.market)}</span>
                        <span className="wl-exch">{s.exchange || s.market || ''}</span>
                      </div>
                      <div className="wl-suggest-name">{s.name || '—'}</div>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}

          <p className="modal-help">
            搜索并选择支持的 A 股、港股、美股或 ETF/ADR/OTC 标的。
          </p>

          <div className="modal-actions">
            <button type="button" className="btn-secondary" onClick={onClose} disabled={submitting}>
              取消
            </button>
            <button type="submit" className="btn-primary" disabled={!picked || submitting}>
              {submitting ? '添加中…' : '添加股票'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
