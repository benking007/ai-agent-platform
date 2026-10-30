import assert from 'node:assert/strict';
import test from 'node:test';
import { createMessageAttempt, sendMessageAttempt } from './outgoingMessage.js';

test('lost POST response retries the same request and uploaded attachment IDs', async () => {
  const attempt = createMessageAttempt();
  const files = [{ file: { name: 'chart.png', type: 'image/png' }, name: 'chart.png' }];
  const uploads = [];
  const requests = [];
  const runs = new Map();
  let executions = 0;
  const options = {
    attempt,
    text: '分析这张图',
    files,
    upload: async (file) => {
      uploads.push(file);
      return { file_id: 'file-00000001' };
    },
    send: async (text, attachments, { clientRequestId }) => {
      requests.push({ text, attachments, clientRequestId });
      // The server commits before the first response is lost on the wire.
      if (!runs.has(clientRequestId)) runs.set(clientRequestId, { run_id: ++executions });
      if (requests.length === 1) throw new TypeError('Failed to fetch');
      return runs.get(clientRequestId);
    },
  };
  await assert.rejects(sendMessageAttempt(options), /Failed to fetch/);
  assert.equal((await sendMessageAttempt(options)).run_id, 1);
  assert.equal(executions, 1);
  assert.equal(uploads.length, 1);
  assert.deepEqual(requests[1], requests[0]);
  assert.ok(requests[0].clientRequestId);
});

test('a later upload failure retains earlier descriptors and the request ID', async () => {
  const attempt = createMessageAttempt();
  const requestId = attempt.clientRequestId;
  const files = ['a.csv', 'b.csv'].map((name) => ({ file: { name, type: 'text/csv' }, name }));
  const uploads = [];
  let failSecond = true;
  let submitted;
  const options = {
    attempt,
    text: '检查附件',
    files,
    upload: async (file) => {
      uploads.push(file.name);
      if (file.name === 'b.csv' && failSecond) throw new TypeError('Failed to fetch');
      return { file_id: `file-${file.name}` };
    },
    send: async (text, attachments, { clientRequestId }) => {
      submitted = { text, attachments, clientRequestId };
      return { run_id: 2 };
    },
  };
  await assert.rejects(sendMessageAttempt(options), /Failed to fetch/);
  assert.equal(submitted, undefined);
  assert.equal(attempt.uploaded[0].id, 'file-a.csv');
  failSecond = false;
  await sendMessageAttempt(options);
  assert.deepEqual(uploads, ['a.csv', 'b.csv', 'b.csv']);
  assert.equal(submitted.clientRequestId, requestId);
  assert.deepEqual(submitted.attachments.map((row) => row.id), ['file-a.csv', 'file-b.csv']);
});

test('a new intentional send receives a different ID, even for identical text', () => {
  assert.notEqual(createMessageAttempt().clientRequestId, createMessageAttempt().clientRequestId);
});
