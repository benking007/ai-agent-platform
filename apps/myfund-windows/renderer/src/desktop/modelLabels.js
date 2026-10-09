export function desktopModelLabel(option, language = 'zh') {
  const key = option?.value ?? option?.id;
  if (key === 'flash') return language === 'en' ? 'Fast' : '快速';
  if (key === 'pro') return language === 'en' ? 'Professional' : '专业';
  return option?.label;
}
