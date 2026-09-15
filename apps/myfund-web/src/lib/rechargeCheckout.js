export const PAYMENT_CHECKOUT_BASE = 'https://by.1234500000.com/myfund/10171SZfcSHmZJUq';
export const PAYMENT_GID = '20096';
export const RECHARGE_TIERS = [25, 50, 100];
export const POINTS_PER_YUAN = 200;

export function yuanToPoints(yuan) {
  return Number(yuan) * POINTS_PER_YUAN;
}

export const RECHARGE_IFRAME_READY_MS = 5000;
/** HTTPS→HTTPS 仍带 Referer，便于收银台风控识别来源；仅在降级到 HTTP 时不传。 */
export const RECHARGE_IFRAME_REFERRER_POLICY = 'no-referrer-when-downgrade';

export function buildRechargeCheckoutUrl(username, money) {
  const params = new URLSearchParams({
    gid: String(PAYMENT_GID),
    money: String(money),
    ex: String(username ?? ''),
  });
  return `${PAYMENT_CHECKOUT_BASE}?${params.toString()}`;
}

export function openRechargeCheckout(username, money, openWindow) {
  const url = buildRechargeCheckoutUrl(username, money);
  const open = openWindow || ((nextUrl, target, features) => window.open(nextUrl, target, features));
  open(url, '_blank', 'noopener');
  return url;
}
