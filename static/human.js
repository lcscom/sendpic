/* SendPic — 사람 확인 (Cloudflare Turnstile)
   서버가 428 + X-SP-Challenge(사이트 키)로 답하면 확인 창을 띄우고, 통과하면 /api/human 이 30분짜리 쿠키를 줘요.
   자동화 브라우저(navigator.webdriver)는 요청마다 X-SP-Auto: 1 을 붙여 서버가 판단하게 해요. ES2017, 외부 의존 없음. */
(function () {
  "use strict";
  var T = function (s) { return window.T ? window.T(s) : s; };
  var auto = (function () { try { return navigator.webdriver === true; } catch (e) { return false; } })();
  var loading = null, busy = null;

  function loadScript() {
    if (window.turnstile) return Promise.resolve();
    if (loading) return loading;
    loading = new Promise(function (ok, bad) {
      var s = document.createElement("script");
      s.src = "https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit";
      s.async = true;
      s.onload = function () {
        if (window.turnstile && window.turnstile.render) return ok();
        loading = null; bad(new Error(T("사람 확인을 불러오지 못했어요. 연결을 확인하고 다시 해 주세요.")));
      };
      s.onerror = function () { loading = null; bad(new Error(T("사람 확인을 불러오지 못했어요. 연결을 확인하고 다시 해 주세요."))); };
      document.head.appendChild(s);
    });
    return loading;
  }

  function overlay() {
    var bg = document.createElement("div");
    bg.className = "hc-bg";
    bg.setAttribute("role", "dialog"); bg.setAttribute("aria-modal", "true"); bg.setAttribute("aria-labelledby", "hcTitle");
    bg.innerHTML = '<div class="hc-box"><h3 id="hcTitle"></h3><p class="hc-sub"></p><div class="hc-w"></div><p class="hc-err" role="alert"></p>' +
      '<button type="button" class="hc-x"></button></div>';
    bg.querySelector("h3").textContent = T("사람인지 확인할게요");
    bg.querySelector(".hc-sub").textContent = T("자동 프로그램이 번호를 맞히지 못하게 잠깐 확인해요. 보통 저절로 끝나요.");
    bg.querySelector(".hc-x").textContent = T("취소");
    document.body.appendChild(bg);
    return bg;
  }

  // 같은 때 여러 요청이 428 을 받아도 확인 창은 하나만
  function solve(sitekey) {
    if (busy) return busy;
    busy = loadScript().then(function () {
      return new Promise(function (ok, bad) {
        var bg = overlay(), wid = null, done = false;
        function close(err) {
          if (done) return; done = true;
          try { if (wid !== null) window.turnstile.remove(wid); } catch (e) { }
          if (bg.parentNode) bg.parentNode.removeChild(bg);
          if (err) bad(err); else ok();
        }
        bg.querySelector(".hc-x").onclick = function () { var e = new Error(T("사람 확인을 취소했어요.")); e.cancelled = true; close(e); };
        var lang = (document.documentElement.lang || "ko").slice(0, 2);
        try { wid = window.turnstile.render(bg.querySelector(".hc-w"), {
          sitekey: sitekey, theme: "auto", language: lang === "zh" ? "zh-cn" : lang, action: "sendpic",
          callback: function (token) {
            fetch("/api/human", { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ token: token }) })
              .then(function (r) { return r.json().catch(function () { return {}; }).then(function (j) { if (!r.ok) throw new Error(j.detail || T("사람 확인을 통과하지 못했어요. 다시 해 주세요.")); }); })
              .then(function () { close(); }, function (e) {
                bg.querySelector(".hc-err").textContent = e.message;
                try { window.turnstile.reset(wid); } catch (x) { }
              });
          },
          "error-callback": function () { bg.querySelector(".hc-err").textContent = T("사람 확인 중 문제가 생겼어요. 다시 해 주세요."); },
          "expired-callback": function () { try { window.turnstile.reset(wid); } catch (x) { } }
        });
        } catch (e) { bg.querySelector(".hc-err").textContent = T("사람 확인 중 문제가 생겼어요. 다시 해 주세요."); }
      });
    });
    var p = busy;
    p.then(function () { busy = null; }, function () { busy = null; });
    return p;
  }

  window.SPHuman = {
    headers: function (h) { h = h || {}; if (auto) h["X-SP-Auto"] = "1"; return h; },
    // fetch 응답이 사람 확인을 요구하면 사이트 키를, 아니면 "" 를 돌려줌
    challengeOf: function (r) { return r && r.status === 428 ? (r.headers.get("X-SP-Challenge") || "") : ""; },
    solve: solve
  };
})();
