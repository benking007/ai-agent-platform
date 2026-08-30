import { describe, it } from 'node:test';
import assert from 'assert/strict';
import {
  formatCollapsedHead,
  formatTraceLine,
  humanToolName,
  looksLikeJson,
  minifyTracePayload,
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
