/* 初识化学子站：按需加载平台 AI 助手（懒加载，未启用时不出现按钮）。 */
(function () {
  'use strict';
  if (window.__CHEM_INTRO_AI_LOADER__) return;
  window.__CHEM_INTRO_AI_LOADER__ = true;

  var AI_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" ' +
    'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" ' +
    'aria-hidden="true" style="width:26px;height:26px">' +
    '<rect x="4" y="8" width="16" height="12" rx="3"></rect>' +
    '<path d="M12 4v4M8 14h.01M16 14h.01M9 18h6"></path></svg>';

  var assets = {
    css: ['/static/css/ai-chat.css', '/static/highlight/github.min.css'],
    js: ['/static/js/dompurify/purify.min.js', '/static/js/ai-chat.js']
  };
  var loading = false;
  var loaded = false;

  function loadAsset(url, isCss) {
    return new Promise(function (resolve) {
      var el = document.createElement(isCss ? 'link' : 'script');
      if (isCss) {
        el.rel = 'stylesheet';
        el.href = url;
      } else {
        el.src = url;
        el.defer = true;
      }
      el.onload = function () { resolve(true); };
      el.onerror = function () { resolve(false); };
      document.head.appendChild(el);
    });
  }

  function openRealFab(btn) {
    var tries = 0;
    var timer = setInterval(function () {
      var fab = document.getElementById('aiFab');
      if (fab) {
        clearInterval(timer);
        btn.style.display = 'none';
        fab.click();
      } else if (++tries >= 80) {
        clearInterval(timer);
        btn.style.display = 'none';
      }
    }, 100);
  }

  function createLauncher() {
    if (document.getElementById('chemIntroAiFab')) return;
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'chemIntroAiFab';
    btn.className = 'ai-fab-lazy';
    btn.setAttribute('aria-label', '打开 AI 学习助手');
    btn.title = 'AI 助手';
    btn.innerHTML = AI_SVG;
    btn.style.cssText = 'position:fixed;right:24px;bottom:84px;z-index:9998;' +
      'width:56px;height:56px;border-radius:50%;border:3px solid #fff;' +
      'padding:0;color:#fff;background:linear-gradient(135deg,#4338ca,#6d28d9);' +
      'box-shadow:0 0 0 2px rgba(15,23,42,.35),0 8px 24px rgba(15,23,42,.45);' +
      'display:flex;align-items:center;justify-content:center;cursor:pointer;';

    btn.addEventListener('click', function () {
      if (loaded) {
        var fab = document.getElementById('aiFab');
        if (fab) fab.click();
        return;
      }
      if (loading) return;
      loading = true;
      btn.disabled = true;
      Promise.all(assets.css.map(function (u) { return loadAsset(u, true); }))
        .then(function () {
          return Promise.all(assets.js.map(function (u) { return loadAsset(u, false); }));
        })
        .then(function (results) {
          loading = false;
          btn.disabled = false;
          if (!results || results[results.length - 1] === false) return;
          loaded = true;
          openRealFab(btn);
        });
    });
    document.body.appendChild(btn);

    var style = document.createElement('style');
    style.textContent = '#aiFab,.ai-fab-lazy{bottom:84px!important}' +
      '@media(max-width:600px){#aiFab,.ai-fab-lazy{right:16px!important;bottom:78px!important}}';
    document.head.appendChild(style);
  }

  fetch('/api/ai/status', { credentials: 'same-origin' })
    .then(function (r) { return r.json(); })
    .then(function (d) {
      if (!d || !d.enabled || !d.logged_in) return;
      createLauncher();
    })
    .catch(function () {});
})();
