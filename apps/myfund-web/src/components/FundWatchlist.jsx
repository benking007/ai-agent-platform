import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import AddSymbolModal from './AddSymbolModal.jsx';
import ConfirmDialog from './ConfirmDialog.jsx';
import { watchlistApi, watchlistFundsApi } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';

const POLL_MS = 3000;
const NAV_PAGE_CACHE_MS = 60000;
const EST_TIP_MAX_WIDTH = 280;
const A_SHARE_CLOSE_MINUTES = 15 * 60;

const NAV_SNAPSHOT_KEYS = [
  'nav',
  'nav_date',
  'unit_nav',
  'accum_nav',
  'change',
  'change_pct',
  'ret_3m',
  'ret_6m',
  'ret_12m',
];

function pickNavSnapshot(row) {
  const snap = {};
  NAV_SNAPSHOT_KEYS.forEach((key) => {
    snap[key] = row?.[key];
  });
  return snap;
}

function rowCacheKey(row) {
  return String(row?.code || row?.symbol || row?.id || '');
}

const BREAKDOWN_KEYS = [
  ['top10', 'watchlist.estTop10'],
  ['industry', 'watchlist.estIndustry'],
  ['market_adj', 'watchlist.estMarketAdj'],
  ['bond', 'watchlist.estBond'],
  ['cash', 'watchlist.estCash'],
  ['fx', 'watchlist.estFx'],
];

function fmtNum(n, max = 2, language = 'zh') {
  if (n == null || n === '' || Number.isNaN(Number(n))) return '—';
  return Number(n).toLocaleString(language === 'en' ? 'en-US' : 'zh-CN', {
    minimumFractionDigits: 0,
    maximumFractionDigits: max,
  });
}

function isFiniteNumber(n) {
  return n != null && n !== '' && Number.isFinite(Number(n));
}

function fmtSignedPct(n) {
  if (!isFiniteNumber(n)) return '—';
  const x = Number(n);
  const sign = x > 0 ? '+' : '';
  return `${sign}${x.toFixed(2)}%`;
}

function fmtSignedBias(n) {
  const x = Number(n);
  const sign = x > 0 ? '+' : '';
  return `${sign}${x.toFixed(2)}`;
}

function fmtConfidence(n) {
  const x = Number(n);
  if (x >= 0 && x <= 1) return `${Math.round(x * 100)}%`;
  return x.toFixed(2);
}

function todayYmd(now = new Date()) {
  const y = now.getFullYear();
  const m = String(now.getMonth() + 1).padStart(2, '0');
  const d = String(now.getDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

/** 收盘后（>15:00）或 est_time 带非当日日期 → 需要时点提示 */
function isAfterCloseOrNotToday(estTime) {
  if (estTime == null || estTime === '') return false;
  const s = String(estTime).trim();
  const dateMatch = s.match(/(\d{4}-\d{2}-\d{2})/);
  if (dateMatch && dateMatch[1] !== todayYmd()) return true;
  const timeMatch = s.match(/(?:T|\s|^)(\d{1,2}):(\d{2})(?::\d{2})?/);
  if (!timeMatch) return false;
  const minutes = Number(timeMatch[1]) * 60 + Number(timeMatch[2]);
  return minutes > A_SHARE_CLOSE_MINUTES;
}

function resolveEstNote(est, t) {
  const extra = typeof est?.extra_note === 'string' ? est.extra_note.trim() : '';
  if (extra) return extra;
  if (isAfterCloseOrNotToday(est?.est_time)) return t('watchlist.estNoteAfterClose');
  return '';
}

function chgClass(n) {
  if (n == null || n === '' || Number.isNaN(Number(n))) return '';
  return Number(n) >= 0 ? 'wl-up' : 'wl-down';
}

function strategyLabel(strategy, t) {
  if (!strategy) return '';
  const key = `watchlist.strategy.${strategy}`;
  const label = t(key);
  return label === key ? strategy : label;
}

function MoreDots() {
  return (
    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
      <circle cx="3.5" cy="8" r="1.25" fill="currentColor" />
      <circle cx="8" cy="8" r="1.25" fill="currentColor" />
      <circle cx="12.5" cy="8" r="1.25" fill="currentColor" />
    </svg>
  );
}

function PortalMenu({ anchorEl, align = 'left', children }) {
  const [pos, setPos] = useState({ top: 0, left: 0 });
  useLayoutEffect(() => {
    if (!anchorEl) return undefined;
    const place = () => {
      const rect = anchorEl.getBoundingClientRect();
      const width = Math.max(180, rect.width);
      let left = align === 'right' ? rect.right - width : rect.left;
      left = Math.max(8, Math.min(left, window.innerWidth - width - 8));
      setPos({ top: rect.bottom + 6, left });
    };
    place();
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
    return () => {
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', place, true);
    };
  }, [anchorEl, align]);
  if (!anchorEl) return null;
  return createPortal(
    <div
      className={`wl-menu${align === 'right' ? ' right' : ''}`}
      style={{ position: 'fixed', top: pos.top, left: pos.left, zIndex: 80 }}
      onClick={(e) => e.stopPropagation()}
    >
      {children}
    </div>,
    document.body,
  );
}

function EstimateHover({ est, t }) {
  const anchorRef = useRef(null);
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const [tipPos, setTipPos] = useState({ top: 0, left: 0 });
  const tipVisible = hovered || focused;

  useLayoutEffect(() => {
    if (!tipVisible || !anchorRef.current) return undefined;
    const place = () => {
      const rect = anchorRef.current?.getBoundingClientRect();
      if (!rect) return;
      const left = Math.max(8, Math.min(rect.left, window.innerWidth - EST_TIP_MAX_WIDTH - 8));
      setTipPos({ top: rect.bottom + 8, left });
    };
    place();
    window.addEventListener('resize', place);
    window.addEventListener('scroll', place, true);
    return () => {
      window.removeEventListener('resize', place);
      window.removeEventListener('scroll', place, true);
    };
  }, [tipVisible]);

  if (!est || est.est_change_pct == null) {
    const reason = est?.error || est?.reason || t('watchlist.estimateUnavailable');
    return (
      <span className="wl-est-empty" title={reason}>
        —
      </span>
    );
  }
  const pct = Number(est.est_change_pct);
  const breakdown = est.breakdown && typeof est.breakdown === 'object' ? est.breakdown : {};
  const rows = BREAKDOWN_KEYS.filter(([key]) => breakdown[key] != null);
  const disclaimer = est.disclaimer || t('watchlist.estimateDisclaimer');
  const hasBias = isFiniteNumber(est.bias);
  const biasLabel = hasBias
    ? t('watchlist.estBias', { value: `${fmtSignedBias(est.bias)}pct` })
    : t('watchlist.estBiasNone');
  const timeNote = resolveEstNote(est, t);
  return (
    <>
      <div
        ref={anchorRef}
        className="wl-est"
        tabIndex={0}
        onMouseEnter={() => setHovered(true)}
        onMouseLeave={() => setHovered(false)}
        onFocus={() => setFocused(true)}
        onBlur={() => setFocused(false)}
      >
        <div className="wl-est-head">
          <div className={`wl-chg ${chgClass(pct)}`}>{fmtSignedPct(pct)}</div>
          {hasBias && (
            <span className="wl-est-bias-mark" aria-hidden="true">
              ▍{fmtSignedBias(est.bias)}
            </span>
          )}
        </div>
        <div className="wl-est-time">{est.est_time || '—'}</div>
      </div>
      {tipVisible &&
        createPortal(
          <div
            className="wl-est-tip"
            role="tooltip"
            style={{
              position: 'fixed',
              top: tipPos.top,
              left: tipPos.left,
              maxWidth: EST_TIP_MAX_WIDTH,
              zIndex: 100,
            }}
          >
            <div className="wl-est-tip-title">{t('watchlist.estimateBreakdown')}</div>
            {est.strategy && (
              <div className="wl-est-row">
                <span>{t('watchlist.estimateStrategy')}</span>
                <strong>{strategyLabel(est.strategy, t)}</strong>
              </div>
            )}
            {isFiniteNumber(est.alpha) && (
              <div className="wl-est-row">
                <span>{t('watchlist.estimateAlpha')}</span>
                <strong>{Number(est.alpha).toFixed(2)}</strong>
              </div>
            )}
            {isFiniteNumber(est.confidence) && (
              <div className="wl-est-row">
                <span>{t('watchlist.estimateConfidence')}</span>
                <strong>{fmtConfidence(est.confidence)}</strong>
              </div>
            )}
            {est.est_time && (
              <div className="wl-est-row">
                <span>{t('watchlist.estimateTime')}</span>
                <strong>{est.est_time}</strong>
              </div>
            )}
            <div className="wl-est-row">
              <span>{t('watchlist.estBiasLabel')}</span>
              <strong>{biasLabel}</strong>
            </div>
            {rows.length > 0 && (
              <ul className="wl-est-list">
                {rows.map(([key, labelKey]) => (
                  <li key={key}>
                    <span>{t(labelKey)}</span>
                    <strong className={chgClass(breakdown[key])}>{fmtSignedPct(breakdown[key])}</strong>
                  </li>
                ))}
              </ul>
            )}
            <p className="wl-est-disclaimer">{disclaimer}</p>
            {timeNote ? <p className="wl-est-note">{timeNote}</p> : null}
          </div>,
          document.body,
        )}
    </>
  );
}

export default function FundWatchlist({ groupId, addOpen, onRequestAdd, onRequestClose, onCountChange }) {
  const { t, language } = useTranslation();
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [mock, setMock] = useState(false);
  const [menu, setMenu] = useState(null);
  const [confirm, setConfirm] = useState(null);
  const [toast, setToast] = useState('');
  const [flashMap, setFlashMap] = useState({}); // {rowKey: 'up'|'down'} 估算变化闪烁
  const [navPageCache, setNavPageCache] = useState({ at: 0, byKey: {} });
  const prevEstRef = useRef({});
  const navPageCacheRef = useRef(navPageCache);
  navPageCacheRef.current = navPageCache;

  // 行情底色条：与上一轮次对比，估算涨→红底渐隐、跌→绿底渐隐
  useEffect(() => {
    const next = {};
    (items || []).forEach((it) => {
      const key = String(it.code || it.symbol || it.id);
      const cur = it.est && it.est.est_change_pct != null ? Number(it.est.est_change_pct) : null;
      const prev = prevEstRef.current[key];
      if (prev != null && cur != null && cur !== prev) {
        next[key] = cur > prev ? 'up' : 'down';
      }
      prevEstRef.current[key] = cur;
    });
    const keys = Object.keys(next);
    if (!keys.length) return undefined;
    setFlashMap((m) => ({ ...m, ...next }));
    const timer = window.setTimeout(() => {
      setFlashMap((m) => {
        const n = { ...m };
        keys.forEach((k) => delete n[k]);
        return n;
      });
    }, 2200);
    return () => window.clearTimeout(timer);
  }, [items]);

  const showToast = (msg) => {
    setToast(msg);
    window.setTimeout(() => setToast(''), 2400);
  };

  const loadFunds = useCallback(
    async ({ silent = false } = {}) => {
      if (!silent) {
        setLoading(true);
        setError('');
      }
      try {
        const data = await watchlistFundsApi.list(groupId);
        const next = Array.isArray(data?.items) ? data.items : [];
        const now = Date.now();
        const cache = navPageCacheRef.current;
        const useNavCache = silent && cache.at > 0 && now - cache.at < NAV_PAGE_CACHE_MS;
        let display = next;
        if (useNavCache) {
          display = next.map((row) => {
            const snap = cache.byKey[rowCacheKey(row)];
            return snap ? { ...row, ...snap } : row;
          });
        } else {
          const byKey = {};
          next.forEach((row) => {
            const key = rowCacheKey(row);
            if (key) byKey[key] = pickNavSnapshot(row);
          });
          const nextCache = { at: now, byKey };
          navPageCacheRef.current = nextCache;
          setNavPageCache(nextCache);
        }
        setItems(display);
        onCountChange?.(display.length);
        setMock(!!data?.mock);
        setError('');
      } catch (err) {
        if (!silent) {
          setError(err.message || t('watchlist.fundsLoadFailed'));
          setItems([]);
        }
      } finally {
        if (!silent) setLoading(false);
      }
    },
    [groupId, t],
  );

  useEffect(() => {
    loadFunds();
  }, [loadFunds]);

  useEffect(() => {
    const timer = window.setInterval(() => {
      loadFunds({ silent: true });
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [loadFunds]);

  useEffect(() => {
    if (!menu) return undefined;
    const onDoc = () => setMenu(null);
    const t = window.setTimeout(() => document.addEventListener('click', onDoc), 0);
    return () => {
      window.clearTimeout(t);
      document.removeEventListener('click', onDoc);
    };
  }, [menu]);

  const handleAdd = async (payload) => {
    await watchlistApi.add({ ...payload, type: 'fund', group_id: groupId });
    await loadFunds();
    showToast(t('watchlist.fundAdded', { symbol: payload.symbol, name: payload.name || '' }).trim());
  };

  const removeItem = async (row) => {
    if (row.id != null && !String(row.id).startsWith('mock-')) {
      await watchlistApi.remove(row.id);
    }
    await loadFunds();
    showToast(t('watchlist.fundRemoved', { symbol: row.code || row.symbol }));
  };

  const headers = [
    t('watchlist.fundCode'),
    t('watchlist.latestNav'),
    t('watchlist.dayChange'),
    t('watchlist.navEstimate'),
    t('watchlist.ret3m'),
    t('watchlist.ret6m'),
    t('watchlist.ret12m'),
    t('watchlist.action'),
  ];

  return (
    <>
      {mock && <div className="wl-mock-note">{t('watchlist.fundsMockHint')}</div>}

      <div className="wl-table-card">
        {error && (
          <div className="wl-error">
            {error}
            <div style={{ marginTop: 12 }}>
              <button type="button" className="btn-secondary" onClick={() => loadFunds()}>
                {t('watchlist.retry')}
              </button>
            </div>
          </div>
        )}

        {!error && loading && items.length === 0 && (
          <table className="wl-table wl-fund-table">
            <thead>
              <tr>
                {headers.map((h) => (
                  <th key={h}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {[1, 2, 3, 4].map((i) => (
                <tr key={i}>
                  {Array.from({ length: 8 }).map((_, j) => (
                    <td key={j}>
                      <div className="wl-skel" style={{ width: j === 0 ? 88 : 64 }} />
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        )}

        {!error && !loading && items.length === 0 && (
          <div className="wl-empty">
            <button type="button" className="btn-primary" onClick={onRequestAdd}>
              + {t('watchlist.addFund')}
            </button>
          </div>
        )}

        {!error && items.length > 0 && (
          <table className="wl-table wl-fund-table">
            <thead>
              <tr>
                {headers.map((h) => (
                  <th key={h}>{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {items.map((row) => {
                const code = row.code || row.symbol;
                const up = Number(row.change_pct ?? row.change ?? 0) >= 0;
                const chgAmt = row.change == null ? '' : `${up ? '+' : ''}${fmtNum(row.change, 4, language)}`;
                const pct = row.change_pct == null ? '' : fmtSignedPct(row.change_pct);
                return (
                  <tr key={row.id || code}>
                    <td>
                      <div className="wl-code">{code}</div>
                      <div className="wl-name">{row.name || '—'}</div>
                    </td>
                    <td>
                      <div className={`wl-px${flashMap[code] ? ` wl-flash-${flashMap[code]}` : ''}`}>{row.nav == null ? '—' : fmtNum(row.nav, 4, language)}</div>
                      <div className="wl-name">{row.nav_date || '—'}</div>
                    </td>
                    <td>
                      {row.change == null && row.change_pct == null ? (
                        '—'
                      ) : (
                        <span className={`wl-chg ${up ? 'wl-up' : 'wl-down'}${flashMap[code] ? ` wl-flash-${flashMap[code]}` : ''}`}>
                          {up ? '↑' : '↓'} {chgAmt}
                          {pct ? ` (${pct})` : ''}
                        </span>
                      )}
                    </td>
                    <td className={flashMap[code] ? `wl-flash-${flashMap[code]}` : ''}>
                      <EstimateHover est={row.est} t={t} />
                    </td>
                    <td>
                      <span className={`wl-chg ${chgClass(row.ret_3m)}`}>{fmtSignedPct(row.ret_3m)}</span>
                    </td>
                    <td>
                      <span className={`wl-chg ${chgClass(row.ret_6m)}`}>{fmtSignedPct(row.ret_6m)}</span>
                    </td>
                    <td>
                      <span className={`wl-chg ${chgClass(row.ret_12m)}`}>{fmtSignedPct(row.ret_12m)}</span>
                    </td>
                    <td>
                      <div className="wl-pop">
                        <button
                          type="button"
                          className="wl-more"
                          aria-label={`${t('watchlist.action')} ${code}`}
                          onClick={(e) => {
                            e.stopPropagation();
                            const id = `fund-${row.id || code}`;
                            setMenu(menu?.id === id ? null : { id, el: e.currentTarget, align: 'right' });
                          }}
                        >
                          <MoreDots />
                        </button>
                        {menu?.id === `fund-${row.id || code}` && (
                          <PortalMenu anchorEl={menu.el} align="right">
                            <button
                              type="button"
                              onClick={() => {
                                setMenu(null);
                                setConfirm({
                                  title: t('watchlist.removeFund'),
                                  message: t('watchlist.removeFundConfirm', { code, name: row.name || '' }),
                                  onConfirm: () => removeItem(row),
                                });
                              }}
                            >
                              {t('watchlist.removeFund')}
                            </button>
                          </PortalMenu>
                        )}
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        )}
      </div>

      <AddSymbolModal open={addOpen} type="fund" onClose={onRequestClose} onAdd={handleAdd} />

      <ConfirmDialog
        open={!!confirm}
        title={confirm?.title || t('common.confirm')}
        message={confirm?.message || ''}
        onClose={() => setConfirm(null)}
        onConfirm={confirm?.onConfirm || (async () => {})}
      />

      {toast && <div className="wl-toast">{toast}</div>}
    </>
  );
}
