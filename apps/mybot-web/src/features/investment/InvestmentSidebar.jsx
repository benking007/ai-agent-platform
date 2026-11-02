import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import ErrorNotice from '../../components/ErrorNotice.jsx';
import LazyDialog from '../../components/LazyDialog.jsx';
import {
  investmentPreferencesLoadingShell,
  investmentWatchlistLoadingShell,
} from '../../components/lazyDialogShells.js';
import FeatureDialog from '../automations/components/FeatureDialog.jsx';
import PanelResizeHandle from '../../components/PanelResizeHandle.jsx';
import { investmentApi, loadQuotes } from './api.js';
import useQuotePolling from './useQuotePolling.js';
import { useInstrumentDetails } from './InstrumentDetailsProvider.jsx';
import { formatChange, formatPrice, finiteNumber, marketLabel, profileCount } from './utils.js';
import './styles.css';

const loadWatchlist = () => import('./WatchlistDialog.jsx');
const loadPreferences = () => import('./PreferencesDialog.jsx');

export function PanelIcon({ open = false }) {
  return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="3" /><path d="M15 4v16" /><path d={open ? 'm8 9 3 3-3 3' : 'm11 9-3 3 3 3'} /></svg>;
}

function HeartIcon() { return <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true"><path d="M20.8 5.6a5 5 0 0 0-7.1 0L12 7.3l-1.7-1.7a5 5 0 0 0-7.1 7.1L12 21l8.8-8.3a5 5 0 0 0 0-7.1Z" /></svg>; }

export function QuoteChange({ value }) {
  const number = finiteNumber(value);
  return <span className={`investment-change${number > 0 ? ' up' : number < 0 ? ' down' : ''}`}>{formatChange(value)}</span>;
}

export default function InvestmentSidebar({ open, onOpenChange, width, minWidth = 300, maxWidth = 530, onResize }) {
  const { t, language } = useTranslation();
  const details = useInstrumentDetails();
  const [compact, setCompact] = useState(() => window.matchMedia('(max-width: 720px)').matches);
  const [context, setContext] = useState(null);
  const [quotes, setQuotes] = useState({});
  const [error, setError] = useState(null);
  const [quoteError, setQuoteError] = useState(false);
  const [loading, setLoading] = useState(false);
  const [revision, setRevision] = useState(0);
  const [dialog, setDialog] = useState(null);
  const [activeGroup, setActiveGroup] = useState(null);
  const alive = useRef(true);
  const toggle = useRef(null);
  const collapse = useRef(null);
  const wasOpen = useRef(false);
  useEffect(() => {
    if (open && !compact) collapse.current?.focus({ preventScroll: true });
    if (!open && wasOpen.current) toggle.current?.focus({ preventScroll: true });
    wasOpen.current = open;
  }, [open, compact]);
  useEffect(() => { alive.current = true; return () => { alive.current = false; }; }, []);
  useEffect(() => {
    const media = window.matchMedia('(max-width: 720px)');
    const sync = () => setCompact(media.matches);
    media.addEventListener('change', sync);
    return () => media.removeEventListener('change', sync);
  }, []);

  const refresh = useCallback(() => setRevision((value) => value + 1), []);
  useEffect(() => {
    if (!open) return undefined;
    const controller = new AbortController();
    setLoading(true);
    investmentApi.context(controller.signal).then((data) => {
      if (controller.signal.aborted) return;
      setContext(data); setError(null); setLoading(false);
    }).catch((err) => { if (!controller.signal.aborted) { setError(err); setLoading(false); } });
    return () => controller.abort();
  }, [open, revision]);
  const quoteGroups = [...new Set((context?.watchlist || []).slice(0, 4).map((item) => item.group_id))];
  useQuotePolling(open && !dialog && !details?.detailOpen && !loading && quoteGroups.length > 0, JSON.stringify(quoteGroups), async (signal) => {
    const results = await Promise.all(quoteGroups.map((id) => loadQuotes(id, signal, (context?.watchlist || []).filter((item) => item.group_id === id))));
    if (signal.aborted) return;
    setQuotes((prev) => Object.assign({}, prev, ...results.map((result) => result.quotes)));
    setQuoteError(results.some((result) => Boolean(result.error)));
  });

  function close() { onOpenChange(false); }
  function updatedProfile(profile) { if (alive.current) { setContext((prev) => prev ? { ...prev, preferences: profile } : prev); refresh(); } }
  const count = profileCount(context?.preferences);
  const content = <>
    <section className="investment-section">
      <header className="investment-section-heading"><h2>{t('invest.watchlist')} {context ? <span className="investment-count">{context.total}</span> : null}</h2><button className="investment-text-button" type="button" onPointerEnter={() => { void loadWatchlist(); }} onClick={() => setDialog('watchlist')}>{t('invest.viewAll')} <span aria-hidden="true">↗</span></button></header>
      {error ? <ErrorNotice error={error} onRetry={refresh} pending={loading} /> : null}
      {!context && loading ? <div className="investment-skeleton" role="status" aria-label={t('manage.loading')}>{[1, 2, 3, 4].map((key) => <div key={key}><i /><i /></div>)}</div> : null}
      {context && !context.total ? <div className="investment-empty"><p>{t('invest.empty')}</p></div> : null}
      {context?.watchlist?.length ? <ul className="investment-preview-list">{context.watchlist.slice(0, 4).map((item) => <li key={item.id}>
        <button type="button" className="investment-instrument instrument-instrument-link" onClick={() => details?.openInstrument(item, { groupId: item.group_id, onAdded: refresh, onAsk: () => onOpenChange(false) })}><strong title={item.name || item.symbol}>{item.name || item.symbol}</strong><small>{item.symbol} · {marketLabel(item)}</small></button>
        <div className="investment-preview-quote"><QuoteChange value={quotes[item.id]?.change_pct} /><small>{formatPrice(item, quotes[item.id], language)}</small></div>
      </li>)}</ul> : null}
      <button type="button" className="investment-add" onPointerEnter={() => { void loadWatchlist(); }} onClick={() => setDialog('watchlist')}><span aria-hidden="true">＋</span>{t('invest.add')}</button>
      {context?.watchlist?.length ? <small className="investment-quote-note">{t(quoteError ? 'invest.quoteUnavailable' : 'invest.previewQuoteNote')}</small> : null}
    </section>
    <section className="investment-section investment-preference-card">
      <h2><HeartIcon />{t(count ? 'invest.preferences' : 'invest.preferenceLead')}</h2>
      <p>{t('invest.preferenceHint')}</p>
      <button type="button" className="investment-text-button" onPointerEnter={() => { void loadPreferences(); }} onClick={() => setDialog('preferences')}>{t('invest.editPreferences', { count: context ? count : '—' })} <span aria-hidden="true">›</span></button>
    </section>
  </>;

  return <>
    {!open ? <button ref={toggle} type="button" className="investment-toggle" aria-label={t('invest.expand')} title={t('invest.expand')} aria-expanded={false} aria-controls="investment-sidebar" onClick={() => onOpenChange(true)}><PanelIcon /></button> : null}
    {open && !compact ? <aside className="investment-sidebar" id="investment-sidebar" aria-label={t('invest.title')}>
      {onResize ? <PanelResizeHandle side="right" value={width || minWidth} minimum={minWidth} maximum={maxWidth} onResize={onResize} label={language === 'en' ? 'Resize investment sidebar' : '调整投资侧栏宽度'} controls="investment-sidebar" /> : null}
      <header className="investment-sidebar-top"><span>{t('invest.title')}</span><button ref={collapse} type="button" aria-label={t('invest.collapse')} title={t('invest.collapse')} aria-expanded={true} aria-controls="investment-sidebar" onClick={close}><PanelIcon open /></button></header>
      <div className="investment-sidebar-scroll">{content}</div>
    </aside> : null}
    {/* Only one mobile modal at a time, including when crossing the breakpoint. */}
    {open && compact && !dialog ? <FeatureDialog title={t('invest.title')} className="investment-drawer" onClose={close}>{content}</FeatureDialog> : null}
    {dialog === 'watchlist' ? <LazyDialog load={loadWatchlist} Fallback={investmentWatchlistLoadingShell} title={t('invest.watchlist')} initialGroup={activeGroup} onGroupChange={setActiveGroup} onChanged={refresh} onClose={() => setDialog(null)} /> : null}
    {dialog === 'preferences' ? <LazyDialog load={loadPreferences} Fallback={investmentPreferencesLoadingShell} title={t('invest.preferences')} onSaved={updatedProfile} onClose={() => setDialog(null)} /> : null}
  </>;
}
