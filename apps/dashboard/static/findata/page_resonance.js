/**
 * fin-data 国家队监控（Resonance）页面 — 原生挂载 React 子模块
 */
(function () {
  var ASSET_VERSION = '20260728b';
  var REFRESH_INTERVAL_MS = 60 * 1000;
  var CSS_URL = '/resonance/assets/resonance.css?v=' + ASSET_VERSION;
  var MODULE_URL = '/resonance/assets/resonance-embed.js?v=' + ASSET_VERSION;
  var modulePromise = null;
  var mountHandle = null;
  var loadSeq = 0;
  var refreshTimer = null;
  var refreshSeq = 0;

  function root() {
    if (window.FD && typeof window.FD.$ === 'function') {
      return window.FD.$('resonance-root');
    }
    var scope = document.querySelector('.fd-scope') || document;
    return scope.querySelector('#resonance-root');
  }

  function ensureCss() {
    if (document.querySelector('link[data-resonance-css="true"]')) return;
    var link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = CSS_URL;
    link.dataset.resonanceCss = 'true';
    document.head.appendChild(link);
  }

  function loadModule() {
    if (!modulePromise) {
      modulePromise = import(MODULE_URL).catch(function (err) {
        modulePromise = null;
        throw err;
      });
    }
    return modulePromise;
  }

  function setLoading(container) {
    container.innerHTML = '';
    var loading = document.createElement('div');
    loading.className = 'state-loading';
    loading.innerHTML = '<span class="spinner"></span><span>加载国家队监控...</span>';
    container.appendChild(loading);
  }

  function setError(container, err) {
    container.innerHTML = '';
    var error = document.createElement('div');
    error.className = 'state-error';
    error.textContent = '国家队监控加载失败：' + (err && err.message ? err.message : 'unknown error');
    container.appendChild(error);
  }

  function clearRefreshTimer() {
    if (refreshTimer !== null) {
      window.clearTimeout(refreshTimer);
      refreshTimer = null;
    }
  }

  function stopAutoRefresh() {
    refreshSeq += 1;
    clearRefreshTimer();
  }

  function scheduleAutoRefresh(delay, seq) {
    if (seq !== refreshSeq || !mountHandle || typeof mountHandle.refresh !== 'function') return;
    clearRefreshTimer();
    refreshTimer = window.setTimeout(function () {
      runAutoRefresh(seq);
    }, delay);
  }

  function runAutoRefresh(seq) {
    refreshTimer = null;
    if (seq !== refreshSeq || !mountHandle || typeof mountHandle.refresh !== 'function') return;

    Promise.resolve(mountHandle.refresh())
      .catch(function (err) {
        console.warn('[fin-data] resonance refresh error:', err);
      })
      .finally(function () {
        scheduleAutoRefresh(REFRESH_INTERVAL_MS, seq);
      });
  }

  function startAutoRefresh() {
    stopAutoRefresh();
    refreshSeq += 1;
    scheduleAutoRefresh(0, refreshSeq);
  }

  window.FD.registerPage('resonance', function () {
    var container = root();
    if (!container) return null;

    var seq = ++loadSeq;
    stopAutoRefresh();
    setLoading(container);
    ensureCss();

    loadModule()
      .then(function (mod) {
        if (seq !== loadSeq || !container.isConnected) return;
        if (!mod || typeof mod.mountResonanceApp !== 'function') {
          throw new Error('mountResonanceApp export not found');
        }
        container.innerHTML = '';
        mountHandle = mod.mountResonanceApp(container, {
          router: 'memory',
          initialPath: '/resonance',
        });
        startAutoRefresh();
      })
      .catch(function (err) {
        if (seq !== loadSeq || !container.isConnected) return;
        console.error('[fin-data] resonance load error:', err);
        setError(container, err);
      });

    return function cleanupResonance() {
      loadSeq += 1;
      stopAutoRefresh();
      if (mountHandle && typeof mountHandle.unmount === 'function') {
        mountHandle.unmount();
      }
      mountHandle = null;
      if (container.isConnected) {
        container.innerHTML = '';
      }
    };
  });
})();
