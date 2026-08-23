/* ============================================================
   fd-antd.js — Ant Design 皮肤运行时（C0 挂载层 + 侧栏 Menu）
   ------------------------------------------------------------
   职责：
   1. 捕获本地 vendor 的 React/ReactDOM/dayjs/antd 引用并暴露到
      window.FD.antd，供后续页面按需挂载 antd 组件。
   2. 渐进替换两个导航为 antd Menu：
      - 壳侧栏  #sidebar-nav    （app.js 平铺 PAGES，DOM 解析 + 点击回放，inline）
      - fin-data #fd-sidebar-nav（NAV_ITEMS + hash；embedded 横向 / 独立窗口 inline）
   3. C0：window.FD.registerReactPage(pageId, Component)
      在 section#page-{id} / #fd-page-{id} 内独立 React root 挂载；
      离开页面或 FD.suspend 时 unmount，ErrorBoundary 防止白屏。
   4. C2：包裹 window.switchPage（壳侧栏不改 hash），切页后 syncReactPages()。
   5. 任何异常 / 依赖缺失 → 静默回退原生导航，绝不破坏页面。

   依赖（须先于本文件加载，本地 vendor）：
     /static/vendor/react.production.min.js
     /static/vendor/react-dom.production.min.js
     /static/vendor/dayjs.min.js
     /static/vendor/antd-with-locales.min.js
   无 JSX / 无打包器：一律 React.createElement（h）。
   ============================================================ */
(function () {
  'use strict';

  var React = window.React;
  var ReactDOM = window.ReactDOM;
  var dayjs = window.dayjs;
  var antd = window.antd;

  // 依赖缺失时静默退出，保留原生导航
  if (!React || !ReactDOM || !antd) {
    if (window.console) console.warn('[fd-antd] vendor 依赖缺失，保持原生导航');
    return;
  }

  var Menu = antd.Menu;
  var ConfigProvider = antd.ConfigProvider;
  var zhCN = (antd.locales && antd.locales.zh_CN) || undefined;
  var h = React.createElement;

  // 暴露给后续页面（阶段 B 的 Table/Card/Statistic 等）。
  // new_app.js 晚于本文件加载且可能重建 window.FD，故在 boot() 时再挂载。
  var FD_RUNTIME = { React: React, ReactDOM: ReactDOM, dayjs: dayjs, antd: antd };
  function exposeRuntime() {
    FD_RUNTIME.registerReactPage = registerReactPage;
    if (window.FD) {
      window.FD.antd = FD_RUNTIME;
      window.FD.registerReactPage = registerReactPage;
    } else {
      window.__FD_ANTD = FD_RUNTIME;
    }
    hookFdLifecycle();
    hookSwitchPage();
  }

  function isDark() {
    return document.documentElement.getAttribute('data-theme') === 'dark';
  }

  function themeObj() {
    return {
      algorithm: isDark() ? antd.theme.darkAlgorithm : antd.theme.defaultAlgorithm,
      token: {
        colorPrimary: '#1677FF',
        borderRadius: 6,
      },
    };
  }

  function currentHashPage() {
    return (location.hash || '').replace(/^#/, '').split('?')[0];
  }

  /* ---------- 工具：等 FD 渲染出原生导航后升级 ---------- */
  function waitFor(predicate, cb, tries) {
    if (predicate()) { cb(); return; }
    if (tries <= 0) return;
    setTimeout(function () { waitFor(predicate, cb, tries - 1); }, 300);
  }

  /* ============ 1. 壳侧栏 #sidebar-nav → antd Menu ============
     原理：解析原生 .nav-item 按钮（data-page/icon/label），渲染 antd Menu；
     点击项时回放原生按钮 click()（保留 switchPage 全部逻辑）；
     选中态通过观察原生按钮 .active 类同步。 */
  function upgradeShellSidebar() {
    var nav = document.getElementById('sidebar-nav');
    if (!nav || nav.getAttribute('data-fd-antd')) return;
    var btns = Array.prototype.slice.call(nav.querySelectorAll(':scope > .nav-item'));
    if (!btns.length) return;

    var items = btns.map(function (b) {
      var icon = b.querySelector('.nav-icon');
      var label = b.querySelector('span:not(.nav-icon):not(.nav-badge)');
      var badge = b.querySelector('.nav-badge');
      var labelText = label ? label.textContent : '';
      if (badge) labelText += ' ' + badge.textContent;
      return {
        key: b.getAttribute('data-page'),
        // icon 独立节点：侧栏折叠（.sidebar.collapsed 隐藏 title）时仍可见
        icon: icon ? h('span', { className: 'fd-antd-menu-icon' }, icon.textContent) : null,
        label: labelText,
      };
    });

    // 隐藏原生按钮（保留在 DOM，click() 仍可触发 onclick=switchPage）
    btns.forEach(function (b) { b.style.display = 'none'; });

    var wrap = document.createElement('div');
    wrap.className = 'fd-antd-menu fd-antd-shell';
    nav.appendChild(wrap);
    nav.setAttribute('data-fd-antd', '1');

    var root = ReactDOM.createRoot(wrap);
    var lastActive = '';

    function activeKeys() {
      var active = nav.querySelector('.nav-item.active');
      return active ? [active.getAttribute('data-page')] : [];
    }

    function render() {
      var keys = activeKeys();
      var sig = keys.join(',');
      if (sig === lastActive) return;   // 防抖：antd 自身 class 变化不触发重渲
      lastActive = sig;
      root.render(h(ConfigProvider, { locale: zhCN, theme: themeObj() },
        h(Menu, {
          mode: 'inline',
          items: items,
          selectedKeys: keys,
          style: { border: 'none', background: 'transparent' },
          onClick: function (e) {
            var b = nav.querySelector('.nav-item[data-page="' + e.key + '"]');
            if (b) b.click();
          },
        })
      ));
    }

    // 原生按钮 .active 变化 → 同步 Menu 选中态
    var mo = new MutationObserver(function (muts) {
      var dirty = muts.some(function (m) {
        return m.target && m.target.classList && !(m.target.className || '').indexOf('ant-');
      });
      if (dirty) render();
    });
    mo.observe(nav, { subtree: true, attributes: true, attributeFilter: ['class'] });
    render();

    // 主题切换 → 重渲（darkAlgorithm）
    var thMo = new MutationObserver(function () { render(); });
    thMo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  }

  /* ============ 2. fin-data 导航 #fd-sidebar-nav → antd Menu ============
     数据源：window.FD.NAV_ITEMS（new_app.js 暴露）
     导航：点击叶子项 → location.hash（FD.navigateTo 同语义）
     选中态：按当前 hash 页同步。
     形态：
       - .fd-scope.embedded：顶部横向 Menu（mode=horizontal，分类下拉子菜单）
       - 独立窗口：保持左侧 inline 树状（openKeys 受控） */
  function isFdEmbedded() {
    var scope = document.querySelector('.fd-scope');
    return !!(scope && scope.classList && scope.classList.contains('embedded'));
  }

  function upgradeFdSidebar() {
    var nav = document.getElementById('fd-sidebar-nav');
    if (!nav || nav.getAttribute('data-fd-antd')) return;
    var navItems = window.FD && window.FD.NAV_ITEMS;
    if (!navItems || !navItems.length) return;

    var embedded = isFdEmbedded();

    function menuItem(ch) {
      return {
        key: ch.key,
        icon: h('span', { className: 'fd-antd-menu-icon' }, ch.icon || ''),
        label: ch.label || '',
      };
    }
    var items = navItems.map(function (cat) {
      var item = {
        key: cat.key,
        icon: h('span', { className: 'fd-antd-menu-icon' }, cat.icon || ''),
        label: cat.label || '',
        children: (cat.children || []).map(menuItem),
      };
      if (embedded) item.popupClassName = 'fd-antd-fd-popup';
      return item;
    });

    var leafKeys = {};
    navItems.forEach(function (cat) {
      (cat.children || []).forEach(function (ch) {
        if (ch && ch.key) leafKeys[ch.key] = true;
      });
    });

    // 清空原生导航，挂 antd Menu
    nav.innerHTML = '';
    var wrap = document.createElement('div');
    wrap.className = 'fd-antd-menu fd-antd-fd' + (embedded ? ' fd-antd-fd-horizontal' : '');
    nav.appendChild(wrap);
    nav.setAttribute('data-fd-antd', '1');

    var root = ReactDOM.createRoot(wrap);
    // 仅独立窗口 inline 树需要：null = 跟随当前页分类；用户手动展开/收起后接管
    var openKeysState = null;

    function catOf(page) {
      for (var i = 0; i < navItems.length; i++) {
        if (navItems[i].key === page) return navItems[i].key;
        if ((navItems[i].children || []).some(function (c) { return c.key === page; })) return navItems[i].key;
      }
      return null;
    }

    function render() {
      var page = currentHashPage();
      var open = catOf(page);
      var selected = page || '';
      var menuProps = {
        mode: embedded ? 'horizontal' : 'inline',
        items: items,
        selectedKeys: selected ? [selected] : [],
        style: { border: 'none', background: 'transparent' },
        onClick: function (e) {
          if (!e || !e.key || !leafKeys[e.key]) return;
          if (!embedded) openKeysState = null;
          if (location.hash !== '#' + e.key) location.hash = '#' + e.key;
        },
      };
      if (embedded) {
        // 下拉挂到 body，避免 .sidebar overflow 裁切
        menuProps.getPopupContainer = function () { return document.body; };
      } else {
        menuProps.openKeys = openKeysState || (open ? [open] : []);
        menuProps.onOpenChange = function (next) { openKeysState = next; render(); };
      }
      root.render(h(ConfigProvider, { locale: zhCN, theme: themeObj() },
        h(Menu, menuProps)
      ));
    }

    window.addEventListener('hashchange', render);
    var thMo = new MutationObserver(function () { render(); });
    thMo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

    // FD 若被重新 init 重绘原生导航，自动再升级
    var fdMo = new MutationObserver(function () {
      if (nav.getAttribute('data-fd-antd') && nav.querySelector('.nav-cat')) {
        nav.setAttribute('data-fd-antd', '');
        upgradeFdSidebar();
      }
    });
    fdMo.observe(nav, { childList: true });
    render();
  }

  /* ============ 3. C0 React 挂载层 + ErrorBoundary ============
     契约对齐 FD.registerPage：调用即可登记；页面激活时挂载，离开时卸载。
     不走 PAGE_INIT preload（避免隐藏页被提前挂上）。 */
  var _reactPages = {};   // pageId -> { Component: fn, root, host }
  var _reactLayerReady = false;
  var _fdValue = window.FD;

  function ErrorBoundary(props) {
    React.Component.call(this, props);
    this.state = { error: null };
  }
  ErrorBoundary.prototype = Object.create(React.Component.prototype);
  ErrorBoundary.prototype.constructor = ErrorBoundary;
  ErrorBoundary.getDerivedStateFromError = function (error) {
    return { error: error };
  };
  ErrorBoundary.prototype.componentDidCatch = function (error, info) {
    if (window.console) console.error('[fd-antd] React page error:', error, info);
  };
  ErrorBoundary.prototype.render = function () {
    if (this.state.error) {
      var err = this.state.error;
      var msg = String((err && (err.message || err)) || '未知错误');
      var Result = antd.Result;
      var Alert = antd.Alert;
      if (Result) {
        return h(Result, { status: 'error', title: '页面渲染失败', subTitle: msg });
      }
      if (Alert) {
        return h(Alert, { type: 'error', showIcon: true, message: '页面渲染失败', description: msg });
      }
      return h('div', { className: 'state-error' }, '页面渲染失败：' + msg);
    }
    return this.props.children;
  };

  function findPageSection(pageId) {
    if (!pageId) return null;
    // 壳 #page-dashboard 与 fin-data #fd-page-dashboard 同名：优先壳容器，
    // 避免把壳 React 页挂进 .fd-scope。
    var shellContainer = document.getElementById('dashboard-page-container');
    if (shellContainer) {
      var shellSec = document.getElementById('page-' + pageId);
      if (shellSec && shellContainer.contains(shellSec)) return shellSec;
    }
    var scope = document.querySelector('.fd-scope');
    var roots = scope ? [scope, document] : [document];
    var ids = ['page-' + pageId, 'fd-page-' + pageId];
    var i, j, found;
    for (i = 0; i < roots.length; i++) {
      for (j = 0; j < ids.length; j++) {
        found = roots[i].querySelector('#' + ids[j]);
        if (found) return found;
      }
    }
    return null;
  }

  function resolveMountHost(section) {
    if (!section) return null;
    var host = section.querySelector('.page-container');
    if (host) return host;
    host = document.createElement('div');
    host.className = 'page-container fd-react-root';
    section.appendChild(host);
    return host;
  }

  function wrapReactTree(child) {
    return h(ConfigProvider, { locale: zhCN, theme: themeObj() },
      h(ErrorBoundary, null, child)
    );
  }

  function unmountReactPage(pageId) {
    var rec = _reactPages[pageId];
    if (!rec || !rec.root) return;
    try { rec.root.unmount(); } catch (e) {
      if (window.console) console.warn('[fd-antd] unmount failed:', pageId, e);
    }
    rec.root = null;
    rec.host = null;
  }

  function unmountAllReactPages() {
    Object.keys(_reactPages).forEach(unmountReactPage);
  }

  function mountReactPage(pageId) {
    var rec = _reactPages[pageId];
    if (!rec || !rec.Component) return;
    if (rec.root) return;
    var section = findPageSection(pageId);
    if (!section) {
      if (window.console) console.warn('[fd-antd] registerReactPage: 找不到 section#page-' + pageId);
      return;
    }
    var host = resolveMountHost(section);
    rec.host = host;
    try {
      rec.root = ReactDOM.createRoot(host);
      rec.root.render(wrapReactTree(h(rec.Component, { pageId: pageId })));
    } catch (e) {
      rec.root = null;
      if (window.console) console.error('[fd-antd] mount failed:', pageId, e);
      try {
        host.innerHTML = '';
        host.appendChild((function () {
          var d = document.createElement('div');
          d.className = 'state-error';
          d.textContent = '页面挂载失败：' + (e && e.message ? e.message : e);
          return d;
        })());
      } catch (e2) { /* ignore */ }
    }
  }

  function resolveActivePage() {
    // 壳页面由 switchPage() 切换（class=active，不改 location.hash）
    var shellContainer = document.getElementById('dashboard-page-container');
    var shellPid = '';
    if (shellContainer) {
      var shellActive = shellContainer.querySelector(':scope > section.page.active');
      if (shellActive && shellActive.id && shellActive.id.indexOf('page-') === 0) {
        shellPid = shellActive.id.slice(5);
      }
    }
    if (shellPid && shellPid !== 'findata') return shellPid;

    var hash = currentHashPage();
    if (hash === 'findata') hash = 'dashboard';
    // 壳已注册 dashboard 时，勿把 fin-data 默认页误判为壳总览
    if (hash && hash !== 'dashboard' && _reactPages[hash]) return hash;
    var scope = document.querySelector('.fd-scope') || document;
    var active = scope.querySelector('section.page.page-active');
    if (active && active.id) {
      var id = active.id;
      var pid = id.indexOf('fd-page-') === 0 ? id.slice(8) : (id.indexOf('page-') === 0 ? id.slice(5) : '');
      if (pid && pid !== 'dashboard' && _reactPages[pid]) return pid;
    }
    return hash && hash !== 'dashboard' ? hash : '';
  }

  function syncReactPages() {
    var active = resolveActivePage();
    Object.keys(_reactPages).forEach(function (id) {
      if (id === active) mountReactPage(id);
      else unmountReactPage(id);
    });
  }

  function rerenderMountedReactPages() {
    Object.keys(_reactPages).forEach(function (id) {
      var rec = _reactPages[id];
      if (!rec || !rec.root || !rec.Component) return;
      try {
        rec.root.render(wrapReactTree(h(rec.Component, { pageId: id })));
      } catch (e) {
        if (window.console) console.error('[fd-antd] rerender failed:', id, e);
      }
    });
  }

  function registerReactPage(pageId, ReactComponent) {
    if (!pageId || !ReactComponent) {
      if (window.console) console.warn('[fd-antd] registerReactPage(pageId, Component) 参数无效');
      return;
    }
    var prev = _reactPages[pageId];
    if (prev && prev.root) unmountReactPage(pageId);
    _reactPages[pageId] = { Component: ReactComponent, root: null, host: null };
    if (_reactLayerReady) syncReactPages();
  }

  function hookSwitchPage() {
    if (typeof window.switchPage !== 'function') return false;
    if (window.switchPage.__fdAntdHooked) return true;
    var origSwitch = window.switchPage;
    window.switchPage = function () {
      var ret = origSwitch.apply(this, arguments);
      if (_reactLayerReady) syncReactPages();
      return ret;
    };
    window.switchPage.__fdAntdHooked = true;
    return true;
  }

  function hookFdLifecycle() {
    if (!window.FD) return;
    hookSwitchPage();
    if (typeof window.FD.suspend === 'function' && !window.FD.suspend.__fdAntdHooked) {
      var origSuspend = window.FD.suspend;
      window.FD.suspend = function () {
        unmountAllReactPages();
        return origSuspend.apply(this, arguments);
      };
      window.FD.suspend.__fdAntdHooked = true;
    }
    if (typeof window.FD.refreshCurrentPage === 'function' && !window.FD.refreshCurrentPage.__fdAntdHooked) {
      var origRefresh = window.FD.refreshCurrentPage;
      window.FD.refreshCurrentPage = function () {
        var page = resolveActivePage();
        unmountReactPage(page);
        var ret = origRefresh.apply(this, arguments);
        syncReactPages();
        return ret;
      };
      window.FD.refreshCurrentPage.__fdAntdHooked = true;
    }
  }

  function installFdSetter() {
    try {
      Object.defineProperty(window, 'FD', {
        configurable: true,
        enumerable: true,
        get: function () { return _fdValue; },
        set: function (v) {
          _fdValue = v;
          if (v && typeof v === 'object') {
            v.registerReactPage = registerReactPage;
            if (!v.antd) v.antd = FD_RUNTIME;
          }
          hookFdLifecycle();
        },
      });
      if (_fdValue && typeof _fdValue === 'object') {
        _fdValue.registerReactPage = registerReactPage;
        if (!_fdValue.antd) _fdValue.antd = FD_RUNTIME;
      }
    } catch (e) {
      if (window.console) console.warn('[fd-antd] FD setter 安装失败，将在 boot 时再挂 registerReactPage', e);
    }
  }

  function startReactPageLayer() {
    if (_reactLayerReady) {
      syncReactPages();
      return;
    }
    _reactLayerReady = true;
    window.addEventListener('hashchange', syncReactPages);
    var scope = document.querySelector('.fd-scope') || document;
    var pageMo = new MutationObserver(function (muts) {
      var dirty = muts.some(function (m) {
        var t = m.target;
        return t && t.classList && t.classList.contains('page');
      });
      if (dirty) syncReactPages();
    });
    pageMo.observe(scope, { subtree: true, attributes: true, attributeFilter: ['class'] });
    var thMo = new MutationObserver(function () {
      rerenderMountedReactPages();
      // 广播主题变更：控件级 antd root（jobs 筛选/总览顶部等页面自建 root）不在挂载层管理内，
      // 由各页面监听 fd-theme-change 自行重渲，保证 darkAlgorithm 联动。
      try {
        window.dispatchEvent(new CustomEvent('fd-theme-change'));
      } catch (err) { /* ignore */ }
    });
    thMo.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    hookFdLifecycle();
    hookSwitchPage();
    syncReactPages();
  }

  /* ---------- 启动 ---------- */
  function boot() {
    exposeRuntime();
    try {
      startReactPageLayer();
    } catch (e) { if (window.console) console.warn('[fd-antd] React 挂载层启动失败：', e); }
    try {
      upgradeShellSidebar();
    } catch (e) { if (window.console) console.warn('[fd-antd] shell 侧栏升级失败，已回退：', e); }
    // fin-data 导航由 FD.init 渲染，等其出现且 FD.NAV_ITEMS 可用后再升级
    if (!hookSwitchPage()) {
      waitFor(function () { return typeof window.switchPage === 'function'; }, function () {
        try { hookSwitchPage(); }
        catch (e) { if (window.console) console.warn('[fd-antd] switchPage hook 失败：', e); }
      }, 20);
    }
    waitFor(function () {
      var nav = document.getElementById('fd-sidebar-nav');
      return nav && nav.querySelector('.nav-cat') &&
             window.FD && window.FD.NAV_ITEMS && window.FD.NAV_ITEMS.length;
    }, function () {
      try { upgradeFdSidebar(); }
      catch (e) { if (window.console) console.warn('[fd-antd] fin-data 侧栏升级失败，已回退：', e); }
    }, 60);
    // 永续兜底：waitFor 窗口（18s）内若用户尚未切入 findata（懒初始化 nav-cats 未渲染），
    // 之后无论何时 FD.init 渲染出 nav-cats，都立即升级（一次性，成功后断开）。
    (function watchFdNav() {
      var watched = false;
      var obs = new MutationObserver(function () {
        var nav = document.getElementById('fd-sidebar-nav');
        if (!nav || nav.getAttribute('data-fd-antd')) { if (watched) { obs.disconnect(); } return; }
        if (nav.querySelector('.nav-cat') && window.FD && window.FD.NAV_ITEMS && window.FD.NAV_ITEMS.length) {
          watched = true;
          try { upgradeFdSidebar(); } catch (e) { if (window.console) console.warn('[fd-antd] fin-data 侧栏延迟升级失败：', e); }
          obs.disconnect();
        }
      });
      obs.observe(document.body, { childList: true, subtree: true });
    })();
  }

  installFdSetter();

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
