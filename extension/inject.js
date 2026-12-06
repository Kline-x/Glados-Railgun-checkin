/**
 * inject.js —— 在页面主世界（MAIN world）执行
 *
 * 仅旁听官网页面自身发出的 /api/user/checkin 响应回执，供扩展后台读取签到结果。
 * 本脚本不构造、不伪造、不重放任何签到请求，也不篡改页面可见性属性。
 */
(function () {
  'use strict';

  if (window.__gcdInjected) return;
  window.__gcdInjected = true;

  window.__gcdResults = [];
  window.__gcdLast = null;

  function isCheckinAPI(url) {
    if (!url) return false;
    var s = String(url);
    return s.indexOf('/api/user/checkin') !== -1 && s.indexOf('/challenge') === -1;
  }

  function capture(payload) {
    try {
      if (!payload || typeof payload !== 'object') return;
      window.__gcdLast = payload;
      window.__gcdResults.push({ at: Date.now(), data: payload });
      if (window.__gcdResults.length > 20) window.__gcdResults.shift();
    } catch (e) { /* ignore */ }
  }

  // ---- 1. 旁听 XHR（官网 axios 底层走 XHR） ----
  try {
    var rawOpen = XMLHttpRequest.prototype.open;
    var rawSend = XMLHttpRequest.prototype.send;

    XMLHttpRequest.prototype.open = function (method, url) {
      try { this.__gcdUrl = url; } catch (e) { /* ignore */ }
      return rawOpen.apply(this, arguments);
    };

    XMLHttpRequest.prototype.send = function () {
      var url;
      try { url = this.__gcdUrl; } catch (e) { url = ''; }
      if (isCheckinAPI(url)) {
        try {
          this.addEventListener('load', function () {
            try {
              // responseType='json' 时 response 已经是对象；普通 XHR 才读 responseText。
              const data = this.response && typeof this.response === 'object'
                ? this.response
                : JSON.parse(this.responseText);
              capture(data);
            } catch (e) { /* 非 JSON */ }
          });
        } catch (e) { /* ignore */ }
      }
      return rawSend.apply(this, arguments);
    };
  } catch (e) { /* ignore */ }

  // ---- 2. 旁听 fetch（兜底） ----
  try {
    var rawFetch = window.fetch;
    if (typeof rawFetch === 'function') {
      window.fetch = function () {
        var arg = arguments[0];
        var url = typeof arg === 'string'
          ? arg
          : (arg && (arg.url || arg.href)) || '';
        var p = rawFetch.apply(this, arguments);
        if (isCheckinAPI(url) && p && typeof p.then === 'function') {
          p.then(function (resp) {
            try {
              resp.clone().json().then(capture).catch(function () { /* ignore */ });
            } catch (e) { /* ignore */ }
          }).catch(function () { /* ignore */ });
        }
        return p;
      };
    }
  } catch (e) { /* ignore */ }
})();
