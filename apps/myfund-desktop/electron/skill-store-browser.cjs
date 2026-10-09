const { createIsolatedBrowser } = require('./isolated-browser.cjs');
const SKILL_STORE_URL = 'https://skillpay.alipay.com/public/myfund';
function storeNavigationAllowed(raw) {
  try {
    const url = new URL(raw);
    return url.protocol === 'https:' && !url.username && !url.password && !url.port
      && (url.hostname === 'alipay.com' || url.hostname.endsWith('.alipay.com') || url.hostname === 'myfund.work');
  } catch { return false; }
}
function createSkillStoreBrowser(dependencies, options = {}) {
  // The renderer cannot supply a URL or account/order data to this public store.
  return createIsolatedBrowser(dependencies, { ...options, urlForRequest: () => SKILL_STORE_URL,
    allowedNavigation: storeNavigationAllowed, label: 'Skill 商店', partitionPrefix: 'myfund-skill-store-', width: 1120,
    reloadLabel: '刷新 Skill 商店', errorPage: { title: 'Skill 商店暂时无法打开', retry: '重新打开 Skill 商店',
      description: '可能是网络异常、页面加载超时，或商店跳转到了尚未支持的地址。请重试或使用系统浏览器打开。', note: '' } });
}
module.exports = { SKILL_STORE_URL, storeNavigationAllowed, createSkillStoreBrowser };
