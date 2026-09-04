import { describe, it } from 'node:test';
import assert from 'assert/strict';
import {
  classifyEvents,
  extractChildCompleteCards,
  formatCollapsedHead,
  formatTraceLine,
  humanToolName,
  looksLikeJson,
  minifyTracePayload,
  publicTraceLabel,
  sanitizePublicTraceText,
  splitTracePayload,
} from '../traceEvents.js';

const ANN_JSON = '{"source":"/api/v1/aspd/announcements","records":[{"title":"恒生电子股份有限公司关于向特定对象发行股票的公告"}]}';

describe('splitTracePayload', () => {
  it('splits heading + JSON so # is not the title', () => {
    const out = splitTracePayload(`# 检索资讯\n${ANN_JSON}`);
    assert.equal(out.title, '检索资讯');
    assert.ok(out.payload.startsWith('{'));
  });

  it('treats compact JSON as payload only', () => {
    const out = splitTracePayload(ANN_JSON);
    assert.equal(out.title, '');
    assert.equal(out.payload, ANN_JSON);
  });

  it('keeps human op text as title', () => {
    const out = splitTracePayload('查询行情 510300.SH');
    assert.equal(out.title, '查询行情 510300.SH');
    assert.equal(out.payload, '');
  });
});

describe('humanToolName / headlines', () => {
  it('maps announcements instead of dumping JSON', () => {
    assert.equal(humanToolName('announcements', ANN_JSON), '检索资讯');
    assert.equal(humanToolName('web_search', '{"q":"恒生电子"}'), '检索资讯');
  });

  it('does not use # or JSON as the display name', () => {
    assert.notEqual(humanToolName('', `#\n${ANN_JSON}`), '#');
    assert.ok(!looksLikeJson(humanToolName('', ANN_JSON)));
  });

  it('keeps collapsed / full op lines free of raw JSON', () => {
    const ev = { kind: 'tool', label: 'announcements', icon: '📢', text: ANN_JSON };
    const line = formatTraceLine(ev);
    const head = formatCollapsedHead(ev);
    assert.match(line, /^操作 · 📢 检索资讯$/);
    assert.match(head, /^操作 · 📢 检索资讯$/);
    assert.ok(!line.includes('source'));
    assert.ok(!head.includes('恒生电子'));
  });
});

describe('minifyTracePayload', () => {
  it('collapses pretty JSON to one line', () => {
    const pretty = '{\n  "source": "/api/v1/aspd/announcements"\n}';
    assert.equal(minifyTracePayload(pretty), '{"source":"/api/v1/aspd/announcements"}');
  });
});

describe('orchestrated public labels and child result cards', () => {
  const card = {
    kind: 'child_complete',
    card_type: 'research_child_result',
    child_label: 'child_02 规模变化',
    objective_summary: '读取 workspace/child_02 后核验份额',
    key_findings: [
      '159915 规模为 88 亿元',
      'evidence_path=/tmp/derived/result.json',
      '统计截至 2026-09-03',
    ],
    confidence: 'medium',
    status: 'partial',
    duration_ms: 1500,
    tool_calls: ['fund_basic', 'fund_nav'],
    token_usage: { input_tokens: 100, output_tokens: 20 },
    evidence_note: '[证据已落盘] path=/tmp/workspace/child_02/evidence.json\n已核验',
    data_status: {
      state: 'partial',
      message: 'workspace/child_02 缺少完整序列',
      reason_codes: ['missing_nav'],
    },
    text: '分项完成',
  };

  it('maps phases and strips internal identifiers from public labels', () => {
    assert.equal(publicTraceLabel('planning'), '规划');
    assert.equal(publicTraceLabel('child_02 moneyflow'), 'moneyflow');
    assert.equal(sanitizePublicTraceText('child_02 workspace/child_02/result.json 完成'), '完成');
  });

  it('normalizes the card while preserving readable partial content', () => {
    const cards = extractChildCompleteCards([card]);
    assert.equal(cards.length, 1);
    assert.equal(cards[0].child_label, '规模变化');
    assert.equal(cards[0].status, 'partial');
    assert.equal(cards[0].confidence, 'medium');
    assert.equal(cards[0].duration_ms, 1500);
    assert.equal(cards[0].tool_calls.length, 2);
    assert.equal(cards[0].token_usage.input_tokens, 100);
    const publicBlob = JSON.stringify(cards[0]).toLowerCase();
    assert.ok(!publicBlob.includes('child_02'));
    assert.ok(!publicBlob.includes('workspace'));
    assert.ok(!publicBlob.includes('evidence_path'));
    assert.ok(cards[0].key_findings.some((item) => item.includes('88 亿元')));
    assert.equal(cards[0].data_status.state, 'partial');
    assert.ok(!cards[0].data_status.message.includes('workspace'));
    assert.ok(!cards[0].data_status.message.includes('child_02'));
  });

  it('excludes cards from ordinary reasoning/operation counts', () => {
    const classified = classifyEvents([
      { kind: 'thinking', text: '正在核验数据口径' },
      card,
      { kind: 'tool', label: 'moneyflow', text: '查询完成' },
    ]);
    assert.equal(classified.reasoning.length, 1);
    assert.equal(classified.operations.length, 1);
    assert.equal(classified.items.length, 2);
  });
});
