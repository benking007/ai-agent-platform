import assert from 'node:assert/strict';
import test from 'node:test';
import { microAppsApi, microCanResume, microCandidateRun, microEditorState, microFailedIntro, microFailureDraft, microGenerationBody, microHasVersion, microIsGenerating, microPassed, microPublishedVersion, microRunIsContinue, microShareUrl } from './microAppsApi.js';
import { microCopy, microErrorMessage } from '../features/microResearch/copy.js';

async function withFetch(handler, run) {
  const originalFetch = globalThis.fetch;
  const originalStorage = globalThis.localStorage;
  const calls = [];
  globalThis.localStorage = { getItem: () => 'private-account-token' };
  globalThis.fetch = async (url, options = {}) => { calls.push({ url, options }); return handler(url, options); };
  try { await run(calls); }
  finally { globalThis.fetch = originalFetch; if (originalStorage === undefined) delete globalThis.localStorage; else globalThis.localStorage = originalStorage; }
}

test('micro owner API keeps generation, saved version and bridge data endpoints distinct', async () => {
  await withFetch(() => Response.json({ ok: true }), async (calls) => {
    await microAppsApi.create({ title: 'Panel', prompt: 'Compare banks', bot_id: 2 });
    await microAppsApi.generate('a', { prompt: 'Compare banks' });
    await microAppsApi.run('a', 'r');
    await microAppsApi.save('a', 'r');
    await microAppsApi.runtime('a');
    await microAppsApi.data('a', { method: 'quote', params: { symbol: '600036', market: 'CN' } });
    await microAppsApi.revoke('a');
    assert.deepEqual(calls.map((call) => [call.url, call.options.method]), [
      ['/api/mybot/micro-apps', 'POST'], ['/api/mybot/micro-apps/a/generate', 'POST'], ['/api/mybot/micro-apps/a/runs/r', 'GET'],
      ['/api/mybot/micro-apps/a/save', 'POST'], ['/api/mybot/micro-apps/a/runtime', 'GET'], ['/api/mybot/micro-apps/a/data', 'POST'], ['/api/mybot/micro-apps/a/share', 'DELETE'],
    ]);
    assert.ok(calls.every((call) => call.options.headers.Authorization === 'Bearer private-account-token'));
    assert.deepEqual(JSON.parse(calls[3].options.body), { run_id: 'r' });
  });
});

test('edit history uses the owner API and sends its pagination cursor', async () => {
  await withFetch(() => Response.json({ items: [], next_before_version: null }), async (calls) => {
    const { signal } = new AbortController();
    await microAppsApi.history('app-1', { limit: 5, signal });
    await microAppsApi.history('app-1', { beforeVersion: 7, limit: 5, signal });
    assert.deepEqual(calls.map(({ url }) => url), [
      '/api/mybot/micro-apps/app-1/history?limit=5',
      '/api/mybot/micro-apps/app-1/history?before_version=7&limit=5',
    ]);
    for (const { options } of calls) {
      assert.equal(options.method, 'GET');
      assert.equal(options.headers.Authorization, 'Bearer private-account-token');
      assert.equal(options.signal, signal);
    }
  });
});

test('private candidates, saved versions and public publication use separate authenticated endpoints', async () => {
  await withFetch(() => Response.json({ ok: true }), async (calls) => {
    const body = { method: 'quote', params: { symbol: '600036' } };
    const { signal } = new AbortController();
    await microAppsApi.candidateRuntime('a', 'r', { signal });
    await microAppsApi.candidateData('a', 'r', body, { signal });
    await microAppsApi.versionRuntime('a', 3, { signal });
    await microAppsApi.versionData('a', 3, body, { signal });
    await microAppsApi.publish('a', 3);
    await microAppsApi.rollback('a', 1);
    await microAppsApi.stop('a', 'r');
    await microAppsApi.discard('a', 'r');
    assert.deepEqual(calls.map(({ url }) => url), [
      '/api/mybot/micro-apps/a/runs/r/runtime', '/api/mybot/micro-apps/a/runs/r/data',
      '/api/mybot/micro-apps/a/versions/3/runtime', '/api/mybot/micro-apps/a/versions/3/data',
      '/api/mybot/micro-apps/a/publish', '/api/mybot/micro-apps/a/rollback',
      '/api/mybot/micro-apps/a/runs/r/stop', '/api/mybot/micro-apps/a/runs/r/discard',
    ]);
    assert.ok(calls.every(({ options }) => options.headers.Authorization === 'Bearer private-account-token'));
    assert.equal(calls[0].options.signal, signal);
    assert.equal(calls[1].options.signal, signal);
    assert.deepEqual(JSON.parse(calls[4].options.body), { version: 3 });
    assert.deepEqual(JSON.parse(calls[5].options.body), { version: 1 });
  });
});

test('candidate editing pins its exact source and saved does not imply published', () => {
  assert.deepEqual(microGenerationBody('  继续修改  ', { continueEdit: true, baseRunId: 'candidate' }), { instruction: '继续修改', base_run_id: 'candidate' });
  assert.deepEqual(microGenerationBody('恢复编辑', { continueEdit: true, baseVersion: 2 }), { instruction: '恢复编辑', base_version: 2 });
  assert.throws(() => microGenerationBody('修改', { continueEdit: true, baseRunId: 'r', baseVersion: 2 }), /one edit base/);
  assert.equal(microPublishedVersion({ latest_version: 4, published_version: 1 }), 1);
  assert.equal(microPublishedVersion({ latest_version: 4, published_version: 0 }), 0);
  assert.equal(microPublishedVersion({ latest_version: 4 }), 4); // compatibility with old releases
  assert.equal(microIsGenerating({ status: 'stopped' }), false);
  for (const status of ['saved', 'published', 'discarded', 'stopped']) assert.equal(microPassed({ status }), false);
  const previous = { id: 'passing', status: 'passed' };
  assert.equal(microCandidateRun({ latest_run: { status: 'failed' }, candidate_run: previous }), previous);
  assert.equal(microCandidateRun({ latest_run: { status: 'stopped' }, candidate_run: previous }), previous);
  assert.equal(microCandidateRun({ latest_run: { status: 'failed' }, candidate_run: { status: 'discarded' } }), null);
});

test('candidate and publication actions have bilingual copy with truthful test scope', () => {
  for (const language of ['zh', 'en']) {
    const copy = microCopy(language);
    for (const key of ['candidatePreview', 'candidatePrivate', 'saveDraft', 'publishCandidate', 'stop', 'confirmDiscard', 'restoreConfirm', 'acceptanceScope']) assert.ok(copy[key]);
    assert.notEqual(copy.saveDraft, copy.publishCandidate);
    assert.ok(copy.capabilityStatus.unsupported);
    for (const scenario of ['normal', 'empty', 'missing', 'upstream_error', 'slow']) assert.ok(copy.scenarios[scenario]);
  }
  assert.match(microCopy('zh').acceptanceScope, /隔离模拟数据/);
  assert.match(microCopy('en').acceptanceScope, /mock-data/);
});

test('editor source survives a later stop while saved-version edits remain explicitly pinned', () => {
  const candidate = { id: 'paid', status: 'passed', progress: [{ mode: 'continue' }] };
  const app = { latest_version: 3, latest_run: { status: 'stopped', progress: [{ mode: 'continue' }] }, candidate_run: candidate };
  const recovered = microEditorState(app);
  assert.equal(recovered.app.latest_run, candidate);
  assert.equal(recovered.mode, 'continue');
  const saved = microEditorState(app, 'continue');
  assert.equal(saved.baseVersion, 3);
  assert.equal(saved.app.latest_run, null);
  assert.equal(app.latest_run.status, 'stopped');
  assert.equal(microEditorState({ latest_version: 0, latest_run: app.latest_run, candidate_run: null }).mode, 'regenerate');
  assert.equal(microEditorState({ latest_version: 0, latest_run: { status: 'discarded', progress: [{ mode: 'continue' }] } }).mode, 'regenerate');
  assert.equal(microEditorState(null).mode, 'create');
});

test('resume continues one existing run without a new prompt, task, or billing request', async () => {
  await withFetch(() => Response.json({ run: { id: 'same-run', status: 'running' } }), async (calls) => {
    const result = await microAppsApi.resume('app', 'same-run');
    assert.equal(result.run.id, 'same-run');
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, '/api/mybot/micro-apps/app/runs/same-run/resume');
    assert.equal(calls[0].options.method, 'POST');
    assert.equal(calls[0].options.body, undefined);
  });
  const recovery = { status: 'resumable', resumable: true, remaining_seconds: 120 };
  assert.equal(microCanResume({ status: 'running', recovery }), true);
  assert.equal(microCanResume({ status: 'running', recovery: { ...recovery, remaining_seconds: 0 } }), false);
  for (const status of ['passed', 'saved', 'stopped', 'failed']) assert.equal(microCanResume({ status, recovery }), false);
  assert.equal(microCanResume({ status: 'running', recovery: { ...recovery, status: 'running' } }), false);
});

test('visual evidence copy distinguishes image review, DOM checks and advisory policy', () => {
  for (const language of ['zh', 'en']) {
    const copy = microCopy(language);
    assert.ok(copy.visualReviewTitle && copy.visualScope && copy.visualStatus.unverified);
    assert.ok(copy.visualPolicy.off && copy.visualPolicy.advisory && copy.visualPolicy.required);
    assert.ok(copy.resumeTask && copy.resumeBudgetHint);
  }
  assert.match(microCopy('zh').visualPrivacy, /不包含图片内容/);
  assert.match(microCopy('en').resumeBudgetHint, /does not create a new task/);
});

test('anonymous micro runtime and data calls never attach visitor auth or cookies', async () => {
  await withFetch(() => Response.json({ title: 'Public', data: { price: 2.5 } }), async (calls) => {
    const controller = new AbortController();
    await microAppsApi.publicRuntime('share-token', { signal: controller.signal });
    await microAppsApi.publicData('share-token', { method: 'quote', params: { symbol: 'AAPL', market: 'US' } });
    assert.equal(calls[0].url, '/api/public/micro-apps/share-token');
    assert.equal(calls[1].url, '/api/public/micro-apps/share-token/data');
    for (const { options } of calls) {
      assert.equal(options.headers.Authorization, undefined);
      assert.equal(options.credentials, 'omit'); assert.equal(options.cache, 'no-store'); assert.equal(options.referrerPolicy, 'no-referrer');
    }
    assert.equal(calls[0].options.signal, controller.signal);
    await assert.rejects(microAppsApi.publicRuntime('../private'), (error) => error.status === 404);
    assert.equal(calls.length, 2);
  });
});

test('public errors do not expose backend traces; links cannot escape the product origin', async () => {
  await withFetch(() => new Response('database secret trace', { status: 410 }), async () => {
    await assert.rejects(microAppsApi.publicRuntime('safe'), (error) => error.status === 410 && !error.message.includes('secret'));
  });
  assert.equal(microShareUrl({ share_path: '/micro-share/token' }, 'https://invstbot.ai'), 'https://invstbot.ai/micro-share/token');
  for (const share_path of ['//evil.test', 'https://evil.test', '/micro-share/../private', '/micro-share/token?x=secret', '/api/private']) assert.equal(microShareUrl({ share_path }, 'https://invstbot.ai'), '');
  assert.equal(microShareUrl({ share_path: '/micro-share/token' }, 'javascript:alert(1)'), '');
});

test('draft and failed states cannot be mistaken for a passing run or a saved app', () => {
  assert.equal(microPassed({ status: 'failed', self_test: { status: 'passed' } }), false);
  assert.equal(microPassed({ status: 'passed' }), true);
  assert.equal(microHasVersion({ latest_run: { status: 'passed' }, latest_version: 0 }), false);
  assert.equal(microHasVersion({ latest_version: 1 }), true);
  assert.equal(microIsGenerating({ status: 'queued' }), true);
  assert.equal(microPassed({ status: 'published' }), false);
});

test('continue edit submits an instruction for the same app and does not look like a new create', async () => {
  await withFetch(() => Response.json({ run: { id: 'r', status: 'queued' } }), async (calls) => {
    const body = microGenerationBody('  增加市净率  ', { continueEdit: true });
    assert.deepEqual(body, { instruction: '增加市净率' });
    await microAppsApi.generate('app-1', body);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, '/api/mybot/micro-apps/app-1/generate');
    assert.equal(calls[0].options.method, 'POST');
    assert.deepEqual(JSON.parse(calls[0].options.body), { instruction: '增加市净率' });
    assert.equal(calls[0].options.body.includes('prompt'), false);
  });
  assert.equal(microGenerationBody('   ', { continueEdit: true }), null);
  assert.deepEqual(microGenerationBody('  重做  '), { prompt: '重做' });
  assert.equal(microRunIsContinue({ status: 'queued', progress: [{ stage: 'prepare', mode: 'continue', base_version: 2 }] }), true);
  assert.equal(microRunIsContinue({ status: 'queued', progress: [{ stage: 'prepare' }] }), false);
  assert.equal(microRunIsContinue({ status: 'failed' }), false);
  assert.deepEqual(microGenerationBody('显示行情', { restart: true }), { prompt: '显示行情', restart: true });
  assert.equal(microGenerationBody('显示行情', { restart: true, continueEdit: true }), null);
  const image = { id: 'a'.repeat(32), kind: 'file', name: '参考.png' };
  assert.deepEqual(microGenerationBody('改标题', { attachments: [image, { id: 'not-an-upload', kind: 'image' }] }), { prompt: '改标题', attachments: [{ id: image.id, kind: 'image', name: '参考.png' }] });
  assert.deepEqual(microGenerationBody('继续改', { continueEdit: true, attachments: [image] }), { instruction: '继续改', attachments: [{ id: image.id, kind: 'image', name: '参考.png' }] });
  const draft = { status: 'failed', self_test: { continuation: { kind: 'failure_baseline', passed: false, files: { 'index.html': '<p>公开行情</p>', 'manifest.json': '{}' }, gaps: [{ id: 'price_slow', reason: 'slow_loading_assertion_required' }] } } };
  assert.equal(microFailureDraft(draft).gaps[0].id, 'price_slow');
  assert.equal(microFailureDraft({ status: 'failed', error: 'self_test_failed', self_test: {} }), null);
  const copy = microCopy('zh');
  assert.equal(microFailedIntro({ status: 'failed', error: 'generation_no_progress', self_test: {} }, copy), copy.failureDraftEmpty);
  assert.equal(microFailedIntro(draft, copy), copy.failedBody);
  assert.equal(microFailedIntro({ status: 'failed', error: 'generation_no_progress', self_test: {} }, copy).includes('草稿已保留'), false);
});

test('modify copy stays distinct from create and regenerate', () => {
  const zh = microCopy('zh');
  const en = microCopy('en');
  assert.equal(zh.modify, '修改');
  assert.notEqual(zh.modifyTitle, zh.editTitle);
  assert.notEqual(zh.modifyTitle, zh.regenerateTitle);
  assert.equal(zh.modifySubmit, '交给 Bot 修改');
  assert.match(zh.modifyHelp, /已保存的代码/);
  assert.match(zh.modifyHelp, /保留与本次要求无关/);
  assert.equal(en.modify, 'Modify');
  assert.match(en.modifyHelp, /saved code/i);
  assert.match(en.modifyHelp, /preserves everything unrelated/i);
});

test('generation failures use bilingual product copy instead of exposing error codes or private traces', () => {
  for (const language of ['zh', 'en']) {
    const copy = microCopy(language);
    for (const code of ['generation_failed', 'generation_no_progress', 'generation_stopped', 'browser_unavailable', 'insufficient_points', 'self_test_failed', 'generation_timeout', 'generation_interrupted', 'token_budget_exceeded', 'context_budget_exceeded', 'generation_budget_exceeded', 'model_usage_unavailable', 'no_changes']) {
      assert.ok(microErrorMessage(code, copy).length > 10);
      assert.ok(!microErrorMessage(code, copy).includes(code));
    }
    assert.equal(microErrorMessage('private stack containing token', copy), copy.errors.generation_failed);
  }
});

test('micro failure action follows the server lifecycle and stage timestamps become durations', async () => {
  const { microFailureAction, microStageDurations } = await import('./microAppsApi.js');
  assert.equal(microFailureAction({ status: 'failed', lifecycle: { action: 'retry' } }), 'retry');
  assert.equal(microFailureAction({ status: 'failed', lifecycle: { action: 'rm -rf' } }), 'edit_request');
  assert.equal(microFailureAction({ status: 'failed' }), 'edit_request');
  assert.equal(microFailureAction({ status: 'running', lifecycle: { action: 'resume' } }), '');
  assert.deepEqual(microStageDurations([{ stage: 'prepare' }, { ts: 1000 }, { ts: 4500 }, { ts: 'x' }]), [null, 3500, null, null]);
  for (const language of ['zh', 'en']) {
    const copy = microCopy(language);
    for (const code of ['service_restarting', 'browser_pool_exhausted']) assert.notEqual(microErrorMessage(code, copy), copy.errors.generation_failed);
    for (const action of ['retry', 'edit_request', 'recharge', 'contact_admin', 'new_app']) assert.ok(copy.failureActions[action]);
    assert.equal(copy.noEditablePage.length > 0, true);
    assert.equal(copy.continueFromGaps.length > 0, true);
    assert.equal(copy.failureGaps.length > 0, true);
    assert.ok(!microErrorMessage('generation_no_progress', copy).includes(copy.continueFromGaps));
  }
});

test('a failed package is a draft preview and a partial package is not editable', async () => {
  const { microFailureDraft, microFailureNotice } = await import('./microAppsApi.js');
  const copy = microCopy('zh');
  const draft = {
    status: 'failed',
    error: 'generation_no_progress',
    self_test: {
      continuation: {
        kind: 'failure_baseline',
        passed: false,
        files: { 'index.html': '<h1>公开行情</h1>', 'manifest.json': '{"title":"公开行情"}' },
        gaps: [{ id: 'retry-group', reason: '缺少失败场景的结果断言' }],
        acceptance_suite: { cases: [{ id: 'retry-group', description: '失败场景要断言结果' }] },
      },
    },
  };
  const parsed = microFailureDraft(draft);
  assert.equal(parsed.html.includes('公开行情'), true);
  assert.equal(parsed.manifest.title, '公开行情');
  assert.deepEqual(parsed.gaps, [{ id: 'retry-group', reason: '缺少失败场景的结果断言', description: '失败场景要断言结果' }]);
  assert.equal(microFailureNotice(draft, copy), copy.continueFromGaps);
  assert.equal(microFailureNotice({ ...draft, error: 'self_test_failed' }, copy), copy.continueFromGaps);
  const partial = { status: 'failed', error: 'generation_no_progress', self_test: { test: { ok: true } } };
  assert.equal(microFailureDraft(partial), null);
  assert.equal(microFailureNotice(partial, copy), copy.noEditablePage);
  assert.equal(microFailureNotice({ status: 'failed', error: 'self_test_failed' }, copy), copy.noEditablePage);
  assert.equal(microFailureDraft({ status: 'passed', self_test: draft.self_test }), null);
  assert.deepEqual(microGenerationBody('显示600570行情', { restart: true }), { prompt: '显示600570行情', restart: true });
  assert.equal(microGenerationBody('显示600570行情', { restart: true, continueEdit: true }), null);
  assert.ok(!copy.errors.generation_no_progress.includes('请调整需求后重试'));
  assert.equal(copy.restartFresh, '重新生成');
  assert.equal(microCopy('en').restartFresh, 'Start over');
  assert.ok(!microCopy('en').errors.generation_no_progress.includes('Adjust your request and retry'));
});

test('chat card previews the published version, else the latest private saved version', async () => {
  const { microPreviewVersion } = await import('./microAppsApi.js');
  assert.equal(microPreviewVersion({ latest_version: 3, published_version: 2 }), 2);
  assert.equal(microPreviewVersion({ latest_version: 3, published_version: 0 }), 3);
  assert.equal(microPreviewVersion({ latest_version: 0, published_version: 0 }), 0);
  assert.equal(microPreviewVersion(null), 0);
  for (const language of ['zh', 'en']) {
    const copy = microCopy(language);
    for (const phase of ['drafting', 'generating', 'validating', 'candidate', 'draft_saved', 'published', 'failed_retryable', 'failed_terminal', 'stopped', 'discarded']) {
      assert.ok(copy.chatCard.phases[phase], `${language}:${phase}`);
    }
    assert.deepEqual(Object.keys(copy.publicPage).sort(), Object.keys(microCopy('zh').publicPage).sort());
  }
});

test('generation cost line names the BYOK model and charges nothing', async () => {
  const { microCostText } = await import('./microAppsApi.js');
  for (const language of ['zh', 'en']) {
    const copy = microCopy(language);
    assert.equal(microCostText(copy, null), copy.cost);
    assert.equal(microCostText(copy, { byok: false, model: '' }), copy.cost);
    const byok = microCostText(copy, { byok: true, model: 'deepseek-chat' });
    assert.ok(byok.includes('deepseek-chat'));
    assert.ok(!byok.includes('{model}'));
    assert.ok(microCostText(copy, { byok: true, model: '' }).includes(copy.ownModel));
    for (const phase of ['generating', 'validating', 'candidate', 'draft_saved', 'failed_retryable', 'failed_terminal']) {
      assert.ok(copy.chatCard.phaseNotes[phase], `${language}:${phase}`);
    }
  }
  await withFetch(() => new Response(JSON.stringify({ byok: true, model: 'm' }), { status: 200, headers: { 'Content-Type': 'application/json' } }), async (calls) => {
    await microAppsApi.generationModel(10);
    await microAppsApi.generationModel(null);
    await microAppsApi.generationModel('x');
    assert.deepEqual(calls.map((call) => call.url), [
      '/api/mybot/micro-apps/generation-model?bot_id=10',
      '/api/mybot/micro-apps/generation-model',
      '/api/mybot/micro-apps/generation-model',
    ]);
  });
});
