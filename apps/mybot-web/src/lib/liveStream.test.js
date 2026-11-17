import assert from 'node:assert/strict';
import test from 'node:test';

import { readFileSync } from 'node:fs';

import { threadItems } from './thread.js';
import {
  NETWORK_UNSTABLE,
  STREAM_INTERRUPTED,
  THINKING_LINE_LIMIT,
  THINKING_ROTATE_MS,
  applyLiveOverlay,
  consumeSseBuffer,
  emptyLive,
  ensureTurnFaultRow,
  faultStillOpen,
  focusedRunView,
  historyHoldsLiveAnswer,
  isHandoffExecution,
  isPeerHandoff,
  isExpertHandoff,
  isRecoverableNetworkFailure,
  keepLiveOnSend,
  isRecoverableStreamError,
  liveForFocus,
  liveRunSettled,
  networkStallError,
  planStreamReconnect,
  STREAM_RECONNECT_LIMIT,
  isStoppedRun,
  isUserStop,
  presentRunsForFault,
  presentRunsForStop,
  pruneStoppedRuns,
  reduceStreamEvent,
  rememberStoppedRuns,
  stopTargetFromTurn,
  suppressLiveForStop,
  userStopError,
  shouldFailOpenTurn,
  shouldOpenRunStream,
  streamFailureMessage,
  suppressLiveForFault,
  looksLikeJsonSnippet,
  thinkingLineAt,
  thinkingRotateSignature,
  thinkingStepLines,
  truncateThinkingLine,
} from './liveStream.js';
import { composerCanSend, composerShowsStop } from './composer.js';

test('outbound tool progress describes delivery instead of a data lookup', () => {
  assert.deepEqual(thinkingStepLines([
    { step: 'tool', label: 'list_delivery_channels', text: 'list_delivery_channels: {}' },
    { step: 'tool', label: 'send_im_message', text: 'send_im_message: {"message":"测试"}' },
    { step: 'tool', label: 'send_email', text: 'send_email: {"to":"a@example.com"}' },
  ]), ['查看发送渠道', '正在发送 IM 消息', '正在发送邮件']);
});

test('sse buffer splits step and answer deltas', () => {
  const raw = [
    'id: 1',
    'event: step',
    'data: {"seq":1,"kind":"step","step":"plan","items":["查现价","写短答"],"text":"查现价、写短答"}',
    '',
    'event: answer_delta',
    'data: {"seq":2,"kind":"answer_delta","text":"现价 "}',
    '',
    'event: answer_delta',
    'data: {"seq":3,"kind":"answer_delta","text":"1680"}',
    '',
    '',
  ].join('\n');
  const { events, rest } = consumeSseBuffer(raw);
  assert.equal(rest, '');
  assert.equal(events.length, 3);
  assert.equal(events[0].step, 'plan');
  assert.deepEqual(events[0].items, ['查现价', '写短答']);
  assert.equal(events[2].text, '1680');
});

test('reducer grows the answer without stacking step bubbles', () => {
  let state = emptyLive(7);
  const events = [
    { seq: 1, kind: 'meta', execution: 'local' },
    { seq: 2, kind: 'step', step: 'plan', items: ['查现价', '写短答'], text: '查现价、写短答' },
    { seq: 3, kind: 'step', step: 'think', text: '先', partial: true },
    { seq: 4, kind: 'step', step: 'think', text: '看价', partial: true },
    { seq: 5, kind: 'step', step: 'tool', text: 'quote_a_realtime：600519', status: 'completed' },
    { seq: 6, kind: 'answer_delta', text: '现价 ' },
    { seq: 7, kind: 'answer_delta', text: '1680' },
    { seq: 6, kind: 'answer_delta', text: '重复' },
  ];
  events.forEach((event) => {
    state = reduceStreamEvent(state, event);
  });
  assert.equal(state.execution, 'local');
  assert.deepEqual(state.steps.map((item) => item.text), ['查现价', '写短答', '先看价', 'quote_a_realtime：600519']);
  assert.equal(state.answer, '现价 1680');
  const shown = applyLiveOverlay(
    [{ role: 'user', text: '多少钱' }, { role: 'status', text: '正在思考' }],
    state,
    [{ id: 7, status: 'running', answer: '' }],
  );
  assert.equal(shown.some((item) => item.role === 'status'), false);
  assert.equal(shown.filter((item) => item.role === 'step').length, 0);
  assert.equal(shown.at(-1).text, '现价 1680');
  assert.equal(shown.at(-1).streaming, true);
});

test('in-progress steps rotate on one avatar line and truncate with an ellipsis', () => {
  const long = '用户问"该不该继续持有？"——默认指000426（当前会话焦点），再把仓位、阈值和消息面逐项核对一遍';
  let state = emptyLive(8);
  [
    { seq: 1, kind: 'meta', execution: 'local' },
    {
      seq: 2,
      kind: 'step',
      step: 'plan',
      items: ['确认标的与持仓成本', '核对当前价格与关键阈值'],
      text: '确认标的与持仓成本、核对当前价格与关键阈值',
    },
    { seq: 3, kind: 'step', step: 'think', text: '先看\n持仓', partial: true },
    { seq: 4, kind: 'step', step: 'think', text: '成本', partial: true },
    { seq: 5, kind: 'step', step: 'tool', text: long, status: 'completed' },
  ].forEach((event) => {
    state = reduceStreamEvent(state, event);
  });
  const shown = applyLiveOverlay(
    [{ role: 'user', text: '该不该继续持有？' }, { role: 'status', text: '正在思考' }],
    state,
    [{ id: 8, status: 'running', answer: '' }],
  );
  assert.equal(shown.filter((item) => item.role === 'step').length, 0);
  assert.equal(shown.filter((item) => item.role === 'bot').length, 0);
  const status = shown.at(-1);
  assert.equal(status.role, 'status');
  assert.deepEqual(thinkingStepLines(status.lines), [
    '确认标的与持仓成本',
    '核对当前价格与关键阈值',
    '先看 持仓成本',
    long,
  ]);
  assert.equal(thinkingLineAt(status.lines, 0), '确认标的与持仓成本');
  assert.equal(thinkingLineAt(status.lines, 1), '核对当前价格与关键阈值');
  assert.equal(thinkingLineAt(status.lines, 2), '先看 持仓成本');
  assert.equal(thinkingLineAt(status.lines, 4), '确认标的与持仓成本');
  assert.equal(thinkingLineAt(status.lines, -1), long.length > THINKING_LINE_LIMIT
    ? truncateThinkingLine(long)
    : long);
  const clipped = thinkingLineAt(status.lines, 3);
  assert.equal(clipped.endsWith('…'), true);
  assert.ok(clipped.length <= THINKING_LINE_LIMIT);
  assert.equal(clipped.includes('\n'), false);
  assert.equal(status.text, thinkingLineAt(status.lines, status.lines.length - 1));
  assert.equal(truncateThinkingLine('短句'), '短句');
  assert.equal(thinkingLineAt([{ text: '第一行\n第二行' }], 0), '第一行 第二行');
  assert.equal(thinkingLineAt([], 2), '正在思考');
  const exact = '一'.repeat(THINKING_LINE_LIMIT);
  assert.equal(truncateThinkingLine(exact), exact);
  assert.equal(truncateThinkingLine(`${exact}二`), `${'一'.repeat(THINKING_LINE_LIMIT - 1)}…`);
  assert.ok(THINKING_ROTATE_MS >= 200 && THINKING_ROTATE_MS <= 500);
});

test('tool json payloads map to stable readable status instead of flashing raw schema', () => {
  let state = emptyLive(11);
  [
    { seq: 1, kind: 'meta', execution: 'local' },
    { seq: 2, kind: 'step', step: 'think', text: '获取公司最新财务与经营数据' },
    {
      seq: 3,
      kind: 'step',
      step: 'tool',
      label: 'kline_a_daily',
      text: 'kline_a_daily: {"schema":"daily","items":[]}',
      status: 'running',
    },
    {
      seq: 4,
      kind: 'step',
      step: 'tool',
      label: 'stock_daily_basic',
      text: 'stock_daily_basic: {"schema":"basic"}',
      status: 'completed',
    },
  ].forEach((event) => {
    state = reduceStreamEvent(state, event);
  });
  const lines = thinkingStepLines(state.steps);
  assert.deepEqual(lines, ['获取公司最新财务与经营数据', '查询K线', '查询每日指标']);
  assert.equal(looksLikeJsonSnippet('kline_a_daily: {"schema":1}'), true);
  assert.equal(
    thinkingRotateSignature(state.steps),
    '获取公司最新财务与经营数据\x01查询K线\x01查询每日指标',
  );
  let growing = reduceStreamEvent(emptyLive(12), {
    seq: 1,
    kind: 'step',
    step: 'think',
    text: '一'.repeat(THINKING_LINE_LIMIT + 8),
    partial: true,
  });
  const stable = thinkingRotateSignature(growing.steps);
  growing = reduceStreamEvent(growing, {
    seq: 2,
    kind: 'step',
    step: 'think',
    text: '一',
    partial: true,
  });
  assert.equal(thinkingRotateSignature(growing.steps), stable);
});

test('handoff execution does not replace stage bubbles with a token draft', () => {
  for (const kind of ['expert', 'peer']) {
    const live = reduceStreamEvent(emptyLive(3), { seq: 1, kind: 'meta', execution: kind });
    const items = [{ role: 'user', text: '写研报' }, { role: 'bot', text: '已经交给对方' }, { role: 'status', text: '正在思考' }];
    assert.equal(applyLiveOverlay(items, live, []), items);
    assert.equal(isHandoffExecution(kind), true);
  }
});

test('peer handoff keeps 正在思考 and drops a raw Load failed', () => {
  const live = reduceStreamEvent(emptyLive(9), { seq: 1, kind: 'meta', execution: 'peer' });
  const run = {
    id: 9,
    status: 'running',
    execution: 'peer',
    delivery: {
      direction: 'to',
      call_id: 'exp_1',
      status: 'accepted',
      agent: { name: 'peer bot', kind: 'peer_bot' },
    },
  };
  const items = [
    { role: 'user', text: '转给对方看看' },
    { role: 'delivery', delivery: run.delivery },
    { role: 'bot', text: '已经把你的需求转给对方，结果会回到这条对话里。' },
    { role: 'status', text: '正在思考' },
  ];
  const shown = applyLiveOverlay(items, live, [run]);
  assert.equal(shown.at(-1).role, 'status');
  assert.equal(shown.at(-1).text, '正在思考');
  assert.equal(shown.some((item) => String(item.text || '').includes('Load failed')), false);
  assert.equal(isPeerHandoff(live, run), true);
  assert.equal(isPeerHandoff(emptyLive(9), run), true);
  assert.equal(isPeerHandoff(null, { execution: 'local', delivery: run.delivery }), true);
  assert.equal(isPeerHandoff(emptyLive(9), { execution: 'local' }), false);
  assert.equal(isExpertHandoff(live, run), true); // deprecated alias
  assert.equal(shouldOpenRunStream({
    botId: '4', runId: 9, runBotId: '4', done: false, expert: true,
  }), false);
  assert.equal(shouldOpenRunStream({
    botId: '4', runId: 9, runBotId: '4', done: false, expert: false,
  }), true);
  assert.equal(shouldOpenRunStream({
    botId: '4', runId: 0, runBotId: '4', done: false, expert: false,
  }), false);
  assert.equal(shouldOpenRunStream({
    botId: '4', runId: 9, done: false, expert: false,
  }), false);

  const safari = new TypeError('Load failed');
  assert.equal(streamFailureMessage(safari, { expert: true }), '');
  assert.equal(streamFailureMessage(safari, { aborted: true }), '');
  assert.equal(streamFailureMessage(safari), NETWORK_UNSTABLE);
  assert.equal(streamFailureMessage(safari), STREAM_INTERRUPTED);
  assert.equal(streamFailureMessage(safari).includes('Load failed'), false);
  const timedOut = networkStallError();
  assert.equal(isRecoverableNetworkFailure(timedOut), true);
  assert.equal(streamFailureMessage(timedOut, { aborted: true }), NETWORK_UNSTABLE);
  assert.equal(streamFailureMessage(timedOut, { expert: true }), '');
  assert.equal(streamFailureMessage(new TypeError('Failed to fetch')), STREAM_INTERRUPTED);
  assert.equal(
    streamFailureMessage(new TypeError('NetworkError when attempting to fetch resource.')),
    STREAM_INTERRUPTED,
  );
  const abort = new Error('The operation was aborted.');
  abort.name = 'AbortError';
  assert.equal(streamFailureMessage(abort), '');
  assert.equal(streamFailureMessage(new Error('运行不存在')), '运行不存在');
  assert.equal(streamFailureMessage(new Error('运行不存在'), { expert: true }), '');
  assert.equal(isRecoverableStreamError('Load failed'), true);
  assert.equal(isRecoverableStreamError(STREAM_INTERRUPTED), true);
  assert.equal(isRecoverableStreamError('发送失败'), false);
  assert.equal(isRecoverableStreamError(''), false);
});

test('live overlay stays until history holds the settled answer', () => {
  assert.equal(historyHoldsLiveAnswer(null), false);
  assert.equal(historyHoldsLiveAnswer({ status: 'running', answer: '半截' }), false);
  assert.equal(historyHoldsLiveAnswer({ status: 'queued', answer: '' }), false);
  assert.equal(historyHoldsLiveAnswer({ status: 'succeeded', answer: '' }), false);
  assert.equal(historyHoldsLiveAnswer({ status: 'succeeded', answer: '技能列表' }), true);
  assert.equal(historyHoldsLiveAnswer({ status: 'failed', error: '失败' }), true);
  assert.equal(historyHoldsLiveAnswer({
    status: 'succeeded',
    answer: '',
    task_approvals: [{ approval_id: 6 }],
  }), true);

  const live = { ...emptyLive(4, '1'), execution: 'local', answer: '技能列表', done: true };
  const shown = applyLiveOverlay(
    [{ role: 'user', text: '你有什么技能？' }, { role: 'status', text: '正在思考' }],
    live,
    [{ id: 4, status: 'running', answer: '' }],
  );
  assert.equal(shown.at(-1).role, 'bot');
  assert.equal(shown.at(-1).text, '技能列表');
  assert.equal(shown.some((item) => item.role === 'status'), false);
});

test('a finished local turn with a library marker shows the card before history settles', () => {
  const live = {
    ...emptyLive(8, '1'),
    execution: 'local',
    done: true,
    answer: '已整理成一页。\n\n<!--library_page {"id":9,"title":"借鉴方案","summary":"已整理成一页。","toc":["目标"]}-->',
  };
  const shown = applyLiveOverlay(
    [{ role: 'user', text: '写成页面' }, { role: 'status', text: '正在思考' }],
    live,
    [{ id: 8, status: 'running', answer: '' }],
  );
  const bubble = shown.at(-1);
  assert.equal(bubble.role, 'bot');
  assert.equal(bubble.reader.libraryItemId, 9);
  assert.equal(bubble.reader.title, '借鉴方案');
  assert.equal(bubble.text.includes('library_page'), false);
  assert.match(bubble.text, /已整理成一页/);
});

test('a task approval event becomes a clickable card before the answer finishes', () => {
  let state = reduceStreamEvent(emptyLive(9), {
    seq: 1,
    kind: 'task_approval',
    card: {
      type: 'task_approval',
      approval_id: 6,
      approval_required: true,
      kind: 'price_alert',
      status: 'pending',
      title: '到价提醒',
      summary: '高于 4100',
    },
  });
  state = reduceStreamEvent(state, {
    seq: 2,
    kind: 'task_approval',
    card: {
      type: 'task_approval',
      approval_id: 6,
      approval_required: true,
      kind: 'price_alert',
      status: 'pending',
      summary: '高于 4100',
    },
  });
  state = reduceStreamEvent(state, {
    seq: 3,
    kind: 'task_approval',
    card: {
      type: 'task_approval',
      approval_id: 5,
      approval_required: true,
      kind: 'price_alert',
      status: 'pending',
      summary: '低于 3985',
    },
  });
  assert.deepEqual(state.taskApprovals.map((item) => item.approval_id), [6, 5]);
  const shown = applyLiveOverlay(
    [{ role: 'user', text: '帮我设到价提醒' }, { role: 'status', text: '正在思考' }],
    state,
    [{ id: 9, status: 'running', answer: '', task_approvals: state.taskApprovals }],
  );
  const cards = shown.flatMap((item) => item.taskApprovals || []);
  assert.deepEqual(cards.map((item) => item.approval_id), [6, 5]);
  assert.equal(shown.some((item) => item.role === 'status'), true);
});

test('send keeps a stream that already belongs to the new run', () => {
  const live = { ...emptyLive(3, '4'), answer: '技能', lastSeq: 8 };
  assert.equal(keepLiveOnSend(live, 3, '4'), live);
  assert.equal(keepLiveOnSend(live, 3, 4), live);
  const replaced = keepLiveOnSend(live, 4, '4');
  assert.equal(replaced.runId, 4);
  assert.equal(replaced.answer, '');
  assert.equal(keepLiveOnSend(null, 3, '4').runId, 3);
  assert.equal(keepLiveOnSend(live, 3, '5').botId, '5');
});

test('settled run drops the live overlay so history keeps one answer', () => {
  const live = {
    ...emptyLive(4),
    execution: 'local',
    answer: '现价 1680',
    done: true,
    steps: [{ step: 'tool', text: 'quote_a_realtime', partial: false, status: 'completed' }],
  };
  const items = [{ role: 'user', text: '多少钱' }, { role: 'bot', text: '现价 1680' }];
  assert.deepEqual(
    applyLiveOverlay(items, live, [{ id: 4, status: 'succeeded', answer: '现价 1680' }]),
    items,
  );
});

test('a streaming schedule wake keeps the turn boundary on the live bubble', () => {
  const live = { ...emptyLive(9), execution: 'local', answer: '到点啦', done: false };
  const shown = applyLiveOverlay(
    [{ role: 'bot', text: '更早的回答', followUp: '旧问题？' }, { role: 'status', text: '正在思考', closesFollowUp: true }],
    live,
    [{ id: 9, status: 'running', origin: 'schedule', user_message: '', answer: '' }],
  );
  assert.equal(shown.at(-1).role, 'bot');
  assert.equal(shown.at(-1).text, '到点啦');
  assert.equal(shown.at(-1).closesFollowUp, true);
  assert.equal(shown.some((item) => item.role === 'status'), false);
});

test('switching focus drops the other bot live and does not open its stream', () => {
  const onA = emptyLive(42, 1);
  assert.equal(onA.botId, '1');
  assert.equal(liveForFocus(onA, 1), onA);
  assert.equal(liveForFocus(onA, '1'), onA);
  assert.equal(liveForFocus(onA, 2), null);
  assert.equal(liveForFocus(emptyLive(42), 1), null);

  const whileSending = focusedRunView({
    focusBotId: '1',
    sending: true,
    sendingBotId: '1',
    historyBotId: '1',
    runs: [{ id: 42, status: 'running' }],
    live: onA,
  });
  assert.equal(whileSending.working, true);
  assert.equal(whileSending.live, onA);
  assert.equal(shouldOpenRunStream({
    botId: '1',
    runId: whileSending.live.runId,
    runBotId: whileSending.live.botId,
    done: false,
    expert: false,
  }), true);

  const switched = focusedRunView({
    focusBotId: '2',
    sending: true,
    sendingBotId: '1',
    historyBotId: '1',
    runs: [{ id: 42, status: 'running', user_message: '只属于 A' }],
    live: onA,
  });
  assert.equal(switched.live, null);
  assert.equal(switched.runs.length, 0);
  assert.equal(switched.running, false);
  assert.equal(switched.sendingHere, false);
  assert.equal(switched.working, false);
  assert.equal(shouldOpenRunStream({
    botId: '2',
    runId: onA.runId,
    runBotId: onA.botId,
    done: false,
    expert: false,
  }), false);
  const quiet = applyLiveOverlay(
    [{ role: 'user', text: 'B 的历史' }],
    switched.live,
    switched.runs,
  );
  assert.equal(quiet.some((item) => item.role === 'status'), false);
  assert.equal(quiet.at(-1).text, 'B 的历史');

  const own = focusedRunView({
    focusBotId: 2,
    sending: false,
    sendingBotId: null,
    historyBotId: 2,
    runs: [{ id: 9, status: 'running' }],
    live: emptyLive(9, 2),
  });
  assert.equal(own.working, true);
  assert.equal(own.running, true);
  assert.equal(shouldOpenRunStream({
    botId: '2',
    runId: own.live.runId,
    runBotId: own.live.botId,
    done: false,
    expert: false,
  }), true);
});

test('timeout or a clean disconnect ends the turn, expert abort does not', () => {
  assert.equal(shouldFailOpenTurn({ closed: true }), true);
  assert.equal(shouldFailOpenTurn({ timedOut: true }), true);
  assert.equal(shouldFailOpenTurn({ failed: true }), true);
  assert.equal(shouldFailOpenTurn({ sawDone: true, closed: true }), false);
  assert.equal(shouldFailOpenTurn({ aborted: true, closed: true }), false);
  assert.equal(shouldFailOpenTurn({ expert: true, closed: true, timedOut: true }), false);
  assert.equal(shouldFailOpenTurn({}), false);
});

test('weak net clears stacked thinking rows and unblocks send after the failure', () => {
  const runs = [
    { id: 1, status: 'running', user_message: '我想看看持仓', answer: '' },
    { id: 2, status: 'running', user_message: '哪只亏的多？', answer: '' },
  ];
  const thinking = threadItems(runs);
  assert.equal(thinking.filter((item) => item.role === 'status').length, 2);

  const fault = {
    botId: '4',
    runIds: [1, 2],
    message: NETWORK_UNSTABLE,
    echo: null,
  };
  const stalled = focusedRunView({
    focusBotId: '4',
    sending: false,
    historyBotId: '4',
    runs,
    live: emptyLive(2, '4'),
    stalledRunIds: fault.runIds,
  });
  assert.equal(stalled.running, false);
  assert.equal(stalled.liveBusy, false);
  assert.equal(stalled.working, false);
  assert.equal(suppressLiveForFault(stalled.live, fault, runs), null);

  const shown = ensureTurnFaultRow(
    threadItems(presentRunsForFault(runs, fault)),
    fault,
    runs,
  );
  assert.equal(shown.filter((item) => item.role === 'status').length, 0);
  assert.equal(shown.filter((item) => item.role === 'retry').length, 1);
  assert.equal(shown.at(-1).text, '网络不稳定，点重试');
  assert.deepEqual(
    shown.filter((item) => item.role === 'user').map((item) => item.text),
    ['我想看看持仓', '哪只亏的多？'],
  );

  const settled = [
    { id: 1, status: 'succeeded', user_message: '我想看看持仓', answer: '三只持仓' },
    { id: 2, status: 'succeeded', user_message: '哪只亏的多？', answer: 'A 亏得多' },
  ];
  assert.equal(faultStillOpen(fault, settled), false);
  assert.equal(faultStillOpen(fault, runs), true);
  const after = ensureTurnFaultRow(threadItems(presentRunsForFault(settled, fault)), fault, settled);
  assert.equal(after.some((item) => item.role === 'retry'), false);
  assert.equal(after.some((item) => item.text === 'A 亏得多'), true);
});

test('user stop aborts the visible turn without a retry row', () => {
  const runs = [
    { id: 4, status: 'running', user_message: '帮我看看', answer: '' },
  ];
  const live = { ...emptyLive(4, '1'), answer: '先看成本' };
  const target = stopTargetFromTurn({ runs, live });
  assert.deepEqual(target.ids, [4]);
  assert.equal(target.answers[4], '先看成本');
  const stopped = rememberStoppedRuns(null, target.ids, target.answers);
  assert.equal(isStoppedRun(stopped, 4), true);
  const view = focusedRunView({
    focusBotId: '1',
    sending: false,
    historyBotId: '1',
    runs,
    live,
    stalledRunIds: stopped.ids,
  });
  assert.equal(view.running, false);
  assert.equal(view.liveBusy, false);
  assert.equal(view.working, false);
  assert.equal(suppressLiveForStop(live, stopped), null);
  const shown = threadItems(presentRunsForStop(runs, stopped));
  assert.equal(shown.some((item) => item.role === 'status'), false);
  assert.equal(shown.some((item) => item.role === 'retry'), false);
  assert.equal(shown.find((item) => item.role === 'bot').text, '先看成本');
  const settled = [{ ...runs[0], status: 'succeeded', answer: '完整回复' }];
  assert.equal(presentRunsForStop(settled, stopped)[0].status, 'succeeded');
  assert.equal(presentRunsForStop(settled, stopped)[0].answer, '完整回复');
  const pruned = pruneStoppedRuns(stopped, settled);
  assert.deepEqual(pruned.ids, []);
  assert.equal(pruneStoppedRuns(stopped, runs), stopped);
  const reason = userStopError();
  assert.equal(isUserStop(reason, { reason }), true);
  assert.equal(isUserStop(new Error('x'), { reason }), true);
  assert.equal(streamFailureMessage(reason, { aborted: true }), '');
  assert.equal(shouldFailOpenTurn({ aborted: true, closed: true }), false);
});

test('a send that never returned a run still shows the user line and retry', () => {
  const fault = {
    botId: '4',
    runIds: [],
    message: NETWORK_UNSTABLE,
    echo: { text: '我想看看持仓' },
  };
  assert.equal(faultStillOpen(fault, []), true);
  const shown = ensureTurnFaultRow([{ role: 'bot', text: '你好' }], fault, []);
  assert.equal(shown.at(-2).text, '我想看看持仓');
  assert.equal(shown.at(-1).role, 'retry');
  assert.equal(shown.at(-1).text, NETWORK_UNSTABLE);
});

test('notice steps become one visible notice, not a thinking line', () => {
  let state = emptyLive(7, '3');
  for (const event of [
    { seq: 1, kind: 'step', step: 'notice', text: '已改用平台模型', notice_kind: 'model_fallback' },
    { seq: 2, kind: 'step', step: 'notice', text: '已改用平台模型' },
    { seq: 3, kind: 'step', step: 'think', text: '读图中' },
  ]) state = reduceStreamEvent(state, event);
  assert.deepEqual(state.notices, ['已改用平台模型']);
  assert.deepEqual(state.steps.map((step) => step.step), ['think']);
  const runs = [{ id: 7, status: 'running', user_message: '看图', answer: '' }];
  const once = applyLiveOverlay([{ role: 'user', text: '看图' }], state, runs);
  assert.deepEqual(once.map((item) => item.role), ['user', 'notice', 'status']);
  const persisted = [{ role: 'user', text: '看图' }, { role: 'notice', text: '已改用平台模型' }];
  assert.equal(applyLiveOverlay(persisted, state, runs).filter((item) => item.role === 'notice').length, 1);
});

function workPlan(runId, phase, outcome = '') {
  return {
    run_id: runId, bot_id: '1', plan_version: 2, goal_revision: 1, task_state_version: 3, seq: 3,
    phase, outcome, tasks: [{ task_id: 'respond', title: '分析', status: phase === 'running' ? 'in_progress' : 'failed' }],
  };
}

test('run 756: a failed run with a stale running plan does not keep the composer locked', () => {
  // SSE dropped before `done`; the last plan event still says running, but
  // history already holds the failed terminal row.
  const live = reduceStreamEvent(emptyLive(756, '1'), { kind: 'turn_plan', plan: workPlan(756, 'running') });
  const runs = [{ id: 756, status: 'failed', user_message: '分析股票 600570', answer: '', error: '本次分析未完成' }];
  assert.equal(liveRunSettled({ live, runs }), true);
  const view = focusedRunView({ focusBotId: '1', historyBotId: '1', runs, live });
  assert.equal(view.liveBusy, false);
  assert.equal(view.working, false);
  const inFlight = composerShowsStop({ running: view.running, liveBusy: view.liveBusy });
  assert.equal(inFlight, false);
  assert.equal(composerCanSend({ draft: '继续', hasBot: true, sending: false, inFlight }), true);

  const stillRunning = [{ ...runs[0], status: 'running', error: '' }];
  assert.equal(focusedRunView({ focusBotId: '1', historyBotId: '1', runs: stillRunning, live }).liveBusy, true);
  const terminalPlan = reduceStreamEvent(live, { kind: 'turn_plan', plan: { ...workPlan(756, 'failed', 'failed'), task_state_version: 4, seq: 4 } });
  assert.equal(terminalPlan.turnPlan.outcome, 'failed');
  assert.equal(focusedRunView({ focusBotId: '1', historyBotId: '1', runs: stillRunning, live: terminalPlan }).liveBusy, false);
  const paused = [{ ...runs[0], status: 'paused', error: '' }];
  assert.equal(liveRunSettled({ live, runs: paused }), false);
});

test('V2 reconnect finishes terminal turns and gives up after a bounded number of attempts', () => {
  const running = workPlan(756, 'running');
  const run = { id: 756, status: 'running' };
  assert.equal(planStreamReconnect({ plan: null, run }), 'fail');
  assert.equal(planStreamReconnect({ plan: running, run, attempts: 0 }), 'retry');
  assert.equal(planStreamReconnect({ plan: running, run, attempts: STREAM_RECONNECT_LIMIT - 1 }), 'retry');
  assert.equal(planStreamReconnect({ plan: running, run, attempts: STREAM_RECONNECT_LIMIT }), 'give_up');
  assert.equal(planStreamReconnect({ plan: workPlan(756, 'failed', 'failed'), run }), 'finish');
  assert.equal(planStreamReconnect({ plan: running, run: { ...run, status: 'failed' } }), 'finish');
  assert.equal(planStreamReconnect({ plan: running, run: { ...run, status: 'waiting_user' } }), 'retry');
});

test('Chat stream reconnect releases the composer instead of retrying forever', () => {
  const chat = readFileSync(new URL('../pages/Chat.jsx', import.meta.url), 'utf8');
  assert.match(chat, /planStreamReconnect\(\{ plan: known, run, attempts: reconnectAttempts\.current\.count \}\)/);
  assert.match(chat, /failTurnRef\.current\(NETWORK_UNSTABLE, \{ reconnectExhausted: true \}\)/);
  assert.match(chat, /!isTurnPlanTerminal\(knownPlan\) && !reconnectExhausted/);
  assert.match(chat, /liveRunSettled\(\{ live: scopedLive, runs: visibleRuns, plan: durableLivePlan \}\)/);
});
