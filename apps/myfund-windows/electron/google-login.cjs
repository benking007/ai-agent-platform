const { randomBytes, createHash } = require('node:crypto');
const { setTimeout: sleep } = require('node:timers/promises');
const { redactAuth } = require('./security.cjs');
const BASE = 'https://myfund.work';
const FLOW = /^[A-Za-z0-9_-]{43}$/;

function authorizeUrl(value, flowId) {
  const url = new URL(value);
  if (url.origin !== BASE || url.username || url.password || url.pathname !== '/api/auth/oauth/google'
      || url.hash || url.searchParams.size !== 1 || url.searchParams.get('desktop_flow') !== flowId || !FLOW.test(flowId)) {
    throw new Error('登录地址校验失败，请重试');
  }
  return url.href;
}

function createGoogleLogin({ shell, vault, focus, fetchImpl = fetch, delay = sleep, timeoutMs = 600000, pollMs = 2000 }) {
  let active;
  const request = async (route, body, signal) => {
    const response = await fetchImpl(`${BASE}/api/auth/oauth/google/desktop/${route}`, {
      method: 'POST', credentials: 'omit', redirect: 'error',
      headers: { 'content-type': 'application/json', accept: 'application/json' },
      body: JSON.stringify(body), signal: AbortSignal.any([signal, AbortSignal.timeout(30000)]),
    });
    if (!response.ok) {
      const error = new Error(response.status === 404 || response.status === 405
        ? '服务端尚未提供桌面 Google 登录，请更新服务端后重试'
        : response.status === 400 ? '登录请求已过期或无法验证，请重新登录'
          : response.status === 501 ? 'Google 登录暂未启用' : 'Google 登录服务暂时不可用，请重试');
      error.status = response.status; throw error;
    }
    try { return await response.json(); }
    catch { const error = new Error('Google 登录服务返回了无效响应，请重试'); error.status = 422; throw error; }
  };
  const cancelRemote = async flow => {
    if (!flow.id) return;
    await request('cancel', { flow_id: flow.id, code_verifier: flow.verifier }, new AbortController().signal).catch(() => {});
  };
  return {
    login() {
      if (active) return active.promise;
      if (vault.token) return Promise.reject(new Error('当前已有登录账户，请先退出登录'));
      if (vault.available && !vault.available()) return Promise.reject(new Error('系统安全存储不可用，无法开始 Google 登录'));
      const flow = { controller: new AbortController(), verifier: randomBytes(32).toString('base64url') };
      active = flow;
      flow.promise = (async () => {
        const signal = flow.controller.signal;
        const timer = setTimeout(() => flow.controller.abort(new Error('等待 Google 登录超时，请重试')), timeoutMs);
        let savedToken;
        try {
          const start = await request('start', { code_challenge: createHash('sha256').update(flow.verifier).digest('base64url') }, signal);
          signal.throwIfAborted();
          flow.id = start.flow_id;
          flow.url = authorizeUrl(start.authorize_url, flow.id);
          await shell.openExternal(flow.url);
          signal.throwIfAborted();
          for (;;) {
            let result;
            try { result = await request('poll', { flow_id: flow.id, code_verifier: flow.verifier }, signal); }
            catch (error) {
              signal.throwIfAborted();
              if (!error.status || [429, 502, 503, 504].includes(error.status)) { await delay(pollMs, undefined, { signal }); continue; }
              throw error;
            }
            signal.throwIfAborted();
            if (result.status === 'complete') {
              const { payload, token } = redactAuth(result.session || {});
              if (!token || typeof token !== 'string' || token.length > 16384 || !payload.username || vault.token) {
                throw new Error('Google 登录结果无效或账户状态已改变，请重试');
              }
              savedToken = token;
              await vault.save(token);
              signal.throwIfAborted();
              focus?.(); return payload;
            }
            if (result.status === 'error') throw new Error(result.error === 'cancelled' ? 'Google 登录已取消'
              : result.error === 'account_disabled' ? '账号已禁用' : 'Google 授权失败，请重试');
            if (result.status !== 'pending') throw new Error('Google 登录响应无效，请重试');
            await delay(pollMs, undefined, { signal });
          }
        } catch (error) {
          if (savedToken && vault.token === savedToken) await vault.clear();
          // Best-effort cleanup is bounded and does not delay error feedback.
          void cancelRemote(flow);
          if (signal.aborted) throw signal.reason || new Error('Google 登录已取消');
          throw error;
        } finally { clearTimeout(timer); }
      })().finally(() => { if (active === flow) active = undefined; });
      return flow.promise;
    },
    async cancel() {
      const flow = active;
      if (!flow) return;
      flow.controller.abort(new Error('Google 登录已取消'));
      await flow.promise.catch(() => {});
    },
    async reopen() {
      if (!active?.url || active.controller.signal.aborted) throw new Error('没有正在进行的 Google 登录');
      await shell.openExternal(active.url);
    },
  };
}
module.exports = { createGoogleLogin, authorizeUrl };
