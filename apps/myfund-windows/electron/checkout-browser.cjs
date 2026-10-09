const { createIsolatedBrowser, failurePage } = require('./isolated-browser.cjs');
const CHECKOUT_BASE = 'https://by.1234500000.com/myfund/10171SZfcSHmZJUq';
const TIERS = new Set([25, 50, 100]);
const PAYMENT_HOSTS = ['alipay.com', 'tenpay.com', 'weixin.qq.com'];

function checkoutUrl({ username, money } = {}) {
  if (!TIERS.has(money) || typeof username !== 'string' || !username.trim()
    || username.length > 128 || /[\x00-\x1f\x7f]/.test(username)) throw new Error('Invalid checkout request');
  const url = new URL(CHECKOUT_BASE);
  url.search = new URLSearchParams({ gid: '20096', money: String(money), ex: username }).toString();
  return url.href;
}
function paymentNavigationAllowed(raw) {
  try {
    const url = new URL(raw);
    return url.protocol === 'https:' && !url.username && !url.password && !url.port
      && (url.hostname === 'by.1234500000.com' || url.hostname === 'myfund.work'
        || PAYMENT_HOSTS.some(host => url.hostname === host || url.hostname.endsWith('.' + host)));
  } catch { return false; }
}
function createCheckoutBrowser(dependencies, options = {}) {
  return createIsolatedBrowser(dependencies, { ...options, urlForRequest: checkoutUrl,
    allowedNavigation: paymentNavigationAllowed, label: '充值', partitionPrefix: 'myfund-checkout-',
    reloadLabel: '刷新充值页', errorPage: { title: '充值页面暂时无法打开' },
    differentRequestMessage: 'Close the existing checkout before choosing another amount' });
}
module.exports = { CHECKOUT_BASE, checkoutUrl, paymentNavigationAllowed, failurePage, createCheckoutBrowser };
