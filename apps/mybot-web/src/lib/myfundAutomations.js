/**
 * 高级编辑打开 myfund-web Automations（新标签）。
 *
 * 生产站点是 https://myfund.work ，路由与 apps/myfund-web 一致：
 * - 列表 /automations
 * - 单条 /automations/:id/edit
 *
 * bot.myfund.work 上没有这套页面，所以不用相对路径。
 */
export const MYFUND_AUTOMATIONS_ORIGIN = 'https://myfund.work';

export function myfundAutomationsUrl(taskId) {
  const base = `${MYFUND_AUTOMATIONS_ORIGIN}/automations`;
  const id = String(taskId ?? '').trim();
  if (!id) return base;
  return `${base}/${encodeURIComponent(id)}/edit`;
}
