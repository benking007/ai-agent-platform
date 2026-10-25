import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';
import { dictionaries } from './i18n.js';
import {
  ROUTE_ADMIN_TABS,
  applyCriteriaPatches,
  banksFromResponse,
  exampleQuery,
  examplesFromResponse,
  keywordQuery,
  routeCriteriaRows,
  rowsFromResponse,
  triggerQuery,
} from './routeAdmin.js';

describe('route admin helpers', () => {
  it('normalizes keyword rows and query strings', () => {
    const rows = rowsFromResponse({
      items: [{ id: 1, group_name: 'quote', pattern: '现价', enabled: 0, priority: '3' }],
    });
    assert.equal(rows[0].enabled, false);
    assert.equal(rows[0].priority, 3);
    assert.equal(keywordQuery({ group_name: 'quote', enabled: false }), '/admin/route-keywords?group_name=quote&enabled=false');
    assert.equal(triggerQuery({ group_name: 'jev_watch' }), '/admin/route-triggers?group_name=jev_watch');
    assert.equal(exampleQuery({ status: 'pending_review', limit: 20 }), '/admin/route-examples?status=pending_review&limit=20');
  });

  it('reads bank criteria and applies patches without losing options', () => {
    const bank = {
      questions: [{
        id: 'route',
        options: [
          { id: 'local_lookup', label: '查数', destination: 'local', criteria: '旧', examples: ['现价'] },
          { id: 'clarify', label: '追问', destination: 'clarify', criteria: '不清' },
        ],
      }],
    };
    const rows = routeCriteriaRows(bank);
    assert.equal(rows[0].examples[0], '现价');
    const patched = applyCriteriaPatches(bank, { local_lookup: '只要行情' });
    assert.equal(routeCriteriaRows(patched)[0].criteria, '只要行情');
    assert.equal(routeCriteriaRows(patched)[1].criteria, '不清');
    assert.equal(banksFromResponse({ items: [{ version: 'v2', status: 'draft' }] })[0].version, 'v2');
    assert.equal(examplesFromResponse({ total: 1, items: [{ id: 9, text: '请专家', gold_route: 'expert_research' }] }).items[0].gold_route, 'expert_research');
  });
});

describe('Bot decision route admin wiring', () => {
  const page = readFileSync(new URL('../pages/RouteAdmin.jsx', import.meta.url), 'utf8');
  const helper = readFileSync(new URL('./routeAdmin.js', import.meta.url), 'utf8');
  const app = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
  const sidebar = readFileSync(new URL('../components/Sidebar.jsx', import.meta.url), 'utf8');

  it('adds the admin route/menu and four requested tabs', () => {
    assert.match(app, /path="\/admin\/route"/);
    assert.match(sidebar, /to: '\/admin\/route', labelKey: 'nav\.routeAdmin'/);
    assert.match(page, /ROUTE_ADMIN_TABS/);
    assert.equal(dictionaries.zh['nav.routeAdmin'], 'Bot决策路由');
    assert.equal(dictionaries.en['nav.routeAdmin'], 'Bot decision routing');
    ROUTE_ADMIN_TABS.forEach((tab) => {
      assert.match(helper, new RegExp(tab.labelKey.replace('.', '\\.')));
      assert.ok(dictionaries.zh[tab.labelKey]);
      assert.ok(dictionaries.en[tab.labelKey]);
    });
  });

  it('keeps admin settings as the final item in the admin section', () => {
    const adminPaths = [...sidebar.matchAll(
      /\{ to: '([^']+)'[^\n]+section: 'admin' \}/g,
    )].map((match) => match[1]);
    assert.equal(adminPaths.at(-1), '/admin/settings');
    assert.ok(adminPaths.indexOf('/admin/route') > adminPaths.indexOf('/admin/badcases'));
  });
});
