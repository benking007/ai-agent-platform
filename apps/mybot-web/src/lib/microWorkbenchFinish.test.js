import assert from 'node:assert/strict';
import test from 'node:test';
import { readFileSync } from 'node:fs';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createServer } from 'vite';
import { fileURLToPath } from 'node:url';
import { microCopy, microErrorMessage } from '../features/microResearch/copy.js';
import { microEarlyStopContinueRequest, microRestartRequest } from './microAppsApi.js';

const copy = microCopy('zh');
const appId = 'a'.repeat(32);
const runId = 'b'.repeat(32);
const html = '<!doctype html><html><body><main><h1>公开行情</h1></main></body></html>';
const manifest = '{"schema_version":1,"title":"公开行情","entry":"index.html","layout":"adaptive","permissions":[]}';

function failedDraftRun() {
  return {
    id: runId,
    status: 'failed',
    error: 'generation_no_progress',
    prompt: '比较银行行情',
    progress: [{ stage: 'prepare' }],
    self_test: {
      continuation: {
        kind: 'failure_baseline',
        passed: false,
        files: { 'index.html': html, 'manifest.json': manifest },
        gaps: [{ id: 'title', reason: '标题还没改' }],
      },
    },
  };
}

function stoppedRun() {
  return {
    id: runId,
    status: 'stopped',
    error: 'generation_stopped',
    prompt: '比较银行行情',
    progress: [{ stage: 'prepare' }],
  };
}

function openTag(markup, id) {
  const idAt = markup.indexOf(`id="${id}"`);
  assert.ok(idAt > 0, id);
  const start = markup.lastIndexOf('<', idAt);
  return markup.slice(start, markup.indexOf('>', idAt) + 1);
}

test('one regenerate stays restart, and early-stop continue omits restart', async () => {
  const restart = microRestartRequest('  重做面板  ');
  assert.deepEqual(restart, { prompt: '重做面板', restart: true });
  assert.equal(Object.hasOwn(restart, 'restart'), true);

  const continued = microEarlyStopContinueRequest('  接着改标题  ');
  assert.deepEqual(continued, { prompt: '接着改标题' });
  assert.equal(Object.hasOwn(continued, 'restart'), false);
  assert.equal(microEarlyStopContinueRequest('   '), null);

  const source = readFileSync(new URL('../features/microResearch/GenerationDialog.jsx', import.meta.url), 'utf8');
  assert.match(source, /microRestartRequest\(text\)/);
  assert.match(source, /microEarlyStopContinueRequest\(text\)/);
  assert.equal(source.includes('restartGeneration'), false);
  assert.equal(source.includes('restart: true'), false);

  const server = await createServer({ root: fileURLToPath(new URL('../..', import.meta.url)), server: { middlewareMode: true }, appType: 'custom', logLevel: 'error' });
  try {
    const { default: GenerationDialog } = await server.ssrLoadModule('/src/features/microResearch/GenerationDialog.jsx');
    const markup = renderToStaticMarkup(createElement(GenerationDialog, {
      bare: true,
      initial: { id: appId, app_id: appId, prompt: '比较银行行情', latest_version: 0, latest_run: failedDraftRun() },
      copy,
      onClose() {},
      onSaved() {},
      onChanged() {},
      onOpenDraft() {},
    }));
    assert.equal((markup.match(/>重新生成</g) || []).length, 1);
    assert.match(markup, /根据这些缺口继续改/);
    assert.match(markup, /class="micro-early-stop"/);
    assert.ok(markup.indexOf('micro-early-stop') < markup.indexOf('id="micro-panel-research"'));
    assert.ok(markup.indexOf('micro-early-stop') < markup.indexOf('id="micro-panel-preview"'));
  } finally {
    await server.close();
  }
});

test('preview keeps the early-stop card, and a stopped run shows the stopped reason', async () => {
  const server = await createServer({ root: fileURLToPath(new URL('../..', import.meta.url)), server: { middlewareMode: true }, appType: 'custom', logLevel: 'error' });
  try {
    const { default: GenerationDialog } = await server.ssrLoadModule('/src/features/microResearch/GenerationDialog.jsx');
    const preview = renderToStaticMarkup(createElement(GenerationDialog, {
      bare: true,
      initialTab: 'preview',
      initial: { id: appId, app_id: appId, prompt: '比较银行行情', latest_version: 0, latest_run: stoppedRun() },
      copy,
      onClose() {},
      onSaved() {},
      onChanged() {},
      onOpenDraft() {},
    }));
    assert.match(openTag(preview, 'micro-panel-research'), /hidden/);
    assert.equal(openTag(preview, 'micro-panel-preview').includes('hidden'), false);
    assert.ok(preview.indexOf('micro-early-stop') < preview.indexOf('id="micro-panel-research"'));
    assert.match(preview, /这次生成提前结束/);
    assert.match(preview, new RegExp(microErrorMessage('generation_stopped', copy).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')));
    assert.match(preview, />继续</);
    assert.match(preview, />关闭</);
    assert.match(preview, /这次没有可改的页面。/);
    assert.equal(preview.includes('草稿已保留'), false);
    assert.equal((preview.match(/>重新生成</g) || []).length, 0);
  } finally {
    await server.close();
  }
});
