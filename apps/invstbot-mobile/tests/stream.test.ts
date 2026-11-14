import assert from 'node:assert/strict';
import { test } from 'node:test';

import { applyEvent, startTurn } from '../src/lib/liveTurn.ts';
import { backoffMs, followRun, type StreamResponse } from '../src/lib/runStream.ts';
import { consumeSse } from '../src/lib/sse.ts';

const frame = (seq: number, kind: string, data: Record<string, unknown>) =>
  `id: ${seq}\nevent: ${kind}\ndata: ${JSON.stringify({ kind, seq, ...data })}\n\n`;

function responseOf(chunks: string[], { fail = false, status = 200 } = {}): StreamResponse {
  const encoder = new TextEncoder();
  let index = 0;
  return {
    ok: status < 400,
    status,
    text: async () => '',
    body: {
      getReader: () => ({
        read: async () => {
          if (index < chunks.length) return { done: false, value: encoder.encode(chunks[index++]) };
          if (fail) throw new TypeError('Network request failed');
          return { done: true };
        },
        cancel: async () => {},
      }),
    },
  };
}

test('consumeSse splits frames, keeps the partial tail and skips comments', () => {
  const { events, rest } = consumeSse(`: ping\n\n${frame(1, 'step', { step: 'think', text: '看行情' })}id: 2\nevent: answer_delta\ndata: {"kind"`);
  assert.equal(events.length, 1);
  assert.equal(events[0].id, 1);
  assert.equal(events[0].event, 'step');
  assert.ok(rest.startsWith('id: 2'));
});

test('consumeSse accepts CRLF framing and ignores malformed json', () => {
  const { events } = consumeSse('id: 3\r\nevent: done\r\ndata: {"kind":"done","seq":3}\r\n\r\nid: 4\ndata: {oops\n\n');
  assert.deepEqual(events.map((event) => event.id), [3]);
});

test('live turn builds the answer, resets drafts, records approvals and ends on done', () => {
  let turn = startTurn(7);
  turn = applyEvent(turn, 'step', { kind: 'step', seq: 1, step: 'tool', label: '查询行情' });
  assert.equal(turn.activity, '正在调用：查询行情');
  turn = applyEvent(turn, 'answer_delta', { kind: 'answer_delta', seq: 2, text: '草稿' });
  turn = applyEvent(turn, 'answer_reset', { kind: 'answer_reset', seq: 3 });
  turn = applyEvent(turn, 'answer_delta', { kind: 'answer_delta', seq: 4, text: '贵州茅台' });
  turn = applyEvent(turn, 'answer_delta', { kind: 'answer_delta', seq: 5, text: '今日上涨' });
  assert.equal(turn.answer, '贵州茅台今日上涨');
  // A replayed frame after resume must not duplicate text.
  turn = applyEvent(turn, 'answer_delta', { kind: 'answer_delta', seq: 5, text: '今日上涨' });
  assert.equal(turn.answer, '贵州茅台今日上涨');
  turn = applyEvent(turn, 'task_approval', { kind: 'task_approval', seq: 6, card: { approval_id: 11, title: '创建提醒', status: 'pending' } });
  assert.deepEqual(turn.approvals.map((item) => item.approval_id), [11]);
  turn = applyEvent(turn, 'done', { kind: 'done', seq: 7, status: 'succeeded', answer: '贵州茅台今日上涨 1.2%。' });
  assert.equal(turn.status, 'done');
  assert.equal(turn.outcome, 'succeeded');
  assert.equal(turn.answer, '贵州茅台今日上涨 1.2%。');
});

test('followRun resumes after a dropped connection with after=<last seq>', async () => {
  const urls: string[] = [];
  const lastIds: (string | undefined)[] = [];
  const responses = [
    responseOf([frame(1, 'answer_delta', { text: '你' }), frame(2, 'answer_delta', { text: '好' })], { fail: true }),
    responseOf([frame(3, 'done', { status: 'succeeded' })]),
  ];
  const seen: number[] = [];
  const sleeps: number[] = [];
  const result = await followRun({
    fetchImpl: async (url, init) => {
      urls.push(url);
      lastIds.push(init.headers['Last-Event-ID']);
      return responses.shift() as StreamResponse;
    },
    urlFor: (after) => `/stream?after=${after}`,
    headers: () => ({ Authorization: 'Bearer t' }),
    onEvent: (event) => seen.push(event.id),
    idleMs: 0,
    sleep: async (ms) => {
      sleeps.push(ms);
    },
  });
  assert.equal(result, 'done');
  assert.deepEqual(urls, ['/stream?after=0', '/stream?after=2']);
  assert.deepEqual(lastIds, [undefined, '2']);
  assert.deepEqual(seen, [1, 2, 3]);
  assert.deepEqual(sleeps, [backoffMs(1)]);
});

test('followRun gives up after repeated failures and stops on 4xx', async () => {
  let calls = 0;
  const gaveUp = await followRun({
    fetchImpl: async () => {
      calls += 1;
      throw new TypeError('Network request failed');
    },
    urlFor: () => '/s',
    headers: () => ({}),
    onEvent: () => {},
    idleMs: 0,
    maxRetries: 2,
    sleep: async () => {},
  });
  assert.equal(gaveUp, 'gave_up');
  assert.equal(calls, 3);

  const rejected = await followRun({
    fetchImpl: async () => responseOf([], { status: 404 }),
    urlFor: () => '/s',
    headers: () => ({}),
    onEvent: () => {},
    idleMs: 0,
    sleep: async () => {},
  });
  assert.equal(rejected, 'rejected');
});

test('followRun returns aborted when the screen closes', async () => {
  const controller = new AbortController();
  controller.abort();
  const result = await followRun({
    fetchImpl: async () => responseOf([]),
    urlFor: () => '/s',
    headers: () => ({}),
    onEvent: () => {},
    signal: controller.signal,
    idleMs: 0,
  });
  assert.equal(result, 'aborted');
});
