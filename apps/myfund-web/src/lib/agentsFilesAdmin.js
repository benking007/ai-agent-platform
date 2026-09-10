export const FILE_ROLES = ['invest', 'creator', 'executor', 'summarize', 'automation'];

// 每个角色的展示名称与描述走 i18n；未配置的角色回退为原始 role key。
const ROLE_META = {
  automation: {
    labelKey: 'admin.agentRole.automation',
    descKey: 'admin.agentRole.automationDesc',
  },
};

export function roleLabelKey(role) {
  return ROLE_META[role]?.labelKey || null;
}

export function roleDescKey(role) {
  return ROLE_META[role]?.descKey || null;
}

export function normalizeItems(payload) {
  if (!Array.isArray(payload?.items)) throw new Error('Agent 约束文件列表响应格式无效');
  const byRole = new Map(payload.items.map((item) => [item.role, item]));
  return FILE_ROLES.map((role) => {
    const item = byRole.get(role) || {};
    return {
      role,
      file: String(item.file || `AGENTS.${role}.md`),
      exists: Boolean(item.exists),
      content: typeof item.content === 'string' ? item.content : null,
    };
  });
}
