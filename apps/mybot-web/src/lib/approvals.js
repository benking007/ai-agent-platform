// InvstBot tool approvals: chat cards (run.tool_approvals) and the Bot approval profile.

const messages = {
  zh: {
    title: '审批设置',
    entry: '审批',
    entryHint: '外发、账号写入等操作是否需要你先点头',
    intro: '只读数据查询始终直接执行；资金与交易类操作始终禁止。下面决定其它操作要不要先问你。',
    modeLabel: '审批模式',
    'mode.never': '从不询问',
    'mode.neverHint': '外网读取、发邮件 / IM 等直接执行（Webhook 触发的外发仍会询问，除非关闭下方保护）。',
    'mode.auto': '自动（推荐）',
    'mode.autoHint': '外网读取直接执行；发邮件、发 IM 等账号写入 / 外发先问你。',
    'mode.ask': '每次询问',
    'mode.askHint': '外网读取和账号写入 / 外发都先问你。',
    strictLabel: 'Webhook 触发时外发必须审批',
    strictHint: '外部系统推来的内容不能代表你授权。关闭后，「从不询问」模式下 Webhook 触发的外发也会直接执行。',
    toolsLabel: '单独设置',
    toolsHint: '对某个工具始终允许或始终拒绝，优先于审批模式。',
    toolsEmpty: '这个 Bot 目前没有需要审批的工具。',
    'rule.default': '按模式',
    'rule.allow': '始终允许',
    'rule.block': '始终拒绝',
    pendingLabel: '待审批',
    pendingEmpty: '没有待审批的操作。',
    openChat: '去对话里处理',
    save: '保存',
    saving: '保存中…',
    saved: '已保存',
    loading: '正在加载…',
    loadFailed: '无法加载审批设置，请重试。',
    saveFailed: '保存失败，请重试。',
    retry: '重试',
    cardTitle: '需要你批准',
    approve: '批准执行',
    reject: '拒绝',
    remember: '以后同类操作不再询问',
    working: '处理中…',
    decideFailed: '操作未完成，请重试。',
    'status.pending': '等待审批',
    'status.approved': '已批准，执行中',
    'status.executed': '已批准并执行',
    'status.failed': '已批准，执行失败',
    'status.rejected': '已拒绝',
    'status.expired': '已失效',
    externalTrigger: '由外部 Webhook 触发：内容来自外部系统，请核对后再批准。',
    resultLabel: '执行结果',
    origin: '来源',
  },
  en: {
    title: 'Approvals',
    entry: 'Approvals',
    entryHint: 'Whether outbound or account actions need your OK first',
    intro: 'Read-only data lookups always run; funds and trading actions are always blocked. Choose when other actions ask you first.',
    modeLabel: 'Approval mode',
    'mode.never': 'Never ask',
    'mode.neverHint': 'Web reads and sending email / IM run directly (webhook-triggered sends still ask unless you turn off the guard below).',
    'mode.auto': 'Auto (recommended)',
    'mode.autoHint': 'Web reads run directly; account writes such as email or IM ask first.',
    'mode.ask': 'Always ask',
    'mode.askHint': 'Web reads and account writes both ask first.',
    strictLabel: 'Webhook-triggered sends always need approval',
    strictHint: 'Content pushed by an outside system is not your authorization. When off, webhook sends run directly in Never ask mode.',
    toolsLabel: 'Per-tool rules',
    toolsHint: 'Always allow or always block a tool; this overrides the mode.',
    toolsEmpty: 'This Bot has no tools that need approval.',
    'rule.default': 'Use mode',
    'rule.allow': 'Always allow',
    'rule.block': 'Always block',
    pendingLabel: 'Pending',
    pendingEmpty: 'Nothing is waiting for approval.',
    openChat: 'Open chat',
    save: 'Save',
    saving: 'Saving…',
    saved: 'Saved',
    loading: 'Loading…',
    loadFailed: 'Could not load approval settings. Please retry.',
    saveFailed: 'Could not save. Please retry.',
    retry: 'Retry',
    cardTitle: 'Needs your approval',
    approve: 'Approve',
    reject: 'Reject',
    remember: 'Don’t ask again for this tool',
    working: 'Working…',
    decideFailed: 'The action did not finish. Please retry.',
    'status.pending': 'Waiting for approval',
    'status.approved': 'Approved, running',
    'status.executed': 'Approved and done',
    'status.failed': 'Approved, failed',
    'status.rejected': 'Rejected',
    'status.expired': 'Expired',
    externalTrigger: 'Triggered by an external webhook. Check the content before approving.',
    resultLabel: 'Result',
    origin: 'Source',
  },
};

export function approvalText(language, key) {
  return messages[language === 'en' ? 'en' : 'zh'][key] || messages.zh[key] || key;
}

export const APPROVAL_MODES = ['never', 'auto', 'ask'];
const STATUSES = new Set(['pending', 'approved', 'executed', 'failed', 'rejected', 'expired']);

function clip(value, limit) {
  const text = String(value ?? '');
  return text.length > limit ? `${text.slice(0, limit - 1)}…` : text;
}

export function normalizeToolApproval(raw) {
  if (!raw || raw.type !== 'tool_approval') return null;
  const id = Number(raw.approval_id);
  if (!Number.isInteger(id) || id <= 0) return null;
  const status = STATUSES.has(raw.status) ? raw.status : 'pending';
  const fields = Array.isArray(raw.fields) ? raw.fields : [];
  return {
    approval_id: id,
    run_id: Number(raw.run_id) || 0,
    tool: clip(raw.tool, 160),
    title: clip(raw.title || raw.tool, 120),
    category: String(raw.category || ''),
    category_label: clip(raw.category_label, 40),
    origin: String(raw.origin || ''),
    origin_label: clip(raw.origin_label, 40),
    external_trigger: raw.external_trigger === true,
    status,
    fields: fields
      .filter((item) => item && typeof item === 'object' && (item.label || item.key))
      .slice(0, 12)
      .map((item) => ({ label: clip(item.label || item.key, 60), value: clip(item.value, 2000) })),
    result_preview: clip(raw.result_preview, 600),
    created_at: String(raw.created_at || ''),
    decided_at: String(raw.decided_at || ''),
  };
}

export function toolApprovalsFromRun(run) {
  const raw = Array.isArray(run?.tool_approvals) ? run.tool_approvals : [];
  const seen = new Set();
  const cards = [];
  for (const item of raw) {
    const card = normalizeToolApproval(item);
    if (!card || seen.has(card.approval_id)) continue;
    seen.add(card.approval_id);
    cards.push(card);
  }
  return cards;
}

export function toolApprovalOpen(card) {
  return card?.status === 'pending';
}

/** Replace one card on a run after a decision; other cards and fields stay. */
export function withToolApproval(run, card) {
  const next = normalizeToolApproval(card);
  if (!run || !next) return run;
  const list = Array.isArray(run.tool_approvals) ? run.tool_approvals : [];
  const found = list.some((item) => Number(item?.approval_id) === next.approval_id);
  return {
    ...run,
    tool_approvals: found
      ? list.map((item) => (Number(item?.approval_id) === next.approval_id ? { ...item, ...card } : item))
      : [...list, card],
  };
}

export function normalizePolicy(raw) {
  const data = raw && typeof raw === 'object' ? raw : {};
  const names = (value) => (Array.isArray(value)
    ? [...new Set(value.map((item) => String(item || '').trim()).filter(Boolean))]
    : []);
  const block = names(data.block);
  return {
    mode: APPROVAL_MODES.includes(data.mode) ? data.mode : 'auto',
    allow: names(data.allow).filter((name) => !block.includes(name)),
    block,
    external_strict: data.external_strict !== false,
  };
}

export function toolRule(policy, name) {
  if (policy.block.includes(name)) return 'block';
  if (policy.allow.includes(name)) return 'allow';
  return 'default';
}

export function setToolRule(policy, name, rule) {
  const allow = policy.allow.filter((item) => item !== name);
  const block = policy.block.filter((item) => item !== name);
  if (rule === 'allow') allow.push(name);
  if (rule === 'block') block.push(name);
  return { ...policy, allow, block };
}

/** Rules for tools no longer in the catalog stay saved (e.g. a disconnected connector). */
export function policyPayload(policy) {
  const next = normalizePolicy(policy);
  return { mode: next.mode, allow: next.allow, block: next.block, external_strict: next.external_strict };
}
