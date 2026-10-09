import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import AppShell from '../components/AppShell.jsx';
import AddSymbolModal, { typeBadge } from '../components/AddSymbolModal.jsx';
import AutomationCreateWizard from '../components/AutomationCreateWizard.jsx';
import ConfirmDialog from '../components/ConfirmDialog.jsx';
import FundWatchlist from '../components/FundWatchlist.jsx';
import Positions from './Positions.jsx';
import {
  parseTemplatesList,
  marketApi,
  templatesApi,
  watchlistApi,
  watchlistGroupApi,
  watchlistQuotesApi,
} from '../api/client.js';
import { TASK_TEMPLATES } from '../data/templates.js';
import { useTranslation } from '../lib/i18n.js';
import { localizeTemplate } from '../lib/templateCopy.js';
import '../styles/automations.css';
import '../styles/watchlist.css';

const TABS = [
  { id: 'stocks', labelKey: 'watchlist.tabStocks' },
  { id: 'funds', labelKey: 'watchlist.tabFunds' },
  { id: 'positions', labelKey: 'watchlist.tabPositions' },
];
const STOCK_TYPES = 'stock,hk,us,fund,metal';
const STOCK_TYPE_SET = new Set(STOCK_TYPES.split(','));
const LISTED_FUND_EX = new Set(['SH', 'SZ', 'XSHG', 'XSHE', 'SSE', 'SZSE']);

function symbolToQuote(symbol, type, market, exchange) {
  const code = String(symbol || '').trim();
  const kind = String(type || '').toLowerCase();
  if (kind === 'hk') return `hk${code}`;
  if (kind === 'us') return `us${code}`;
  if ((kind === 'fund' || kind === 'stock') && /^\d{6}$/.test(code)) {
    if (/^[569]/.test(code)) return `sh${code}`;
    if (/^[03]/.test(code)) return `sz${code}`;
  }
  return code;
}

function isStockTabItem(it) {
  const kind = String(it?.type || '').toLowerCase();
  if (kind === 'stock' || kind === 'hk' || kind === 'us' || kind === 'metal') return true;
  if (kind !== 'fund') return false;
  // 基金进自选股 tab 仅限明确场内挂牌的 ETF（exchange 为沪深交易所）；
  // 场外基金（含 QDII/LOF，exchange 非场内）一律留在基金 tab
  const ex = String(it.exchange || '').toUpperCase();
  return LISTED_FUND_EX.has(ex);
}
const STOCK_TASK_PREFIXES = ['W3', 'W6'];
const FUND_TASK_PREFIXES = ['F1', 'F2', 'F3'];

const DEFAULT_W3_CONDITIONS = [
  { key: 'ema21', labelKey: 'template.W3.condition.ema21' },
  { key: 'rsi30', labelKey: 'template.W3.condition.rsi30' },
  { key: 'vol2x', labelKey: 'template.W3.condition.vol2x' },
];

/** 接口失败或无 card_config 时的兜底引导卡，避免空页面。 */
const DEFAULT_CARDS = [
  {
    key: 'premarket',
    templateId: 'W6',
    task_type: 'W6_SCHEDULED_REPORT',
    titleKey: 'watchlist.autoPremarketTitle',
    descKey: 'watchlist.autoPremarketDesc',
    footerKey: 'watchlist.autoPremarketFooter',
    icon: 'cal',
    freq: 'daily',
    time: '08:30',
    plan_type: 'repeat',
    scene: 'stock',
    order: 1,
  },
  {
    key: 'mover',
    templateId: 'W3',
    task_type: 'W3_CONDITION',
    titleKey: 'watchlist.autoMoverTitle',
    descKey: 'watchlist.autoMoverDesc',
    footerKey: 'watchlist.autoEvery30m',
    icon: 'bell',
    freq: '30m',
    time: '08:30',
    plan_type: 'repeat',
    scene: 'stock',
    order: 2,
    conditions: DEFAULT_W3_CONDITIONS,
  },
  {
    key: 'chg',
    templateId: 'W3',
    task_type: 'W3_CONDITION',
    titleKey: 'watchlist.autoChangeTitle',
    descKey: 'watchlist.autoChangeDesc',
    footerKey: 'watchlist.autoEvery30m',
    icon: 'trend',
    freq: '30m',
    time: '08:30',
    plan_type: 'repeat',
    scene: 'stock',
    order: 3,
    conditions: DEFAULT_W3_CONDITIONS,
  },
  {
    key: 'f1',
    templateId: 'F1',
    task_type: 'F1_FUND_PREVIEW',
    titleKey: 'watchlist.autoF1Title',
    descKey: 'watchlist.autoF1Desc',
    footerKey: 'watchlist.autoF1Footer',
    icon: 'chart',
    freq: 'daily',
    time: '08:40',
    plan_type: 'repeat',
    scene: 'fund',
    order: 1,
  },
  {
    key: 'f2',
    templateId: 'F2',
    task_type: 'F2_EST_ALERT',
    titleKey: 'watchlist.autoF2Title',
    descKey: 'watchlist.autoF2Desc',
    footerKey: 'watchlist.autoF2Footer',
    icon: 'bell',
    freq: '30m',
    time: '08:30',
    plan_type: 'repeat',
    scene: 'fund',
    order: 2,
  },
  {
    key: 'f3',
    templateId: 'F3',
    task_type: 'F3_LOOKTHROUGH',
    titleKey: 'watchlist.autoF3Title',
    descKey: 'watchlist.autoF3Desc',
    footerKey: 'watchlist.autoF3Footer',
    icon: 'shield',
    freq: 'manual',
    time: '',
    plan_type: 'once',
    scene: 'fund',
    order: 3,
  },
];

function taskTypePrefix(taskType, id) {
  const raw = String(taskType || id || '').toUpperCase();
  const matched = raw.match(/^([A-Z]+\d+)/);
  return matched ? matched[1] : raw.split('_')[0];
}

function inferScene(taskType, id, scene, category) {
  if (scene === 'stock' || scene === 'fund') return scene;
  if (category === 'selfstock') return 'stock';
  if (category === 'fund') return 'fund';
  const prefix = taskTypePrefix(taskType, id);
  if (FUND_TASK_PREFIXES.includes(prefix)) return 'fund';
  if (STOCK_TASK_PREFIXES.includes(prefix)) return 'stock';
  return null;
}

function isGuideCardEnabled(tpl) {
  const cfg = tpl?.card_config;
  if (!cfg || typeof cfg !== 'object' || Array.isArray(cfg)) return false;
  return cfg.enabled !== false;
}

function templateToGuideCard(tpl) {
  if (!isGuideCardEnabled(tpl)) return null;
  const cfg = tpl.card_config;
  const scene = inferScene(tpl.task_type, tpl.id || tpl.key, cfg.scene, tpl.category);
  if (!scene) return null;
  const order = Number(cfg.order);
  return {
    key: [tpl.id || tpl.key || tpl.task_type, Number.isFinite(order) ? order : 0, cfg.icon || 'cal'].join('-'),
    templateId: tpl.id || tpl.key,
    task_type: tpl.task_type || tpl.key,
    title: tpl.title,
    desc: tpl.desc,
    icon: cfg.icon || 'cal',
    freq: cfg.freq || tpl.freq || tpl.schedule?.freq || 'daily',
    time: cfg.time || tpl.time || tpl.schedule?.time || '08:30',
    plan_type: cfg.plan_type || 'repeat',
    scene,
    order: Number.isFinite(order) ? order : (Number(tpl.sort_order) || 0),
    conditions: Array.isArray(cfg.conditions) ? cfg.conditions : tpl.conditions,
    card_config: cfg,
    source: tpl,
  };
}

function cardsForScene(cards, scene) {
  const fromApi = Array.isArray(cards) ? cards.filter((card) => card.scene === scene) : [];
  if (fromApi.length) return fromApi;
  return DEFAULT_CARDS.filter((card) => card.scene === scene);
}

function cardTitle(card, translateLabel) {
  if (card.titleKey) return translateLabel(card.titleKey);
  return card.title || card.templateId || '';
}

function cardDesc(card, translateLabel) {
  if (card.descKey) return translateLabel(card.descKey);
  return card.desc || '';
}

function cardFooterLabel(card, translateLabel) {
  if (card.footerKey) return translateLabel(card.footerKey);
  if (card.freq === '30m') return translateLabel('watchlist.autoEvery30m');
  if (card.freq === 'manual') return translateLabel('watchlist.autoManual');
  if (card.freq === 'daily' && card.time) return translateLabel('watchlist.autoDailyAt', { time: card.time });
  return card.time || translateLabel('watchlist.defaultExecution');
}

function useEsc(open, onClose) {
  useEffect(() => {
    if (!open) return undefined;
    const onKey = (e) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);
}

function fmtNum(n, max = 2, language = 'zh') {
  if (n == null || n === '' || Number.isNaN(Number(n))) return '—';
  const x = Number(n);
  return x.toLocaleString(language === 'en' ? 'en-US' : 'zh-CN', { minimumFractionDigits: 0, maximumFractionDigits: max });
}

function currencyPrefix(market, exchange) {
  const m = String(market || exchange || '').toLowerCase();
  if (m.includes('us') || m.includes('nasdaq') || m.includes('nyse')) return '$';
  if (m.includes('hk')) return 'HK$';
  return '¥';
}

function formatMarketCap(n, language = 'zh') {
  if (n == null || n === '' || Number.isNaN(Number(n))) return '—';
  const x = Number(n);
  const sign = x < 0 ? '-' : '';
  const abs = Math.abs(x);
  const trim = (value, digits) => value.toFixed(digits).replace(/\.?0+$/, '');
  if (language === 'en') {
    if (abs >= 1e12) return `${sign}¥${trim(abs / 1e12, 2)}T`;
    if (abs >= 1e8) return `${sign}¥${trim(abs / 1e8, 2)}B`;
    if (abs >= 1e4) return `${sign}¥${trim(abs / 1e4, 2)}K`;
  } else {
    if (abs >= 1e12) return `${sign}¥${trim(abs / 1e12, 2)}万亿`;
    if (abs >= 1e8) return `${sign}¥${trim(abs / 1e8, 2)}亿`;
    if (abs >= 1e4) return `${sign}¥${trim(abs / 1e4, 2)}万`;
  }
  return `${sign}¥${trim(abs, 2)}`;
}

function ChevronIcon({ open = false }) {
  return (
    <svg
      className={`wl-chevron-svg${open ? ' is-open' : ''}`}
      width="10"
      height="10"
      viewBox="0 0 10 10"
      aria-hidden="true"
    >
      <path d="M2 3.5 L5 6.5 L8 3.5" fill="none" stroke="currentColor" strokeWidth="1.4" />
    </svg>
  );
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

function rangePos(low, high, price) {
  const a = Number(low);
  const b = Number(high);
  const p = Number(price);
  if (![a, b, p].every(Number.isFinite) || b <= a) return 50;
  return Math.min(100, Math.max(0, ((p - a) / (b - a)) * 100));
}

function IconCal() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <rect x="4" y="5" width="16" height="15" rx="2" stroke="currentColor" strokeWidth="1.6" />
      <path d="M4 10h16M8 3v4M16 3v4" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
    </svg>
  );
}

function IconBell() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M6 16V11a6 6 0 1 1 12 0v5l1.5 2H4.5L6 16Z" stroke="currentColor" strokeWidth="1.6" />
      <path d="M10 19a2 2 0 0 0 4 0" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
    </svg>
  );
}

function IconTrend() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M4 16l5-5 3.5 3.5L20 7" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
      <path d="M14 7h6v6" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

function IconChart() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M4 19V5M4 19h16" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
      <path d="M8 15v-4M12 15V8M16 15v-6" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
    </svg>
  );
}

function IconShield() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <path d="M12 3.5l7 3v5.5c0 4.2-2.8 7-7 8.5-4.2-1.5-7-4.3-7-8.5V6.5l7-3Z" stroke="currentColor" strokeWidth="1.6" strokeLinejoin="round" />
    </svg>
  );
}

function CardIcon({ icon }) {
  if (icon === 'bell') return <IconBell />;
  if (icon === 'trend') return <IconTrend />;
  if (icon === 'chart') return <IconChart />;
  if (icon === 'shield') return <IconShield />;
  return <IconCal />;
}

function RangeCell({ low, high, price, up, language }) {
  if (low == null && high == null) return <span>—</span>;
  return (
    <div className="wl-range">
      <div className="wl-range-nums">
        {fmtNum(low, 2, language)} - {fmtNum(high, 2, language)}
      </div>
      <div className="wl-range-bar">
        <span className={`wl-range-tick ${up ? 'wl-up' : 'wl-down'}`} style={{ left: `${rangePos(low, high, price)}%` }} />
      </div>
    </div>
  );
}

function TextPrompt({ open, title, label, initial = '', confirmText, onClose, onSubmit }) {
  const { t } = useTranslation();
  const [value, setValue] = useState(initial);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (!open) return;
    setValue(initial);
    setError('');
    setSaving(false);
  }, [open, initial]);

  useEsc(open, onClose);
  if (!open) return null;

  const submit = async (e) => {
    e.preventDefault();
    if (!value.trim()) {
      setError(t('watchlist.nameRequired'));
      return;
    }
    setSaving(true);
    setError('');
    try {
      await onSubmit(value.trim());
      onClose();
    } catch (err) {
      setError(err.message || t('common.operationFailed'));
      setSaving(false);
    }
  };

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal-card wl-dialog" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2 className="modal-title">{title}</h2>
          <button type="button" className="wl-close-circle" onClick={onClose} aria-label={t('common.close')}>
            ×
          </button>
        </div>
        {error && <div className="auth-error">{error}</div>}
        <form onSubmit={submit} className="form-stack">
          <div className="field-block">
            <label className="field-label">{label}</label>
            <input className="input" value={value} onChange={(e) => setValue(e.target.value)} autoFocus />
          </div>
          <div className="modal-actions">
            <button type="button" className="btn-secondary" onClick={onClose}>
              {t('common.cancel')}
            </button>
            <button type="submit" className="btn-primary" disabled={saving}>
              {saving ? t('common.submitting') : confirmText || t('common.confirm')}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}

export default function Watchlist() {
  const { t, language } = useTranslation();
  const [groups, setGroups] = useState([]);
  const [activeGroupId, setActiveGroupId] = useState(null);
  const [items, setItems] = useState([]);
  const [quotes, setQuotes] = useState([]);
  const [liveQuotes, setLiveQuotes] = useState([]);
  const [quotesStale, setQuotesStale] = useState(false);
  const [flashMap, setFlashMap] = useState({}); // {rowId: 'up'|'down'} 价格变化闪烁
  const prevPriceRef = useRef({});
  const liveQuotesInFlightRef = useRef(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [addOpen, setAddOpen] = useState(false);
  const [fundAddOpen, setFundAddOpen] = useState(false);
  const [menu, setMenu] = useState(null);
  const [prompt, setPrompt] = useState(null);
  const [confirm, setConfirm] = useState(null);
  const [toast, setToast] = useState('');
  const [wizardTpl, setWizardTpl] = useState(null);
  const [tab, setTab] = useState('stocks');
  const [guideCards, setGuideCards] = useState(null);

  const activeGroup = useMemo(
    () => groups.find((g) => g.id === activeGroupId) || groups[0] || null,
    [groups, activeGroupId],
  );

  const rows = useMemo(() => {
    const qmap = new Map((quotes || []).map((q) => [q.id, q]));
    const liveBySymbol = new Map((liveQuotes || []).map((q) => [q.symbol, q]));
    return (items || [])
      .filter((it) => STOCK_TYPE_SET.has(it.type) && isStockTabItem(it))
      .map((it) => ({ ...it, ...(qmap.get(it.id) || {}), ...(liveBySymbol.get(it.symbol) || {}) }));
  }, [items, quotes, liveQuotes]);

  // 行情底色条：与上一轮次对比，涨→红底渐隐、跌→绿底渐隐
  useEffect(() => {
    const next = {};
    (rows || []).forEach((row) => {
      const key = String(row.id);
      const cur = row.price == null ? null : Number(row.price);
      const prev = prevPriceRef.current[key];
      if (prev != null && cur != null && cur !== prev) {
        next[key] = cur > prev ? 'up' : 'down';
      }
      prevPriceRef.current[key] = cur;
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
  }, [rows]);

  const showToast = (msg) => {
    setToast(msg);
    window.setTimeout(() => setToast(''), 2400);
  };

  const applyQuotes = (data) => {
    setQuotes(data?.items || []);
    setQuotesStale(!!data?.stale);
  };

  const applyLiveQuotes = (data) => {
    const rows = (Array.isArray(data?.items) ? data.items : [])
      .map((item) => {
        const prefixedSymbol = String(item?.symbol || '').trim();
        const symbol = prefixedSymbol.replace(/^(sh|sz|hk|us)/i, '');
        if (!symbol) return null;
        return {
          symbol,
          price: item.last,
          change: item.change,
          change_pct: item.change_percent,
          day_high: item.high,
          day_low: item.low,
        };
      })
      .filter(Boolean);
    setLiveQuotes(rows);
  };

  const refreshGroups = useCallback(async () => {
    const data = await watchlistGroupApi.list();
    const next = data?.groups || [];
    setGroups(next);
    return next;
  }, []);

  const loadGroupData = useCallback(async (groupId) => {
    const [listRes, quoteRes] = await Promise.all([
      watchlistApi.listByGroup(groupId, STOCK_TYPES),
      watchlistQuotesApi.list(groupId, STOCK_TYPES),
    ]);
    setItems(listRes?.items || []);
    if (listRes?.group) {
      setGroups((prev) =>
        prev.map((g) => (g.id === listRes.group.id ? { ...g, ...listRes.group } : g)),
      );
    }
    applyQuotes(quoteRes);
  }, []);

  const bootstrap = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [gRes, listRes, quoteRes] = await Promise.all([
        watchlistGroupApi.list(),
        watchlistApi.listByGroup(undefined, STOCK_TYPES),
        watchlistQuotesApi.list(undefined, STOCK_TYPES),
      ]);
      const nextGroups = gRes?.groups || [];
      setGroups(nextGroups);
      const group = listRes?.group || nextGroups.find((g) => g.is_default) || nextGroups[0] || null;
      setActiveGroupId(group?.id ?? null);
      setItems(listRes?.items || []);
      applyQuotes(quoteRes);
    } catch (err) {
      setError(err.message || t('watchlist.groupsLoadFailed'));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    bootstrap();
  }, [bootstrap]);

  useEffect(() => {
    let cancelled = false;
    templatesApi.list()
      .then((data) => {
        const cards = parseTemplatesList(data)
          .map(templateToGuideCard)
          .filter(Boolean)
          .sort((a, b) => (a.order - b.order) || String(a.key).localeCompare(String(b.key)));
        if (!cancelled) setGuideCards(cards);
      })
      .catch(() => {
        if (!cancelled) setGuideCards(null);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    if (tab !== 'stocks' || !activeGroupId) return undefined;
    // 低频轮询：补充 52w / 市值等非实时字段，并作为实时行情的兜底
    const t = window.setInterval(async () => {
      try {
        const data = await watchlistQuotesApi.list(activeGroupId, STOCK_TYPES);
        applyQuotes(data);
      } catch {
        // 轮询失败不打断页面
      }
    }, 60000);
    return () => window.clearInterval(t);
  }, [activeGroupId, tab]);

  useEffect(() => {
    if (tab !== 'stocks' || !activeGroupId || !items.length) return undefined;
    const symbols = items
      .slice(0, 80)
      .map((item) => symbolToQuote(item.symbol, item.type, item.market, item.exchange))
      .filter(Boolean);
    if (!symbols.length) return undefined;

    let cancelled = false;
    const poll = async () => {
      if (liveQuotesInFlightRef.current) return;
      liveQuotesInFlightRef.current = true;
      try {
        const data = await marketApi.quoteBatch(symbols);
        if (!cancelled) applyLiveQuotes(data);
      } catch {
        // 实时轮询失败时保留上一轮行情
      } finally {
        liveQuotesInFlightRef.current = false;
      }
    };
    const timer = window.setInterval(poll, 1000);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [activeGroupId, tab, items]);

  useEffect(() => {
    if (!menu) return undefined;
    const onDoc = () => setMenu(null);
    const t = window.setTimeout(() => document.addEventListener('click', onDoc), 0);
    return () => {
      window.clearTimeout(t);
      document.removeEventListener('click', onDoc);
    };
  }, [menu]);

  const switchGroup = async (id) => {
    setMenu(null);
    setActiveGroupId(id);
    setLoading(true);
    setError('');
    try {
      await loadGroupData(id);
    } catch (err) {
      setError(err.message || t('watchlist.switchGroupFailed'));
    } finally {
      setLoading(false);
    }
  };

  const handleAdd = async (payload) => {
    await watchlistApi.add({ ...payload, group_id: activeGroupId });
    await Promise.all([refreshGroups(), loadGroupData(activeGroupId)]);
    showToast(t('watchlist.stockAdded', { symbol: payload.symbol, name: payload.name || '' }).trim());
  };

  const createGroup = async (name) => {
    const row = await watchlistGroupApi.create(name);
    await refreshGroups();
    await switchGroup(row.id);
    showToast(t('watchlist.groupCreated', { name: row.name }));
  };

  const renameGroup = async (name) => {
    if (!activeGroup) return;
    await watchlistGroupApi.patch(activeGroup.id, { name });
    await refreshGroups();
    showToast(t('watchlist.groupRenamed'));
  };

  const setDefault = async () => {
    if (!activeGroup || activeGroup.is_default) return;
    await watchlistGroupApi.patch(activeGroup.id, { is_default: true });
    await refreshGroups();
    showToast(t('watchlist.groupDefaulted'));
  };

  const deleteGroup = async () => {
    if (!activeGroup) return;
    try {
      await watchlistGroupApi.remove(activeGroup.id);
    } catch (err) {
      if (err.status === 403) {
        throw new Error(err.message || t('watchlist.groupDeleteForbidden'));
      }
      throw err;
    }
    const next = await refreshGroups();
    const fallback = next.find((g) => g.is_default) || next[0];
    if (fallback) await switchGroup(fallback.id);
    else {
      setActiveGroupId(null);
      setItems([]);
      setQuotes([]);
    }
    showToast(t('watchlist.groupDeleted'));
  };

  const removeItem = async (row) => {
    await watchlistApi.remove(row.id);
    await Promise.all([refreshGroups(), loadGroupData(activeGroupId)]);
    showToast(t('watchlist.stockRemoved', { symbol: row.symbol }));
  };

  const visibleCards = useMemo(
    () => cardsForScene(guideCards, tab === 'funds' ? 'fund' : 'stock'),
    [guideCards, tab],
  );

  const openWizard = (card) => {
    const local = TASK_TEMPLATES.find(
      (tpl) => tpl.id === card.templateId || tpl.task_type === card.task_type,
    );
    const raw = card.source || local || {};
    const base = localizeTemplate({ ...local, ...raw, id: card.templateId || raw.id }, t);
    const title = cardTitle(card, t);
    const desc = cardDesc(card, t);
    const conditions = (card.conditions || base.conditions || card.card_config?.conditions || [])
      .filter((item) => item && item.key && item.key !== 'custom')
      .map((item) => ({
        key: item.key,
        label: item.label || (item.labelKey ? t(item.labelKey) : item.key),
      }));
    const isFund = card.scene === 'fund';
    const manual = card.freq === 'manual';
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Shanghai';
    const snapshotSymbols = rows.map((r) => r.symbol).filter(Boolean);
    setWizardTpl({
      ...base,
      id: card.templateId || base.id,
      task_type: card.task_type || base.task_type,
      title,
      defaultName: title,
      defaultDesc: desc,
      desc,
      freq: manual ? 'daily' : (card.freq || base.freq || 'daily'),
      time: card.time || base.time || '08:30',
      planType: manual ? (card.plan_type || 'once') : (card.plan_type || 'repeat'),
      symbols: isFund ? [] : snapshotSymbols,
      universe: isFund
        ? { mode: 'dynamic', asset_type: 'fund', ref: 'fund_watchlist' }
        : { mode: 'snapshot', asset_type: 'stock', symbols: snapshotSymbols },
      timezone: tz,
      creationSource: 'watchlist',
      conditions: conditions.length ? conditions : undefined,
      card_config: {
        ...(card.card_config || {}),
        icon: card.icon,
        freq: card.freq,
        time: card.time,
        ...(conditions.length ? { conditions } : { conditions: undefined }),
      },
    });
  };

  const count = rows.length;
  const [fundsCount, setFundsCount] = useState(0);

  return (
    <AppShell>
      <div className="wl-page page-wrap">
        <div className="dashboard-header">
          <div>
            <h1 className="page-title">{t(tab === 'positions' ? 'positions.title' : 'watchlist.pageTitle')}</h1>
            <p className="page-sub">{t(tab === 'positions' ? 'positions.subtitle' : 'watchlist.pageSubtitle')}</p>
          </div>
        </div>

        <div className="auto-tabs wl-tabs">
          {TABS.map((tabItem) => (
            <button
              key={tabItem.id}
              type="button"
              className={`auto-tab${tab === tabItem.id ? ' is-on' : ''}`}
              onClick={() => setTab(tabItem.id)}
            >
              {t(tabItem.labelKey)}
            </button>
          ))}
        </div>

        {tab !== 'positions' && (
          <div className="wl-toolbar">
            <div className="wl-pop">
              <button
                type="button"
                className="wl-select-btn"
                aria-expanded={menu?.id === 'group'}
                onClick={(e) => {
                  e.stopPropagation();
                  setMenu(menu?.id === 'group' ? null : { id: 'group', el: e.currentTarget, align: 'left' });
                }}
              >
                {activeGroup?.name || t('watchlist.defaultGroup')}
                <ChevronIcon open={menu?.id === 'group'} />
              </button>
              {menu?.id === 'group' && (
                <PortalMenu anchorEl={menu.el} align="left">
                  {groups.map((g) => (
                    <button key={g.id} type="button" onClick={() => switchGroup(g.id)}>
                      {g.name}
                    </button>
                  ))}
                  <button
                    type="button"
                    className="wl-menu-add"
                    onClick={() => {
                      setMenu(null);
                      setPrompt({ mode: 'create' });
                    }}
                  >
                    + {t('watchlist.newGroup')}
                  </button>
                </PortalMenu>
              )}
            </div>

            <div className="wl-group-side">
              {activeGroup?.is_default && <span className="wl-badge">{t('watchlist.defaultBadge')}</span>}
              {tab === 'stocks' && <span className="wl-count">{t('watchlist.stockCount', { count })}</span>}
              {tab === 'funds' && <span className="wl-count">{t('watchlist.fundCount', { count: fundsCount })}</span>}
              <div className="wl-pop">
                <button
                  type="button"
                  className="wl-more"
                  aria-label={t('watchlist.groupMenu')}
                  onClick={(e) => {
                    e.stopPropagation();
                    setMenu(menu?.id === 'more' ? null : { id: 'more', el: e.currentTarget, align: 'right' });
                  }}
                >
                  <MoreDots />
                </button>
                {menu?.id === 'more' && (
                  <PortalMenu anchorEl={menu.el} align="right">
                    <button
                      type="button"
                      onClick={() => {
                        setMenu(null);
                        setPrompt({ mode: 'rename', initial: activeGroup?.name || '' });
                      }}
                    >
                      {t('watchlist.rename')}
                    </button>
                    <button
                      type="button"
                      disabled={!!activeGroup?.is_default}
                      onClick={() => {
                        setMenu(null);
                        setDefault();
                      }}
                    >
                      {t('watchlist.setDefault')}
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setMenu(null);
                        setConfirm({
                          title: t('watchlist.deleteList'),
                          message: t('watchlist.deleteListHint'),
                          onConfirm: deleteGroup,
                        });
                      }}
                    >
                      {t('watchlist.deleteList')}
                    </button>
                  </PortalMenu>
                )}
              </div>
            </div>

            {tab === 'stocks' ? (
              <button className="btn-primary wl-add-btn" type="button" onClick={() => setAddOpen(true)}>
                + {t('watchlist.addStock')}
              </button>
            ) : (
              <button className="btn-primary wl-add-btn" type="button" onClick={() => setFundAddOpen(true)}>
                + {t('watchlist.addFund')}
              </button>
            )}
          </div>
        )}

        {tab === 'positions' && <Positions embedded />}

        {tab === 'funds' && (
          <FundWatchlist
            groupId={activeGroupId}
            addOpen={fundAddOpen}
            onRequestAdd={() => setFundAddOpen(true)}
            onRequestClose={() => setFundAddOpen(false)}
            onCountChange={setFundsCount}
          />
        )}

        {tab === 'stocks' && (
        <>
        <div className="wl-table-card">
          {error && (
            <div className="wl-error">
              {error}
              <div style={{ marginTop: 12 }}>
                <button type="button" className="btn-secondary" onClick={bootstrap}>
                  {t('watchlist.retry')}
                </button>
              </div>
            </div>
          )}

          {!error && loading && items.length === 0 && (
            <table className="wl-table">
              <thead>
                <tr>
                  {[t('watchlist.stockCode'), t('watchlist.price'), t('watchlist.change'), t('watchlist.marketCap'), t('watchlist.intradayRange'), t('watchlist.yearRange'), t('watchlist.action')].map((h) => (
                    <th key={h}>{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {[1, 2, 3, 4].map((i) => (
                  <tr key={i}>
                    {Array.from({ length: 7 }).map((_, j) => (
                      <td key={j}>
                        <div className="wl-skel" style={{ width: j === 0 ? 88 : 64 }} />
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          )}

          {!error && !loading && rows.length === 0 && (
            <div className="wl-empty">
              <button type="button" className="btn-primary" onClick={() => setAddOpen(true)}>
                + {t('watchlist.addStock')}
              </button>
            </div>
          )}

          {!error && rows.length > 0 && (
            <table className="wl-table">
              <thead>
                <tr>
                  <th>{t('watchlist.stockCode')}</th>
                  <th>{t('watchlist.price')}</th>
                  <th>{t('watchlist.change')}</th>
                  <th>{t('watchlist.marketCap')}</th>
                  <th>{t('watchlist.intradayRange')}</th>
                  <th>{t('watchlist.yearRange')}</th>
                  <th>{t('watchlist.action')}</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => {
                  const up = Number(row.change_pct ?? row.change ?? 0) >= 0;
                  const cur = currencyPrefix(row.market, row.exchange);
                  const price = row.price == null ? '—' : `${cur}${fmtNum(row.price, 2, language)}`;
                  const chgAmt = row.change == null ? '' : `${up ? '+' : '-'}${cur}${fmtNum(Math.abs(row.change), 2, language)}`;
                  const pct = row.change_pct == null ? '' : `${up ? '+' : ''}${Number(row.change_pct).toFixed(2)}%`;
                  return (
                    <tr key={row.id}>
                      <td>
                        <div className="wl-code">{row.symbol}</div>
                        <div className="wl-name">
                          {row.name || '—'}
                          {row.type === 'fund' ? (
                            <span className="wl-type-badge">{typeBadge(row.type, row.market, t)}</span>
                          ) : null}
                        </div>
                      </td>
                      <td className={`wl-px${flashMap[row.id] ? ` wl-flash-${flashMap[row.id]}` : ''}`}>{price}</td>
                      <td>
                        {row.change == null && row.change_pct == null ? (
                          '—'
                        ) : (
                          <span className={`wl-chg ${up ? 'wl-up' : 'wl-down'}${flashMap[row.id] ? ` wl-flash-${flashMap[row.id]}` : ''}`}>
                            {up ? '↑' : '↓'} {chgAmt}
                            {pct ? ` (${pct})` : ''}
                          </span>
                        )}
                      </td>
                      <td>{formatMarketCap(row.market_cap, language)}</td>
                      <td>
                        <RangeCell low={row.day_low} high={row.day_high} price={row.price} up={up} />
                      </td>
                      <td>
                        <RangeCell low={row.low_52w} high={row.high_52w} price={row.price} up={up} />
                      </td>
                      <td>
                        <div className="wl-pop">
                          <button
                            type="button"
                            className="wl-more"
                            aria-label={`${t('watchlist.action')} ${row.symbol}`}
                            onClick={(e) => {
                              e.stopPropagation();
                              const id = `row-${row.id}`;
                              setMenu(menu?.id === id ? null : { id, el: e.currentTarget, align: 'right' });
                            }}
                          >
                            <MoreDots />
                          </button>
                          {menu?.id === `row-${row.id}` && (
                            <PortalMenu anchorEl={menu.el} align="right">
                              <button
                                type="button"
                                onClick={() => {
                                  setMenu(null);
                                  const code = String(row.symbol || '').split('.')[0];
                                  setConfirm({
                                    title: t('watchlist.removeStock'),
                                    message: t('watchlist.removeStockConfirm', { code, name: row.name || '' }),
                                    onConfirm: () => removeItem(row),
                                  });
                                }}
                              >
                                {t('watchlist.removeStock')}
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

        </>
        )}

        {tab !== 'positions' && (
          <section className="wl-auto">
            <h2 className="wl-auto-title">
              {tab === 'funds' ? t('watchlist.automationTitleFunds') : t('watchlist.automationTitle')}
            </h2>
            <div className="wl-auto-grid">
              {visibleCards.map((card) => (
                <button key={card.key} type="button" className="wl-auto-card" onClick={() => openWizard(card)}>
                  <div className="wl-auto-top">
                    <span className="wl-auto-icon">
                      <CardIcon icon={card.icon} />
                    </span>
                    <span className="wl-auto-go" aria-hidden="true">
                      →
                    </span>
                  </div>
                  <h3>{cardTitle(card, t)}</h3>
                  <p>{cardDesc(card, t)}</p>
                  <div className="wl-auto-foot">
                    <span>{t('watchlist.defaultExecution')}</span>
                    <span>{cardFooterLabel(card, t)}</span>
                  </div>
                </button>
              ))}
            </div>
          </section>
        )}
      </div>

      {tab === 'stocks' && (
      <AddSymbolModal open={addOpen} onClose={() => setAddOpen(false)} onAdd={handleAdd} />
      )}

      <AutomationCreateWizard
        open={!!wizardTpl}
        initialTemplate={wizardTpl}
        onClose={() => setWizardTpl(null)}
        onCreated={() => showToast(t('watchlist.automationCreated'))}
      />

      <TextPrompt
        open={prompt?.mode === 'create'}
        title={t('watchlist.newGroup')}
        label={t('watchlist.groupName')}
        confirmText={t('watchlist.create')}
        onClose={() => setPrompt(null)}
        onSubmit={createGroup}
      />
      <TextPrompt
        open={prompt?.mode === 'rename'}
        title={t('watchlist.rename')}
        label={t('watchlist.groupName')}
        initial={prompt?.initial || ''}
        confirmText={t('common.save')}
        onClose={() => setPrompt(null)}
        onSubmit={renameGroup}
      />
      <ConfirmDialog
        open={!!confirm}
        title={confirm?.title || t('common.confirm')}
        message={confirm?.message || ''}
        onClose={() => setConfirm(null)}
        onConfirm={confirm?.onConfirm || (async () => {})}
      />

      {toast && <div className="wl-toast">{toast}</div>}
    </AppShell>
  );
}
