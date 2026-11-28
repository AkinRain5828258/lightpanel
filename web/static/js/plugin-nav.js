/* 插件侧栏入口 + 插件卡片链接
   说明：老版本 app.js 没有插件页面入口，这个模块在不改动 app.js 的前提下补上：
   1) 在侧栏「插件」下面列出所有已安装插件，点击直接进入对应界面；
   2) 给插件卡片的标签行补一个「打开插件页」链接。
   自带 `page` 的插件用 /api/p/<id><page>，其余插件进面板自带的插件操作页。 */
(function () {
  'use strict';

  var FALLBACK_PAGE = { 'ip-guard': '/ui' };

  function pageOf(p) {
    return p.page || FALLBACK_PAGE[p.id] || '';
  }
  function targetOf(p) {
    var page = pageOf(p);
    return page
      ? '/api/p/' + encodeURIComponent(p.id) + page
      : '/static/plugin-ui.html?id=' + encodeURIComponent(p.id);
  }
  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function icon() {
    return '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7">'
      + '<path d="M12 3l7 3v6c0 5-3 8-7 9-4-1-7-4-7-9V6z"/><path d="M9 12l2 2 4-4"/></svg>';
  }

  function apiGet(path) {
    if (typeof api === 'function') return api(path);
    return fetch(path, { credentials: 'same-origin', cache: 'no-store' })
      .then(function (r) { return r.json(); });
  }

  function mountNav(plugins) {
    var nav = document.getElementById('nav');
    var anchor = nav && nav.querySelector('[data-view="plugins"]');
    if (!nav || !anchor) return;
    if (nav.querySelector('[data-plugin-nav]')) return;
    plugins.forEach(function (p) {
      if (!p || !p.id) return;
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.setAttribute('data-plugin-nav', p.id);
      btn.style.paddingLeft = '28px';
      btn.title = '打开「' + p.name + '」';
      btn.innerHTML = '<span class="ico">' + icon() + '</span>' + esc(p.name);
      if (!p.enabled || p.error) btn.style.opacity = '.55';
      btn.addEventListener('click', function () { location.href = targetOf(p); });
      anchor.insertAdjacentElement('afterend', btn);
      anchor = btn;
    });
  }

  function decorateCards(plugins) {
    var byId = {};
    plugins.forEach(function (p) { byId[p.id] = p; });
    Array.prototype.forEach.call(document.querySelectorAll('.plugin-card'), function (card) {
      var p = byId[card.getAttribute('data-id')];
      if (!p) return;
      var tags = card.querySelector('.plugin-tags');
      if (!tags || tags.querySelector('[data-plugin-open]')) return;
      var a = document.createElement('a');
      a.className = 'tag info';
      a.setAttribute('data-plugin-open', p.id);
      a.href = targetOf(p);
      a.target = '_blank';
      a.rel = 'noreferrer';
      a.textContent = '打开插件页';
      tags.appendChild(a);
    });
  }

  var cache = [];

  function boot() {
    apiGet('/api/plugins').then(function (data) {
      cache = (data && data.plugins) || [];
      mountNav(cache);
      decorateCards(cache);
    }).catch(function () { /* 未登录或接口不可用，保持原样 */ });

    var list = document.getElementById('pl-list');
    if (!list || typeof MutationObserver !== 'function') return;
    var timer = null;
    new MutationObserver(function () {
      if (timer) return;
      timer = setTimeout(function () {
        timer = null;
        if (cache.length) decorateCards(cache);
      }, 60);
    }).observe(list, { childList: true, subtree: true });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
