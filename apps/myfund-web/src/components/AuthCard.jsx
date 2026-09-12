/**
 * 登录/注册共用居中卡片
 * props: { title, subtitle, children }
 */
import LogoMark from './LogoMark.jsx';
import { useTranslation } from '../lib/i18n.js';

export default function AuthCard({ title, subtitle, children }) {
  const { t } = useTranslation();
  return (
    <div className="auth-page">
      <div className="auth-card">
        <div className="auth-brand">
          <div className="auth-logo">
            <LogoMark className="auth-logo-mark" />
            <span className="auth-logo-text">
              myfund<sup className="logo-domain">.work</sup>
            </span>
          </div>
          <p className="auth-slogan">{t('common.slogan')}</p>
          <p className="auth-category">{t('common.category')}</p>
        </div>
        <h1 className="auth-title">{title}</h1>
        {subtitle && <p className="auth-subtitle">{subtitle}</p>}
        {children}
      </div>
    </div>
  );
}
