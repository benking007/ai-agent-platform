import { setValueAtPath, valueAtPath } from './settingsAdminConfig.js';

const ratioField = (path, labelKey) => ({
  path,
  labelKey,
  min: 0,
  max: 1,
  step: 0.01,
  integer: false,
});

const numberField = (path, labelKey, min, max, step = 1, integer = false) => ({
  path,
  labelKey,
  min,
  max,
  step,
  integer,
});

const strategyPath = (strategy, suffix) => (
  `fund_strategy_policy.strategies.${strategy}.${suffix}`
);

const defaultPositionFields = (strategy) => [
  ratioField(strategyPath(strategy, 'default_positions.stock'), 'admin.fundStockPosition'),
  ratioField(strategyPath(strategy, 'default_positions.bond'), 'admin.fundBondPosition'),
  ratioField(strategyPath(strategy, 'default_positions.cash'), 'admin.fundCashPosition'),
];

export const FUND_STRATEGY_SECTIONS = Object.freeze([
  {
    id: 'etf_linkage',
    labelKey: 'admin.fundStrategyEtfLinkage',
    fields: [
      ...defaultPositionFields('etf_linkage'),
      ratioField(strategyPath('etf_linkage', 'tracking_coefficient'), 'admin.fundTrackingCoefficient'),
      ratioField(strategyPath('etf_linkage', 'confidence'), 'admin.fundConfidence'),
    ],
  },
  {
    id: 'passive',
    labelKey: 'admin.fundStrategyPassive',
    fields: [
      ...defaultPositionFields('passive'),
      ratioField(strategyPath('passive', 'feeder_positions.stock'), 'admin.fundFeederStockPosition'),
      ratioField(strategyPath('passive', 'stock_weight.default'), 'admin.fundDefaultStockWeight'),
      ratioField(strategyPath('passive', 'stock_weight.feeder'), 'admin.fundFeederStockWeight'),
      ratioField(strategyPath('passive', 'confidence'), 'admin.fundConfidence'),
    ],
  },
  {
    id: 'enhanced',
    labelKey: 'admin.fundStrategyEnhanced',
    fields: [
      ...defaultPositionFields('enhanced'),
      ratioField(strategyPath('enhanced', 'theta'), 'admin.fundTheta'),
      ratioField(strategyPath('enhanced', 'confidence_with_holdings'), 'admin.fundConfidenceWithHoldings'),
      ratioField(strategyPath('enhanced', 'confidence_without_holdings'), 'admin.fundConfidenceWithoutHoldings'),
    ],
  },
  {
    id: 'sector',
    labelKey: 'admin.fundStrategySector',
    fields: [
      ...defaultPositionFields('sector'),
      ratioField(strategyPath('sector', 'industry_market_coefficient'), 'admin.fundIndustryMarketCoefficient'),
      ratioField(strategyPath('sector', 'confidence'), 'admin.fundConfidence'),
    ],
  },
  {
    id: 'equity',
    labelKey: 'admin.fundStrategyEquity',
    fields: [
      ...defaultPositionFields('equity'),
      ratioField(strategyPath('equity', 'holdings_decay_floor'), 'admin.fundHoldingsDecayFloor'),
      numberField(strategyPath('equity', 'holdings_decay_days'), 'admin.fundHoldingsDecayDays', 1, 3650, 1),
      ratioField(strategyPath('equity', 'coverage_full_threshold'), 'admin.fundCoverageFullThreshold'),
      ratioField(strategyPath('equity', 'market_adjustment_max'), 'admin.fundMarketAdjustmentMax'),
      ratioField(strategyPath('equity', 'confidence_with_holdings'), 'admin.fundConfidenceWithHoldings'),
      ratioField(strategyPath('equity', 'confidence_without_holdings'), 'admin.fundConfidenceWithoutHoldings'),
    ],
  },
  {
    id: 'gold',
    labelKey: 'admin.fundStrategyGold',
    fields: [
      ...defaultPositionFields('gold'),
      ratioField(strategyPath('gold', 'minimum_gold_weight'), 'admin.fundMinimumGoldWeight'),
      ratioField(strategyPath('gold', 'confidence'), 'admin.fundConfidence'),
    ],
  },
  {
    id: 'qdii',
    labelKey: 'admin.fundStrategyQdii',
    fields: [
      ...defaultPositionFields('qdii'),
      ratioField(strategyPath('qdii', 'fallback_equity_weight'), 'admin.fundFallbackEquityWeight'),
      ratioField(strategyPath('qdii', 'maximum_fx_weight'), 'admin.fundMaximumFxWeight'),
      ratioField(strategyPath('qdii', 'confidence'), 'admin.fundConfidence'),
    ],
  },
  {
    id: 'fof',
    labelKey: 'admin.fundStrategyFof',
    fields: [
      ...defaultPositionFields('fof'),
      numberField(strategyPath('fof', 'maximum_depth'), 'admin.fundMaximumDepth', 1, 10, 1, true),
      numberField(strategyPath('fof', 'maximum_children'), 'admin.fundMaximumChildren', 1, 100, 1, true),
      ratioField(strategyPath('fof', 'confidence'), 'admin.fundConfidence'),
    ],
  },
  {
    id: 'bond',
    labelKey: 'admin.fundStrategyBond',
    fields: [
      ...defaultPositionFields('bond'),
      ratioField(strategyPath('bond', 'tracking_coefficient'), 'admin.fundTrackingCoefficient'),
      ratioField(strategyPath('bond', 'convertible_confidence'), 'admin.fundConvertibleConfidence'),
      ratioField(strategyPath('bond', 'index_confidence'), 'admin.fundIndexConfidence'),
      ratioField(strategyPath('bond', 'duration_confidence'), 'admin.fundDurationConfidence'),
      ratioField(strategyPath('bond', 'proxy_confidence'), 'admin.fundProxyConfidence'),
      numberField(strategyPath('bond', 'duration_default'), 'admin.fundDurationDefault', 0, 100, 0.1),
      numberField(strategyPath('bond', 'duration_long'), 'admin.fundDurationLong', 0, 100, 0.1),
      numberField(strategyPath('bond', 'duration_short'), 'admin.fundDurationShort', 0, 100, 0.1),
      numberField(strategyPath('bond', 'ytm_default'), 'admin.fundYtmDefault', -100, 100, 0.1),
      numberField(strategyPath('bond', 'annualization_days'), 'admin.fundAnnualizationDays', 1, 1000, 1),
    ],
  },
  {
    id: 'money',
    labelKey: 'admin.fundStrategyMoney',
    fields: [
      ...defaultPositionFields('money'),
      numberField(strategyPath('money', 'annualization_days'), 'admin.fundAnnualizationDays', 1, 1000, 1),
      numberField(strategyPath('money', 'weekly_nav_points'), 'admin.fundWeeklyNavPoints', 2, 1000, 1, true),
      numberField(strategyPath('money', 'monthly_to_annual_multiplier'), 'admin.fundMonthlyAnnualMultiplier', 1, 100, 0.1),
      ratioField(strategyPath('money', 'confidence'), 'admin.fundConfidence'),
    ],
  },
]);

export const FUND_CLASSIFICATION_FIELDS = Object.freeze([
  numberField('classification_rules.thresholds.bond_position_min_pct', 'admin.fundBondPositionMinPct', 0, 100, 1),
  numberField('classification_rules.thresholds.bond_stock_max_pct', 'admin.fundBondStockMaxPct', 0, 100, 1),
  numberField('classification_rules.thresholds.equity_stock_min_pct', 'admin.fundEquityStockMinPct', 0, 100, 1),
]);

export const FUND_EDITABLE_FIELDS = Object.freeze([
  ...FUND_STRATEGY_SECTIONS.flatMap((section) => section.fields),
  ...FUND_CLASSIFICATION_FIELDS,
]);

export const FUND_READ_ONLY_GROUPS = Object.freeze([
  { id: 'keywords', path: 'classification_rules.keywords', labelKey: 'admin.fundKeywordsTitle' },
  { id: 'benchmarks', path: 'benchmark_proxy_registry', labelKey: 'admin.fundBenchmarkRegistryTitle' },
  { id: 'assets', path: 'underlying_assets', labelKey: 'admin.fundUnderlyingAssetsTitle' },
  { id: 'calendar', path: 'trading_calendar', labelKey: 'admin.fundTradingCalendarTitle' },
  { id: 'statistics', path: 'statistical_policy', labelKey: 'admin.fundStatisticalPolicyTitle' },
  { id: 'nav', path: 'nav_source_policy', labelKey: 'admin.fundNavSourcePolicyTitle' },
]);

export function validateFundStrategyPolicy(policy, t) {
  const errors = {};
  FUND_EDITABLE_FIELDS.forEach(({ path, min, max, integer }) => {
    const raw = valueAtPath(policy, path);
    const number = Number(raw);
    if (
      String(raw ?? '').trim() === ''
      || !Number.isFinite(number)
      || (integer && !Number.isInteger(number))
      || number < min
      || number > max
    ) {
      errors[path] = t(
        integer ? 'settings.automationIntegerRangeError' : 'settings.automationNumberRangeError',
        { min, max },
      );
    }
  });
  return errors;
}

export function fundStrategyPolicyPayload(policy) {
  return FUND_EDITABLE_FIELDS.reduce(
    (current, field) => setValueAtPath(
      current,
      field.path,
      Number(valueAtPath(current, field.path)),
    ),
    policy,
  );
}
