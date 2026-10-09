import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { runInNewContext } from 'node:vm';
import { afterEach, beforeEach, describe, it } from 'node:test';
import { transformSync } from 'esbuild';
import * as React from 'react';
import * as client from '../api/client.js';
import * as automationUtils from './automationUtils.js';
import * as skillpubs from './skillpubs.js';
import * as sidebarLayout from './sidebarLayout.js';
import * as sessionStatus from './sessionStatus.js';
import { dictionaries, translate } from './i18n.js';

const require = createRequire(import.meta.url);
const t = (key, values) => translate(key, values, 'zh');
const originalGlobals = Object.fromEntries(['fetch', 'window', 'document', 'localStorage'].map((key) => [key, globalThis[key]]));
let calls;
let response;
let responseStatus;
let listeners;

beforeEach(() => {
  calls = [];
  response = { items: [], meta: { unclaimed_installs: 0 } };
  responseStatus = 200;
  listeners = new Map();
  const storage = new Map([['myfund_token', 'test.jwt']]);
  globalThis.localStorage = {
    getItem: (key) => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, value),
    removeItem: (key) => storage.delete(key),
  };
  const events = {
    addEventListener: (type, fn) => { if (!listeners.has(type)) listeners.set(type, new Set()); listeners.get(type).add(fn); },
    removeEventListener: (type, fn) => listeners.get(type)?.delete(fn),
  };
  globalThis.window = { ...events, localStorage, location: { pathname: '/skillpubs' } };
  globalThis.document = { ...events, hidden: false };
  globalThis.fetch = async (url, options) => {
    calls.push({ url, options });
    return new Response(JSON.stringify(response), { status: responseStatus });
  };
});

afterEach(() => {
  for (const [key, value] of Object.entries(originalGlobals)) {
    if (value === undefined) delete globalThis[key];
    else globalThis[key] = value;
  }
  client.resetMaintenanceHandlerForTests();
});

// Execute real JSX, child components, effects and callbacks with persistent
// hook state, following automationManual.test.js. Only the shell/router/DOM
// are substituted; fetch and the authenticated API client remain connected.
function mount(relativePath = '../pages/SkillPubs.jsx', query = '', { language = 'zh', props = {} } = {}) {
  let params = new URLSearchParams(query);
  let active;
  let focused;
  const instances = new Map();
  const dom = new Map();
  const effects = [];
  const equal = (a, b) => a && b && a.length === b.length && a.every((value, i) => Object.is(value, b[i]));
  const slot = () => {
    const index = active.cursor++;
    return [active.hooks, index];
  };
  const hooks = {
    ...React,
    useState(initial) {
      const [slots, i] = slot();
      if (!(i in slots)) slots[i] = typeof initial === 'function' ? initial() : initial;
      return [slots[i], (value) => { slots[i] = typeof value === 'function' ? value(slots[i]) : value; }];
    },
    useRef(initial) {
      const [slots, i] = slot();
      if (!(i in slots)) slots[i] = { current: initial };
      return slots[i];
    },
    useMemo(fn, deps) {
      const [slots, i] = slot();
      if (!equal(slots[i]?.deps, deps)) slots[i] = { value: fn(), deps };
      return slots[i].value;
    },
    useCallback(fn, deps) { return hooks.useMemo(() => fn, deps); },
    useEffect(fn, deps) {
      const [slots, i] = slot();
      if (equal(slots[i]?.deps, deps)) return;
      effects.push(() => {
        slots[i]?.cleanup?.();
        slots[i] = { deps, cleanup: fn() };
      });
    },
  };
  const modules = {
    react: hooks,
    'react-router-dom': {
      Link: 'a', NavLink: 'a', useNavigate: () => () => {},
      useLocation: () => ({ pathname: '/skillpubs' }),
      useSearchParams: () => [params, (next) => { params = next; }],
    },
    '../api/client.js': client,
    '../lib/automationUtils.js': automationUtils,
    '../lib/skillpubs.js': skillpubs,
    '../lib/sidebarLayout.js': sidebarLayout,
    '../lib/sessionStatus.js': sessionStatus,
    '../lib/i18n.js': { useTranslation: () => ({ t: (key, values) => translate(key, values, language), language, theme: 'light' }) },
  };
  const source = readFileSync(new URL(relativePath, import.meta.url), 'utf8');
  const { code } = transformSync(source, { loader: 'jsx', format: 'cjs', jsx: 'automatic' });
  const module = { exports: {} };
  runInNewContext(code, {
    module, exports: module.exports, URLSearchParams, AbortController,
    window, document, localStorage, setInterval, clearInterval,
    require: (id) => {
      if (modules[id]) return modules[id];
      if (id === 'react/jsx-runtime') return require(id);
      if (id.endsWith('.jsx')) return { __esModule: true, default: 'div' };
      if (id.endsWith('.css')) return {};
      throw new Error(`Unmocked import: ${id}`);
    },
  });
  function expand(node, path, seen) {
    if (Array.isArray(node)) return node.map((item, i) => expand(item, `${path}.${item?.key ?? i}`, seen));
    if (!React.isValidElement(node)) return node;
    if (typeof node.type === 'function') {
      seen.add(path);
      if (!instances.has(path)) instances.set(path, { hooks: [], cursor: 0 });
      active = instances.get(path);
      active.cursor = 0;
      return expand(node.type(node.props), `${path}.child`, seen);
    }
    if (!dom.has(path)) dom.set(path, { focus: () => { focused = node.props.id; }, showModal() {}, close() {} });
    if (typeof node.ref === 'function') node.ref(dom.get(path));
    else if (node.ref) node.ref.current = dom.get(path);
    const children = expand(node.props.children, `${path}.children`, seen);
    return React.cloneElement(node, {}, ...(Array.isArray(children) ? children : [children]));
  }
  function cleanup(instance) { instance.hooks.forEach((hook) => hook?.cleanup?.()); }
  return {
    render() {
      const seen = new Set();
      const tree = expand(React.createElement(module.exports.default, props), 'root', seen);
      for (const [key, instance] of instances) if (!seen.has(key)) { cleanup(instance); instances.delete(key); }
      effects.splice(0).forEach((fn) => fn());
      return tree;
    },
    async settle() { await new Promise((resolve) => setImmediate(resolve)); return this.render(); },
    unmount() { instances.forEach(cleanup); instances.clear(); },
    navigate(queryString) { params = new URLSearchParams(queryString); },
    get query() { return params.toString(); },
    get focused() { return focused; },
  };
}

function nodes(root) {
  if (Array.isArray(root)) return root.flatMap(nodes);
  return React.isValidElement(root) ? [root, ...nodes(root.props.children)] : [];
}
function text(root) {
  if (Array.isArray(root)) return root.map(text).join(' ');
  if (React.isValidElement(root)) return text(root.props.children);
  return root == null || typeof root === 'boolean' ? '' : String(root);
}
function find(root, predicate) {
  const node = nodes(root).find(predicate);
  assert.ok(node, 'Expected rendered element');
  return node;
}
const button = (root, label) => find(root, (node) => node.type === 'button' && text(node).replace(/\s+/g, ' ').trim() === label);
const tab = (root, value) => find(root, (node) => node.props.id === `skillpubs-tab-${value}`);
const watch = (overrides = {}) => ({
  id: 'ext:w_1', name: '03330 价格低于 20', source: 'channel', readonly: true,
  enabled: true, status: 'active', symbols: ['03330'], notify_channel: 'dingtalk',
  channel: {
    watch_id: 'w_1', market: 'HK', condition_text: '价格低于 20', interval_sec: 60,
    last_checked_at: '2026-09-24T16:52:53+08:00', last_hit_at: null,
    hit_count: 2, notify_count_today: 1, created_at: '2026-09-24 13:42:11',
    install: { install_masked: 'ins#masked', display_name: 'My Agent', status: 'active' }, quota: { used: 1, limit: 10 },
  }, ...overrides,
});

describe('SkillHubs desktop store bridge', () => {
  it('opens the built-in store without passing renderer URLs or account information', async () => {
    const opened = [];
    window.myfundDesktop = { openSkillStore: async (...args) => { opened.push(args); return { opened: true }; } };
    const app = mount(); const tree = app.render();
    assert.equal(nodes(tree).some(node => node.type === 'a' && node.props.href === skillpubs.SKILLPUBS_STORE_URL), false);
    await button(tree, '进入 Skill 商店 ↗').props.onClick();
    assert.deepEqual(opened, [[]]);
    assert.equal(button(app.render(), '进入 Skill 商店 ↗').props.disabled, false);
    assert.equal(calls.length, 0); app.unmount();
  });

  it('prevents duplicate requests while opening and re-enables the button on completion', async () => {
    let resolve, count = 0;
    window.myfundDesktop = { openSkillStore: () => { count++; return new Promise(done => { resolve = done; }); } };
    const app = mount(); const launch = button(app.render(), '进入 Skill 商店 ↗');
    const first = launch.props.onClick(); await launch.props.onClick();
    let tree = app.render(); assert.equal(count, 1);
    assert.equal(button(tree, '进入 Skill 商店 ↗').props.disabled, true);
    assert.equal(text(find(tree, node => node.props.role === 'status')), '正在打开内置 Skill 商店…');
    resolve({ opened: true }); await first;
    tree = app.render(); assert.equal(button(tree, '进入 Skill 商店 ↗').props.disabled, false);
    assert.equal(nodes(tree).some(node => node.props.role === 'status'), false); app.unmount();
  });

  it('shows an actionable failure and supports retry, including missing bridge methods', async () => {
    window.myfundDesktop = {};
    const app = mount(); await button(app.render(), '进入 Skill 商店 ↗').props.onClick();
    let tree = app.render();
    assert.match(text(find(tree, node => node.props.role === 'alert')), /点击按钮重试/);
    window.myfundDesktop.openSkillStore = async () => ({ opened: false });
    await button(tree, '进入 Skill 商店 ↗').props.onClick();
    tree = app.render(); assert.ok(nodes(tree).some(node => node.props.role === 'alert'));
    window.myfundDesktop.openSkillStore = async () => ({ opened: true });
    await button(tree, '进入 Skill 商店 ↗').props.onClick();
    assert.equal(nodes(app.render()).some(node => node.props.role === 'alert'), false); app.unmount();
  });
});

describe('SkillHubs static introduction and navigation', () => {
  it('provides the exact Chinese and English step 2 descriptions', () => {
    assert.equal(dictionaries.zh['skillpubs.intro.step2Desc'], '把选好的技能发给你的 Agent，如发给 workbuddy、codex 等。');
    assert.equal(dictionaries.en['skillpubs.intro.step2Desc'], 'Send the Skill you picked to your Agent — workbuddy, codex, and others.');
  });

  it('describes the shelf as per-product subscription and keeps the store URL', () => {
    assert.equal(dictionaries.zh['skillpubs.intro.step1Desc'], '在货架上按商品单独订阅。');
    assert.equal(dictionaries.en['skillpubs.intro.step1Desc'], 'Subscribe to each product separately on the shelf.');
    assert.equal(skillpubs.SKILLPUBS_STORE_URL, 'https://skillpay.alipay.com/public/myfund');
  });

  for (const [language, subtitle] of [
    ['zh', '在你的常用 Agent 中植入 myfund，让它为你的 Agent 服务'],
    ['en', 'Embed myfund into the Agent you already use, and let it serve your Agent'],
  ]) {
    it(`renders the exact ${language} subtitle below the title only on home`, async () => {
      assert.equal(dictionaries[language]['skillpubs.subtitle'], subtitle);
      const page = mount(undefined, '', { language });
      let tree = page.render();
      const header = find(tree, (node) => node.props.className === 'dashboard-header');
      const heading = find(header, (node) => node.type === 'h1');
      const paragraph = find(header, (node) => node.props.className === 'skillpubs-subtitle');
      assert.equal(paragraph.type, 'p');
      assert.equal(text(paragraph), subtitle);
      const children = header.props.children.filter(React.isValidElement);
      assert.equal(children[children.indexOf(heading) + 1], paragraph);

      tab(tree, 'tasks').props.onClick();
      tree = page.render();
      assert.equal(nodes(tree).some((node) => node.props.className === 'skillpubs-subtitle'), false);
      tree = await page.settle();
      assert.equal(text(tree).includes(subtitle), false);
      tab(tree, 'home').props.onClick();
      tree = page.render();
      assert.equal(text(find(tree, (node) => node.props.className === 'skillpubs-subtitle')), subtitle);
      page.unmount();
    });

    it(`omits the ${language} subtitle when opening tasks directly`, async () => {
      const page = mount(undefined, 'tab=tasks', { language });
      const tree = page.render();
      assert.equal(nodes(tree).some((node) => node.props.className === 'skillpubs-subtitle'), false);
      assert.equal(text(await page.settle()).includes(subtitle), false);
      page.unmount();
    });
  }

  for (const language of ['zh', 'en']) {
    it(`uses SkillHubs for the ${language} navigation and page title`, () => {
      assert.equal(dictionaries[language]['nav.skillpubs'], 'SkillHubs');
      assert.equal(dictionaries[language]['skillpubs.title'], 'SkillHubs');
      const page = mount(undefined, '', { language });
      const tree = page.render();
      assert.equal(text(find(tree, (node) => node.type === 'h1')), 'SkillHubs');
      assert.equal(find(tree, (node) => node.props.role === 'tablist').props['aria-label'], 'SkillHubs');
      page.unmount();
    });

    for (const props of [{}, { collapsed: true }, { isMobile: true, collapsed: false }]) {
      it(`renders only the SkillHubs new badge in ${language} with sidebar props ${JSON.stringify(props)}`, () => {
        localStorage.setItem('myfund_user', JSON.stringify({ role: 'admin' }));
        localStorage.setItem(sidebarLayout.SIDEBAR_ADMIN_OPEN_KEY, '1');
        let closed = false;
        const sidebar = mount('../components/Sidebar.jsx', '', {
          language, props: { ...props, onRequestClose: () => { closed = true; } },
        });
        const tree = sidebar.render();
        const link = find(tree, (node) => node.type === 'a' && node.props.to === '/skillpubs');
        const badges = nodes(tree).filter((node) => node.props.className === 'sidebar-item-badge');
        assert.equal(badges.length, 1);
        assert.ok(nodes(link).includes(badges[0]));
        assert.equal(text(badges[0]), 'new');
        assert.equal(badges[0].type, 'span');
        assert.equal(badges[0].props['aria-hidden'], 'true');
        assert.equal(badges[0].props.tabIndex, undefined);
        const label = find(link, (node) => node.props.className === 'sidebar-item-label');
        assert.ok(text(label).includes('SkillHubs'));
        // Name from content excludes decorative, aria-hidden descendants.
        const nameFromContent = (node) => {
          if (Array.isArray(node)) return node.map(nameFromContent).join('');
          if (React.isValidElement(node)) return node.props['aria-hidden'] === 'true' ? '' : nameFromContent(node.props.children);
          return node == null || typeof node === 'boolean' ? '' : String(node);
        };
        assert.equal(nameFromContent(link), 'SkillHubs');
        assert.equal(link.props.title, 'SkillHubs');
        assert.equal(link.props.className({ isActive: true }), 'sidebar-item active');
        link.props.onClick();
        assert.equal(closed, true);
        sidebar.unmount();
      });
    }
  }

  it('mounts the homepage and runs effects without calling fetch or showing state', async () => {
    const page = mount();
    page.render();
    const tree = await page.settle();
    assert.equal(calls.length, 0);
    assert.equal(nodes(tree).filter((node) => node.type === 'li').length, 3);
    assert.doesNotMatch(text(tree), /已绑定|已订阅|检测中|加载中/);
    const first = nodes(tree).find((node) => node.type === 'li');
    assert.equal(nodes(first).some((node) => ['a', 'button'].includes(node.type)), false);
    page.unmount();
  });

  it('also suppresses sidebar mount, focus and visibility background requests on home', async () => {
    const sidebar = mount('../components/Sidebar.jsx');
    sidebar.render();
    for (const type of ['focus', 'visibilitychange', client.SESSIONS_CHANGED]) listeners.get(type)?.forEach((fn) => fn());
    await sidebar.settle();
    assert.equal(calls.length, 0);
    sidebar.unmount();
  });

  it('uses the constant store URL, a safe new tab, and the pairing-code deep link', () => {
    const page = mount();
    const tree = page.render();
    const link = find(tree, (node) => node.type === 'a' && node.props.href);
    assert.equal(link.props.href, 'https://skillpay.alipay.com/public/myfund');
    assert.equal(link.props.target, '_blank');
    assert.equal(link.props.rel, 'noopener noreferrer');
    find(tree, (node) => node.props.to === '/settings#claim-code');
    page.unmount();
  });

  it('supports query deep links, arrows, roving focus, click and browser navigation', async () => {
    const page = mount(undefined, 'other=keep');
    let tree = page.render();
    assert.equal(tab(tree, 'home').props['aria-selected'], true);
    assert.equal(tab(tree, 'tasks').props.tabIndex, -1);
    tab(tree, 'home').props.onKeyDown({ key: 'ArrowRight', preventDefault() {} });
    assert.equal(page.query, 'other=keep&tab=tasks');
    assert.equal(page.focused, 'skillpubs-tab-tasks');
    tree = page.render();
    assert.equal(calls.length, 1);
    assert.equal(calls[0].url, '/api/automations/channel');
    tree = await page.settle();
    const panel = find(tree, (node) => node.props.id === tab(tree, 'tasks').props['aria-controls']);
    assert.equal(panel.props.role, 'tabpanel');
    assert.equal(panel.props.hidden, false);
    tab(tree, 'tasks').props.onKeyDown({ key: 'ArrowLeft', preventDefault() {} });
    tree = page.render();
    assert.equal(page.query, 'other=keep');
    assert.equal(page.focused, 'skillpubs-tab-home');
    assert.equal(calls.length, 1);
    tab(tree, 'tasks').props.onClick();
    page.render();
    assert.equal(calls.length, 2);
    page.navigate('tab=home');
    tree = page.render();
    assert.equal(tab(tree, 'home').props['aria-selected'], true);
    page.navigate('tab=tasks');
    page.render();
    assert.equal(calls.length, 3);
    page.unmount();
  });

  it('defaults invalid tab queries to the static homepage', () => {
    const page = mount(undefined, 'tab=unknown');
    assert.equal(tab(page.render(), 'home').props['aria-selected'], true);
    assert.equal(calls.length, 0);
    page.unmount();
  });
});

describe('channel task list and detail', () => {
  for (const [meta, expected, store] of [
    [{ unclaimed_installs: 0 }, 'skillpubs.tasks.empty', true],
    [{ unclaimed_installs: 2 }, 'skillpubs.tasks.emptyUnclaimed', false],
    [{ unclaimed_installs: 0, claimed_installs: 1 }, 'skillpubs.tasks.emptyNoTask', false],
    [{ unclaimed_installs: 1, claimed_installs: 1 }, 'skillpubs.tasks.emptyUnclaimed', false],
  ]) it(`renders the empty state for ${JSON.stringify(meta)}`, async () => {
    response = { items: [], meta };
    const page = mount(undefined, 'tab=tasks');
    page.render();
    const tree = await page.settle();
    assert.ok(text(tree).includes(t(expected)));
    assert.equal(nodes(tree).some((node) => node.props.href === skillpubs.SKILLPUBS_STORE_URL), store);
    assert.equal(calls.length, 1);
    if (expected === 'skillpubs.tasks.emptyNoTask') assert.ok(text(tree).includes('create …'));
    if (expected === 'skillpubs.tasks.emptyUnclaimed') find(tree, (node) => node.props.to === skillpubs.SKILLPUBS_CLAIM_URL);
    page.unmount();
  });

  it('renders tasks ahead of empty-state metadata, exposes fields and only GETs details', async () => {
    response = { items: [watch()], meta: { unclaimed_installs: 3 } };
    const page = mount(undefined, 'tab=tasks');
    page.render();
    let tree = await page.settle();
    assert.ok(text(tree).includes('03330'));
    assert.ok(text(tree).includes('HK'));
    assert.ok(text(tree).includes('ins#masked'));
    assert.ok(text(tree).includes('每 1 分钟'));
    assert.ok(text(tree).includes('1/10'));
    assert.ok(text(tree).includes('1/5'));
    assert.ok(text(tree).includes('渠道'));
    assert.ok(!text(tree).includes(t('skillpubs.tasks.emptyUnclaimed')));
    const before = calls.length;
    button(tree, t('skillpubs.tasks.actionHelp')).props.onClick();
    tree = page.render();
    assert.equal(calls.length, before, 'read-only action must not request any API');
    find(tree, (node) => node.props.role === 'note');
    assert.ok(text(tree).includes('list --json'));
    for (const label of ['common.edit', 'common.delete', 'automations.run', 'automations.scheduler', 'automations.rebuild']) {
      assert.equal(nodes(tree).some((node) => node.type === 'button' && text(node) === t(label)), false);
    }
    response = watch();
    button(tree, t('common.details')).props.onClick();
    page.render();
    tree = await page.settle();
    const dialog = find(tree, (node) => node.type === 'dialog');
    assert.ok(text(dialog).includes('w_1'));
    assert.ok(text(dialog).includes(t('automations.channelReadonlyTitle')));
    assert.deepEqual(calls.map((call) => call.url), ['/api/automations/channel', '/api/automations/channel/w_1']);
    assert.ok(calls.every((call) => call.options.method === 'GET'));
    assert.equal(nodes(dialog).filter((node) => node.type === 'button').length, 1, 'detail offers only close');
    dialog.props.onCancel({ preventDefault() {} });
    assert.equal(nodes(page.render()).some((node) => node.type === 'dialog'), false);
    assert.equal(calls.length, 2, 'closing must not call versions, feedback, signals or writes');
    page.unmount();
  });

  it('uses readonly rather than ID prefixes, and never enables mutations for malformed flags', async () => {
    for (const row of [watch({ id: 42 }), watch({ readonly: false })]) {
      response = { items: [row], meta: {} };
      const page = mount(undefined, 'tab=tasks');
      page.render();
      const tree = await page.settle();
      const actions = nodes(tree).filter((node) => node.type === 'button' && node.props.role !== 'tab');
      assert.deepEqual(actions.map(text), row.readonly ? [t('common.details'), t('skillpubs.tasks.actionHelp')] : [t('common.details')]);
      page.unmount();
    }
  });

  it('keeps channel failure local, retries, and leaves the homepage usable', async () => {
    let maintenance = false;
    client.setMaintenanceHandler(() => { maintenance = true; });
    responseStatus = 503;
    response = { code: 'CHANNEL_IDENTITY_DISABLED', detail: '渠道身份认领尚未启用' };
    const page = mount(undefined, 'tab=tasks');
    page.render();
    let tree = await page.settle();
    find(tree, (node) => node.props.role === 'alert');
    assert.equal(maintenance, false);
    responseStatus = 200;
    response = { items: [], meta: {} };
    button(tree, t('common.retry')).props.onClick();
    page.render();
    tree = await page.settle();
    assert.ok(text(tree).includes(t('skillpubs.tasks.empty')));
    tab(tree, 'home').props.onClick();
    tree = page.render();
    assert.ok(text(tree).includes(t('skillpubs.intro.step1Title')));
    assert.equal(calls.length, 2);
    page.unmount();
  });

  it('renders shelf copy on home and only claimed watches on the task page', async () => {
    const home = mount();
    const homeTree = home.render();
    assert.ok(text(homeTree).includes('在货架上按商品单独订阅'));
    assert.equal(
      find(homeTree, (node) => node.type === 'a' && node.props.href).props.href,
      'https://skillpay.alipay.com/public/myfund',
    );
    assert.equal(text(homeTree).includes('股票分析'), false);
    assert.equal(text(homeTree).includes('myfund-stock-analysis'), false);
    home.unmount();

    response = { items: [watch()], meta: { unclaimed_installs: 0, claimed_installs: 1 } };
    const page = mount(undefined, 'tab=tasks');
    page.render();
    const tree = await page.settle();
    assert.ok(text(tree).includes('03330'));
    assert.ok(text(tree).includes('价格低于 20'));
    assert.equal(text(tree).includes('股票分析'), false);
    assert.equal(text(tree).includes('myfund-stock-analysis'), false);
    assert.equal(text(tree).includes('S0806000207837813'), false);
    assert.equal(text(tree).includes('已订阅'), false);
    assert.deepEqual(calls.map((call) => call.url), ['/api/automations/channel']);
    page.unmount();
  });

  it('does not turn malformed responses into first-use empty states', async () => {
    response = [];
    const page = mount(undefined, 'tab=tasks');
    page.render();
    const tree = await page.settle();
    find(tree, (node) => node.props.role === 'alert');
    assert.ok(!text(tree).includes(t('skillpubs.tasks.empty')));
    page.unmount();
  });

  it('aborts the channel request when switching back home and ignores a late response', async () => {
    let finish;
    globalThis.fetch = (url, options) => { calls.push({ url, options }); return new Promise((resolve) => { finish = resolve; }); };
    const page = mount(undefined, 'tab=tasks');
    const tree = page.render();
    tab(tree, 'home').props.onClick();
    page.render();
    assert.equal(calls[0].options.signal.aborted, true);
    finish(new Response(JSON.stringify({ items: [watch()], meta: {} })));
    assert.ok(!text(await page.settle()).includes('03330'));
    assert.equal(calls.length, 1);
    page.unmount();
  });
});

describe('channel contracts and formatting', () => {
  it('encodes watch IDs and preserves bearer authentication for both read endpoints', async () => {
    await client.automationsApi.listChannel();
    await client.automationsApi.channelDetail('w/a?b');
    assert.deepEqual(calls.map((call) => call.url), ['/api/automations/channel', '/api/automations/channel/w%2Fa%3Fb']);
    assert.ok(calls.every((call) => call.options.method === 'GET' && call.options.headers.Authorization === 'Bearer test.jwt' && call.options.body === undefined));
  });

  it('sorts normalized and ISO dates by actual time without mutating the response', () => {
    const older = watch({ id: 'old' });
    const newer = watch({ id: 'new', channel: { created_at: '2026-09-24T06:00:00Z' } });
    const items = [older, newer];
    assert.deepEqual(skillpubs.channelRows({ items }).map((row) => row.id), ['new', 'old']);
    assert.equal(items[0], older);
  });

  it('formats seconds, minutes, hours and dates and resets daily counts at Shanghai midnight', () => {
    assert.equal(skillpubs.channelIntervalText(90, t), '每 90 秒');
    assert.equal(skillpubs.channelIntervalText(300, t), '每 5 分钟');
    assert.equal(skillpubs.channelIntervalText(7200, t), '每 2 小时');
    assert.equal(skillpubs.channelIntervalText(0, t), '—');
    assert.equal(automationUtils.formatRunTime('2026-09-24T16:52:53+08:00'), automationUtils.formatRunTime('2026-09-24 16:52:53'));
    const channel = { notify_count_today: 4, notify_date: '2026-09-24' };
    assert.equal(skillpubs.channelNotifyCount(channel, new Date('2026-09-24T15:59:59Z')), 4);
    assert.equal(skillpubs.channelNotifyCount(channel, new Date('2026-09-24T16:00:00Z')), 0);
  });

  it('provides matching Chinese and English keys without emoji or missing placeholders', () => {
    const keys = (language) => Object.keys(dictionaries[language]).filter((key) => key === 'nav.skillpubs' || key.startsWith('skillpubs.') || key.startsWith('automations.channel')).sort();
    assert.deepEqual(keys('zh'), keys('en'));
    for (const key of keys('zh')) {
      assert.ok(dictionaries.zh[key]);
      assert.ok(dictionaries.en[key]);
      assert.doesNotMatch(dictionaries.zh[key] + dictionaries.en[key], /\p{Extended_Pictographic}/u);
      const placeholders = (value) => [...value.matchAll(/\{(\w+)\}/g)].map((match) => match[1]).sort();
      assert.deepEqual(placeholders(dictionaries.zh[key]), placeholders(dictionaries.en[key]));
    }
  });

  it('registers a lazy authenticated route and opens the actual pairing-code section', () => {
    const app = readFileSync(new URL('../App.jsx', import.meta.url), 'utf8');
    const settings = readFileSync(new URL('../pages/Settings.jsx', import.meta.url), 'utf8');
    const sidebar = readFileSync(new URL('../components/Sidebar.jsx', import.meta.url), 'utf8');
    assert.match(app, /lazy\(\(\) => import\('\.\/pages\/SkillPubs.jsx'\)\)/);
    assert.match(app, /path="\/skillpubs"\s+element=\{\s+<RequireAuth>\s+<SkillPubs/);
    assert.match(sidebar, /to: '\/skillpubs', labelKey: 'nav.skillpubs'.*section: 'business'/);
    assert.match(settings, /location.hash === '#claim-code' \? 'claim-code'/);
    assert.match(settings, /tab === 'claim-code' && <ChannelClaimCode/);
  });
});
