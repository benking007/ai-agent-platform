export const VAR_DEFAULTS = {
  标的: 'Apple',
  目标事件: '目标事件',
  投资理由: '投资理由',
  触发条件: '触发条件',
  频率: '一周',
  目标产业: '目标产业',
  执行时间: '执行时间',
  时区: '北京时间',
};

export const TEMPLATE_CATEGORIES = [
  { key: 'watch', label: '盯盘', icon: 'star' },
  { key: 'selfstock', label: '股票自选策略', icon: 'star' },
  { key: 'fund', label: '基金自选策略', icon: 'trend' },
  { key: 'overview', label: '快速概览', icon: 'trend' },
  { key: 'fundamental', label: '基本面', icon: 'doc' },
  { key: 'tech', label: '技术', icon: 'wave' },
  { key: 'discover', label: '发现', icon: 'shield' },
  { key: 'market', label: '市场', icon: 'search' },
];

export const TASK_TEMPLATES = [
  {
    id: 'W1',
    task_type: 'W1_WATCH_TIME',
    title: 'W1 · 盯到某个时点',
    desc: '盯住一只标的直到目标事件或时间点发生，到期给出解读，不做买卖建议。',
    chips: ['Apple', '目标事件'],
    prompt:
      '盯住 <标的>，一直盯到 <目标事件>。期间只在这三种情况下告诉我：出现了会影响该事件结果的新信息、市场对该事件的预期发生了变化、或者出现了和我持有理由相关的变化。每次都说：变了什么、这对 <目标事件> 意味着什么、哪些还没被确认。没有变化的日子不要推送，但每周给我一条运行回执。',
    defaultName: '盯到某个时点',
    defaultDesc:
      '盯住所选标的，直到指定时点或事件发生。只说明发生了什么、为何重要、今天观察什么，不给出买卖建议。',
    planType: 'repeat',
    freq: 'daily',
    time: '09:30',
    scheduleHint: '每天 09:30',
  },
  {
    id: 'W2',
    task_type: 'W2_WATCH_REASON',
    title: 'W2 · 按我的理由盯',
    desc: '用一句话写下你的投资理由，myfund 按这条逻辑持续核对是否被打破。',
    chips: ['Apple', '投资理由'],
    prompt:
      '我持有 <标的>，理由是：<投资理由>。请盯住这条理由本身，不要盯股价。先拆出这条理由依赖的 3-5 个可验证前提，逐条说明用什么数据验证。',
    defaultName: '按我的理由盯',
    defaultDesc:
      '按我写下的理由持续核对标的与逻辑是否仍然成立。出现偏离时说明发生了什么、为何重要。',
    planType: 'repeat',
    freq: 'daily',
    time: '09:30',
    scheduleHint: '每天 09:30',
  },
  {
    id: 'W3',
    task_type: 'W3_CONDITION',
    title: 'W3 · 条件触发提醒',
    desc: '价格跌破 EMA21、RSI 低于 30、量超 20 日均量 2 倍等条件触发解读。',
    chips: ['Apple', '触发条件'],
    prompt:
      '盯住 <标的>，满足 <触发条件> 时提醒我。（条件示例：跌破 EMA21、RSI 低于 30、成交量超 20 日均量 2 倍、BTC funding rate 转负。）触发时不要只告诉我触发了，同时告诉我：这个条件在过去 N 次触发之后分别发生了什么、这一次的背景和历史相比有什么不同、以及这个信号在什么情况下大概率是假信号。',
    defaultName: '条件触发提醒',
    defaultDesc:
      '当标的满足设定的技术条件时触发提醒，并说明触发原因与今日观察点，不做买卖建议。',
    conditions: [
      { key: 'ema21', label: '跌破 EMA21' },
      { key: 'rsi30', label: 'RSI < 30' },
      { key: 'vol2x', label: '量超 20 日均量 2 倍' },
    ],
    planType: 'repeat',
    freq: '30m',
    time: '08:30',
    scheduleHint: '每 30 分钟',
  },
  {
    id: 'W4',
    task_type: 'W4_PORTFOLIO_REVIEW',
    title: 'W4 · 组合定期体检',
    desc: '定期检查自选组合的集中度、相关性和风格漂移，输出体检摘要。',
    chips: ['一周'],
    prompt:
      '每 <频率> 帮我复盘一次持仓风险：集中度有没有变化、持仓两两之间的相关性有没有升高、有没有出现新的隐性重复暴露、以及哪些持仓需要调整。',
    defaultName: '组合定期体检',
    defaultDesc:
      '每周对自选组合做一次体检：集中度、相关性、风格漂移。只说明结构变化，不给调仓指令。',
    planType: 'repeat',
    freq: 'weekly',
    time: '18:00',
    scheduleHint: '每周 18:00',
  },
  {
    id: 'W5',
    task_type: 'W5_INDUSTRY_CHAIN',
    title: 'W5 · 产业链盯梢',
    desc: '沿上下游跟踪瓶颈、价格传导和关键新闻，提示链条上的变化。',
    chips: ['目标产业'],
    prompt:
      '盯住 <目标产业> 这条产业链，重点盯瓶颈环节——供给最紧、交期最长、最难替代的那一段。出现以下任何一种情况时提醒我：瓶颈环节出现任何变化。',
    defaultName: '产业链盯梢',
    defaultDesc:
      '沿产业链上下游跟踪瓶颈、价格传导与关键新闻，说明链条上发生了什么、为何重要。',
    planType: 'repeat',
    freq: 'daily',
    time: '09:30',
    scheduleHint: '每天 09:30',
  },
  {
    id: 'W6',
    task_type: 'W6_SCHEDULED_REPORT',
    title: 'W6 · 我的定时研报',
    desc: '按模板在指定时间生成自选股解读，例如每天北京时间 08:30。',
    chips: ['执行时间', '北京时间'],
    prompt:
      '按我下面给的模板，在 <执行时间>（我的时区是 <时区>）自动生成并推送给我。报告内容模板：每次输出都在开头标注数据截止时间与来源。',
    defaultName: '盘前自选股解读',
    defaultDesc:
      '每天 08:30 复盘自选股，结合隔夜市场、新闻、公告、财报、评级与盘前价。只说明发生了什么、为何重要、今天观察什么，不做买卖建议。',
    planType: 'repeat',
    freq: 'daily',
    time: '08:30',
    scheduleHint: '每天 08:30',
  },
];

export const HOME_TABS = [
  { key: 'watch', label: '盯盘', icon: 'star' },
  { key: 'overview', label: '快速概览', icon: 'trend' },
  { key: 'fundamental', label: '基本面', icon: 'doc' },
  { key: 'tech', label: '技术', icon: 'wave' },
  { key: 'discover', label: '发现', icon: 'shield' },
  { key: 'market', label: '市场', icon: 'search' },
];

/** 按首页分类聚合可用模板，并移除没有模板的分类。 */
export function groupTemplatesByHomeTab(templates, tabs = HOME_TABS) {
  const categoryTabs = Array.isArray(tabs) ? tabs : [];
  const defaultCategory = categoryTabs[0]?.key;
  const availableTemplates = Array.isArray(templates)
    ? templates.filter((template) => template?.enabled !== false)
    : [];

  return categoryTabs
    .map((tab) => ({
      ...tab,
      templates: availableTemplates.filter(
        (template) => (template.category || defaultCategory) === tab.key,
      ),
    }))
    .filter((group) => group.templates.length > 0);
}

export function templateByType(taskType) {
  return TASK_TEMPLATES.find((t) => t.task_type === taskType) || TASK_TEMPLATES[0];
}

export function splitPromptParts(prompt = '') {
  const parts = [];
  const re = /<([^>]+)>/g;
  let last = 0;
  let m = re.exec(prompt);
  while (m) {
    if (m.index > last) {
      parts.push({ type: 'text', value: prompt.slice(last, m.index) });
    }
    parts.push({ type: 'var', key: m[1] });
    last = m.index + m[0].length;
    m = re.exec(prompt);
  }
  if (last < prompt.length) {
    parts.push({ type: 'text', value: prompt.slice(last) });
  }
  return parts;
}

export function labelForVar(key, defaults = VAR_DEFAULTS) {
  return defaults[key] ?? key;
}

export function mergeVarDefaults(varDefaults) {
  if (!varDefaults || typeof varDefaults !== 'object' || Array.isArray(varDefaults)) {
    return { ...VAR_DEFAULTS };
  }
  return { ...VAR_DEFAULTS, ...varDefaults };
}

export function templateVarDefaults(template) {
  return mergeVarDefaults(template?.var_defaults);
}

/** 将模板 API 响应补齐为新任务页可以直接消费的结构。 */
export function normalizeTemplate(template = {}) {
  const rawSchedule = template.schedule;
  const schedule = rawSchedule && typeof rawSchedule === 'object' && !Array.isArray(rawSchedule)
    ? rawSchedule
    : {};
  const prompt = String(template.prompt ?? template.desc ?? '');
  const defaults = mergeVarDefaults(template.var_defaults);
  const chips = [];

  for (const part of splitPromptParts(prompt)) {
    if (part.type === 'var' && !chips.some((chip) => chip.key === part.key)) {
      chips.push({ key: part.key, label: labelForVar(part.key, defaults) });
    }
  }

  const sortOrder = Number(template.sort_order);
  return {
    ...template,
    id: template.id ?? template.key ?? template.task_type,
    key: template.key ?? '',
    task_type: template.task_type || template.key || 'CUSTOM',
    category: template.category || '',
    title: template.title || template.key || '未命名模板',
    desc: template.desc || '',
    prompt,
    var_defaults: template.var_defaults && typeof template.var_defaults === 'object'
      ? template.var_defaults
      : {},
    schedule,
    enabled: template.enabled !== false,
    sort_order: Number.isFinite(sortOrder) ? sortOrder : 0,
    chips: chips.map((chip) => chip.label),
    defaultName: template.defaultName || template.title || template.key || '新任务',
    defaultDesc: template.defaultDesc || template.desc || '',
    planType: schedule.planType ?? template.planType ?? '',
    freq: schedule.freq ?? template.freq ?? '',
    time: schedule.time ?? template.time ?? '',
    scheduleHint: template.scheduleHint || '',
  };
}

export function emptySegments() {
  return [{ id: `t-${Date.now()}`, type: 'text', value: '' }];
}

/** 保证至少有一段 text，避免 ChipEditor 挂 fallback EditableText 后首字重挂载打断 IME。 */
export function ensureTextSegment(segments) {
  const cur = Array.isArray(segments) ? segments : [];
  if (cur.some((s) => s.type === 'text')) return cur;
  return [...cur, { id: 't-tail', type: 'text', value: '' }];
}

export function templateToSegments(prompt, defaults = VAR_DEFAULTS) {
  const stamp = `s${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
  const parts = splitPromptParts(prompt);
  if (!parts.length) return emptySegments();
  return ensureTextSegment(parts.map((p, i) => (
    p.type === 'var'
      ? { id: `${stamp}-c${i}`, type: 'chip', key: p.key, label: labelForVar(p.key, defaults) }
      : { id: `${stamp}-t${i}`, type: 'text', value: p.value }
  )));
}

export function serializeSegments(segments) {
  return (segments || [])
    .map((s) => (s.type === 'chip' ? String(s.label || '') : String(s.value || '')))
    .join('')
    .replace(/[ \t]+\n/g, '\n')
    .trim();
}

export function removeSegment(segments, id) {
  const next = (segments || []).filter((s) => s.id !== id);
  const merged = [];
  for (const s of next) {
    const last = merged[merged.length - 1];
    if (s.type === 'text' && last?.type === 'text') {
      last.value = `${last.value || ''}${s.value || ''}`;
    } else {
      merged.push({ ...s });
    }
  }
  return ensureTextSegment(merged);
}

export function updateTextSegment(segments, id, value) {
  return (segments || []).map((s) => (s.id === id && s.type === 'text' ? { ...s, value } : s));
}

export function appendPlainText(segments, text) {
  const cur = segments?.length ? segments : emptySegments();
  const joined = serializeSegments(cur);
  if (!text || joined.includes(text)) return cur;
  const last = cur[cur.length - 1];
  if (last?.type === 'text') {
    const prefix = last.value ? `${last.value} ` : '';
    return [...cur.slice(0, -1), { ...last, value: `${prefix}${text}` }];
  }
  return [...cur, { id: `t-${Date.now()}`, type: 'text', value: ` ${text}` }];
}
