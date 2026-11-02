import { createContext, useCallback, useContext, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import LazyDialog from '../../components/LazyDialog.jsx';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import { DETAIL_TYPES, instrumentTarget } from '../../lib/instrumentDetail.js';
import InstrumentDetailLoadingShell from './InstrumentDetailLoadingShell.jsx';
import FeatureDialog from '../automations/components/FeatureDialog.jsx';
import './product-mentions.css';

const DetailContext = createContext(null);
const loadDetail = () => import('./InstrumentDetailDialog.jsx');
const PARAMS = ['instrument', 'assetType', 'assetMarket', 'assetExchange'];

export function useInstrumentDetails() { return useContext(DetailContext); }

export default function InstrumentDetailsProvider({ children }) {
  const [params, setParams] = useSearchParams();
  const navigate = useNavigate();
  const location = useLocation();
  const { language } = useTranslation();
  const callbacks = useRef({});
  const ask = useRef(null);
  const [canAsk, setCanAsk] = useState(false);
  const [selection, setSelection] = useState(null);
  const [choices, setChoices] = useState(null);
  const symbol = params.get('instrument');
  const type = params.get('assetType') || 'stock';
  const target = symbol && DETAIL_TYPES.includes(type) ? { symbol, type, market: params.get('assetMarket') || '', exchange: params.get('assetExchange') || '', name: selection?.symbol === symbol && selection?.type === type ? selection.name : '' } : null;
  const registerAsk = useCallback((callback) => { ask.current = callback; setCanAsk(Boolean(callback)); return () => { if (ask.current === callback) { ask.current = null; setCanAsk(false); } }; }, []);
  const openInstrument = useCallback((item, options = {}) => {
    const next = instrumentTarget(item);
    if (!next) return;
    callbacks.current = options; setSelection(next);
    setParams((current) => {
      const result = new URLSearchParams(current);
      result.set('instrument', next.symbol); result.set('assetType', next.type);
      next.market ? result.set('assetMarket', next.market) : result.delete('assetMarket');
      next.exchange ? result.set('assetExchange', next.exchange) : result.delete('assetExchange');
      return result;
    }, { replace: Boolean(symbol), state: { ...location.state, instrumentDialog: true } });
  }, [symbol, location.state, setParams]);
  function close() {
    if (location.state?.instrumentDialog) navigate(-1);
    else setParams((current) => { const next = new URLSearchParams(current); PARAMS.forEach((key) => next.delete(key)); return next; }, { replace: true });
  }
  const openCandidates = useCallback((items, label) => {
    const targets = items.map(instrumentTarget).filter(Boolean);
    if (targets.length === 1) openInstrument(targets[0]);
    else if (targets.length) setChoices({ items: targets, label });
  }, [openInstrument]);
  const context = useMemo(() => ({ openInstrument, openCandidates, registerAsk, detailOpen: Boolean(target) || Boolean(choices) }), [openInstrument, openCandidates, registerAsk, Boolean(target), Boolean(choices)]);
  return <DetailContext.Provider value={context}>
    {children}
    {choices ? <FeatureDialog title={language === 'en' ? `Choose instrument · ${choices.label}` : `选择产品 · ${choices.label}`} onClose={() => setChoices(null)}>
      <div className="product-choices">{choices.items.map((item) => <button type="button" key={`${item.type}:${item.market}:${item.exchange}:${item.symbol}`} onClick={() => { setChoices(null); openInstrument(item); }}><span><strong>{item.name || item.symbol}</strong><small>{item.symbol} · {item.market} · {item.exchange || (language === 'en' ? 'Exchange unspecified' : '交易所未指定')}{item.type === 'fund' ? language === 'en' ? ' · Fund' : ' · 基金' : ''}</small></span><span aria-hidden="true">›</span></button>)}</div>
    </FeatureDialog> : null}
    {target ? <LazyDialog key={`${type}:${target.market}:${target.exchange}:${symbol}`} load={loadDetail} Fallback={InstrumentDetailLoadingShell} title={language === 'en' ? 'Instrument details' : '单品详情'} target={target} preview={import.meta.env.DEV && params.has('demo')} initialGroup={callbacks.current.groupId} onAdded={() => callbacks.current.onAdded?.()} canAsk={canAsk} onAsk={(question) => { close(); callbacks.current.onAsk?.(); ask.current?.(question); }} onClose={close} /> : null}
  </DetailContext.Provider>;
}
