import { useEffect, useRef, useState } from 'react';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import ErrorNotice from '../../components/ErrorNotice.jsx';
import FeatureDialog from '../automations/components/FeatureDialog.jsx';
import { investmentApi, loadQuotes } from './api.js';
import useQuotePolling from './useQuotePolling.js';
import { useInstrumentDetails } from './InstrumentDetailsProvider.jsx';
import { formatQuoteTime } from '../../lib/instrumentDetail.js';
import { isFundItem, isInvestmentItem, formatChange, finiteNumber, formatPrice, marketLabel, usableSearchResults, watchlistKey, fundCodeFallback } from './utils.js';
import './styles.css';

export default function WatchlistDialog({ onClose, onChanged = () => {}, initialGroup, onGroupChange, initialItem }) {
  const { t, language } = useTranslation();
  const details = useInstrumentDetails();
  const [groups, setGroups] = useState(null);
  const [groupId, setGroupId] = useState(initialGroup);
  const [items, setItems] = useState([]);
  const [quotes, setQuotes] = useState({});
  const [tab, setTab] = useState('stocks');
  const [query, setQuery] = useState('');
  const [results, setResults] = useState([]);
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState(null);
  const [error, setError] = useState(null);
  const [quoteError, setQuoteError] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(null);
  const [revision, setRevision] = useState(0);
  const [groupAttempt, setGroupAttempt] = useState(0);
  const [newGroup, setNewGroup] = useState(false);
  const [groupName, setGroupName] = useState('');
  const [remove, setRemove] = useState(null);
  const located = useRef(null);
  const targetId = initialItem && typeof initialItem === 'object' ? initialItem.id : initialItem;
  const targetRow = useRef(null);

  useEffect(() => {
    if (loading || !targetId || String(located.current) === String(targetId)) return;
    const item = items.find((row) => String(row.id) === String(targetId));
    if (!item) return;
    const desired = isFundItem(item) ? 'funds' : 'stocks';
    if (tab !== desired) { setTab(desired); return; }
    if (targetRow.current) {
      located.current = targetId;
      targetRow.current.scrollIntoView({ block: 'center', behavior: 'instant' });
      targetRow.current.focus({ preventScroll: true });
    }
  }, [loading, items, tab, targetId]);

  useEffect(() => {
    const controller = new AbortController();
    investmentApi.groups(controller.signal).then((data) => {
      if (controller.signal.aborted) return;
      const next = data.groups || []; setGroups(next); setError(null);
      setGroupId((prev) => next.some((group) => String(group.id) === String(prev)) ? prev : next[0]?.id);
    }).catch((err) => { if (!controller.signal.aborted) { setError(err); setLoading(false); } });
    return () => controller.abort();
  }, [groupAttempt]);

  useEffect(() => {
    if (!groupId) return undefined;
    onGroupChange?.(groupId);
    const controller = new AbortController();
    setLoading(true); setError(null); setQuoteError(false); setQuotes({}); setItems([]);
    investmentApi.items(groupId, controller.signal).then((data) => {
      if (controller.signal.aborted) return;
      setItems((data.items || []).filter(isInvestmentItem)); setLoading(false);
    }).catch((err) => { if (!controller.signal.aborted) { setError(err); setLoading(false); } });
    return () => controller.abort();
  }, [groupId, revision, onGroupChange]);

  useQuotePolling(Boolean(groupId) && !details?.detailOpen && !loading && items.length > 0, `${groupId}:${revision}`, async (signal) => {
    const next = await loadQuotes(groupId, signal, items);
    if (signal.aborted) return;
    setQuotes((prev) => ({ ...prev, ...next.quotes }));
    setQuoteError(Boolean(next.error));
  });

  useEffect(() => {
    const controller = new AbortController();
    const text = query.trim();
    setResults([]); setSearchError(null);
    if (!text) { setSearching(false); return undefined; }
    setSearching(true);
    const timer = window.setTimeout(() => {
      investmentApi.search(text, tab === 'funds', controller.signal).then((data) => {
        if (!controller.signal.aborted) setResults(usableSearchResults(data.items, tab === 'funds', text));
      }).catch((err) => { if (!controller.signal.aborted) setSearchError(err); }).finally(() => { if (!controller.signal.aborted) setSearching(false); });
    }, 300);
    return () => { window.clearTimeout(timer); controller.abort(); };
  }, [query, tab]);

  function openDetail(item) {
    details?.openInstrument(item, { groupId, onAsk: onClose, onAdded: () => {
      onChanged();
      // Preserve the mounted modal, search, group and scroll position.
      investmentApi.items(groupId).then((data) => setItems((data.items || []).filter(isInvestmentItem))).catch(setError);
    } });
  }
  function changed() { onChanged(); setRevision((value) => value + 1); }
  async function add(item) {
    if (busy || !groupId) return;
    setBusy(item.code); setError(null);
    try {
      await investmentApi.add({ symbol: item.code, name: item.name || '', type: item.type, market: item.market || undefined, exchange: item.exchange || undefined, group_id: Number(groupId) });
      changed();
    } catch (err) { setError(err); }
    finally { setBusy(null); }
  }
  async function removeItem() {
    if (busy || !remove) return;
    setBusy(`remove-${remove.id}`); setError(null);
    try { await investmentApi.remove(remove.id); setRemove(null); changed(); }
    catch (err) { setError(err); setRemove(null); }
    finally { setBusy(null); }
  }
  async function createGroup(event) {
    event.preventDefault();
    if (busy || !groupName.trim()) return;
    setBusy('group'); setError(null);
    try {
      const next = await investmentApi.createGroup(groupName.trim());
      setGroups((prev) => [...(prev || []), next]); setGroupId(next.id); setNewGroup(false); setGroupName(''); onChanged();
    } catch (err) { setError(err); }
    finally { setBusy(null); }
  }
  const funds = tab === 'funds';
  const matches = fundCodeFallback(results, query, funds, searching);
  const rows = items.filter((item) => isFundItem(item) === funds);
  const existing = new Set(items.map(watchlistKey));
  return <>
    <FeatureDialog title={t('invest.watchlist')} onClose={onClose} busy={Boolean(busy)} className="investment-watchlist-dialog">
      <div className="investment-watchlist-controls">
        {error ? <ErrorNotice error={error} onRetry={() => groups ? setRevision((value) => value + 1) : setGroupAttempt((value) => value + 1)} /> : null}
        <div className="investment-watchlist-toolbar">
          <div className="investment-tabs" role="tablist" aria-label={t('invest.watchlist')}>{['stocks', 'funds'].map((value) => <button type="button" key={value} role="tab" aria-selected={tab === value} disabled={Boolean(busy)} onClick={() => { setTab(value); setQuery(''); }}>{t(`invest.${value}`)}</button>)}</div>
          <label className="investment-group"><span className="sr-only">{t('invest.group')}</span><select aria-label={t('invest.group')} value={groupId || ''} onChange={(event) => { setGroupId(event.target.value); setQuery(''); }} disabled={!groups || Boolean(busy)}>{(groups || []).map((group) => <option key={group.id} value={group.id}>{group.is_default && group.name === '默认' ? t('invest.defaultGroup') : group.name}</option>)}</select><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6" /></svg></label>
          <button type="button" className="investment-group-add" title={t('invest.newGroup')} aria-label={t('invest.newGroup')} onClick={() => setNewGroup((value) => !value)} disabled={Boolean(busy)}>＋</button>
        </div>
        {newGroup ? <form className="investment-new-group" onSubmit={createGroup}><input value={groupName} onChange={(event) => setGroupName(event.target.value)} maxLength={64} placeholder={t('invest.groupName')} aria-label={t('invest.groupName')} disabled={Boolean(busy)} /><button type="submit" className="btn-primary" disabled={Boolean(busy) || !groupName.trim()}>{t('invest.create')}</button><button type="button" className="btn-secondary" onClick={() => setNewGroup(false)} disabled={Boolean(busy)}>{t('invest.cancel')}</button></form> : null}
        <div className="investment-search"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true"><circle cx="10.5" cy="10.5" r="6.5" /><path d="m16 16 5 5" /></svg><input type="search" value={query} onChange={(event) => setQuery(event.target.value)} maxLength={64} placeholder={t(funds ? 'invest.searchFunds' : 'invest.searchStocks')} aria-label={t(funds ? 'invest.searchFunds' : 'invest.searchStocks')} disabled={!groupId || Boolean(busy)} /></div>
        {query.trim() ? <section className="investment-search-results" aria-live="polite">
          {searchError ? <ErrorNotice error={searchError} /> : null}
          {searching ? <p className="investment-intro">{t('invest.searching')}</p> : !matches.length ? <p className="investment-intro">{t('invest.noResults')}</p> : matches.map((item) => {
            const added = existing.has(watchlistKey(item));
            return <div className="investment-search-row" key={`${item.type}-${item.code}-${item.exchange || ''}`}><button type="button" className="investment-instrument instrument-instrument-link" onClick={() => openDetail(item)}><strong>{item.name || item.code}</strong><small>{item.code} · {marketLabel(item)}</small></button><button type="button" className={added ? 'btn-secondary' : 'btn-primary'} aria-label={`${t(added ? 'invest.added' : 'invest.add')} ${item.name || item.code}`} disabled={added || Boolean(busy)} onClick={() => add(item)}>{t(added ? 'invest.added' : busy === item.code ? 'invest.saving' : 'invest.add')}</button></div>;
          })}
        </section> : null}
      </div>
      <div className="investment-table-wrap" tabIndex={0} role="region" aria-label={t('invest.watchlist')}><table className="investment-table"><thead><tr><th>{t('invest.name')}</th><th>{t('invest.price')}</th><th>{t('invest.change')}</th><th><span className="sr-only">{t('invest.action')}</span></th></tr></thead><tbody>{loading ? <tr><td colSpan={4}><div className="investment-table-skeleton" role="status" aria-label={t('manage.loading')} /></td></tr> : !rows.length ? <tr><td colSpan={4}><div className="investment-empty"><p>{t(funds ? 'invest.emptyFunds' : 'invest.emptyStocks')}</p></div></td></tr> : rows.map((item) => {
        const quote = quotes[item.id]; const change = finiteNumber(quote?.change_pct);
        return <tr key={item.id} ref={String(item.id) === String(targetId) ? targetRow : null} tabIndex={String(item.id) === String(targetId) ? -1 : undefined} className={String(item.id) === String(targetId) ? 'investment-search-target' : undefined}><td><button type="button" className="investment-instrument instrument-instrument-link" onClick={() => openDetail(item)}><strong>{item.name || item.symbol}</strong><small>{item.symbol} · {marketLabel(item)}</small></button></td><td><span>{formatPrice(item, quote, language)}</span>{quote?.nav_date || quote?.as_of || quote?.updated_at ? <small className="investment-data-time">{formatQuoteTime(quote.nav_date || quote.as_of || quote.updated_at, { compact: true, language })}</small> : null}</td><td className={`investment-change${change > 0 ? ' up' : change < 0 ? ' down' : ''}`}>{formatChange(quote?.change_pct)}</td><td><button type="button" className="investment-remove" aria-label={`${t('invest.remove')} ${item.name || item.symbol}`} onClick={() => setRemove(item)} disabled={Boolean(busy)} title={t('invest.remove')}><span>{t('invest.remove')}</span><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M3 6h18M9 6V4h6v2M5 6l1 14h12l1-14M10 10v6M14 10v6" /></svg></button></td></tr>;
      })}</tbody></table></div>
      <p className="investment-quote-note">{quoteError ? <>{t('invest.quoteUnavailable')} </> : null}{t('invest.quoteNote')}</p>
    </FeatureDialog>
    {remove ? <FeatureDialog title={t('invest.confirmRemove')} busy={Boolean(busy)} onClose={() => setRemove(null)} actions={<><button type="button" className="btn-secondary" onClick={() => setRemove(null)} disabled={Boolean(busy)}>{t('invest.cancel')}</button><button type="button" className="btn-primary" onClick={removeItem} disabled={Boolean(busy)}>{t('invest.confirmRemove')}</button></>}><p>{t('invest.removeHint', { name: remove.name || remove.symbol })}</p></FeatureDialog> : null}
  </>;
}
