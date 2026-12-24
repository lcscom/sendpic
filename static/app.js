/* SendPic 클라이언트 — iOS 15 Safari(아이폰 6s) / Android 10 Chrome(픽셀 1) 이상 호환
   ES2017까지만 사용: optional chaining(?.) / nullish(??) / Blob.arrayBuffer 미사용 */
(function () {
  "use strict";
  var C = window.SP || {}, BASE = C.base, PIN_TTL = C.pinTtl || 30;
  var P2P_MAX = 1024 * 1024 * 1024;  // 직접 전송은 받는 기기 메모리에 모으므로 1GB까지
  var CHUNK = 8 * 1024 * 1024;        // 서버가 정해 주는 조각 크기의 기본값 (Cloudflare 100MB 제한 이하)
  var IS_MOBILE = /iPhone|iPad|iPod|Android/.test(navigator.userAgent) || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);
  var P2P_IN_MAX = IS_MOBILE ? (navigator.deviceMemory >= 6 ? 700 : 300) * 1024 * 1024 : P2P_MAX;
  var PAR_MAX = IS_MOBILE ? 4 : 6;    // 동시에 올리는 조각 수 상한 (휴대폰은 메모리 고려)
  var PAR_START = IS_MOBILE ? 2 : 3;
  // 파일 크기별 조각 크기: 큰 파일일수록 크게 (요청 수·왕복 감소). 휴대폰은 메모리를 고려해 8MB까지
  function chunkSizeFor(n) {
    var MB = 1024 * 1024;
    if (n < 64 * MB) return 4 * MB;
    if (IS_MOBILE || n < 256 * MB) return 8 * MB;
    if (n < 1024 * MB) return 16 * MB;
    return 32 * MB;
  }
  // 이어 올리기용 파일 지문 (이름·경로·크기·수정 시각·조각 크기) — cyrb53 해시
  function fingerprint(file, path, cs) {
    var str = [path || file.name, file.size, file.lastModified || 0, cs].join("|"), h1 = 0xdeadbeef, h2 = 0x41c6ce57;
    for (var i = 0; i < str.length; i++) {
      var ch = str.charCodeAt(i);
      h1 = Math.imul(h1 ^ ch, 2654435761); h2 = Math.imul(h2 ^ ch, 1597334677);
    }
    h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909);
    h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909);
    return "f" + (h2 >>> 0).toString(16) + (h1 >>> 0).toString(16);
  }
  var DC_PIECE = 16 * 1024;           // WebRTC 메시지 기본 크기 (구형 Safari 호환)
  var DC_HIGH = 8 * 1024 * 1024, DC_LOW = 2 * 1024 * 1024;   // 보내기 버퍼: 8MB 차면 멈추고 2MB 까지 비면 다시 (고지연 핫스팟에서도 파이프를 채움)
  var ICE = [{ urls: ["stun:stun.cloudflare.com:3478", "stun:stun.l.google.com:19302"] }];
  var HAS_RTC = typeof window.RTCPeerConnection === "function";

  // ---------------------------------------------------------- 유틸
  function $(id) { return document.getElementById(id); }
  function show(el, on) { el.classList[on ? "remove" : "add"]("hide"); }
  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function size(n) {
    if (n < 1024) return n + "B";
    var u = ["KB", "MB", "GB", "TB"], i = -1;
    do { n /= 1024; i++; } while (n >= 1024 && i < u.length - 1);
    return (n >= 100 ? n.toFixed(0) : n.toFixed(1)) + u[i];
  }
  function until(ts) {
    var d = new Date(ts * 1000), now = new Date();
    if (d.toDateString() === now.toDateString()) return T("오늘 {t}까지", { t: fmtTime(d) });
    return T("{d} {t}까지", { d: fmtDate(d), t: fmtTime(d) });
  }
  function ext(name) {
    var m = /\.([A-Za-z0-9]{1,5})$/.exec(name);
    return m ? m[1] : "file";
  }
  // 파일 종류별 색 아이콘 (문서·표·발표·PDF·압축·사진·영상·음악·코드·텍스트)
  var EXT_KIND = { pdf: "pdf", doc: "doc", docx: "doc", hwp: "doc", hwpx: "doc", pages: "doc", rtf: "doc",
    xls: "sheet", xlsx: "sheet", csv: "sheet", numbers: "sheet", ppt: "slide", pptx: "slide", key: "slide",
    zip: "zip", rar: "zip", "7z": "zip", gz: "zip", tar: "zip", dmg: "zip", apk: "zip", exe: "zip",
    jpg: "img", jpeg: "img", png: "img", gif: "img", webp: "img", heic: "img", heif: "img", bmp: "img", svg: "img",
    mp4: "vid", mov: "vid", m4v: "vid", avi: "vid", mkv: "vid", webm: "vid", mp3: "aud", m4a: "aud", wav: "aud", flac: "aud", aac: "aud",
    txt: "txt", md: "txt", json: "code", js: "code", py: "code", html: "code", css: "code", xml: "code", sql: "code", sh: "code" };
  function extTag(name, label) {
    var e = ext(name).toLowerCase();
    return '<span class="ext k-' + (EXT_KIND[e] || "etc") + '">' + esc(label != null ? label : e) + "</span>";
  }
  var toastT;
  // 토스트: 성공(ok)·주의(warn)는 앞에 작은 표시, 그 밖은 글자만
  function netBand() { show($("offline"), navigator.onLine === false); }
  window.addEventListener("online", function () { netBand(); toast(T("다시 연결됐어요"), "ok"); });
  window.addEventListener("offline", netBand);
  netBand();
  function toast(msg, kind) {
    var t = $("toast"); t.textContent = msg; t.className = "toast" + (kind ? " " + kind : ""); show(t, true);
    clearTimeout(toastT); toastT = setTimeout(function () { show(t, false); }, 2600);
  }
  // 응답이 영영 오지 않는 요청(죽은 모바일 연결)은 끊고 실패로 처리 → 재시도할 수 있게
  function within(ms, ac, p) {
    return new Promise(function (resolve, reject) {
      var t = setTimeout(function () { reject(new Error(T("서버가 응답하지 않아요. 잠시 뒤 다시 시도하세요."))); if (ac) try { ac.abort(); } catch (x) { } }, ms);
      p.then(function (r) { clearTimeout(t); resolve(r); }, function (e) { clearTimeout(t); reject(e && e.name === "TypeError" ? new Error(T("인터넷 연결을 확인하세요.")) : e); });
    });
  }
  function api(method, url, body, retried) {
    var H = window.SPHuman, ac = window.AbortController ? new AbortController() : null;
    return within(60000, ac, fetch(url, {
      method: method, credentials: "same-origin", signal: ac ? ac.signal : undefined,
      headers: H ? H.headers(body ? { "Content-Type": "application/json" } : {}) : (body ? { "Content-Type": "application/json" } : {}),
      body: body ? JSON.stringify(body) : undefined
    })).then(function (r) {
      // 봇 감지: 서버가 사람 확인을 요구하면 확인 창 → 통과 뒤 같은 요청을 한 번 더
      var key = H && !retried ? H.challengeOf(r) : "";
      if (key) return H.solve(key).then(function () { return api(method, url, body, true); });
      return r.text().then(function (t) {
        var j = {}; try { j = t ? JSON.parse(t) : {}; } catch (e) { }
        if (!r.ok) { var e = new Error(j.detail || T("요청을 처리하지 못했어요 ({code})", { code: r.status })); e.status = r.status; throw e; }
        return j;
      });
    });
  }
  // 꼭 성공해야 하는 요청(업로드 완료 등): 망이 끊기면(fetch 실패·5xx·429) 다시 연결될 때까지 지수 백오프+지터로 재시도
  function apiRetry(method, url, body, onWait) {
    var n = 0;
    return new Promise(function (resolve, reject) {
      function go() {
        api(method, url, body).then(resolve, function (e) {
          var transient = !e.status || e.status >= 500 || e.status === 429 || e.status === 408;
          if (!transient || n >= 40) return reject(e);
          n++; if (onWait) onWait(n);
          var wait = Math.min(30000, 800 * Math.pow(2, Math.min(n, 6))) * (0.5 + Math.random() * 0.5), t = null;
          function again() { window.removeEventListener("online", again); clearTimeout(t); go(); }
          window.addEventListener("online", again);   // 다시 연결되면 기다리지 않고 바로
          t = setTimeout(again, wait);
        });
      }
      go();
    });
  }
  function copyText(t) {
    function fallback() {
      var ta = document.createElement("textarea");
      ta.value = t; ta.setAttribute("readonly", ""); ta.style.position = "fixed"; ta.style.top = "-1000px";
      document.body.appendChild(ta); ta.select(); ta.setSelectionRange(0, t.length);
      var ok = false; try { ok = document.execCommand("copy"); } catch (e) { }
      document.body.removeChild(ta);
      if (ok) toast(T("링크를 복사했어요"), "ok"); else window.prompt(T("링크를 복사하세요"), t);
    }
    if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(t).then(function () { toast(T("링크를 복사했어요"), "ok"); }, fallback);
    else fallback();
  }
  function deviceName() {
    var ua = navigator.userAgent;
    if (/iPad/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1)) return "iPad";
    if (/iPhone|iPod/.test(ua)) return "iPhone";
    if (/Android/.test(ua)) return /Mobile/.test(ua) ? "Android" : "Tablet";
    if (/Mac/.test(ua)) return "Mac";
    if (/Windows/.test(ua)) return "PC";
    return "Device";
  }
  var ICONS = {
    phone: '<svg viewBox="0 0 24 24"><rect x="7" y="2.5" width="10" height="19" rx="2.5"/><path d="M11 18.5h2"/></svg>',
    desk: '<svg viewBox="0 0 24 24"><rect x="3" y="4.5" width="18" height="12" rx="2"/><path d="M8 20h8M12 16.5V20"/></svg>'
  };
  function saveBlob(blob, name) {
    var url = URL.createObjectURL(blob), a = document.createElement("a");
    a.href = url; a.download = name; a.rel = "noopener";
    document.body.appendChild(a); a.click(); document.body.removeChild(a);
    setTimeout(function () { URL.revokeObjectURL(url); }, 60000);
  }
  function canShareFile(f) { try { return !!(navigator.canShare && navigator.canShare({ files: [f] })); } catch (e) { return false; } }
  var wakeLock = null;
  function keepAwake(on) {
    try {
      if (on && navigator.wakeLock && !wakeLock) navigator.wakeLock.request("screen").then(function (w) { wakeLock = w; }, function () { });
      if (!on && wakeLock) { wakeLock.release(); wakeLock = null; }
    } catch (e) { }
  }
  function sleep(ms) { return new Promise(function (r) { setTimeout(r, ms); }); }
  function closest(el, sel) {
    while (el && el.nodeType === 1) { if (el.matches ? el.matches(sel) : el.webkitMatchesSelector(sel)) return el; el = el.parentNode; }
    return null;
  }

  // ---------------------------------------------------------- 시트
  function openSheet(html) { $("sheet").onclick = null; $("sheet").innerHTML = html; show($("sheet"), true); show($("sheetBg"), true); }
  function closeSheet() { show($("sheet"), false); show($("sheetBg"), false); }
  $("sheetBg").addEventListener("click", function () { if (!p2pActive) closeSheet(); });

  // ---------------------------------------------------------- 로그인 상태
  var me = null;
  // 로그인 수단: 관리자가 켠 것만 (카카오·구글)
  show($("googleLogin"), !!C.google);
  if (C.kakao === false) show(document.querySelector("#sendLogin .btn.kakao"), false);

  // ---------------------------------------------------------- 앱으로 설치 (안드로이드: 설치 창, 아이폰: 홈 화면에 추가 안내)
  var STANDALONE = (window.matchMedia && matchMedia("(display-mode: standalone)").matches) || navigator.standalone === true;
  var IOS_SAFARI = /iPhone|iPad|iPod/.test(navigator.userAgent) && !/CriOS|FxiOS|EdgiOS|KAKAOTALK|NAVER|Instagram|FBAN/.test(navigator.userAgent);
  var installEvt = null;
  window.addEventListener("beforeinstallprompt", function (e) { e.preventDefault(); installEvt = e; installRefresh(); });
  window.addEventListener("appinstalled", function () { installEvt = null; installRefresh(); toast(T("홈 화면에 추가했어요"), "ok"); });
  function canInstall() { return !STANDALONE && (!!installEvt || IOS_SAFARI); }
  function installRefresh() {
    var on = canInstall(), els = document.querySelectorAll(".install-lnk, #mInstall");
    for (var i = 0; i < els.length; i++) show(els[i], on);
  }
  function installGo() {
    acctMenu(false);
    if (installEvt) { installEvt.prompt(); installEvt.userChoice.then(function () { installEvt = null; installRefresh(); }); return; }
    openSheet("<h3>" + T("홈 화면에 추가하기") + '</h3><p class="sub">' + T("아이폰은 홈 화면에 추가한 SendPic에서 받기 알림을 받을 수 있어요 (iOS 16.4 이상).") + "</p>" +
      '<ol class="steps"><li><span class="st-i"><svg viewBox="0 0 20 20" aria-hidden="true"><path d="M10 12V3M6.5 6.5 10 3l3.5 3.5M5 9H4v8h12V9h-1" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg></span>' +
      T("사파리 아래쪽의 공유 버튼을 눌러요") + "</li><li><span class=\"st-i\">＋</span>" + T("'홈 화면에 추가'를 골라요") + "</li><li><span class=\"st-i\"><svg viewBox=\"0 0 32 32\" aria-hidden=\"true\"><rect width=\"32\" height=\"32\" rx=\"9\" fill=\"#3346E8\"/><path d=\"M9 16.5 22 10l-4.2 13-3-5.3z\" fill=\"#fff\"/></svg></span>" +
      T("홈 화면의 SendPic 으로 열어요") + "</li></ol>" + '<div class="row"><button class="btn ghost" id="insClose">' + T("닫기") + "</button></div>");
    $("insClose").onclick = closeSheet;
  }
  document.addEventListener("click", function (e) { if (closest(e.target, ".install-lnk") || closest(e.target, "#mInstall")) installGo(); });
  installRefresh();
  function acctMenu(open) {
    var m = $("acctMenu"), b = $("acctBtn"); if (!m) return;
    show(m, open); b.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) { var f = m.querySelector("button,a"); if (f) f.focus(); }
  }
  document.addEventListener("click", function (e) { var m = $("acctMenu"); if (m && !m.contains(e.target)) acctMenu(false); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && $("acctMenu") && $("acctMenu").className.indexOf("hide") < 0) { acctMenu(false); $("acctBtn").focus(); } });
  function loadMe() {
    return api("GET", "/api/me").then(function (r) {
      me = r.user;
      var acc = $("account");
      if (me) {
        var picksTxt = T("{n}픽", { n: me.picks || 0 }), nick = me.nickname || "";
        acc.innerHTML = '<button class="pick-chip" id="pickChip" aria-label="' + picksTxt + ", " + T("충전하기") + '">' + picksTxt + "</button>" +
          '<button class="avatar" id="acctBtn" aria-haspopup="menu" aria-expanded="false" aria-controls="acctMenu" aria-label="' + esc(T("계정 메뉴")) + '">' +
          (me.image ? '<img src="' + esc(me.image) + '" alt="">' : "<span>" + esc((nick.trim()[0] || "S").toUpperCase()) + "</span>") + "</button>" +
          '<div class="menu hide" id="acctMenu" role="menu"><div class="menu-h"><b>' + esc(nick) + "</b><span>" + picksTxt + "</span></div>" +
          '<button role="menuitem" id="mPicks">' + T("픽 충전") + "</button>" +
          '<button role="menuitem" id="mInstall" class="hide">' + T("앱으로 설치") + "</button>" +
          '<button role="menuitem" id="mReq">' + T("파일 요청 링크") + "</button>" +
          '<button role="menuitem" id="mStore">' + T("내 저장소") + "</button>" +
          '<button role="menuitem" id="mCli">' + T("터미널에서 보내기") + "</button>" +
          (me.admin ? '<a role="menuitem" href="/admin">' + T("관리") + "</a>" : "") +
          '<button role="menuitem" id="logout">' + T("로그아웃") + "</button>" +
          '<button role="menuitem" id="mLeave" class="m-quiet">' + T("회원 탈퇴") + "</button></div>";
        $("mLeave").onclick = function () { acctMenu(false); openLeave(); };
        $("logout").onclick = function () { api("POST", "/auth/logout").then(function () { location.href = "/"; }); };
        $("pickChip").onclick = function () { openPicks(); };
        $("mPicks").onclick = function () { acctMenu(false); openPicks(); };
        $("mStore").onclick = function () { acctMenu(false); openStore(); };
        $("mReq").onclick = function () { acctMenu(false); openRequests(); };
        $("mCli").onclick = function () { acctMenu(false); openCli(); };
        installRefresh();
        $("acctBtn").onclick = function (e) { e.stopPropagation(); acctMenu($("acctMenu").className.indexOf("hide") >= 0); };
      } else acc.innerHTML = "";
      homePaint(!!me);
    }).catch(function () { homePaint(false); });
  }

  // ---------------------------------------------------------- 탭
  // 홈은 한 화면: 로그인 전 = 로그인 + 번호 칸, 로그인 후 = 파일·텍스트 + (접힌) 번호로 받기 + 내 전송
  function homePaint(on) {
    show($("sendLogin"), !on); show($("sendReady"), on); show($("recvT"), on);
    recvOpen(!on || $("recvT").getAttribute("aria-expanded") === "true");
    renderPeers(); optSum();
    if (on) loadMine(); else show(MINE, false);
  }
  var MINE = document.querySelector('.pane[data-pane="mine"]');
  function recvOpen(on) {
    show($("recvPane"), on);
    $("recvT").setAttribute("aria-expanded", on ? "true" : "false");
    if (on) recentPaint();
  }
  $("recvT").onclick = function () {
    var on = this.getAttribute("aria-expanded") !== "true";
    recvOpen(on); if (on) $("pinInput").focus();
  };
  function goTo(el) { setTimeout(function () { if (el && el.scrollIntoView) el.scrollIntoView({ block: "start", behavior: "smooth" }); }, 60); }
  function setTab(name) {
    if (name === "recv") { recvOpen(true); setTimeout(function () { $("pinInput").focus(); }, 50); }
    else if (name === "mine") { mineOpen(true); goTo(MINE); }
  }
  // 보내기 옵션: 평소에는 접어 두고, 바꾼 것만 한 줄로 보여 줌
  function optOpen(on) { show($("optBox"), on); $("optT").setAttribute("aria-expanded", on ? "true" : "false"); }
  $("optT").onclick = function () { optOpen(this.getAttribute("aria-expanded") !== "true"); };
  function optSum() {
    var a = [], f = function (n) { var b = document.querySelector('#optBox .seg[data-name="' + n + '"] .on'); return b ? b.textContent : ""; };
    a.push(T("{t} 보관", { t: f("ttl") }));
    if (opts.dl) a.push(T("{n}번", { n: opts.dl }));
    if (opts.photo) a.push(f("photo"));
    if ($("pwSwitch").getAttribute("aria-checked") === "true") a.push(T("비밀번호"));
    if (oneOpt()) a.push(T("한 기기에서만"));
    if (noteOpt()) a.push(T("메모"));
    $("optSum").textContent = a.join(", ");
  }
  $("optBox").addEventListener("click", optSum);
  $("noteInput").addEventListener("input", optSum);

  // 옵션 세그먼트
  var opts = { ttl: 604800, dl: 0 };
  $("oneSwitch").onclick = function () {
    var on = this.getAttribute("aria-checked") !== "true";
    this.setAttribute("aria-checked", on ? "true" : "false"); show($("oneNote"), on);
  };
  function oneOpt() { return $("oneSwitch").getAttribute("aria-checked") === "true"; }
  $("pwSwitch").onclick = function () {
    var on = this.getAttribute("aria-checked") !== "true";
    this.setAttribute("aria-checked", on ? "true" : "false");
    show($("pwInput"), on); if (on) $("pwInput").focus(); else $("pwInput").value = "";
  };
  function noteOpt() { return ($("noteInput").value || "").trim(); }
  // 비밀번호를 켰는데 4자 미만이면 보내기 전에 막음 (false 반환)
  function pwOpt() {
    if ($("pwSwitch").getAttribute("aria-checked") !== "true") return "";
    var v = $("pwInput").value;
    if (v.length < 4) { toast(T("비밀번호를 4자 이상 넣으세요"), "warn"); optOpen(true); $("pwInput").focus(); return false; }
    return v;
  }
  var segs = document.querySelectorAll(".seg");
  for (var si = 0; si < segs.length; si++) {
    segs[si].addEventListener("click", function (e) {
      var b = closest(e.target, "button"); if (!b) return;
      var bs = this.querySelectorAll("button");
      for (var k = 0; k < bs.length; k++) bs[k].classList.remove("on");
      b.classList.add("on"); opts[this.getAttribute("data-name")] = +b.getAttribute("data-v");
      if (this.getAttribute("data-name") === "photo") { try { localStorage.setItem("sp_photo", b.getAttribute("data-v")); } catch (x) { } }
    });
  }

  // 썸네일을 못 불러오면 확장자 글자로 바꿔 보여 줌 (인라인 onerror 대신 — CSP 가 인라인 핸들러를 막아요)
  document.addEventListener("error", function (e) {
    var im = e.target; if (!im || im.tagName !== "IMG" || !im.getAttribute("data-fb")) return;
    var x = im.getAttribute("data-ext") || "", kind = im.getAttribute("data-fb"), p = im.parentNode; if (!p) return;
    if (kind === "ph") { var sp = document.createElement("span"); sp.className = "ph"; sp.textContent = x; p.replaceChild(sp, im); }
    else { p.className = "ext"; p.textContent = x; }
  }, true);

  // ---------------------------------------------------------- 라우팅
  var rm = location.pathname.match(/^\/r\/([A-Za-z0-9_-]{16,40})\/?$/);
  var RECV_TID = rm ? rm[1] : null;
  var err = (location.search.match(/[?&]e=(\w+)/) || [])[1];
  var ERRS = {
    pin: T("번호가 맞지 않거나 {s}초가 지났어요. 지금 화면의 번호를 넣으세요.", { s: PIN_TTL }),
    limit: T("번호를 너무 많이 틀렸어요. 10분 뒤에 다시 넣으세요."),
    login: T("카카오 로그인을 마치지 못했어요. 다시 로그인하세요."),
    denied: T("이 카카오 계정은 보내기 권한이 없어요."),
    blocked: T("이용이 제한된 계정이에요. 문의처로 연락해 주세요."),
    nokakao: T("카카오 로그인이 아직 준비되지 않았어요. 잠시 뒤 다시 해 주세요."),
    nogoogle: T("구글 로그인이 아직 준비되지 않았어요. 잠시 뒤 다시 해 주세요."),
    bot: T("자동화 도구로 보이는 요청은 받지 않아요."),
    share: T("공유한 항목을 받지 못했어요. SendPic을 한 번 연 뒤 다시 공유하세요.")
  };

  try { localStorage.removeItem("sp_theme"); sessionStorage.removeItem("sp_theme_rand"); } catch (e) { }   // 예전 테마 선택 정리
  // 언어 고르기 (이름은 각 언어로 — 번역하지 않음)
  var LANG_NAMES = [["ko", "한국어"], ["en", "English"], ["zh", "简体中文"], ["ja", "日本語"], ["es", "Español"]];
  [].forEach.call(document.querySelectorAll(".lang-pick"), function (box) {
    var sel = document.createElement("select");
    sel.className = "lang-sel"; sel.setAttribute("aria-label", "Language");
    LANG_NAMES.forEach(function (l) { var o = document.createElement("option"); o.value = l[0]; o.textContent = l[1]; if (l[0] === LANG) o.selected = true; sel.appendChild(o); });
    sel.onchange = function () { setLang(sel.value); };
    box.appendChild(sel);
  });
  optSum();
  loadMe().then(function () { if (me && /[?&]tab=mine/.test(location.search)) { setTab("mine"); history.replaceState(null, "", "/"); } });
  if (RECV_TID) { show($("home"), false); show($("receive"), true); loadReceive(); }
  else if (C.upreq) reqBoot(C.upreq);
  else if (err) {
    if (err === "pin" || err === "limit") setTab("recv");
    // 카카오 로그인 실패: 카카오 오류 코드(KOE…)를 함께 보여 줌 → 관리자가 연동 화면에서 원인 확인
    var kc = err === "login" ? (location.search.match(/[?&]c=([\w-]+)/) || [])[1] : "";
    var msg = ERRS[err] || T("문제가 생겼어요. 다시 시도하세요.");
    if (kc && kc !== "state" && kc !== "KOE320" && kc !== "access_denied") msg = T("카카오 로그인 설정에 문제가 있어요 ({code}). 관리자에게 알려 주세요.", { code: kc });
    toast(msg, "warn"); history.replaceState(null, "", "/");
  }
  else if (location.hash === "#recv") setTab("recv");
  else if (location.hash === "#leave") loadMe().then(function () { setTab("send"); if (me) openLeave(); });   // 개인정보처리방침에서 바로 (로그인 전이면 로그인 화면)
  else if (location.hash === "#mine") loadMe().then(function () { setTab(me ? "mine" : "send"); });

  // ---------------------------------------------------------- 받기: 번호 입력
  var pinInput = $("pinInput"), cells = $("cells").children, redeeming = false;
  function paintCells() {
    var v = pinInput.value, focused = document.activeElement === pinInput;
    for (var i = 0; i < 6; i++) {
      cells[i].textContent = v.charAt(i);
      cells[i].className = focused && i === Math.min(v.length, 5) ? "cur" : "";
    }
  }
  pinInput.addEventListener("input", function () {
    var v = pinInput.value.replace(/\D/g, "").slice(0, 6);
    if (v !== pinInput.value) pinInput.value = v;
    $("cells").classList.remove("err"); paintCells();
    if (v.length === 6) redeem(v);
  });
  // 카톡 등에서 복사한 번호(문장 속 6자리여도)를 한 번에 넣기 — 클립보드 읽기를 지원하는 브라우저에서만
  if (navigator.clipboard && navigator.clipboard.readText && window.isSecureContext) {
    show($("pinPaste"), true);
    $("pinPaste").onclick = function () {
      navigator.clipboard.readText().then(function (t) {
        var m = /(?:^|\D)(\d{6})(?!\d)/.exec(t || "") || /(\d{3})[\s-](\d{3})/.exec(t || "");
        var v = m ? (m[2] && m[1].length === 3 ? m[1] + m[2] : m[1]) : "";
        if (!v) { toast(T("복사한 내용에 6자리 번호가 없어요"), "warn"); return; }
        pinInput.value = v; pinInput.dispatchEvent(new Event("input"));
      }, function () { toast(T("붙여넣기를 허용하지 않았어요. 번호 칸을 길게 눌러 붙여 넣으세요.")); pinInput.focus(); });
    };
  }
  // QR 찍어서 받기: BarcodeDetector 를 지원하는 브라우저(안드로이드 크롬, 맥 크롬 등)에서만. 아이폰은 기본 카메라로 찍으면 됨
  var scanStream = null, scanIv = null;
  if (window.BarcodeDetector && navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.isSecureContext) show($("scanBtn"), true);
  function scanStop() {
    clearInterval(scanIv); scanIv = null;
    if (scanStream) { scanStream.getTracks().forEach(function (t) { t.stop(); }); scanStream = null; }
    show($("scanView"), false);
  }
  function scanUrl(v) {   // 이 사이트의 받기 주소만 따라감 (/r/전송, /번호)
    try {
      var u = new URL(v), b = new URL(BASE);
      if (u.host !== b.host) return null;
      return /^\/(r\/[\w-]{16,40}|\d{6})$/.test(u.pathname) ? u.pathname : null;
    } catch (e) { return /^\d{6}$/.test(v) ? "/" + v : null; }
  }
  $("scanBtn").onclick = function () {
    var det;
    try { det = new BarcodeDetector({ formats: ["qr_code"] }); } catch (e) { toast(T("이 브라우저는 QR 찍기를 지원하지 않아요")); return; }
    navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" }, audio: false }).then(function (st) {
      scanStream = st; var v = $("scanVideo"); v.srcObject = st; v.play();
      show($("scanView"), true); $("scanT").textContent = T("보내는 사람 화면의 QR을 네모 안에 맞춰 주세요");
      scanIv = setInterval(function () {
        if (v.readyState < 2) return;
        det.detect(v).then(function (codes) {
          for (var i = 0; i < codes.length; i++) {
            var path = scanUrl(codes[i].rawValue);
            if (path) { scanStop(); location.href = path; return; }
            $("scanT").textContent = T("SendPic 받기 QR이 아니에요");
          }
        }).catch(function () { });
      }, 300);
    }).catch(function () { toast(T("카메라를 쓸 수 없어요. 브라우저 설정에서 카메라를 허용해 주세요."), "warn"); });
  };
  $("scanX").onclick = scanStop;
  pinInput.addEventListener("focus", paintCells);
  pinInput.addEventListener("blur", paintCells);
  // 키보드가 올라와 화면이 낮아지면(app.css 의 낮은 화면 규칙) 번호 칸이 화면 안에 오도록 내려 준다.
  // WebView 는 뷰포트 자체가 줄어 CSS @media 가, 모바일 브라우저는 visualViewport 만 줄어 html.kb 가 맡는다.
  var kbOn = false;
  function revealPin() {
    if (document.activeElement !== pinInput) return;
    var b = $("cells");
    var r = b.getBoundingClientRect(), h = window.innerHeight || document.documentElement.clientHeight;
    if (r.bottom > h - 4) {
      try { b.scrollIntoView({ block: "nearest" }); }
      catch (e) { window.scrollTo(0, (window.pageYOffset || 0) + (r.bottom - h) + 12); }
    }
  }
  function kbCheck() {
    var vv = window.visualViewport;
    var on = !!(vv && window.innerHeight - vv.height > 120);
    if (on === kbOn) return;
    kbOn = on;
    if (on) { document.documentElement.classList.add("kb"); setTimeout(revealPin, 120); }
    else document.documentElement.classList.remove("kb");
  }
  if (window.visualViewport) {
    window.visualViewport.addEventListener("resize", kbCheck);
    window.visualViewport.addEventListener("scroll", kbCheck);
  }
  window.addEventListener("resize", function () { kbCheck(); setTimeout(revealPin, 60); });
  pinInput.addEventListener("focus", function () {
    setTimeout(function () { kbCheck(); revealPin(); }, 300);
  });
  $("pinForm").addEventListener("submit", function (e) { e.preventDefault(); redeem(pinInput.value); });
  function redeem(pin) {
    if (pin.length !== 6 || redeeming) return;
    redeeming = true; var lead = $("pinLead"), leadT = lead.textContent; lead.textContent = T("확인 중");
    api("POST", "/api/redeem", { pin: pin }).then(function (r) { location.href = "/r/" + r.id; })
      .catch(function (e) {
        toast(e.status === 404 ? ERRS.pin : e.message);
        $("cells").classList.add("err"); pinInput.value = ""; pinInput.focus(); paintCells();
      }).then(function () { redeeming = false; lead.textContent = leadT; });
  }
  paintCells();
  // QR 링크(/123456)에서 사람 확인이 필요해 넘어온 경우: 번호를 채우고 바로 받기 (확인 창은 api 가 띄움)
  (function () {
    var p = (location.search.match(/[?&]p=(\d{6})(?:&|$)/) || [])[1];
    if (!p) return;
    try { history.replaceState(null, "", "/"); } catch (e) { }
    pinInput.value = p; paintCells(); redeem(p);
  })();

  // ---------------------------------------------------------- 받기 화면
  var recvData = null, recvTimer = null, p2pGot = {}, p2pActive = false;
  var recvFail = 0;
  function loadReceive() {
    clearTimeout(recvTimer);
    api("GET", "/api/r/" + RECV_TID).then(function (d) {
      if (recvFail) { recvFail = 0; if (!p2pActive) note($("rNote"), "", ""); }
      recvData = d; renderReceive(); loadAd($("adRecv"), RECV_TID); replyPaint(d);
      clearTimeout(recvTimer);
      // 올리는 중·검사 중이면 2초, 준비된 뒤에도 8초마다 확인 (보낸 사람이 파일을 더 보낼 수 있음). 숨겨진 탭에서는 쉼
      if (!d.locked && d.kind === "files") recvTimer = setTimeout(function again() {
        if (document.hidden) { recvTimer = setTimeout(again, 8000); return; }
        loadReceive();
      }, d.status !== "ready" || d.scan === "pending" || d.scan === "" ? 2000 : 8000);
    }).catch(function (e) {
      // 잠깐 끊긴 것(망·서버 재시작)이면 보던 목록을 그대로 두고 다시 확인. 정말 없어졌을 때만 '받을 수 없음'
      if (!e.status || e.status >= 500 || e.status === 429 || e.status === 408) {
        recvFail++;
        if (recvFail > 1 || !recvData) note($("rNote"), T("연결이 잠깐 끊겼어요. 다시 확인하는 중이에요."), "");
        recvTimer = setTimeout(loadReceive, Math.min(20000, 1500 * Math.pow(1.7, Math.min(recvFail, 6))));
        return;
      }
      recvData = null;
      show($("rSkel"), false);
      $("rTitle").textContent = T("받을 수 없는 파일이에요");
      $("rSub").textContent = e.status === 404 ? T("보관 기간이 끝났거나 보낸 사람이 삭제했어요.") : e.message;
      show($("rAll"), false); $("rFiles").innerHTML = "";
    });
  }
  if (RECV_TID) window.addEventListener("online", function () { if (recvFail) loadReceive(); });
  function note(el, msg, cls) { el.className = "note " + (cls || ""); el.textContent = msg; show(el, !!msg); }
  // 보낸 사람에게 한마디 (받는 사람만, 시간당 3번)
  function replyPaint(d) {
    var box = $("rReply"); if (!box) return;
    show(box, !!d && !d.locked && !d.mine);
  }
  function replySend(text) {
    text = (text || "").trim(); if (!text) return;
    $("rReplyGo").disabled = true;
    api("POST", "/api/r/" + RECV_TID + "/reply", { text: text }).then(function () {
      $("rReplyIn").value = ""; $("rReplyDone").textContent = T("보냈어요: {text}", { text: text });
      toast(T("보낸 사람에게 전했어요"), "ok");
    }).catch(function (e) { toast(e.message); }).then(function () { $("rReplyGo").disabled = false; });
  }
  if ($("rReply")) {
    $("rReplyQ").addEventListener("click", function (e) { var b = closest(e.target, "button"); if (b) replySend(b.textContent); });
    $("rReplyF").addEventListener("submit", function (e) { e.preventDefault(); replySend($("rReplyIn").value); });
  }
  var textOpened = false;
  function renderText(d) {
    senderAvatar(d); show($("rSkel"), false);
    $("rTitle").textContent = d.sender ? T("{name}님이 보낸 텍스트", { name: d.sender }) : T("텍스트");
    $("rSub").textContent = T("{until} 볼 수 있어요.", { until: until(d.expires) }) + (d.max_downloads === 1 ? " " + T("한 번 열면 사라져요.") : "");
    show($("rAll"), false); $("rFiles").innerHTML = "";
    if (textOpened) return;
    var open = $("rOpen");
    show(open, true);
    open.onclick = function () {
      api("POST", "/api/r/" + RECV_TID + "/text").then(function (r) {
        textOpened = true; show(open, false);
        linkify($("rText"), r.text); show($("rTextBox"), true);
        $("rTextN").textContent = T("{n}자", { n: r.text.length });
        var url = (/https?:\/\/[^\s<>"']+/.exec(r.text) || [])[0], go = $("rGo");
        show(go, !!url); if (url) go.href = url;
        $("rCopy").onclick = function () { copyPlain(r.text); };
      }).catch(function (e) { toast(e.message); });
    };
    if (!d.max_downloads) open.onclick();   // 횟수 제한이 없으면 바로 보여줌
  }
  // 텍스트 속 주소는 누를 수 있게 (http·https 만, DOM 으로 만들어 HTML 주입 없음)
  function linkify(el, text) {
    el.innerHTML = "";
    var re = /https?:\/\/[^\s<>"']+/g, last = 0, m;
    while ((m = re.exec(text))) {
      var url = m[0].replace(/[).,;!?]+$/, "");
      el.appendChild(document.createTextNode(text.slice(last, m.index)));
      var a = document.createElement("a");
      a.href = url; a.textContent = url; a.target = "_blank"; a.rel = "noopener noreferrer nofollow";
      el.appendChild(a); last = m.index + url.length; re.lastIndex = last;
    }
    el.appendChild(document.createTextNode(text.slice(last)));
  }
  function senderAvatar(d) {
    var av = $("rAv"), n = (d.sender || "").trim();
    show(av, !!n); if (n) av.textContent = n[0].toUpperCase();
  }
  function copyPlain(t) {
    if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(t).then(function () { toast(T("복사했어요"), "ok"); }, function () { copyText(t); });
    else copyText(t);
  }
  // 압축 파일: 받기 전에 안에 든 파일 목록만 보기
  function isZip(f) { return /\.zip$/i.test(f.name) && f.contig >= f.size; }
  function openZip(f) {
    openSheet("<h3>" + esc(f.name) + '</h3><p class="sub" id="zpS">' + T("불러오는 중") + '</p><ul class="zp" id="zpL"></ul><div class="row"><button class="btn ghost" id="zpX">' + T("닫기") + "</button></div>");
    $("zpX").onclick = closeSheet;
    api("GET", "/api/r/" + RECV_TID + "/files/" + f.id + "/zip").then(function (z) {
      if (!$("zpL")) return;
      $("zpS").textContent = T("파일 {n}개, 풀면 {size}", { n: z.count, size: size(z.total) }) + (z.locked ? ". " + T("암호가 걸린 압축 파일이에요.") : "");
      $("zpL").innerHTML = z.items.map(function (x) { return "<li><span>" + esc(x.name) + "</span><i>" + size(x.size) + "</i></li>"; }).join("") +
        (z.count > z.items.length ? "<li><span>" + T("그 밖에 {n}개 더 있어요", { n: z.count - z.items.length }) + "</span></li>" : "");
    }).catch(function (e) { if ($("zpS")) $("zpS").textContent = e.message; });
  }
  function openPreview(f) {
    if (isZip(f)) return openZip(f);
    var url = "/p/" + RECV_TID + "/" + f.id, dl = '<a class="btn primary" href="/d/' + RECV_TID + "/" + f.id + '" download>' + T("받기 ({size})", { size: size(f.size) }) + "</a>", body = "";
    if (f.preview === "pdf") { window.open(url, "_blank"); return; }
    if (f.preview === "image") body = '<img class="pv-img" src="' + url + '" alt="">';
    if (f.preview === "video") body = '<video class="pv-media" src="' + url + '" controls playsinline preload="metadata"></video>';
    if (f.preview === "audio") body = '<audio class="pv-audio" src="' + url + '" controls preload="metadata"></audio>';
    if (f.preview === "text") body = '<pre class="pv-text" id="pvText">' + T("불러오는 중") + "</pre>";
    openSheet("<h3>" + esc(f.name) + '</h3><div class="pv">' + body + '</div><div class="row">' + dl + "</div>");
    if (f.preview === "text") {
      fetch(url + (url.indexOf("?") < 0 ? "?" : "&") + "proxy=1", { headers: { Range: "bytes=0-262143" }, credentials: "same-origin" }).then(function (r) { return r.text(); })
        .then(function (t) { $("pvText").textContent = t + (f.size > 262144 ? "\n\n… " + T("앞부분만 보여요. 전체는 받아서 보세요.") : ""); })
        .catch(function () { $("pvText").textContent = T("미리 볼 수 없어요."); });
    }
  }
  $("rFiles").addEventListener("click", function (e) {
    if (!recvData || !sel || closest(e.target, ".fbtn") || closest(e.target, ".pvbtn")) return;
    var row = closest(e.target, "li.pick"); if (!row) return;
    var id = +row.getAttribute("data-row"), f = null;
    recvData.files.forEach(function (x) { if (x.id === id) f = x; });
    if (!f || !selectable(f)) return;
    if (sel[id]) delete sel[id]; else sel[id] = true;
    renderReceive();
  });
  $("rSelAll").onclick = function () {
    var avail = recvData.files.filter(selectable), allOn = avail.every(function (f) { return sel[f.id]; });
    sel = {}; if (!allOn) avail.forEach(function (f) { sel[f.id] = true; });
    renderReceive();
  };
  $("rAll").addEventListener("click", function (e) { if (this.classList.contains("off")) { e.preventDefault(); toast(T("받을 파일을 하나 이상 고르세요"), "warn"); } });
  // 파일 지문(SHA-256): 받은 파일이 보낸 파일과 같은지 직접 확인
  $("lbSha").onclick = function () { var f = lbList[lbIdx]; if (!f) return; closeLb(); setTimeout(function () { shaSheet(f.id); }, 60); };
  $("rFiles").addEventListener("click", function (e) {
    var b = closest(e.target, ".shabtn"); if (!b || !recvData) return;
    e.preventDefault(); e.stopPropagation();
    shaSheet(+b.getAttribute("data-id"));
  }, true);
  function shaSheet(id) {
    recvData.files.forEach(function (f) {
      if (f.id !== id) return;
      openSheet("<h3>" + T("파일 지문 (SHA-256)") + '</h3><p class="sub">' + esc(f.name) + '</p><code class="sha">' + esc(f.sha256) + "</code>" +
        '<p class="hint">' + T("받은 파일의 SHA-256 값이 이것과 같으면 보낸 파일과 한 글자도 다르지 않아요.") + "</p>" +
        '<p class="hint mono">Windows: certutil -hashfile "' + esc(f.name) + '" SHA256<br>macOS·Linux: shasum -a 256 "' + esc(f.name) + '"</p>' +
        '<div class="row"><button class="btn primary" id="shaCopy">' + T("지문 복사") + "</button></div>");
      $("shaCopy").onclick = function () { copyPlain(f.sha256); toast(T("복사했어요"), "ok"); };
    });
  }
  $("rFiles").addEventListener("click", function (e) {
    var b = closest(e.target, ".pvbtn"); if (!b || !recvData) return;
    var id = +b.getAttribute("data-id");
    recvData.files.forEach(function (f) { if (f.id === id) openPreview(f); });
  });
  // 비밀번호 열기
  $("rLock").addEventListener("submit", function (e) {
    e.preventDefault();
    api("POST", "/api/r/" + RECV_TID + "/unlock", { password: $("rPw").value }).then(function () {
      $("rPw").value = ""; loadReceive();
      if (ws) try { ws.close(); } catch (x) { }      // 쿠키를 가진 채 다시 연결 → 같은 Wi-Fi 바로 받기 가능
    }).catch(function (er) { toast(er.message); $("rPw").select(); });
  });

  // 사진 앱에 저장: 고른 사진·영상을 받아서 공유 시트(이미지 저장)로 — 아이폰 Safari는 ZIP보다 편함
  var MEDIA = /\.(jpe?g|png|gif|heic|heif|webp|mp4|mov|m4v)$/i;
  var IS_IOS = /iPhone|iPad|iPod/.test(navigator.userAgent) || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);
  var photoFiles = null, photoBusy = false;
  function shareFilesSupported() {
    try { return !!(navigator.share && navigator.canShare && navigator.canShare({ files: [new File([""], "a.jpg", { type: "image/jpeg" })] })); } catch (e) { return false; }
  }
  function pickedMedia(d) {
    return d.files.filter(function (f) { return MEDIA.test(f.name) && f.left !== 0 && f.contig >= f.size && (!sel || d.files.length < 2 || sel[f.id]); });
  }
  function mimeOf(name, t) {
    if (t && t !== "application/octet-stream") return t;
    if (/\.mov$/i.test(name)) return "video/quicktime";
    if (/\.(mp4|m4v)$/i.test(name)) return "video/mp4";
    if (/\.png$/i.test(name)) return "image/png";
    if (/\.gif$/i.test(name)) return "image/gif";
    if (/\.webp$/i.test(name)) return "image/webp";
    if (/\.hei[cf]$/i.test(name)) return "image/heic";
    return "image/jpeg";
  }
  function renderPhotos(d, scanning) {
    var btn = $("rPhotos"), list = shareFilesSupported() && !scanning ? pickedMedia(d) : [], bytes = 0;
    list.forEach(function (f) { bytes += f.size; });
    show(btn, list.length > 0 && bytes <= 500 * 1024 * 1024);
    if (photoBusy) return;
    if (photoFiles && photoFiles.length === list.length) btn.textContent = T(IS_IOS ? T("사진 앱에 저장하기 ({n}개)") : T("공유·저장하기 ({n}개)"), { n: list.length });
    else { photoFiles = null; btn.textContent = T(IS_IOS ? T("사진 앱에 저장 ({n}개, {size})") : T("공유로 저장 ({n}개, {size})"), { n: list.length, size: size(bytes) }); }
  }
  $("rPhotos").onclick = function () {
    var btn = this;
    if (photoFiles) {   // 2단계: 사용자가 누른 순간 바로 공유 시트 (iOS는 탭 직후에만 허용)
      navigator.share({ files: photoFiles }).catch(function () { });
      return;
    }
    var list = pickedMedia(recvData), got = [], i = 0;
    photoBusy = true;
    (function next() {
      if (i >= list.length) {
        photoBusy = false; photoFiles = got;
        btn.textContent = T(IS_IOS ? T("사진 앱에 저장하기 ({n}개)") : T("공유·저장하기 ({n}개)"), { n: got.length });
        toast(T("준비됐어요. 한 번 더 누르면 저장할 수 있어요"), "ok"); return;
      }
      var f = list[i];
      btn.textContent = T("준비 중 {i}/{n}", { i: i + 1, n: list.length });
      fetch("/d/" + RECV_TID + "/" + f.id + "?proxy=1", { credentials: "same-origin" }).then(function (r) {
        if (!r.ok) throw new Error(r.status); return r.blob();
      }).then(function (b) {
        got.push(new File([b], f.name, { type: mimeOf(f.name, b.type) })); i++; next();
      }).catch(function () { photoBusy = false; photoFiles = null; toast(T("받지 못한 파일이 있어요. 다시 눌러 주세요"), "warn"); renderPhotos(recvData, false); });
    })();
  };

  // 여러 파일이면 골라서 받기: 선택 상태는 2초 갱신에도 유지
  var sel = null, seen = null;
  function selectable(f) { return f.left !== 0; }
  var recvView = null, lbIdx = -1, lbList = [], lastPick = -1;
  try { recvView = localStorage.getItem("sp_view"); } catch (e) { }

  // ---------------------------------------------------------- 사진 갤러리 (받기)
  function tileSrc(f, s) { return "/t/" + RECV_TID + "/" + f.id + "?s=" + s; }
  function renderGallery(d, media, multi) {
    var g = $("rGal");
    show(g, media.length > 0);
    if (!media.length) { g.innerHTML = ""; return; }
    var scanning = d.scan === "pending" || d.scan === "";
    var dpr = window.devicePixelRatio || 1, s = dpr > 1.5 || window.innerWidth >= 720 ? 480 : 240;
    g.innerHTML = media.map(function (f, i) {
      var ready = f.contig >= f.size, gone = f.left === 0, on = multi && sel && sel[f.id];
      var pic = ready && f.thumb && !scanning
        ? '<img src="' + tileSrc(f, s) + '" alt="' + esc(f.name) + '" loading="lazy" decoding="async" data-fb="ph" data-ext="' + esc(ext(f.name)) + '">'
        : '<span class="ph">' + esc(ext(f.name)) + "</span>";
      return '<div class="tile' + (on ? " on" : "") + (gone ? " gone" : "") + '" role="listitem" tabindex="0" data-i="' + i + '" data-id="' + f.id + '" aria-label="' + esc(f.name) + ", " + size(f.size) + '">' + pic +
        (f.media === "video" ? '<span class="badge-v">' + T("동영상") + "</span>" : "") +
        (gotHas(f.id) ? '<span class="tgot" title="' + esc(T("이 기기에 받음")) + '"></span>' : "") +
        (ready ? "" : '<span class="prog"><i style="width:' + (f.size ? Math.floor(f.contig * 100 / f.size) : 0) + '%"></i></span>') +
        (multi ? '<button class="tck" role="checkbox" aria-checked="' + (on ? "true" : "false") + '" aria-label="' + esc(T("{name} 고르기", { name: f.name })) + '"' + (gone ? " disabled" : "") + "></button>" : "") + "</div>";
    }).join("");
    // 전부 골라진 기본 상태에선 사진을 그대로, 일부만 골랐을 때만 고른 칸을 줄여 표시 (갤러리 앱처럼)
    var avail = media.filter(selectable);
    g.classList.toggle("allon", !!(multi && sel && avail.length && avail.every(function (f) { return sel[f.id]; })));
    lbList = media;
    if (lbIdx >= 0) paintLb();
  }
  function toggleSel(f, on) {
    if (!sel || !selectable(f)) return;
    if (on === undefined) on = !sel[f.id];
    if (on) sel[f.id] = true; else delete sel[f.id];
  }
  $("rGal").addEventListener("click", function (e) {
    var t = closest(e.target, ".tile"); if (!t || !recvData) return;
    var i = +t.getAttribute("data-i"), f = lbList[i]; if (!f) return;
    // 고르기 동그라미, 또는 이미 고르는 중일 때 Shift(범위)·Ctrl/⌘(하나) 클릭은 선택
    if (closest(e.target, ".tck") || ((e.shiftKey || e.metaKey || e.ctrlKey) && sel)) {
      if (e.shiftKey && lastPick >= 0 && sel) {
        var a = Math.min(lastPick, i), b = Math.max(lastPick, i), on = !sel[f.id];
        for (var k = a; k <= b; k++) toggleSel(lbList[k], on);
      } else toggleSel(f);
      lastPick = i; renderReceive(); return;
    }
    openLb(i);
  });
  $("rGal").addEventListener("keydown", function (e) {
    var t = closest(e.target, ".tile"); if (!t) return;
    if (e.key === "Enter") openLb(+t.getAttribute("data-i"));
    if (e.key === " ") { e.preventDefault(); var f = lbList[+t.getAttribute("data-i")]; if (f && sel) { toggleSel(f); renderReceive(); } }
  });
  $("rView").addEventListener("click", function (e) {
    var b = closest(e.target, "button"); if (!b) return;
    recvView = b.getAttribute("data-v");
    try { localStorage.setItem("sp_view", recvView); } catch (x) { }
    renderReceive();
  });

  // 크게 보기: 1600px 사진으로 빠르게, '원본 보기'로 원본, 스와이프·화살표·Esc
  function openLb(i) {
    lbIdx = i; show($("lb"), true); document.documentElement.style.overflow = "hidden"; paintLb(true);
    try { history.pushState({ lb: 1 }, ""); } catch (e) { }     // 휴대폰 '뒤로'로 크게 보기만 닫히게
  }
  function closeLb(fromPop) {
    if (lbIdx < 0) return;
    if (!fromPop && history.state && history.state.lb) { history.back(); return; }   // popstate 가 다시 불러 닫음
    lbIdx = -1; show($("lb"), false); document.documentElement.style.overflow = "";
    var v = $("lbStage").querySelector("video"); if (v) v.pause();
    $("lbStage").innerHTML = "";
  }
  function paintLb(fresh) {
    var f = lbList[lbIdx]; if (!f) return closeLb();
    var multi = recvData.files.length > 1, on = multi && sel && sel[f.id];
    $("lbCnt").textContent = (lbIdx + 1) + " / " + lbList.length;
    $("lbName").textContent = f.name + " · " + size(f.size);
    var ck = $("lbCk"); show(ck, multi && selectable(f)); ck.classList.toggle("on", !!on); ck.setAttribute("aria-checked", on ? "true" : "false");
    ck.textContent = on ? T("골랐어요") : T("고르기");
    $("lbPrev").disabled = lbIdx <= 0; $("lbNext").disabled = lbIdx >= lbList.length - 1;
    var dl = $("lbDl"); dl.href = "/d/" + RECV_TID + "/" + f.id; show(dl, f.left !== 0);
    var jp = $("lbJpg"); jp.href = "/d/" + RECV_TID + "/" + f.id + "/jpg"; show(jp, !!(f.jpg && C.heicJpg && f.left !== 0));
    show($("lbSha"), !!f.sha256);
    var canPv = !!f.preview && !recvData.max_downloads;
    show($("lbOrig"), f.media === "image" && canPv && !f.jpg);   // HEIC 원본은 대부분의 브라우저가 못 열어 JPG 로 안내
    if (!fresh && $("lbStage").getAttribute("data-id") === String(f.id)) return;
    var st = $("lbStage"); st.setAttribute("data-id", f.id);
    if (f.contig < f.size) st.innerHTML = '<p class="lb-msg">' + T("아직 올라오는 중이에요 ({pct}%)", { pct: Math.floor(f.contig * 100 / Math.max(1, f.size)) }) + "</p>";
    else if (f.media === "video" && canPv) st.innerHTML = '<video src="/p/' + RECV_TID + "/" + f.id + '" controls playsinline preload="metadata"' + (f.thumb ? ' poster="' + tileSrc(f, 1600) + '"' : "") + "></video>";
    else if (f.thumb) st.innerHTML = '<img src="' + tileSrc(f, 1600) + '" alt="' + esc(f.name) + '">';
    else st.innerHTML = '<p class="lb-msg">' + T("이 파일은 미리 볼 수 없어요. 아래에서 받으세요.") + "</p>";
    // 앞뒤 사진 미리 불러오기 (넘길 때 바로 보이게)
    [lbIdx - 1, lbIdx + 1].forEach(function (k) { var n = lbList[k]; if (n && n.thumb && n.contig >= n.size) { var im = new Image(); im.src = tileSrc(n, 1600); } });
  }
  function lbGo(d) { var n = lbIdx + d; if (n < 0 || n >= lbList.length) return; lbIdx = n; paintLb(); }
  $("lbX").onclick = function () { closeLb(); };
  $("lbPrev").onclick = function () { lbGo(-1); };
  $("lbNext").onclick = function () { lbGo(1); };
  $("lbCk").onclick = function () { var f = lbList[lbIdx]; if (!f) return; toggleSel(f); renderReceive(); paintLb(); };
  $("lbOrig").onclick = function () {
    var f = lbList[lbIdx]; if (!f) return;
    $("lbStage").innerHTML = '<img src="/p/' + RECV_TID + "/" + f.id + '" alt="' + esc(f.name) + '">'; show(this, false);
  };
  $("lbStage").addEventListener("dblclick", function (e) { var im = e.target.tagName === "IMG" ? e.target : null; if (im) im.classList.toggle("zoom"); });
  document.addEventListener("keydown", function (e) {
    if (lbIdx < 0) return;
    if (e.key === "Escape") closeLb();
    else if (e.key === "ArrowLeft") lbGo(-1);
    else if (e.key === "ArrowRight") lbGo(1);
    else if (e.key === " " && e.target === document.body) { e.preventDefault(); $("lbCk").click(); }
  });
  (function () {   // 스와이프: 좌우로 넘기기, 아래로 내리면 닫기
    var x0 = 0, y0 = 0, t0 = 0;
    $("lb").addEventListener("touchstart", function (e) { if (e.touches.length !== 1) return; x0 = e.touches[0].clientX; y0 = e.touches[0].clientY; t0 = Date.now(); }, { passive: true });
    $("lb").addEventListener("touchend", function (e) {
      if (!t0 || e.changedTouches.length !== 1) return;
      var dx = e.changedTouches[0].clientX - x0, dy = e.changedTouches[0].clientY - y0, fast = Date.now() - t0 < 600; t0 = 0;
      var im = $("lbStage").querySelector("img.zoom"); if (im) return;
      if (fast && Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy) * 1.5) lbGo(dx < 0 ? 1 : -1);
      else if (fast && dy > 90 && Math.abs(dy) > Math.abs(dx) * 1.5) closeLb();
    }, { passive: true });
  })();
  window.addEventListener("popstate", function () { if (lbIdx >= 0) closeLb(true); });
  // ---------------------------------------------------------- 이 기기에서 받은 전송 (localStorage, 최근 20개)
  function recentLoad() {
    var now = Date.now() / 1000, a = [];
    try { a = JSON.parse(localStorage.getItem("sp_recent") || "[]"); } catch (e) { }
    return (Array.isArray(a) ? a : []).filter(function (x) { return x && x.id && x.expires > now; });
  }
  function recentSave(a) { try { localStorage.setItem("sp_recent", JSON.stringify(a.slice(0, 20))); } catch (e) { } }
  function recentAdd(d) {
    if (!d || !d.id) return;
    var a = recentLoad().filter(function (x) { return x.id !== d.id; });
    a.unshift({ id: d.id, kind: d.kind, sender: d.sender || "", n: d.files ? d.files.length : d.count || 0,
      total: d.total || 0, expires: d.expires, locked: !!d.locked, at: Math.floor(Date.now() / 1000) });
    recentSave(a);
  }
  function recentPaint() {
    var a = recentLoad();
    show($("recent"), a.length > 0);
    $("recentList").innerHTML = a.map(function (x) {
      var title = x.kind === "text" ? (x.sender ? T("{name}님이 보낸 텍스트", { name: x.sender }) : T("텍스트"))
        : x.sender ? T("{name}님이 보낸 파일 {n}개", { name: x.sender, n: x.n }) : T("파일 {n}개", { n: x.n });
      return '<li><a href="/r/' + encodeURIComponent(x.id) + '"><span class="ext ' + (x.kind === "text" ? "k-txt" : "k-img") + '">' + (x.kind === "text" ? "txt" : x.n > 1 ? x.n : "1") +
        '</span><span class="fmeta"><span class="fname">' + esc(title) + '</span><span class="fsub">' +
        (x.total ? size(x.total) + ", " : "") + esc(until(x.expires)) + (x.locked ? " · " + esc(T("비밀번호")) : "") + "</span></span></a></li>";
    }).join("");
  }
  $("recentClear").onclick = function () { recentSave([]); recentPaint(); toast(T("기록을 지웠어요"), "ok"); };
  recentPaint();

  function gotLoad() { try { return JSON.parse(localStorage.getItem("sp_got") || "{}") || {}; } catch (e) { return {}; } }
  function gotHas(fid) { var g = gotLoad()[RECV_TID]; return !!g && g.indexOf(+fid) >= 0; }
  function gotAdd(fids) {
    var g = gotLoad(), cur = g[RECV_TID] || [];
    fids.forEach(function (f) { f = +f; if (f && cur.indexOf(f) < 0) cur.push(f); });
    g[RECV_TID] = cur;
    var keys = Object.keys(g); if (keys.length > 40) delete g[keys[0]];   // 최근 40개 전송만
    try { localStorage.setItem("sp_got", JSON.stringify(g)); } catch (e) { }
  }
  // 받기 링크(/d/전송/파일, all.zip, ?ids=)를 누르면 이 기기에 받은 것으로 표시
  document.addEventListener("click", function (e) {
    var a = closest(e.target, "a"); if (!a || !RECV_TID || !recvData) return;
    var h = a.getAttribute("href") || "", m = /^\/d\/[^/]+\/(\d+)$/.exec(h), ids = [];
    if (m) ids = [m[1]];
    else if (/^\/d\/[^/]+\/all\.zip\?ids=/.test(h)) ids = h.split("ids=")[1].split(",");
    else if (/^\/d\/[^/]+\/all\.zip$/.test(h)) ids = recvData.files.map(function (f) { return f.id; });
    if (!ids.length || a.classList.contains("off")) return;
    gotAdd(ids); setTimeout(renderReceive, 400);
  }, true);
  var rQT = null;
  $("rQ").addEventListener("input", function () { clearTimeout(rQT); rQT = setTimeout(function () { if (recvData) renderReceive(); }, 150); });
  $("rSort").addEventListener("change", function () { if (recvData) renderReceive(); });
  function renderReceive() {
    var d = recvData, ready = d.status === "ready", left0 = 0;
    recentAdd(d); senderAvatar(d); show($("rSkel"), false);
    show($("rMemo"), !!d.note && !d.locked); if (d.note) $("rMemo").textContent = d.note;
    show($("rMine"), !!d.mine);
    show($("rScanOk"), d.scan === "clean");
    show($("rLock"), !!d.locked);
    if (d.locked) {
      $("rTitle").textContent = d.kind === "text" ? (d.sender ? T("{name}님이 보낸 텍스트", { name: d.sender }) : T("텍스트"))
        : d.sender ? T("{name}님이 보낸 파일 {n}개", { name: d.sender, n: d.count }) : T("파일 {n}개", { n: d.count });
      $("rSub").textContent = T("비밀번호로 잠겨 있어요. 보낸 사람에게 받은 비밀번호를 넣으세요.");
      show($("rAll"), false); show($("rSel"), false); show($("rPhotos"), false); show($("rOpen"), false); $("rFiles").innerHTML = "";
      return;
    }
    if (d.scan === "infected") {
      $("rTitle").textContent = T("받을 수 없는 파일이에요");
      $("rSub").textContent = T("바이러스 검사에서 악성 파일이 발견됐어요.") + " " + (d.scan_detail || "");
      show($("rAll"), false); show($("rSel"), false); show($("rPhotos"), false); $("rFiles").innerHTML = "";
      return;
    }
    if (d.kind === "text") return renderText(d);
    var multi = d.files.length > 1;
    if (multi && !sel) { sel = {}; d.files.forEach(function (f) { if (selectable(f)) sel[f.id] = true; }); }
    // 보낸 사람이 나중에 더한 파일은 선택된 상태로 추가
    if (!seen) { seen = {}; d.files.forEach(function (f) { seen[f.id] = 1; }); }
    d.files.forEach(function (f) { if (!seen[f.id]) { seen[f.id] = 1; if (sel && selectable(f)) sel[f.id] = true; toast(T("{name} 파일이 추가됐어요", { name: f.name })); } });
    $("rTitle").textContent = d.sender ? T("{name}님이 보낸 파일 {n}개", { name: d.sender, n: d.files.length }) : T("파일 {n}개", { n: d.files.length });
    $("rSub").textContent = T("{size}, {until} 받을 수 있어요.", { size: size(d.total), until: until(d.expires) }) +
      (d.max_downloads === 1 ? " " + T("한 번 받으면 사라져요.") : d.max_downloads ? " " + T("파일마다 {n}번까지 받을 수 있어요.", { n: d.max_downloads }) : "");
    var media = d.files.filter(function (f) { return f.media; });
    var useGrid = media.length >= 2 && (recvView === "grid" || (!recvView && media.length * 2 >= d.files.length));
    show($("rView"), media.length >= 2);
    [].forEach.call($("rView").children, function (b) { b.classList.toggle("on", b.getAttribute("data-v") === (useGrid ? "grid" : "list")); b.setAttribute("aria-selected", b.classList.contains("on")); });
    $("receive").classList.toggle("wide", useGrid);
    renderGallery(d, useGrid ? media : [], multi);
    var listFiles = useGrid ? d.files.filter(function (f) { return !f.media; }) : d.files;
    // 파일이 많으면 이름 찾기·정렬
    show($("rTools"), listFiles.length > 8);
    var rq = ($("rQ").value || "").trim().toLowerCase(), rs = $("rSort").value;
    if (rq) listFiles = listFiles.filter(function (f) { return (f.path || f.name).toLowerCase().indexOf(rq) >= 0; });
    if (rs) listFiles = listFiles.slice().sort(function (a, b) {
      if (rs === "size") return b.size - a.size;
      if (rs === "type") return ext(a.name).localeCompare(ext(b.name)) || a.name.localeCompare(b.name);
      return a.name.localeCompare(b.name);
    });
    show($("rOtherH"), useGrid && listFiles.length > 0);
    left0 = d.files.filter(function (f) { return f.left === 0; }).length;
    $("rFiles").innerHTML = listFiles.map(function (f) {
      var done = f.received >= f.size, pct = f.size ? Math.floor(f.received * 100 / f.size) : 100;
      var gone = f.left === 0, got = p2pGot[f.name + "|" + f.size] || gotHas(f.id);
      var dir = f.path && f.path.lastIndexOf("/") > 0 ? f.path.slice(0, f.path.lastIndexOf("/")) + ", " : "";
      var sub = dir + size(f.size) + (done ? "" : ", " + T("올리는 중 {pct}%", { pct: pct })) + (got ? ", " + T("이 기기에 받음") : "") +
        (f.left != null && !gone ? ", " + T("{n}번 남음", { n: f.left }) : "");
      var canPv = (f.preview && f.contig >= f.size) || isZip(f);
      var act = gone ? '<span class="fstate">' + T("다 받음") + "</span>"
        : (f.jpg && C.heicJpg && done ? '<a class="fbtn alt" href="/d/' + RECV_TID + "/" + f.id + '/jpg" download title="' + esc(T("아이폰 사진(HEIC)을 어디서나 열리는 JPG로 바꿔 받아요")) + '">JPG</a>' : "") +
          '<a class="fbtn' + (got ? " again" : "") + '" href="/d/' + RECV_TID + "/" + f.id + '" download>' + (got ? T("다시 받기") : T("받기")) + "</a>";
      if (f.sha256) sub += ' <button class="shabtn" type="button" data-id="' + f.id + '">' + T("지문") + "</button>";
      var nm = canPv ? '<button class="pvbtn" data-id="' + f.id + '">' + esc(f.name) + "</button>" : esc(f.name);
      if (gone && sel) delete sel[f.id];
      var on = multi && sel[f.id];
      var ck = multi ? '<button class="ck' + (on ? " on" : "") + '" role="checkbox" aria-checked="' + (on ? "true" : "false") +
        '" aria-label="' + esc(T("{name} 고르기", { name: f.name })) + '" data-ck="' + f.id + '"' + (gone ? " disabled" : "") + "></button>" : "";
      var icon = f.thumb && f.contig >= f.size
        ? '<span class="ext thumb"><img src="/t/' + RECV_TID + "/" + f.id + '" alt="" loading="lazy" data-fb="ext" data-ext="' + esc(ext(f.name)) + '"></span>'
        : extTag(f.name);
      return '<li class="' + (multi ? "pick" : "") + (on ? " on" : "") + '" data-row="' + f.id + '">' + ck + icon + '<div class="fmeta"><div class="fname">' + nm + '</div><div class="fsub">' + sub + "</div></div>" + act + "</li>";
    }).join("");
    var all = $("rAll"), pre = ready ? "" : T("올라오는 대로") + " ";
    show(all, left0 < d.files.length);
    show($("rSel"), multi && left0 < d.files.length);
    all.classList.remove("off");
    if (multi) {
      var avail = d.files.filter(selectable), picked = avail.filter(function (f) { return sel[f.id]; }), bytes = 0;
      picked.forEach(function (f) { bytes += f.size; });
      $("rSelCount").textContent = T("{total}개 중 {n}개, {size}", { total: avail.length, n: picked.length, size: size(bytes) });
      $("rSelAll").textContent = picked.length === avail.length ? T("전체 해제") : T("전체 선택");
      if (!picked.length) { all.href = "#"; all.textContent = T("받을 파일을 고르세요"); all.classList.add("off"); }
      else if (picked.length === 1) { all.href = "/d/" + RECV_TID + "/" + picked[0].id; all.textContent = pre + T("고른 1개 받기 ({size})", { size: size(bytes) }); }
      else if (picked.length === avail.length) { all.href = "/d/" + RECV_TID + "/all.zip"; all.textContent = pre + T("모두 받기 (ZIP, {size})", { size: size(bytes) }); }
      else {
        all.href = "/d/" + RECV_TID + "/all.zip?ids=" + picked.map(function (f) { return f.id; }).join(",");
        all.textContent = pre + T("고른 {n}개 받기 (ZIP, {size})", { n: picked.length, size: size(bytes) });
      }
    } else if (d.files.length) { all.href = "/d/" + RECV_TID + "/" + d.files[0].id; all.textContent = pre + T("받기 ({size})", { size: size(d.total) }); }
    all.setAttribute("download", "");
    var scanning = d.scan === "pending" || d.scan === "";
    if (scanning) {                                   // 검사 중에는 받기 버튼을 잠시 막음
      all.classList.add("off"); all.textContent = ready ? T("바이러스 검사 중") : T("올리는 중 (검사 후 받기)");
      var fb = document.querySelectorAll("#rFiles .fbtn");
      for (var k = 0; k < fb.length; k++) fb[k].outerHTML = '<span class="fstate">' + T("검사 중") + "</span>";
    }
    if (!p2pActive && !$("rNote").classList.contains("ok")) {
      note($("rNote"), scanning ? T("보안을 위해 바이러스 검사가 끝나면 받을 수 있어요. 잠시만 기다리세요.")
        : ready ? "" : T("보내는 사람이 아직 올리는 중이에요. 지금 받기를 누르면 올라오는 속도에 맞춰 같이 받아요."), "");
    }
    renderPhotos(d, scanning);
  }

  // ---------------------------------------------------------- 보내기
  var picker = $("picker"), fileInput = $("fileInput");
  ["dragenter", "dragover"].forEach(function (ev) { picker.addEventListener(ev, function (e) { e.preventDefault(); picker.classList.add("over"); }); });
  ["dragleave", "drop"].forEach(function (ev) { picker.addEventListener(ev, function () { picker.classList.remove("over"); }); });
  function plainItems(list) { return Array.prototype.slice.call(list).map(function (f) { return { file: f, path: f.webkitRelativePath || "" }; }); }
  // 끌어놓은 폴더를 하위 폴더까지 펼쳐 경로를 유지 (webkitGetAsEntry)
  function readEntries(entry, prefix, out) {
    return new Promise(function (resolve) {
      if (entry.isFile) {
        entry.file(function (f) { out.push({ file: f, path: prefix + f.name }); resolve(); }, function () { resolve(); });
      } else if (entry.isDirectory) {
        var rd = entry.createReader(), all = [];
        (function more() {
          rd.readEntries(function (ents) {
            if (!ents.length) {
              var chain = Promise.resolve();
              all.forEach(function (en) { chain = chain.then(function () { return readEntries(en, prefix + entry.name + "/", out); }); });
              chain.then(resolve);
            } else { all = all.concat(Array.prototype.slice.call(ents)); more(); }
          }, function () { resolve(); });
        })();
      } else resolve();
    });
  }
  function dropSend(dt) {
    var its = dt.items && dt.items.length && dt.items[0].webkitGetAsEntry ? Array.prototype.slice.call(dt.items) : null;
    if (!its) { if (dt.files.length) startSend(plainItems(dt.files)); return; }
    var out = [], entries = its.map(function (it) { return it.webkitGetAsEntry(); }).filter(Boolean);
    var chain = Promise.resolve();
    entries.forEach(function (en) { chain = chain.then(function () { return readEntries(en, "", out); }); });
    chain.then(function () { if (out.length) startSend(out); });
  }
  picker.addEventListener("drop", function (e) {
    e.preventDefault(); e.stopPropagation(); dzDepth = 0; show($("dropzone"), false);
    if (e.dataTransfer) dropSend(e.dataTransfer);
  });

  // 화면 어디에 끌어놓아도, 붙여 넣어도(Ctrl/⌘+V) 바로 보내기 — 로그인한 보내기 화면에서만
  function canSend() {
    return !!me && !$("home").classList.contains("hide") && $("sheet").classList.contains("hide") && $("lb").classList.contains("hide");
  }
  function hasFiles(dt) { return !!dt && Array.prototype.indexOf.call(dt.types || [], "Files") >= 0; }
  var dz = $("dropzone"), dzDepth = 0;
  document.addEventListener("dragenter", function (e) {
    if (!hasFiles(e.dataTransfer) || !canSend()) return;
    e.preventDefault(); dzDepth++; show(dz, true);
  });
  document.addEventListener("dragover", function (e) { if (hasFiles(e.dataTransfer) && canSend()) e.preventDefault(); });
  document.addEventListener("dragleave", function () { if (--dzDepth <= 0) { dzDepth = 0; show(dz, false); } });
  document.addEventListener("drop", function (e) {
    dzDepth = 0; show(dz, false);
    if (!hasFiles(e.dataTransfer)) return;
    e.preventDefault();                         // 브라우저가 파일을 열어 버리지 않게
    if (canSend()) dropSend(e.dataTransfer);
    else if (!me) toast(T("보내려면 카카오 로그인을 먼저 하세요"), "warn");
  });
  function pad2(n) { return (n < 10 ? "0" : "") + n; }
  document.addEventListener("paste", function (e) {
    var t = e.target, tag = t && t.tagName;
    if (tag === "INPUT" || tag === "TEXTAREA" || (t && t.isContentEditable)) return;   // 입력 칸에 붙여 넣는 건 그대로
    var cd = e.clipboardData; if (!cd) return;
    var files = Array.prototype.slice.call(cd.files || []);
    var text = files.length ? "" : (cd.getData("text/plain") || "");
    if (!files.length && !text.trim()) return;
    if (!canSend()) { if (!me && !$("home").classList.contains("hide")) toast(T("보내려면 카카오 로그인을 먼저 하세요"), "warn"); return; }
    e.preventDefault();
    if (files.length) {
      var d = new Date(), stamp = d.getFullYear() + pad2(d.getMonth() + 1) + pad2(d.getDate()) + "-" + pad2(d.getHours()) + pad2(d.getMinutes()) + pad2(d.getSeconds());
      startSend(files.map(function (f, i) {
        // 캡처 화면을 붙여 넣으면 이름이 모두 image.png 라서 시각을 붙여 구분
        var nm = /^image\.(png|jpe?g|gif|webp)$/i.test(f.name) ? "paste-" + stamp + (files.length > 1 ? "-" + (i + 1) : "") + "." + f.name.split(".").pop() : f.name;
        if (nm !== f.name) { try { f = new File([f], nm, { type: f.type, lastModified: Date.now() }); } catch (x) { } }
        return { file: f, path: "" };
      }));
    } else homeText(text);
  });
  if (!IS_MOBILE) {
    $("pasteHint").textContent = T("붙여 넣기({key})나 끌어놓기로도 보낼 수 있어요", { key: /Mac/.test(navigator.platform) ? "⌘V" : "Ctrl+V" });
    show($("pasteHint"), true);
  }
  fileInput.addEventListener("change", function () { if (fileInput.files.length) startSend(plainItems(fileInput.files)); fileInput.value = ""; });
  var folderInput = $("folderInput");
  if ("webkitdirectory" in folderInput && !IS_MOBILE) show($("folderBtn"), true);   // 휴대폰 브라우저는 폴더 선택 미지원
  $("folderBtn").onclick = function () { folderInput.click(); };
  if (IS_MOBILE) show($("camBtn"), true);                  // 휴대폰: 카메라를 바로 열어 찍은 사진을 보냄
  $("camBtn").onclick = function () { $("camInput").click(); };
  $("camInput").addEventListener("change", function () { if (this.files.length) startSend(plainItems(this.files)); this.value = ""; });
  folderInput.addEventListener("change", function () { if (folderInput.files.length) startSend(plainItems(folderInput.files)); folderInput.value = ""; });

  var S = null;
  function enterSending(r, items, resume) {
    var files = items.map(function (x) { return x.file; }), total = 0;
    files.forEach(function (f) { total += f.size; });
    S = { id: r.id, link: r.link, expires: r.expires, files: files, total: total, live: {},
      ids: r.files.map(function (x) { return x.id; }),
      csz: r.files.map(function (x) { return x.chunk_size || CHUNK; }),
      have: r.files.map(function () { return {}; }), doneB: files.map(function () { return 0; }),
      speed: 0, lastSent: 0, lastT: Date.now(), par: PAR_START, paused: false, done: false, canceled: false };
    if (resume) {   // 서버에 이미 있는 조각은 건너뜀
      r.files.forEach(function (x, i) {
        x.chunks.forEach(function (c) { S.have[i][c] = 1; S.doneB[i] += Math.min(S.csz[i], files[i].size - c * S.csz[i]); });
      });
      S.lastSent = 0;
    }
    show($("home"), false); show($("sending"), true); window.scrollTo(0, 0); pushInit();
    if (!r.added) $("noteInput").value = "";
    S.started = Date.now(); S.startSent = totalSent(); S.lastSent = S.startSent;
    setPin(r); renderSendFiles(); sendSummary(); keepAwake(true);
    $("sLog").innerHTML = ""; show($("sLogPanel"), false);
    show($("sLock"), !!r.locked); show($("sAdd"), false); loadAd($("adSend"));
    var big = $("sBig");
    if (r.big) big.textContent = T("{size} 이상이라 {until}만 보관하고 지워요. 보관 기간은 늘릴 수 없어요.", { size: bigGb(), until: until(r.expires) });
    show(big, !!r.big);
    showKeep(r);
    if (r.added) toast(T("같은 번호로 {n}개를 더 보내요", { n: items.length }));
    wsSend({ type: "watch", tid: r.id });
    uploadAll();
  }
  // '빠르게': 긴 변 2560px JPEG 로 줄여 보냄 (img 디코딩이라 회전 정보 반영, 위치 등 메타데이터는 빠짐). 실패하면 원본
  (function () {
    var v = null; try { v = localStorage.getItem("sp_photo"); } catch (x) { }
    if (v === "2560") { opts.photo = 2560; var bs = document.querySelectorAll('.seg[data-name="photo"] button'); for (var i = 0; i < bs.length; i++) bs[i].classList.toggle("on", bs[i].getAttribute("data-v") === "2560"); }
  })();
  function shrinkOne(f, max) {
    return new Promise(function (resolve) {
      if (!/^image\/(jpeg|png|webp)$/.test(f.type) || f.size < 600 * 1024 || !window.URL || !document.createElement("canvas").getContext) return resolve(f);
      var url = URL.createObjectURL(f), img = new Image();
      img.onload = function () {
        var w = img.naturalWidth, h = img.naturalHeight, k = Math.min(1, max / Math.max(w, h));
        if (k >= 1 && f.type === "image/jpeg" && f.size < 3 * 1024 * 1024) { URL.revokeObjectURL(url); return resolve(f); }
        var c = document.createElement("canvas"); c.width = Math.round(w * k); c.height = Math.round(h * k);
        var g = c.getContext("2d"); g.fillStyle = "#fff"; g.fillRect(0, 0, c.width, c.height); g.drawImage(img, 0, 0, c.width, c.height);
        URL.revokeObjectURL(url);
        c.toBlob(function (b) {
          if (!b || b.size >= f.size) return resolve(f);
          var name = f.name.replace(/\.(png|webp|jpe?g)$/i, "") + ".jpg";
          try { resolve(new File([b], name, { type: "image/jpeg", lastModified: f.lastModified })); } catch (x) { b.name = name; resolve(b); }
        }, "image/jpeg", 0.85);
      };
      img.onerror = function () { URL.revokeObjectURL(url); resolve(f); };
      img.src = url;
    });
  }
  function startSend(items) {
    // 같은 파일을 두 번 고른 경우(같은 이름·크기·수정 시각·경로) 한 번만 보냄
    var seen = {}, dup = 0;
    items = items.filter(function (x) {
      var k = (x.path || x.file.name) + "|" + x.file.size + "|" + (x.file.lastModified || 0);
      if (seen[k]) { dup++; return false; }
      seen[k] = 1; return true;
    });
    if (dup) toast(T("같은 파일 {n}개는 한 번만 보내요", { n: dup }));
    if (!items.length || !opts.photo) return startSend0(items);
    var imgs = items.filter(function (x) { return /^image\//.test(x.file.type); }).length;
    if (!imgs) return startSend0(items);
    toast(T("사진 {n}장을 줄이는 중…", { n: imgs }));
    var out = [], chain = Promise.resolve();
    items.forEach(function (x) { chain = chain.then(function () { return shrinkOne(x.file, opts.photo).then(function (f) { out.push({ file: f, path: x.path && f.name !== x.file.name ? x.path.replace(/[^/]+$/, f.name) : x.path }); }); }); });
    chain.then(function () { startSend0(out); });
  }
  function startSend0(items) {
    if (!items.length) return;
    var meta = items.map(function (x) {
      var cs = chunkSizeFor(x.file.size);
      return { name: x.file.name, size: x.file.size, path: x.path, chunk_size: cs, fp: fingerprint(x.file, x.path, cs) };
    });
    // 같은 파일을 다시 골랐으면 끊긴 업로드를 이어서 (airbridge 방식: 지문으로 서버의 받은 조각 조회)
    api("POST", "/api/transfers/resumable", { fps: meta.map(function (m) { return m.fp; }) }).then(function (r) {
      if (!r.found) return create();
      var byFp = {}; items.forEach(function (x, i) { byFp[meta[i].fp] = x; });
      var ordered = r.files.map(function (f) { return byFp[f.fp]; });
      var pct = r.total ? Math.floor(r.received * 100 / r.total) : 0;
      openSheet("<h3>" + T("끊긴 업로드가 있어요") + '</h3><p class="sub">' + T("같은 파일을 {pct}% 올리다 멈췄어요. 남은 부분만 올릴까요?", { pct: pct }) + "</p>" +
        '<div class="row"><button class="btn ghost" id="shNew">' + T("처음부터") + '</button><button class="btn primary" id="shResume">' + T("이어 올리기") + "</button></div>");
      $("shResume").onclick = function () { closeSheet(); enterSending(r, ordered, true); toast(T("남은 {pct}%만 올려요", { pct: 100 - pct })); };
      $("shNew").onclick = function () { closeSheet(); create(); };
    }).catch(function (e) { if (e.status === 401) fail(e); else create(); });
    var cid = Date.now().toString(36) + Math.random().toString(36).slice(2, 12);   // 응답만 끊겨 다시 보내도 전송이 두 개 생기지 않게
    function create() {
      var pw = pwOpt(); if (pw === false) return;
      apiRetry("POST", "/api/transfers", { files: meta, ttl: opts.ttl, max_downloads: opts.dl, password: pw, note: noteOpt(), one_device: oneOpt(), cid: cid })
        .then(function (r) { enterSending(r, items, false); }).catch(fail);
    }
    function fail(e) { if (e.status === 401) { toast(T("카카오 로그인이 풀렸어요. 다시 로그인하세요."), "warn"); loadMe(); } else toast(e.message); }
  }

  // 이미 보낸 전송에 파일 추가 (번호·링크 유지)
  var addTarget = null;
  function addFiles(tid, items) {
    var meta = items.map(function (x) {
      var cs = chunkSizeFor(x.file.size);
      return { name: x.file.name, size: x.file.size, path: x.path, chunk_size: cs, fp: fingerprint(x.file, x.path, cs) };
    });
    api("POST", "/api/transfers/" + tid + "/files", { files: meta }).then(function (r) { enterSending(r, items, false); })
      .catch(function (e) { toast(e.message); });
  }
  // 멈춘 전송 이어 올리기 (내 전송 카드에서). '빠르게'로 줄여 보낸 사진이면 같은 방법으로 줄여서 다시 맞춰 봄
  var resumeTarget = null;
  $("resumeInput").addEventListener("change", function () {
    var items = plainItems(this.files), tid = resumeTarget; this.value = "";
    if (!items.length || !tid) return;
    function attempt(list) {
      var by = {}, fps = list.map(function (x) { var k = fingerprint(x.file, x.path, chunkSizeFor(x.file.size)); by[k] = x; return k; });
      return api("POST", "/api/transfers/resumable", { fps: fps, tid: tid }).then(function (r) {
        if (r.found) enterSending(r, r.files.map(function (f) { return by[f.fp]; }), true);
        return r;
      });
    }
    attempt(items).then(function (r) {
      if (r.found) return r;
      return Promise.all(items.map(function (x) { return shrinkOne(x.file, 2560).then(function (f) { return { file: f, path: x.path }; }); })).then(attempt);
    }).then(function (r) {
      if (!r.found) toast(r.left && r.left.length ? T("처음 고른 파일과 달라요. {name} 파일을 골라 주세요.", { name: r.left[0] }) : T("이어 올릴 전송이 없어요. 새로 보내 주세요."), "warn");
    }).catch(function (e) { toast(e.message); });
  });
  $("sAdd").onclick = function () { addTarget = S.id; $("addInput").click(); };
  $("addInput").addEventListener("change", function () {
    if (this.files.length && addTarget) addFiles(addTarget, plainItems(this.files));
    this.value = "";
  });

  // 텍스트·링크 보내기 (airbridge 클립보드 공유를 번호 방식으로)
  function homeText(t) { var ta = $("homeText"); ta.value = t; ta.dispatchEvent(new Event("input")); ta.focus(); }
  $("homeText").addEventListener("input", function () {
    $("homeTextGo").disabled = !this.value.trim();
    this.style.height = "auto"; this.style.height = Math.min(this.scrollHeight + 2, 240) + "px";     // 쓰는 만큼 늘어남
  });
  $("homeText").addEventListener("keydown", function (e) { if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && this.value.trim()) { e.preventDefault(); sendText(this.value); } });
  $("textForm").onsubmit = function (e) { e.preventDefault(); if ($("homeText").value.trim()) sendText($("homeText").value); };
  function sendText(text) {
    var pw = pwOpt(); if (pw === false) return;
    $("homeTextGo").disabled = true;
    api("POST", "/api/transfers", { text: text, ttl: opts.ttl, max_downloads: opts.dl, password: pw, one_device: oneOpt() }).then(function (r) {
      $("homeText").value = "";
      S = { id: r.id, link: r.link, expires: r.expires, files: [], total: 0, text: true, done: true, live: {}, doneB: [] };
      show($("sLock"), !!r.locked); show($("sAdd"), false); show($("sBig"), false); showKeep(r);
      $("sLog").innerHTML = ""; show($("sLogPanel"), false); wsSend({ type: "watch", tid: r.id });
      show($("home"), false); show($("sending"), true); window.scrollTo(0, 0); pushInit();
      setPin(r);
      sendProgress(T("텍스트를 보냈어요. 받는 사람이 번호를 넣으면 바로 봐요."), 100, "done");
      $("sSpeed").textContent = T("{n}자", { n: text.length.toLocaleString() });
      $("sFiles").innerHTML = '<li><span class="ext k-txt">txt</span><div class="fmeta"><div class="fname">' + esc(text.slice(0, 80)) + "</div></div></li>";
      show($("sSum"), false); $("sFiles").className = "flist";
    }).catch(function (e) { $("homeTextGo").disabled = false; toast(e.message); });
  }
  function fileSent(i) {
    var n = S.doneB[i];
    for (var k in S.live) if (S.live[k].i === i) n += S.live[k].loaded;
    return Math.min(n, S.files[i].size);
  }
  function totalSent() { var n = 0; for (var i = 0; i < S.files.length; i++) n += fileSent(i); return n; }
  function bytesOf(i, c) { return Math.min(S.csz[i], S.files[i].size - c * S.csz[i]); }
  var thumbUrls = [];
  function sendSummary() {
    thumbUrls.forEach(function (u) { try { URL.revokeObjectURL(u); } catch (e) { } });
    thumbUrls = [];
    var n = S.files.length, many = n > 3, html = "", shown = 0;
    // 기기에 있는 원본으로 바로 그림 (서버 왕복 없음). 큰 사진은 구형 폰 메모리를 위해 건너뜀
    for (var i = 0; i < n && shown < 5; i++) {
      var f = S.files[i];
      if (/^image\/(jpeg|png|gif|webp)$/.test(f.type) && f.size < 15 * 1024 * 1024 && window.URL && URL.createObjectURL) {
        var u = URL.createObjectURL(f); thumbUrls.push(u);
        html += '<i style="background-image:url(' + u + ')"></i>'; shown++;
      }
    }
    if (!shown) html = extTag(S.files[0].name);
    $("sThumbs").innerHTML = html;
    $("sSumT").textContent = T("파일 {n}개, {size}", { n: n, size: size(S.total) });
    show($("sSum"), many); show($("sFilesT"), many);   // 1~3개면 목록 자체가 요약
    $("sFiles").className = "flist" + (many ? " folded" : "");
    $("sFilesT").textContent = T("목록 보기"); $("sFilesT").setAttribute("aria-expanded", "false");
  }
  $("sFilesT").onclick = function () {
    var open = $("sFiles").className.indexOf("folded") >= 0;
    $("sFiles").className = "flist" + (open ? "" : " folded");
    this.textContent = open ? T("접기") : T("목록 보기");
    this.setAttribute("aria-expanded", open ? "true" : "false");
  };
  function renderSendFiles() {
    $("sFiles").innerHTML = S.files.map(function (f, i) {
      var pct = f.size ? Math.floor(fileSent(i) * 100 / f.size) : 100;
      return '<li>' + extTag(f.name) + '<div class="fmeta"><div class="fname">' + esc(f.name) +
        '</div><div class="fsub">' + size(f.size) + "</div>" + (pct < 100 ? '<div class="fbar"><i style="width:' + pct + '%"></i></div>' : "") +
        '</div><span class="fstate' + (pct >= 100 ? " ok" : "") + '">' + (pct >= 100 ? T("완료") : pct + "%") + "</span></li>";
    }).join("");
  }
  // 티켓 안 상태: 올리는 중 → 받을 준비 완료 → (누가 받으면) ○○에서 받음
  function ticketState(kind, text) {
    var el = $("sTk"); if (!el) return;
    el.className = "tk-state " + kind;
    el.querySelector("span").textContent = text;
  }
  function sendProgress(label, pct, cls) {
    if (S && !S.gotBy) {
      if (cls === "done") ticketState("ok", T("받을 준비 완료"));
      else if (cls === "err") ticketState("warn", T("연결 확인 중"));
      else ticketState("up", pct == null ? T("올리는 중") : T("올리는 중 {pct}%", { pct: pct }));
    }
    $("sStatus").textContent = label;
    $("sPct").textContent = pct == null ? "" : pct + "%";
    $("sMeter").style.width = (pct == null ? 100 : pct) + "%";
    $("sMeter").parentNode.parentNode.className = "progress " + (cls || "");
  }
  function dur(sec) {
    sec = Math.round(sec);
    if (sec < 60) return T("{s}초", { s: sec });
    if (sec < 3600) return T("{m}분 {s}초", { m: Math.floor(sec / 60), s: sec % 60 });
    return T("{h}시간 {m}분", { h: Math.floor(sec / 3600), m: Math.floor(sec % 3600 / 60) });
  }
  function updateSendStatus() {
    if (!S || S.done) return;
    var sent = totalSent(), now = Date.now(), dt = (now - S.lastT) / 1000;
    if (dt >= 0.8) {   // 속도: 지수 이동 평균
      var inst = Math.max(0, sent - S.lastSent) / dt;
      S.speed = S.speed ? S.speed * 0.6 + inst * 0.4 : inst;
      S.lastSent = sent; S.lastT = now;
    }
    if (p2pActive) return;
    sendProgress(T("올리는 중 {done} / {total}", { done: size(sent), total: size(S.total) }), S.total ? Math.floor(sent * 100 / S.total) : 100, "");
    var sp = $("sSpeed");
    if (S.speed > 0) {
      sp.textContent = T("{speed}/s, 동시 {n}개", { speed: size(Math.round(S.speed)), n: S.par }) +
        (sent < S.total ? ", " + T("약 {t} 남음", { t: dur((S.total - sent) / S.speed) }) : "");
    } else sp.textContent = T("속도 재는 중");
  }

  // 번호 (30초마다 새로 발급)
  var pinTick = null, pinBusy = false;
  function setPin(r) {
    S.pinEnd = Date.now() + r.pin_ttl * 1000; S.pin = r.pin;
    var d = $("sDigits");
    d.innerHTML = r.pin.split("").map(function (c) { return "<b>" + c + "</b>"; }).join("");
    d.setAttribute("aria-label", T("받을 번호 {pin}", { pin: r.pin.split("").join(" ") }));
    d.classList.remove("fresh"); void d.offsetWidth; d.classList.add("fresh");
    $("sQr").src = "/api/qr.svg?d=" + encodeURIComponent(r.pin_url);
    clearInterval(pinTick); pinTick = setInterval(tickPin, 250); tickPin();
    setTimeout(bigPaint, 30);
  }
  function bigOpen(open) {
    show($("bigView"), open);
    document.documentElement.style.overflow = open ? "hidden" : "";
    if (open) { bigPaint(); $("bigX").focus(); }
  }
  function bigPaint() {
    if (!S || !S.pin || $("bigView").className.indexOf("hide") >= 0) return;
    $("bigD").innerHTML = S.pin.split("").map(function (c) { return "<b>" + c + "</b>"; }).join("");
    $("bigQr").src = $("sQr").src;
    $("bigU").textContent = BASE.replace(/^https?:\/\//, "") + "/" + S.pin;
  }
  $("sBig2").onclick = function () { bigOpen(true); };
  $("sDigits").onclick = function () { bigOpen(true); };
  $("bigX").onclick = function () { bigOpen(false); };
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && $("bigView").className.indexOf("hide") < 0) bigOpen(false); });
  function tickPin() {
    if (!S) return;
    var left = Math.max(0, S.pinEnd - Date.now()), sec = Math.ceil(left / 1000);
    $("sFuse").style.width = (left / (PIN_TTL * 10)) + "%";
    $("bigF").style.width = (left / (PIN_TTL * 10)) + "%";
    $("sFuse").parentNode.className = "fuse" + (sec <= 5 ? " low" : "");
    if (left > 0) $("sSec").textContent = T("{s}초 뒤 새 번호", { s: sec });
    if (left <= 0 && !pinBusy && !document.hidden && !S.canceled && !S.pinStop && Date.now() >= (S.pinNext || 0)) {
      pinBusy = true;
      api("POST", "/api/transfers/" + S.id + "/pin").then(function (r) { S.pinFail = 0; setPin(r); })
        .catch(function (e) {
          // 실패하면 간격을 늘려 가며 다시 (3초→최대 30초). 만료·삭제된 전송이면 멈춤
          S.pinStop = e.status === 410 || e.status === 404 || e.status === 401;
          S.pinFail = (S.pinFail || 0) + 1; S.pinNext = Date.now() + Math.min(30000, 3000 * Math.pow(2, Math.min(S.pinFail - 1, 4)));
          $("sSec").textContent = e.status === 410 || e.status === 404 ? T("보관 기간이 끝났어요") : T("새 번호를 받지 못했어요"); })
        .then(function () { pinBusy = false; });
    }
  }
  document.addEventListener("visibilitychange", function () { if (!document.hidden) { if (S) S.pinNext = 0; tickPin(); } });
  window.addEventListener("online", function () { if (S) S.pinNext = 0; });
  $("sCopy").onclick = function () { copyText(S.link); };
  var kakaoReady = null;
  function loadKakao() {
    if (kakaoReady) return kakaoReady;
    kakaoReady = new Promise(function (resolve, reject) {
      var sc = document.createElement("script");
      sc.src = "https://t1.kakaocdn.net/kakao_js_sdk/2.8.2/kakao.min.js";
      sc.integrity = "sha384-zt/G7/KfaRQ9dT/QIkS0ujMtzouJqzuSJcXVQu50x0rl/+mD1dc70AeOejVbMD9E";
      sc.crossOrigin = "anonymous";
      sc.onload = function () { try { if (!window.Kakao.isInitialized()) window.Kakao.init(C.kakaoJs); resolve(window.Kakao); } catch (e) { reject(e); } };
      sc.onerror = function () { kakaoReady = null; reject(new Error("load")); };
      document.head.appendChild(sc);
    });
    return kakaoReady;
  }
  // ---------------------------------------------------------- 공유: 카카오톡·이메일·문자·기타 (보낸 화면·내 전송 공용)
  // 카카오톡: JavaScript 키가 있으면 카카오 공유 카드, 없으면 폰의 공유 창(카카오톡 포함), PC 는 링크 복사 안내
  function shareInfo(what, until, link) {
    var who = me ? T("{name}님이 보낸 {what}", { name: me.nickname, what: what }) : what;
    return { title: who, text: who + "\n" + T("링크를 누르면 바로 받아요.") + (until ? " (" + until + ")" : ""), link: link };
  }
  function shareTo(kind, info) {
    if (kind === "kakao") {
      if (C.kakaoJs) {
        return loadKakao().then(function (K) {
          K.Share.sendDefault({ objectType: "feed",
            content: { title: info.title, description: T("링크를 누르면 바로 받아요."), imageUrl: BASE + "/static/og.jpg", link: { mobileWebUrl: info.link, webUrl: info.link } },
            buttons: [{ title: T("받기"), link: { mobileWebUrl: info.link, webUrl: info.link } }] });
        }).catch(function () { shareTo("other", info); });
      }
      if (navigator.share && IS_MOBILE) return navigator.share({ title: "SendPic", text: info.text, url: info.link }).catch(function () { });
      copyPlain(info.link); return toast(T("링크를 복사했어요. 카카오톡 대화창에 붙여 넣으세요."), "ok");
    }
    if (kind === "mail") {
      location.href = "mailto:?subject=" + encodeURIComponent("[SendPic] " + info.title) + "&body=" + encodeURIComponent(info.text + "\n\n" + info.link);
      return;
    }
    if (kind === "sms") {   // iOS 는 '&body=', 안드로이드는 '?body=' — 둘 다 읽히는 형식
      location.href = "sms:" + (/iPhone|iPad|iPod/.test(navigator.userAgent) ? "&" : "?") + "body=" + encodeURIComponent(info.text + " " + info.link);
      return;
    }
    if (navigator.share) return navigator.share({ title: "SendPic", text: info.text, url: info.link }).catch(function () { });
    copyText(info.link);
  }
  function sendInfo() {
    var what = S.text ? T("텍스트") : T("파일 {n}개", { n: S.files.length });
    return shareInfo(what, S.expires ? until(S.expires) : "", S.link);
  }
  show($("sSms"), IS_MOBILE); show($("sShare"), !!navigator.share);
  $("sKakaoT").onclick = function () { shareTo("kakao", sendInfo()); };
  $("sMail").onclick = function () { shareTo("mail", sendInfo()); };
  $("sSms").onclick = function () { shareTo("sms", sendInfo()); };
  $("sShare").onclick = function () { shareTo("other", sendInfo()); };
  // QR 이미지: 링크 QR + 받는 법 + 보관 기한을 한 장의 그림으로 (단톡방·게시판에 올리기 좋게). 번호는 30초마다 바뀌어 넣지 않음
  $("sImg").onclick = function () {
    if (!S || !S.link) return;
    var W = 1080, H = 1350, cv = document.createElement("canvas"); cv.width = W; cv.height = H;
    var c = cv.getContext("2d"), img = new Image(), info = sendInfo();
    img.onload = function () {
      c.fillStyle = "#FFFFFF"; c.fillRect(0, 0, W, H);
      c.fillStyle = "#3346E8"; c.fillRect(0, 0, W, 18);
      var font = '"Pretendard Variable", Pretendard, -apple-system, "Apple SD Gothic Neo", "Noto Sans KR", sans-serif';
      c.fillStyle = "#111827"; c.textAlign = "center";
      c.font = "800 64px " + font; c.fillText("SendPic", W / 2, 140);
      c.font = "600 44px " + font; c.fillStyle = "#1F2937"; wrapText(c, info.title, W / 2, 230, W - 160, 56);
      c.drawImage(img, (W - 640) / 2, 330, 640, 640);
      c.font = "600 40px " + font; c.fillStyle = "#374151"; c.fillText(T("카메라로 찍으면 바로 받아요"), W / 2, 1050);
      c.font = "500 30px " + font; c.fillStyle = "#6B7280";
      c.fillText(S.link.replace(/^https?:\/\//, ""), W / 2, 1110);
      if (S.expires) c.fillText(until(S.expires), W / 2, 1160);
      cv.toBlob(function (b) {
        if (!b) return;
        var f = null; try { f = new File([b], "SendPic-QR.png", { type: "image/png" }); } catch (e) { }
        if (f && navigator.canShare && navigator.canShare({ files: [f] }) && IS_MOBILE) {
          navigator.share({ files: [f], title: "SendPic" }).catch(function () { });
        } else {
          var a = document.createElement("a"); a.href = URL.createObjectURL(b); a.download = "SendPic-QR.png";
          document.body.appendChild(a); a.click(); a.remove(); setTimeout(function () { URL.revokeObjectURL(a.href); }, 4000);
          toast(T("QR 이미지를 저장했어요"), "ok");
        }
      }, "image/png");
    };
    img.onerror = function () { toast(T("QR 이미지를 만들지 못했어요")); };
    img.src = "/api/qr.svg?d=" + encodeURIComponent(S.link);
  };
  function wrapText(c, text, x, y, maxW, lh) {
    var line = "", out = [];
    for (var i = 0; i < text.length; i++) {
      var t2 = line + text[i];
      if (c.measureText(t2).width > maxW && line) { out.push(line); line = text[i]; } else line = t2;
    }
    if (line) out.push(line);
    out.slice(0, 2).forEach(function (l, k) { c.fillText(l, x, y + k * lh); });
  }
  $("sHome").onclick = function () {
    if (S && !S.done && !confirm(T("아직 올리는 중이에요. 나가면 올리기가 멈춰요. 나갈까요?"))) return;
    S && (S.canceled = !S.done); location.href = "/";
  };
  $("sDel").onclick = function () {
    if (!confirm(T("이 전송을 삭제할까요? 받는 사람도 더 이상 받을 수 없어요."))) return;
    S.canceled = true;
    api("DELETE", "/api/transfers/" + S.id).then(function () { location.href = "/"; }).catch(function (e) { toast(e.message); });
  };
  window.addEventListener("beforeunload", function (e) { if (S && !S.done && !S.canceled) { e.preventDefault(); e.returnValue = ""; } });

  // 조각 하나 올리기 (XHR: 구형 Safari에서도 업로드 진행률 제공)
  // 조각 무결성: 보내기 전에 SHA-256 을 계산해 함께 보냄 → 서버가 다르면 저장 안 하고 422 → 다시 보냄
  var CAN_HASH = !!(window.crypto && crypto.subtle && window.isSecureContext && window.FileReader);
  function readBuf(blob) {
    return new Promise(function (resolve, reject) {
      var r = new FileReader();
      r.onload = function () { resolve(r.result); };
      r.onerror = function () { reject(new Error("read")); };
      r.readAsArrayBuffer(blob);
    });
  }
  function hex(buf) {
    var b = new Uint8Array(buf), out = "";
    for (var k = 0; k < b.length; k++) out += (b[k] < 16 ? "0" : "") + b[k].toString(16);
    return out;
  }
  function putChunk(i, c, blob, key) {
    if (!CAN_HASH) return sendChunk(i, c, blob, key, "");
    return readBuf(blob).then(function (buf) {
      return crypto.subtle.digest("SHA-256", buf).then(function (h) { return sendChunk(i, c, buf, key, hex(h)); });
    }, function () {   // 고른 뒤 파일이 지워지거나 바뀜(구글 포토·클라우드 파일은 권한이 풀리기도 함): 한 번 더 읽어 보고 안 되면 알려 줌
      return new Promise(function (ok) { setTimeout(ok, 1200); }).then(function () { return readBuf(S.files[i].slice(0, Math.min(1024, S.files[i].size))); }).then(function () {
        return sendChunk(i, c, blob, key, "");
      }, function () { var er = new Error(T("{name} 파일을 읽을 수 없어요. 옮겨졌거나 지워졌을 수 있어요. 새로 보내기로 다시 고르세요.", { name: S.files[i].name })); er.fatal = er.lost = true; throw er; });
    });
  }
  function sendChunk(i, c, body, key, sha) {
    return new Promise(function (resolve, reject) {
      var x = new XMLHttpRequest();
      x.open("PUT", "/api/transfers/" + S.id + "/files/" + S.ids[i] + "/chunks/" + c);
      if (sha) x.setRequestHeader("X-Chunk-SHA256", sha);
      var len = body.byteLength || body.size || 0;
      // 느린 망(테더링·지하철)도 끝낼 수 있게: 최소 16KB/s 를 가정한 시간 + 60초
      x.withCredentials = true; x.timeout = Math.max(90000, 60000 + Math.ceil(len / 16384) * 1000);
      var lastP = Date.now();
      var stallT = setInterval(function () {   // 25초 동안 1바이트도 안 나가면 연결이 죽은 것 → 끊고 다른 연결로
        if (Date.now() - lastP > 25000) { clearInterval(stallT); x.stalled = true; try { x.abort(); } catch (e) { } }
      }, 2000);
      INFLIGHT.push(x);
      function done() { clearInterval(stallT); var k = INFLIGHT.indexOf(x); if (k >= 0) INFLIGHT.splice(k, 1); }
      x.upload.onprogress = function (e) { lastP = Date.now(); if (S.live[key]) S.live[key].loaded = e.loaded; };
      x.onload = function () {
        done();
        if (x.status === 200) return resolve();
        var j = {}; try { j = JSON.parse(x.responseText); } catch (e) { }
        var er = new Error(j.detail || T("올리지 못했어요 ({code})", { code: x.status })); er.status = x.status;
        if (x.status === 429 || x.status === 503) {
          var ra = parseFloat(x.getResponseHeader("Retry-After") || "");
          er.retryAfter = Math.min(30000, Math.max(1000, (isNaN(ra) ? 3 : ra) * 1000));
        }
        reject(er);
      };
      x.onerror = x.ontimeout = x.onabort = function () {
        done();
        var er = new Error("net");
        if (x.stalled) { er.stalled = true; stat("stall_abort"); }
        if (x.netSwitch) er.netSwitch = true;
        reject(er);
      };
      x.send(body);
    });
  }

  // 병렬 업로드: 조각을 동시에 여러 개 올리고, 속도를 재면서 동시 개수를 늘리거나 줄인다 (AIMD)
  function uploadParallel() {
    var jobs = [];
    S.files.forEach(function (f, i) {
      for (var c = 0, n = Math.ceil(f.size / S.csz[i]); c < n; c++) if (!S.have[i][c]) jobs.push({ i: i, c: c, tries: 0 });
    });
    var next = 0, active = 0, retry = [], tune = { t: Date.now(), speed: 0, up: false }, waitPump = false;
    return new Promise(function (resolve, reject) {
      var finished = false;
      function finish(ok, err) { if (finished) return; finished = true; window.removeEventListener("online", pump); ok ? resolve() : reject(err); }
      function adapt() {
        var now = Date.now();
        if (now - tune.t < 3000 || !S.speed) return;
        if (tune.up && S.speed < tune.speed * 0.95 && S.par > 1) S.par--;          // 늘렸더니 느려짐 → 되돌림
        else if (S.par < PAR_MAX && (!tune.speed || S.speed > tune.speed * 1.05)) { S.par++; tune.up = true; tune.speed = S.speed; tune.t = now; return; }
        tune.up = false; tune.speed = S.speed; tune.t = now;
      }
      function pump() {
        if (finished) return;
        if (S.canceled) return finish(false, new Error("canceled"));
        if (S.paused) { setTimeout(pump, 400); return; }
        var lim = p2pActive ? 1 : S.par;   // 기기끼리 바로 보내는 동안엔 서버 업로드를 1개로 줄여 계속 (끊기면 서버 쪽이 살아 있게)
        while (active < lim && (retry.length || next < jobs.length)) run(retry.length ? retry.shift() : jobs[next++]);
        if (lim < S.par && !waitPump && (retry.length || next < jobs.length)) {   // 바로 보내기가 끝나면 다시 동시 개수 늘림
          waitPump = true; setTimeout(function () { waitPump = false; pump(); }, 1000);
        }
        if (!active && next >= jobs.length && !retry.length) finish(true);
      }
      function run(job) {
        active++;
        var f = S.files[job.i], cs = S.csz[job.i], off = job.c * cs, end = Math.min(off + cs, f.size), key = job.i + ":" + job.c;
        S.live[key] = { i: job.i, loaded: 0 };
        putChunk(job.i, job.c, f.slice(off, end), key).then(function () {
          delete S.live[key]; active--;
          S.doneB[job.i] += end - off; S.have[job.i][job.c] = 1;
          adapt(); pump();
        }, function (e) {
          delete S.live[key]; active--;
          if (e.fatal || e.status === 507 || e.status === 401 || e.status === 403 || e.status === 404 || e.status === 410 || e.status === 400) return finish(false, e);
          if (e.status === 422 && job.tries >= 5) return finish(false, new Error(T("같은 조각이 계속 손상돼요. 네트워크를 바꿔 다시 시도해 주세요.")));
          if (e.retryAfter) {   // 429/503: 서버·Cloudflare가 알려준 만큼 쉬고 다시 (동시 개수도 줄임)
            S.par = Math.max(1, S.par - 1); retry.push(job);
            sendProgress(T("요청이 많아 잠시 쉬는 중"), null, "err");
            setTimeout(pump, e.retryAfter); return;
          }
          if (e.netSwitch) { retry.push(job); setTimeout(pump, 300); return; }      // 망 전환: 바로 새 망으로 다시
          job.tries++; stat("upload_retry");
          S.par = Math.max(1, Math.floor(S.par / 2));                              // 오류 → 동시 개수 절반
          tune.t = Date.now(); tune.up = false;
          retry.push(job);
          sendProgress(navigator.onLine === false ? T("인터넷 연결을 기다리는 중") : T("연결이 불안정해요. 다시 잇는 중"), null, "err");
          setTimeout(pump, Math.min(30000, 800 * Math.pow(2, Math.min(job.tries, 6))));
        });
      }
      window.addEventListener("online", pump);
      pump();
    });
  }

  $("sRetry").onclick = function () {   // 멈춘 업로드: 남은 조각만 이어서
    if (!S || S.done || S.running) return;
    S.live = {}; S.par = 1; S.started = Date.now(); S.startSent = totalSent(); S.lastSent = S.startSent;
    keepAwake(true); uploadAll();
  };
  async function uploadAll() {
    S.running = true; show($("sRetry"), false);
    var ticker = setInterval(function () { updateSendStatus(); renderSendFiles(); }, 400);
    try {
      await uploadParallel();
      var cr = await apiRetry("POST", "/api/transfers/" + S.id + "/complete", undefined, function () {
        sendProgress(navigator.onLine === false ? T("다 올렸어요. 인터넷이 다시 연결되면 마무리해요") : T("마무리하는 중이에요. 연결이 불안정해 다시 시도해요"), null, "p2p");
      }), scanState = cr.scan;
      S.done = true; keepAwake(false); renderSendFiles();
      var moved = S.total - (S.startSent || 0);
      $("sSpeed").textContent = moved > 0 ? T("평균 {speed}/s", { speed: size(Math.round(moved / Math.max(1, (Date.now() - S.started) / 1000))) }) : "";
      show($("sAdd"), true);
      S.scanning = !!scanState;
      if (S.scanning) sendProgress(T("다 올렸어요. 바이러스 검사 중이에요"), 100, "p2p");
      else if (!p2pActive) sendProgress(T("다 올렸어요. 받는 사람이 번호를 넣으면 바로 받아요."), 100, "done");
    } catch (e) {
      if (e.message !== "canceled") {
        keepAwake(false);
        sendProgress(e.message === "net" ? T("올리지 못했어요. 연결을 확인하세요.") : e.status === 401 ? T("로그인이 풀렸어요. 새 탭에서 다시 로그인한 뒤 이어서 올리세요.") : e.message, null, "err");
        if (!e.lost && e.status !== 404 && e.status !== 410) show($("sRetry"), true);   // 올린 데까지는 서버에 남아 있음
      }
    } finally { S.running = false; clearInterval(ticker); }
  }

  // ---------------------------------------------------------- 내 전송
  // 이번 달 통계 + 보관 용량
  function loadStats() {
    api("GET", "/api/my/stats").then(function (s) {
      var el = $("mineStats"); if (!el) return;
      var pct = s.quota ? Math.min(100, Math.round(s.stored * 100 / s.quota)) : 0;
      el.innerHTML = '<div class="st-cells"><div><b>' + s.sent + "</b><span>" + T("이번 달 보냄") + "</span></div>" +
        "<div><b>" + size(s.bytes) + "</b><span>" + T("보낸 용량") + "</span></div>" +
        "<div><b>" + s.got + "</b><span>" + T("받아 간 횟수") + "</span></div>" +
        (s.inbox ? "<div><b>" + s.inbox + "</b><span>" + T("요청함으로 받음") + "</span></div>" : "") + "</div>" +
        (s.quota ? '<div class="st-bar" role="meter" aria-valuemin="0" aria-valuemax="100" aria-valuenow="' + pct + '" aria-label="' + esc(T("보관 용량")) + '"><i style="width:' + pct + '%"></i></div>' +
          '<p class="st-q">' + T("보관 중 {used} / {quota}", { used: size(s.stored), quota: size(s.quota) }) + "</p>"
          : '<p class="st-q">' + T("내 저장소에 보관 중이라 서버 한도가 없어요") + "</p>");
      show(el, true);
    }).catch(function () { });
  }
  var MINE_FEW = 3, mineAll = false;
  function mineOpen(on) {
    mineAll = on; $("mineAllT").textContent = on ? T("접기") : T("모두 보기"); $("mineAllT").setAttribute("aria-expanded", on ? "true" : "false");
    if (!on) mineSelect(false);
    loadMine();
  }
  $("mineAllT").onclick = function () { mineOpen(!mineAll); };
  function loadMine() {
    if (mineAll) loadStats(); else show($("mineStats"), false);
    api("GET", "/api/my").then(function (r) {
      var ul = $("mine");
      show(MINE, r.items.length > 0);
      if (!r.items.length) { mineSelect(false); ul.innerHTML = ""; return; }
      mineItems = {};
      show($("mineTools"), mineAll && r.items.length > 1);
      show($("mineQ"), r.items.length > 3); show($("mineF"), r.items.length > 3);
      if (r.items.length < 2 && mineSel) mineSelect(false);
      var qv = ($("mineQ").value || "").trim().toLowerCase();
      var list = !mineAll ? r.items.slice(0, MINE_FEW) : r.items.filter(function (t) {
        if (mineFilter === "none" && t.downloads > 0) return false;
        if (mineFilter === "got" && !t.downloads) return false;
        return !qv || (t.first || "").toLowerCase().indexOf(qv) >= 0 || (t.kind === "text" && T("텍스트").toLowerCase().indexOf(qv) >= 0);
      });
      r.items.forEach(function (t) { mineItems[t.id] = t; });
      mineShown = list.map(function (t) { return t.id; });
      if (mineSel) { Object.keys(mineSel).forEach(function (k) { if (mineShown.indexOf(k) < 0) delete mineSel[k]; }); selPaint(); }
      if (!list.length) { ul.innerHTML = '<li class="empty"><p>' + T("조건에 맞는 전송이 없어요.") + "</p></li>"; return; }
      ul.innerHTML = list.map(function (t) {
        mineItems[t.id] = t;
        var dl = t.max_downloads ? T("{n}/{max}번 받음", { n: t.downloads, max: t.max_downloads }) : T("{n}번 받음", { n: t.downloads });
        var ready = t.status === "ready";
        var thumb = t.thumbs && t.thumbs.length ? '<span class="mthumb stack' + Math.min(t.thumbs.length, 3) + '">' + t.thumbs.map(function (fid) {
          return '<img src="/t/' + t.id + "/" + fid + '?s=240" alt="" loading="lazy">'; }).join("") + "</span>"
          : '<span class="mthumb">' + (t.kind === "text" ? '<span class="ext k-txt">txt</span>' : extTag(t.first)) + "</span>";
        var badge = (!ready ? '<span class="mbadge' + (t.live ? "" : " warn") + '">' + (t.live ? T("올리는 중 {pct}%", { pct: t.pct }) : T("{pct}%에서 멈춤", { pct: t.pct })) + "</span>" : t.premium ? '<span class="mbadge">' + T("{n}일 보관", { n: C.premiumDays }) + "</span>"
          : t.big ? '<span class="mbadge warn">' + T("하루 안에 삭제") + "</span>" : "") +
          (t.via_req ? '<span class="mbadge req">' + esc(T("{name}님이 올림", { name: t.from_name || T("누군가") })) + "</span>" : "") +
          (t.one_device ? '<span class="mbadge">' + T("한 기기에서만") + "</span>" : "") +
          (t.locked ? '<span class="mbadge">' + T("비밀번호") + "</span>" : "") +
          (t.replies && t.replies.length ? '<span class="mreply">' + esc(t.replies[0].text) + "</span>" : "");
        var name = t.kind === "text" ? T("텍스트") : t.first;
        return '<li class="mcard" data-id="' + t.id + '">' + (mineSel ? '<button class="ck' + (mineSel[t.id] ? " on" : "") + '" type="button" role="checkbox" aria-checked="' +
          (mineSel[t.id] ? "true" : "false") + '" aria-label="' + esc(T("{name} 고르기", { name: name })) + '" data-a="sel"></button>' : "") + thumb + '<div class="mbody"><div class="mt">' +
          esc(t.kind === "text" ? T("텍스트") : t.first + (t.count > 1 ? " " + T("외 {n}개", { n: t.count - 1 }) : "")) + "</div>" +
          '<div class="ms">' + (t.kind === "text" ? "" : size(t.total) + (ready ? " · " : "")) + (ready ? esc(until(t.expires)) : "") + "</div>" +
          '<div class="ms">' + (ready || t.downloads ? dl : "") + (t.last_at ? " · " + T("최근 {device} {time}", { device: esc(T(t.last_device)), time: hm(t.last_at) }) : "") + "</div>" + badge + "</div>" +
          '<div class="mact">' + (ready ? '<button class="chip acc" data-a="pin">' + T("번호 받기") + "</button>" + (t.kind === "files" ? '<button class="chip" data-a="add">+ ' + T("파일 추가") + "</button>" : "") : !t.live && !t.via_req ? '<button class="chip acc" data-a="resume">' + T("이어서 올리기") + "</button>" : "") +
          '<button class="more" data-a="more" aria-label="' + esc(T("더 보기")) + '"><i></i><i></i><i></i></button></div>' +
          '<div class="livepin" aria-live="polite"></div></li>';
      }).join("");
    }).catch(function () { });
  }
  var mineItems = {}, mineFilter = "all", mineQT = null, mineSel = null, mineShown = [];
  // 여러 개 골라 한꺼번에 삭제
  function mineSelect(on) {
    mineSel = on ? {} : null;
    $("mineSelBtn").textContent = on ? T("선택 끝내기") : T("선택");
    $("mineSelBtn").setAttribute("aria-pressed", on ? "true" : "false");
    $("mine").classList.toggle("selecting", !!on);
    show($("mineSelBar"), !!on);
    if (on) selPaint();
  }
  function selPaint() {
    var n = Object.keys(mineSel).length;
    $("mineSelN").textContent = T("{n}개 선택", { n: n });
    $("mineSelDel").disabled = !n;
    $("mineSelAll").textContent = n && n === mineShown.length ? T("전체 해제") : T("전체 선택");
    [].forEach.call($("mine").querySelectorAll(".ck"), function (c) {
      var on = !!mineSel[closest(c, "li").getAttribute("data-id")];
      c.classList.toggle("on", on); c.setAttribute("aria-checked", on ? "true" : "false");
    });
  }
  $("mineSelBtn").onclick = function () { mineSelect(!mineSel); loadMine(); };
  $("mineSelAll").onclick = function () {
    var all = Object.keys(mineSel).length === mineShown.length; mineSel = {};
    if (!all) mineShown.forEach(function (id) { mineSel[id] = 1; });
    selPaint();
  };
  $("mineSelDel").onclick = function () {
    var ids = Object.keys(mineSel);
    if (!ids.length || !confirm(T("고른 {n}개 전송을 삭제할까요? 받는 사람도 더는 받을 수 없어요.", { n: ids.length }))) return;
    api("POST", "/api/transfers/delete", { ids: ids }).then(function (r) {
      toast(T("{n}개를 삭제했어요", { n: r.deleted }), "ok"); mineSelect(false); loadMine();
    }).catch(function (e) { toast(e.message); });
  };
  // 보낸 뒤 설정 바꾸기
  function openEdit(id) {
    var t = mineItems[id], dl = t.max_downloads, opts = [0, 1, 5, 10];
    if (opts.indexOf(dl) < 0) opts.push(dl);
    function sw(k, on, label) { return '<button class="switch" type="button" id="' + k + '" role="switch" aria-checked="' + (on ? "true" : "false") + '" aria-label="' + esc(label) + '"><i></i></button>'; }
    openSheet("<h3>" + T("설정 바꾸기") + '</h3><p class="sub">' + T("링크는 그대로예요. 바꾸면 바로 적용돼요.") + '</p><form class="ed" id="edF">' +
      '<div class="opt"><span class="opt-l">' + T("비밀번호") + "</span>" + sw("edPwS", t.locked, T("비밀번호로 잠그기")) +
      '<input class="pw-in' + (t.locked ? "" : " hide") + '" id="edPw" type="password" autocomplete="new-password" maxlength="64" placeholder="' + esc(t.locked ? T("바꿀 때만 새 비밀번호 (4자 이상)") : T("받는 사람이 넣을 비밀번호 (4자 이상)")) + '" aria-label="' + esc(T("비밀번호")) + '"></div>' +
      '<div class="opt"><span class="opt-l">' + T("받기 횟수") + '</span><div class="seg mini" id="edDl">' + opts.map(function (n) {
        return '<button type="button" data-v="' + n + '"' + (n === dl ? ' class="on"' : "") + ">" + (n ? T("{n}번", { n: n }) : T("제한 없음")) + "</button>"; }).join("") + "</div></div>" +
      '<div class="opt"><span class="opt-l">' + T("한 기기에서만") + "</span>" + sw("edOne", t.one_device, T("처음 연 한 기기에서만 받게 하기")) +
      (t.one_device && t.device_used ? '<button class="lnk" type="button" id="edDev">' + T("다른 기기로 바꿔 주기") + "</button>" : "") + "</div>" +
      (t.kind === "files" ? '<div class="opt opt-memo"><label class="opt-l" for="edNote">' + T("메모") + '</label><textarea class="pw-in note-in" id="edNote" rows="2" maxlength="200">' + esc(t.note || "") + "</textarea></div>" : "") +
      '<div class="row"><button class="btn primary" type="submit">' + T("저장") + '</button><button class="btn ghost" type="button" id="edX">' + T("닫기") + "</button></div></form>");
    function flip(k, fn) { $(k).onclick = function () { var on = this.getAttribute("aria-checked") !== "true"; this.setAttribute("aria-checked", on ? "true" : "false"); if (fn) fn(on); }; }
    function on(k) { return $(k).getAttribute("aria-checked") === "true"; }
    flip("edPwS", function (v) { show($("edPw"), v); if (v) $("edPw").focus(); }); flip("edOne");
    $("edX").onclick = closeSheet;
    $("edDl").onclick = function (e) { var b = closest(e.target, "button"); if (!b) return; dl = +b.getAttribute("data-v"); [].forEach.call(this.children, function (x) { x.classList.toggle("on", x === b); }); };
    function save(body) {
      return api("PATCH", "/api/transfers/" + id, body).then(function () { closeSheet(); toast(T("바꿨어요"), "ok"); loadMine(); }).catch(function (er) { toast(er.message); });
    }
    if ($("edDev")) $("edDev").onclick = function () {
      if (confirm(T("지금 묶인 기기를 풀까요? 다음에 링크를 여는 기기 한 대가 새로 묶여요."))) save({ reset_device: true });
    };
    $("edF").onsubmit = function (e) {
      e.preventDefault();
      var b = {}, pw = $("edPw").value;
      if (on("edPwS")) {
        if (pw) b.password = pw; else if (!t.locked) { toast(T("비밀번호를 넣어 주세요.")); $("edPw").focus(); return; }
      } else if (t.locked) b.password = "";
      if (dl !== t.max_downloads) b.max_downloads = dl;
      if (on("edOne") !== t.one_device) b.one_device = on("edOne");
      if ($("edNote") && $("edNote").value !== (t.note || "")) b.note = $("edNote").value;
      if (!Object.keys(b).length) return closeSheet();
      save(b);
    };
  }
  // 보낸 전송에서 파일 하나씩 빼기
  function openFiles(id) {
    api("GET", "/api/r/" + id).then(function (r) {
      openSheet("<h3>" + T("파일 빼기") + '</h3><p class="sub">' + T("뺀 파일은 바로 지워지고, 링크와 나머지 파일은 그대로예요.") + '</p><ul class="rq-files" id="mfL">' + r.files.map(function (f) {
        return "<li>" + extTag(f.name) + '<span class="fname">' + esc(f.name) + '</span><span class="fsub">' + size(f.size) + "</span>" +
          (r.files.length > 1 ? '<button class="lnk" data-i="' + f.id + '" data-n="' + esc(f.name) + '" type="button">' + T("빼기") + "</button>" : "") + "</li>";
      }).join("") + '</ul><div class="row"><button class="btn ghost" id="mfX">' + T("닫기") + "</button></div>");
      $("mfX").onclick = closeSheet;
      $("mfL").onclick = function (e) {
        var b = closest(e.target, "button"); if (!b) return;
        if (!confirm(T("{name} 파일을 뺄까요? 되돌릴 수 없어요.", { name: b.getAttribute("data-n") }))) return;
        b.disabled = true;
        api("DELETE", "/api/transfers/" + id + "/files/" + b.getAttribute("data-i")).then(function () { toast(T("파일을 뺐어요"), "ok"); loadMine(); openFiles(id); })
          .catch(function (er) { b.disabled = false; toast(er.message); });
      };
    }).catch(function (e) { toast(e.message); });
  }
  $("mineQ").addEventListener("input", function () { clearTimeout(mineQT); mineQT = setTimeout(loadMine, 200); });
  $("mineF").addEventListener("click", function (e) {
    var b = closest(e.target, "button"); if (!b) return;
    mineFilter = b.getAttribute("data-f");
    [].forEach.call(this.children, function (x) { x.classList.toggle("on", x === b); x.setAttribute("aria-selected", x === b); });
    loadMine();
  });
  function mineMore(li, id) {
    var t = mineItems[id] || {}, ready = t.status === "ready", btn = function (a, label, cls) {
      return '<button class="mi' + (cls ? " " + cls : "") + '" data-a="' + a + '">' + label + "</button>"; };
    openSheet("<h3>" + esc(t.kind === "text" ? T("텍스트") : t.first + (t.count > 1 ? " " + T("외 {n}개", { n: t.count - 1 }) : "")) + "</h3>" +
      '<div class="mlist">' + (ready ? '<a class="mi" href="/r/' + id + '">' + T("내려받기") + "</a>" + btn("copy", T("링크 복사")) +
        '<div class="mshare">' + btn("sh-kakao", T("카카오톡"), "kk") + btn("sh-mail", T("이메일")) + (IS_MOBILE ? btn("sh-sms", T("문자")) : "") + "</div>" + (t.big || t.premium ? "" : btn("ext", T("{days}일 보관 · {n}픽", { days: C.premiumDays, n: C.extendCost })))
        : "") + (t.kind === "files" && t.count > 1 ? btn("files", T("파일 빼기")) : "") +
        (ready ? btn("edit", T("설정 바꾸기")) + btn("relink", T("새 링크로 바꾸기")) + btn("log", T("받은 기록")) : "") + btn("del", T("삭제"), "rm") + "</div>" +
      '<div class="row"><button class="btn ghost" id="shCloseM">' + T("닫기") + "</button></div>");
    $("shCloseM").onclick = closeSheet;
    $("sheet").querySelector(".mlist").onclick = function (e) {
      var b = closest(e.target, "button"); if (!b) return;
      var a = b.getAttribute("data-a"); if (a !== "log" && a !== "edit" && a !== "files") closeSheet();
      mineAct(a, id, li);
    };
  }
  $("mine").addEventListener("click", function (e) {
    var b = closest(e.target, "button"); if (!b) return;
    var li = closest(b, "li"), id = li.getAttribute("data-id"), a = b.getAttribute("data-a");
    if (a === "more") return mineMore(li, id);
    if (a === "sel") { if (mineSel[id]) delete mineSel[id]; else mineSel[id] = 1; return selPaint(); }
    mineAct(a, id, li);
  });
  function mineAct(a, id, li) {
    if (/^sh-/.test(a)) {
      var t = mineItems[id] || {};
      return shareTo(a.slice(3), shareInfo(t.kind === "text" ? T("텍스트") : T("파일 {n}개", { n: t.count || 1 }), until(t.expires), BASE + "/r/" + id));
    }
    if (a === "copy") copyText(BASE + "/r/" + id);
    if (a === "edit") return openEdit(id);
    if (a === "files") return openFiles(id);
    if (a === "relink") {
      if (!confirm(T("새 링크를 만들까요? 예전 링크와 번호는 바로 못 쓰게 돼요."))) return;
      return api("POST", "/api/transfers/" + id + "/relink", {}).then(function (r) { copyText(r.link); toast(T("새 링크를 만들고 복사했어요"), "ok"); loadMine(); })
        .catch(function (er) { toast(er.message); });
    }
    if (a === "add") { addTarget = id; $("addInput").click(); }
    if (a === "resume") {
      var u = mineItems[id] || {}, names = (u.left || []).join(", ") + (u.left_n > 3 ? " " + T("외 {n}개", { n: u.left_n - 3 }) : "");
      openSheet("<h3>" + T("이어서 올리기") + '</h3><p class="sub">' + T("덜 올라온 파일을 다시 고르면 남은 부분만 올려요.") + '</p><p class="rs-n">' + esc(names) + '</p><div class="row"><button class="btn ghost" id="rsX">' + T("닫기") + '</button><button class="btn primary" id="rsGo">' + T("파일 고르기") + "</button></div>");
      $("rsX").onclick = closeSheet;
      $("rsGo").onclick = function () { resumeTarget = id; closeSheet(); $("resumeInput").click(); };
    }
    if (a === "ext") keepLonger(id, function () { loadMine(); });
    if (a === "log") api("GET", "/api/transfers/" + id + "/events").then(function (r) {
      openSheet("<h3>" + T("받은 기록") + "</h3>" + (r.events.length ? '<ul class="log">' + r.events.map(function (e) { return logLine(e, false); }).join("") + "</ul>"
        : '<p class="sub">' + T("아직 아무도 받지 않았어요.") + "</p>") + '<div class="row"><button class="btn ghost" id="shClose2">' + T("닫기") + "</button></div>");
      $("shClose2").onclick = closeSheet;
    }).catch(function (er) { toast(er.message); });
    if (a === "del" && confirm(T("이 전송을 삭제할까요?"))) api("DELETE", "/api/transfers/" + id).then(loadMine).catch(function (er) { toast(er.message); });
    if (a === "pin") api("POST", "/api/transfers/" + id + "/pin").then(function (r) {
      var sp = li.querySelector(".livepin"), left = r.pin_ttl;
      clearInterval(sp._iv);
      sp.innerHTML = '<span class="lp-l">' + T("받을 번호") + '</span><b>' + esc(r.pin) + '</b><span class="lp-s"></span>';
      li.className = "mcard pinned";
      var tick = function () {
        sp.querySelector(".lp-s").textContent = T("{s}초", { s: left });
        if (left-- <= 0) { clearInterval(sp._iv); sp.innerHTML = ""; li.className = "mcard"; }
      };
      tick(); sp._iv = setInterval(tick, 1000);
    }).catch(function (er) { toast(er.message); });
  }

  // ---------------------------------------------------------- 같은 Wi-Fi: 시그널링
  var ws = null, peers = [], wsQueue = [], wsRetry = 0, pingT = null;

  // ---------------------------------------------------------- 망 전환 (Wi-Fi ↔ 셀룰러 ↔ 핫스팟)
  // 망이 바뀌면 예전 망으로 열린 연결은 응답 없이 매달려 시간 초과까지 기다리게 됨 (대시픽에서 겪은 문제).
  // → 진행 중인 조각 업로드를 바로 끊고 새 망으로 다시 보내고, 신호 연결도 바로 새로 맺는다.
  var INFLIGHT = [], lastNetSig = netSig(), netT = null;
  function netSig() {
    var c = navigator.connection || navigator.mozConnection || navigator.webkitConnection;
    return c ? [c.type || "", c.effectiveType || "", c.rtt || "", c.downlink || ""].join("/") : "";
  }
  function onNetChange(reason) {
    clearTimeout(netT);
    netT = setTimeout(function () {         // 전환 중 여러 번 오는 이벤트를 한 번으로
      var sig = netSig();
      if (reason === "change" && sig.split("/")[0] === lastNetSig.split("/")[0]) { lastNetSig = sig; return; }   // 같은 망 안의 품질 변화는 무시
      lastNetSig = sig;
      wsKick();
      if (INFLIGHT.length) {
        stat("net_switch");
        INFLIGHT.slice().forEach(function (x) { x.netSwitch = true; try { x.abort(); } catch (e) { } });
        if (S && !S.done) sendProgress(T("네트워크가 바뀌었어요. 새 연결로 이어서 올려요"), null, "p2p");
      }
    }, 800);
  }
  window.addEventListener("online", function () { onNetChange("online"); });
  var conn = navigator.connection || navigator.mozConnection || navigator.webkitConnection;
  if (conn && conn.addEventListener) conn.addEventListener("change", function () { onNetChange("change"); });
  document.addEventListener("visibilitychange", function () { if (!document.hidden) wsKick(); });

  // 통계: 직접 전송 성공률·망 전환 횟수를 서버로 (묶어서 보냄)
  var statQ = [], statT = null;
  function stat(k) {
    statQ.push(k);
    clearTimeout(statT);
    statT = setTimeout(function () { var ks = statQ.splice(0, 10); if (ks.length) api("POST", "/api/stat", { k: ks }).catch(function () { }); }, 1500);
  }
  function statFlush() {   // 탭을 닫거나 다른 앱으로 넘어갈 때 남은 통계를 잃지 않게
    if (!statQ.length) return;
    var body = JSON.stringify({ k: statQ.splice(0, 10) }); clearTimeout(statT);
    if (navigator.sendBeacon) navigator.sendBeacon("/api/stat", new Blob([body], { type: "application/json" }));
  }
  window.addEventListener("pagehide", statFlush);
  document.addEventListener("visibilitychange", function () { if (document.hidden) statFlush(); });
  // 직접 연결이 어떤 길로 이어졌는지 (host=같은 Wi-Fi·핫스팟 안, srflx/prflx=인터넷 경유 직접, relay=중계)
  function p2pPairType(pc) {
    if (!pc.getStats) return;
    setTimeout(function () {
      pc.getStats().then(function (rep) {
        var pair = null, cands = {};
        rep.forEach(function (r) {
          if (r.type === "transport" && r.selectedCandidatePairId) pair = rep.get(r.selectedCandidatePairId);
          if (r.type === "local-candidate" || r.type === "remote-candidate") cands[r.id] = r;
        });
        if (!pair) rep.forEach(function (r) { if (r.type === "candidate-pair" && (r.selected || r.nominated) && r.state === "succeeded") pair = r; });
        var lc = pair && cands[pair.localCandidateId], t = lc && (lc.candidateType || lc.type);
        if (t && /^(host|srflx|prflx|relay)$/.test(t)) stat("p2p_" + t);
      }).catch(function () { });
    }, 1500);
  }

  // 브라우저 오류를 서버로 (한 페이지에서 5건까지) — 관리자 화면 > 오류에서 확인
  var errSent = 0;
  function reportErr(msg, src) {
    if (errSent >= 5 || !msg) return; errSent++;
    try {
      var x = new XMLHttpRequest(); x.open("POST", "/api/client-error"); x.setRequestHeader("Content-Type", "application/json");
      x.send(JSON.stringify({ msg: String(msg).slice(0, 500), src: String(src || "").slice(0, 300), page: location.pathname.slice(0, 60) }));
    } catch (e) { }
  }
  window.addEventListener("error", function (e) { if (e && e.message) reportErr(e.message, (e.filename || "") + ":" + (e.lineno || 0) + ":" + (e.colno || 0)); });
  window.addEventListener("unhandledrejection", function (e) { var r = e && e.reason; if (r && r.message && r.message !== "net") reportErr("Promise: " + r.message, r.stack ? r.stack.split("\n")[1] : ""); });

  // ---------------------------------------------------------- 연결 진단 (airbridge 의 네트워크 진단처럼, 원인과 할 일을 알려 줌)
  function diagRow(k, v, cls, sub) { return '<li><span class="dk">' + k + '</span><span class="dv ' + (cls || "") + '">' + v + (sub ? "<small>" + sub + "</small>" : "") + "</span></li>"; }
  function openDiag() {
    var res = {}, lines = [];
    function paint(done) {
      var c = navigator.connection || {};
      lines = [
        diagRow(T("서버 응답"), res.rtt == null ? T("재는 중…") : res.rtt < 0 ? T("연결 안 됨") : res.rtt + "ms", res.rtt < 0 ? "bad" : res.rtt > 400 ? "bad" : "good", res.rtt > 400 ? T("느려요. 신호가 약하거나 망이 혼잡해요") : ""),
        diagRow(T("내려받기"), res.down == null ? "…" : res.down < 0 ? T("실패") : size(res.down) + "/s", res.down > 0 && res.down < 300000 ? "bad" : ""),
        diagRow(T("올리기"), res.up == null ? "…" : res.up < 0 ? T("실패") : size(res.up) + "/s", res.up > 0 && res.up < 150000 ? "bad" : "", res.up > 0 && res.up < 150000 ? T("큰 파일은 오래 걸려요. 같은 망의 받는 기기면 바로 보내기가 빨라요") : ""),
        diagRow(T("실시간 연결"), res.ws == null ? "…" : res.ws ? T("정상") : T("안 됨"), res.ws === false ? "bad" : "good", res.ws === false ? T("받기 알림·바로 보내기가 안 돼요. 서버 전송은 돼요") : ""),
        diagRow(T("바로 보내기"), res.rtc == null ? "…" : res.rtc, res.rtcOk === false ? "bad" : "", res.rtcSub || ""),
        diagRow(T("네트워크"), (c.type ? ({ wifi: "Wi-Fi", cellular: T("모바일 데이터"), ethernet: T("유선") }[c.type] || c.type) + ", " : "") + (c.effectiveType ? c.effectiveType.toUpperCase() : T("알 수 없음")) +
          (c.saveData ? ", " + T("데이터 절약 켜짐") : ""), "", T("핫스팟에 붙은 기기는 Wi-Fi 로 보여요"))
      ];
      var verdict = done ? diagVerdict(res) : T("진단하는 중이에요…");
      openSheet("<h3>" + T("연결 진단") + '</h3><ul class="diag">' + lines.join("") + '</ul><div class="diag-verdict">' + verdict + "</div>" +
        '<div class="row"><button class="btn ghost" id="dgCopy">' + T("결과 복사") + '</button><button class="btn primary" id="dgClose">' + T("닫기") + "</button></div>");
      $("dgClose").onclick = closeSheet;
      $("dgCopy").onclick = function () {
        copyText("SendPic diagnostics " + new Date().toISOString() + "\n" + JSON.stringify(res) + "\n" + navigator.userAgent + "\n" + netSig());
      };
    }
    paint(false);
    var t0 = Date.now(), rtts = [];
    function ping(n) {
      if (!n) { res.rtt = rtts.length ? Math.round(rtts.sort(function (a, b) { return a - b; })[Math.floor(rtts.length / 2)]) : -1; paint(false); return Promise.resolve(); }
      var a = Date.now();
      return fetch("/api/diag/ping?_=" + a, { cache: "no-store" }).then(function () { rtts.push(Date.now() - a); }, function () { }).then(function () { return ping(n - 1); });
    }
    ping(5).then(function () {
      var a = Date.now();
      return fetch("/api/diag/down?mb=4&_=" + a, { cache: "no-store" }).then(function (r) { return r.arrayBuffer(); })
        .then(function (b) { res.down = Math.round(b.byteLength / Math.max(0.05, (Date.now() - a) / 1000)); }, function () { res.down = -1; });
    }).then(function () {
      paint(false);
      var blob = new Blob([new Uint8Array(2 * 1024 * 1024).map(function (_, i) { return (i * 2654435761) >>> 24; })]), a = Date.now();
      return fetch("/api/diag/up", { method: "POST", body: blob, cache: "no-store" }).then(function (r) { return r.json(); })
        .then(function (j) { res.up = Math.round(j.bytes / Math.max(0.05, (Date.now() - a) / 1000)); }, function () { res.up = -1; });
    }).then(function () {
      paint(false);
      res.ws = !!(ws && ws.readyState === 1);
      return diagRtc().then(function (r) { res.rtc = r.text; res.rtcOk = r.ok; res.rtcSub = r.sub; res.cands = r.types; });
    }).then(function () { res.ms = Date.now() - t0; paint(true); });
  }
  // WebRTC 후보 수집으로 바로 보내기 가능성 판단 (실제 상대 없이 확인 가능한 범위)
  function diagRtc() {
    return new Promise(function (resolve) {
      if (!HAS_RTC) return resolve({ ok: false, text: T("이 브라우저는 지원 안 함"), sub: T("번호로 보내면 돼요"), types: [] });
      var pc, types = {}, fin = false;
      function end() {
        if (fin) return; fin = true; try { pc.close(); } catch (e) { }
        var t = Object.keys(types);
        if (t.indexOf("srflx") >= 0 && t.indexOf("host") >= 0) resolve({ ok: true, text: T("가능"), sub: T("같은 Wi-Fi·핫스팟이면 기기끼리 바로, 아니면 서버로 보내요"), types: t });
        else if (t.indexOf("host") >= 0) resolve({ ok: true, text: T("같은 망에서만 가능"), sub: T("공용 STUN 에 닿지 않아요(회사·학교 방화벽). 같은 Wi-Fi·핫스팟 안에서는 바로 보낼 수 있어요"), types: t });
        else if (t.indexOf("srflx") >= 0) resolve({ ok: true, text: T("인터넷 경유만 가능"), sub: T("이 기기의 내부 주소가 숨겨져 있어요. 같은 핫스팟이라도 서버로 갈 수 있어요"), types: t });
        else resolve({ ok: false, text: T("막혀 있어요"), sub: T("VPN·방화벽이 WebRTC 를 막고 있어요. 번호로 보내면 서버로 전송돼요"), types: t });
      }
      try {
        pc = new RTCPeerConnection({ iceServers: ICE });
        pc.createDataChannel("diag");
        pc.onicecandidate = function (e) {
          if (!e.candidate) return end();
          var m = / typ (host|srflx|prflx|relay)/.exec(e.candidate.candidate || "");
          if (m) types[m[1]] = 1;
        };
        pc.createOffer().then(function (o) { return pc.setLocalDescription(o); }).catch(end);
        setTimeout(end, 5000);
      } catch (e) { end(); }
    });
  }
  function diagVerdict(r) {
    if (r.rtt < 0) return T("서버에 닿지 않아요. 인터넷 연결을 확인하세요. 핫스팟이라면 핫스팟을 켠 폰의 모바일 데이터가 켜져 있는지 확인하세요.");
    var tips = [];
    if (r.up > 0 && r.up < 150000) tips.push(T("올리기가 느려요({speed}/s). 모바일·핫스팟이면 신호가 좋은 곳에서, 받는 기기가 같은 핫스팟에 있으면 그 기기에서 번호를 넣으세요. 기기끼리 바로 보내져 훨씬 빨라요.", { speed: size(r.up) }));
    if (r.rtt > 400) tips.push(T("응답이 느려요({ms}ms). 중간에 끊겨도 이어서 올리니 그대로 두셔도 돼요.", { ms: r.rtt }));
    if (r.ws === false) tips.push(T("실시간 연결이 막혀 있어요. 받기 알림이 늦을 수 있지만 전송은 돼요."));
    if (r.rtcOk === false) tips.push(T("바로 보내기가 막혀 있어요. 번호로 보내면 서버를 거쳐 전송돼요."));
    return tips.length ? tips.join("<br>") : T("문제없어요. 네트워크가 바뀌어도 이어서 보내요.");
  }
  document.addEventListener("click", function (e) { if (closest(e.target, ".diag-open")) openDiag(); });
  function wsConnect() {
    if (!("WebSocket" in window)) return;
    ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws?device=" +
      encodeURIComponent(deviceName()) + (RECV_TID ? "&tid=" + RECV_TID : ""));
    ws.onopen = function () {
      wsRetry = 0;
      while (wsQueue.length) ws.send(wsQueue.shift());
      if (S && !S.canceled) wsSend({ type: "watch", tid: S.id });   // 재연결해도 받기 알림 계속
      clearInterval(pingT); lastPong = Date.now();
      // 모바일 망·통신사 NAT 은 30~60초 조용하면 연결을 버림 → 20초마다 ping, 45초 동안 응답 없으면 새로 연결
      pingT = setInterval(function () {
        if (Date.now() - lastPong > 45000) { try { ws.close(); } catch (x) { } return; }
        wsSend({ type: "ping" });
      }, 20000);
    };
    ws.onmessage = function (e) {
      lastPong = Date.now();
      var m; try { m = JSON.parse(e.data); } catch (x) { return; }
      if (m.type === "pong") return;
      onSignal(m);
    };
    ws.onclose = function () {
      clearInterval(pingT); wsRetry++;
      var wait = Math.min(30000, 1000 * Math.pow(2, Math.min(wsRetry, 5)));
      clearTimeout(wsT); wsT = setTimeout(wsConnect, wait * (0.5 + Math.random() * 0.5));   // 지터: 여러 기기가 한꺼번에 몰리지 않게
    };
  }
  var lastPong = 0, wsT = null;
  function wsKick() {   // 망이 바뀌었거나 화면이 다시 보일 때: 죽은 연결을 기다리지 않고 바로 새로
    if (ws && ws.readyState === 1 && Date.now() - lastPong < 25000) return;
    wsRetry = 0; clearTimeout(wsT);
    try { if (ws) { ws.onclose = null; ws.close(); } } catch (x) { }
    clearInterval(pingT); wsConnect();
  }
  function wsSend(o) { var s = JSON.stringify(o); if (ws && ws.readyState === 1) ws.send(s); else { wsQueue.push(s); if (wsQueue.length > 40) wsQueue.shift(); } }
  function renderPeers() {
    $("peers").innerHTML = peers.map(function (p) {
      var mob = /iPhone|iPad|Android|Tablet|태블릿/.test(p.device);
      return '<button class="peer' + (p.canSend ? " can" : "") + '" data-id="' + p.id + '"><span class="av">' + (mob ? ICONS.phone : ICONS.desk) +
        '</span><span class="nm">' + esc(p.alias) + '</span><span class="dv">' + esc(p.device) + "</span></button>";
    }).join("");
    show($("near"), !!me && peers.length > 0);          // 같은 Wi-Fi 에 기기가 있을 때만 나타남
  }
  var targetPeer = null;
  $("peers").addEventListener("click", function (e) {
    var b = closest(e.target, ".peer"); if (!b) return;
    if (!HAS_RTC) { toast(T("이 브라우저는 바로 보내기를 지원하지 않아요. 번호로 보내세요.")); return; }
    if (!me) { toast(T("보내려면 카카오 로그인이 필요해요"), "warn"); return; }
    targetPeer = b.getAttribute("data-id"); $("peerFileInput").click();
  });
  $("peerFileInput").addEventListener("change", function () {
    var files = Array.prototype.slice.call(this.files); this.value = "";
    if (files.length && targetPeer) p2pOffer(targetPeer, files, null);
  });

  // ---------------------------------------------------------- 받기 알림 (웹 푸시)
  // 안드로이드 크롬·PC 브라우저, 아이폰은 홈 화면에 추가한 앱(iOS 16.4+)에서만. 지원하지 않으면 줄 자체를 숨김
  var PUSH_OK = !!(C.vapid && window.isSecureContext && "serviceWorker" in navigator && "PushManager" in window && window.Notification);
  function b64uBytes(s) {
    var b = atob((s + "===".slice((s.length + 3) % 4)).replace(/-/g, "+").replace(/_/g, "/")), a = new Uint8Array(b.length);
    for (var i = 0; i < b.length; i++) a[i] = b.charCodeAt(i);
    return a;
  }
  function pushSub() { return navigator.serviceWorker.ready.then(function (reg) { return reg.pushManager.getSubscription().then(function (s) { return { reg: reg, sub: s }; }); }); }
  function pushPaint(on) {
    var box = $("sPushBox");
    box.className = "pushline" + (on ? " on" : "");
    $("sPushT").textContent = on ? T("받기 알림이 켜져 있어요. 이 기기로 알려 드려요.") : T("받는 사람이 다 받으면 폰으로 알려 드려요.");
    $("sPush").textContent = on ? T("끄기") : T("알림 받기");
    $("sPush").setAttribute("data-on", on ? "1" : "");
  }
  function pushInit() {
    show($("sPushBox"), false);
    if (!PUSH_OK && IOS_SAFARI && !STANDALONE && me) {
      $("sPushBox").className = "pushline";
      $("sPushT").textContent = T("아이폰은 홈 화면에 추가하면 받기 알림을 받을 수 있어요.");
      $("sPush").textContent = T("방법 보기"); $("sPush").setAttribute("data-on", ""); $("sPush").setAttribute("data-ios", "1");
      show($("sPushBox"), true); return;
    }
    if (!PUSH_OK || !me || Notification.permission === "denied") return;
    pushSub().then(function (x) { pushPaint(!!x.sub && Notification.permission === "granted"); show($("sPushBox"), true); }).catch(function () { });
  }
  function pushOn() {
    var reg;
    return Notification.requestPermission().then(function (p) {
      if (p !== "granted") throw new Error(T("브라우저 설정에서 SendPic 알림을 허용해 주세요."));
      return navigator.serviceWorker.ready;
    }).then(function (r) {
      reg = r;
      return reg.pushManager.getSubscription();
    }).then(function (s) {
      return s || reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64uBytes(C.vapid) });
    }).then(function (s) {
      return api("POST", "/api/push/subscribe", s.toJSON());
    }).then(function () { pushPaint(true); toast(T("받기 알림을 켰어요"), "ok"); });
  }
  function pushOff() {
    return pushSub().then(function (x) {
      if (!x.sub) return;
      var ep = x.sub.endpoint;
      return x.sub.unsubscribe().then(function () { return api("POST", "/api/push/unsubscribe", { endpoint: ep }); });
    }).then(function () { pushPaint(false); toast(T("받기 알림을 껐어요"), "ok"); });
  }
  $("sPush").onclick = function () {
    var b = this;
    if (b.getAttribute("data-ios")) return installGo();
    b.disabled = true;
    (b.getAttribute("data-on") ? pushOff() : pushOn()).catch(function (e) { toast(e.message || T("알림을 켜지 못했어요")); })
      .then(function () { b.disabled = false; });
  };

  // ---------------------------------------------------------- WebRTC 직접 전송
  var sessions = {};
  // 받은 기록: 받는 사람이 받기 시작/다 받음 → 보낸 사람 화면에 바로 표시
  function hm(ts) { return fmtTime(new Date(ts * 1000)); }
  function when(ts) { var d = new Date(ts * 1000); return fmtDate(d) + " " + fmtTime(d); }
  function evWhat(e) {
    if (e.kind === "text") return T("텍스트");
    var m = e.kind === "zip" && /^ZIP (\d+)개( \(골라 받기\))?$/.exec(e.name || "");
    return m ? T(m[2] ? "고른 {n}개 (ZIP)" : "전체 {n}개 (ZIP)", { n: +m[1] }) : e.name;
  }
  function logLine(e, fresh) {
    if (e.kind === "reply") {   // 받은 사람의 한마디
      return '<li class="reply' + (fresh ? " new" : "") + '"><span class="dot done"></span><span class="lt">' +
        T("{device}의 답장: {text}", { device: esc(T(e.device)), text: esc(e.name || e.text || "") }) + '</span><span class="lw">' + hm(e.at) + "</span></li>";
    }
    var what = evWhat(e);
    var msg = e.state === "done" ? (e.kind === "text" ? T("{device}에서 {what} 열어 봤어요") : T("{device}에서 {what} 다 받았어요")) : T("{device}에서 {what} 받기 시작");
    return '<li class="' + (fresh ? "new" : "") + '"><span class="dot' + (e.state === "done" ? " done" : "") + '"></span><span class="lt">' +
      T(msg, { device: esc(T(e.device)), what: esc(what) }) + '</span><span class="lw">' + hm(e.at) + "</span></li>";
  }
  function addLog(e) {
    if (!S || e.tid !== S.id) return;
    show($("sLogPanel"), true);
    $("sLog").insertAdjacentHTML("afterbegin", logLine(e, true));
    toast(T(e.state === "done" ? (e.kind === "text" ? T("{device}에서 텍스트를 열어 봤어요") : T("{device}에서 다 받았어요")) : T("{device}에서 받기 시작했어요"), { device: T(e.device) }));
    if (e.state === "done") {
      S.gotBy = true;
      ticketState("got", e.kind === "text" ? T("{device}에서 텍스트를 열어 봤어요", { device: T(e.device) }) : T("{device}에서 다 받았어요", { device: T(e.device) }));
      var tk = document.querySelector("#sending .ticket");
      if (tk) { tk.className = tk.className.replace(/ ?pulse/g, ""); void tk.offsetWidth; tk.className += " pulse"; }
      if (navigator.vibrate) { try { navigator.vibrate(40); } catch (x) { } }
    }
  }
  // 홈을 보고 있을 때만 내 전송 목록을 새로 그림 (연달아 와도 한 번)
  var mineT = null;
  function mineSoon() {
    clearTimeout(mineT);
    mineT = setTimeout(function () {
      if (me && !S && !RECV_TID && !document.hidden && $("home").className.indexOf("hide") < 0 && !document.querySelector("#mine .pinned")) loadMine();
    }, 700);
  }
  document.addEventListener("visibilitychange", function () { if (!document.hidden) mineSoon(); });
  function onSignal(m) {
    if (m.type === "mine") { mineSoon(); return; }
    if (m.type === "dl") {
      if (S && S.id === m.tid) addLog(m);
      else if (!RECV_TID) { if (m.state === "done") toast(T("{device}에서 {name} 받았어요", { device: T(m.device), name: m.name }), "ok"); mineSoon(); }
      return;
    }
    if (m.type === "reply") {
      if (S && m.tid === S.id) { show($("sLogPanel"), true); $("sLog").insertAdjacentHTML("afterbegin", logLine({ kind: "reply", device: m.device, name: m.text, at: m.at }, true)); }
      toast(T("{device}의 답장: {text}", { device: T(m.device), text: m.text }), "ok");
      return;
    }
    if (m.type === "scan") {
      if (!S || S.id !== m.tid) return;
      S.scanning = false;
      if (m.result === "infected") sendProgress(T("악성 파일이 발견되어 받기를 막았어요: {detail}", { detail: m.detail }), null, "err");
      else if (m.result === "error") sendProgress(T("바이러스 검사를 끝내지 못했어요.") + " " + (m.detail || ""), 100, "done");
      else sendProgress(T("검사까지 끝났어요. 받는 사람이 번호를 넣으면 바로 받아요."), 100, "done");
      return;
    }
    if (m.type === "hello") { $("myAlias").textContent = T("이 기기: {name}", { name: m.alias }); return; }
    if (m.type === "peers") { peers = m.peers; renderPeers(); return; }
    if (m.type === "error") { toast(m.message); return; }
    if (m.type === "waiting") {  // 번호로 들어온 받는 사람 → 같은 Wi-Fi·핫스팟이면 바로, 아니어도 직접 연결을 시도하고 안 되면 서버로
      // 서버 업로드가 끝나기 전에만 (끝난 뒤엔 서버에서 바로 받으면 됨)
      if (S && S.id === m.tid && HAS_RTC && !S.canceled && !S.done && !S.p2pSent && S.total <= P2P_MAX) p2pOffer(m.peer, S.files, S.id);
      return;
    }
    if (m.type === "request") return onRequest(m);
    var ss = sessions[m.sid]; if (!ss) return;
    if (m.type === "accept") ss.onAccept();
    else if (m.type === "decline") ss.fail(m.reason || T("상대가 받지 않았어요"));
    else if (m.type === "cancel") ss.fail(T("상대가 취소했어요"));
    else if (m.type === "offer") ss.onOffer(m.sdp);
    else if (m.type === "answer") ss.pc.setRemoteDescription(m.sdp).then(ss.flushIce).catch(function () { ss.fail(T("연결하지 못했어요")); });
    else if (m.type === "ice") ss.addIce(m.candidate);
  }
  function newPc(ss) {
    var pc = new RTCPeerConnection({ iceServers: ICE, iceCandidatePoolSize: 2 });
    ss.pc = pc; ss.iceQ = [];
    pc.onicecandidate = function (e) { if (e.candidate) wsSend({ type: "ice", to: ss.peer, sid: ss.sid, candidate: e.candidate }); };
    pc.oniceconnectionstatechange = function () { if (pc.iceConnectionState === "failed") ss.fail(T("기기끼리 바로 연결하지 못했어요. 서버로 보내요.")); };
    ss.addIce = function (c) { if (pc.remoteDescription && pc.remoteDescription.type) pc.addIceCandidate(c).catch(function () { }); else ss.iceQ.push(c); };
    ss.flushIce = function () { ss.iceQ.forEach(function (c) { pc.addIceCandidate(c).catch(function () { }); }); ss.iceQ = []; };
    return pc;
  }
  function readSlice(blob) {
    return new Promise(function (res, rej) {
      var fr = new FileReader(); fr.onload = function () { res(fr.result); }; fr.onerror = rej; fr.readAsArrayBuffer(blob);
    });
  }
  function waitLow(dc) {
    return new Promise(function (res, rej) {
      if (dc.bufferedAmount < DC_HIGH) return res();
      var done = false, iv, last = dc.bufferedAmount, lastT = Date.now();
      function go(failed) { if (done) return; done = true; clearInterval(iv); dc.onbufferedamountlow = null; if (failed) rej(new Error("stall")); else res(); }
      dc.onbufferedamountlow = function () { go(false); };
      iv = setInterval(function () {  // 구형 브라우저 대비 폴링 + 10초 정체 감시
        if (dc.bufferedAmount < DC_LOW) return go(false);
        if (dc.bufferedAmount < last) { last = dc.bufferedAmount; lastT = Date.now(); }
        if (Date.now() - lastT > 10000 || dc.readyState !== "open") go(true);
      }, 50);
    });
  }
  async function pumpFiles(dc, files, onProg, piece) {
    var sent = 0; piece = piece || DC_PIECE;
    for (var i = 0; i < files.length; i++) {
      var f = files[i];
      dc.send(JSON.stringify({ t: "h", i: i, name: f.name, size: f.size, type: f.type || "" }));
      for (var off = 0; off < f.size; off += 1024 * 1024) {
        var buf = await readSlice(f.slice(off, Math.min(off + 1024 * 1024, f.size)));
        for (var p = 0; p < buf.byteLength; p += piece) {
          if (dc.readyState !== "open") throw new Error("closed");
          if (dc.bufferedAmount >= DC_HIGH) await waitLow(dc);   // 버퍼가 찰 때만 기다림 (매 조각마다 기다리면 느림)
          dc.send(buf.slice(p, Math.min(p + piece, buf.byteLength)));
        }
        sent += buf.byteLength; onProg(sent);
      }
      dc.send(JSON.stringify({ t: "e", i: i }));
    }
    dc.send(JSON.stringify({ t: "fin" }));
    // 받는 쪽이 끝까지 받았다는 확인(ack)을 받을 때까지 연결을 유지 (버퍼에 남은 데이터 유실 방지)
    await new Promise(function (res, rej) {
      var last = dc.bufferedAmount, lastT = Date.now();
      var iv = setInterval(function () {
        if (dc.readyState !== "open") { clearInterval(iv); rej(new Error("closed")); return; }
        if (dc.bufferedAmount < last || dc.bufferedAmount === 0 && Date.now() - lastT < 1000) { last = dc.bufferedAmount; lastT = Date.now(); }
        if (Date.now() - lastT > 20000) { clearInterval(iv); rej(new Error("stall")); }
      }, 200);
      dc.onmessage = function (e) {
        if (typeof e.data === "string" && e.data.indexOf('"ack"') > -1) { clearInterval(iv); res(); }
      };
    });
  }

  // 보내는 쪽
  function p2pOffer(peerId, files, tid) {
    var total = 0; files.forEach(function (f) { total += f.size; });
    if (total > P2P_MAX) { toast(T("바로 보내기는 1GB까지예요. 번호로 보내세요."), "warn"); return; }
    var sid = Math.random().toString(36).slice(2, 10);
    var ss = { sid: sid, peer: peerId, ended: false };
    sessions[sid] = ss;
    var acceptT = setTimeout(function () { ss.fail(T("상대가 응답하지 않았어요")); }, tid ? 15000 : 60000);
    function prog(sent) {
      var pct = Math.floor(sent * 100 / Math.max(1, total));
      if (tid && S) sendProgress(T("받는 기기로 바로 보내는 중 (서버에도 계속 올려요)"), pct, "p2p");
      else openSheet("<h3>" + T("보내는 중") + '</h3><p class="sub">' + T("{pct}%, 상대 기기로 바로 가는 중이에요.", { pct: pct }) + "</p>");
    }
    ss.fail = function (why) {
      if (ss.ended) return; ss.ended = true; clearTimeout(acceptT);
      if (ss.tried) stat("p2p_fail");
      try { if (ss.pc) ss.pc.close(); } catch (e) { }
      delete sessions[sid];
      if (tid && S) { S.paused = false; p2pActive = false; if (S.done) sendProgress(T("다 올렸어요. 받는 사람이 번호를 넣으면 바로 받아요."), 100, "done"); else updateSendStatus(); }
      else { closeSheet(); toast(why); }
    };
    ss.onAccept = function () {
      clearTimeout(acceptT); ss.tried = true; stat("p2p_try");
      var pc = newPc(ss), dc = pc.createDataChannel("sendpic", { ordered: true });
      dc.binaryType = "arraybuffer"; dc.bufferedAmountLowThreshold = DC_LOW;
      var openT = setTimeout(function () { ss.fail(T("기기끼리 바로 연결하지 못했어요. 서버로 보내요.")); }, 12000);
      dc.onopen = function () {
        clearTimeout(openT);
        if (tid && S) { p2pActive = true; }
        p2pPairType(pc);
        prog(0);
        // 메시지 크기: 상대가 허용하는 최대(SDP max-message-size) 안에서 64KB까지, 모르면 16KB (구형 Safari)
        var mms = pc.sctp && pc.sctp.maxMessageSize, piece = mms ? Math.max(DC_PIECE, Math.min(65536, mms)) : DC_PIECE;
        pumpFiles(dc, files, prog, piece).then(function () {
          ss.ended = true; delete sessions[sid];
          stat("p2p_ok");
          if (tid && S) {
            S.paused = false; p2pActive = false; S.p2pSent = true;
            if (S.done) sendProgress(T("받는 사람 기기로 바로 보냈어요. 서버에도 다 올렸어요."), 100, "done");
            else sendProgress(T("받는 사람 기기로 바로 보냈어요. 보관용으로 서버에 이어서 올려요."), null, "p2p");
          } else { closeSheet(); toast(T("보냈어요"), "ok"); }
          setTimeout(function () { try { pc.close(); } catch (e) { } }, 3000);
        }, function () { ss.fail(T("바로 보내기가 끊겼어요")); });
      };
      dc.onerror = function () { ss.fail(T("바로 보내기가 끊겼어요")); };
      pc.createOffer().then(function (o) { return pc.setLocalDescription(o); })
        .then(function () { wsSend({ type: "offer", to: peerId, sid: sid, sdp: pc.localDescription }); })
        .catch(function () { ss.fail(T("연결하지 못했어요")); });
    };
    wsSend({ type: "request", to: peerId, sid: sid, tid: tid || "", files: files.map(function (f) { return { name: f.name, size: f.size }; }) });
    if (!tid) openSheet("<h3>" + T("상대가 받기를 누르면 보내요") + '</h3><p class="sub">' + T("파일 {n}개, {size}", { n: files.length, size: size(total) }) + '</p><div class="row"><button class="btn ghost" id="shCancel">' + T("취소") + "</button></div>");
    var c = $("shCancel");
    if (c) c.onclick = function () { wsSend({ type: "cancel", to: peerId, sid: sid }); ss.fail(T("보내기를 취소했어요")); };
  }

  // 받는 쪽
  function onRequest(m) {
    if (!HAS_RTC) { wsSend({ type: "decline", to: m.from, sid: m.sid, reason: T("상대 브라우저가 바로 받기를 지원하지 않아요") }); return; }
    if (!Array.isArray(m.files) || !m.files.length) return;
    var total = 0; m.files.forEach(function (f) { total += +f.size || 0; });
    // 직접 받기는 메모리에 모았다가 저장 → 큰 파일이면 휴대폰 화면이 꺼질 수 있어 서버로 받음
    if (total > P2P_IN_MAX) { wsSend({ type: "decline", to: m.from, sid: m.sid, reason: T("상대 기기의 메모리가 부족해요. 번호로 보내세요.") }); return; }
    var ss = { sid: m.sid, peer: m.from, ended: false, total: total };
    sessions[m.sid] = ss;
    ss.fail = function (why) {
      if (ss.ended) return; ss.ended = true;
      try { if (ss.pc) ss.pc.close(); } catch (e) { }
      delete sessions[ss.sid]; p2pActive = false;
      if (RECV_TID) { note($("rNote"), "", ""); renderReceive(); } else { closeSheet(); toast(why); }
    };
    ss.onOffer = function (sdp) {
      var pc = newPc(ss);
      pc.ondatachannel = function (e) { recvChannel(ss, e.channel); };
      pc.setRemoteDescription(sdp).then(ss.flushIce).then(function () { return pc.createAnswer(); })
        .then(function (a) { return pc.setLocalDescription(a); })
        .then(function () { wsSend({ type: "answer", to: ss.peer, sid: ss.sid, sdp: pc.localDescription }); })
        .catch(function () { ss.fail(T("연결하지 못했어요")); });
    };
    // 번호로 연 받기 화면이면 자동 수락, 주변 기기 요청이면 LocalSend처럼 받을지 묻는다
    if (RECV_TID && m.tid === RECV_TID) { wsSend({ type: "accept", to: m.from, sid: m.sid }); return; }
    var names = m.files.slice(0, 4).map(function (f) {
      return '<li>' + extTag(f.name) + '<div class="fmeta"><div class="fname">' + esc(f.name) + '</div><div class="fsub">' + size(f.size) + "</div></div></li>";
    }).join("") + (m.files.length > 4 ? '<li><div class="fsub">' + T("외 {n}개", { n: m.files.length - 4 }) + "</div></li>" : "");
    openSheet("<h3>" + esc(m.alias) + '</h3><p class="sub">' + T("파일 {n}개 ({size})를 보내려고 해요.", { n: m.files.length, size: size(total) }) + "</p>" +
      '<ul class="flist">' + names + '</ul><div class="row"><button class="btn ghost" id="shNo">' + T("거절") + '</button><button class="btn primary" id="shYes">' + T("받기") + "</button></div>");
    $("shYes").onclick = function () { wsSend({ type: "accept", to: m.from, sid: m.sid }); openSheet("<h3>" + T("연결하는 중") + '</h3><p class="sub">' + T("잠시만 기다리세요.") + "</p>"); };
    $("shNo").onclick = function () { closeSheet(); wsSend({ type: "decline", to: m.from, sid: m.sid }); delete sessions[m.sid]; };
  }
  function recvChannel(ss, dc) {
    dc.binaryType = "arraybuffer";
    var cur = null, got = 0, results = [], lastData = Date.now();
    p2pActive = true;
    var watch = setInterval(function () {
      if (ss.ended) return clearInterval(watch);
      if (Date.now() - lastData > 15000) { clearInterval(watch); ss.fail(T("바로 받기가 멈췄어요. 서버에서 받을 수 있어요.")); }
    }, 1000);
    function prog() {
      var pct = Math.floor(got * 100 / Math.max(1, ss.total));
      if (RECV_TID) note($("rNote"), T("보낸 기기에서 바로 받는 중 {pct}% ({size})", { pct: pct, size: size(got) }), "p2p");
      else openSheet("<h3>" + T("받는 중") + '</h3><p class="sub">' + pct + "%, " + size(got) + " / " + size(ss.total) + "</p>");
    }
    dc.onmessage = function (e) {
      lastData = Date.now();
      if (typeof e.data === "string") {
        var m = JSON.parse(e.data);
        if (m.t === "h") cur = { name: m.name, size: m.size, type: m.type, parts: [] };
        else if (m.t === "e" && cur) {
          var n = 0; cur.parts.forEach(function (x) { n += x.byteLength; });
          if (n !== cur.size) { clearInterval(watch); ss.fail(T("바로 받기가 끊겼어요")); return; }     // 빠진 부분이 있으면 온전한 파일인 척 저장하지 않음
          results.push({ name: cur.name, size: cur.size, blob: new Blob(cur.parts, { type: cur.type || "application/octet-stream" }) });
          p2pGot[cur.name + "|" + cur.size] = true; cur = null; prog();
        } else if (m.t === "fin") {
          try { dc.send(JSON.stringify({ t: "ack" })); } catch (x) { }
          ss.ended = true; p2pActive = false; delete sessions[ss.sid]; clearInterval(watch);
          finishRecv(results);
          setTimeout(function () { try { ss.pc.close(); } catch (x) { } }, 2000);
        }
      } else if (cur) { cur.parts.push(e.data); got += e.data.byteLength; if (got % (512 * 1024) < DC_PIECE) prog(); }
    };
    dc.onclose = function () { if (!ss.ended) ss.fail(T("바로 받기가 끊겼어요")); };
    prog();
  }
  function finishRecv(results) {
    var rows = results.map(function (r, i) {
      var file = null; try { file = new File([r.blob], r.name, { type: r.blob.type }); } catch (e) { }
      r.file = file;
      return '<li>' + extTag(r.name) + '<div class="fmeta"><div class="fname">' + esc(r.name) +
        '</div><div class="fsub">' + size(r.size) + "</div></div>" +
        (file && canShareFile(file) ? '<button class="fbtn" data-share="' + i + '">' + T("사진에 저장") + "</button>" : "") +
        '<button class="fbtn" data-save="' + i + '">' + T("저장") + "</button></li>";
    }).join("");
    openSheet("<h3>" + T("다 받았어요") + '</h3><p class="sub">' + T("이 기기에 저장하세요. 저장하기 전에 닫으면 사라져요.") + '</p><ul class="flist">' + rows +
      '</ul><div class="row"><button class="btn ghost" id="shClose">' + T("닫기") + "</button></div>");
    $("sheet").onclick = function (e) {
      var t = closest(e.target, "button"); if (!t) return;
      var s = t.getAttribute("data-save"), sh = t.getAttribute("data-share");
      if (s != null) saveBlob(results[+s].blob, results[+s].name);
      if (sh != null) navigator.share({ files: [results[+sh].file] }).catch(function () { });
      if (t.id === "shClose") { $("sheet").onclick = null; closeSheet(); }
    };
    if (RECV_TID) {
      note($("rNote"), T("같은 Wi-Fi로 바로 받았어요. 서버에서도 {until} 다시 받을 수 있어요.", { until: until(recvData ? recvData.expires : 0) }), "ok");
      if (recvData) renderReceive();
    }
  }

  // Android 공유 → SendPic (PWA share_target, 서비스 워커가 받은 항목을 IndexedDB에 잠시 보관)
  function takeShared() {
    return new Promise(function (resolve) {
      if (!window.indexedDB) return resolve(null);
      var rq = indexedDB.open("sendpic-share", 1);
      rq.onupgradeneeded = function () { rq.result.createObjectStore("items"); };
      rq.onerror = function () { resolve(null); };
      rq.onsuccess = function () {
        var db = rq.result, tx = db.transaction("items", "readwrite"), st = tx.objectStore("items"), g = st.get("last");
        g.onsuccess = function () { var v = g.result; st.delete("last"); resolve(v && v.at > Date.now() - 3600000 ? v : null); };
        g.onerror = function () { resolve(null); };
      };
    });
  }
  if ("serviceWorker" in navigator && window.isSecureContext) navigator.serviceWorker.register("/sw.js").catch(function () { });
  if (/[?&]share=1/.test(location.search) || localStorage.getItem("sp_share") === "1") {
    history.replaceState(null, "", "/");
    loadMe().then(function () {
      if (!me) { try { localStorage.setItem("sp_share", "1"); } catch (e) { } toast(T("보내려면 카카오 로그인을 먼저 하세요"), "warn"); return; }
      try { localStorage.removeItem("sp_share"); } catch (e) { }
      takeShared().then(function (v) {
        if (!v) return;
        if (v.files && v.files.length) startSend(plainItems(v.files));
        else if (v.text) homeText(v.text);
      });
    });
  }

  // 큰 전송 정책 안내 (서버가 강제, 화면은 미리 알려 주기만)
  function bigGb() { var g = C.bigBytes / 1073741824; return (g >= 1 ? Math.round(g * 10) / 10 + "GB" : Math.round(g * 1024) + "MB"); }
  if (C.bigBytes) $("bigNote").textContent = T("파일 합계가 {size} 이상이면 {h}시간 안에 지우고, 픽으로도 늘릴 수 없어요.", { size: bigGb(), h: C.bigHours });

  // ---------------------------------------------------------- 픽: 무료 보관은 하루, 더 길게는 픽
  function setPicks(n) { if (me) me.picks = n; var c = $("pickChip"); if (c) c.textContent = T("{n}픽", { n: n }); }
  function showKeep(r) {
    var box = $("sKeepBox");
    if (r.big || !C.extendCost) { show(box, false); return; }
    box.className = "keep";
    $("sKeepWhen").textContent = T("{until} 보관해요", { until: until(r.expires) });
    $("sKeepSub").textContent = T("무료 보관은 하루예요. {days}일 동안 두려면 {n}픽을 써요.", { days: C.premiumDays, n: C.extendCost });
    var b = $("sKeep");
    b.textContent = T("{days}일 보관하기 · {n}픽", { days: C.premiumDays, n: C.extendCost }); b.disabled = false; show(b, true);
    b.onclick = function () {
      keepLonger(r.id, function (x) {
        box.className = "keep done";
        $("sKeepWhen").textContent = T("{until} 보관해요", { until: until(x.expires) });
        $("sKeepSub").textContent = T("{n}픽을 썼어요. 남은 픽 {left}픽", { n: C.extendCost, left: x.picks });
        show(b, false);
      });
    };
    show(box, true);
  }
  function keepLonger(tid, done) {
    api("POST", "/api/transfers/" + tid + "/extend").then(function (r) {
      setPicks(r.picks); toast(T("{days}일 보관으로 바꿨어요", { days: C.premiumDays }), "ok"); done(r);
    }).catch(function (e) {
      if (e.status === 402) openPicks(e.message); else toast(e.message);
    });
  }
  function openPicks(reason) {
    api("GET", "/api/picks").then(function (p) {
      setPicks(p.picks);
      // 픽당 가격을 함께 보여 주고, 가장 싼 묶음에 표시 (묶음이 2개 이상일 때)
      var unit = function (x) { return x.won / Math.max(1, x.picks); }, best = null;
      p.packages.forEach(function (x) { if (!best || unit(x) < unit(best)) best = x; });
      var base = p.packages.length ? unit(p.packages[0]) : 0;
      var pk = p.packages.map(function (x) {
        var save = base && unit(x) < base ? Math.round((1 - unit(x) / base) * 100) : 0;
        var isBest = p.packages.length > 1 && x === best;
        return '<li class="pkc' + (isBest ? " best" : "") + '">' + (isBest ? '<span class="pk-badge">' + T("가장 저렴") + "</span>" : "") +
          '<b class="pk-n">' + T("{n}픽", { n: x.picks }) + '</b><span class="pk-w">' + T("{won}원", { won: x.won.toLocaleString() }) + "</span>" +
          '<span class="pk-u">' + T("픽당 {won}원", { won: Math.round(unit(x)).toLocaleString() }) + (save ? " · " + T("{p}% 할인", { p: save }) : "") + "</span>" +
          (p.pay ? '<a class="btn primary" href="/picks/buy?picks=' + x.picks + '">' + T("충전하기") + "</a>" : "") + "</li>";
      }).join("");
      var log = p.log.length ? '<ul class="pick-log">' + p.log.map(function (l) {
        return "<li><span>" + esc(T(l.reason || "")) + " · " + when(l.at) + "</span><span>" + (l.delta > 0 ? "+" : "") + T("{n}픽", { n: l.delta }) + "</span></li>";
      }).join("") + "</ul>" : "";
      openSheet("<h3>" + T("픽 충전") + '</h3><p class="sub">' + (reason ? esc(reason) + " " : T("지금 {n}픽 있어요.", { n: p.picks }) + " ") + T("전송 1건을 {days}일 보관하는 데 {n}픽을 써요.", { days: p.days, n: p.cost }) + "</p>" +
        '<ul class="pick-pk">' + pk + "</ul>" +
        (p.pay ? "" : '<p class="sub">' + T("온라인 결제는 준비 중이에요.") + " " + (p.contact ? T("충전은 {contact} 로 문의해 주세요.", { contact: esc(p.contact) }) : T("곧 열려요.")) + "</p>") +
        log + '<div class="row"><button class="btn ghost" id="pkClose">' + T("닫기") + "</button></div>");
      $("pkClose").onclick = closeSheet;
    }).catch(function (e) { toast(e.message); });
  }
  $("bigNoteT").onclick = function () {
    var n = $("bigNote"), open = n.className.indexOf("folded") >= 0;
    n.className = "opt-note" + (open ? "" : " folded"); this.setAttribute("aria-expanded", open ? "true" : "false");
  };
  if (C.extendCost) {
    var tn = $("bigNote");
    tn.textContent = T("무료 보관은 최대 하루예요. 보낸 뒤 {n}픽으로 {days}일까지 늘릴 수 있어요.", { n: C.extendCost, days: C.premiumDays }) + (tn.textContent ? " " + tn.textContent : "");
  }

  // ---------------------------------------------------------- 내 저장소 (Cloudflare R2 · AWS S3)
  function storeForm(c) {
    c = c || {};
    var p = c.provider || "r2";
    return '<div class="seg st-prov" id="stProv" role="tablist"><button data-p="r2" class="' + (p === "r2" ? "on" : "") + '">Cloudflare R2</button><button data-p="aws" class="' + (p === "aws" ? "on" : "") + '">AWS S3</button></div>' +
      '<label class="st-l st-r2">' + T("Cloudflare 계정 ID") + '<input class="pw-in" id="stAcct" autocomplete="off" spellcheck="false" maxlength="32" placeholder="0123456789abcdef0123456789abcdef" value="' + esc(c.account_id || "") + '"></label>' +
      '<label class="st-l st-aws">' + T("AWS 리전") + '<input class="pw-in" id="stRegion" autocomplete="off" spellcheck="false" placeholder="ap-northeast-2" value="' + esc(c.region && c.region !== "auto" ? c.region : "ap-northeast-2") + '"></label>' +
      '<label class="st-l">' + T("버킷 이름") + '<input class="pw-in" id="stBucket" autocomplete="off" spellcheck="false" placeholder="sendpic-files" value="' + esc(c.bucket || "") + '"></label>' +
      '<label class="st-l">' + T("액세스 키 ID") + '<input class="pw-in" id="stAk" autocomplete="off" spellcheck="false" placeholder="' + esc(c.access_key_hint ? T("설정됨 ({hint}) — 바꿀 때만 입력", { hint: c.access_key_hint }) : "") + '"></label>' +
      '<label class="st-l">' + T("비밀 액세스 키") + '<input class="pw-in" id="stSk" type="password" autocomplete="new-password" placeholder="' + esc(c.secret_set ? T("설정됨 — 바꿀 때만 입력") : "") + '"></label>';
  }
  function storeRead(cur) {
    var p = document.querySelector("#stProv .on").getAttribute("data-p");
    var ak = $("stAk").value.trim();
    return { provider: p, account_id: $("stAcct").value.trim(), region: p === "r2" ? "auto" : $("stRegion").value.trim(), bucket: $("stBucket").value.trim(),
      access_key: ak, secret_key: $("stSk").value };
  }
  function storeProv() {
    var p = document.querySelector("#stProv .on").getAttribute("data-p");
    [].forEach.call(document.querySelectorAll(".st-r2"), function (x) { show(x, p === "r2"); });
    [].forEach.call(document.querySelectorAll(".st-aws"), function (x) { show(x, p === "aws"); });
  }
  // ---------------------------------------------------------- 요청 링크로 온 사람의 올리기 화면 (로그인 없음)
  function reqBoot(rid) {
    show($("home"), false); show($("reqView"), true);
    var picked = [], info = null, busy = false, resume = null;
    api("GET", "/api/req/" + rid).then(function (r) {
      info = r;
      $("rqWho").textContent = T("{name}님이 파일을 요청했어요", { name: r.owner });
      $("rqTitle").textContent = r.title || T("파일 보내기");
      $("rqLimit").textContent = (r.accept === "photo" ? T("사진·동영상만") + ", " : r.accept === "doc" ? T("문서만") + ", " : "") + T("한 번에 {n}개, {size}까지", { n: r.max_files, size: size(r.max_bytes) });
      if (r.accept) $("rqInput").setAttribute("accept", r.accept === "photo" ? "image/*,video/*" : "." + r.exts.join(",."));
      if (r.guide) { $("rqGuide").textContent = r.guide; show($("rqGuide"), true); }
      if (r.need_name) { $("rqName").placeholder = T("내 이름 (꼭 적어 주세요)"); $("rqName").required = true; }
    }).catch(function (e) {
      $("rqTitle").textContent = T("받을 수 없는 링크예요"); $("rqWho").textContent = e.message;
      show($("rqPick"), false); show($("rqGo"), false); show($("rqName"), false); show($("rqNote"), false);
    });
    function paint() {
      $("rqFiles").innerHTML = picked.map(function (f, i) {
        return "<li>" + extTag(f.name) + '<span class="fname">' + esc(f.name) + '</span><span class="fsub">' + size(f.size) + '</span><button class="lnk" data-i="' + i + '" type="button">' + T("빼기") + "</button></li>";
      }).join("");
      $("rqGo").disabled = !picked.length || busy;
      var tot = 0; picked.forEach(function (f) { tot += f.size; });
      $("rqGo").textContent = picked.length ? T("{n}개 올리기 ({size})", { n: picked.length, size: size(tot) }) : T("올리기");
    }
    $("rqInput").onchange = function () {
      var skipped = 0;
      [].forEach.call(this.files, function (f) {
        if (info && info.accept && info.exts.indexOf(ext(f.name).toLowerCase()) < 0) { skipped++; return; }
        if (!picked.some(function (p) { return p.name === f.name && p.size === f.size && p.lastModified === f.lastModified; })) picked.push(f);
      });
      if (skipped) toast(info.accept === "photo" ? T("사진·동영상만 받는 링크예요.") : T("문서만 받는 링크예요."));
      this.value = ""; paint();
    };
    $("rqFiles").onclick = function (e) { var b = closest(e.target, "button"); if (!b || busy) return; picked.splice(+b.getAttribute("data-i"), 1); paint(); };
    $("rqMore").onclick = function () { picked = []; paint(); show($("rqDone"), false); show($("rqPick"), true); show($("rqGo"), true); };
    $("rqGo").onclick = function () {
      if (!picked.length || busy || !info) return;
      if (info.need_name && !$("rqName").value.trim()) { toast(T("이름을 적어 주세요.")); $("rqName").focus(); return; }
      busy = true; paint(); show($("rqProg"), true); keepAwake(true);
      var files = picked.slice(), total = 0, sig = files.map(function (f) { return f.name + "|" + f.size + "|" + f.lastModified; }).join("\n");
      files.forEach(function (f) { total += f.size; });
      // 끊겨서 다시 누르면 같은 전송에 남은 조각만 이어서 올림
      var begin = resume && resume.sig === sig ? Promise.resolve(resume) :
        api("POST", "/api/req/" + rid + "/transfers", { name: $("rqName").value, note: $("rqNote").value,
          files: files.map(function (f) { return { name: f.name, size: f.size, chunk_size: info.chunk_size }; }) }).then(function (t) {
          var jobs = [];
          t.files.forEach(function (tf, i) {
            var cs = tf.chunk_size || info.chunk_size, n = Math.ceil(files[i].size / cs);
            for (var c = 0; c < n; c++) jobs.push({ f: files[i], fid: tf.id, c: c, cs: cs });
          });
          resume = { sig: sig, t: t, jobs: jobs, sent: 0 };
          return resume;
        });
      begin.then(function (R) {
        var next = 0, failed = null;
        function draw() {
          var pct = total ? Math.floor(R.sent * 100 / total) : 100;
          $("rqBar").style.width = pct + "%"; $("rqPct").textContent = T("올리는 중 {pct}% ({size})", { pct: pct, size: size(R.sent) });
        }
        function lane() {
          while (next < R.jobs.length && R.jobs[next].ok) next++;
          if (failed || next >= R.jobs.length) return Promise.resolve();
          var j = R.jobs[next++], blob = j.f.slice(j.c * j.cs, Math.min(j.f.size, (j.c + 1) * j.cs));
          return putReq(R.t, j, blob, 0).then(function () { j.ok = true; R.sent += blob.size; draw(); return lane(); },
            function (e) { failed = failed || e; });
        }
        draw();
        return Promise.all([lane(), lane(), lane()]).then(function () {
          if (failed) throw failed;
          return fetch("/api/transfers/" + R.t.id + "/complete", { method: "POST", credentials: "same-origin", headers: { "X-SP-Up": R.t.up } });
        }).then(function (r) { if (!r.ok) throw new Error(T("마무리하지 못했어요. 다시 올려 주세요.")); });
      }).then(function () {
        resume = null; picked = []; busy = false; keepAwake(false); paint(); show($("rqProg"), false); show($("rqPick"), false); show($("rqGo"), false); show($("rqDone"), true);
      }).catch(function (e) {
        busy = false; keepAwake(false); paint(); show($("rqProg"), false);
        if (e.status === 403 || e.status === 404) resume = null;      // 전송이 없어졌으면 처음부터
        else if (resume && resume.sent) $("rqGo").textContent = T("이어서 올리기");
        toast(e.message || T("올리지 못했어요"));
      });
    };
    window.addEventListener("beforeunload", function (e) { if (busy) { e.preventDefault(); e.returnValue = ""; } });
    function putReq(t, j, blob, tries) {
      var url = "/api/transfers/" + t.id + "/files/" + j.fid + "/chunks/" + j.c;
      var go = function (buf, sha) {
        var h = { "X-SP-Up": t.up }; if (sha) h["X-Chunk-SHA256"] = sha;
        return fetch(url, { method: "PUT", credentials: "same-origin", headers: h, body: buf }).then(function (r) {
          if (r.ok) return;
          return r.json().catch(function () { return {}; }).then(function (x) { var er = new Error(x.detail || T("올리지 못했어요 ({code})", { code: r.status })); er.status = r.status; throw er; });
        });
      };
      var p = CAN_HASH ? readBuf(blob).then(function (buf) { return crypto.subtle.digest("SHA-256", buf).then(function (h) { return go(buf, hex(h)); }); }) : go(blob, "");
      return p.catch(function (e) {
        var retry = !e.status || e.status >= 500 || e.status === 422 || e.status === 429;
        if (!retry || tries >= 6) throw e;
        return new Promise(function (ok) { setTimeout(ok, Math.min(15000, 800 * Math.pow(2, tries))); }).then(function () { return putReq(t, j, blob, tries + 1); });
      });
    }
  }
  // ---------------------------------------------------------- 파일 요청 링크: 로그인 없이 누구나 나에게 파일을 올리는 주소
  function openRequests() {
    api("GET", "/api/requests").then(function (r) {
      var rows = r.items.map(function (x) {
        return '<li class="rq-row"><div class="rq-m"><b>' + esc(x.title || T("제목 없음")) + "</b><span>" + esc(until(x.expires)) + " · " +
          T("{n}번 받음", { n: x.uploads }) + (x.accept ? " · " + (x.accept === "photo" ? T("사진·동영상") : T("문서")) : "") + '</span></div><div class="rq-a"><button class="chip" data-c="' + esc(x.link) + '">' + T("링크 복사") + "</button>" +
          '<button class="chip" data-q="' + esc(x.link) + '" data-t="' + esc(x.title || "") + '">QR</button>' +
          (navigator.share ? '<button class="chip" data-s="' + esc(x.link) + '" data-t="' + esc(x.title || "") + '">' + T("공유하기") + "</button>" : "") +
          '<button class="chip" data-x="' + esc(x.id) + '">' + T("마감") + "</button></div></li>";
      }).join("");
      openSheet("<h3>" + T("파일 요청 링크") + '</h3><p class="sub">' + T("이 링크를 받은 사람은 로그인 없이 나에게 파일을 올릴 수 있어요. 올라온 파일은 내 전송에 들어오고 알림이 와요.") + "</p>" +
        '<form class="rq-new" id="rqNew"><input class="pw-in" id="rqT" maxlength="60" placeholder="' + esc(T("무엇을 받을지 (예: 행사 사진 보내 주세요)")) + '" aria-label="' + esc(T("요청 제목")) + '">' +
        '<div class="seg mini" id="rqD" role="radiogroup" aria-label="' + esc(T("받는 기간")) + '"><button type="button" data-d="1">' + T("하루") + '</button><button type="button" data-d="7" class="on">' + T("7일") +
        '</button><button type="button" data-d="30">' + T("30일") + '</button></div>' +
        '<div class="seg mini" id="rqK" role="radiogroup" aria-label="' + esc(T("받을 파일 종류")) + '"><button type="button" data-k="" class="on">' + T("모든 파일") + '</button><button type="button" data-k="photo">' + T("사진·동영상") +
        '</button><button type="button" data-k="doc">' + T("문서") + "</button></div>" +
        '<textarea class="pw-in note-in" id="rqG" rows="2" maxlength="200" placeholder="' + esc(T("안내 문구 (선택, 예: 원본으로 올려 주세요)")) + '" aria-label="' + esc(T("안내 문구")) + '"></textarea>' +
        '<label class="rq-ck"><input type="checkbox" id="rqN"> ' + T("올리는 사람 이름을 꼭 받기") + '</label><button class="btn primary" type="submit">' + T("링크 만들기") + "</button></form>" +
        (rows ? '<ul class="rq-list">' + rows + "</ul>" : '<p class="hint">' + T("아직 만든 링크가 없어요.") + "</p>"));
      var days = 7, kind = "";
      $("rqK").onclick = function (e) { var b = closest(e.target, "button"); if (!b) return; kind = b.getAttribute("data-k"); [].forEach.call(this.children, function (x) { x.classList.toggle("on", x === b); }); };
      $("rqD").onclick = function (e) { var b = closest(e.target, "button"); if (!b) return; days = +b.getAttribute("data-d"); [].forEach.call(this.children, function (x) { x.classList.toggle("on", x === b); }); };
      $("rqNew").onsubmit = function (e) {
        e.preventDefault();
        api("POST", "/api/requests", { title: $("rqT").value, days: days, accept: kind, need_name: $("rqN").checked, guide: $("rqG").value }).then(function (x) { copyPlain(x.link); toast(T("링크를 만들고 복사했어요"), "ok"); openRequests(); })
          .catch(function (er) { toast(er.message); });
      };
      $("sheet").onclick = function (e) {
        var b = closest(e.target, "button"); if (!b) return;
        if (b.getAttribute("data-c")) { copyPlain(b.getAttribute("data-c")); toast(T("링크를 복사했어요"), "ok"); }
        else if (b.getAttribute("data-q")) {   // 행사장·게시판에 붙여 두는 QR
          openSheet("<h3>" + esc(b.getAttribute("data-t") || T("파일 요청 링크")) + '</h3><p class="sub">' + T("이 QR을 찍으면 로그인 없이 나에게 파일을 올릴 수 있어요.") +
            '</p><img class="rq-qr" alt="QR" src="/api/qr.svg?d=' + encodeURIComponent(b.getAttribute("data-q")) + '"><div class="row"><button class="btn ghost" id="rqBack">' + T("돌아가기") + "</button></div>");
          $("rqBack").onclick = openRequests;
        }
        else if (b.getAttribute("data-s")) navigator.share({ title: "SendPic", text: T("여기로 파일을 올려 주세요") + (b.getAttribute("data-t") ? ": " + b.getAttribute("data-t") : ""), url: b.getAttribute("data-s") }).catch(function () { });
        else if (b.getAttribute("data-x")) {
          if (!confirm(T("이 링크를 마감할까요? 더는 올릴 수 없어요. 이미 받은 파일은 그대로예요."))) return;
          api("DELETE", "/api/requests/" + b.getAttribute("data-x")).then(openRequests);
        }
      };
    }).catch(function (e) { toast(e.message); });
  }
  // ---------------------------------------------------------- 회원 탈퇴
  function openLeave() {
    openSheet("<h3>" + T("회원 탈퇴") + '</h3><p class="sub">' + T("탈퇴하면 아래 내용이 바로 지워지고 되돌릴 수 없어요.") + '</p><ul class="leave-l"><li>' +
      T("보낸 파일과 링크 모두 (받는 사람도 더는 받을 수 없어요)") + "</li><li>" + T("파일 요청 링크, 터미널 토큰, 내 저장소 연결") + "</li><li>" +
      T("남은 픽 {n}개와 이용 통계, 계정 정보", { n: (me && me.picks) || 0 }) + '</li></ul><label class="leave-c"><input type="checkbox" id="lvCk"> <span>' + T("모두 지워지는 것을 확인했어요") + "</span></label>" +
      '<div class="row"><button class="btn danger" id="lvGo" disabled>' + T("탈퇴하기") + '</button><button class="btn ghost" id="lvNo">' + T("취소") + "</button></div>");
    $("lvCk").onchange = function () { $("lvGo").disabled = !this.checked; };
    $("lvNo").onclick = closeSheet;
    $("lvGo").onclick = function () {
      $("lvGo").disabled = true;
      api("POST", "/api/me/delete", { confirm: true }).then(function () {
        try { localStorage.clear(); } catch (e) { }
        openSheet("<h3>" + T("탈퇴했어요") + '</h3><p class="sub">' + T("그동안 이용해 주셔서 고마워요.") + '</p><div class="row"><a class="btn primary" href="/">' + T("처음으로") + "</a></div>");
      }).catch(function (e) { $("lvGo").disabled = false; toast(e.message); });
    };
  }
  // ---------------------------------------------------------- 터미널에서 보내기 (curl)
  function openCli() {
    api("GET", "/api/me/token").then(function (st) {
      var mb = Math.floor(st.max_bytes / 1048576);
      function render(tok) {
        var cmd = 'curl -T 파일이름 -H "Authorization: Bearer ' + (tok || "토큰") + '" ' + BASE + "/api/cli/";
        openSheet("<h3>" + T("터미널에서 보내기") + '</h3><p class="sub">' + T("서버·노트북 터미널에서 curl 한 줄로 보내고 번호·링크를 바로 받아요. 파일 1개 {mb}MB까지.", { mb: mb }) + "</p>" +
          (tok ? '<p class="hint warn">' + T("토큰은 지금 한 번만 보여요. 안전한 곳에 적어 두세요.") + '</p><code class="sha" id="cliTok">' + esc(tok) + "</code>" : "") +
          '<code class="sha cmd" id="cliCmd">' + esc(cmd) + "</code>" +
          '<p class="hint">' + T("더 큰 파일·여러 파일은 스크립트로 조각내어 보내요 (끊겨도 조각마다 다시 시도).") + '</p><code class="sha cmd">' +
          esc("curl -fsSL " + BASE + "/sendpic.sh -o sendpic && chmod +x sendpic\nSENDPIC_TOKEN=" + (tok || "토큰") + " ./sendpic 큰파일.zip 사진.jpg") + "</code>" +
          '<p class="hint mono">' + T("보관 시간 줄이기: 주소 끝에 ?hours=1") + "<br>" + T("JSON 으로 받기: -H \"Accept: application/json\"") + "</p>" +
          '<div class="row">' + (tok ? '<button class="btn primary" id="cliCopy">' + T("명령 복사") + "</button>" : "") +
          '<button class="btn ' + (tok ? "ghost" : "primary") + '" id="cliNew">' + (st.has || tok ? T("토큰 새로 받기") : T("토큰 받기")) + "</button>" +
          (st.has || tok ? '<button class="btn ghost" id="cliOff">' + T("토큰 끊기") + "</button>" : "") + "</div>");
        if ($("cliCopy")) $("cliCopy").onclick = function () { copyPlain(cmd); toast(T("복사했어요"), "ok"); };
        $("cliNew").onclick = function () {
          if ((st.has || tok) && !confirm(T("새 토큰을 받으면 예전 토큰은 더 쓸 수 없어요. 계속할까요?"))) return;
          api("POST", "/api/me/token").then(function (r) { st.has = true; render(r.token); }).catch(function (e) { toast(e.message); });
        };
        if ($("cliOff")) $("cliOff").onclick = function () { api("DELETE", "/api/me/token").then(function () { st.has = false; render(""); toast(T("토큰을 끊었어요"), "ok"); }); };
      }
      render("");
    }).catch(function (e) { toast(e.message); });
  }
  function openStore() {
    api("GET", "/api/storage").then(function (st) {
      var c = st.conf;
      var now = st.active ? T("내 저장소: {kind} · {bucket}", { kind: c.provider === "r2" ? "Cloudflare R2" : "AWS S3", bucket: c.bucket })
        : st.admin_store ? T("지금은 SendPic 공용 저장소에 보관해요.") : T("지금은 SendPic 서버에 보관해요.");
      openSheet("<h3>" + T("내 저장소") + '</h3><p class="sub">' + T("내 Cloudflare R2 나 AWS S3 버킷을 연결하면, 내가 보내는 파일을 내 버킷에 보관해요. 받는 사람은 지금처럼 번호나 링크로 받아요.") + "</p>" +
        '<p class="st-now' + (st.active ? " on" : "") + '">' + esc(now) + (st.active && st.remote_files ? " · " + esc(T("옮긴 파일 {n}개, {size}", { n: st.remote_files, size: size(st.remote_bytes) })) : "") + "</p>" +
        (st.error ? '<p class="st-err">' + esc(T("최근 옮기기 실패: {msg}", { msg: st.error })) + "</p>" : "") +
        '<div class="st-form">' + storeForm(c) + "</div>" +
        '<details class="st-help"><summary>' + T("키 만드는 법") + "</summary><p>" +
        T("Cloudflare R2: 대시보드 > R2 > 버킷 만들기 > API 토큰 관리 > 'Object Read & Write' 토큰. 계정 ID는 R2 개요 화면에 있어요. 무료 구간은 한 달 10GB 저장, 내보내기 요금 없음.") + "</p><p>" +
        T("AWS S3: 버킷을 만들고, 그 버킷에 s3:PutObject·s3:GetObject·s3:DeleteObject 권한만 준 IAM 사용자의 액세스 키를 넣으세요.") + "</p><p>" +
        T("내 저장소를 쓰면 서버 보관 한도가 적용되지 않아요. 보관 기간 규칙은 같고, 기간이 지나면 SendPic이 만든 파일만 지워요.") + "</p></details>" +
        '<p class="st-res" id="stRes" aria-live="polite"></p>' +
        '<div class="row"><button class="btn ghost" id="stTest">' + T("연결 테스트") + '</button><button class="btn primary" id="stSave">' + T("저장") + "</button></div>" +
        (st.active ? '<button class="lnk st-off" id="stOff">' + T("내 저장소 끊기") + "</button>" : "") +
        '<div class="row"><button class="btn ghost" id="stClose">' + T("닫기") + "</button></div>");
      storeProv();
      $("stProv").onclick = function (e) {
        var b = closest(e.target, "button"); if (!b) return;
        [].forEach.call(this.children, function (x) { x.classList.toggle("on", x === b); }); storeProv();
      };
      var res = function (ok, msg) { var el = $("stRes"); el.className = "st-res " + (ok ? "ok" : "bad"); el.textContent = msg; };
      $("stTest").onclick = function () {
        var b = this; b.disabled = true; res(true, T("확인하는 중…"));
        api("POST", "/api/storage/test", storeRead()).then(function (r) { res(r.ok, r.ok ? T("연결됐어요 ({ms}ms). 올리기·읽기·지우기 모두 돼요.", { ms: r.ms }) : r.error); })
          .catch(function (e) { res(false, e.message); }).then(function () { b.disabled = false; });
      };
      $("stSave").onclick = function () {
        var b = this; b.disabled = true; res(true, T("연결을 확인하고 저장하는 중…"));
        api("PUT", "/api/storage", storeRead()).then(function () { toast(T("내 저장소를 연결했어요. 이제 보내는 파일은 내 버킷에 보관해요."), "ok"); openStore(); })
          .catch(function (e) { res(false, e.message); }).then(function () { b.disabled = false; });
      };
      if ($("stOff")) $("stOff").onclick = function () {
        if (!confirm(T("내 저장소 연결을 끊을까요? 이미 보낸 파일은 보관 기간 동안 계속 받을 수 있어요."))) return;
        api("DELETE", "/api/storage").then(function () { toast(T("내 저장소 연결을 끊었어요")); openStore(); });
      };
      $("stClose").onclick = closeSheet;
    }).catch(function (e) { toast(e.message); });
  }

  // ---------------------------------------------------------- 공지 띠
  function loadNotice() {
    api("GET", "/api/notice").then(function (n) {
      if (!n.text) return;
      var key = "sp_notice_" + n.text.length + "_" + n.text.slice(0, 20);
      try { if (localStorage.getItem(key)) return; } catch (e) { }
      var a = $("noticeText"); a.textContent = n.text;
      if (n.link && /^https?:\/\//.test(n.link)) { a.href = n.link; a.target = "_blank"; a.rel = "noopener"; }
      $("notice").className = "notice" + (n.level === "warn" ? " warn" : "");
      $("noticeX").onclick = function () { show($("notice"), false); try { localStorage.setItem(key, "1"); } catch (e) { } };
    }).catch(function () { });
  }
  loadNotice();

  // ---------------------------------------------------------- 광고 자리 (직접 광고 → 없으면 애드센스 → 없으면 비움)
  var adsenseLoaded = false;
  // 화면에 절반 이상, 1초 넘게 보였을 때만 노출로 알림 (스크롤 밖·백그라운드 탭은 집계 안 함)
  function watchSeen(el, tok) {
    if (!tok) return;
    var timer = null, sent = false;
    function report() {
      if (sent || document.hidden) return;
      sent = true;
      api("POST", "/api/ads/seen", { tok: tok }).catch(function () { });
    }
    if (!("IntersectionObserver" in window)) { setTimeout(report, 1000); return; }
    var io = new IntersectionObserver(function (es) {
      es.forEach(function (e) {
        if (e.intersectionRatio >= 0.5) { if (!timer) timer = setTimeout(function () { report(); io.disconnect(); }, 1000); }
        else { clearTimeout(timer); timer = null; }
      });
    }, { threshold: [0, 0.5, 1] });
    io.observe(el);
  }
  function loadAd(el, tid) {
    if (!el || el.getAttribute("data-loaded")) return;
    el.setAttribute("data-loaded", "1");
    api("GET", "/api/ads?slot=" + el.getAttribute("data-slot") + (tid ? "&tid=" + tid : "")).then(function (a) {
      if (a.type === "direct") {
        el.innerHTML = '<a class="ad-card" href="' + esc(a.href) + '" target="_blank" rel="noopener sponsored">' +
          '<img src="' + esc(a.img) + '" alt="' + esc(a.title) + '" loading="lazy"><span class="ad-tag">' + T("광고") + "</span>" +
          '<span class="ad-title">' + esc(a.title) + "</span></a>";
        show(el, true);
        watchSeen(el, a.tok);
      } else if (a.type === "adsense") {
        el.innerHTML = '<ins class="adsbygoogle" data-ad-client="' + esc(a.client) + '" data-ad-slot="' + esc(a.slot) +
          '" data-ad-format="auto" data-full-width-responsive="true"></ins>';
        show(el, true);
        if (!adsenseLoaded) {
          adsenseLoaded = true;
          var sc = document.createElement("script");
          sc.async = true; sc.crossOrigin = "anonymous";
          sc.src = "https://pagead2.googlesyndication.com/pagead/js/adsbygoogle.js?client=" + encodeURIComponent(a.client);
          document.head.appendChild(sc);
        }
        try { (window.adsbygoogle = window.adsbygoogle || []).push({}); } catch (e) { }
      }
    }).catch(function () { });
  }
  if (!RECV_TID) loadAd($("adHome"));

  // ---------------------------------------------------------- 신고하기 (받는 사람)
  $("rReport").onclick = function () {
    var reasons = C.reasons || {}, items = "";
    for (var k in reasons) items += '<li><label><input type="radio" name="rr" value="' + k + '">' + esc(T(reasons[k])) + "</label></li>";
    openSheet("<h3>" + T("이 전송 신고하기") + '</h3><p class="sub">' + T("불법·유해한 파일이면 알려 주세요. 확인 후 삭제하고 보낸 사람의 이용을 제한해요.") + "</p>" +
      '<ul class="reasons">' + items + '</ul><textarea class="ta" id="rrDetail" rows="3" maxlength="500" placeholder="' + T("자세한 내용 (선택)") + '"></textarea>' +
      '<div class="row"><button class="btn ghost" id="rrNo">' + T("취소") + '</button><button class="btn primary" id="rrGo">' + T("신고하기") + "</button></div>");
    $("rrNo").onclick = closeSheet;
    $("rrGo").onclick = function () {
      var picked = document.querySelector("input[name=rr]:checked");
      if (!picked) { toast(T("신고 사유를 고르세요"), "warn"); return; }
      api("POST", "/api/r/" + RECV_TID + "/report", { reason: picked.value, detail: $("rrDetail").value })
        .then(function () { closeSheet(); toast(T("신고했어요. 확인 후 처리할게요."), "ok"); })
        .catch(function (e) { toast(e.message); });
    };
  };

  wsConnect();
})();
