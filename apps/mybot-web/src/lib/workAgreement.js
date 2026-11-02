export const emptyWorkAgreement = () => ({ role: '', research_scope: '', expression_style: '', default_skill_id: '' });
export function normalizeWorkAgreement(value) {
  return Object.fromEntries(Object.keys(emptyWorkAgreement()).map((key) => [key, typeof value?.[key] === 'string' ? value[key] : '']));
}
export function frameworkChoices(items, query = '') {
  const term = query.trim().toLocaleLowerCase();
  return (Array.isArray(items) ? items : []).filter((item) => !term || `${item.name} ${item.description}`.toLocaleLowerCase().includes(term));
}
export function agreementCount(value) { return Object.values(normalizeWorkAgreement(value)).filter((value) => value.trim()).length; }
const zh = {
  title: '角色与工作约定', intro: '为这个机器人设定长期默认值。以下项目均为选填。',
  role: '角色定位', rolePlaceholder: '例如：关注 AI 与半导体的科技行业研究员',
  scope: '研究范围', scopePlaceholder: '例如：美股科技公司，重点分析竞争优势、现金流和增长驱动',
  framework: '默认分析框架', generic: '通用分析（不绑定 Skill）',
  frameworkHint: '分析时默认采用该 Skill 的方法与报告结构；普通问答保持简短。',
  find: '搜索框架名称或用途', loading: '正在加载可用框架…', unavailable: '原框架当前不可用',
  unavailableHint: '原框架已停用、被移除或不再开放。可重新选择；未调整时会采用通用分析并说明限制。',
  empty: '暂无匹配的 Skill。可先在技能管理中启用私有技能，或使用官方技能。',
  official: '官方', shared: '共享', private: '私有',
  style: '表达风格', stylePlaceholder: '例如：中文、结论先行、简洁客观；区分事实、假设与推断',
  precedence: '用户当次明确指定的重点和格式优先于这些默认值。',
  additional: '补充约定', additionalPlaceholder: '保留原有人设，或补充其他工作要求（选填）',
  basic: '基本信息', count: '{count}/4 已设置',
  invalidFramework: '该框架当前不可用于这个 Bot，请刷新列表后重新选择。',
  largeFramework: '该 Skill 的说明过长，请精简后再设为默认框架。',
};
const en = {
  title: 'Role & working defaults', intro: 'Set long-term defaults for this Bot. All fields are optional.',
  role: 'Role', rolePlaceholder: 'E.g. Technology researcher focused on AI and semiconductors',
  scope: 'Research scope', scopePlaceholder: 'E.g. US tech companies: competitive advantages, cash flow and growth drivers',
  framework: 'Default analysis framework', generic: 'General analysis (no Skill binding)',
  frameworkHint: 'Analysis uses this Skill’s method and report structure by default. Simple questions stay brief.',
  find: 'Search framework name or purpose', loading: 'Loading available frameworks…', unavailable: 'Previous framework unavailable',
  unavailableHint: 'The previous Skill is disabled, removed or no longer assigned. Choose another; otherwise analysis uses general guidance and discloses the limitation.',
  empty: 'No matching Skills. Activate a private Skill in Skills management, or use an official Skill.',
  official: 'Official', shared: 'Shared', private: 'Private',
  style: 'Writing style', stylePlaceholder: 'E.g. Conclusions first, concise and objective; separate facts, assumptions and inferences',
  precedence: 'Explicit priorities and formatting in the current request take precedence over these defaults.',
  additional: 'Additional instructions', additionalPlaceholder: 'Keep the existing persona or add other working instructions (optional)',
  basic: 'Basic information', count: '{count}/4 configured',
  invalidFramework: 'This framework is unavailable to this Bot. Refresh the list and choose again.',
  largeFramework: 'The Skill instructions are too long. Shorten them before using it as the default framework.',
};
export function workAgreementText(language, key, values = {}) {
  const template = (language === 'en' ? en : zh)[key] || key;
  return template.replace(/\{(\w+)\}/g, (match, name) => values[name] ?? match);
}
