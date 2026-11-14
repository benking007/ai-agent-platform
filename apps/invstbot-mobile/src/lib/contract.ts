/**
 * InvstBot public API v1 (see services/invstbot/README.md). Every call the app
 * makes is listed here so the backend contract test can check that each path is
 * served by the standalone InvstBot profile (legacy routes unmounted).
 */

export const CONTRACT_VERSION = '1';
export const CONTRACT_HEADER = 'InvstBot-Contract';

const part = (value: string | number) => encodeURIComponent(String(value));

function withQuery(path: string, query: Record<string, string | number | undefined | null>): string {
  const pairs = Object.entries(query)
    .filter(([, value]) => value !== undefined && value !== null && value !== '')
    .map(([key, value]) => `${encodeURIComponent(key)}=${encodeURIComponent(String(value))}`);
  return pairs.length ? `${path}?${pairs.join('&')}` : path;
}

export const paths = {
  captcha: () => '/api/v1/auth/captcha',
  login: () => '/api/v1/auth/login',
  loginCode: () => '/api/v1/auth/login/code',
  loginCodeVerify: () => '/api/v1/auth/login/code/verify',
  me: () => '/api/v1/auth/me',

  bots: () => '/api/v1/bots',
  bot: (botId: number) => `/api/v1/bots/${part(botId)}`,
  runs: (botId: number, opts: { limit?: number; beforeId?: number } = {}) =>
    withQuery(`/api/v1/bots/${part(botId)}/runs`, { limit: opts.limit, before_id: opts.beforeId }),
  send: (botId: number) => `/api/v1/bots/${part(botId)}/messages`,
  stream: (botId: number, runId: number, after = 0) =>
    withQuery(`/api/v1/bots/${part(botId)}/runs/${part(runId)}/stream`, { after }),
  cancelRun: (botId: number, runId: number) => `/api/v1/bots/${part(botId)}/runs/${part(runId)}/cancel`,
  confirmApproval: (botId: number, approvalId: number) =>
    `/api/v1/bots/${part(botId)}/task-approvals/${part(approvalId)}/confirm`,
  cancelApproval: (botId: number, approvalId: number) =>
    `/api/v1/bots/${part(botId)}/task-approvals/${part(approvalId)}/cancel`,

  schedules: (botId: number) => `/api/v1/bots/${part(botId)}/schedules`,
  schedule: (botId: number, taskId: number) => `/api/v1/bots/${part(botId)}/schedules/${part(taskId)}`,
  runSchedule: (botId: number, taskId: number) =>
    `/api/v1/bots/${part(botId)}/schedules/${part(taskId)}/editor/run`,

  watchlist: () => '/api/v1/watchlist',
  quotes: () => withQuery('/api/v1/watchlist/quotes', { type: 'stock,hk,us,fund' }),
  searchInstruments: (q: string) => withQuery('/api/v1/search/local', { q, limit: 12 }),

  microApps: () => '/api/v1/micro-apps',
  microAppShare: (appId: string) => `/api/v1/micro-apps/${part(appId)}/share`,

  pushPref: () => '/api/v1/bots/push',
  pushDevice: (token?: string) => withQuery('/api/v1/bots/push/device', { token }),
};
