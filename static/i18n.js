/* SendPic 다국어 — 한국어 문장을 기준 키로 쓰고, 서버가 고른 언어의 사전(window.SP_DICT)으로 바꿈.
   T("파일 {n}개", {n: 3}) → en: "3 files"   ({n|file|files} 처럼 단수|복수 선택 가능)
   ES2017 까지만 사용 (iOS 15 Safari 호환) */
(function () {
  "use strict";
  var D = window.SP_DICT || {};
  var LANG = document.documentElement.getAttribute("lang") || "ko";
  function fill(s, v) {
    if (!v) return s;
    return s.replace(/\{(\w+)(?:\|([^|}]*)\|([^}]*))?\}/g, function (m, k, one, other) {
      if (!(k in v)) return m;
      if (one !== undefined) return +v[k] === 1 ? one : other;     // 단수|복수
      return v[k];
    });
  }
  function T(ko, v) { return fill(Object.prototype.hasOwnProperty.call(D, ko) ? D[ko] : ko, v); }
  window.T = T;
  window.LANG = LANG;

  // 날짜·시간: 각 언어의 형식으로 (ko 12월 21일 / en Dec 21 / ja·zh 12月21日 / es 21 dic)
  var dateFmt = null, timeFmt = null;
  try {
    dateFmt = new Intl.DateTimeFormat(LANG, { month: "short", day: "numeric" });
    timeFmt = new Intl.DateTimeFormat(LANG, { hour: "2-digit", minute: "2-digit", hour12: false });
  } catch (e) { }
  window.fmtDate = function (d) { return dateFmt ? dateFmt.format(d) : (d.getMonth() + 1) + "/" + d.getDate(); };
  window.fmtTime = function (d) {
    if (timeFmt) return timeFmt.format(d);
    var p = function (x) { return (x < 10 ? "0" : "") + x; };
    return p(d.getHours()) + ":" + p(d.getMinutes());
  };

  // 화면(HTML)에 박힌 한국어 문구 바꾸기: 글자·placeholder·aria-label·title·alt
  var ATTRS = ["placeholder", "aria-label", "title", "alt", "content"];
  function trText(s) {
    var t = s.trim();
    if (!t || !Object.prototype.hasOwnProperty.call(D, t)) return null;
    return s.replace(t, D[t]);
  }
  function translateDom(root) {
    if (LANG === "ko") return;
    var w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null, false), n, list = [];
    while ((n = w.nextNode())) list.push(n);
    list.forEach(function (node) {
      var p = node.parentNode && node.parentNode.nodeName;
      if (p === "SCRIPT" || p === "STYLE") return;
      var r = trText(node.nodeValue); if (r !== null) node.nodeValue = r;
    });
    var els = root.querySelectorAll ? root.querySelectorAll("[placeholder],[aria-label],[title],[alt],meta[name=description]") : [];
    for (var i = 0; i < els.length; i++) {
      ATTRS.forEach(function (a) {
        var v = els[i].getAttribute(a); if (v == null) return;
        var r = trText(v); if (r !== null) els[i].setAttribute(a, r);
      });
    }
    // 문장 안에 <b>·<a> 가 섞인 블록은 data-i18n 의 키로 통째로 바꿈 (HTML 허용 — 사전은 우리가 만든 것)
    var blocks = root.querySelectorAll ? root.querySelectorAll("[data-i18n]") : [];
    for (var j = 0; j < blocks.length; j++) {
      var k = blocks[j].getAttribute("data-i18n");
      if (Object.prototype.hasOwnProperty.call(D, k)) blocks[j].innerHTML = D[k];
    }
    if (document.title && D[document.title]) document.title = D[document.title];
  }
  window.translateDom = translateDom;
  translateDom(document.body || document.documentElement);

  // 언어 고르기: 쿠키에 저장하고 다시 불러옴 (서버도 같은 언어로 메시지를 보냄)
  window.setLang = function (l) {
    try { localStorage.setItem("sp_lang", l); } catch (e) { }
    document.cookie = "sp_lang=" + l + ";path=/;max-age=31536000;samesite=lax" + (location.protocol === "https:" ? ";secure" : "");
    if (l !== window.LANG) location.reload();   // 지금 언어를 다시 고르면 기억만 하고 새로고침은 안 함
  };
})();
