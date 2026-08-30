/** 新任务页头部利益点文案池。每次进入页面（组件 mount）随机挑一条。 */

export const HERO_BENEFIT_KEYS = Object.freeze([
  'home.heroBenefit1',
  'home.heroBenefit2',
  'home.heroBenefit3',
  'home.heroBenefit4',
  'home.heroBenefit5',
  'home.heroBenefit6',
  'home.heroBenefit7',
  'home.heroBenefit8',
]);

export const HERO_BENEFIT_ZH = Object.freeze([
  '持仓风险一查便知',
  '自选股全天候盯盘',
  '自动化监控定时推送',
  '多维度个股深度拆解',
  '行业景气趋势追踪',
  '财报公告及时解读',
  '买卖点信号及时提醒',
  '专属投资分析报告',
]);

export const RETIRED_HERO_COPY = '先从持仓风险开始？';

function unitInterval(value) {
  const n = Number(value);
  if (!Number.isFinite(n)) return 0;
  if (n <= 0) return 0;
  if (n >= 1) return 0.999999999;
  return n;
}

export function pickHeroBenefitIndex(random = Math.random) {
  return Math.floor(unitInterval(random()) * HERO_BENEFIT_KEYS.length);
}

export function pickHeroBenefitKey(random = Math.random) {
  return HERO_BENEFIT_KEYS[pickHeroBenefitIndex(random)];
}
