export const PAYMENT_CHECKOUT_BASE = 'https://by.1234500000.com/myfund/10171SZfcSHmZJUq';
export const PAYMENT_GID = '20096';
export const RECHARGE_TIERS = [25, 50, 100];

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
