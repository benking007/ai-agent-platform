import { removeSegment } from '../data/templates.js';

const COMMON_FACTOR_KEYS = [
  'earnings_to_price',
  'pegh5',
  'yoy_net_profit',
  'return_63d',
  'return_252d',
  'rsrs',
  'rsi',
  'return_std_21d',
  'beta_250d_000300',
  'sharpe_60d',
];

export const FACTOR_PRESENTATION = {
  pegh5: { displayName: '#PEG5Y因子', summaryKey: 'chat.factorSummary.pegh5', usageKey: 'chat.factorUsage.pegh5' },
  peg_252d: { displayName: '#PEG因子', summaryKey: 'chat.factorSummary.peg_252d', usageKey: 'chat.factorUsage.peg_252d' },
  earnings_to_price: { displayName: '#EP因子', summaryKey: 'chat.factorSummary.earnings_to_price', usageKey: 'chat.factorUsage.earnings_to_price' },
  yoy_net_profit: { displayName: '#净利增速', summaryKey: 'chat.factorSummary.yoy_net_profit', usageKey: 'chat.factorUsage.yoy_net_profit' },
  return_63d: { displayName: '#60日动量', summaryKey: 'chat.factorSummary.return_63d', usageKey: 'chat.factorUsage.return_63d' },
  return_252d: { displayName: '#年动量', summaryKey: 'chat.factorSummary.return_252d', usageKey: 'chat.factorUsage.return_252d' },
  rsrs: { displayName: '#RSRS', summaryKey: 'chat.factorSummary.rsrs', usageKey: 'chat.factorUsage.rsrs' },
  rsi: { displayName: '#RSI', summaryKey: 'chat.factorSummary.rsi', usageKey: 'chat.factorUsage.rsi' },
  return_std_21d: { displayName: '#波动率', summaryKey: 'chat.factorSummary.return_std_21d', usageKey: 'chat.factorUsage.return_std_21d' },
  beta_250d_000300: { displayName: '#Beta', summaryKey: 'chat.factorSummary.beta_250d_000300', usageKey: 'chat.factorUsage.beta_250d_000300' },
  sharpe_60d: { displayName: '#60日收益波动比', summaryKey: 'chat.factorSummary.sharpe_60d', usageKey: 'chat.factorUsage.sharpe_60d' },
  avg_turnover_21d: { displayName: '#换手率', summaryKey: 'chat.factorSummary.avg_turnover_21d', usageKey: 'chat.factorUsage.avg_turnover_21d' },
};

export const FALLBACK_FACTORS = Object.entries(FACTOR_PRESENTATION).map(([factorKey, item]) => ({
  factor_key: factorKey,
  display_name: item.displayName,
  description: '',
  enabled: true,
}));

let segmentSequence = 0;

function nextSegmentId(prefix) {
  segmentSequence += 1;
  return `${prefix}-${Date.now()}-${segmentSequence}`;
}

function stringValue(value) {
  return value == null ? '' : String(value).trim();
}

function withHashPrefix(value, fallback = '') {
  const displayName = stringValue(value) || fallback;
  if (!displayName) return '';
  return displayName.startsWith('#') ? displayName : `#${displayName}`;
}

export function factorDisplayName(factor = {}) {
  const factorKey = stringValue(factor.factor_key);
  const fallback = FACTOR_PRESENTATION[factorKey]?.displayName || factorKey;
  return withHashPrefix(factor.display_name, fallback);
}

export function factorDisplayNameEn(factor = {}) {
  return withHashPrefix(factor.display_name_en);
}

export function preferEnglishFactorCopy(language) {
  if (language === 'en') return true;
  if (language === 'zh') return false;
  try {
    if (typeof navigator !== 'undefined') {
      const codes = [
        navigator.language,
        ...(Array.isArray(navigator.languages) ? navigator.languages : []),
      ];
      return codes.some((code) => String(code || '').toLowerCase().startsWith('en'));
    }
  } catch {
    // Ignore navigator failures and keep Chinese as the default.
  }
  return false;
}

export function factorBilingualLabels(factor = {}, language) {
  const zhName = factorDisplayName(factor);
  const enName = factorDisplayNameEn(factor);
  const zhDesc = stringValue(factor.description);
  const enDesc = stringValue(factor.description_en);
  if (preferEnglishFactorCopy(language)) {
    return {
      primaryName: enName || zhName,
      secondaryName: enName && zhName && enName !== zhName ? zhName : '',
      primaryDescription: enDesc || zhDesc,
    };
  }
  return {
    primaryName: zhName,
    secondaryName: enName && enName !== zhName ? enName : '',
    primaryDescription: zhDesc || enDesc,
  };
}

function catalogSearchHaystack(factor) {
  return [
    factorDisplayName(factor),
    factorDisplayNameEn(factor),
    factor.factor_key,
    factor.description,
    factor.description_en,
    ...(Array.isArray(factor.aliases) ? factor.aliases : []),
    ...(Array.isArray(factor.aliases_en) ? factor.aliases_en : []),
  ];
}

export function normalizeComposerFactor(factor = {}) {
  const factorKey = stringValue(factor.factor_key);
  const aliases = Array.isArray(factor.aliases)
    ? factor.aliases.map(stringValue).filter(Boolean)
    : [];
  const aliasesEn = Array.isArray(factor.aliases_en)
    ? factor.aliases_en.map(stringValue).filter(Boolean)
    : [];
  return {
    ...factor,
    factor_key: factorKey,
    display_name: factorDisplayName(factor),
    display_name_en: factorDisplayNameEn(factor),
    description: stringValue(factor.description),
    description_en: stringValue(factor.description_en),
    aliases,
    aliases_en: aliasesEn,
    enabled: ![false, 0, '0'].includes(factor.enabled),
  };
}

export function normalizeFactorCatalog(payload) {
  const items = Array.isArray(payload) ? payload : payload?.items;
  if (!Array.isArray(items)) throw new Error('Invalid factor catalog response');
  return items
    .map(normalizeComposerFactor)
    .filter((factor) => factor.factor_key && factor.enabled);
}

export function getFactorHintFragment(value) {
  const text = String(value || '');
  const match = text.match(/(?:^|[^A-Za-z0-9_#])#([^\s#@]*)$/u);
  return match ? match[1].toLocaleLowerCase() : null;
}

export function getCommonFactors(factors, limit = 10) {
  const catalog = Array.isArray(factors) ? factors : [];
  const byKey = new Map(catalog.map((factor) => [factor.factor_key, factor]));
  const ordered = COMMON_FACTOR_KEYS.map((key) => byKey.get(key)).filter(Boolean);
  for (const factor of catalog) {
    if (ordered.length >= limit) break;
    if (!ordered.some((item) => item.factor_key === factor.factor_key)) ordered.push(factor);
  }
  return ordered.slice(0, Math.max(0, limit));
}

export function filterFactorCatalog(factors, query = '') {
  const wanted = stringValue(query).toLocaleLowerCase().replace(/^#/, '');
  if (!wanted) return Array.isArray(factors) ? factors : [];
  return (Array.isArray(factors) ? factors : []).filter((factor) => (
    catalogSearchHaystack(factor).some((value) => (
      String(value || '').toLocaleLowerCase().replace(/^#/, '').includes(wanted)
    ))
  ));
}

export function matchFactorHints(value, factors, limit = 10) {
  const fragment = getFactorHintFragment(value);
  if (fragment === null) return [];
  if (!fragment) return getCommonFactors(factors, limit);
  return filterFactorCatalog(factors, fragment).slice(0, Math.max(0, limit));
}

export function textToComposerSegments(value = '') {
  return [{ id: nextSegmentId('factor-text'), type: 'text', value: String(value || '') }];
}

export function composerSegmentsToText(segments) {
  return (Array.isArray(segments) ? segments : [])
    .map((segment) => (
      segment.type === 'chip' ? String(segment.label || '') : String(segment.value || '')
    ))
    .join('');
}

export function insertFactorSegment(segments, factor) {
  const current = Array.isArray(segments) ? segments : [];
  const normalized = normalizeComposerFactor(factor);
  if (!normalized.factor_key) return current;

  for (let index = current.length - 1; index >= 0; index -= 1) {
    const segment = current[index];
    if (segment.type !== 'text' || getFactorHintFragment(segment.value) === null) continue;
    const match = String(segment.value || '').match(/(^|[^A-Za-z0-9_#])#[^\s#@]*$/u);
    if (!match) continue;
    const hashIndex = match.index + match[1].length;
    const before = String(segment.value || '').slice(0, hashIndex);
    return [
      ...current.slice(0, index),
      { ...segment, value: before },
      {
        id: nextSegmentId('factor-chip'),
        type: 'chip',
        kind: 'factor',
        key: normalized.factor_key,
        label: normalized.display_name,
      },
      { id: nextSegmentId('factor-text'), type: 'text', value: ' ', factorGap: true },
      ...current.slice(index + 1),
    ];
  }
  return current;
}

export function removeFactorSegment(segments, id) {
  const current = Array.isArray(segments) ? segments : [];
  const factorIndex = current.findIndex((segment) => (
    segment.id === id && segment.type === 'chip' && segment.kind === 'factor'
  ));
  if (factorIndex < 0) return removeSegment(current, id);
  const next = current.map((segment, index) => {
    if (index !== factorIndex + 1 || segment.type !== 'text' || !segment.factorGap) return segment;
    const nextText = { ...segment, value: String(segment.value || '').replace(/^ /, '') };
    delete nextText.factorGap;
    return nextText;
  });
  return removeSegment(next, id);
}

export function updateTrailingTextSegment(segments, matcher, updater) {
  const current = Array.isArray(segments) ? segments : [];
  for (let index = current.length - 1; index >= 0; index -= 1) {
    const segment = current[index];
    if (segment.type !== 'text' || !matcher(segment.value)) continue;
    return current.map((item, itemIndex) => (
      itemIndex === index ? { ...item, value: updater(item.value) } : item
    ));
  }
  return current;
}
