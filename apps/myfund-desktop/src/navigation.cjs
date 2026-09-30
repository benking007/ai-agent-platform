'use strict';

const APP_URL = new URL('https://myfund.work/');
const API_BASE_URL = new URL('/api', APP_URL).toString();
const API_HEALTH_URL = new URL('/api/health', APP_URL).toString();

// Google OAuth must complete in the same Electron profile as MyFund's callback.
const IN_APP_HOSTS = new Set([
  APP_URL.hostname,
  'accounts.google.com',
  'oauth2.googleapis.com',
  'www.google.com',
]);

/**
 * Classify top-level navigation. Only MyFund and the minimal Google OAuth
 * hosts stay in the app; unrelated HTTPS links open in the system browser.
 */
function classifyNavigation(rawUrl) {
  let url;
  try {
    url = new URL(rawUrl);
  } catch {
    return 'deny';
  }

  if (url.protocol === 'mailto:') return 'external';
  if (url.protocol !== 'https:' || url.username || url.password) return 'deny';
  if (IN_APP_HOSTS.has(url.hostname.toLowerCase())) return 'in-app';
  return 'external';
}

module.exports = {
  APP_URL: APP_URL.toString(),
  API_BASE_URL,
  API_HEALTH_URL,
  classifyNavigation,
};
