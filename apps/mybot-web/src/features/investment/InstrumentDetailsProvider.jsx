import { createContext, useCallback, useContext, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import LazyDialog from '../../components/LazyDialog.jsx';
import { useTranslation } from '../../components/PreferencesProvider.jsx';
import { DETAIL_TYPES, instrumentTarget } from '../../lib/instrumentDetail.js';
import InstrumentDetailLoadingShell from './InstrumentDetailLoadingShell.jsx';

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
  const context = useMemo(() => ({ openInstrument, registerAsk, detailOpen: Boolean(target) }), [openInstrument, registerAsk, Boolean(target)]);
  return <DetailContext.Provider value={context}>
    {children}
    {target ? <LazyDialog key={`${type}:${target.market}:${target.exchange}:${symbol}`} load={loadDetail} Fallback={InstrumentDetailLoadingShell} title={language === 'en' ? 'Instrument details' : '单品详情'} target={target} preview={import.meta.env.DEV && params.has('demo')} initialGroup={callbacks.current.groupId} onAdded={() => callbacks.current.onAdded?.()} canAsk={canAsk} onAsk={(question) => { close(); callbacks.current.onAsk?.(); ask.current?.(question); }} onClose={close} /> : null}
  </DetailContext.Provider>;
}
