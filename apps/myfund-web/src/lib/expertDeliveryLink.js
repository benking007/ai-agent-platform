/**
 * mybot 专家 pill 深链约定。
 *
 * myfund-web 没有 ExpertCall 详情页，也没有 workbench / agent 路由。
 * 最近的真实入口是工作台首页 `/`（https://myfund.work/）。
 * pill 把上下文接到查询参数上，而不是发明假页面：
 *
 *   https://myfund.work/?expert_call_id=<exp_…>&session_id=mybot:<bot_id>:<run_id>
 *
 * 不用 `session`：那是 myfund 聊天 UUID（见 chatSession.normalizeSessionId）。
 * mybot 的 `session_id=mybot:…` 不是合法聊天会话，写到 `session` 会被丢掉。
 * NewTask / Chat 用 `new URLSearchParams(searchParams)` 回写 URL，会保留这两个参数。
 */

export const EXPERT_DELIVERY_WORKBENCH = 'https://myfund.work/';
export const EXPERT_CALL_ID_PARAM = 'expert_call_id';
export const SESSION_ID_PARAM = 'session_id';

export function buildExpertDeliveryUrl({
  base = EXPERT_DELIVERY_WORKBENCH,
  expertCallId = '',
  sessionId = '',
} = {}) {
  const url = new URL(String(base || EXPERT_DELIVERY_WORKBENCH), EXPERT_DELIVERY_WORKBENCH);
  const callId = String(expertCallId || '').trim();
  const sid = String(sessionId || '').trim();
  if (callId) url.searchParams.set(EXPERT_CALL_ID_PARAM, callId);
  if (sid) url.searchParams.set(SESSION_ID_PARAM, sid);
  return url.toString();
}

export function parseExpertDeliveryParams(search) {
  const raw = typeof search === 'string'
    ? search
    : (search == null ? '' : String(search));
  const params = new URLSearchParams(raw.startsWith('?') ? raw.slice(1) : raw);
  return {
    expertCallId: params.get(EXPERT_CALL_ID_PARAM) || '',
    sessionId: params.get(SESSION_ID_PARAM) || '',
  };
}

export function preserveExpertDeliveryParams(current, next) {
  const from = parseExpertDeliveryParams(current);
  const params = next instanceof URLSearchParams
    ? new URLSearchParams(next)
    : new URLSearchParams(next || '');
  if (from.expertCallId && !params.get(EXPERT_CALL_ID_PARAM)) {
    params.set(EXPERT_CALL_ID_PARAM, from.expertCallId);
  }
  if (from.sessionId && !params.get(SESSION_ID_PARAM)) {
    params.set(SESSION_ID_PARAM, from.sessionId);
  }
  return params;
}
