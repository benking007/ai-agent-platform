/**
 * 编辑资料提交体组装。
 *
 * 邮箱在本页只读（改邮箱走邮件两步验证），但表单状态里一直带着它；
 * 整表提交会把只读邮箱一起发给后端，后端按「变更邮箱」拒绝整次保存，
 * 结果显示名/头像/颜色/主题全都存不了。这里统一剔除邮箱字段。
 */
export function buildProfilePatch(profile = {}, { theme, language } = {}) {
  const payload = {
    display_name: String(profile.display_name ?? '').trim(),
    avatar_type: profile.avatar_type === 'image' ? 'image' : 'text',
    avatar_text: String(profile.avatar_text ?? '').trim().slice(0, 2),
    avatar_color: profile.avatar_color,
  };
  const preferences = {};
  if (theme) preferences.theme = theme;
  if (language) preferences.language = language;
  if (Object.keys(preferences).length > 0) payload.preferences = preferences;
  return payload;
}
