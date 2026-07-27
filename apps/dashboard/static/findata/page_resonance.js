/**
 * fin-data 国家队监控（Resonance）页面 — 原生挂载 React 子模块
 */
(function () {
  var ASSET_VERSION = '20260727a';
  var CSS_URL = '/resonance/assets/resonance.css?v=' + ASSET_VERSION;
  var MODULE_URL = '/resonance/assets/resonance-embed.js?v=' + ASSET_VERSION;
  var modulePromise = null;
  var mountHandle = null;
  var loadSeq = 0;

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

  window.FD.registerPage('resonance', function () {
    var container = root();
    if (!container) return null;

    var seq = ++loadSeq;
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
      })
      .catch(function (err) {
        if (seq !== loadSeq || !container.isConnected) return;
        console.error('[fin-data] resonance load error:', err);
        setError(container, err);
      });

    return function cleanupResonance() {
      loadSeq += 1;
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
