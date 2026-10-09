import { useSearchParams } from 'react-router-dom';
import AuthCard from '../components/AuthCard.jsx';
import { useTranslation } from '../lib/i18n.js';

// Informational only. Never exchange a code or persist a browser session here.
export default function DesktopGoogleComplete() {
  const [params] = useSearchParams();
  const { language } = useTranslation();
  const en = language === 'en';
  const result = params.get('result');
  const title = result === 'complete' ? (en ? 'Return to MyFund' : '请返回 MyFund 客户端')
    : (en ? 'Google sign-in was not completed' : 'Google 登录未完成');
  const detail = result === 'complete'
    ? (en ? 'The browser step is complete. MyFund will securely retrieve the result. You can close this tab; check the app for the final sign-in status.' : '浏览器授权步骤已完成，客户端会安全领取登录结果。可以关闭此标签页，最终登录状态请以客户端为准。')
    : (en ? 'Return to the app to retry. If you cancelled, no desktop session will be created.' : '请返回客户端重试。若你取消了授权，客户端不会据此登录。');
  return <AuthCard title={title}><p role="status" style={{ lineHeight: 1.8 }}>{detail}</p></AuthCard>;
}
