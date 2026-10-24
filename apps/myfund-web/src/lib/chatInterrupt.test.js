import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

import { INTERRUPTED_BY_RESTART, isInterruptedByRestart } from './chatInterrupt.js';

test('restart interrupt is a stable reason, not the generic failure copy', () => {
  assert.equal(isInterruptedByRestart(INTERRUPTED_BY_RESTART), true);
  assert.equal(isInterruptedByRestart('  interrupted_by_restart  '), true);
  assert.equal(isInterruptedByRestart('执行被服务重启中断'), false);
  assert.equal(isInterruptedByRestart(''), false);
});

test('continue posts the existing resume route and history load does not', () => {
  const flow = readFileSync(new URL('../hooks/useChatFlow.js', import.meta.url), 'utf8');
  const stream = readFileSync(new URL('../components/ChatStream.jsx', import.meta.url), 'utf8');
  const client = readFileSync(new URL('../api/client.js', import.meta.url), 'utf8');
  assert.match(client, /resume:\s*\(jobId\)\s*=>\s*api\.post\(`\/chat\/jobs\/\$\{encodeURIComponent\(jobId\)\}\/resume`/);
  const history = flow.slice(flow.indexOf('fetchWithHistoryRetry('), flow.indexOf('const retryHistory'));
  assert.equal(history.includes('chatApi.resume'), false);
  assert.match(history, /resumeJob\(/);
  const continueAt = flow.indexOf('const continueInterrupted');
  const cont = flow.slice(continueAt, flow.indexOf('useEffect(() => {', continueAt));
  assert.match(cont, /chatApi\.resume\(target\)/);
  assert.match(cont, /pollExistingJob\(started\.job_id/);
  assert.match(stream, /data-testid="chat-continue-interrupted"/);
  assert.match(stream, /onContinueInterrupted\?\.\(interruptJobId\)/);
  assert.match(stream, /interruptJobId && !diagnosing/);
});
