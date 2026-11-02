export const emptyWorkAgreement = () => ({ role: '', research_scope: '', expression_style: '', default_skill_id: '' });
export function normalizeWorkAgreement(value) {
  return Object.fromEntries(Object.keys(emptyWorkAgreement()).map((key) => [key, typeof value?.[key] === 'string' ? value[key] : '']));
}
export function frameworkChoices(items, query = '') {
  const term = query.trim().toLocaleLowerCase();
  return (Array.isArray(items) ? items : []).filter((item) => item.scope === 'private' && (!term || `${item.name} ${item.description}`.toLocaleLowerCase().includes(term)));
}
export function agreementCount(value) { return Object.values(normalizeWorkAgreement(value)).filter((value) => value.trim()).length; }
const zh = {
  title: '角色与工作约定', intro: '为这个机器人设定长期默认值。以下项目均为选填。',
  role: '角色定位', rolePlaceholder: '例如：关注 AI 与半导体的科技行业研究员',
  scope: '研究范围', scopePlaceholder: '例如：美股科技公司，重点分析竞争优势、现金流和增长驱动',
  framework: '默认分析框架', generic: '通用分析（不绑定 Skill）',
  frameworkHint: '仅可绑定该 Bot 已启用的私有 Skill。分析时采用其方法与报告结构；普通问答保持简短。',
  createSkill: '创建 Skill',
  find: '搜索框架名称或用途', loading: '正在加载可用框架…', unavailable: '原框架当前不可用',
  unavailableHint: '原框架已停用、被移除或不属于该 Bot 的私有 Skill。请选择其他私有 Skill，或改为通用分析。',
  empty: '暂无匹配的私有 Skill，可在该 Bot 的技能管理中创建并启用。',
  official: '官方', shared: '共享', private: '私有',
  style: '表达风格', stylePlaceholder: '例如：中文、结论先行、简洁客观；区分事实、假设与推断',
  precedence: '用户当次明确指定的重点和格式优先于这些默认值。',
  additional: '补充约定', additionalPlaceholder: '保留原有人设，或补充其他工作要求（选填）',
  basic: '基本信息', count: '{count}/4 已设置',
  invalidFramework: '仅可选择该 Bot 已启用的私有 Skill，请重新选择。',
  largeFramework: '该 Skill 的说明过长，请精简后再设为默认框架。',
};
const en = {
  title: 'Role & working defaults', intro: 'Set long-term defaults for this Bot. All fields are optional.',
  role: 'Role', rolePlaceholder: 'E.g. Technology researcher focused on AI and semiconductors',
  scope: 'Research scope', scopePlaceholder: 'E.g. US tech companies: competitive advantages, cash flow and growth drivers',
  framework: 'Default analysis framework', generic: 'General analysis (no Skill binding)',
  frameworkHint: 'Only this Bot’s enabled private Skills can be bound. Analysis follows the selected method and report structure; simple questions stay brief.',
  createSkill: 'Create Skill',
  find: 'Search framework name or purpose', loading: 'Loading available frameworks…', unavailable: 'Previous framework unavailable',
  unavailableHint: 'The previous Skill is disabled, removed or not private to this Bot. Choose another private Skill or general analysis.',
  empty: 'No matching private Skills. Create and activate one in this Bot’s Skills management.',
  official: 'Official', shared: 'Shared', private: 'Private',
  style: 'Writing style', stylePlaceholder: 'E.g. Conclusions first, concise and objective; separate facts, assumptions and inferences',
  precedence: 'Explicit priorities and formatting in the current request take precedence over these defaults.',
  additional: 'Additional instructions', additionalPlaceholder: 'Keep the existing persona or add other working instructions (optional)',
  basic: 'Basic information', count: '{count}/4 configured',
  invalidFramework: 'Choose an enabled private Skill belonging to this Bot.',
  largeFramework: 'The Skill instructions are too long. Shorten them before using it as the default framework.',
};
export function workAgreementText(language, key, values = {}) {
  const template = (language === 'en' ? en : zh)[key] || key;
  return template.replace(/\{(\w+)\}/g, (match, name) => values[name] ?? match);
}
