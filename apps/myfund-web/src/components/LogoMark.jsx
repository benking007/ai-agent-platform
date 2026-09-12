/**
 * 品牌柱状图图标（4 根柱：短→中→最高→次高）。
 * 颜色跟随 currentColor（侧栏 / 登录卡片均可复用）。
 */
import { useTranslation } from '../lib/i18n.js';

export default function LogoMark({ className = '' }) {
  return (
    <span className={`sidebar-mark ${className}`.trim()} aria-hidden="true">
      <i />
      <i />
      <i />
      <i />
    </span>
  );
}

/** 中文品牌行「麦复 myfund」；英文界面保持 myfund.work。 */
export function BrandWordmark({ className = 'auth-logo-text' }) {
  const { t, language } = useTranslation();
  if (language === 'zh') {
    return (
      <span className={className}>
        {t('common.appName')} <span className="brand-en">myfund</span>
      </span>
    );
  }
  return (
    <span className={className}>
      myfund<sup className="logo-domain">.work</sup>
    </span>
  );
}
