import { fetch as expoFetch } from 'expo/fetch';

import { API_BASE_URL } from './config';
import { CONTRACT_HEADER, CONTRACT_VERSION, paths } from './contract.ts';
import { followRun, type StreamFetch } from './runStream.ts';
import type { SseEvent } from './sse.ts';
import type { Run } from './thread.ts';
import { getToken } from './session';

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

type Listener = () => void;
const unauthorizedListeners = new Set<Listener>();

/** The root layout signs out when any call answers 401. */
export function onUnauthorized(listener: Listener): () => void {
  unauthorizedListeners.add(listener);
  return () => unauthorizedListeners.delete(listener);
}

async function baseHeaders(): Promise<Record<string, string>> {
  const headers: Record<string, string> = { Accept: 'application/json', [CONTRACT_HEADER]: CONTRACT_VERSION };
  const token = await getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  return headers;
}

function messageFrom(data: unknown, status: number): string {
  const detail = (data as { detail?: unknown } | null)?.detail;
  if (typeof detail === 'string' && detail) return detail;
  if (detail && typeof detail === 'object' && typeof (detail as { message?: unknown }).message === 'string') {
    return (detail as { message: string }).message;
  }
  if (status >= 500) return '服务暂时不可用，请稍后再试';
  return `请求失败（${status}）`;
}

export async function request<T>(path: string, { method = 'GET', body, signal }: { method?: string; body?: unknown; signal?: AbortSignal } = {}): Promise<T> {
  const headers = await baseHeaders();
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (!['GET', 'HEAD'].includes(method)) headers['Idempotency-Key'] = globalThis.crypto?.randomUUID?.() || `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      method,
      headers,
      body: body === undefined ? undefined : JSON.stringify(body),
      signal,
    });
  } catch {
    throw new ApiError('网络不稳定，请检查连接后重试', 0);
  }
  const text = await response.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { detail: text };
    }
  }
  let status = response.status;
  let ok = response.ok;
  const accepted = data as { service_command?: { id: string; poll_path: string } } | null;
  if (status === 202 && accepted?.service_command) {
    const id = accepted.service_command.id;
    const pollPath = `/api/v1/service-commands/${id}`;
    if (!/^[a-f0-9-]{36}$/.test(id) || accepted.service_command.poll_path !== pollPath) throw new ApiError('请求暂时无法处理，请稍后重试', 503);
    const deadline = Date.now() + 25 * 60 * 1000;
    while (true) {
      const answer = await request<{ service_command: { id: string; result?: { status: number; body: unknown } } }>(pollPath, { signal });
      if (answer?.service_command?.id !== id) throw new ApiError('请求暂时无法处理，请稍后重试', 503);
      if (answer.service_command.result) {
        status = answer.service_command.result.status;
        ok = status >= 200 && status < 300;
        data = answer.service_command.result.body;
        break;
      }
      if (Date.now() >= deadline) throw new ApiError('请求仍在处理中，请稍后查看原记录', 503);
      await new Promise<void>((resolve, reject) => {
        if (signal?.aborted) { reject(signal.reason); return; }
        const onAbort = () => { clearTimeout(timer); reject(signal?.reason); };
        const timer = setTimeout(() => { signal?.removeEventListener('abort', onAbort); resolve(); }, 1000);
        signal?.addEventListener('abort', onAbort, { once: true });
      });
    }
  }
  if (!ok) {
    if (status === 401) unauthorizedListeners.forEach((listener) => listener());
    throw new ApiError(messageFrom(data, status), status);
  }
  return data as T;
}

export type Bot = { id: number; name: string; persona?: string; enabled?: boolean; latest_reply?: string };
export type LoginResult = { id: number; email: string; username: string; token: string };
export type Schedule = {
  id: number;
  bot_id: number | null;
  name: string;
  description?: string;
  enabled: boolean;
  status?: string;
  schedule_type: string;
  schedule_value: string;
};
export type WatchItem = { id: number; symbol: string; name: string; type: string; market?: string | null; exchange?: string | null };
export type SearchHit = { code: string; name: string; type: string; market?: string | null; exchange?: string | null };
export type MicroApp = {
  id: string;
  title: string;
  summary: string;
  phase: string;
  published_version: number;
  share: { token: string; share_path: string } | null;
  updated_at: string;
};
export type DeviceState = { enabled: boolean; ready: boolean; device_count: number; registered: boolean };
export type PushPref = { all_finishes: boolean };

export const api = {
  captcha: () => request<{ captcha_id: string; captcha_image: string }>(paths.captcha()),
  login: (body: { email: string; password: string; captcha_id: string; captcha_text: string }) =>
    request<LoginResult>(paths.login(), { method: 'POST', body }),
  loginCode: (body: { email: string; captcha_id: string; captcha_text: string }) =>
    request<{ ok?: boolean }>(paths.loginCode(), { method: 'POST', body }),
  loginCodeVerify: (body: { email: string; code: string }) =>
    request<LoginResult>(paths.loginCodeVerify(), { method: 'POST', body }),
  me: () => request<{ id: number; email: string; username: string }>(paths.me()),

  bots: () => request<{ bots: Bot[] }>(paths.bots()),
  bot: (botId: number) => request<Bot>(paths.bot(botId)),
  runs: (botId: number, beforeId?: number) =>
    request<{ runs: Run[]; has_more: boolean }>(paths.runs(botId, { limit: 20, beforeId })),
  send: (botId: number, text: string, clientRequestId: string) =>
    request<{ run_id: number; status: string }>(paths.send(botId), {
      method: 'POST',
      body: { text, client_request_id: clientRequestId },
    }),
  cancelRun: (botId: number, runId: number) => request(paths.cancelRun(botId, runId), { method: 'POST', body: {} }),
  confirmApproval: (botId: number, id: number) => request(paths.confirmApproval(botId, id), { method: 'POST', body: {} }),
  cancelApproval: (botId: number, id: number) => request(paths.cancelApproval(botId, id), { method: 'POST', body: {} }),

  schedules: (botId: number) => request<{ items: Schedule[] }>(paths.schedules(botId)),
  setScheduleEnabled: (botId: number, taskId: number, enabled: boolean) =>
    request<unknown>(paths.schedule(botId, taskId), { method: 'PATCH', body: { enabled } }),
  runSchedule: (botId: number, taskId: number) => request<unknown>(paths.runSchedule(botId, taskId), { method: 'POST' }),

  watchlist: () => request<{ items: WatchItem[] }>(paths.watchlist()),
  quotes: () => request<{ items: { id: number; price?: number | null; change_pct?: number | null }[] }>(paths.quotes()),
  search: (q: string) => request<{ items: SearchHit[] }>(paths.searchInstruments(q)),
  addWatch: (hit: SearchHit) =>
    request<WatchItem>(paths.watchlist(), {
      method: 'POST',
      body: { symbol: hit.code, name: hit.name || '', type: hit.type, market: hit.market || undefined, exchange: hit.exchange || undefined },
    }),

  microApps: () => request<{ items: MicroApp[] }>(paths.microApps()),
  shareMicroApp: (appId: string) => request<{ token: string; share_path: string }>(paths.microAppShare(appId), { method: 'POST', body: {} }),

  pushPref: () => request<PushPref>(paths.pushPref()),
  setPushPref: (allFinishes: boolean) => request<PushPref>(paths.pushPref(), { method: 'PATCH', body: { all_finishes: allFinishes } }),
  device: (token: string) => request<DeviceState>(paths.pushDevice(token)),
  registerDevice: (token: string, platform: string) =>
    request<DeviceState>(paths.pushDevice(), { method: 'PUT', body: { token, platform } }),
  unregisterDevice: (token: string) => request<DeviceState>(paths.pushDevice(), { method: 'DELETE', body: { token } }),
};

export function streamRun(botId: number, runId: number, options: { after?: number; signal: AbortSignal; onEvent: (event: SseEvent) => void }) {
  return followRun({
    fetchImpl: expoFetch as unknown as StreamFetch,
    urlFor: (after) => `${API_BASE_URL}${paths.stream(botId, runId, after)}`,
    headers: baseHeaders,
    onEvent: options.onEvent,
    signal: options.signal,
    after: options.after,
  });
}
