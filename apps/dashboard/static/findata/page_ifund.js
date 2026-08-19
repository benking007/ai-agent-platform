/**
 * iFund 页面 — 自 dashboard 顶层迁入 fin-data 面板（fd-scope 内）。
 *
 * 通过 window.FD.registerPage 注册为「基金」分类下的 ifund 子页，
 * 容器限定 fd-scope 内，保持动态 import('/ifund/assets/ifund-embed.js')
 * 挂载到 #ifund-root。生命周期由 fin-data 的 initPage/cleanupPage 管理。
 */
(function () {
  var mountHandle = null;
  var loadingPromise = null;
  var generation = 0;
  var stylesheet = null;

  function root() {
    if (window.FD && typeof window.FD.$ === 'function') {
      return window.FD.$('ifund-root');
    }
    var scope = document.querySelector('.fd-scope') || document;
    return scope.querySelector('#ifund-root');
  }

  function ensureStylesheet() {
    if (stylesheet && stylesheet.isConnected) return;
    stylesheet = document.createElement('link');
    stylesheet.rel = 'stylesheet';
    stylesheet.href = '/ifund/assets/ifund.css';
    stylesheet.dataset.ifundEmbed = 'true';
    document.head.appendChild(stylesheet);
  }

  function showError(container, err) {
    var error = document.createElement('div');
    error.style.cssText = 'color:#ff4d4f;padding:20px;';
    error.textContent = 'iFund 加载失败: ' + (err && err.message ? err.message : String(err));
    container.replaceChildren(error);
  }

  function mount(container) {
    if (!container || mountHandle || loadingPromise) return;

    var activeGeneration = ++generation;
    ensureStylesheet();
    container.innerHTML = '<div style="padding:20px;color:#999;">iFund 加载中…</div>';

    loadingPromise = import('/ifund/assets/ifund-embed.js')
      .then(function (mod) {
        if (activeGeneration !== generation) return;
        mountHandle = mod.mountIfundApp(container, {
          router: 'memory',
          basePath: '/ifund',
          initialPath: '/ifund',
        });
      })
      .catch(function (err) {
        if (activeGeneration === generation) showError(container, err);
      })
      .finally(function () {
        loadingPromise = null;
      });
  }

  function unmount() {
    generation += 1;
    if (mountHandle && typeof mountHandle.unmount === 'function') {
      mountHandle.unmount();
    }
    mountHandle = null;

    var container = root();
    if (container) container.innerHTML = '';

    if (stylesheet) stylesheet.remove();
    stylesheet = null;
  }

  window.FD.registerPage('ifund', function () {
    var container = root();
    if (!container) return null;

    mount(container);

    return function cleanupIfund() {
      unmount();
    };
  });
})();
