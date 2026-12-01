import assert from 'node:assert/strict';
import test from 'node:test';
import { gapContinueRequest } from './microAppsApi.js';

const chart = { id: 'a'.repeat(32), kind: 'image', name: '走势.png' };
const note = { id: 'b'.repeat(32), kind: 'image', name: '批注.jpg' };

test('gap continue posts the input box text and selected images without restart', () => {
  const body = gapContinueRequest({
    typed: '  把标题改成红色  ',
    appPrompt: '比较银行行情',
    runPrompt: '更早的一句',
    attachments: [chart, note],
  });
  assert.deepEqual(body, { prompt: '把标题改成红色', attachments: [chart, note] });
  assert.deepEqual(Object.keys(body).sort(), ['attachments', 'prompt']);
  assert.equal(Object.hasOwn(body, 'restart'), false);
  assert.equal(body.prompt.includes('比较银行行情'), false);
  assert.equal(body.prompt.includes('根据这些缺口继续改'), false);
});

test('gap continue keeps the saved prompt when the input box is empty', () => {
  const fromApp = gapContinueRequest({
    typed: '   ',
    appPrompt: '  比较银行行情  ',
    runPrompt: '更早的一句',
    attachments: [chart],
  });
  assert.deepEqual(fromApp, { prompt: '比较银行行情', attachments: [chart] });
  assert.equal(Object.hasOwn(fromApp, 'restart'), false);

  const fromRun = gapContinueRequest({
    typed: '',
    appPrompt: '',
    runPrompt: '更早的一句',
    attachments: [note],
  });
  assert.deepEqual(fromRun, { prompt: '更早的一句', attachments: [note] });
  assert.equal(Object.hasOwn(fromRun, 'restart'), false);

  assert.equal(gapContinueRequest({ typed: '', appPrompt: '', runPrompt: '', attachments: [chart] }), null);
  assert.equal(gapContinueRequest({ typed: '  ', appPrompt: '   ', runPrompt: '更早的一句' }), null);
});

test('gap continue without images sends only the prompt', () => {
  const body = gapContinueRequest({ typed: '补上失败场景', appPrompt: '比较银行行情' });
  assert.deepEqual(body, { prompt: '补上失败场景' });
  assert.deepEqual(Object.keys(body), ['prompt']);
});
