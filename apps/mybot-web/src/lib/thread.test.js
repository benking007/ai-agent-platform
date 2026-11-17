import assert from 'node:assert/strict';
import test from 'node:test';
import { setActiveLanguage, translate } from './i18n.js';

import {
  allowsPageCard,
  applyPendingChoice,
  buildingProposalIds,
  deliveryOpenUrl,
  deliveryVerb,
  extractProposal,
  isLongForm,
  lastOpenProposal,
  normalizeDelivery,
  resolveAgentIcon,
  proposalCreatePayload,
  proposalReply,
  proposalStatusHint,
  readerFromMarkdown,
  activeFollowUp,
  followUpFromRun,
  splitAskUser,
  splitFollowUp,
  splitStructured,
  threadItems,
  humanPriceAlertSummary,
  normalizeTaskApproval,
  openConfirmTarget,
  taskApprovalHint,
  taskApprovalOpen,
  withTaskApprovalState,
  itemsForRun,
  runsEchoPending,
} from './thread.js';

const PROPOSAL = {
  name: '贵州茅台跌破1300提醒',
  task_type: 'W3_CONDITION',
  schedule_type: 'daily',
  schedule_value: '15:10',
  description: '收盘价跌破 1300 时提醒',
  symbols: ['600519'],
  timezone: 'Asia/Shanghai',
};

const PROPOSAL_ANSWER = [
  '可以按这个盯盘规则跑。',
  '',
  '请回复确认后开始运行。',
  '',
  '```json',
  JSON.stringify({ proposal: PROPOSAL }),
  '```',
].join('\n');

test('pending user bubble stays until history echoes that line', () => {
  const intro = [{ id: 2, status: 'succeeded', user_message: '你好', answer: '我是选股专家' }];
  assert.equal(runsEchoPending(intro, { text: '你有什么技能？' }), false);
  assert.equal(runsEchoPending(intro, { text: '' }), false);
  assert.equal(runsEchoPending([
    ...intro,
    { id: 3, status: 'running', user_message: '你有什么技能？', answer: '' },
  ], { text: '你有什么技能？' }), true);
  assert.equal(runsEchoPending([
    { id: 3, status: 'running', user_message: '看图', answer: '' },
  ], { text: '看图', images: [{ id: 'a' }, { id: 'b' }] }), false);
});

test('a running turn is only the user line and 正在思考', () => {
  const items = threadItems([
    {
      id: 7,
      status: 'running',
      user_message: '今天有公告吗',
      answer: '',
      events: [{ kind: 'tool', name: 'quote' }],
      tool_calls: ['quote'],
      steps: ['拉行情', '读公告'],
    },
  ]);
  assert.deepEqual(items, [
    { role: 'user', text: '今天有公告吗' },
    { role: 'status', text: '正在思考' },
  ]);
  const packed = JSON.stringify(items);
  assert.equal(packed.includes('tool'), false);
  assert.equal(packed.includes('quote'), false);
  assert.equal(packed.includes('步骤'), false);
  assert.equal(packed.includes('拉行情'), false);
});

test('a user stop drops 正在思考 and keeps a partial answer', () => {
  const thinking = threadItems([{
    id: 8,
    status: 'running',
    user_message: '今天有公告吗',
    answer: '',
  }]);
  assert.equal(thinking.some((item) => item.role === 'status'), true);
  const stopped = threadItems([{
    id: 8,
    status: 'client_stopped',
    user_message: '今天有公告吗',
    answer: '先核对成本',
  }]);
  assert.equal(stopped.some((item) => item.role === 'status'), false);
  assert.equal(stopped.some((item) => item.role === 'retry'), false);
  assert.equal(stopped.find((item) => item.role === 'user').text, '今天有公告吗');
  assert.equal(stopped.find((item) => item.role === 'bot').text, '先核对成本');
  const quiet = threadItems([{
    id: 8,
    status: 'client_stopped',
    user_message: '今天有公告吗',
    answer: '',
  }]);
  assert.equal(quiet.some((item) => item.role === 'status'), false);
  assert.equal(quiet.some((item) => item.role === 'bot'), false);
});

test('a stalled turn replaces 正在思考 with a retry line', () => {
  const items = threadItems([
    {
      id: 8,
      status: 'client_stalled',
      user_message: '我想看看持仓',
      answer: '',
      error: '网络不稳定，点重试',
    },
  ]);
  assert.deepEqual(items, [
    { role: 'user', text: '我想看看持仓' },
    { role: 'retry', text: '网络不稳定，点重试' },
  ]);
  assert.equal(items.some((item) => item.role === 'status'), false);
});

const EXPERT_AGENT = {
  id: 1,
  kind: 'myfund_expert',
  name: '麦复AI专家',
  icon: 'https://myfund.work/favicon.svg',
  open_url: 'https://myfund.work/',
};

const PEER_AGENT = {
  id: 9,
  kind: 'peer_bot',
  name: '研究助手',
  icon: 'https://invstbot.com/favicon.svg',
  open_url: 'https://invstbot.com/42',
};

test('local answers do not invent a delivery pill', () => {
  const items = threadItems([
    { status: 'succeeded', user_message: '600519 现在多少钱', answer: '现价 10。' },
  ]);
  assert.equal(items.some((item) => item.role === 'delivery'), false);
  assert.equal(normalizeDelivery(null), null);
  assert.equal(normalizeDelivery({ direction: 'to', agent: {} }), null);
  assert.equal(resolveAgentIcon({ kind: 'peer_bot', icon: '' }), '');
});

test('in-flight expert run can show a dispatch progress bubble before 正在思考', () => {
  const delivery = {
    direction: 'to',
    selected: true,
    call_id: 'exp_note',
    agent: EXPERT_AGENT,
  };
  const items = threadItems([
    {
      status: 'running',
      user_message: '帮我写一份茅台深度研报',
      answer: '',
      delivery,
      progress_notes: [
        { phase: 'dispatch', text: '分析任务已经交给麦复AI专家，好了会回到这。' },
      ],
    },
  ]);
  assert.equal(items[0].role, 'user');
  assert.equal(items[1].role, 'delivery');
  assert.equal(items[2].role, 'bot');
  assert.equal(items[2].text, '分析任务已经交给麦复AI专家，好了会回到这。');
  assert.equal(items[2].reader, null);
  assert.equal(items[3].role, 'status');
  assert.equal(items[3].text, '正在思考');
});

test('completed expert run keeps progress bubbles next to the report card', () => {
  const items = threadItems([
    {
      status: 'succeeded',
      user_message: '帮我写一份茅台深度研报',
      answer: '这是一份深度研报摘要。',
      delivery: {
        direction: 'from',
        selected: false,
        call_id: 'exp_done',
        agent: EXPERT_AGENT,
      },
      progress_notes: [
        { phase: 'dispatch', text: '已经发给麦复AI专家了。' },
        { phase: 'complete', text: '麦复AI专家写完了，结果在下面。' },
      ],
    },
  ]);
  assert.deepEqual(items.map((item) => item.role), ['user', 'delivery', 'bot', 'bot', 'bot']);
  assert.equal(items[2].text, '已经发给麦复AI专家了。');
  assert.equal(items[3].text, '麦复AI专家写完了，结果在下面。');
  assert.equal(items[4].text, '这是一份深度研报摘要。');
});

test('agent readout follows the page card as one normal bot bubble', () => {
  const items = threadItems([
    {
      status: 'succeeded',
      user_message: '帮我写一份茅台深度研报',
      answer: '导语',
      cards: [{
        type: 'reader',
        title: '茅台',
        excerpt: '导语',
        markdown: '# 茅台\n\n正文',
      }],
      delivery: {
        direction: 'from',
        selected: false,
        call_id: 'exp_read',
        agent: EXPERT_AGENT,
      },
      progress_notes: [
        { phase: 'dispatch', text: '已经发给麦复AI专家了。' },
        { phase: 'complete', kind: 'readout', text: '我的看法是估值中性，你可以接着问分红。' },
      ],
    },
  ]);
  assert.deepEqual(items.map((item) => item.role), ['user', 'delivery', 'bot', 'bot', 'bot']);
  assert.equal(items[2].text, '已经发给麦复AI专家了。');
  assert.equal(items[3].text, '');
  assert.equal(items[3].reader.title, '茅台');
  assert.equal(items[4].text, '我的看法是估值中性，你可以接着问分红。');
  assert.equal(items[4].reader, null);
  assert.equal(items[4].ask, null);
});

test('in-flight expert run shows selected 已发消息给 before 正在思考', () => {
  const delivery = {
    direction: 'to',
    selected: true,
    call_id: 'exp_1',
    agent: EXPERT_AGENT,
  };
  const items = threadItems([
    {
      status: 'running',
      user_message: '帮我写一份茅台深度研报',
      answer: '',
      delivery,
    },
  ]);
  assert.equal(items[0].role, 'user');
  assert.equal(items[1].role, 'delivery');
  assert.equal(items[1].delivery.direction, 'to');
  assert.equal(items[1].delivery.selected, true);
  assert.equal(items[1].delivery.agent.name, '麦复AI专家');
  assert.equal(items[2].role, 'status');
  assert.equal(deliveryVerb('to', 'in_progress'), '已发消息给');
});

test('expert reply shows 消息来自 without guessing the agent name', () => {
  const items = threadItems([
    {
      status: 'succeeded',
      user_message: '帮我写一份茅台深度研报',
      answer: '这是一份深度研报摘要。',
      delivery: {
        direction: 'from',
        selected: false,
        call_id: 'exp_2',
        agent: EXPERT_AGENT,
      },
    },
  ]);
  assert.equal(items[1].role, 'delivery');
  assert.equal(items[1].delivery.direction, 'from');
  assert.equal(items[1].delivery.agent.open_url, 'https://myfund.work/');
  assert.equal(items[2].role, 'bot');
  assert.equal(deliveryVerb('from'), '消息来自');
});

test('peer reply appends 消息来自 and does not rewrite 已发消息给', () => {
  const sent = {
    direction: 'to',
    selected: true,
    status: 'in_progress',
    call_id: 'exp_same',
    agent: EXPERT_AGENT,
  };
  const running = threadItems([{
    status: 'running',
    user_message: '请麦复看一下',
    answer: '',
    delivery: sent,
    deliveries: [sent],
  }]);
  assert.equal(running.filter((item) => item.role === 'delivery').length, 1);
  assert.equal(running[1].delivery.direction, 'to');
  assert.equal(
    deliveryVerb(running[1].delivery.direction, running[1].delivery.status),
    '已发消息给',
  );

  const replied = {
    direction: 'from',
    selected: false,
    status: 'received',
    call_id: 'exp_same',
    agent: EXPERT_AGENT,
  };
  const done = threadItems([{
    status: 'succeeded',
    user_message: '请麦复看一下',
    answer: '看完了，结论在上面。',
    delivery: replied,
    deliveries: [sent, replied],
  }]);
  const tips = done.filter((item) => item.role === 'delivery');
  assert.equal(tips.length, 2);
  assert.equal(tips[0].delivery.direction, 'to');
  assert.equal(tips[0].delivery.call_id, 'exp_same');
  assert.equal(deliveryVerb(tips[0].delivery.direction, tips[0].delivery.status), '已发消息给');
  assert.notEqual(
    deliveryVerb(tips[0].delivery.direction, tips[0].delivery.status),
    '消息来自',
  );
  assert.equal(tips[1].delivery.direction, 'from');
  assert.equal(deliveryVerb(tips[1].delivery.direction, tips[1].delivery.status), '消息来自');
  assert.equal(sent.direction, 'to');
  assert.notEqual(tips[0].delivery, tips[1].delivery);
  const shape = done.map((item) => (
    item.role === 'delivery' ? item.delivery.direction : item.role
  ));
  assert.deepEqual(shape, ['user', 'to', 'bot', 'from']);
  assert.equal(done[2].text, '看完了，结论在上面。');
});

test('peer tips show once, and the inbound task stays out of the red bubble', () => {
  const sent = {
    direction: 'to',
    status: 'sent',
    call_id: 'peer1',
    agent: PEER_AGENT,
  };
  const again = {
    direction: 'to',
    status: 'sent',
    call_id: 'peer2',
    agent: PEER_AGENT,
  };
  const sender = threadItems([{
    origin: 'message',
    status: 'succeeded',
    user_message: '@行情助手 查下恒生电子',
    answer: '已经发给行情助手。',
    deliveries: [sent, again],
  }]);
  assert.deepEqual(sender.map((item) => item.role), ['user', 'delivery', 'bot']);
  assert.equal(sender[0].text, '@行情助手 查下恒生电子');
  assert.equal(sender[2].text, '已经发给行情助手。');
  assert.equal(sender[1].delivery.call_id, 'peer2');
  assert.equal(sender[1].delivery.agent.kind, 'peer_bot');
  assert.equal(deliveryVerb(sender[1].delivery.direction, sender[1].delivery.status), '已发消息给');

  const inbound = threadItems([{
    origin: 'peer',
    status: 'succeeded',
    user_message: '来自「牛马」的消息：\n请分析一下今日 A 股',
    answer: '大盘这样看。',
    peer: { role: 'inbound', call_id: 'peerabc', agent: PEER_AGENT },
  }]);
  assert.deepEqual(inbound.map((item) => item.role), ['delivery', 'bot']);
  assert.equal(inbound[1].text, '大盘这样看。');
  assert.equal(inbound[0].delivery.direction, 'from');
  assert.equal(inbound[0].delivery.call_id, 'peerabc');
  assert.equal(deliveryVerb(inbound[0].delivery.direction, inbound[0].delivery.status), '消息来自');
  assert.equal(inbound.some((item) => item.role === 'user'), false);
  assert.equal(JSON.stringify(inbound).includes('来自「'), false);
  assert.equal(JSON.stringify(inbound).includes('请分析一下'), false);

  const reply = threadItems([{
    origin: 'peer_reply',
    status: 'succeeded',
    user_message: '恒生电子收盘 19.74',
    answer: '恒生电子收盘 19.74',
    deliveries: [{
      direction: 'from',
      call_id: 'peerabc',
      status: 'received',
      agent: PEER_AGENT,
    }],
  }]);
  assert.deepEqual(reply.map((item) => item.role), ['delivery', 'bot']);
  assert.equal(reply[1].text, '恒生电子收盘 19.74');
  assert.equal(reply.some((item) => item.role === 'user'), false);
  assert.equal(deliveryVerb(reply[0].delivery.direction, reply[0].delivery.status), '消息来自');
  assert.equal(deliveryVerb('to'), '已发消息给');
  assert.equal(deliveryVerb('from'), '消息来自');
});

test('failed expert turn keeps to-pill 投递未完成 and never says 消息来自', () => {
  const delivery = {
    direction: 'to',
    selected: false,
    status: 'failed',
    call_id: 'exp_fail',
    agent: {
      ...EXPERT_AGENT,
      open_url: 'https://myfund.work/?expert_call_id=exp_fail&session_id=mybot:1:9',
    },
  };
  const items = threadItems([
    {
      status: 'failed',
      user_message: '帮我写一份茅台深度研报',
      answer: '',
      error: '专家内部错误',
      delivery,
    },
  ]);
  assert.equal(items[1].role, 'delivery');
  assert.equal(items[1].delivery.direction, 'to');
  assert.equal(items[1].delivery.status, 'failed');
  assert.equal(items[1].delivery.selected, false);
  assert.equal(deliveryVerb(items[1].delivery.direction, items[1].delivery.status), '投递未完成');
  assert.notEqual(deliveryVerb('to', 'failed'), '消息来自');
  const opened = new URL(deliveryOpenUrl(items[1].delivery));
  assert.equal(opened.searchParams.get('expert_call_id'), 'exp_fail');
  assert.equal(opened.searchParams.get('session_id'), 'mybot:1:9');
  assert.equal(items[2].role, 'bot');
});

test('empty failed replies use neutral copy rather than exposing platform diagnostics', () => {
  setActiveLanguage('zh');
  try {
    for (const extra of [{}, { cards: [{ type: 'reader', markdown: '# Owned report\n\nKept facts', title: 'Owned report' }] }]) {
      const items = threadItems([{ id: 99, status: 'failed', user_message: '请分析现金流', answer: '', error: 'LLM provider schema failed: /private/platform/logs', ...extra }]);
      assert.equal(items.at(-1).text, '这次暂时无法回复，请稍后再试。');
      assert.equal(items.some((item) => /LLM provider|schema failed|private\/platform/.test(item.text || '')), false);
    }
    const points = threadItems([{
      id: 102,
      status: 'failed',
      user_message: '帮我分析一下贵州茅台',
      answer: '',
      failure_code: 'insufficient_points',
    }]);
    assert.equal(points.at(-1).role, 'insufficient_points');
    assert.equal(points.at(-1).text, '点数不足，请充值点数');
    assert.equal(points.at(-1).hint, '本次分析未开始，也未扣费。');
    assert.notEqual(points.at(-1).text, '这次暂时无法回复，请稍后再试。');
    const kept = threadItems([{ id: 100, status: 'partial', user_message: '请分析现金流', answer: '现金流改善，但仍须关注应收账款周转风险。', error: 'INTERNAL_ERROR' }]);
    assert.equal(kept.at(-1).text, '现金流改善，但仍须关注应收账款周转风险。');
    setActiveLanguage('en');
    assert.equal(threadItems([{ id: 101, status: 'failed', answer: '' }]).at(-1).text, 'Unable to reply right now. Please try again later.');
  } finally { setActiveLanguage(null); }
});

test('failed replies with retained content carry failure status without hiding the answer or reader', () => {
  const answer = '已确认部分历史样本，资产回报仍待核验。';
  const run = { id: 716, status: 'failed', execution: 'local', user_message: '分析选举后资产表现', answer,
    error: '报告预留 token 预算不足 /private/platform/logs',
    cards: [{ type: 'reader', kind: 'library', library_item_id: 718, markdown: '', title: '已保留的资料' }] };
  for (const language of ['zh', 'en']) {
    setActiveLanguage(language);
    try {
      const items = threadItems([run], { withRunId: true });
      const kept = items.find((item) => item.role === 'bot');
      assert.equal(kept.status, 'failed');
      assert.equal(kept.text, answer);
      assert.equal(kept.reader.title, '已保留的资料');
      assert.equal(kept.reader.libraryItemId, 718);
      assert.equal(kept.runId, 716);
      assert.equal(items.some((item) => item.role === 'retry' || item.fault), false);
      assert.equal(/token|private\/platform/.test(JSON.stringify(items)), false);
      assert.equal(translate('chat.incompleteWithContent'), language === 'zh'
        ? '本次分析未完成，以下为已保留内容。'
        : 'This analysis is incomplete. The content below has been preserved.');
      assert.equal(run.status, 'failed');
      assert.equal(run.answer, answer);
      const plain = threadItems([{ ...run, cards: [] }]).find((item) => item.role === 'bot');
      assert.equal(plain.status, 'failed');
      assert.equal(plain.text, answer);
      assert.equal(plain.reader, null);
    } finally { setActiveLanguage(null); }
  }
  for (const status of ['partial', 'succeeded']) {
    const kept = threadItems([{ ...run, status }]).find((item) => item.role === 'bot');
    assert.equal(kept.text, answer);
    assert.equal(kept.reader.title, '已保留的资料');
    assert.equal(kept.status, undefined);
  }
});

test('deliveryOpenUrl returns the catalog URL without call context', () => {
  const url = deliveryOpenUrl({
    call_id: 'peer_open',
    agent: { open_url: 'https://invstbot.com/42' },
  });
  assert.equal(url, 'https://invstbot.com/42');
  assert.equal(deliveryOpenUrl({ agent: {} }), '');
});

test('peer_bot tips show 已发消息给 and 投递未完成 without expert query params', () => {
  const delivery = {
    direction: 'to',
    selected: true,
    status: 'in_progress',
    call_id: 'exp_peer',
    agent: PEER_AGENT,
  };
  const items = threadItems([
    {
      status: 'running',
      user_message: '帮我写一份茅台深度研报',
      answer: '',
      delivery,
    },
  ]);
  assert.deepEqual(items.map((item) => item.role), ['user', 'delivery', 'status']);
  assert.equal(items[1].delivery.call_id, 'exp_peer');
  assert.equal(items[1].delivery.selected, true);
  assert.equal(deliveryVerb(items[1].delivery.direction, items[1].delivery.status), '已发消息给');
  const opened = deliveryOpenUrl(items[1].delivery);
  assert.equal(opened, 'https://invstbot.com/42');
  assert.equal(new URL(opened).searchParams.get('expert_call_id'), null);

  const failed = {
    direction: 'to',
    selected: false,
    status: 'failed',
    call_id: 'exp_peer_fail',
    agent: PEER_AGENT,
  };
  const failedItems = threadItems([
    {
      status: 'failed',
      user_message: '帮我写一份茅台深度研报',
      answer: '',
      error: '专家内部错误',
      delivery: failed,
    },
  ]);
  assert.deepEqual(failedItems.map((item) => item.role), ['user', 'delivery', 'bot']);
  assert.equal(failedItems[1].delivery.status, 'failed');
  assert.equal(deliveryVerb(failedItems[1].delivery.direction, failedItems[1].delivery.status), '投递未完成');
  assert.equal(failedItems.at(-1).text, '这次暂时无法回复，请稍后再试。');
  assert.equal(failedItems.some((item) => item.text === '专家内部错误'), false);
  assert.equal(deliveryOpenUrl(failedItems[1].delivery), 'https://invstbot.com/42');
  assert.equal(new URL(deliveryOpenUrl(failedItems[1].delivery)).searchParams.get('expert_call_id'), null);
});

function peerFace(id, name) {
  return {
    id,
    kind: 'peer_bot',
    name,
    icon: '',
    open_url: `https://invstbot.com/${id}`,
    bot: { id, name, icon: null },
  };
}

test('one bot pair keeps a single tip that follows the latest hop', () => {
  const quote = peerFace(42, '行情助手');
  const research = peerFace(7, '研究助手');
  const rounds = [
    {
      origin: 'message',
      status: 'succeeded',
      user_message: '@行情助手 查下恒生电子',
      answer: '已经发给行情助手。',
      deliveries: [{ direction: 'to', status: 'sent', call_id: 'peer1', agent: quote }],
    },
    {
      origin: 'peer_reply',
      status: 'succeeded',
      user_message: '恒生电子收盘 19.74',
      answer: '恒生电子收盘 19.74',
      deliveries: [{ direction: 'from', status: 'received', call_id: 'peer1', agent: quote }],
    },
    {
      origin: 'message',
      status: 'succeeded',
      user_message: '@行情助手 再看一眼',
      answer: '再问一次。',
      deliveries: [{
        direction: 'to',
        status: 'in_progress',
        selected: true,
        call_id: 'peer2',
        agent: quote,
      }],
    },
    {
      origin: 'peer_reply',
      status: 'succeeded',
      user_message: '还是 19.74',
      answer: '还是 19.74',
      deliveries: [{ direction: 'from', status: 'received', call_id: 'peer2', agent: quote }],
    },
    {
      origin: 'message',
      status: 'succeeded',
      user_message: '@研究助手 写段点评',
      answer: '已经发给研究助手。',
      deliveries: [{ direction: 'to', status: 'sent', call_id: 'peer3', agent: research }],
    },
  ];

  const sending = threadItems(rounds.slice(0, 1));
  assert.equal(sending.filter((item) => item.role === 'delivery').length, 1);
  assert.equal(
    deliveryVerb(sending[1].delivery.direction, sending[1].delivery.status),
    '已发消息给',
  );
  assert.equal(sending[1].delivery.call_id, 'peer1');

  const replied = threadItems(rounds.slice(0, 2));
  const repliedTips = replied.filter((item) => item.role === 'delivery');
  assert.equal(repliedTips.length, 1);
  assert.equal(repliedTips[0].delivery.direction, 'from');
  assert.equal(repliedTips[0].delivery.call_id, 'peer1');
  assert.equal(deliveryVerb(repliedTips[0].delivery.direction, repliedTips[0].delivery.status), '消息来自');
  assert.equal(replied.some((item) => item.role === 'user' && item.text.includes('@行情助手')), true);
  assert.equal(replied.some((item) => item.role === 'bot' && item.text === '已经发给行情助手。'), true);
  assert.equal(replied.some((item) => item.role === 'bot' && item.text === '恒生电子收盘 19.74'), true);
  assert.equal(replied.some((item) => item.role === 'user' && item.text === '恒生电子收盘 19.74'), false);

  const again = threadItems(rounds.slice(0, 3));
  const againTips = again.filter((item) => item.role === 'delivery');
  assert.equal(againTips.length, 1);
  assert.equal(againTips[0].delivery.call_id, 'peer2');
  assert.equal(againTips[0].delivery.status, 'in_progress');
  assert.equal(deliveryVerb(againTips[0].delivery.direction, againTips[0].delivery.status), '已发消息给');

  const done = threadItems(rounds);
  const tips = done.filter((item) => item.role === 'delivery');
  assert.equal(tips.length, 2);
  assert.equal(tips[0].delivery.agent.name, '行情助手');
  assert.equal(tips[0].delivery.direction, 'from');
  assert.equal(tips[0].delivery.call_id, 'peer2');
  assert.equal(deliveryVerb(tips[0].delivery.direction, tips[0].delivery.status), '消息来自');
  assert.equal(tips[1].delivery.agent.name, '研究助手');
  assert.equal(deliveryVerb(tips[1].delivery.direction, tips[1].delivery.status), '已发消息给');
  assert.equal(tips[1].delivery.call_id, 'peer3');
  const quoteAt = done.findIndex((item) => item.role === 'delivery' && item.delivery.call_id === 'peer2');
  assert.equal(done[quoteAt + 1].text, '还是 19.74');
  assert.equal(done.filter((item) => item.role === 'user').map((item) => item.text).length, 3);

  const failedLater = threadItems([
    rounds[0],
    rounds[1],
    {
      origin: 'message',
      status: 'failed',
      user_message: '@行情助手 再问一次',
      answer: '',
      error: '发送失败',
      deliveries: [{ direction: 'to', status: 'failed', call_id: 'peer-bad', agent: quote }],
    },
  ]);
  const failedTips = failedLater.filter((item) => item.role === 'delivery');
  assert.equal(failedTips.length, 1);
  assert.equal(failedTips[0].delivery.call_id, 'peer-bad');
  assert.equal(deliveryVerb(failedTips[0].delivery.direction, failedTips[0].delivery.status), '投递未完成');
  assert.equal(failedLater.at(-1).text, '这次暂时无法回复，请稍后再试。');
  assert.equal(failedLater.some((item) => item.text === '恒生电子收盘 19.74'), true);

  const inbound = threadItems([
    {
      origin: 'peer',
      status: 'succeeded',
      user_message: '来自「牛马」的消息：\n第一问',
      answer: '第一答',
      peer: { role: 'inbound', call_id: 'in-a', agent: peerFace(3, '牛马') },
    },
    {
      origin: 'peer',
      status: 'succeeded',
      user_message: '来自「牛马」的消息：\n第二问',
      answer: '第二答',
      peer: { role: 'inbound', call_id: 'in-b', agent: peerFace(3, '牛马') },
    },
  ]);
  assert.deepEqual(inbound.map((item) => item.role), ['bot', 'delivery', 'bot']);
  assert.equal(inbound[1].delivery.call_id, 'in-b');
  assert.equal(deliveryVerb(inbound[1].delivery.direction, inbound[1].delivery.status), '消息来自');
  assert.equal(inbound[1].delivery.agent.open_url, 'https://invstbot.com/3');
  assert.deepEqual(
    inbound.filter((item) => item.role === 'bot').map((item) => item.text),
    ['第一答', '第二答'],
  );
  assert.equal(inbound.some((item) => item.role === 'user'), false);
  assert.equal(JSON.stringify(inbound).includes('第一问'), false);
  assert.equal(JSON.stringify(inbound).includes('来自「'), false);
});

test('expert pills stay one per hop and are not folded across turns', () => {
  const items = threadItems([
    {
      status: 'succeeded',
      user_message: '先看茅台',
      answer: '先交给专家。',
      delivery: {
        direction: 'to',
        status: 'sent',
        call_id: 'exp_a',
        agent: EXPERT_AGENT,
      },
    },
    {
      status: 'succeeded',
      user_message: '再写深一点',
      answer: '写完了。',
      deliveries: [
        {
          direction: 'to',
          status: 'sent',
          call_id: 'exp_b',
          agent: EXPERT_AGENT,
        },
        {
          direction: 'from',
          status: 'received',
          call_id: 'exp_b',
          agent: EXPERT_AGENT,
        },
      ],
    },
  ]);
  const tips = items.filter((item) => item.role === 'delivery');
  assert.equal(tips.length, 3);
  assert.deepEqual(tips.map((item) => item.delivery.direction), ['to', 'to', 'from']);
  assert.deepEqual(tips.map((item) => item.delivery.call_id), ['exp_a', 'exp_b', 'exp_b']);
  assert.equal(deliveryVerb(tips[0].delivery.direction, tips[0].delivery.status), '已发消息给');
  assert.equal(deliveryVerb(tips[2].delivery.direction, tips[2].delivery.status), '消息来自');
});

test('a finished turn is a normal bot bubble', () => {
  const items = threadItems([
    {
      status: 'succeeded',
      user_message: '今天有公告吗',
      answer: '盘前没有新公告。',
      events: [{ kind: 'tool' }],
    },
  ]);
  assert.deepEqual(items, [
    { role: 'user', text: '今天有公告吗' },
    { role: 'bot', text: '盘前没有新公告。', ask: null, proposal: null, reader: null },
  ]);
});

test('ask_user json leaves the bubble and stays on the unanswered turn', () => {
  const answer = [
    '**结论**：先确认方向。',
    '',
    '- 标的：600570',
    '',
    '{"ask_user":{"question":"往哪个方向提醒？","choices":["跌破","涨到 20 元"],"allow_custom":true}}',
  ].join('\n');
  const pending = threadItems([
    { status: 'succeeded', user_message: '到了 20 块提醒我', answer },
  ]);
  assert.equal(pending[1].text.includes('ask_user'), false);
  assert.equal(pending[1].text.includes('**结论**'), true);
  assert.equal(pending[1].askAnswered, false);
  assert.deepEqual(pending[1].ask, {
    question: '往哪个方向提醒？',
    choices: ['跌破', '涨到 20 元'],
  });

  const answered = threadItems([
    { status: 'succeeded', user_message: '到了 20 块提醒我', answer },
    { status: 'running', user_message: '涨到 20 元', answer: '' },
  ]);
  assert.equal(answered[1].askAnswered, true);
  assert.equal(answered[1].askChoice, '涨到 20 元');
  assert.equal(answered[2].role, 'user');
  assert.equal(answered[3].role, 'status');
});

test('applyPendingChoice marks the open ask with the chosen reply', () => {
  const pending = threadItems([
    {
      status: 'succeeded',
      user_message: '到了 20 块提醒我',
      answer: '{"ask_user":{"question":"往哪个方向提醒？","choices":["跌破","涨到 20 元"]}}',
    },
  ]);
  assert.equal(pending[1].askAnswered, false);
  const next = applyPendingChoice(pending, '跌破');
  assert.equal(next[1].askAnswered, true);
  assert.equal(next[1].askChoice, '跌破');
  assert.equal(pending[1].askAnswered, false);
});

test('proposal json leaves the bubble and becomes an approval card', () => {
  const pending = threadItems([
    { status: 'succeeded', user_message: '帮我盯着贵州茅台，跌破1300提醒我', answer: PROPOSAL_ANSWER },
  ]);
  assert.equal(pending[1].text.includes('proposal'), false);
  assert.equal(pending[1].text.includes('```'), false);
  assert.equal(pending[1].text.includes('可以按这个盯盘规则跑'), true);
  assert.equal(pending[1].proposalAnswered, false);
  assert.deepEqual(pending[1].proposal, {
    id: null,
    name: '贵州茅台跌破1300提醒',
    task_type: 'W3_CONDITION',
    schedule_type: 'daily',
    schedule_value: '15:10',
    description: '收盘价跌破 1300 时提醒',
    symbols: ['600519'],
    timezone: 'Asia/Shanghai',
    status: 'pending_approval',
    rejected_reason: '',
  });
  assert.equal(lastOpenProposal(pending), pending[1]);
});

test('structured proposal fields on the run win over the leftover json', () => {
  const split = splitStructured(PROPOSAL_ANSWER, {
    proposal_id: 88,
    proposal_status: 'pending_approval',
    proposal: { ...PROPOSAL, id: 88 },
  });
  assert.equal(split.proposal.id, 88);
  assert.equal(split.text.includes('proposal'), false);
  assert.equal(extractProposal('前文 {"proposal": {broken'), null);
});

test('confirming 确认 marks the open proposal without treating other replies as approval', () => {
  const pending = threadItems([
    { status: 'succeeded', user_message: '帮我盯着贵州茅台，跌破1300提醒我', answer: PROPOSAL_ANSWER },
  ]);
  const next = applyPendingChoice(pending, '确认');
  assert.equal(next[1].proposalAnswered, true);
  assert.equal(next[1].proposalChoice, '确认');

  const later = threadItems([
    { status: 'succeeded', user_message: '帮我盯着贵州茅台，跌破1300提醒我', answer: PROPOSAL_ANSWER },
    { status: 'succeeded', user_message: '再看看持仓', answer: '持仓 0 条。' },
  ]);
  assert.equal(later[1].proposalAnswered, false);
  assert.equal(proposalReply('取消'), 'cancel');
  assert.equal(proposalReply('再看看持仓'), '');
});

test('proposal status hint leaves building copy then surfaces failed reason', () => {
  assert.equal(
    proposalStatusHint({ status: 'building', selected: '确认' }),
    '已确认，任务开始创建',
  );
  assert.equal(
    proposalStatusHint({ status: 'active', selected: '确认' }),
    '任务已创建并启动',
  );
  assert.equal(
    proposalStatusHint({
      status: 'failed',
      selected: '确认',
      rejectedReason: '任务契约质量检查失败：required_dimensions: 必答问题须与目标相关且可验证',
    }),
    '创建失败：任务契约质量检查失败：required_dimensions: 必答问题须与目标相关且可验证。可稍后重试确认，或在自动化列表重新构建',
  );
  assert.equal(proposalStatusHint({ status: 'rejected', selected: '取消' }), '已取消');
  assert.deepEqual(
    buildingProposalIds({
      a: { id: 145, status: 'building' },
      b: { id: 9, status: 'failed' },
      c: { id: 3, status: 'building' },
    }),
    [145, 3],
  );
});

test('proposal create payload is the pending_approval automation body', () => {
  const body = proposalCreatePayload(extractProposal(PROPOSAL_ANSWER));
  assert.equal(body.status, 'pending_approval');
  assert.equal(body.enabled, false);
  assert.equal(body.task_type, 'W3_CONDITION');
  assert.deepEqual(body.symbols, ['600519']);
  assert.equal(body.proposal.name, '贵州茅台跌破1300提醒');
  assert.equal(body.bot_id, undefined);
  assert.equal(proposalCreatePayload(extractProposal(PROPOSAL_ANSWER), '12').bot_id, 12);
});

const REPORT = [
  '# 贵州茅台深度分析',
  '',
  '估值与资金面共振，短线观望为主，等待回调后再看多头接力。',
  '',
  '## 结论',
  '',
  '当前价位已经计入大部分乐观预期。量能没有同步放大，不宜追第一波。',
  '',
  '## 估值',
  '',
  'PE 仍在近三年中枢上沿。若盈利兑现不及预期，估值收缩会先于价格反映。',
  '',
  '## 资金',
  '',
  '北向与主力净流入转为震荡，短线更像是存量博弈，而不是新趋势启动。',
].join('\n');

test('long local markdown stays a plain bubble without 研报 page-card or delivery', () => {
  assert.equal(isLongForm(REPORT), true);
  assert.equal(allowsPageCard({ answer: REPORT }), false);
  assert.equal(allowsPageCard({ execution: 'local', cards: [] }), false);
  const leftover = {
    type: 'reader',
    title: '误标研报',
    excerpt: '本地长答不该进 Reader',
    toc: ['结论'],
    markdown: REPORT,
  };
  const items = threadItems([
    {
      status: 'succeeded',
      user_message: '600519 趋势怎样',
      answer: REPORT,
      execution: 'local',
      cards: [leftover],
    },
  ]);
  assert.equal(items[1].role, 'bot');
  assert.equal(items[1].text, REPORT);
  assert.equal(items[1].reader, null);
  assert.equal(items.some((item) => item.role === 'delivery'), false);
  assert.equal(readerFromMarkdown('短答'), null);
});

test('local library page keeps the lead and does not require embedded markdown', () => {
  const items = threadItems([
    {
      status: 'succeeded',
      execution: 'local',
      user_message: '写成页面',
      answer: '先看结论。估值中性。',
      cards: [{
        type: 'reader',
        kind: 'library',
        title: '会话制借鉴',
        excerpt: '先看结论。估值中性。',
        toc: ['背景与目标', '存储设计'],
        library_item_id: 42,
        markdown: '',
      }],
    },
  ]);
  assert.equal(items[1].role, 'bot');
  assert.equal(items[1].text, '先看结论。估值中性。');
  assert.equal(items[1].reader.kind, 'library');
  assert.equal(items[1].reader.libraryItemId, 42);
  assert.equal(items[1].reader.markdown, '');
  assert.equal(items[1].reader.title, '会话制借鉴');
  assert.deepEqual(items[1].reader.toc, ['背景与目标', '存储设计']);
});

test('library page marker becomes a card and leaves the comment out of the bubble', () => {
  const split = splitStructured(
    '导语第一句。导语第二句。\n\n<!--library_page {"id":7,"title":"页面标题","summary":"导语第一句。导语第二句。","toc":["背景"]}-->',
    { execution: 'local' },
  );
  assert.equal(split.reader.libraryItemId, 7);
  assert.equal(split.reader.title, '页面标题');
  assert.equal(split.reader.kind, 'library');
  assert.equal(split.text.includes('library_page'), false);
  assert.match(split.text, /导语第一句/);
});

test('long expert markdown becomes a reader card and leaves the bubble empty', () => {
  assert.equal(isLongForm('盘前没有新公告。'), false);
  assert.equal(allowsPageCard({ execution: 'expert' }), true);
  assert.equal(allowsPageCard({ execution: 'peer' }), true);
  const pending = threadItems([
    {
      status: 'succeeded',
      user_message: '帮我写一份茅台深度研报',
      answer: REPORT,
      execution: 'expert',
      delivery: {
        direction: 'from',
        selected: false,
        call_id: 'exp_report',
        agent: EXPERT_AGENT,
      },
    },
  ]);
  assert.equal(pending[1].role, 'delivery');
  assert.equal(pending[1].delivery.agent.name, '麦复AI专家');
  assert.equal(pending[2].text, '');
  assert.equal(pending[2].reader.title, '帮我写一份茅台深度研报');
  assert.match(pending[2].reader.markdown, /^# 帮我写一份茅台深度研报/);
  assert.match(pending[2].reader.excerpt, /估值与资金面共振/);
  assert.deepEqual(pending[2].reader.toc.slice(0, 3), ['结论', '估值', '资金']);
  assert.match(pending[2].reader.markdown, /不宜追第一波/);
});

test('framework expert report uses the user question as h1 and adds an in-body toc', () => {
  const framework = [
    '## 模块 A：数据基准与分析边界',
    '',
    '标的身份已核实。',
    '',
    '## 模块 B：核心结论',
    '',
    '结论偏中性。',
  ].join('\n');
  const reader = readerFromMarkdown(framework, '研究稀宇科技 MiniMax');
  assert.equal(reader.title, '研究稀宇科技 MiniMax');
  assert.match(reader.markdown, /^# 研究稀宇科技 MiniMax/);
  assert.match(reader.markdown, /## 目录/);
  assert.match(reader.markdown, /- 模块 A：数据基准与分析边界/);
});

test('in-body toc heading and fallback report title follow the active language', () => {
  const framework = [
    '## 模块 A：数据基准与分析边界',
    '',
    '标的身份已核实。',
    '',
    '## 模块 B：核心结论',
    '',
    '结论偏中性。',
  ].join('\n');
  const seeded = [
    '# 已有标题',
    '',
    '## 目录',
    '',
    '- 模块 A',
    '',
    '## 模块 A',
    '',
    '正文',
    '',
    '## 模块 B',
    '',
    '更多',
  ].join('\n');
  setActiveLanguage(null);
  try {
    const zh = readerFromMarkdown(framework, '研究稀宇科技 MiniMax');
    assert.match(zh.markdown, /## 目录/);
    assert.equal(zh.markdown.includes('## Contents'), false);
    assert.equal(zh.toc.includes('目录'), false);
    setActiveLanguage('en');
    const en = readerFromMarkdown(framework, '研究稀宇科技 MiniMax');
    assert.match(en.markdown, /## Contents/);
    assert.equal(en.markdown.includes('## 目录'), false);
    assert.equal(en.toc.includes('目录'), false);
    assert.equal(en.toc.includes('Contents'), false);
    const untitled = readerFromMarkdown(framework);
    assert.match(untitled.markdown, /^# Analysis/);
    assert.equal(untitled.markdown.includes('分析报告'), false);
    const rewritten = readerFromMarkdown(seeded);
    assert.match(rewritten.markdown, /## Contents/);
    assert.equal(rewritten.markdown.includes('## 目录'), false);
  } finally {
    setActiveLanguage(null);
  }
});

test('expert execution still infers a page-card when delivery is missing', () => {
  const items = threadItems([
    {
      status: 'succeeded',
      user_message: '帮我写一份茅台深度研报',
      answer: REPORT,
      execution: 'expert',
    },
  ]);
  assert.equal(items.some((item) => item.role === 'delivery'), false);
  assert.equal(items[1].text, '');
  assert.equal(items[1].reader.title, '帮我写一份茅台深度研报');
});

test('structured reader cards win over leftover long answer text', () => {
  const split = splitStructured('很长的旧正文'.repeat(40), {
    cards: [{
      type: 'reader',
      title: '页面标题',
      excerpt: '一句话摘要',
      toc: ['定调', '对照关系'],
      markdown: REPORT,
    }],
  });
  assert.equal(split.text, '');
  assert.equal(split.reader.title, '页面标题');
  assert.deepEqual(split.reader.toc, ['定调', '对照关系']);
  assert.equal(readerFromMarkdown('短答'), null);
});

const FOLLOW_QUESTION = '这五条里，合同负债和中期分红方案哪个更可能先掉链子？';

test('prose 你可以追问一句 stays in the bubble and becomes followUp', () => {
  const answer = [
    '三季报证明的是止跌，证明不了重新增长。',
    '',
    '数据截至2026-10-26收盘，仅为公开数据研究分析，不构成买卖建议。',
    '',
    `你可以追问一句：${FOLLOW_QUESTION}`,
  ].join('\n');
  const items = threadItems([
    { status: 'succeeded', user_message: '三季报呢', answer },
  ]);
  assert.equal(items[1].followUp, FOLLOW_QUESTION);
  assert.match(items[1].text, /你可以追问一句/);
  assert.match(items[1].text, /止跌/);
  assert.equal(activeFollowUp(items), FOLLOW_QUESTION);

  const replied = threadItems([
    { status: 'succeeded', user_message: '三季报呢', answer },
    { status: 'succeeded', user_message: '我自己问别的', answer: '好。' },
  ]);
  assert.equal(activeFollowUp(replied), '');
});

test('structured follow_up wins over prose and json leaves the bubble', () => {
  const answer = [
    '先看合同负债。',
    '',
    `你可以追问一句：${FOLLOW_QUESTION}`,
    '',
    `{"follow_up":"${FOLLOW_QUESTION}"}`,
  ].join('\n');
  const split = splitFollowUp(answer);
  assert.equal(split.followUp, FOLLOW_QUESTION);
  assert.equal(split.text.includes('follow_up'), false);
  assert.match(split.text, /你可以追问一句/);

  const fromCard = splitStructured('正文里没有追问。', {
    cards: [{ type: 'follow_up', text: '卡片里的下一问？' }],
  });
  assert.equal(fromCard.followUp, '卡片里的下一问？');
  assert.equal(fromCard.text, '正文里没有追问。');

  const fromRun = followUpFromRun({ follow_up: { text: '字段里的下一问？' } });
  assert.equal(fromRun, '字段里的下一问？');
  assert.equal(followUpFromRun({ suggested_follow_up: '建议字段的下一问？' }), '建议字段的下一问？');
  assert.equal(
    splitFollowUp('{"suggested_follow_up":{"prompt":"用建议字段追问？"}}').followUp,
    '用建议字段追问？',
  );
  const overridden = splitStructured(`你可以追问一句：${FOLLOW_QUESTION}`, {
    follow_up: '接口字段优先？',
  });
  assert.equal(overridden.followUp, '接口字段优先？');
  assert.match(overridden.text, /你可以追问一句/);

  const fenced = splitFollowUp([
    '看完这五条。',
    '```json',
    '{"follow_up":{"text":"分红会先掉链子吗？"}}',
    '```',
  ].join('\n'));
  assert.equal(fenced.followUp, '分红会先掉链子吗？');
  assert.equal(fenced.text.includes('```'), false);
  assert.equal(fenced.text.includes('follow_up'), false);

  const ignored = splitFollowUp('正文中间你可以追问一句：这句后面还有内容。\n\n所以不是追问。');
  assert.equal(ignored.followUp, '');
  assert.equal(splitFollowUp('普通回答，没有追问。').followUp, '');
});

test('splitAskUser still drops leftover fences around the json', () => {
  const split = splitAskUser([
    '先确认方向。',
    '```json',
    '{"ask_user":{"question":"往哪个方向提醒？","choices":["跌破"]}}',
    '```',
  ].join('\n'));
  assert.equal(split.text.includes('```'), false);
  assert.equal(split.ask.question, '往哪个方向提醒？');
});

test('a schedule wake shows only the bot reply', () => {
  const items = threadItems([
    {
      status: 'succeeded',
      origin: 'schedule',
      user_message: '提醒用户喝水，一句话即可。',
      answer: '到点啦，起来喝口水吧。',
    },
  ]);
  assert.deepEqual(items.map((item) => item.role), ['bot']);
  assert.equal(items[0].text, '到点啦，起来喝口水吧。');
  assert.equal(JSON.stringify(items).includes('提醒用户喝水'), false);
});

test('a manual wake hides the prompt while the bot is still thinking', () => {
  const items = threadItems([
    {
      status: 'running',
      origin: 'wake',
      user_message: '提醒用户喝水，一句话即可。',
      answer: '',
    },
  ]);
  assert.deepEqual(items.map((item) => item.role), ['status']);
  assert.equal(items[0].text, '正在思考');
});

test('a blank user message does not leave an empty user bubble', () => {
  const items = itemsForRun({
    status: 'succeeded',
    user_message: '   ',
    answer: '到点啦。',
  });
  assert.equal(items.some((item) => item.role === 'user'), false);
  assert.equal(items.find((item) => item.role === 'bot').text, '到点啦。');
});

test('a schedule wake does not revive an older follow-up or answer a proposal', () => {
  const older = [
    '先这样。',
    '',
    `你可以追问一句：${FOLLOW_QUESTION}`,
  ].join('\n');
  const items = threadItems([
    { status: 'succeeded', user_message: '三季报呢', answer: older },
    {
      status: 'succeeded',
      user_message: '帮我盯着贵州茅台，跌破1300提醒我',
      answer: PROPOSAL_ANSWER,
    },
    {
      status: 'succeeded',
      origin: 'schedule',
      user_message: '提醒用户喝水，一句话即可。',
      answer: '到点啦，起来喝口水吧。',
    },
  ]);
  assert.equal(items.filter((item) => item.role === 'user').length, 2);
  assert.equal(items.at(-1).role, 'bot');
  assert.equal(items.at(-1).text, '到点啦，起来喝口水吧。');
  assert.equal(activeFollowUp(items), '');
  const proposal = items.find((item) => item.proposal);
  assert.equal(proposal.proposalAnswered, false);
});

test('a wake reply can still offer its own follow-up', () => {
  const items = threadItems([
    {
      status: 'succeeded',
      user_message: '你好',
      answer: `先这样。\n\n你可以追问一句：${FOLLOW_QUESTION}`,
    },
    {
      status: 'succeeded',
      origin: 'wake',
      user_message: '提醒喝水',
      answer: '喝水。\n\n你可以追问一句：还要再提醒一次吗？',
    },
  ]);
  assert.equal(items.filter((item) => item.role === 'user').length, 1);
  assert.equal(activeFollowUp(items), '还要再提醒一次吗？');
});

test('user bubbles keep image ids and leave non-image names out of the text', () => {
  const id = 'a'.repeat(32);
  const fileId = 'b'.repeat(32);
  const [user] = itemsForRun({
    status: 'succeeded',
    user_message: `看看这张图\n\n[图片附件：/uploads/${id}.png]\n[文件附件：/uploads/${fileId}.md 名称:笔记.md]`,
    answer: '看到了。',
  });
  assert.equal(user.role, 'user');
  assert.equal(user.text, '看看这张图');
  assert.equal(user.images[0].id, id);
  assert.equal(user.files[0].name, '笔记.md');
  assert.equal(user.text.includes('[图片附件'), false);
  assert.equal(user.text.includes('笔记.md'), false);
});

test('task approval cards come from the run and the same id is not stacked', () => {
  const card = {
    type: 'task_approval',
    approval_id: 6,
    kind: 'price_alert',
    status: 'pending',
    title: '到价提醒',
    summary: '伦敦金现价高于 4100 美元/盎司',
    message: '伦敦金现价高于 4100 美元/盎司',
  };
  const echoed = [
    '两条都待确认。',
    '',
    '```json',
    JSON.stringify({
      approval_required: true,
      code: 'approval_required',
      approval_id: 5,
      type: 'task_approval',
      kind: 'price_alert',
      status: 'pending',
      title: '到价提醒',
      summary: '低于 3985',
      message: '低于 3985',
    }),
    '```',
  ].join('\n');
  const items = threadItems([
    {
      id: 1,
      status: 'succeeded',
      user_message: '帮我设到价提醒',
      answer: echoed,
      task_approvals: [
        card,
        { ...card, approval_id: 5, summary: '低于 3985', message: '低于 3985' },
      ],
    },
    {
      id: 2,
      status: 'succeeded',
      user_message: '我没看到确认卡片呢?',
      answer: '编号还是 5 和 6。',
      task_approvals: [card],
    },
  ]);
  const bubbles = items.filter((item) => item.role === 'bot');
  assert.equal(bubbles[0].text.includes('approval_required'), false);
  assert.equal(bubbles[0].text.includes('两条都待确认'), true);
  assert.deepEqual(bubbles[0].taskApprovals.map((item) => item.approval_id), [5]);
  assert.deepEqual(bubbles[1].taskApprovals.map((item) => item.approval_id), [6]);
  assert.equal(openConfirmTarget(items).card.approval_id, 6);
  const answered = withTaskApprovalState(items, { 6: { status: 'consumed', choice: '确认' } });
  assert.equal(taskApprovalHint(answered.at(-1).taskApprovals[0]), '已确认，任务已创建');
  assert.equal(openConfirmTarget(answered).card.approval_id, 5);
});

test('a stored price alert card uses the same human sentence', () => {
  const legacy = '请确认后才会创建任务。确认前不会写入。将建成到价工作流，不是定时提示词：600988.SH（600988.SH）现价低于 27.7 元。每 300 秒检查，冷却 14400 秒。未命中不写提醒。命中后直接发提醒到当前 bot（mybot），不调用模型。只在交易时段检查。';
  const human = '600988 现价跌破 27.7 元时提醒你，只在交易时段、约每 5 分钟看一次，触发后 4 小时内不再响。';
  assert.equal(humanPriceAlertSummary(legacy, 'price_alert'), human);
  assert.equal(humanPriceAlertSummary(human, 'price_alert'), human);
  assert.equal(humanPriceAlertSummary(legacy, 'schedule'), legacy);
  const card = normalizeTaskApproval({
    approval_id: 9,
    type: 'task_approval',
    kind: 'price_alert',
    status: 'consumed',
    created: true,
    summary: legacy,
  });
  assert.equal(card.summary, human);
  assert.equal(card.message, human);
  assert.equal(card.summary.includes('确认'), false);
  assert.equal(card.summary.includes('当前 bot'), false);
  assert.equal(taskApprovalOpen(card), false);
});
test('a created or consumed price alert no longer offers confirm', () => {
  assert.equal(taskApprovalOpen({ status: 'pending' }), true);
  assert.equal(taskApprovalOpen({ status: 'pending', created: true }), false);
  assert.equal(taskApprovalOpen({ status: 'consumed' }), false);
  const consumed = normalizeTaskApproval({
    approval_id: 3,
    approval_required: true,
    status: 'consumed',
    created: true,
    message: '600988 现价跌破 27.7 元时提醒你',
  });
  assert.equal(consumed.created, true);
  assert.equal(taskApprovalOpen(consumed), false);
  assert.equal(taskApprovalOpen(normalizeTaskApproval({ approval_id: 4, type: 'task_approval', status: 'pending' })), true);
});
test('a running run still shows its pending task card', () => {
  const [bot, status] = itemsForRun({
    status: 'running',
    user_message: '帮我设到价提醒',
    answer: '',
    task_approvals: [{
      type: 'task_approval',
      approval_id: 8,
      kind: 'schedule',
      status: 'pending',
      summary: '每天 09:00',
    }],
  }).filter((item) => item.role !== 'user');
  assert.equal(bot.taskApprovals[0].title, '定时任务');
  assert.equal(status.role, 'status');
});

test('micro app cards from a run become a bot item even without answer text', async () => {
  const { itemsForRun, microAppCardsFromRun } = await import('./thread.js');
  const appId = 'a'.repeat(32);
  const run = {
    id: 9, status: 'succeeded', answer: '', user_message: '做个定投计算器',
    micro_apps: [
      { type: 'micro_app', card_id: 'c1', intent: 'show', app_id: appId,
        app: { app_id: appId, title: '价格观察', summary: 's', phase: 'published', latest_version: 2, published_version: 2,
               share_path: '/micro-share/tok_en-1', latest_run: { id: 'r', status: 'saved', lifecycle: { phase: 'draft_saved' } } } },
      { type: 'micro_app', card_id: 'c2', intent: 'create', app_id: null, prompt: '定投计算器' },
      { type: 'micro_app', card_id: 'c3', intent: 'show', app_id: 'b'.repeat(32), app: null, state: 'deleted' },
      { type: 'micro_app', card_id: 'c4', intent: 'publish', app_id: appId },
      { type: 'micro_app', card_id: 'c5', intent: 'show', app_id: appId, app: { app_id: appId, title: 'x', share_path: 'https://evil.example/x' } },
      { type: 'other', card_id: 'c6', intent: 'show' },
    ],
  };
  const cards = microAppCardsFromRun(run);
  assert.deepEqual(cards.map((card) => card.cardId), ['c1', 'c2', 'c3', 'c5']);
  assert.equal(cards[0].app.share_path, '/micro-share/tok_en-1');
  assert.equal(cards[1].app, null);
  assert.equal(cards[1].prompt, '定投计算器');
  assert.equal(cards[2].deleted, true);
  assert.equal(cards[3].app.share_path, '');
  const bot = itemsForRun(run).find((item) => item.role === 'bot');
  assert.equal(bot.microApps.length, 4);
  assert.equal(microAppCardsFromRun({}).length, 0);
});

test('micro app detail polling maps to the chat card view and only shares published apps', async () => {
  const { microAppViewFromDetail, MICRO_ACTIVE_PHASES } = await import('./thread.js');
  const id = 'a'.repeat(32);
  const detail = { app_id: id, title: '定投', summary: 's', phase: 'published', latest_version: 2, published_version: 1,
    share: { share_path: '/micro-share/tok_1' }, prompt: 'private', latest_run: { id: 'r', status: 'saved' } };
  const view = microAppViewFromDetail(detail);
  assert.equal(view.share_path, '/micro-share/tok_1');
  assert.equal(view.published_version, 1);
  assert.equal('prompt' in view, false);
  assert.equal(microAppViewFromDetail({ ...detail, published_version: 0 }).share_path, '');
  assert.equal(microAppViewFromDetail({ ...detail, share: { share_path: 'https://evil.example/x' } }).share_path, '');
  assert.equal(microAppViewFromDetail(null), null);
  assert.equal(microAppViewFromDetail({ app_id: 'bad' }), null);
  assert.ok(MICRO_ACTIVE_PHASES.has('generating') && MICRO_ACTIVE_PHASES.has('validating'));
  assert.ok(!MICRO_ACTIVE_PHASES.has('candidate'));
});

test('model fallback notice from progress notes sits right after the user turn', () => {
  const notice = '本轮包含图片，自带模型「Text」未开启识图，已改用平台模型回答。';
  const items = threadItems([
    {
      status: 'succeeded',
      user_message: '看看这张图',
      answer: '图里是一张K线。',
      progress_notes: [{ phase: 'notice', kind: 'model_fallback', text: notice }],
    },
  ]);
  assert.deepEqual(items.map((item) => item.role), ['user', 'notice', 'bot']);
  assert.equal(items[1].text, notice);
});
