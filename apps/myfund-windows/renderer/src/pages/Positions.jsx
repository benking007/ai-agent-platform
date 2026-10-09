import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from 'react';
import AppShell from '../components/AppShell.jsx';
import ConfirmDialog from '../components/ConfirmDialog.jsx';
import { typeBadge } from '../components/AddSymbolModal.jsx';
import { positionsApi, searchLocalApi } from '../api/client.js';
import { useTranslation } from '../lib/i18n.js';
import {
  PHYSICAL_GOLD_NAME,
  QUOTE_ASSET_TYPES,
  computeHoldingMetrics,
  computeSummary,
  computeTabSummary,
  defaultsForAssetType,
  deriveSavePayload,
  estimatedGoldMarketValue,
  impliedCostPrice,
  latestQuoteTime,
  matchSearchItem,
  toNumber,
  toUpdateBody,
} from '../lib/positionsCalc.js';
import '../styles/positions.css';

const TABS = [
  { id: 'stock', labelKey: 'positions.tabStock' },
  { id: 'fund', labelKey: 'positions.tabFund' },
  { id: 'gold', labelKey: 'positions.tabGold' },
];

const STOCK_ASSET_TYPES = [
  { id: 'stock', labelKey: 'positions.typeStock' },
  { id: 'hk', labelKey: 'positions.typeHk' },
  { id: 'us', labelKey: 'positions.typeUs' },
];

const FORM_ASSET_TYPES = [
  ...STOCK_ASSET_TYPES,
  { id: 'fund', labelKey: 'positions.typeFund' },
  { id: 'gold', labelKey: 'positions.typeGold' },
];

const GOLD_SUB_TYPE_OPTIONS = [
  { id: 'accumulated', labelKey: 'positions.goldAccumulated' },
  { id: 'physical', labelKey: 'positions.goldPhysical' },
];

const STOCK_TAB_TYPES = new Set(['stock', 'hk', 'us']);

function SearchIcon() {
  return (
    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <circle cx="11" cy="11" r="6.5" stroke="currentColor" strokeWidth="1.6" />
      <path d="M16 16.5L21 21" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
    </svg>
  );
}

function formatMoney(value, language, digits = 2) {
  if (value == null || Number.isNaN(Number(value))) return '--';
  return Number(value).toLocaleString(language === 'en' ? 'en-US' : 'zh-CN', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

function formatSigned(value, language, digits = 2, suffix = '') {
  if (value == null || Number.isNaN(Number(value))) return '--';
  const n = Number(value);
  const sign = n > 0 ? '+' : '';
  return `${sign}${formatMoney(n, language, digits)}${suffix}`;
}

function currencyPrefix(currency) {
  if (currency === 'USD') return '$';
  if (currency === 'HKD') return 'HK$';
  return '¥';
}

function toneClass(value) {
  if (value == null || Number(value) === 0) return '';
  return Number(value) > 0 ? 'is-up' : 'is-down';
}

function signedClass(value) {
  if (value == null || Number(value) === 0) return undefined;
  return Number(value) > 0 ? 'up' : 'down';
}

function pillClass(value) {
  if (value == null || Number(value) === 0) return '';
  return Number(value) > 0 ? 'pill-up' : 'pill-down';
}

function formatQuoteClock(value) {
  if (!value) return '';
  const text = String(value);
  const match = text.match(/(\d{2}:\d{2}:\d{2})/);
  if (match) return match[1];
  const date = new Date(text);
  if (Number.isNaN(date.getTime())) return text;
  return date.toLocaleTimeString('zh-CN', { hour12: false });
}

function formatNavDate(value) {
  if (!value) return '';
  const text = String(value);
  const match = text.match(/(\d{4})-(\d{2})-(\d{2})/);
  if (match) return `${match[2]}-${match[3]}`;
  return text;
}

function TabSummaryBar({ marketValueLabel, summary, language, t, showTodayEstimate = false }) {
  return (
    <div className="positions-tab-summary">
      <div className="positions-tab-summary-item">
        <span>{marketValueLabel}</span>
        <strong>
          {summary.marketValueCny == null ? '--' : `¥${formatMoney(summary.marketValueCny, language)}`}
        </strong>
      </div>
      <div className="positions-tab-summary-item">
        <span>{t('positions.pnl')}</span>
        <strong className={toneClass(summary.pnlCny)}>
          {summary.pnlCny == null ? '--' : formatSigned(summary.pnlCny, language)}
        </strong>
      </div>
      <div className="positions-tab-summary-item">
        <span>{t('positions.holdingReturnRate')}</span>
        <strong className={toneClass(summary.pnlRate)}>
          {summary.pnlRate == null
            ? '--'
            : formatSigned(summary.pnlRate * 100, language, 2, '%')}
        </strong>
      </div>
      {showTodayEstimate ? (
        <div className="positions-tab-summary-item">
          <span>{t('positions.todayEstimatePnl')}</span>
          <strong className={toneClass(summary.todayEstimatePnlCny)}>
            {summary.todayEstimatePnlCny == null
              ? '--'
              : formatSigned(summary.todayEstimatePnlCny, language)}
          </strong>
        </div>
      ) : null}
    </div>
  );
}

function emptyForm(assetType = 'stock') {
  const defaults = defaultsForAssetType(assetType);
  const isGold = assetType === 'gold';
  return {
    assetType,
    goldSubType: 'accumulated',
    bankCode: '',
    query: '',
    symbol: isGold ? '' : '',
    name: '',
    market: defaults.market,
    currency: defaults.currency,
    marketValue: '',
    profit: isGold ? '0' : '',
    quantity: '',
    costPrice: '',
    buyDate: '',
    account: '',
    fee: '',
    note: '',
  };
}

function ocrItemToForm(item, index) {
  const assetType = String(item?.asset_type || 'stock').toLowerCase();
  const defaults = defaultsForAssetType(assetType);
  const isGold = assetType === 'gold';
  const goldSubType = String(item?.gold_sub_type || 'accumulated').toLowerCase();
  const symbol = String(item?.symbol || '').trim();
  return {
    id: `ocr-${index}-${symbol || 'row'}`,
    assetType,
    goldSubType: goldSubType === 'physical' ? 'physical' : 'accumulated',
    bankCode: item?.bank_code || (isGold && goldSubType !== 'physical' ? symbol : ''),
    query: symbol,
    symbol,
    name: item?.name || '',
    market: defaults.market,
    currency: item?.currency || defaults.currency,
    marketValue: item?.market_value != null && item?.market_value !== '' ? String(item.market_value) : '',
    profit: item?.profit != null && item?.profit !== '' ? String(item.profit) : (isGold ? '0' : ''),
    quantity: item?.quantity != null && item?.quantity !== '' ? String(item.quantity) : '',
    costPrice: item?.cost_price != null && item?.cost_price !== '' ? String(item.cost_price) : '',
    buyDate: '',
    account: '',
    fee: '',
    note: '',
  };
}

function bankLabel(code, t, fallback = '') {
  const key = `positions.bank${code}`;
  const label = t(key);
  if (label && label !== key) return label;
  return fallback || code || '';
}

function formatGrams(value, subType, language) {
  const digits = String(subType || '').toLowerCase() === 'physical' ? 2 : 3;
  return formatMoney(value, language, digits);
}

function HoldingFormModal({ open, mode, holding, quote, initialAssetType = 'stock', onClose, onSaved }) {
  const { t, language } = useTranslation();
  const [form, setForm] = useState(() => emptyForm());
  const [picked, setPicked] = useState(null);
  const [results, setResults] = useState([]);
  const [searching, setSearching] = useState(false);
  const [searchError, setSearchError] = useState('');
  const [error, setError] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [detailsOpen, setDetailsOpen] = useState(mode === 'edit');
  const [banks, setBanks] = useState([]);
  const [goldQuote, setGoldQuote] = useState({ price: null, ts: null, source: null, status: 'idle' });
  const goldMvTouchedRef = useRef(false);
  const [ocrStatus, setOcrStatus] = useState('idle');
  const [ocrRows, setOcrRows] = useState([]);
  const [ocrSaving, setOcrSaving] = useState(false);
  const [ocrDrag, setOcrDrag] = useState(false);
  const fileInputRef = useRef(null);

  useEffect(() => {
    if (!open) return undefined;
    if (mode === 'edit' && holding) {
      const metrics = computeHoldingMetrics(holding, quote);
      const marketValue = metrics.marketValue ?? (
        toNumber(holding.quantity) != null && toNumber(holding.cost_price) != null
          ? toNumber(holding.quantity) * toNumber(holding.cost_price)
          : toNumber(holding.cost_amount)
      );
      const profit = metrics.pnl ?? (
        marketValue != null && toNumber(holding.cost_amount) != null
          ? marketValue - toNumber(holding.cost_amount)
          : ''
      );
      setForm({
        assetType: holding.asset_type || 'stock',
        goldSubType: holding.gold_sub_type || 'accumulated',
        bankCode: holding.bank_code || (holding.gold_sub_type === 'accumulated' ? holding.symbol : ''),
        query: holding.symbol || '',
        symbol: holding.symbol || '',
        name: holding.name || '',
        market: holding.market || defaultsForAssetType(holding.asset_type).market,
        currency: holding.currency || defaultsForAssetType(holding.asset_type).currency,
        marketValue: marketValue == null ? '' : String(marketValue),
        profit: profit === '' || profit == null ? '' : String(profit),
        quantity: holding.quantity || '',
        costPrice: holding.cost_price || '',
        buyDate: holding.buy_date || '',
        account: holding.account || '',
        fee: holding.account || '',
        note: holding.note || '',
      });
      setPicked({ code: holding.symbol, name: holding.name, market: holding.market });
      setDetailsOpen(true);
      goldMvTouchedRef.current = holding.asset_type === 'gold';
    } else {
      setForm(emptyForm(initialAssetType));
      setPicked(null);
      setDetailsOpen(false);
      goldMvTouchedRef.current = false;
    }
    setResults([]);
    setError('');
    setSearchError('');
    setSubmitting(false);
    setOcrStatus('idle');
    setOcrRows([]);
    setOcrSaving(false);
    setOcrDrag(false);
    return undefined;
    // quote 只在打开时用于预填市值/收益，不随 1s 行情重置表单。
  }, [open, mode, holding, initialAssetType]);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (event) => {
      if (event.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  const ocrNeedsBanks = ocrRows.some((row) => row.assetType === 'gold');

  useEffect(() => {
    if (!open) return undefined;
    if (form.assetType !== 'gold' && !ocrNeedsBanks) return undefined;
    let cancelled = false;
    (async () => {
      try {
        const data = await positionsApi.goldBanks();
        if (!cancelled) setBanks(Array.isArray(data?.banks) ? data.banks : []);
      } catch {
        if (!cancelled) setBanks([]);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [open, form.assetType, ocrNeedsBanks]);

  useEffect(() => {
    if (!open || form.assetType !== 'gold') {
      setGoldQuote({ price: null, ts: null, source: null, status: 'idle' });
      return undefined;
    }
    const sub = form.goldSubType === 'physical' ? 'physical' : 'accumulated';
    let cancelled = false;
    setGoldQuote((prev) => ({ ...prev, status: 'loading' }));
    (async () => {
      try {
        const data = await positionsApi.goldPrice(sub);
        if (cancelled) return;
        const price = data?.price ?? null;
        setGoldQuote({
          price,
          ts: data?.ts ?? null,
          source: data?.source ?? null,
          status: price == null ? 'error' : 'ok',
        });
      } catch {
        if (!cancelled) {
          setGoldQuote({ price: null, ts: null, source: null, status: 'error' });
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [open, form.assetType, form.goldSubType]);

  useEffect(() => {
    if (!open || form.assetType !== 'gold') return;
    if (goldMvTouchedRef.current) return;
    const estimated = estimatedGoldMarketValue(form.quantity, goldQuote.price);
    const next = estimated == null ? '' : String(Number(estimated.toFixed(2)));
    setForm((prev) => (prev.marketValue === next ? prev : { ...prev, marketValue: next }));
  }, [open, form.assetType, form.quantity, goldQuote.price]);

  useEffect(() => {
    if (!open || mode === 'edit' || form.assetType === 'gold') return undefined;
    const q = form.query.trim();
    if (!q) {
      setResults([]);
      setSearching(false);
      setSearchError('');
      return undefined;
    }
    setSearching(true);
    setSearchError('');
    const timer = setTimeout(async () => {
      try {
        const data = await searchLocalApi.search(q, 10, form.assetType);
        const items = (Array.isArray(data?.items) ? data.items : [])
          .filter((item) => matchSearchItem(item, form.assetType));
        setResults(items);
        setSearchError('');
      } catch (err) {
        setResults([]);
        const status = err?.status;
        if (status === 401) setSearchError(err.message || t('auth.sessionExpired'));
        else if (status === 0) setSearchError(err.message || t('common.networkError'));
        else setSearchError(err.message || t('positions.searchFailed'));
      } finally {
        setSearching(false);
      }
    }, 300);
    return () => clearTimeout(timer);
  }, [form.query, form.assetType, open, mode, t]);

  if (!open) return null;

  const setField = (key, value) => {
    setForm((prev) => ({ ...prev, [key]: value }));
  };

  const isFund = form.assetType === 'fund';
  const isGold = form.assetType === 'gold';
  const isPhysicalGold = isGold && form.goldSubType === 'physical';
  const derivedCost = isGold
    ? null
    : impliedCostPrice(form.marketValue, form.profit, form.quantity);
  const echoedCost = derivedCost == null ? '' : String(Number(derivedCost.toFixed(4)));
  const costDisplay = form.quantity.trim()
    ? (form.costPrice || echoedCost || '--')
    : '--';

  const handleSubmit = async (event) => {
    event.preventDefault();
    setError('');
    const result = deriveSavePayload({
      ...form,
      symbol: picked?.code || form.symbol || form.query,
      name: picked?.name || form.name,
      market: picked?.market || form.market,
      currency: form.currency || defaultsForAssetType(form.assetType).currency,
      marketValue: form.marketValue,
      profit: isGold && (form.profit === '' || form.profit == null) ? '0' : form.profit,
    });
    if (!result.ok) {
      setError(t(result.errorKey));
      return;
    }
    setSubmitting(true);
    try {
      if (mode === 'edit') {
        await onSaved(toUpdateBody(result.payload));
      } else {
        await onSaved(result.payload);
      }
      onClose();
    } catch (err) {
      setError(err.message || t('positions.saveFailed'));
      setSubmitting(false);
    }
  };

  const handleOcrFile = async (file) => {
    if (!file || ocrStatus === 'recognizing' || ocrSaving) return;
    setError('');
    setOcrStatus('recognizing');
    try {
      const data = await positionsApi.ocr(file);
      const items = Array.isArray(data?.items) ? data.items : [];
      if (!items.length) {
        setError(t('positions.ocrFailed'));
        setOcrRows([]);
        setOcrStatus('idle');
        return;
      }
      setOcrRows(items.map((item, index) => ocrItemToForm(item, index)));
      setOcrStatus('confirm');
    } catch (err) {
      setError(err.message || t('positions.ocrFailed'));
      setOcrRows([]);
      setOcrStatus('idle');
    }
  };

  const updateOcrRow = (index, patch) => {
    setOcrRows((prev) => prev.map((row, i) => (i === index ? { ...row, ...patch } : row)));
  };

  const handleOcrSaveAll = async () => {
    if (!ocrRows.length || ocrSaving) return;
    setError('');
    setOcrSaving(true);
    const remaining = [];
    const messages = [];
    for (const row of ocrRows) {
      const isGoldRow = row.assetType === 'gold';
      const result = deriveSavePayload({
        ...row,
        symbol: row.symbol || row.query,
        name: row.name,
        market: row.market || defaultsForAssetType(row.assetType).market,
        currency: row.currency || defaultsForAssetType(row.assetType).currency,
        marketValue: row.marketValue,
        profit: isGoldRow && (row.profit === '' || row.profit == null) ? '0' : row.profit,
      });
      if (!result.ok) {
        remaining.push(row);
        messages.push(`${row.symbol || row.name || '?'}: ${t(result.errorKey)}`);
        continue;
      }
      try {
        await onSaved(result.payload);
      } catch (err) {
        remaining.push(row);
        messages.push(`${row.symbol || row.name || '?'}: ${err.message || t('positions.saveFailed')}`);
      }
    }
    setOcrRows(remaining);
    setOcrSaving(false);
    if (messages.length) {
      setError(`${t('positions.ocrPartialFail')} ${messages.join('；')}`);
      return;
    }
    onClose();
  };

  const showOcrChannel = mode === 'add';

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div
        className={`modal-card positions-modal${ocrRows.length ? ' is-ocr-wide' : ''}`}
        onClick={(event) => event.stopPropagation()}
      >
        <div className="modal-header">
          <h2 className="modal-title">
            {mode === 'edit'
              ? t('positions.editTitle')
              : isGold
                ? t('positions.addGoldTitle')
                : isFund
                  ? t('positions.addFundTitle')
                  : t('positions.addTitle')}
          </h2>
          <button type="button" className="wl-close-circle" onClick={onClose} aria-label={t('common.close')}>
            ×
          </button>
        </div>

        {error && <div className="auth-error">{error}</div>}

        {showOcrChannel && (
          <div className="positions-ocr">
            <input
              ref={fileInputRef}
              type="file"
              accept="image/png,image/jpeg,image/webp,image/gif,.png,.jpg,.jpeg,.webp,.gif"
              className="positions-ocr-file"
              disabled={ocrStatus === 'recognizing' || ocrSaving}
              onChange={(event) => {
                const file = event.target.files?.[0];
                event.target.value = '';
                if (file) handleOcrFile(file);
              }}
            />
            <button
              type="button"
              className={`positions-ocr-zone${ocrDrag ? ' is-drag' : ''}${ocrStatus === 'recognizing' ? ' is-busy' : ''}`}
              disabled={ocrStatus === 'recognizing' || ocrSaving}
              onClick={() => fileInputRef.current?.click()}
              onDragOver={(event) => {
                event.preventDefault();
                setOcrDrag(true);
              }}
              onDragLeave={() => setOcrDrag(false)}
              onDrop={(event) => {
                event.preventDefault();
                setOcrDrag(false);
                const file = event.dataTransfer?.files?.[0];
                if (file) handleOcrFile(file);
              }}
            >
              {ocrStatus === 'recognizing' ? t('positions.ocrRecognizing') : t('positions.ocrUploadHint')}
            </button>

            {ocrStatus === 'confirm' && ocrRows.length > 0 && (
              <div className="positions-ocr-confirm">
                <h3 className="positions-ocr-confirm-title">{t('positions.ocrConfirmTitle')}</h3>
                {ocrRows.map((row, index) => {
                  const rowGold = row.assetType === 'gold';
                  const rowPhysical = rowGold && row.goldSubType === 'physical';
                  return (
                    <div key={row.id} className="positions-ocr-row">
                      <div className="positions-ocr-row-grid">
                        <label className="field-label">
                          {t('positions.assetType')}
                          <select
                            className="input"
                            value={row.assetType}
                            disabled={ocrSaving}
                            onChange={(event) => {
                              const nextType = event.target.value;
                              const defaults = defaultsForAssetType(nextType);
                              updateOcrRow(index, {
                                assetType: nextType,
                                market: defaults.market,
                                currency: defaults.currency,
                                goldSubType: nextType === 'gold' ? (row.goldSubType || 'accumulated') : row.goldSubType,
                                profit: nextType === 'gold' && (row.profit === '' || row.profit == null) ? '0' : row.profit,
                              });
                            }}
                          >
                            {FORM_ASSET_TYPES.map((option) => (
                              <option key={option.id} value={option.id}>{t(option.labelKey)}</option>
                            ))}
                          </select>
                        </label>
                        {rowGold && (
                          <label className="field-label">
                            {t('positions.goldSubType')}
                            <select
                              className="input"
                              value={row.goldSubType}
                              disabled={ocrSaving}
                              onChange={(event) => updateOcrRow(index, { goldSubType: event.target.value })}
                            >
                              {GOLD_SUB_TYPE_OPTIONS.map((option) => (
                                <option key={option.id} value={option.id}>{t(option.labelKey)}</option>
                              ))}
                            </select>
                          </label>
                        )}
                        <label className="field-label">
                          {t('positions.symbol')}
                          <input
                            className="input"
                            value={rowPhysical ? 'AU9999' : row.symbol}
                            disabled={ocrSaving || rowPhysical}
                            onChange={(event) => updateOcrRow(index, { symbol: event.target.value, query: event.target.value })}
                          />
                        </label>
                        <label className="field-label">
                          {rowGold ? t('positions.colProduct') : t('positions.colName')}
                          <input
                            className="input"
                            value={rowPhysical ? (row.name || t('positions.physicalGoldName')) : row.name}
                            disabled={ocrSaving || rowPhysical}
                            onChange={(event) => updateOcrRow(index, { name: event.target.value })}
                          />
                        </label>
                        <label className="field-label">
                          {rowGold ? t('positions.grams') : t('positions.quantity')}
                          <input
                            className="input"
                            inputMode="decimal"
                            value={row.quantity}
                            disabled={ocrSaving}
                            onChange={(event) => updateOcrRow(index, { quantity: event.target.value })}
                          />
                        </label>
                        <label className="field-label">
                          {t('positions.marketValue')}
                          <input
                            className="input"
                            inputMode="decimal"
                            value={row.marketValue}
                            disabled={ocrSaving}
                            onChange={(event) => updateOcrRow(index, { marketValue: event.target.value })}
                          />
                        </label>
                        <label className="field-label">
                          {t('positions.pnl')}
                          <input
                            className="input"
                            inputMode="decimal"
                            value={row.profit}
                            disabled={ocrSaving}
                            onChange={(event) => updateOcrRow(index, { profit: event.target.value })}
                          />
                        </label>
                        <label className="field-label">
                          {t('positions.currency')}
                          <select
                            className="input"
                            value={row.currency || 'CNY'}
                            disabled={ocrSaving || rowGold}
                            onChange={(event) => updateOcrRow(index, { currency: event.target.value })}
                          >
                            <option value="CNY">{t('positions.currencyCNY')}</option>
                            <option value="USD">{t('positions.currencyUSD')}</option>
                            <option value="HKD">{t('positions.currencyHKD')}</option>
                          </select>
                        </label>
                        {rowGold && !rowPhysical && (
                          <label className="field-label">
                            {t('positions.bank')}
                            <select
                              className="input"
                              value={row.bankCode}
                              disabled={ocrSaving}
                              onChange={(event) => updateOcrRow(index, {
                                bankCode: event.target.value,
                                symbol: event.target.value,
                                query: event.target.value,
                              })}
                            >
                              <option value="">{t('positions.bank')}</option>
                              {banks.map((bank) => (
                                <option key={bank.code} value={bank.code}>
                                  {bankLabel(bank.code, t, bank.name)}
                                </option>
                              ))}
                            </select>
                          </label>
                        )}
                      </div>
                      <button
                        type="button"
                        className="btn-secondary positions-ocr-delete"
                        disabled={ocrSaving}
                        onClick={() => setOcrRows((prev) => prev.filter((_, i) => i !== index))}
                      >
                        {t('positions.ocrDeleteRow')}
                      </button>
                    </div>
                  );
                })}
                <div className="positions-ocr-actions">
                  <button
                    type="button"
                    className="btn-primary"
                    disabled={ocrSaving || !ocrRows.length}
                    onClick={handleOcrSaveAll}
                  >
                    {ocrSaving ? t('common.saving') : t('positions.ocrSaveAll')}
                  </button>
                </div>
              </div>
            )}

            <p className="positions-ocr-manual-title">{t('positions.ocrManualTitle')}</p>
          </div>
        )}

        <form onSubmit={handleSubmit}>
          <label className="field-label" htmlFor="positions-asset-type">
            {t('positions.assetType')}
          </label>
          <select
            id="positions-asset-type"
            className="input"
            value={form.assetType}
            disabled={mode === 'edit' || submitting}
            onChange={(event) => {
              const next = event.target.value;
              const defaults = defaultsForAssetType(next);
              setPicked(null);
              goldMvTouchedRef.current = false;
              setForm((prev) => ({
                ...emptyForm(next),
                ...(next === 'gold'
                  ? {}
                  : {
                    marketValue: prev.marketValue,
                    profit: prev.profit,
                  }),
                market: defaults.market,
                currency: defaults.currency,
              }));
            }}
          >
            {FORM_ASSET_TYPES.map((item) => (
              <option key={item.id} value={item.id}>{t(item.labelKey)}</option>
            ))}
          </select>

          {isGold && (
            <>
              <label className="field-label" htmlFor="positions-gold-sub-type">
                {t('positions.goldSubType')}
              </label>
              <select
                id="positions-gold-sub-type"
                className="input"
                value={form.goldSubType}
                disabled={mode === 'edit' || submitting}
                onChange={(event) => {
                  const next = event.target.value;
                  setForm((prev) => ({
                    ...prev,
                    goldSubType: next,
                    bankCode: next === 'accumulated' ? prev.bankCode : '',
                    symbol: next === 'physical' ? 'AU9999' : prev.bankCode,
                    name: next === 'physical'
                      ? (prev.name || t('positions.physicalGoldName') || PHYSICAL_GOLD_NAME)
                      : prev.name,
                  }));
                }}
              >
                {GOLD_SUB_TYPE_OPTIONS.map((item) => (
                  <option key={item.id} value={item.id}>{t(item.labelKey)}</option>
                ))}
              </select>
            </>
          )}

          {isGold && (
            <>
              <label className="field-label" htmlFor="positions-gold-grams">
                {t('positions.grams')}
              </label>
              <input
                id="positions-gold-grams"
                className="input"
                inputMode="decimal"
                step={isPhysicalGold ? '0.01' : '0.001'}
                value={form.quantity}
                disabled={submitting}
                required
                onChange={(event) => {
                  goldMvTouchedRef.current = false;
                  setField('quantity', event.target.value);
                }}
              />
            </>
          )}

          {isGold && form.goldSubType === 'accumulated' && (
            <>
              <label className="field-label" htmlFor="positions-gold-bank">
                {t('positions.bank')}
              </label>
              <select
                id="positions-gold-bank"
                className="input"
                value={form.bankCode}
                disabled={mode === 'edit' || submitting}
                onChange={(event) => {
                  const code = event.target.value;
                  const row = banks.find((item) => item.code === code);
                  setForm((prev) => ({
                    ...prev,
                    bankCode: code,
                    symbol: code,
                    name: row ? bankLabel(code, t, row.name) : bankLabel(code, t),
                  }));
                }}
              >
                <option value="">{t('positions.bank')}</option>
                {banks.map((item) => (
                  <option key={item.code} value={item.code}>
                    {bankLabel(item.code, t, item.name)}
                  </option>
                ))}
              </select>
            </>
          )}

          {isGold && isPhysicalGold && (
            <>
              <label className="field-label" htmlFor="positions-gold-name">
                {t('positions.colProduct')}
              </label>
              <input
                id="positions-gold-name"
                className="input"
                value={form.name || t('positions.physicalGoldName')}
                disabled={mode === 'edit' || submitting}
                onChange={(event) => setField('name', event.target.value)}
              />
            </>
          )}

          {!isGold && (
          <label className="field-label" htmlFor="positions-symbol-input">
            {t('positions.symbol')}
          </label>
          )}
          {!isGold && (
          <div className="positions-search-wrap">
            <input
              id="positions-symbol-input"
              className="input positions-search-input"
              placeholder={t('positions.symbolSearchPlaceholder')}
              value={form.query}
              disabled={mode === 'edit' || submitting}
              onChange={(event) => {
                setPicked(null);
                setForm((prev) => ({
                  ...prev,
                  query: event.target.value,
                  symbol: event.target.value,
                }));
              }}
              autoFocus={mode !== 'edit'}
            />
            <span className="positions-search-icon"><SearchIcon /></span>
          </div>
          )}

          {!isGold && mode !== 'edit' && form.query.trim() && (
            <ul className="positions-suggest">
              {searching && results.length === 0 && !searchError && (
                <li className="positions-suggest-empty">{t('common.loading')}</li>
              )}
              {!searching && searchError && (
                <li className="positions-suggest-empty">{searchError}</li>
              )}
              {!searching && !searchError && results.length === 0 && (
                <li className="positions-suggest-empty">{t('positions.noMatches')}</li>
              )}
              {results.map((item) => {
                const on = picked?.code === item.code && picked?.exchange === item.exchange;
                return (
                  <li key={`${item.code}-${item.exchange || item.market || ''}`}>
                    <button
                      type="button"
                      className={`positions-suggest-row${on ? ' on' : ''}`}
                      onClick={() => {
                        const defaults = defaultsForAssetType(form.assetType);
                        setPicked(item);
                        setForm((prev) => ({
                          ...prev,
                          query: item.code || prev.query,
                          symbol: item.code || prev.symbol,
                          name: item.name || '',
                          market: item.market || defaults.market,
                          currency: prev.currency || defaults.currency,
                        }));
                      }}
                    >
                      <div className="positions-suggest-top">
                        <strong>{item.code}</strong>
                        <span className="positions-type-badge">{typeBadge(item.type, item.market, t)}</span>
                        <span className="positions-exch">{item.exchange || item.market || ''}</span>
                      </div>
                      <div className="positions-suggest-name">{item.name || '—'}</div>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}

          {isGold ? (
            <>
              <label className="field-label" htmlFor="positions-market-value">
                {t('positions.marketValue')}
              </label>
              <input
                id="positions-market-value"
                className="input"
                inputMode="decimal"
                value={form.marketValue}
                placeholder="--"
                disabled={submitting}
                onChange={(event) => {
                  goldMvTouchedRef.current = true;
                  setField('marketValue', event.target.value);
                }}
              />
              <p className="positions-help">
                {goldQuote.status === 'error'
                  ? `${t('positions.goldMarketValueAuto')} · ${t('positions.goldPriceUnavailable')}`
                  : goldQuote.price == null
                    ? t('positions.goldMarketValueAuto')
                    : `${t('positions.goldMarketValueAuto')} · ${
                      t(
                        isPhysicalGold
                          ? 'positions.goldMarketValueHintPhysical'
                          : 'positions.goldMarketValueHintAutd',
                        { price: formatMoney(goldQuote.price, language) },
                      )
                    }`}
              </p>

              <label className="field-label" htmlFor="positions-cost-price">
                {t('positions.costPerGram')}
                {' '}
                ({t('common.optional')})
              </label>
              <input
                id="positions-cost-price"
                className="input"
                inputMode="decimal"
                value={form.costPrice}
                disabled={submitting}
                onChange={(event) => setField('costPrice', event.target.value)}
              />

              <label className="field-label" htmlFor="positions-profit">
                {t('positions.pnl')}
                {' '}
                ({t('common.optional')})
              </label>
              <input
                id="positions-profit"
                className="input"
                inputMode="decimal"
                value={form.profit}
                placeholder="0"
                disabled={submitting}
                onChange={(event) => setField('profit', event.target.value)}
              />
            </>
          ) : (
            <>
              <label className="field-label" htmlFor="positions-market-value">
                {t('positions.marketValue')}
              </label>
              <input
                id="positions-market-value"
                className="input"
                inputMode="decimal"
                value={form.marketValue}
                disabled={submitting}
                onChange={(event) => setField('marketValue', event.target.value)}
              />

              <label className="field-label" htmlFor="positions-profit">
                {t('positions.pnl')}
              </label>
              <input
                id="positions-profit"
                className="input"
                inputMode="decimal"
                value={form.profit}
                disabled={submitting}
                onChange={(event) => setField('profit', event.target.value)}
              />
            </>
          )}

          <button
            type="button"
            className="positions-details-toggle"
            onClick={() => setDetailsOpen((openNow) => !openNow)}
          >
            {detailsOpen ? t('positions.hideDetails') : t('positions.moreDetails')}
          </button>

          {detailsOpen && (
            <div className="positions-details">
              {!isGold && (
                <>
                  <label className="field-label" htmlFor="positions-quantity">
                    {isFund ? t('positions.shares') : t('positions.quantity')}
                  </label>
                  <input
                    id="positions-quantity"
                    className="input"
                    inputMode="decimal"
                    value={form.quantity}
                    disabled={submitting}
                    onChange={(event) => setField('quantity', event.target.value)}
                  />
                  <p className="positions-help">{t('positions.quantityHint')}</p>
                </>
              )}

              {!isGold && (
                <>
                  <label className="field-label" htmlFor="positions-cost-price">
                    {isFund ? t('positions.costNav') : t('positions.costPrice')}
                  </label>
                  <input
                    id="positions-cost-price"
                    className="input"
                    inputMode="decimal"
                    value={form.quantity.trim() ? (form.costPrice || echoedCost) : ''}
                    placeholder={costDisplay}
                    disabled={submitting || !form.quantity.trim()}
                    onChange={(event) => setField('costPrice', event.target.value)}
                  />
                </>
              )}

              <label className="field-label" htmlFor="positions-buy-date">{t('positions.buyDate')}</label>
              <input
                id="positions-buy-date"
                className="input"
                type="date"
                value={form.buyDate}
                disabled={submitting}
                onChange={(event) => setField('buyDate', event.target.value)}
              />

              <label className="field-label" htmlFor={isGold ? 'positions-fee' : 'positions-account'}>
                {isGold ? t('positions.feeSpread') : t('positions.account')}
              </label>
              <input
                id={isGold ? 'positions-fee' : 'positions-account'}
                className="input"
                value={isGold ? form.fee : form.account}
                disabled={submitting}
                onChange={(event) => setField(isGold ? 'fee' : 'account', event.target.value)}
              />

              <label className="field-label" htmlFor="positions-note">{t('positions.note')}</label>
              <input
                id="positions-note"
                className="input"
                value={form.note}
                disabled={submitting}
                onChange={(event) => setField('note', event.target.value)}
              />
            </div>
          )}

          <div className="modal-actions">
            <button type="button" className="btn-secondary" onClick={onClose} disabled={submitting}>
              {t('common.cancel')}
            </button>
            <button type="submit" className="btn-primary" disabled={submitting}>
              {submitting ? t('common.saving') : t('common.save')}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

export default function Positions({ embedded = false }) {
  const { t, language } = useTranslation();
  const [activeTab, setActiveTab] = useState('stock');
  const [holdings, setHoldings] = useState([]);
  const [quotes, setQuotes] = useState({});
  const [fx, setFx] = useState({ USDCNY: null, HKDCNY: null, ts: '', source: '' });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [quotesUnavailable, setQuotesUnavailable] = useState(false);
  const [formOpen, setFormOpen] = useState(false);
  const [editing, setEditing] = useState(null);
  const [deleting, setDeleting] = useState(null);
  const quotesInFlightRef = useRef(false);
  const fundQuotesInFlightRef = useRef(false);

  const loadHoldings = useCallback(async () => {
    const data = await positionsApi.list();
    setHoldings(Array.isArray(data?.items) ? data.items : []);
  }, []);

  const applyQuotes = useCallback((data, { merge = false } = {}) => {
    if (data?.items && typeof data.items === 'object') {
      setQuotes((prev) => (merge ? { ...prev, ...data.items } : data.items));
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      setLoading(true);
      setError('');
      try {
        const [list, quoteResult] = await Promise.all([
          positionsApi.list(),
          positionsApi.quotes().then(
            (data) => ({ ok: true, data }),
            () => ({ ok: false, data: { items: {} } }),
          ),
        ]);
        if (cancelled) return;
        setHoldings(Array.isArray(list?.items) ? list.items : []);
        applyQuotes(quoteResult.data);
        setQuotesUnavailable(!quoteResult.ok);
      } catch (err) {
        if (!cancelled) setError(err.message || t('positions.loadFailed'));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [applyQuotes, t]);

  const hasEquity = useMemo(
    () => holdings.some((row) => QUOTE_ASSET_TYPES.has(String(row.asset_type || '').toLowerCase())
      && String(row.status || 'active') === 'active'),
    [holdings],
  );

  const hasFund = useMemo(
    () => holdings.some((row) => String(row.asset_type || '').toLowerCase() === 'fund'
      && String(row.status || 'active') === 'active'),
    [holdings],
  );

  const hasGold = useMemo(
    () => holdings.some((row) => String(row.asset_type || '').toLowerCase() === 'gold'
      && String(row.status || 'active') === 'active'),
    [holdings],
  );

  useEffect(() => {
    // 1s 批价拉股票+黄金；fund 不进 1s 请求，避免打净值源。includeFunds=false 不排除 gold。
    if (!hasEquity && !hasGold) return undefined;
    let cancelled = false;
    const poll = async () => {
      if (typeof document !== 'undefined' && document.hidden) return;
      if (quotesInFlightRef.current) return;
      quotesInFlightRef.current = true;
      try {
        const data = await positionsApi.quotes({ includeFunds: false });
        if (!cancelled) {
          applyQuotes(data, { merge: true });
          setQuotesUnavailable(false);
        }
      } catch {
        // 实时轮询失败时保留上一轮行情；无报价时由总览显示 --。
      } finally {
        quotesInFlightRef.current = false;
      }
    };
    const timer = window.setInterval(poll, 1000);
    const onVis = () => {
      if (!document.hidden) poll();
    };
    document.addEventListener('visibilitychange', onVis);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVis);
    };
  }, [applyQuotes, hasEquity, hasGold]);

  useEffect(() => {
    // 3s 只拉基金估值缓存（only_funds=1&generate_estimates=0），不触发 estimate() 重算，也不拉股票/黄金。
    if (!hasFund) return undefined;
    let cancelled = false;
    const poll = async () => {
      if (typeof document !== 'undefined' && document.hidden) return;
      if (fundQuotesInFlightRef.current) return;
      fundQuotesInFlightRef.current = true;
      try {
        const data = await positionsApi.quotes({
          onlyFunds: true,
          generateEstimates: false,
        });
        if (!cancelled) applyQuotes(data, { merge: true });
      } catch {
        // 估值轮询失败时保留上一轮
      } finally {
        fundQuotesInFlightRef.current = false;
      }
    };
    const timer = window.setInterval(poll, 3000);
    const onVis = () => {
      if (!document.hidden) poll();
    };
    document.addEventListener('visibilitychange', onVis);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVis);
    };
  }, [applyQuotes, hasFund]);

  useEffect(() => {
    // 60s 兜底拉全量（含基金净值）；仅基金/黄金持仓时也走这一路。
    if (!hasEquity && !hasFund && !hasGold) return undefined;
    const timer = window.setInterval(async () => {
      if (typeof document !== 'undefined' && document.hidden) return;
      try {
        const data = await positionsApi.quotes();
        applyQuotes(data);
        setQuotesUnavailable(false);
      } catch {
        // 60s 兜底失败不打断页面
      }
    }, 60000);
    return () => window.clearInterval(timer);
  }, [applyQuotes, hasEquity, hasFund, hasGold]);

  useEffect(() => {
    let cancelled = false;
    const loadFx = async () => {
      if (typeof document !== 'undefined' && document.hidden) return;
      try {
        const data = await positionsApi.fx();
        if (!cancelled && data) setFx(data);
      } catch {
        if (!cancelled) {
          setFx((prev) => prev.source ? prev : {
            USDCNY: null,
            HKDCNY: null,
            ts: '',
            source: 'unavailable',
          });
        }
      }
    };
    loadFx();
    const timer = window.setInterval(loadFx, 60000);
    const onVis = () => {
      if (!document.hidden) loadFx();
    };
    document.addEventListener('visibilitychange', onVis);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVis);
    };
  }, []);

  const rows = useMemo(
    () => holdings.map((holding) => ({
      holding,
      metrics: computeHoldingMetrics(holding, quotes[holding.symbol]),
    })),
    [holdings, quotes],
  );

  const stockRows = useMemo(
    () => rows.filter((row) => STOCK_TAB_TYPES.has(String(row.holding.asset_type || '').toLowerCase())),
    [rows],
  );

  const fundRows = useMemo(
    () => rows.filter((row) => String(row.holding.asset_type || '').toLowerCase() === 'fund'),
    [rows],
  );

  const goldRows = useMemo(
    () => rows.filter((row) => String(row.holding.asset_type || '').toLowerCase() === 'gold'),
    [rows],
  );

  const goldAccumulatedRows = useMemo(
    () => goldRows.filter((row) => String(row.holding.gold_sub_type || '').toLowerCase() === 'accumulated'),
    [goldRows],
  );

  const goldPhysicalRows = useMemo(
    () => goldRows.filter((row) => String(row.holding.gold_sub_type || '').toLowerCase() === 'physical'),
    [goldRows],
  );

  const summary = useMemo(
    () => computeSummary(rows.map((row) => row.metrics), fx),
    [rows, fx],
  );

  const stockSummary = useMemo(
    () => computeTabSummary(stockRows.map((row) => row.metrics), fx),
    [stockRows, fx],
  );

  const fundSummary = useMemo(
    () => computeTabSummary(fundRows.map((row) => row.metrics), fx),
    [fundRows, fx],
  );

  const goldSummary = useMemo(
    () => computeTabSummary(goldRows.map((row) => row.metrics), fx),
    [goldRows, fx],
  );

  const quoteClock = formatQuoteClock(latestQuoteTime(quotes));

  const saveHolding = async (payload) => {
    if (editing) {
      await positionsApi.update(editing.id, payload);
    } else {
      await positionsApi.add(payload);
    }
    await loadHoldings();
    try {
      applyQuotes(await positionsApi.quotes());
    } catch {
      // 保存后行情失败保留上轮
    }
  };

  const emptyCopy = activeTab === 'fund'
    ? { title: t('positions.emptyFundTitle'), hint: t('positions.emptyFundHint') }
    : activeTab === 'gold'
      ? { title: t('positions.emptyGoldTitle'), hint: t('positions.emptyGoldHint') }
      : { title: t('positions.emptyTitle'), hint: t('positions.emptyHint') };

  const Wrapper = embedded ? Fragment : AppShell;

  return (
    <Wrapper>
      <div className={`positions-page${embedded ? '' : ' page-wrap'}`}>
        {!embedded && (
          <div className="dashboard-header">
            <div>
              <h1 className="page-title">{t('positions.title')}</h1>
              <p className="page-sub">{t('positions.subtitle')}</p>
            </div>
          </div>
        )}

        {error && <div className="auth-error">{error}</div>}
        {(quotesUnavailable || (holdings.length > 0 && summary.hasQuoted === false)) && (
          <div className="auth-error" role="status">{t('positions.quotesUnavailable')}</div>
        )}

        <section className="positions-summary" aria-label={t('positions.totalAssets')}>
          <div className="positions-metrics">
            <div className="positions-summary-item">
              <span>{t('positions.totalAssets')}</span>
              <strong>
                {summary.totalCny == null ? '--' : `¥${formatMoney(summary.totalCny, language)}`}
              </strong>
            </div>
            <div className="positions-summary-item">
              <span>{t('positions.totalProfit')}</span>
              <strong className={toneClass(summary.totalPnlCny)}>
                {summary.totalPnlCny == null ? '--' : formatSigned(summary.totalPnlCny, language)}
              </strong>
            </div>
            <div className="positions-summary-item">
              <span>{t('positions.totalReturnRate')}</span>
              <strong className={toneClass(summary.totalReturnRate)}>
                {summary.totalReturnRate == null
                  ? '--'
                  : formatSigned(summary.totalReturnRate * 100, language, 2, '%')}
              </strong>
            </div>
            <div className="positions-summary-item">
              <span>{t('positions.todayProfit')}</span>
              <strong className={toneClass(summary.todayPnlCny)}>
                {summary.todayPnlCny == null ? '--' : formatSigned(summary.todayPnlCny, language)}
              </strong>
            </div>
          </div>
          <div className="positions-ccy-grid">
            <div className="positions-summary-item">
              <span>{t('positions.currencyCNY')}</span>
              <strong>¥{formatMoney(summary.byCurrency.CNY, language)}</strong>
            </div>
            <div className="positions-summary-item">
              <span>{t('positions.currencyUSD')}</span>
              <strong>${formatMoney(summary.byCurrency.USD, language)}</strong>
            </div>
            <div className="positions-summary-item">
              <span>{t('positions.currencyHKD')}</span>
              <strong>HK${formatMoney(summary.byCurrency.HKD, language)}</strong>
            </div>
          </div>
          {summary.fxMissing && (
            <em className="positions-fx-warn">{t('positions.fxUnavailable')}</em>
          )}
          <p className="positions-quote-time">
            {quoteClock ? t('positions.quoteUpdatedAt', { time: quoteClock }) : t('positions.quotePending')}
            {fx.source && fx.source !== 'unavailable' && fx.ts
              ? ` · ${t('positions.fxUpdatedAt', { time: formatQuoteClock(fx.ts) })}`
              : ''}
          </p>
          <p className="positions-fund-banner">{t('positions.todayPnlTimezoneNote')}</p>
        </section>

        <div className="tabs" role="tablist" aria-label={t('positions.title')}>
          {TABS.map((tab) => (
            <button
              key={tab.id}
              type="button"
              role="tab"
              aria-selected={activeTab === tab.id}
              className={`positions-tab${activeTab === tab.id ? ' is-active' : ''}`}
              onClick={() => setActiveTab(tab.id)}
            >
              {t(tab.labelKey)}
            </button>
          ))}
        </div>

        <section className="positions-list list-card">
          {activeTab === 'gold' && loading && goldRows.length === 0 && (
            <div className="empty-state">
              <div className="empty-title">{t('common.loading')}</div>
            </div>
          )}

          {activeTab === 'gold' && !loading && goldRows.length === 0 && (
            <div className="empty-state">
              <div className="empty-title">{emptyCopy.title}</div>
              <p>{emptyCopy.hint}</p>
            </div>
          )}

          {activeTab === 'gold' && goldRows.length > 0 && (
            <>
              <TabSummaryBar
                marketValueLabel={t('positions.goldTotalMv')}
                summary={goldSummary}
                language={language}
                t={t}
              />
              {goldAccumulatedRows.length > 0 && (
                <div className="positions-gold-group">
                  <div className="positions-gold-group-head">
                    <strong>{t('positions.goldGroupAccumulated')}</strong>
                    <p>{t('positions.goldAccumulatedHint')}</p>
                  </div>
                  <div className="positions-table-wrap">
                    <table className="positions-table">
                      <thead>
                        <tr>
                          <th>{t('positions.colProduct')}</th>
                          <th>{t('positions.grams')}</th>
                          <th>{t('positions.costPerGram')}</th>
                          <th>{t('positions.refPrice')}</th>
                          <th>{t('positions.refMarketValue')}</th>
                          <th>{t('positions.pnl')}</th>
                          <th>{t('positions.pnlRate')}</th>
                          <th>{t('positions.todayPnl')}</th>
                          <th>{t('common.actions')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {goldAccumulatedRows.map(({ holding, metrics }) => {
                          const prefix = currencyPrefix(metrics.currency);
                          return (
                            <tr key={holding.id}>
                              <td>
                                <div className="positions-code">{holding.name || bankLabel(holding.bank_code || holding.symbol, t)}</div>
                                <div className="positions-name">{bankLabel(holding.bank_code || holding.symbol, t, holding.symbol)}</div>
                              </td>
                              <td>
                                {holding.quantity == null || holding.quantity === ''
                                  ? '--'
                                  : formatGrams(holding.quantity, 'accumulated', language)}
                              </td>
                              <td>
                                {holding.quantity == null || holding.quantity === '' || metrics.costPrice == null
                                  ? '--'
                                  : `${prefix}${formatMoney(metrics.costPrice, language)}`}
                              </td>
                              <td>
                                {metrics.price == null
                                  ? '--'
                                  : `${prefix}${formatMoney(metrics.price, language)}`}
                              </td>
                              <td>
                                {metrics.marketValue == null
                                  ? '--'
                                  : `${prefix}${formatMoney(metrics.marketValue, language)}`}
                              </td>
                              <td>
                                <span className={pillClass(metrics.pnl) || undefined}>
                                  {metrics.pnl == null
                                    ? '--'
                                    : formatSigned(metrics.pnl, language)}
                                </span>
                              </td>
                              <td>
                                <span className={pillClass(metrics.pnlRate) || undefined}>
                                  {metrics.pnlRate == null
                                    ? '--'
                                    : formatSigned(metrics.pnlRate * 100, language, 2, '%')}
                                </span>
                              </td>
                              <td className="positions-col-today">
                                <span className={pillClass(metrics.todayPnl) || undefined}>
                                  {metrics.todayPnl == null
                                    ? '--'
                                    : formatSigned(metrics.todayPnl, language)}
                                </span>
                              </td>
                              <td>
                                <div className="positions-row-actions">
                                  <button
                                    type="button"
                                    className="btn-secondary"
                                    onClick={() => {
                                      setEditing(holding);
                                      setFormOpen(true);
                                    }}
                                  >
                                    {t('common.edit')}
                                  </button>
                                  <button
                                    type="button"
                                    className="btn-danger-outline"
                                    onClick={() => setDeleting(holding)}
                                  >
                                    {t('common.delete')}
                                  </button>
                                </div>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {goldPhysicalRows.length > 0 && (
                <div className="positions-gold-group">
                  <div className="positions-gold-group-head">
                    <strong>{t('positions.goldGroupPhysical')}</strong>
                    <p>{t('positions.goldPhysicalHint')}</p>
                  </div>
                  <div className="positions-table-wrap">
                    <table className="positions-table">
                      <thead>
                        <tr>
                          <th>{t('positions.colProduct')}</th>
                          <th>{t('positions.grams')}</th>
                          <th>{t('positions.costPerGram')}</th>
                          <th>{t('positions.refPrice')}</th>
                          <th>{t('positions.refMarketValue')}</th>
                          <th>{t('positions.pnl')}</th>
                          <th>{t('positions.pnlRate')}</th>
                          <th>{t('positions.todayPnl')}</th>
                          <th>{t('common.actions')}</th>
                        </tr>
                      </thead>
                      <tbody>
                        {goldPhysicalRows.map(({ holding, metrics }) => {
                          const prefix = currencyPrefix(metrics.currency);
                          return (
                            <tr key={holding.id}>
                              <td>
                                <div className="positions-code">{holding.name || t('positions.physicalGoldName')}</div>
                                <div className="positions-name">{holding.symbol || 'AU9999'}</div>
                              </td>
                              <td>
                                {holding.quantity == null || holding.quantity === ''
                                  ? '--'
                                  : formatGrams(holding.quantity, 'physical', language)}
                              </td>
                              <td>
                                {holding.quantity == null || holding.quantity === '' || metrics.costPrice == null
                                  ? '--'
                                  : `${prefix}${formatMoney(metrics.costPrice, language)}`}
                              </td>
                              <td>
                                {metrics.price == null
                                  ? '--'
                                  : `${prefix}${formatMoney(metrics.price, language)}`}
                              </td>
                              <td>
                                {metrics.marketValue == null
                                  ? '--'
                                  : `${prefix}${formatMoney(metrics.marketValue, language)}`}
                              </td>
                              <td>
                                <span className={pillClass(metrics.pnl) || undefined}>
                                  {metrics.pnl == null
                                    ? '--'
                                    : formatSigned(metrics.pnl, language)}
                                </span>
                              </td>
                              <td>
                                <span className={pillClass(metrics.pnlRate) || undefined}>
                                  {metrics.pnlRate == null
                                    ? '--'
                                    : formatSigned(metrics.pnlRate * 100, language, 2, '%')}
                                </span>
                              </td>
                              <td className="positions-col-today">
                                <span className={pillClass(metrics.todayPnl) || undefined}>
                                  {metrics.todayPnl == null
                                    ? '--'
                                    : formatSigned(metrics.todayPnl, language)}
                                </span>
                              </td>
                              <td>
                                <div className="positions-row-actions">
                                  <button
                                    type="button"
                                    className="btn-secondary"
                                    onClick={() => {
                                      setEditing(holding);
                                      setFormOpen(true);
                                    }}
                                  >
                                    {t('common.edit')}
                                  </button>
                                  <button
                                    type="button"
                                    className="btn-danger-outline"
                                    onClick={() => setDeleting(holding)}
                                  >
                                    {t('common.delete')}
                                  </button>
                                </div>
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
              <p className="positions-fund-banner">{t('positions.goldAutdDisclaimer')}</p>
            </>
          )}

          {activeTab === 'stock' && loading && stockRows.length === 0 && (
            <div className="empty-state">
              <div className="empty-title">{t('common.loading')}</div>
            </div>
          )}

          {activeTab === 'stock' && !loading && stockRows.length === 0 && (
            <div className="empty-state">
              <div className="empty-title">{emptyCopy.title}</div>
              <p>{emptyCopy.hint}</p>
            </div>
          )}

          {activeTab === 'stock' && stockRows.length > 0 && (
            <>
              <TabSummaryBar
                marketValueLabel={t('positions.stockTotalMv')}
                summary={stockSummary}
                language={language}
                t={t}
              />
            <div className="positions-table-wrap">
              <table className="positions-table">
                <thead>
                  <tr>
                    <th>{t('positions.colName')}</th>
                    <th>{t('positions.quantity')}</th>
                    <th>{t('positions.costPrice')}</th>
                    <th>{t('positions.lastPrice')}</th>
                    <th>{t('positions.marketValue')}</th>
                    <th>{t('positions.pnl')}</th>
                    <th>{t('positions.pnlRate')}</th>
                    <th>{t('positions.todayChange')}</th>
                    <th>{t('positions.todayPnl')}</th>
                    <th>{t('common.actions')}</th>
                  </tr>
                </thead>
                <tbody>
                  {stockRows.map(({ holding, metrics }) => {
                    const prefix = currencyPrefix(metrics.currency);
                    return (
                      <tr key={holding.id}>
                        <td>
                          <div className="positions-code">{holding.name || holding.symbol}</div>
                          <div className="positions-name">{holding.symbol}</div>
                        </td>
                        <td>{holding.quantity || '--'}</td>
                        <td>
                          {holding.quantity == null || holding.quantity === '' || metrics.costPrice == null
                            ? '--'
                            : `${prefix}${formatMoney(metrics.costPrice, language)}`}
                        </td>
                        <td>
                          {metrics.price == null
                            ? '--'
                            : `${prefix}${formatMoney(metrics.price, language)}`}
                        </td>
                        <td>
                          {metrics.marketValue == null
                            ? '--'
                            : `${prefix}${formatMoney(metrics.marketValue, language)}`}
                        </td>
                        <td>
                          <span className={pillClass(metrics.pnl) || undefined}>
                            {metrics.pnl == null
                              ? '--'
                              : formatSigned(metrics.pnl, language)}
                          </span>
                        </td>
                        <td>
                          <span className={pillClass(metrics.pnlRate) || undefined}>
                            {metrics.pnlRate == null
                              ? '--'
                              : formatSigned(metrics.pnlRate * 100, language, 2, '%')}
                          </span>
                        </td>
                        <td className="positions-col-change">
                          <span className={pillClass(metrics.changePct) || undefined}>
                            {metrics.changePct == null
                              ? '--'
                              : formatSigned(metrics.changePct, language, 2, '%')}
                          </span>
                        </td>
                        <td className="positions-col-today">
                          <span className={pillClass(metrics.todayPnl) || undefined}>
                            {metrics.todayPnl == null
                              ? '--'
                              : formatSigned(metrics.todayPnl, language)}
                          </span>
                        </td>
                        <td>
                          <div className="positions-row-actions">
                            <button
                              type="button"
                              className="btn-secondary"
                              onClick={() => {
                                setEditing(holding);
                                setFormOpen(true);
                              }}
                            >
                              {t('common.edit')}
                            </button>
                            <button
                              type="button"
                              className="btn-danger-outline"
                              onClick={() => setDeleting(holding)}
                            >
                              {t('common.delete')}
                            </button>
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            </>
          )}

          {activeTab === 'fund' && loading && fundRows.length === 0 && (
            <div className="empty-state">
              <div className="empty-title">{t('common.loading')}</div>
            </div>
          )}

          {activeTab === 'fund' && !loading && fundRows.length === 0 && (
            <div className="empty-state">
              <div className="empty-title">{emptyCopy.title}</div>
              <p>{emptyCopy.hint}</p>
            </div>
          )}

          {activeTab === 'fund' && fundRows.length > 0 && (
            <>
              <TabSummaryBar
                marketValueLabel={t('positions.fundTotalMv')}
                summary={fundSummary}
                language={language}
                t={t}
                showTodayEstimate
              />
              <p className="positions-fund-banner">{t('positions.fundNavBanner')}</p>
              <p className="positions-fund-banner">{t('positions.estimateDisclaimer')}</p>
              <div className="positions-table-wrap">
                <table className="positions-table positions-table-fund">
                  <thead>
                    <tr>
                      <th>{t('positions.colName')}</th>
                      <th>{t('positions.marketValue')}</th>
                      <th>{t('positions.shares')}</th>
                      <th>{t('positions.lastNav')}</th>
                      <th className="positions-col-today">{t('positions.dailyPnl')}</th>
                      <th className="positions-col-estimate">{t('positions.estimateNav')}</th>
                      <th className="positions-col-estimate">{t('positions.estimatePnl')}</th>
                      <th>{t('positions.pnl')}</th>
                      <th>{t('common.actions')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {fundRows.map(({ holding, metrics }) => {
                      const prefix = currencyPrefix(metrics.currency);
                      return (
                        <tr key={holding.id}>
                          <td>
                            <div className="positions-code">{holding.name || holding.symbol}</div>
                            <div className="positions-name">{holding.symbol}</div>
                          </td>
                          <td>
                            {metrics.marketValue == null
                              ? '--'
                              : `${prefix}${formatMoney(metrics.marketValue, language)}`}
                          </td>
                          <td>{holding.quantity || '--'}</td>
                          <td>
                            {metrics.price == null
                              ? '--'
                              : (
                                <span className="positions-combo">
                                  {formatMoney(metrics.price, language, 4)}
                                  {metrics.navDate ? ` / ${formatNavDate(metrics.navDate)}` : ''}
                                  {metrics.changePct != null && (
                                    <span className={signedClass(metrics.changePct)}>
                                      {` ${formatSigned(metrics.changePct, language, 2, '%')}`}
                                    </span>
                                  )}
                                </span>
                              )}
                          </td>
                          <td className="positions-col-today">
                            <span className={pillClass(metrics.todayPnl) || undefined}>
                              {metrics.todayPnl == null
                                ? '--'
                                : formatSigned(metrics.todayPnl, language)}
                            </span>
                          </td>
                          <td className="positions-col-estimate">
                            {metrics.estimateNav == null
                              ? '--'
                              : (
                                <span className="positions-combo">
                                  {formatMoney(metrics.estimateNav, language, 4)}
                                  <span className="positions-est-tag">{t('positions.estimateTag')}</span>
                                  {metrics.estimateChangePct != null && (
                                    <span className={signedClass(metrics.estimateChangePct)}>
                                      {` ${formatSigned(metrics.estimateChangePct, language, 2, '%')}`}
                                    </span>
                                  )}
                                </span>
                              )}
                          </td>
                          <td className="positions-col-estimate">
                            <span className={pillClass(metrics.estimatePnl) || undefined}>
                              {metrics.estimatePnl == null
                                ? '--'
                                : formatSigned(metrics.estimatePnl, language)}
                            </span>
                          </td>
                          <td>
                            <div className="positions-combo">
                              <span className={pillClass(metrics.pnl) || undefined}>
                                {metrics.pnl == null
                                  ? '--'
                                  : formatSigned(metrics.pnl, language)}
                              </span>
                              {metrics.pnlRate != null && (
                                <span className={pillClass(metrics.pnlRate) || undefined}>
                                  {formatSigned(metrics.pnlRate * 100, language, 2, '%')}
                                </span>
                              )}
                            </div>
                          </td>
                          <td>
                            <div className="positions-row-actions">
                              <button
                                type="button"
                                className="btn-secondary"
                                onClick={() => {
                                  setEditing(holding);
                                  setFormOpen(true);
                                }}
                              >
                                {t('common.edit')}
                              </button>
                              <button
                                type="button"
                                className="btn-danger-outline"
                                onClick={() => setDeleting(holding)}
                              >
                                {t('common.delete')}
                              </button>
                            </div>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </section>

        <button
          type="button"
          className="positions-add-button"
          aria-label={t('positions.add')}
          title={t('positions.add')}
          onClick={() => {
            setEditing(null);
            setFormOpen(true);
          }}
        >
          +
        </button>

        <HoldingFormModal
          open={formOpen}
          mode={editing ? 'edit' : 'add'}
          holding={editing}
          quote={editing ? quotes[editing.symbol] : null}
          initialAssetType={activeTab === 'fund' ? 'fund' : activeTab === 'gold' ? 'gold' : 'stock'}
          onClose={() => {
            setFormOpen(false);
            setEditing(null);
          }}
          onSaved={saveHolding}
        />

        <ConfirmDialog
          open={!!deleting}
          danger
          title={t('positions.deleteTitle')}
          message={t('positions.deleteConfirm', {
            name: deleting?.name || '',
            symbol: deleting?.symbol || '',
          })}
          confirmText={t('common.delete')}
          onClose={() => setDeleting(null)}
          onConfirm={async () => {
            if (!deleting) return;
            await positionsApi.remove(deleting.id);
            await loadHoldings();
          }}
        />
      </div>
    </Wrapper>
  );
}
