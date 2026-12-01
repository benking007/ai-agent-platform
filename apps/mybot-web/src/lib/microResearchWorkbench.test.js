import assert from 'node:assert/strict';
import test from 'node:test';
import { acceptReferenceImages, microEarlyStopCode, MAX_REFERENCE_IMAGES } from './microResearchWorkbench.js';
import { microCopy, microErrorMessage } from '../features/microResearch/copy.js';

test('early stop is a failed run with a known stop code', () => {
  assert.equal(microEarlyStopCode({ status: 'failed', error: 'generation_no_progress' }), 'generation_no_progress');
  assert.equal(microEarlyStopCode({ status: 'failed', error: 'self_test_failed' }), 'self_test_failed');
  assert.equal(microEarlyStopCode({ status: 'failed', error: 'token_budget_exceeded' }), 'token_budget_exceeded');
  assert.equal(microEarlyStopCode({ status: 'failed', error: 'generation_failed' }), '');
  assert.equal(microEarlyStopCode({ status: 'stopped', error: 'generation_stopped' }), 'generation_stopped');
  assert.equal(microEarlyStopCode({ status: 'stopped', error: '' }), 'generation_stopped');
  assert.equal(microEarlyStopCode({ status: 'running', error: 'generation_no_progress' }), '');
  assert.equal(microEarlyStopCode({ status: 'running', error: 'generation_stopped' }), '');
  const copy = microCopy('zh');
  assert.match(microErrorMessage('generation_stopped', copy), /本次生成已停止/);
  assert.match(microErrorMessage('generation_no_progress', copy), /已停止/);
  assert.equal(copy.earlyStopContinue, '继续');
  assert.equal(copy.tabResearch, '研发');
  assert.equal(copy.tabPreview, '预览');
  assert.equal(microCopy('en').earlyStopContinue, 'Continue');
});

test('reference images keep png jpeg webp and gif within the cap', () => {
  const png = { type: 'image/png', size: 1200, name: 'a.png' };
  const jpeg = { type: 'image/jpeg', size: 800, name: 'b.jpg' };
  const text = { type: 'text/plain', size: 20, name: 'note.txt' };
  const huge = { type: 'image/webp', size: 9 * 1024 * 1024, name: 'big.webp' };
  const first = acceptReferenceImages([png, text, jpeg, huge], 0);
  assert.deepEqual(first.accepted.map((file) => file.name), ['a.png', 'b.jpg']);
  assert.equal(first.rejected, 'type');
  const capped = acceptReferenceImages([png, jpeg, png, jpeg, png], MAX_REFERENCE_IMAGES - 1);
  assert.equal(capped.accepted.length, 1);
  assert.equal(capped.rejected, 'limit');
  assert.equal(acceptReferenceImages([{ type: 'image/gif', size: 10 }], 0).accepted.length, 1);
});
