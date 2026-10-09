import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';
import { screenBadcasesApi } from '../api/client.js';
import { dictionaries } from './i18n.js';
import {
  FAIL_CODES,
  FAIL_CODE_LABELS,
  TOOL_SUGGESTIONS,
  buildBadcaseListQuery,
  failCodeLabel,
  normalizeBadcases,
  rawQueryPreview,
  stageLabel,
} from './badcaseAdmin.js';

describe('badcase admin helpers', () => {
  it('maps fail_code to Chinese labels and keeps the dropdown list complete', () => {
    assert.deepEqual(FAIL_CODES, [
      'intent_unknown',
      'field_unsupported',
      'value_out_of_range',
      'composite_untranslatable',
      'upstream_reject',
      'empty_result',
      'policy_blocked',
      'tool_exception',
      'upstream_unreachable',
      'upstream_timeout',
      'upstream_http_error',
    ]);
    assert.equal(failCodeLabel('intent_unknown'), '意图不明');
    assert.equal(failCodeLabel('field_unsupported'), '字段不支持');
    assert.equal(failCodeLabel('value_out_of_range'), '取值超范围');
    assert.equal(failCodeLabel('composite_untranslatable'), '组合无法转译');
    assert.equal(failCodeLabel('upstream_reject'), '上游拒绝');
    assert.equal(failCodeLabel('empty_result'), '空结果');
    assert.equal(failCodeLabel('policy_blocked'), '策略拦截');
    assert.equal(failCodeLabel('tool_exception'), '工具异常');
    assert.equal(failCodeLabel('upstream_unreachable'), '上游不可达');
    assert.equal(failCodeLabel('upstream_timeout'), '上游超时');
    assert.equal(failCodeLabel('upstream_http_error'), '上游 HTTP 错误');
    assert.equal(failCodeLabel('unknown_code'), 'unknown_code');
    assert.equal(failCodeLabel(''), '—');
    FAIL_CODES.forEach((code) => assert.equal(typeof FAIL_CODE_LABELS[code], 'string'));
  });

  it('maps extended stages and keeps tool suggestions available', () => {
    assert.equal(stageLabel('tool_call'), '工具调用');
    assert.equal(stageLabel('upstream_io'), '上游 I/O');
    assert.equal(stageLabel('translate'), 'translate');
    assert.equal(stageLabel(''), '—');
    assert.ok(TOOL_SUGGESTIONS.includes('stock_screen'));
    assert.ok(TOOL_SUGGESTIONS.length >= 1);
  });

  it('builds list query params without empty filters', () => {
    assert.equal(buildBadcaseListQuery({}), '');
    assert.equal(
      buildBadcaseListQuery({
        reviewed: false,
        fail_code: 'empty_result',
        from: '2026-09-01',
        to: '2026-09-09',
        limit: 20,
        offset: 40,
      }),
      'reviewed=false&fail_code=empty_result&from=2026-09-01&to=2026-09-09&limit=20&offset=40',
    );
    assert.equal(buildBadcaseListQuery({ reviewed: 'true', limit: 20, offset: 0 }), 'reviewed=true&limit=20&offset=0');
    assert.equal(buildBadcaseListQuery({ tool: 'stock_screen' }), 'tool=stock_screen');
  });

  it('normalizes list payload and Unicode-safe query preview', () => {
    const parsed = normalizeBadcases({
      items: [{
        id: 7,
        created_at: '2026-09-09T12:00:00+08:00',
        user_id: 3,
        surface: 'chat',
        tool: 'stock_screen',
        raw_query: '找出市值小于50亿且连续涨停的股票',
        stage: 'tool_call',
        fail_code: 'tool_exception',
        reason: '工具调用失败',
        reviewed: 0,
        review_note: '',
      }],
      total: 12,
    });
    assert.equal(parsed.total, 12);
    assert.equal(parsed.items[0].reviewed, false);
    assert.equal(parsed.items[0].fail_code, 'tool_exception');
    assert.equal(parsed.items[0].tool, 'stock_screen');
    assert.equal(parsed.items[0].stage, 'tool_call');
    const noTool = normalizeBadcases({
      items: [{ id: 8, created_at: '2026-09-09T12:00:00+08:00', tool: null }],
      total: 1,
    });
    assert.equal(noTool.items[0].tool, null);
    assert.throws(
      () => normalizeBadcases({}, (key) => `translated:${key}`),
      /translated:admin\.badcasesResponseInvalid/,
    );
    assert.deepEqual(rawQueryPreview('短原话', 4), { text: '短原话', truncated: false });
    assert.deepEqual(rawQueryPreview('甲乙丙丁戊', 4), { text: '甲乙丙丁…', truncated: true });
  });
});

describe('badcase admin API and page wiring', () => {
  it('builds filtered list and encoded review requests with bearer auth', async () => {
    const originalFetch = globalThis.fetch;
    const originalStorage = globalThis.localStorage;
    const requests = [];
    globalThis.localStorage = { getItem: (key) => (key === 'myfund_token' ? 'admin-token' : null) };
    globalThis.fetch = async (url, options) => {
      requests.push({ url: String(url), options });
      return new Response('{"items":[],"total":0}', {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    };
    try {
      await screenBadcasesApi.list({
        reviewed: false,
        fail_code: 'policy_blocked',
        tool: 'stock_screen',
        from: '2026-09-01',
        to: '2026-09-09',
        limit: 20,
        offset: 20,
      });
      await screenBadcasesApi.review('id/12', '已补字段');
    } finally {
      globalThis.fetch = originalFetch;
      globalThis.localStorage = originalStorage;
    }
    assert.equal(
      requests[0].url,
      '/api/admin/screen-badcases?reviewed=false&fail_code=policy_blocked&tool=stock_screen&from=2026-09-01&to=2026-09-09&limit=20&offset=20',
    );
    assert.equal(requests[0].options.headers.Authorization, 'Bearer admin-token');
    assert.equal(requests[1].url, '/api/admin/screen-badcases/id%2F12/review');
    assert.equal(requests[1].options.method, 'POST');
    assert.equal(requests[1].options.body, JSON.stringify({ review_note: '已补字段' }));
  });

  it('registers the route, admin menu, table columns, filters, and review action', () => {
    const page = readFileSync(new URL('../pages/BadcaseAdmin.jsx', import.meta.url), 'utf8');
    const app = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
    const sidebar = readFileSync(new URL('../components/Sidebar.jsx', import.meta.url), 'utf8');

    assert.match(app, /lazy\(\(\) => import\('\.\/pages\/BadcaseAdmin\.jsx'\)\)/);
    assert.match(app, /path="\/admin\/badcases"/);
    assert.match(sidebar, /to: '\/admin\/badcases', labelKey: 'nav\.badcases'/);
    assert.match(page, /screenBadcasesApi\.list\(/);
    assert.match(page, /screenBadcasesApi\.review\(/);
    assert.match(page, /data-testid="badcases-admin-table"/);
    for (const key of [
      'admin.badcasesTime',
      'admin.badcasesSurface',
      'admin.badcasesStage',
      'admin.badcasesTool',
      'admin.badcasesFailCode',
      'admin.badcasesQuery',
      'admin.badcasesReason',
      'admin.badcasesReviewed',
      'admin.badcasesMarkReview',
    ]) assert.match(page, new RegExp(key.replace('.', '\\.')));
    assert.match(page, /admin\.badcasesReviewedAll/);
    assert.match(page, /admin\.badcasesToolPlaceholder/);
    assert.match(page, /admin\.badcasesFrom/);
    assert.match(page, /admin\.badcasesTo/);
    assert.match(page, /admin\.badcasesPrev/);
    assert.match(page, /admin\.badcasesNext/);
    assert.match(page, /rawQueryPreview/);
    assert.match(page, /FAIL_CODES\.map/);
    assert.match(page, /TOOL_SUGGESTIONS\.map/);
    assert.match(page, /list="badcase-tool-options"/);
    assert.match(page, /item\.tool/);
    assert.match(page, /stageLabel\(/);
  });

  it('keeps screening-review copy paired in Chinese and English', () => {
    const keys = Object.keys(dictionaries.zh).filter((key) => (
      key === 'nav.badcases' || key.startsWith('admin.badcases')
    ));
    assert.ok(keys.length >= 20);
    keys.forEach((key) => assert.equal(typeof dictionaries.en[key], 'string', key));
  });
});
