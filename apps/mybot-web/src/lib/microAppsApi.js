import { request } from '../api.js';

const BASE = '/api/mybot/micro-apps';
const TOKEN = /^[A-Za-z0-9_-]{1,256}$/;
const SHARE = /^\/micro-share\/[A-Za-z0-9_-]{1,256}$/;
const part = (value) => encodeURIComponent(String(value));

async function publicRequest(token, { method = 'GET', body, signal } = {}) {
  if (!TOKEN.test(String(token || ''))) throw Object.assign(new Error('Share unavailable'), { status: 404 });
  const response = await fetch(`/api/public/micro-apps/${token}${body ? '/data' : ''}`, {
    method, headers: { Accept: 'application/json', ...(body ? { 'Content-Type': 'application/json' } : {}) },
    credentials: 'omit', cache: 'no-store', referrerPolicy: 'no-referrer',
    body: body ? JSON.stringify(body) : undefined, signal,
  });
  if (!response.ok) throw Object.assign(new Error('The shared app could not be loaded.'), { status: response.status });
  return response.json();
}

export const microAppsApi = {
  list: (options) => request(BASE, options),
  create: (body) => request(BASE, { method: 'POST', body }),
  get: (id, options) => request(`${BASE}/${part(id)}`, options),
  generationModel: (botId, options) => {
    const bot = Number(botId);
    const query = Number.isSafeInteger(bot) && bot > 0 ? `?bot_id=${bot}` : '';
    return request(`${BASE}/generation-model${query}`, options);
  },
  generate: (id, body) => request(`${BASE}/${part(id)}/generate`, { method: 'POST', body }),
  run: (id, runId, options) => request(`${BASE}/${part(id)}/runs/${part(runId)}`, options),
  save: (id, runId) => request(`${BASE}/${part(id)}/save`, { method: 'POST', body: { run_id: runId } }),
  publish: (id, version) => request(`${BASE}/${part(id)}/publish`, { method: 'POST', body: { version } }),
  rollback: (id, version) => request(`${BASE}/${part(id)}/rollback`, { method: 'POST', body: { version } }),
  stop: (id, runId) => request(`${BASE}/${part(id)}/runs/${part(runId)}/stop`, { method: 'POST', body: {} }),
  resume: (id, runId) => request(`${BASE}/${part(id)}/runs/${part(runId)}/resume`, { method: 'POST' }),
  discard: (id, runId) => request(`${BASE}/${part(id)}/runs/${part(runId)}/discard`, { method: 'POST', body: {} }),
  candidateRuntime: (id, runId, options) => request(`${BASE}/${part(id)}/runs/${part(runId)}/runtime`, options),
  candidateData: (id, runId, body, options = {}) => request(`${BASE}/${part(id)}/runs/${part(runId)}/data`, { ...options, method: 'POST', body }),
  versionRuntime: (id, version, options) => request(`${BASE}/${part(id)}/versions/${part(version)}/runtime`, options),
  versionData: (id, version, body, options = {}) => request(`${BASE}/${part(id)}/versions/${part(version)}/data`, { ...options, method: 'POST', body }),
  history: (id, { beforeVersion, limit, signal } = {}) => {
    const params = new URLSearchParams();
    if (beforeVersion != null) params.set('before_version', String(beforeVersion));
    if (limit != null) params.set('limit', String(limit));
    const query = params.size ? `?${params}` : '';
    return request(`${BASE}/${part(id)}/history${query}`, { signal });
  },
  runtime: (id, options) => request(`${BASE}/${part(id)}/runtime`, options),
  delete: (id) => request(`${BASE}/${part(id)}`, { method: 'DELETE' }),
  share: (id) => request(`${BASE}/${part(id)}/share`, { method: 'POST', body: {} }),
  revoke: (id) => request(`${BASE}/${part(id)}/share`, { method: 'DELETE' }),
  data: (id, body, options = {}) => request(`${BASE}/${part(id)}/data`, { ...options, method: 'POST', body }),
  publicRuntime: publicRequest,
  publicData: (token, body, options = {}) => publicRequest(token, { ...options, method: 'POST', body }),
};

export function microShareUrl(result, origin = globalThis.location?.origin) {
  if (!SHARE.test(result?.share_path || '')) return '';
  try {
    const base = new URL(origin);
    return ['https:', 'http:'].includes(base.protocol) && !base.username && !base.password ? `${base.origin}${result.share_path}` : '';
  } catch { return ''; }
}

export function microIsGenerating(run) { return ['queued', 'running'].includes(run?.status); }
export function microCanResume(run) { return microIsGenerating(run) && run?.recovery?.status === 'resumable' && run.recovery.resumable === true && Number(run.recovery.remaining_seconds) > 0; }
export function microPassed(run) { return run?.status === 'passed'; }
export function microCandidateRun(app) { return microPassed(app?.candidate_run) ? app.candidate_run : microPassed(app?.latest_run) ? app.latest_run : null; }
/** Published version when there is one, otherwise the latest private saved version (owner only). */
export function microPreviewVersion(app) {
  const published = Number(app?.published_version || 0);
  return published > 0 ? published : Math.max(0, Number(app?.latest_version || 0));
}
export function microHasVersion(app) { return Number(app?.latest_version || 0) > 0; }
export function microPublishedVersion(app) { return Number(app?.published_version ?? app?.latest_version ?? 0); }
export function microEditorState(app, mode) {
  let baseVersion;
  if ((mode === 'candidate' || !mode) && !microIsGenerating(app?.latest_run) && microCandidateRun(app)) {
    app = { ...app, latest_run: microCandidateRun(app) };
    mode = 'continue';
  } else if (mode === 'continue') {
    baseVersion = app?.latest_version || undefined;
    app = { ...app, latest_run: null };
  }
  const latest = app?.latest_run;
  const resumable = latest && !['saved', 'published', 'discarded'].includes(latest.status);
  const hasEditBase = microHasVersion(app) || microCandidateRun(app) || microIsGenerating(latest);
  return { app, mode: mode || (resumable && hasEditBase && microRunIsContinue(latest) ? 'continue' : app ? 'regenerate' : 'create'), baseVersion };
}
const FAILURE_ACTIONS = new Set(['retry', 'edit_request', 'recharge', 'contact_admin', 'new_app']);
export function microFailureAction(run) {
  const action = run?.lifecycle?.action;
  return run?.status === 'failed' && FAILURE_ACTIONS.has(action) ? action : run?.status === 'failed' ? 'edit_request' : '';
}
export function microStageDurations(entries) {
  const list = Array.isArray(entries) ? entries : [];
  return list.map((entry, index) => {
    const next = list[index + 1];
    const start = Number(entry?.ts);
    const end = Number(next?.ts);
    return Number.isFinite(start) && Number.isFinite(end) && end >= start ? end - start : null;
  });
}
export function microRunIsContinue(run) {
  const progress = run?.progress;
  const head = Array.isArray(progress) ? progress[0] : null;
  return head?.mode === 'continue';
}
function referenceAttachments(value) {
  if (!Array.isArray(value)) return undefined;
  const attachments = [];
  for (const item of value) {
    const id = String(item?.id || '').trim().toLowerCase();
    if (!/^[0-9a-f]{32}$/.test(id)) continue;
    attachments.push({ id, kind: 'image', name: String(item?.name || 'image.png').slice(0, 256) });
  }
  return attachments.length ? attachments : undefined;
}

export function microGenerationBody(text, { continueEdit = false, baseRunId, baseVersion, restart = false, attachments } = {}) {
  const value = String(text ?? '').trim();
  if (!value) return null;
  const images = referenceAttachments(attachments);
  const extra = images ? { attachments: images } : {};
  if (restart) {
    if (continueEdit) return null;
    return { prompt: value, restart: true, ...extra };
  }
  if (!continueEdit) return { prompt: value, ...extra };
  if (baseRunId && baseVersion) throw new TypeError('Choose one edit base');
  return { instruction: value, ...(baseRunId ? { base_run_id: baseRunId } : {}), ...(baseVersion ? { base_version: baseVersion } : {}), ...extra };
}

/** Body for 「根据这些缺口继续改」.
 *  A non-empty input box is the prompt. An empty box keeps the app prompt, then the run prompt.
 *  Selected reference images are included as already uploaded. Restart is omitted, so a failure draft stays the workspace. */
export function gapContinueRequest({ typed, appPrompt, runPrompt, attachments } = {}) {
  const saved = appPrompt || runPrompt || '';
  const text = String(typed ?? '').trim() || String(saved).trim();
  const request = microGenerationBody(text, {});
  if (!request) return null;
  if (Array.isArray(attachments) && attachments.length) return { ...request, attachments };
  return request;
}

/** Body for the remaining 「重新生成」. Restart stays on, and this is not an edit. */
export function microRestartRequest(text) {
  return microGenerationBody(text, { restart: true });
}

/** Continue after an early stop or a user stop. Restart is omitted, so a failure draft can load. */
export function microEarlyStopContinueRequest(text) {
  return microGenerationBody(text, {});
}

/** Heading under a failed run. No validating package must not claim a draft was kept. */
export function microFailedIntro(run, copy) {
  if (run?.status !== 'failed') return '';
  return microFailureDraft(run) ? copy.failedBody : copy.failureDraftEmpty;
}
/** A failed run's validating package. Passed candidates and saved versions are separate. */
export function microFailureDraft(run) {
  const seed = run?.self_test?.continuation;
  if (run?.status !== 'failed' || !seed || seed.kind !== 'failure_baseline' || seed.passed !== false) return null;
  const files = seed.files;
  if (!files || typeof files['index.html'] !== 'string' || !files['index.html'] || typeof files['manifest.json'] !== 'string' || !files['manifest.json']) return null;
  const cases = Array.isArray(seed.acceptance_suite?.cases) ? seed.acceptance_suite.cases : Array.isArray(seed.requirements?.acceptance) ? seed.requirements.acceptance : [];
  const gaps = (Array.isArray(seed.gaps) ? seed.gaps : []).map((gap) => {
    const matched = cases.find((item) => item && item.id === gap?.id);
    return {
      id: String(gap?.id || ''),
      reason: String(gap?.reason || ''),
      description: String(gap?.description || matched?.description || ''),
    };
  }).filter((gap) => gap.id);
  let manifest = files['manifest.json'];
  try {
    const parsed = JSON.parse(manifest);
    if (parsed && typeof parsed === 'object') manifest = parsed;
  } catch { /* keep the text; the file pane can still show it */ }
  return { html: files['index.html'], manifest, gaps };
}

export function microFailureNotice(run, copy) {
  const draft = microFailureDraft(run);
  const qualityStop = run?.status === 'failed' && ['self_test_failed', 'generation_no_progress'].includes(run?.error);
  if (draft && qualityStop) return copy.continueFromGaps;
  if (qualityStop && !draft) return copy.noEditablePage;
  const action = microFailureAction(run);
  return action ? copy.failureActions[action] : '';
}

/** Billing line for a generation: BYOK runs use the user's own model and cost no points. */
export function microCostText(copy, model) {
  if (!model?.byok) return copy.cost;
  return copy.costByok.replace('{model}', String(model.model || '').slice(0, 80) || copy.ownModel);
}
