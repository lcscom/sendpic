/* SendPic 관리 콘솔 — 왼쪽 메뉴 + 오른쪽 내용. ES2017 (구형 iOS Safari 호환) */
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var area = $("area");
  var ME = null, CUR = "", timer = null;

  function esc(s) { return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); }
  function show(el, on) { el.classList.toggle("hide", !on); }
  function api(method, url, body, raw, retried) {
    var H = window.SPHuman;
    var o = { method: method, credentials: "same-origin", headers: H ? H.headers({}) : {} };
    if (raw) { o.body = raw; o.headers["Content-Type"] = raw.type || "application/octet-stream"; }
    else if (body !== undefined) { o.body = JSON.stringify(body); o.headers["Content-Type"] = "application/json"; }
    return fetch(url, o).then(function (r) {
      var key = H && !retried ? H.challengeOf(r) : "";   // 봇 감지: 사람 확인 뒤 한 번 더
      if (key) return H.solve(key).then(function () { return api(method, url, body, raw, true); });
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (r.status === 401 || (r.status === 403 && url.indexOf("/api/admin/") === 0 && url !== "/api/admin/login")) { boot(); }
        if (!r.ok) throw new Error(j.detail || ("요청 실패 (" + r.status + ")"));
        return j;
      });
    });
  }
  var toastT;
  function toast(m) { var t = $("toast"); t.textContent = m; show(t, true); clearTimeout(toastT); toastT = setTimeout(function () { show(t, false); }, 2600); }
  function openSheet(html) { $("sheet").innerHTML = html; show($("sheet"), true); show($("sheetBg"), true); }
  function closeSheet() { show($("sheet"), false); show($("sheetBg"), false); }
  $("sheetBg").onclick = closeSheet;
  document.addEventListener("keydown", function (e) { if (e.key === "Escape") closeSheet(); });

  // 확인 시트 — 되돌릴 수 없는 작업 전에 무엇이 일어나는지 보여 주고 묻기
  function confirmSheet(title, sub, okLabel) {
    return new Promise(function (resolve) {
      openSheet("<h3>" + esc(title) + '</h3><p class="sub">' + esc(sub) + '</p><div class="row"><button class="btn ghost" id="cfNo">취소</button>' +
        '<button class="btn primary" id="cfOk">' + esc(okLabel) + "</button></div>");
      $("cfNo").onclick = function () { closeSheet(); resolve(false); };
      $("cfOk").onclick = function () { closeSheet(); resolve(true); };
    });
  }

  // ---------------------------------------------------------- 숫자·시간 표기
  function size(n) {
    n = +n || 0; if (n < 1024) return n + " B";
    var u = ["KB", "MB", "GB", "TB"], i = -1;
    do { n /= 1024; i++; } while (n >= 1024 && i < u.length - 1);
    return (n >= 100 ? n.toFixed(0) : n >= 10 ? n.toFixed(1) : n.toFixed(2)) + " " + u[i];
  }
  function num(n) { return (+n || 0).toLocaleString("ko-KR"); }
  function ago(t) {
    if (!t) return "-";
    var s = Math.floor(Date.now() / 1000 - t);
    if (s < 0) { s = -s; return s < 3600 ? Math.ceil(s / 60) + "분 뒤" : s < 86400 ? Math.round(s / 3600) + "시간 뒤" : Math.round(s / 86400) + "일 뒤"; }
    return s < 60 ? "방금" : s < 3600 ? Math.floor(s / 60) + "분 전" : s < 86400 ? Math.floor(s / 3600) + "시간 전" : Math.floor(s / 86400) + "일 전";
  }
  function dt(t) {
    if (!t) return "-";
    var d = new Date(t * 1000), p = function (x) { return (x < 10 ? "0" : "") + x; };
    return d.getFullYear() + "." + p(d.getMonth() + 1) + "." + p(d.getDate()) + " " + p(d.getHours()) + ":" + p(d.getMinutes());
  }
  function pct(a, b) { return b ? (a / b * 100).toFixed(a / b < 0.1 ? 2 : 1) + "%" : "-"; }
  function stamp() { var d = new Date(); $("upd").textContent = d.toLocaleTimeString("ko-KR") + " 업데이트"; }

  // ---------------------------------------------------------- 로그인
  function boot() {
    api("GET", "/api/admin/whoami").then(function (w) {
      if (w.admin) {
        ME = w; show($("login"), false); show($("shell"), true);
        $("who").textContent = w.who === "password" ? "비밀번호 로그인" : w.who.replace(/^kakao:/, "");
        route();
        return;
      }
      show($("shell"), false); show($("login"), true);
      show($("pwForm"), w.password_login);
      show($("kakaoLogin"), w.kakao);
      show($("googleLogin"), !!w.google);
      $("kakaoLogin").href = "/auth/kakao/login?next=/admin";
      if (!w.password_login && !w.kakao) $("loginMsg").textContent = "관리자 로그인 방법이 없어요. 서버에 SENDPIC_ADMIN_PASSWORD 또는 카카오 키를 설정하세요.";
      setTimeout(function () { if (w.password_login) $("pw").focus(); }, 50);
    }).catch(function () { $("loginMsg").textContent = "서버에 연결할 수 없어요. 잠시 뒤 새로고침하세요."; show($("login"), true); });
  }
  // 비밀번호 → (2단계 인증이 켜져 있으면) 인증 앱 코드
  $("pwForm").onsubmit = function (e) {
    e.preventDefault();
    var H = window.SPHuman, h = H ? H.headers({ "Content-Type": "application/json" }) : { "Content-Type": "application/json" };
    var send = function () {
      return fetch("/api/admin/login", { method: "POST", credentials: "same-origin", headers: h,
        body: JSON.stringify({ password: $("pw").value, otp: $("otp").value }) });
    };
    send().then(function (r) {
      var key = H ? H.challengeOf(r) : "";
      return key ? H.solve(key).then(send) : r;
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (r.ok) { $("pw").value = ""; $("otp").value = ""; show($("otp"), false); boot(); return; }
        if (r.headers.get("X-SP-OTP")) { show($("otp"), true); $("otp").focus(); $("otp").select(); }
        $("loginMsg").textContent = j.detail || ("로그인 실패 (" + r.status + ")");
        if (!r.headers.get("X-SP-OTP")) $("pw").select();
      });
    }).catch(function (er) { $("loginMsg").textContent = er.message || "로그인 실패"; });
  };
  $("logout").onclick = function () {
    var kakao = ME && ME.who && ME.who.indexOf("kakao:") === 0;
    api("POST", "/api/admin/logout").then(function () { return kakao ? api("POST", "/auth/logout") : null; })
      .then(function () { ME = null; location.hash = ""; boot(); });
  };
  $("refresh").onclick = function () { route(true); };

  function loadBadges() {
    api("GET", "/api/admin/stats").then(function (s) {
      var c = $("repCnt"); c.textContent = s.reports_open > 99 ? "99+" : s.reports_open; show(c, s.reports_open > 0);
    }).catch(function () { });
  }

  // ---------------------------------------------------------- 라우팅 (#dash, #transfers ...)
  var VIEWS = {
    dash: ["대시보드", "오늘 서비스 상태와 최근 14일 흐름", viewDash],
    transfers: ["전송", "보관 중인 전송 — 눌러서 파일과 받은 기록 보기", viewTransfers],
    reports: ["신고", "받는 사람이 보낸 신고 — 확인 후 삭제하거나 보낸 사람을 차단", viewReports],
    users: ["사용자", "카카오로 로그인한 보내는 사람", viewUsers],
    ads: ["광고", "직접 광고를 우선 보여 주고, 없을 때 애드센스로 채워요", viewAds],
    picks: ["픽", "무료 보관은 하루, 더 길게 두려면 픽 — 잔액·사용 기록·가격", viewPicks],
    settings: ["설정", "저장하면 서버를 다시 켜지 않아도 바로 적용돼요", viewSettings],
    connect: ["연동", "Cloudflare R2·S3 저장소, 구글·카카오 로그인, 바이러스 검사, 지표 — 키를 넣으면 바로 적용돼요", viewConnect],
    notice: ["공지", "모든 화면 위쪽에 띠로 보여요", viewNotice],
    errors: ["오류", "사용자 브라우저에서 난 자바스크립트 오류 — 같은 오류는 하루 한 줄로 묶어 횟수만 세요 (30일 보관)", viewErrors],
    audit: ["감사 로그", "관리자가 한 작업 기록 (최근 300건)", viewAudit],
    system: ["시스템", "서버 정보와 데이터 백업", viewSystem]
  };
  function route(force) {
    var v = (location.hash || "#dash").slice(1);
    if (!VIEWS[v]) v = "dash";
    if (v === CUR && !force) return;
    CUR = v;
    var links = document.querySelectorAll("#nav a");
    for (var i = 0; i < links.length; i++) {
      var on = links[i].getAttribute("data-v") === v;
      links[i].classList.toggle("on", on);
      if (on) { links[i].setAttribute("aria-current", "page"); if (links[i].scrollIntoView && window.innerWidth <= 820) links[i].scrollIntoView({ block: "nearest", inline: "center" }); }
      else links[i].removeAttribute("aria-current");
    }
    $("vTitle").textContent = VIEWS[v][0]; $("vSub").textContent = VIEWS[v][1];
    document.title = VIEWS[v][0] + " · SendPic 관리";
    clearInterval(timer); timer = null;
    area.onclick = null;
    VIEWS[v][2]();
    loadBadges();
  }
  window.addEventListener("hashchange", function () { if (ME) route(); });

  function loading() { area.innerHTML = '<div class="card glass"><p class="empty">불러오는 중…</p></div>'; }
  function failed(e) { area.innerHTML = '<div class="card glass"><p class="empty">' + esc(e.message) + "</p></div>"; }

  // ---------------------------------------------------------- 대시보드
  function viewDash() {
    loading();
    function load() {
      Promise.all([api("GET", "/api/admin/stats"), api("GET", "/api/admin/daily?days=14")]).then(function (r) {
        if (CUR !== "dash") return;
        LAST = r; renderDash(r[0], r[1].days); stamp();
      }).catch(failed);
    }
    load();
    var n = 0;
    timer = setInterval(function () { if (document.hidden) return; n++; live(); if (n % 3 === 0) load(); }, 10000);
  }
  // 실시간 현황 (10초마다): 지금 올리는 중, 열려 있는 화면, 보관 중인 전송, 오늘 수치
  function live() {
    api("GET", "/api/admin/live").then(function (l) {
      var el = $("liveRow"); if (!el || CUR !== "dash") return;
      el.innerHTML = '<span class="live-dot"></span><b>지금</b>' +
        "<span>올리는 중 <em>" + num(l.uploading) + "</em>" + (l.uploading ? " (" + size(l.uploading_bytes) + ")" : "") + "</span>" +
        "<span>열려 있는 화면 <em>" + num(l.online) + "</em></span>" +
        "<span>오늘 전송 <em>" + num(l.today.transfers) + "</em> · " + size(l.today.bytes) + "</span>" +
        "<span>오늘 받기 <em>" + num(l.today.downloads) + "</em></span>" +
        "<span>오늘 가입 <em>" + num(l.today.users_new) + "</em></span>" +
        (l.pin_surge && l.pin_surge.on ? '<a class="status-no" href="#system" style="text-decoration:none">번호 대입 의심: 10분 ' + num(l.pin_surge.now) + "번 실패 · IP당 3번으로 제한 중</a>" : "");
    }).catch(function () { });
  }
  function renderDash(s, days) {
    var used = s.disk.used / s.disk.total, ad = s.ads;
    var tot = function (k) { return days.reduce(function (a, d) { return a + (d[k] || 0); }, 0); };
    setTimeout(live, 0);
    area.innerHTML =
      '<div class="liverow glass" id="liveRow"><span class="live-dot"></span><b>지금</b><span>불러오는 중…</span></div>' +
      '<div class="kpis">' +
      kpi("보관 중인 전송", num(s.transfers) + "건", size(s.transfer_bytes) + (s.uploading ? " · 올리는 중 " + s.uploading : "")) +
      '<div class="kpi glass' + (used > 0.85 ? " alert" : "") + '"><span>디스크</span><b>' + (used * 100).toFixed(0) + '%</b>' +
      '<div class="meterline' + (used > 0.85 ? " warn" : "") + '" role="meter" aria-valuemin="0" aria-valuemax="100" aria-valuenow="' + (used * 100).toFixed(0) + '"><i style="width:' + (used * 100).toFixed(1) + '%"></i></div>' +
      "<small>남은 공간 " + size(s.disk.free) + "</small></div>" +
      kpi("최근 24시간 받기", num(s.received_24h) + "회", "지금 접속 " + num(s.online) + "명 · 사용자 " + num(s.users) + "명") +
      '<a class="kpi glass' + (s.reports_open ? " alert" : "") + '" href="#reports" style="text-decoration:none;color:inherit"><span>처리할 신고</span><b>' + num(s.reports_open) + "건</b><small>" +
      (s.reports_open ? "눌러서 확인하기" : "밀린 신고 없음") + "</small></a>" +
      "</div>" +
      '<div class="grid2">' +
      chartCard("새 전송", "건", days, "transfers", num(tot("transfers")) + "건", function (v) { return num(v) + "건"; }) +
      chartCard("올린 용량", "", days, "bytes", size(tot("bytes")), size) +
      chartCard("받기", "회", days, "downloads", num(tot("downloads")) + "회", function (v) { return num(v) + "회"; }) +
      chartCard("광고 클릭", "회", days, "ad_clk", num(tot("ad_clk")) + "회 · 클릭률 " + pct(tot("ad_clk"), tot("ad_imp")), function (v, d) {
        return num(v) + "회 클릭 / 노출 " + num(d.ad_imp) + "회";
      }) +
      "</div>" +
      netCard(days) +
      '<div class="grid2">' +
      '<div class="card glass"><h2>광고</h2><p class="sub">전체 누적</p><dl class="kv" style="margin-top:6px"><dt>노출</dt><dd>' + num(ad.impressions) +
      "회</dd><dt>클릭</dt><dd>" + num(ad.clicks) + "회 (" + pct(ad.clicks, ad.impressions) + ")</dd><dt>게재 중인 직접 광고</dt><dd>" + num(ad.active) +
      '개</dd></dl></div>' +
      '<div class="card glass"><div class="card-h"><div><h2>일별 숫자</h2><p class="sub" style="margin:0">차트와 같은 값을 표로 보기</p></div>' +
      '<a class="chip" href="/api/admin/export/daily.csv?days=90" download>최근 90일 CSV</a></div><details><summary class="chip" style="display:inline-flex">표 펼치기</summary>' +
      dayTable(days) + "</details></div></div>";
    bindCharts();
  }
  // 직접 전송·네트워크 건강도 (최근 14일): 테더링·망 전환에서도 전송이 이어지는지 보는 지표
  function netCard(days) {
    var t = function (k) { return days.reduce(function (a, d) { return a + (d[k] || 0); }, 0); };
    var tries = t("p2p_try"), ok = t("p2p_ok"), host = t("p2p_host"), inet = t("p2p_srflx") + t("p2p_prflx"), relay = t("p2p_relay");
    var paths = host + inet + relay;
    return '<div class="card glass" style="margin-bottom:14px"><div class="card-h"><div><h2>전송 품질</h2><p class="sub" style="margin:0">최근 14일 · 기기끼리 바로 보내기와 네트워크 복구</p></div></div>' +
      '<div class="kpis" style="margin:8px 0 0">' +
      '<div class="kpi glass"><span>바로 보내기 성공률</span><b>' + (tries ? pct(ok, tries) : "-") + "</b><small>시도 " + num(tries) + "번 · 성공 " + num(ok) + "번 · 실패 " + num(t("p2p_fail")) + "번</small></div>" +
      '<div class="kpi glass"><span>연결된 길</span><b>' + (paths ? pct(host, paths) : "-") + "</b><small>같은 Wi-Fi·핫스팟 안 " + num(host) + " · 인터넷 경유 " + num(inet) + (relay ? " · 중계 " + num(relay) : "") + "</small></div>" +
      '<div class="kpi glass"><span>망 전환 후 이어 올림</span><b>' + num(t("net_switch")) + "번</b><small>Wi-Fi ↔ 셀룰러·핫스팟 전환 때 끊긴 조각을 바로 다시 보냄</small></div>" +
      '<div class="kpi glass"><span>조각 재전송</span><b>' + num(t("upload_retry")) + "번</b><small>그중 25초 정체로 끊고 다시 " + num(t("stall_abort")) + "번</small></div>" +
      "</div></div>";
  }
  function kpi(label, value, sub) { return '<div class="kpi glass"><span>' + esc(label) + "</span><b>" + esc(value) + "</b><small>" + esc(sub) + "</small></div>"; }

  // 막대 차트: 한 계열이라 범례 없이 제목이 곧 이름. 막대마다 넓은 투명 영역에 툴팁.
  var CHARTS = {}, LAST = null, rsT;
  window.addEventListener("resize", function () {
    clearTimeout(rsT);
    rsT = setTimeout(function () { if (CUR === "dash" && LAST) renderDash(LAST[0], LAST[1].days); }, 150);
  });
  function chartCard(title, unit, days, key, total, fmt) {
    var id = "c_" + key, H = 150, padB = 20, padT = 16;
    // 화면 폭에 맞춘 실제 픽셀 크기로 그림 (늘려 그리면 글자가 찌그러짐)
    var aw = area.clientWidth || 600, W = Math.max(240, Math.round((window.innerWidth > 900 ? (aw - 14) / 2 : aw) - 42));
    var vals = days.map(function (d) { return d[key] || 0; });
    var max = Math.max.apply(null, vals.concat([1]));
    var bw = W / vals.length, gap = Math.max(2, bw * 0.28), barW = bw - gap, base = H - padB;
    var bars = "", hits = "", labels = "";
    vals.forEach(function (v, i) {
      var h = v ? Math.max(3, (base - padT) * v / max) : 0, x = i * bw + gap / 2, y = base - h, r = Math.min(4, barW / 2, h);
      if (h) bars += '<path class="bar-r" data-b="' + i + '" d="M' + x + "," + base + "V" + (y + r) + "q0,-" + r + " " + r + ",-" + r + "H" + (x + barW - r) + "q" + r + ",0 " + r + "," + r + "V" + base + 'Z"/>';
      hits += '<rect x="' + (i * bw) + '" y="0" width="' + bw + '" height="' + H + '" fill="transparent" data-i="' + i + '"/>';
      if (i === 0 || i === vals.length - 1 || i === Math.floor(vals.length / 2))
        labels += '<text class="ax" x="' + (x + barW / 2) + '" y="' + (H - 4) + '" text-anchor="middle">' + days[i].day.slice(5).replace("-", "/") + "</text>";
    });
    CHARTS[id] = { days: days, key: key, fmt: fmt };
    var axisMax = key === "bytes" ? size(max) : num(max) + unit;
    return '<div class="card glass chart"><div class="card-h"><h2>' + esc(title) + '</h2><span class="total">' + esc(total) + '</span></div><p class="sub">최근 14일</p>' +
      '<svg id="' + id + '" viewBox="0 0 ' + W + " " + H + '" style="height:' + H + 'px" role="img" aria-label="' + esc(title) + " 최근 14일, 합계 " + esc(total) + '">' +
      '<defs><linearGradient id="gBar" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#3346E8"/><stop offset="1" stop-color="#3346E8" stop-opacity=".72"/></linearGradient></defs>' +
      '<line class="gl" x1="0" x2="' + W + '" y1="' + base + '" y2="' + base + '"/>' +
      '<line class="gl" x1="0" x2="' + W + '" y1="' + padT + '" y2="' + padT + '" stroke-dasharray="3 4"/>' +
      '<text class="ax" x="2" y="' + (padT - 4) + '">최대 ' + esc(axisMax) + "</text>" +
      bars + labels + '<g class="hit">' + hits + "</g></svg></div>";
  }
  function bindCharts() {
    var tip = $("tip");
    Object.keys(CHARTS).forEach(function (id) {
      var svg = $(id); if (!svg) return;
      var c = CHARTS[id];
      var move = function (e) {
        var t = e.target; if (!t.getAttribute || t.getAttribute("data-i") == null) { show(tip, false); return; }
        var idx = t.getAttribute("data-i"), d = c.days[+idx];
        [].forEach.call(svg.querySelectorAll(".bar-r"), function (b) { b.classList.toggle("dim", b.getAttribute("data-b") !== idx); });
        tip.textContent = d.day.slice(5).replace("-", "월 ") + "일 · " + c.fmt(d[c.key] || 0, d);
        var p = e.touches ? e.touches[0] : e;
        show(tip, true);
        var x = Math.min(window.innerWidth - tip.offsetWidth - 8, p.clientX + 12);
        tip.style.left = Math.max(8, x) + "px"; tip.style.top = (p.clientY - 40) + "px";
      };
      svg.addEventListener("mousemove", move);
      svg.addEventListener("touchstart", move, { passive: true });
      svg.addEventListener("mouseleave", function () {
        show(tip, false);
        [].forEach.call(svg.querySelectorAll(".bar-r"), function (b) { b.classList.remove("dim"); });
      });
    });
  }
  function dayTable(days) {
    return '<div style="overflow:auto;margin-top:10px"><table class="tbl"><thead><tr><th>날짜</th><th>새 전송</th><th>올린 용량</th><th>받기</th><th>새 사용자</th><th>광고 노출</th><th>광고 클릭</th><th>신고</th></tr></thead><tbody>' +
      days.slice().reverse().map(function (d) {
        return "<tr><td>" + d.day.slice(5) + "</td><td>" + num(d.transfers) + "</td><td>" + size(d.bytes) + "</td><td>" + num(d.downloads) + "</td><td>" + num(d.users_new) +
          "</td><td>" + num(d.ad_imp) + "</td><td>" + num(d.ad_clk) + "</td><td>" + num(d.reports) + "</td></tr>";
      }).join("") + "</tbody></table></div>";
  }

  // ---------------------------------------------------------- 공통: 검색 + 필터 목록
  // 목록 화면 공통: 검색·필터, (선택) 여러 개 골라 처리, (선택) 더 불러오기, (선택) CSV
  function listView(opts) {
    loading();
    var PAGE = 300;
    var state = { q: "", f: opts.filters ? opts.filters[0][0] : "", items: [], total: 0, shown: PAGE, sel: {} };
    function visible() {
      var qq = state.q.toLowerCase();
      return state.items.filter(function (it) { return (!opts.filters || opts.match(it, state.f)) && (!qq || opts.text(it).toLowerCase().indexOf(qq) >= 0); });
    }
    function selCount() { return Object.keys(state.sel).length; }
    function draw() {
      var items = visible();
      $("lst").innerHTML = items.length ? items.slice(0, state.shown).map(function (it) {
        var html = opts.row(it);
        if (!opts.bulk) return html;
        var id = opts.bulk.id(it);
        return html.replace("<li>", '<li><label class="pick"><input type="checkbox" data-sel="' + esc(id) + '"' + (state.sel[id] ? " checked" : "") +
          ' aria-label="선택"></label>');
      }).join("") : '<li class="empty">' + esc(opts.empty) + "</li>";
      var more = items.length > state.shown || (opts.paged && state.items.length < state.total);
      $("lstMore").classList.toggle("hide", !more);
      $("lstN").textContent = num(items.length) + "개" + (opts.paged && state.total > state.items.length ? " / 전체 " + num(state.total) : "");
      if (opts.bulk) {
        var n = selCount();
        $("bulkBar").classList.toggle("hide", !n);
        $("bulkN").textContent = n + "개 선택";
      }
    }
    function load(append) {
      var off = append ? state.items.length : 0;
      return opts.load(off).then(function (res) {
        var items = res.items || res;
        state.total = res.total || items.length;
        state.items = append ? state.items.concat(items) : items;
        if (!append) { state.sel = {}; state.shown = PAGE; }
        if (!$("lst")) {
          area.innerHTML = '<div class="card glass"><div class="toolbar"><input class="search" id="lstQ" type="search" placeholder="' + esc(opts.placeholder) + '" aria-label="검색">' +
            (opts.filters ? '<div class="seg" id="lstF">' + opts.filters.map(function (f, i) { return '<button data-f="' + f[0] + '"' + (i ? "" : ' class="on"') + ">" + esc(f[1]) + "</button>"; }).join("") + "</div>" : "") +
            '<span class="upd" id="lstN" style="margin-left:auto"></span>' + (opts.csv ? '<a class="chip" href="' + opts.csv + '" download>CSV</a>' : "") + "</div>" +
            (opts.bulk ? '<div class="bulk hide" id="bulkBar"><label class="pick"><input type="checkbox" id="bulkAll" aria-label="보이는 것 모두 선택"></label><span id="bulkN"></span>' +
              '<button class="chip" id="bulkClear">선택 해제</button><button class="chip red" id="bulkGo">' + esc(opts.bulk.label) + "</button></div>" : "") +
            '<ul class="rows" id="lst"></ul><button class="btn ghost hide" id="lstMore" style="margin-top:12px">더 보기</button></div>';
          $("lstQ").oninput = function () { state.q = this.value; state.shown = PAGE; draw(); };
          $("lstMore").onclick = function () {
            if (visible().length > state.shown) { state.shown += PAGE; draw(); }
            else if (opts.paged) load(true).then(function () { state.shown += PAGE; draw(); });
          };
          if (opts.bulk) {
            $("lst").addEventListener("change", function (e) {
              var id = e.target.getAttribute && e.target.getAttribute("data-sel"); if (id == null) return;
              if (e.target.checked) state.sel[id] = 1; else delete state.sel[id];
              draw();
            });
            $("bulkAll").onchange = function () {
              var on = this.checked;
              visible().slice(0, state.shown).forEach(function (it) { var id = opts.bulk.id(it); if (on) state.sel[id] = 1; else delete state.sel[id]; });
              draw();
            };
            $("bulkClear").onclick = function () { state.sel = {}; $("bulkAll").checked = false; draw(); };
            $("bulkGo").onclick = function () { opts.bulk.run(Object.keys(state.sel), function () { load(); }); };
          }
          if (opts.filters) $("lstF").onclick = function (e) {
            var b = e.target.closest("button"); if (!b) return;
            state.f = b.getAttribute("data-f");
            [].forEach.call(this.children, function (x) { x.classList.toggle("on", x === b); });
            draw();
          };
          $("lst").onclick = function (e) { opts.click(e, load); };
        }
        draw(); stamp();
      }).catch(failed);
    }
    load();
  }

  // ---------------------------------------------------------- 전송
  var SCAN = { clean: ["검사 통과", "green"], infected: ["악성 발견", "red"], error: ["검사 실패", "red"], scanning: ["검사 중", "blue"] };
  function viewTransfers() {
    listView({
      placeholder: "번호(ID)나 보낸 사람으로 찾기", empty: "조건에 맞는 전송이 없어요.",
      filters: [["all", "전체"], ["up", "올리는 중"], ["rep", "신고됨"], ["lock", "비밀번호"]],
      match: function (t, f) { return f === "all" || (f === "up" && t.status === "uploading") || (f === "rep" && t.reports) || (f === "lock" && t.locked); },
      text: function (t) { return t.id + " " + (t.owner || ""); },
      paged: true, csv: "/api/admin/export/transfers.csv",
      load: function (off) { return api("GET", "/api/admin/transfers?limit=500&offset=" + (off || 0)); },
      bulk: {
        label: "선택 삭제", id: function (t) { return t.id; },
        run: function (ids, reload) {
          confirmSheet("전송 " + ids.length + "건 삭제", "고른 전송의 파일을 서버에서 바로 지워요. 받는 사람은 더 이상 받을 수 없고, 되돌릴 수 없어요.", ids.length + "건 삭제").then(function (ok) {
            if (!ok) return;
            api("POST", "/api/admin/transfers/bulk-delete", { ids: ids }).then(function (r) { toast(r.deleted + "건 삭제했어요"); reload(); loadBadges(); }).catch(function (e) { toast(e.message); });
          });
        }
      },
      row: function (t) {
        var sc = SCAN[t.scan];
        return '<li><div class="m click" data-open="' + esc(t.id) + '"><div class="t">' + esc(t.owner || "알 수 없음") +
          (t.kind === "text" ? '<span class="badge">텍스트</span>' : "") + (t.status === "uploading" ? '<span class="badge blue">올리는 중</span>' : "") +
          (t.locked ? '<span class="badge">비밀번호</span>' : "") + (t.big ? '<span class="badge red">하루 안에 삭제</span>' : "") + (sc ? '<span class="badge ' + sc[1] + '">' + sc[0] + "</span>" : "") +
          (t.reports ? '<span class="badge red">신고 ' + t.reports + "</span>" : "") + '</div><div class="s">' + esc(t.id) + " · " +
          (t.kind === "text" ? "텍스트" : "파일 " + t.files + "개 · " + size(t.total)) + " · 받기 " + t.received + (t.max_dl ? "/" + t.max_dl : "") +
          " · " + ago(t.created) + " 올림 · " + ago(t.expires) + ' 만료</div></div><div class="acts"><button class="chip" data-open="' + esc(t.id) +
          '">자세히</button><button class="chip red" data-del="' + esc(t.id) + '">삭제</button></div></li>';
      },
      click: function (e, reload) {
        var b = e.target.closest("[data-open],[data-del]"); if (!b) return;
        var id = b.getAttribute("data-open") || b.getAttribute("data-del");
        if (b.hasAttribute("data-del")) delTransfer(id, reload); else openTransfer(id, reload);
      }
    });
  }
  function delTransfer(id, reload) {
    confirmSheet("전송 " + id + " 삭제", "서버에서 파일까지 바로 지워요. 받는 사람은 더 이상 받을 수 없고, 되돌릴 수 없어요.", "삭제하기").then(function (ok) {
      if (!ok) return;
      api("DELETE", "/api/admin/transfers/" + id).then(function () { toast("삭제했어요"); reload(); loadBadges(); }).catch(function (e) { toast(e.message); });
    });
  }
  function openTransfer(id, reload) {
    api("GET", "/api/admin/transfers/" + id).then(function (d) {
      var files = d.kind === "text" ? '<pre class="code">' + esc(d.text) + "</pre>" :
        '<ul class="rows">' + d.files.map(function (f) { return '<li><div class="m"><div class="t">' + esc(f.name) + '</div><div class="s">' + size(f.size) + " · 받기 " + f.downloads + "회</div></div></li>"; }).join("") + "</ul>";
      var ev = d.events.length ? '<ul class="rows">' + d.events.map(function (e) {
        return '<li><div class="m"><div class="t">' + esc(e.name || (e.kind === "zip" ? "전체 ZIP" : e.kind)) + '</div><div class="s">' + esc(e.device || "") + " · " +
          (e.state === "done" ? "받기 완료" : e.state === "start" ? "받는 중" : esc(e.state)) + " · " + dt(e.at) + "</div></div></li>";
      }).join("") + "</ul>" : '<p class="empty">아직 받은 기록이 없어요.</p>';
      openSheet("<h3>전송 " + esc(id) + "</h3>" + (d.scan_detail ? '<p class="sub">검사 결과: ' + esc(d.scan_detail) + "</p>" : "") +
        '<p class="sub" style="margin-top:10px">' + (d.kind === "text" ? "보낸 텍스트" : "파일") + '</p><div style="max-height:34vh;overflow:auto">' + files + "</div>" +
        '<p class="sub" style="margin-top:14px">받은 기록</p><div style="max-height:24vh;overflow:auto">' + ev + "</div>" +
        '<div class="row"><a class="btn ghost" href="/r/' + esc(id) + '" target="_blank" rel="noopener">받기 화면 열기</a><button class="btn primary" id="tdDel">삭제</button></div>');
      $("tdDel").onclick = function () { closeSheet(); delTransfer(id, reload); };
    }).catch(function (e) { toast(e.message); });
  }

  // ---------------------------------------------------------- 신고
  function viewReports() {
    listView({
      placeholder: "번호(ID)·사유·보낸 사람으로 찾기", empty: "처리할 신고가 없어요.",
      filters: [["open", "처리 전"], ["all", "전체"]],
      match: function (r, f) { return f === "all" || r.status === "open"; },
      text: function (r) { return r.tid + " " + r.reason + " " + (r.owner || "") + " " + (r.detail || ""); },
      load: function () { return api("GET", "/api/admin/reports?status=all").then(function (r) { return r.items; }); },
      row: function (r) {
        var st = r.status === "open" ? '<span class="badge red">처리 전</span>' : r.status === "dismissed" ? '<span class="badge">기각</span>' : '<span class="badge green">처리됨</span>';
        return '<li><div class="m"><div class="t">' + esc(r.reason) + st + (r.alive ? "" : '<span class="badge">전송 없음</span>') + '</div><div class="s">' +
          esc(r.tid) + " · 보낸 사람 " + esc(r.owner || "-") + " · " + ago(r.at) + (r.summary ? " · " + esc(r.summary) : "") + "</div>" +
          (r.detail ? '<div class="s" style="white-space:normal">“' + esc(r.detail) + "”</div>" : "") + "</div>" +
          (r.status === "open" ? '<div class="acts">' + (r.alive ? '<a class="chip" href="/r/' + esc(r.tid) + '" target="_blank" rel="noopener">열어 보기</a>' : "") +
            '<button class="chip" data-act="dismiss" data-id="' + r.id + '">기각</button><button class="chip red" data-act="delete" data-id="' + r.id + '">전송 삭제</button>' +
            (r.owner_id ? '<button class="chip red" data-act="block" data-id="' + r.id + '">삭제 + 차단</button>' : "") + "</div>" : "") + "</li>";
      },
      click: function (e, reload) {
        var b = e.target.closest("[data-act]"); if (!b) return;
        var act = b.getAttribute("data-act"), id = b.getAttribute("data-id");
        var msg = {
          dismiss: ["신고 기각", "문제가 없다고 보고 신고를 닫아요. 전송은 그대로 남아요.", "기각하기"],
          delete: ["전송 삭제", "신고된 전송의 파일을 지우고 같은 전송의 신고를 모두 닫아요. 되돌릴 수 없어요.", "삭제하기"],
          block: ["삭제하고 보낸 사람 차단", "전송을 지우고 보낸 사람은 더 이상 로그인·업로드를 못 해요. 차단은 사용자 메뉴에서 풀 수 있어요.", "삭제하고 차단"]
        }[act];
        confirmSheet(msg[0], msg[1], msg[2]).then(function (ok) {
          if (!ok) return;
          api("POST", "/api/admin/reports/" + id, { action: act }).then(function () { toast("처리했어요"); reload(); loadBadges(); }).catch(function (er) { toast(er.message); });
        });
      }
    });
  }

  // ---------------------------------------------------------- 사용자
  function viewUsers() {
    listView({
      placeholder: "닉네임이나 카카오 회원번호로 찾기", empty: "조건에 맞는 사용자가 없어요.",
      filters: [["all", "전체"], ["blocked", "차단"], ["adfree", "광고 없음"], ["admin", "관리자"]],
      match: function (u, f) { return f === "all" || (f === "blocked" && u.blocked) || (f === "adfree" && u.ad_free) || (f === "admin" && u.admin); },
      text: function (u) { return u.nickname + " " + u.kakao_id; },
      csv: "/api/admin/export/users.csv",
      load: function () { return api("GET", "/api/admin/users").then(function (r) { return r.items; }); },
      row: function (u) {
        return '<li>' + (u.image ? '<img class="av" src="' + esc(u.image) + '" alt="" loading="lazy" referrerpolicy="no-referrer">' : '<span class="av"></span>') +
          '<div class="m"><div class="t">' + esc(u.nickname) + (u.admin ? '<span class="badge blue">관리자</span>' : "") + (u.blocked ? '<span class="badge red">차단</span>' : "") +
          (u.ad_free ? '<span class="badge green">광고 없음</span>' : "") + '<span class="badge blue">' + num(u.picks) + "픽</span>" + (u.token ? '<span class="badge">터미널 토큰</span>' : "") + (u.requests ? '<span class="badge">요청 링크 ' + u.requests + "</span>" : "") + (u.allowed ? "" : '<span class="badge">허용 목록 밖</span>') + (u.reports ? '<span class="badge red">신고 ' + u.reports + "</span>" : "") +
          '</div><div class="s">' + esc(u.kakao_id) + " · 보관 " + u.transfers + "건 " + size(u.bytes) + " · 최근 로그인 " + ago(u.last_login) + " · 가입 " + dt(u.created).slice(0, 10) +
          '</div></div><div class="acts"><button class="chip" data-k="' + esc(u.kakao_id) + '" data-a="picks" data-n="' + esc(u.nickname) + '" data-p="' + u.picks + '">픽 지급</button>' +
          '<button class="chip" data-k="' + esc(u.kakao_id) + '" data-a="ad_free" data-v="' + (u.ad_free ? 0 : 1) + '">' + (u.ad_free ? "광고 다시 보이기" : "광고 없음") +
          '</button><button class="chip' + (u.blocked ? "" : " red") + '" data-k="' + esc(u.kakao_id) + '" data-a="blocked" data-v="' + (u.blocked ? 0 : 1) + '">' + (u.blocked ? "차단 풀기" : "차단") +
          '</button>' + (u.token || u.requests ? '<button class="chip" data-k="' + esc(u.kakao_id) + '" data-a="revoke" data-n="' + esc(u.nickname) + '">토큰·요청 링크 끊기</button>' : "") +
          (u.transfers ? '<button class="chip red" data-k="' + esc(u.kakao_id) + '" data-a="purge" data-n="' + esc(u.nickname) + '" data-c="' + u.transfers + '">전송 모두 삭제</button>' : "") + "</div></li>";
      },
      click: function (e, reload) {
        var b = e.target.closest("[data-a]"); if (!b) return;
        var kid = b.getAttribute("data-k"), a = b.getAttribute("data-a"), body = {};
        var go = function () { api("PATCH", "/api/admin/users/" + kid, body).then(function () { toast("바꿨어요"); reload(); }).catch(function (er) { toast(er.message); }); };
        if (a === "revoke") {
          body.revoke_access = true;
          confirmSheet(b.getAttribute("data-n") + "님의 토큰·요청 링크 끊기", "터미널 토큰을 못 쓰게 하고 열려 있는 파일 요청 링크를 모두 마감해요. 이미 받은 파일은 그대로예요.", "끊기").then(function (ok) { if (ok) go(); });
          return;
        }
        if (a === "picks") { grantPicks(kid, b.getAttribute("data-n"), +b.getAttribute("data-p"), reload); return; }
        if (a === "purge") {
          body.purge = true;
          confirmSheet(b.getAttribute("data-n") + "님의 전송 모두 삭제", "보관 중인 전송 " + b.getAttribute("data-c") + "건과 파일을 지워요. 되돌릴 수 없어요.", "모두 삭제").then(function (ok) { if (ok) go(); });
        } else {
          body[a] = b.getAttribute("data-v") === "1";
          if (a === "blocked" && body.blocked) confirmSheet("이 사용자 차단", "차단하면 로그인과 업로드를 할 수 없어요. 이미 보낸 전송은 남아 있어요.", "차단하기").then(function (ok) { if (ok) go(); });
          else go();
        }
      }
    });
  }

  // 픽 지급·회수 (결제 확인 후 수동 지급, 보상 등) — 모든 변경은 픽 기록·감사 로그에 남음
  function grantPicks(kid, name, bal, reload) {
    openSheet("<h3>" + esc(name) + '님 픽</h3><p class="sub">지금 ' + num(bal) + '픽. 줄 때는 양수, 회수할 때는 음수로 넣으세요.</p><div class="form">' +
      '<div class="field"><label for="gpN">픽</label><input class="inp" id="gpN" type="number" inputmode="numeric" step="1" value="10"></div>' +
      '<div class="field"><label for="gpR">사유</label><input class="inp" id="gpR" maxlength="100" value="입금 확인"><p class="help">사용자의 픽 기록에 보여요</p></div></div>' +
      '<div class="row"><button class="btn ghost" id="gpNo">취소</button><button class="btn primary" id="gpGo">반영</button></div>');
    $("gpNo").onclick = closeSheet;
    $("gpGo").onclick = function () {
      var n = parseInt($("gpN").value, 10);
      if (!n) { toast("픽 수를 넣으세요"); return; }
      api("PATCH", "/api/admin/users/" + kid, { picks: n, reason: $("gpR").value.trim() }).then(function () {
        closeSheet(); toast(n > 0 ? n + "픽 지급했어요" : -n + "픽 회수했어요"); reload();
      }).catch(function (e) { toast(e.message); });
    };
  }

  function viewPicks() {
    loading();
    Promise.all([api("GET", "/api/admin/picks"), loadSettings()]).then(function (r) {
      var d = r[0], items = r[1].filter(function (it) { return it.group === "픽"; });
      var spent = d.items.filter(function (x) { return x.delta < 0; }).reduce(function (a, x) { return a - x.delta; }, 0);
      var given = d.items.filter(function (x) { return x.delta > 0; }).reduce(function (a, x) { return a + x.delta; }, 0);
      area.innerHTML = '<div class="grid3" style="margin-bottom:14px">' +
        kpi("사용자가 가진 픽", num(d.outstanding) + "픽", "아직 쓰지 않은 잔액 합계") +
        kpi("최근 기록의 사용", num(spent) + "픽", "보관 연장 " + num(Math.round(spent / (d.cost || 1))) + "건") +
        kpi("최근 기록의 지급", num(given) + "픽", "충전·가입 축하·관리자 지급") + "</div>" +
        '<div class="card glass" style="margin-bottom:14px"><h2>픽 기록</h2><p class="sub">최근 300건. 지급은 사용자 메뉴의 \'픽 지급\'에서 해요.</p>' +
        (d.items.length ? '<ul class="rows">' + d.items.map(function (x) {
          return '<li><div class="m"><div class="t">' + esc(x.nickname) + ' <span class="badge ' + (x.delta > 0 ? "green" : "") + '">' + (x.delta > 0 ? "+" : "") + num(x.delta) + "픽</span></div>" +
            '<div class="s">' + esc(x.reason || "") + " · 잔액 " + num(x.balance) + "픽 · " + dt(x.at) + "</div></div></li>";
        }).join("") + "</ul>" : '<p class="empty">아직 픽 기록이 없어요.</p>') + "</div>" +
        '<div class="card glass"><h2>가격과 결제</h2><p class="sub">결제 주소가 비어 있으면 충전 화면에 \'준비 중\'과 문의처가 보여요. 결제를 확인하면 사용자 메뉴에서 픽을 지급하세요.</p><div id="pkSet"></div></div>';
      settingsForm($("pkSet"), items);
      stamp();
    }).catch(failed);
  }

  // ---------------------------------------------------------- 설정 폼 (설정·광고·공지에서 함께 씀)
  var SETS = null;
  var SETMETA = {};
  function loadSettings() { return api("GET", "/api/admin/settings").then(function (r) { SETS = r.items; SETMETA = r; return r.items; }); }
  function field(it) {
    var id = "set_" + it.key, v = it.value, ctl;
    if (it.type === "secret") ctl = '<input class="inp" id="' + id + '" type="password" autocomplete="off" spellcheck="false" placeholder="' +
      (it.set ? "설정됨 (" + esc(it.hint || "••••") + ") — 바꿀 때만 입력" : "아직 없음 — 입력하세요") + '">';
    else if (it.type === "bool") ctl = '<button type="button" class="switch" role="switch" id="' + id + '" aria-checked="' + (!!v) + '" aria-label="' + esc(it.label) + '"><i></i></button>';
    else if (it.type === "list") ctl = '<textarea class="inp" id="' + id + '" rows="2" placeholder="쉼표나 줄바꿈으로 구분">' + esc((v || []).join("\n")) + "</textarea>";
    else if (it.type.indexOf("choice:") === 0) ctl = '<select class="inp" id="' + id + '">' + it.type.slice(7).split(",").map(function (o) {
      return '<option value="' + o + '"' + (o === v ? " selected" : "") + ">" + ({ info: "안내", warn: "주의" }[o] || o) + "</option>";
    }).join("") + "</select>";
    else ctl = '<input class="inp" id="' + id + '" ' + (it.type === "int" || it.type === "float" ? 'type="number" step="' + (it.type === "int" ? "1" : "any") + '" min="0" inputmode="decimal"' : 'type="text"') +
      ' value="' + esc(v) + '">';
    return '<div class="field"><label for="' + id + '">' + esc(it.label) + '</label><div class="inp-row">' + ctl +
      (it.custom ? '<button type="button" class="lnk" data-reset="' + it.key + '">기본값으로</button>' : "") + '</div><p class="help">' + esc(it.help) + "</p></div>";
  }
  function readField(it) {
    var el = $("set_" + it.key); if (!el) return undefined;
    if (it.type === "secret") return el.value.trim() ? el.value.trim() : undefined;
    if (it.type === "bool") return el.getAttribute("aria-checked") === "true";
    if (it.type === "list") return el.value.split(/[\n,]/).map(function (x) { return x.trim(); }).filter(Boolean);
    return el.value;
  }
  function same(a, b) { return JSON.stringify(a) === JSON.stringify(b); }
  // 폼 묶음을 그리고 저장 막대를 붙인다
  function settingsForm(container, items, after) {
    container.innerHTML = '<div class="form">' + items.map(field).join("") + "</div>";
    var bar = document.createElement("div");
    bar.className = "save-bar glass"; bar.innerHTML = '<span class="dirty">바뀐 항목 없음</span><button class="btn primary save-set">저장</button>';
    container.appendChild(bar);
    function dirty() {
      var n = items.filter(function (it) { var v = readField(it); return v !== undefined && !same(normalize(it, v), it.value); }).length;
      bar.querySelector(".dirty").textContent = n ? "바뀐 항목 " + n + "개" : "바뀐 항목 없음";
      if (after) after();
      return n;
    }
    container.addEventListener("input", dirty);
    container.addEventListener("change", dirty);
    container.addEventListener("click", function (e) {
      var sw = e.target.closest(".switch");
      if (sw) { sw.setAttribute("aria-checked", sw.getAttribute("aria-checked") !== "true"); dirty(); }
      var rs = e.target.closest("[data-reset]");
      if (rs) api("PUT", "/api/admin/settings", { reset: [rs.getAttribute("data-reset")] }).then(function () { toast("기본값으로 돌렸어요"); route(true); }).catch(function (er) { toast(er.message); });
    });
    bar.querySelector(".save-set").onclick = function () {   // 한 화면에 폼이 여러 개여도 자기 폼만 저장
      var values = {};
      items.forEach(function (it) { var v = readField(it); if (v !== undefined && !same(normalize(it, v), it.value)) values[it.key] = v; });
      if (!Object.keys(values).length) { toast("바뀐 항목이 없어요"); return; }
      api("PUT", "/api/admin/settings", { values: values }).then(function () { toast("저장했어요. 바로 적용돼요."); route(true); }).catch(function (er) { toast(er.message); });
    };
    dirty();
  }
  function normalize(it, v) { return it.type === "int" ? parseInt(v, 10) : it.type === "float" ? parseFloat(v) : v; }

  function viewSettings() {
    loading();
    loadSettings().then(function (items) {
      var groups = {}, order = [];
      items.forEach(function (it) { if (["광고", "공지", "픽", "카카오", "연동", "구글", "봇 방지"].indexOf(it.group) >= 0) return; if (!groups[it.group]) { groups[it.group] = []; order.push(it.group); } groups[it.group].push(it); });
      area.innerHTML = '<div id="setWrap"></div>';
      var wrap = $("setWrap"), flat = [];
      var html = order.map(function (g) { flat = flat.concat(groups[g]); return '<div class="card glass" style="margin-bottom:14px"><h2>' + esc(g) + '</h2><div class="form">' + groups[g].map(field).join("") + "</div></div>"; }).join("");
      settingsForm(wrap, flat);
      // settingsForm 이 만든 한 묶음 대신 그룹별 카드로 다시 배치 (저장 막대는 그대로 사용)
      var bar = wrap.querySelector(".save-bar");
      wrap.querySelector(".form").outerHTML = html;
      wrap.appendChild(bar);
      stamp();
    }).catch(failed);
  }

  // ---------------------------------------------------------- 연동 (카카오·ClamAV·지표)
  function gDiag(g) {
    if (!g) return "";
    return '<div class="kk-err" style="margin:12px 0;padding:12px 14px;border-radius:14px;border:1px solid"><b>최근 구글 로그인 실패</b> · ' + esc(dt(g.at)) + " · " + esc(g.stage) +
      (g.code ? " · <b>" + esc(g.code) + "</b>" : "") + (g.code === "redirect_uri_mismatch" ? "<p>승인된 리디렉션 URI 가 위 주소와 한 글자라도 다르면 생겨요.</p>" : "") +
      (g.code === "invalid_client" ? "<p>클라이언트 ID 나 보안 비밀이 틀렸어요.</p>" : "") + (g.msg ? '<p class="sub">' + esc(g.msg) + "</p>" : "") + "</div>";
  }

  // ---------------------------------------------------------- 공용 저장소 (Cloudflare R2 · AWS S3)
  function storeCard() {
    var el = $("stCard"); if (!el) return;
    api("GET", "/api/admin/storage").then(function (st) {
      var c = st.conf || {}, p = c.provider || "r2", inp = function (id, label, val, ph, type) {
        return '<div class="field"><label for="' + id + '">' + label + '</label><input class="inp" id="' + id + '" ' + (type ? 'type="' + type + '" ' : "") +
          'autocomplete="off" spellcheck="false" value="' + esc(val || "") + '" placeholder="' + esc(ph || "") + '"></div>'; };
      var tile = $("stTile");
      if (tile) tile.innerHTML = "<span>Cloudflare R2 · S3 저장소</span><b>" + (st.active ? '<span class="status-ok">연결됨</span>' : '<span class="status-no">꺼짐</span>') +
        "</b><small>" + esc(st.active ? (c.provider === "r2" ? "R2 · " : "S3 · ") + c.bucket : "서버 디스크에 보관 중") + "</small>";
      el.innerHTML = '<div class="card-h"><h2>Cloudflare R2 · S3 저장소 (전체 사용자 공용)</h2>' + (st.active ? '<span class="status-ok">연결됨</span>' : '<span class="status-wait">서버 디스크</span>') + "</div>" +
        '<p class="sub">연결하면 모든 사용자의 새 전송을 이 버킷에 보관해요(자기 저장소를 연결한 사람은 자기 버킷). 파일은 서버로 다 올라온 뒤 버킷으로 옮기고 서버 사본은 지워요. ' +
        '받을 때는 버킷의 서명된 임시 주소로 바로 내려받아 VM 트래픽이 줄어요. Cloudflare R2 무료 구간: 한 달 10GB 저장, 쓰기 100만·읽기 1,000만 회, 내보내기 무료.</p>' +
        (st.active ? '<dl class="kv" style="margin:10px 0"><dt>버킷</dt><dd>' + esc((c.provider === "r2" ? "Cloudflare R2 · " : "AWS S3 · " + c.region + " · ") + c.bucket) + "</dd>" +
          "<dt>옮긴 파일</dt><dd>" + num(st.remote_files) + "개 · " + size(st.remote_bytes) + (st.waiting ? " (옮기기 대기 " + num(st.waiting) + "개)" : "") + "</dd>" +
          "<dt>자기 저장소 쓰는 사용자</dt><dd>" + num(st.user_stores) + "명</dd>" +
          (st.error ? '<dt>최근 오류</dt><dd class="status-no" style="display:inline">' + esc(st.error) + "</dd>" : "") + "</dl>" : "") +
        '<div class="seg" id="aStProv" style="margin:6px 0 10px;width:max-content"><button data-p="r2" class="' + (p === "r2" ? "on" : "") + '">Cloudflare R2</button><button data-p="aws" class="' + (p === "aws" ? "on" : "") + '">AWS S3</button></div>' +
        '<div class="form">' + inp("aStAcct", "Cloudflare 계정 ID", c.account_id, "32자리 (R2 개요 화면 오른쪽)") + inp("aStRegion", "AWS 리전", c.region && c.region !== "auto" ? c.region : "ap-northeast-2", "ap-northeast-2") +
        inp("aStBucket", "버킷 이름", c.bucket, "sendpic-files") + inp("aStAk", "액세스 키 ID", "", c.access_key_hint ? "설정됨 (" + c.access_key_hint + ") — 바꿀 때만" : "R2: API 토큰의 Access Key ID") +
        inp("aStSk", "비밀 액세스 키", "", c.secret_set ? "설정됨 — 바꿀 때만" : "", "password") + "</div>" +
        '<div class="kk-check"><button class="chip" id="aStTest">연결 테스트</button><button class="chip solid" id="aStSave">연결하고 저장</button>' +
        (st.active ? '<button class="chip" id="aStOff">끊고 서버 디스크로</button>' : "") + '<span id="aStRes"></span></div>';
      var prov = function () {
        var pp = document.querySelector("#aStProv .on").getAttribute("data-p");
        $("aStAcct").closest(".field").style.display = pp === "r2" ? "" : "none";
        $("aStRegion").closest(".field").style.display = pp === "aws" ? "" : "none";
      };
      prov();
      $("aStProv").onclick = function (e) { var b = e.target.closest("button"); if (!b) return; [].forEach.call(this.children, function (x) { x.classList.toggle("on", x === b); }); prov(); };
      var read = function () {
        var pp = document.querySelector("#aStProv .on").getAttribute("data-p");
        return { provider: pp, account_id: $("aStAcct").value.trim(), region: pp === "r2" ? "auto" : $("aStRegion").value.trim(), bucket: $("aStBucket").value.trim(),
          access_key: $("aStAk").value.trim(), secret_key: $("aStSk").value };
      };
      var out = function (ok, m) { $("aStRes").innerHTML = '<span class="' + (ok ? "status-ok" : "status-no") + '">' + (ok ? "정상" : "문제") + "</span> " + esc(m); };
      $("aStTest").onclick = function () {
        $("aStRes").textContent = "확인하는 중…";
        api("POST", "/api/admin/storage/test", read()).then(function (r) { out(r.ok, r.ok ? "올리기·읽기·지우기 모두 돼요 (" + r.ms + "ms)" : r.error); }).catch(function (e) { out(false, e.message); });
      };
      $("aStSave").onclick = function () {
        $("aStRes").textContent = "연결을 확인하고 저장하는 중…";
        api("PUT", "/api/admin/storage", read()).then(function () { toast("공용 저장소를 연결했어요. 새 전송부터 버킷에 보관해요."); storeCard(); }).catch(function (e) { out(false, e.message); });
      };
      if ($("aStOff")) $("aStOff").onclick = function () {
        if (!confirm("공용 저장소를 끊을까요? 새 전송은 서버 디스크에 보관하고, 이미 옮긴 파일은 버킷에서 계속 받아요.")) return;
        api("DELETE", "/api/admin/storage").then(function () { toast("공용 저장소를 끊었어요"); storeCard(); });
      };
    }).catch(function (e) {
      el.innerHTML = '<h2>Cloudflare R2 · S3 저장소</h2><p class="status-no">저장소 설정을 불러오지 못했어요: ' + esc(e.message) +
        "</p><p class=\"sub\">서버가 아직 새 버전이 아니면 시스템 &gt; 업데이트에서 '지금 업데이트'를 누르세요 (boto3 가 함께 설치돼요).</p>";
      var tile = $("stTile"); if (tile) tile.querySelector("b").innerHTML = '<span class="status-no">오류</span>';
    });
  }

  // 마지막 카카오 로그인 실패: 단계·코드·해결 방법
  function kakaoDiag(k) {
    if (!k) return "";
    var stage = { authorize: "카카오 로그인 화면", state: "돌아오는 단계(쿠키)", token: "토큰 받기", profile: "프로필 읽기", network: "서버 → 카카오 접속" }[k.stage] || k.stage;
    return '<div class="card glass kk-err" style="margin-bottom:14px"><h2>최근 카카오 로그인 실패</h2><p class="sub">' + esc(dt(k.at)) + " · " + esc(stage) +
      (k.code ? ' · <b>' + esc(k.code) + "</b>" : "") + "</p>" + (k.advice ? "<p>" + esc(k.advice) + "</p>" : "") +
      (k.msg ? '<p class="sub">카카오 메시지: ' + esc(k.msg) + "</p>" : "") +
      '<p class="sub">당시 Redirect URI: <code>' + esc(k.redirect_uri || "") + "</code></p></div>";
  }
  function viewConnect() {
    loading();
    Promise.all([loadSettings(), api("GET", "/api/admin/system")]).then(function (r) {
      var items = r[0], sys = r[1], by = {};
      items.forEach(function (it) { by[it.key] = it; });
      var host = SETMETA.site, st = function (on, yes, no) { return on ? '<span class="status-ok">' + yes + "</span>" : '<span class="status-no">' + no + "</span>"; };
      var cp = function (label, val) { return '<div class="copyrow"><span>' + esc(label) + "</span><code>" + esc(val) + '</code><button class="chip" data-copy="' + esc(val) + '">복사</button></div>'; };
      area.innerHTML =
        '<div class="kpis" style="margin-bottom:14px;grid-template-columns:repeat(auto-fit,minmax(170px,1fr))">' +
        '<div class="kpi glass"><span>봇 감지</span><b>' + st(by.bot_mode.value !== "off", by.turnstile_site_key.value && by.turnstile_secret.set ? "사람 확인" : "기본 차단", "꺼짐") +
        "</b><small>" + ({ adaptive: "의심될 때만", always: "매번 확인", off: "끔" }[by.bot_mode.value] || "") + "</small></div>" +
        '<a class="kpi glass" href="#stCard" id="stTile" style="text-decoration:none;color:inherit"><span>Cloudflare R2 · S3 저장소</span><b><span class="status-wait">확인 중</span></b><small>아래에서 연결</small></a>' +
        '<div class="kpi glass"><span>구글 로그인</span><b>' + st(!!(by.google_client_id.value && by.google_client_secret.set), "켜짐", "꺼짐") + "</b><small>OAuth 클라이언트</small></div>" +
        '<div class="kpi glass"><span>카카오 로그인 (업로드)</span><b>' + st(by.kakao_rest_key.set, "켜짐", "꺼짐") + "</b><small>" + (by.kakao_rest_key.set ? "REST API 키 설정됨" : "REST API 키를 넣으면 켜져요") + "</small></div>" +
        '<div class="kpi glass"><span>카카오톡 공유 버튼</span><b>' + st(!!by.kakao_js_key.value, "켜짐", "꺼짐") + "</b><small>JavaScript 키</small></div>" +
        '<div class="kpi glass"><span>바이러스 검사</span><b>' + st(!!by.clamd.value, "켜짐", "꺼짐") + "</b><small>" + esc(by.clamd.value || "clamd 주소 없음") + "</small></div></div>" +
        kakaoDiag(SETMETA.kakao_last) +
        '<div class="card glass" style="margin-bottom:14px" id="stCard"></div>' +
        '<div class="card glass" style="margin-bottom:14px"><div class="card-h"><h2>봇 감지 (Cloudflare Turnstile)</h2>' +
        st(!!(by.turnstile_site_key.value && by.turnstile_secret.set) && by.bot_mode.value !== "off", "사람 확인 켜짐", by.bot_mode.value === "off" ? "꺼짐" : "키 없음") + "</div>" +
        '<p class="sub">평소에는 아무것도 묻지 않고, 자동화 도구(curl·헤드리스 브라우저 등)로 보이거나 같은 곳에서 번호를 3번 넘게 틀렸거나 번호 대입이 몰릴 때만 ' +
        "번호 받기·전송 비밀번호·신고·관리자 로그인 앞에서 '사람 확인' 창을 띄워요. 통과하면 30분 동안 다시 묻지 않아요. " +
        "Cloudflare 대시보드 &gt; Turnstile &gt; 사이트 추가에서 도메인 <code>" + esc((host || "").replace(/^https?:\/\//, "")) + "</code>, 위젯 모드 '관리형'으로 만들고 사이트 키·비밀 키를 넣으세요 (무료). " +
        "키가 없을 때는 자동화 도구로 보이는 요청만 거절해요.</p><div id=\"botSet\"></div></div>" +
        '<div class="card glass" style="margin-bottom:14px"><h2>카카오 디벨로퍼스에 넣을 값</h2><p class="sub">developers.kakao.com &gt; 내 애플리케이션 &gt; (앱)에서 아래 값을 그대로 등록하세요. ' +
        'Redirect URI 는 한 글자라도 다르면 KOE006 오류가 나요 (http/https, 끝의 / 까지 같아야 해요).</p>' +
        cp("플랫폼 > Web 사이트 도메인", host) + cp("카카오 로그인 > Redirect URI", SETMETA.redirect_uri) +
        '<div class="copyrow"><span>카카오 로그인</span><code>활성화 ON, 동의항목: 닉네임(필수)·프로필 사진(선택)</code></div>' +
        '<div class="kk-check"><button class="chip solid" id="kkCheck">카카오 연결 점검</button><a class="chip" href="/auth/kakao/login" target="_blank" rel="noopener">새 창에서 직접 로그인해 보기</a><span id="kkRes"></span></div></div>' +
        '<div class="card glass" style="margin-bottom:14px"><h2>구글 로그인</h2><p class="sub">Google Cloud 콘솔 &gt; API 및 서비스 &gt; 사용자 인증 정보 &gt; OAuth 클라이언트 ID(웹 애플리케이션)를 만들고, ' +
        '승인된 리디렉션 URI 에 아래 주소를 넣으세요. 동의 화면 범위는 openid·profile 만 써요. 구글로 로그인한 사람의 회원번호는 <code>google:숫자</code> 로 보여요.</p>' +
        cp("승인된 리디렉션 URI", SETMETA.google_redirect_uri) + gDiag(SETMETA.google_last) + '<div id="ggSet"></div></div>' +
        '<div class="card glass" style="margin-bottom:14px"><h2>카카오 키</h2><p class="sub">앱 키는 내 애플리케이션 &gt; 앱 설정 &gt; 앱 키에 있어요. 저장하면 바로 적용되고, 키 원문은 다시 보여 주지 않아요.</p><div id="kkSet"></div></div>' +
        '<div class="card glass"><h2>바이러스 검사·지표</h2><p class="sub">설치 스크립트에서 ClamAV 를 켰다면 /run/clamav/clamd.ctl 이 들어가 있어요. 바이러스 검사 실패 처리는 설정 &gt; 보안에서 바꿔요.</p><div id="etcSet"></div></div>';
      settingsForm($("kkSet"), items.filter(function (it) { return it.group === "카카오"; }));
      $("kkCheck").onclick = function () {
        var b = this; b.disabled = true; $("kkRes").innerHTML = '<span class="sub">카카오에 물어보는 중…</span>';
        api("POST", "/api/admin/kakao/check").then(function (r) {
          $("kkRes").innerHTML = '<span class="' + (r.ok ? "status-ok" : "status-no") + '">' + (r.ok ? "정상" : "문제") + (r.code ? " · " + esc(r.code) : "") + "</span> " +
            esc(r.advice || "") + (r.msg && !r.ok ? '<br><small class="sub">' + esc(r.msg) + "</small>" : "");
        }).catch(function (e) { $("kkRes").textContent = e.message; }).then(function () { b.disabled = false; });
      };
      settingsForm($("etcSet"), items.filter(function (it) { return it.group === "연동"; }));
      settingsForm($("ggSet"), items.filter(function (it) { return it.group === "구글"; }));
      settingsForm($("botSet"), items.filter(function (it) { return it.group === "봇 방지"; }));
      storeCard();
      area.onclick = function (e) {
        var b = e.target.closest("[data-copy]"); if (!b) return;
        var v = b.getAttribute("data-copy");
        (navigator.clipboard ? navigator.clipboard.writeText(v) : Promise.reject()).then(function () { toast("복사했어요"); }, function () { window.prompt("복사하세요", v); });
      };
      stamp();
    }).catch(failed);
  }

  // ---------------------------------------------------------- 공지
  function viewNotice() {
    loading();
    loadSettings().then(function (items) {
      var its = items.filter(function (it) { return it.group === "공지" || it.key === "contact"; });
      area.innerHTML = '<div class="grid2"><div class="card glass" id="ntForm"></div><div class="card glass"><h2>미리 보기</h2><p class="sub">사용자 화면 위쪽에 이렇게 보여요. 사용자가 닫으면 문구가 바뀔 때까지 다시 보이지 않아요.</p>' +
        '<div class="notice notice-prev" id="ntPrev"><a id="ntPrevT"></a><button type="button" tabindex="-1">닫기</button></div></div></div>';
      var prev = function () {
        var t = $("set_notice_text").value.trim(), lv = $("set_notice_level").value;
        $("ntPrev").className = "notice notice-prev" + (lv === "warn" ? " warn" : "") + (t ? "" : " hide");
        $("ntPrevT").textContent = t;
      };
      settingsForm($("ntForm"), its, prev);
      stamp();
    }).catch(failed);
  }

  // ---------------------------------------------------------- 광고
  var PLACE = { all: "모든 자리", home: "홈", recv: "받기 화면", send: "업로드 대기" };
  function viewAds() {
    loading();
    Promise.all([api("GET", "/api/admin/ads"), loadSettings()]).then(function (r) {
      var d = r[0], items = r[1].filter(function (it) { return it.group === "광고"; });
      var list = d.items.length ? d.items.map(adRow).join("") : '<p class="empty">아직 직접 광고가 없어요. 새 광고를 등록하면 애드센스보다 먼저 보여요.</p>';
      var sl = d.slots || {};
      var slotCards = ["home", "recv", "send"].map(function (k) {
        var v = sl[k] || { imp: 0, clk: 0 };
        return '<div class="kpi glass"><span>' + PLACE[k] + " 자리 · 최근 7일</span><b>노출 " + num(v.imp) + "회</b><small>클릭 " + num(v.clk) + "회 · 클릭률 " + pct(v.clk, v.imp) + "</small></div>";
      }).join("");
      area.innerHTML = '<div class="grid3" style="margin-bottom:14px">' + slotCards + "</div>" +
        '<div class="card glass" style="margin-bottom:14px"><div class="card-h"><div><h2>직접 광고</h2><p class="sub" style="margin:0">가중치가 클수록 자주 보여요. 누르면 광고주 주소로 바로 이동해요. ' +
        '노출은 화면에 절반 이상 1초 넘게 보였을 때만, 클릭은 노출 1번에 1번만 셉니다.</p></div>' +
        '<div style="display:flex;flex-wrap:wrap"><a class="chip" href="/api/admin/export/ads.csv" download style="margin:4px 8px 4px 0">CSV</a><button class="chip solid" id="adNew" style="margin:4px 0">새 광고</button></div></div><div id="adList">' + list + "</div></div>" +
        '<div class="card glass"><h2>애드센스와 광고 표시</h2><p class="sub">게시자 ID를 넣으면 /ads.txt 가 자동으로 만들어져요. 광고 단위는 애드센스에서 디스플레이 광고 단위를 만든 뒤 숫자를 넣으세요.</p><div id="adSet"></div></div>';
      settingsForm($("adSet"), items);
      $("adNew").onclick = function () { adForm(null); };
      $("adList").onclick = function (e) {
        var b = e.target.closest("[data-ad]"); if (!b) return;
        var ad = d.items.filter(function (x) { return x.id === +b.getAttribute("data-ad"); })[0], act = b.getAttribute("data-do");
        if (act === "edit") adForm(ad);
        else if (act === "toggle") api("PUT", "/api/admin/ads/" + ad.id, adBody(ad, { active: !ad.active })).then(function () { toast(ad.active ? "광고를 껐어요" : "광고를 켰어요"); route(true); }).catch(function (er) { toast(er.message); });
        else if (act === "del") confirmSheet("광고 '" + ad.title + "' 삭제", "광고와 이미지, 누적 노출·클릭 수가 지워져요. 되돌릴 수 없어요.", "삭제하기").then(function (ok) {
          if (ok) api("DELETE", "/api/admin/ads/" + ad.id).then(function () { toast("삭제했어요"); route(true); }).catch(function (er) { toast(er.message); });
        });
      };
      stamp();
    }).catch(failed);
  }
  function adBody(ad, over) {
    var b = { title: ad.title, link: ad.link, placement: ad.placement, weight: ad.weight, starts: ad.starts, ends: ad.ends, active: !!ad.active };
    for (var k in over) b[k] = over[k];
    return b;
  }
  function adRow(a) {
    var now = Date.now() / 1000, state = !a.active ? ["꺼짐", ""] : !a.img ? ["이미지 필요", "red"] : a.ends && a.ends < now ? ["기간 끝남", ""] :
      a.starts && a.starts > now ? ["시작 전", "blue"] : ["게재 중", "green"];
    return '<div class="ad-row">' + (a.img ? '<img class="ad-thumb" src="/ad-img/' + a.id + "?v=" + esc(a.img) + '" alt="">' : '<div class="ad-thumb">이미지 없음</div>') +
      '<div style="min-width:0"><div class="t" style="font-weight:680">' + esc(a.title) + '<span class="badge ' + state[1] + '">' + state[0] + '</span><span class="badge">' + PLACE[a.placement] +
      '</span><span class="badge">가중치 ' + a.weight + '</span></div><div class="s" style="font-size:13px;color:var(--ink-3);overflow:hidden;text-overflow:ellipsis;white-space:nowrap">' + esc(a.link) + "</div>" +
      '<div class="ad-stats"><span>누적 노출 <b>' + num(a.impressions) + "</b></span><span>클릭 <b>" + num(a.clicks) + "</b></span><span>클릭률 <b>" + pct(a.clicks, a.impressions) +
      "</b></span><span>7일 " + num(a.week.imp) + " / " + num(a.week.clk) + "</span>" + (a.starts || a.ends ? "<span>" + (a.starts ? dt(a.starts).slice(0, 10) : "") + " ~ " + (a.ends ? dt(a.ends).slice(0, 10) : "") + "</span>" : "") +
      '</div></div><div class="acts" style="display:flex;flex-wrap:wrap"><button class="chip" data-ad="' + a.id + '" data-do="edit">수정</button><button class="chip" data-ad="' + a.id + '" data-do="toggle">' +
      (a.active ? "끄기" : "켜기") + '</button><button class="chip red" data-ad="' + a.id + '" data-do="del">삭제</button></div></div>';
  }
  function dateIn(t) { if (!t) return ""; var d = new Date(t * 1000), p = function (x) { return (x < 10 ? "0" : "") + x; }; return d.getFullYear() + "-" + p(d.getMonth() + 1) + "-" + p(d.getDate()); }
  function dateOut(s, end) { if (!s) return null; var d = new Date(s + (end ? "T23:59:59" : "T00:00:00")); return isNaN(d) ? null : Math.floor(d / 1000); }
  function adForm(ad) {
    var a = ad || { title: "", link: "https://", placement: "all", weight: 1, active: 1 };
    openSheet("<h3>" + (ad ? "광고 수정" : "새 광고") + '</h3><p class="sub">권장 이미지 1200×500 (가로형), 2MB 이하 JPG·PNG·WebP·GIF</p><div class="form">' +
      '<div class="field"><label for="afT">광고 이름</label><input class="inp" id="afT" maxlength="80" value="' + esc(a.title) + '"><p class="help">사용자에게 이미지 아래 한 줄로 보여요.</p></div>' +
      '<div class="field"><label for="afL">이동할 주소</label><input class="inp" id="afL" type="url" inputmode="url" value="' + esc(a.link) + '"></div>' +
      '<div class="field"><label for="afP">광고 자리</label><select class="inp" id="afP">' + Object.keys(PLACE).map(function (k) { return '<option value="' + k + '"' + (k === a.placement ? " selected" : "") + ">" + PLACE[k] + "</option>"; }).join("") + "</select></div>" +
      '<div class="field"><label for="afW">가중치 (1~100)</label><input class="inp" id="afW" type="number" min="1" max="100" value="' + a.weight + '"></div>' +
      '<div class="field"><label for="afS">게재 기간</label><div class="inp-row"><input class="inp" id="afS" type="date" value="' + dateIn(a.starts) + '"><span style="margin:0 8px">~</span><input class="inp" id="afE" type="date" value="' + dateIn(a.ends) + '"></div><p class="help">비우면 기간 제한 없음</p></div>' +
      '<div class="field"><label for="afI">이미지</label><input class="inp" id="afI" type="file" accept="image/jpeg,image/png,image/webp,image/gif" style="padding-top:9px"><p class="help">' + (a.img ? "새로 고르면 바뀌어요" : "이미지가 있어야 게재돼요") + "</p></div>" +
      '</div><div class="row"><button class="btn ghost" id="afNo">취소</button><button class="btn primary" id="afGo">' + (ad ? "저장" : "등록") + "</button></div>");
    $("afNo").onclick = closeSheet;
    $("afGo").onclick = function () {
      var btn = this, file = $("afI").files[0];
      if (file && file.size > 2 * 1024 * 1024) { toast("이미지는 2MB 이하로 올려 주세요"); return; }
      var body = { title: $("afT").value.trim(), link: $("afL").value.trim(), placement: $("afP").value, weight: +$("afW").value || 1,
        starts: dateOut($("afS").value), ends: dateOut($("afE").value, true), active: ad ? !!ad.active : true };
      btn.disabled = true;
      (ad ? api("PUT", "/api/admin/ads/" + ad.id, body).then(function () { return ad.id; }) : api("POST", "/api/admin/ads", body).then(function (r) { return r.id; }))
        .then(function (id) { return file ? api("PUT", "/api/admin/ads/" + id + "/image", undefined, file) : null; })
        .then(function () { closeSheet(); toast(ad ? "저장했어요" : "광고를 등록했어요"); route(true); })
        .catch(function (er) { btn.disabled = false; toast(er.message); });
    };
  }

  // ---------------------------------------------------------- 브라우저 오류
  function viewErrors() {
    listView({
      placeholder: "오류 내용·파일·브라우저로 찾기", empty: "수집된 오류가 없어요.",
      text: function (e) { return [e.msg, e.src, e.ua, e.page].join(" "); },
      load: function () { return api("GET", "/api/admin/errors").then(function (r) { return r.items; }); },
      row: function (e) {
        return '<li><div class="m"><div class="t" style="white-space:normal">' + esc(e.msg) + ' <span class="badge red">' + num(e.n) + "번</span></div>" +
          '<div class="s" style="white-space:normal">' + esc(e.src || "-") + " · " + esc(e.page || "") + " · " + dt(e.last_at) + (e.n > 1 ? " (처음 " + dt(e.first_at).slice(11) + ")" : "") + "</div>" +
          '<div class="s" style="white-space:normal">' + esc(e.ua) + "</div></div></li>";
      },
      click: function () { }
    });
  }

  // ---------------------------------------------------------- 감사 로그
  function viewAudit() {
    listView({
      placeholder: "작업·대상·관리자로 찾기", empty: "기록이 없어요.",
      text: function (a) { return [a.actor, a.action, a.target, a.detail].join(" "); },
      load: function () { return api("GET", "/api/admin/audit").then(function (r) { return r.items; }); },
      row: function (a) {
        return '<li><div class="m"><div class="t">' + esc(a.action) + (a.target ? ' <span class="badge">' + esc(a.target) + "</span>" : "") + '</div><div class="s" style="white-space:normal">' +
          dt(a.at) + " · " + esc((a.actor || "").replace(/^kakao:/, "")) + (a.detail ? " · " + esc(a.detail) : "") + "</div></div></li>";
      },
      click: function () { }
    });
  }

  // ---------------------------------------------------------- 시스템
  // ---------------------------------------------------------- 업데이트 (GitHub)
  var updPoll = null;
  function updCard(u) {
    var st = u.status, ins = u.installed || {};
    var RES = { up_to_date: ["최신", "status-ok"], updated: ["업데이트함", "status-ok"], updating: ["업데이트 중", "status-wait"],
      failed: ["확인 실패", "status-no"], rolled_back: ["되돌림", "status-no"], available: ["승인 대기", "status-wait"], blocked: ["서명 불일치", "status-no"] };
    var r = st ? (RES[st.result] || [st.result, ""]) : null;
    var newer = st && st.latest && st.current && st.latest !== st.current;
    return '<div class="card glass upd" style="margin-bottom:14px"><div class="card-h"><h2>업데이트</h2>' +
      (r ? '<span class="' + r[1] + '">' + esc(r[0]) + "</span>" : "") + "</div>" +
      '<p class="sub">GitHub lcscom/sendpic 의 main 을 ' + (!u.auto ? "자동으로 확인하지 않아요 (꺼짐)." : u.approval ? "3분마다 확인만 하고, 설치는 아래 '지금 업데이트'를 눌러야 해요 (승인 모드)." : "3분마다 확인해서 새 버전이 있으면 자동으로 설치해요.") +
      " 새 버전이 실행되지 않으면 이전 버전으로 되돌려요. " + (u.signed ? "커밋 서명이 /etc/sendpic/allowed_signers 의 키와 맞을 때만 설치해요." :
        "커밋 서명 확인은 꺼져 있어요 — 서버에 <code>/etc/sendpic/allowed_signers</code> 를 두면 서명된 커밋만 설치해요.") + "</p>" +
      '<dl class="kv" style="margin-top:10px"><dt>실행 중인 버전</dt><dd><code>' + esc(ins.short || "-") + "</code> " + esc(ins.subject || "") +
      (ins.at ? ' <span class="sub">(' + dt(ins.at) + ")</span>" : "") + "</dd>" +
      (st ? "<dt>GitHub 최신</dt><dd><code>" + esc(st.latest || "-") + "</code> " + esc(st.latest_subject || "") + (newer ? ' <span class="status-wait">새 버전 있음</span>' : "") + "</dd>" +
        "<dt>마지막 확인</dt><dd>" + dt(st.checked_at) + " (" + ago(st.checked_at) + ") · " + esc({ auto: "자동", button: "관리자 버튼", manual: "서버 명령" }[st.mode] || st.mode) + "</dd>" +
        "<dt>결과</dt><dd>" + esc(st.message || "") + (st.last_update_at ? ' <span class="sub">· 마지막 업데이트 ' + dt(st.last_update_at) + "</span>" : "") + "</dd>"
        : "<dt>업데이트 도구</dt><dd>아직 실행 기록이 없어요. 서버에서 <code>sudo sendpic-update</code> 를 한 번 실행하면 3분 자동 확인과 이 버튼이 켜져요.</dd>") +
      "</dl>" +
      '<div class="kk-check"><button class="chip solid" id="updNow"' + (u.pending ? " disabled" : "") + ">" + (u.pending ? "업데이트 요청됨…" : "지금 업데이트") + "</button>" +
      '<button class="chip" id="updAuto">' + (u.auto ? "자동 업데이트 끄기" : "자동 업데이트 켜기") + "</button>" +
      (u.auto ? '<button class="chip" id="updAppr">' + (u.approval ? "승인 없이 자동 설치" : "설치 전 승인 받기") + "</button>" : "") + '<span id="updRes"></span></div></div>';
  }
  function updBind(u) {
    $("updNow").onclick = function () {
      if (!confirm("GitHub 최신 버전으로 지금 업데이트할까요? 새 버전이 있으면 서비스가 몇 초 동안 다시 시작돼요.")) return;
      this.disabled = true; this.textContent = "업데이트 요청됨…";
      api("POST", "/api/admin/update").then(function () { toast("업데이트를 요청했어요. 보통 1분 안에 끝나요."); updWatch(u); }).catch(function (e) { toast(e.message); });
    };
    $("updAuto").onclick = function () {
      api("PUT", "/api/admin/settings", { values: { auto_update: !u.auto } }).then(function () { toast(u.auto ? "자동 업데이트를 껐어요" : "자동 업데이트를 켰어요"); route(true); })
        .catch(function (e) { toast(e.message); });
    };
    if ($("updAppr")) $("updAppr").onclick = function () {
      api("PUT", "/api/admin/settings", { values: { update_approval: !u.approval } }).then(function () {
        toast(u.approval ? "새 버전을 자동으로 설치해요" : "이제 새 버전은 승인한 뒤에 설치해요"); route(true); }).catch(function (e) { toast(e.message); });
    };
    if (u.pending || (u.status && u.status.result === "updating")) updWatch(u);
  }
  // 요청 후 3초마다 상태 확인. 서비스가 다시 시작되는 동안 요청이 실패해도 계속 기다림 (최대 3분)
  function updWatch(u0) {
    clearInterval(updPoll);
    var t0 = Date.now(), before = (u0.installed || {}).sha, checked0 = u0.status && u0.status.checked_at;
    updPoll = setInterval(function () {
      if (Date.now() - t0 > 180000) { clearInterval(updPoll); var el = $("updRes"); if (el) el.textContent = "아직 끝나지 않았어요. 서버의 update.log 를 확인하세요."; return; }
      api("GET", "/api/admin/update").then(function (u) {
        var el = $("updRes"); if (el) el.innerHTML = '<span class="sub">' + (u.pending ? "서버가 요청을 받기를 기다리는 중…" : "진행 중…") + "</span>";
        var done = !u.pending && u.status && u.status.result !== "updating" && u.status.checked_at !== checked0;
        if (done) {
          clearInterval(updPoll);
          if ((u.installed || {}).sha !== before) { toast("새 버전으로 업데이트했어요. 화면을 새로 불러요."); setTimeout(function () { location.reload(); }, 1200); }
          else { toast(u.status.message || "확인했어요"); route(true); }
        }
      }).catch(function () { var el = $("updRes"); if (el) el.innerHTML = '<span class="sub">서비스 다시 시작 중…</span>'; });
    }, 3000);
  }

  // 관리자 2단계 인증 (인증 앱 OTP)
  function totpCard() {
    var el = $("totpCard"); if (!el) return;
    api("GET", "/api/admin/totp").then(function (st) {
      el.innerHTML = '<div class="card-h"><h2>2단계 인증</h2>' + (st.on ? '<span class="status-ok">켜짐</span>' : '<span class="status-wait">꺼짐</span>') + "</div>" +
        '<p class="sub">비밀번호 로그인 때 Google Authenticator·Microsoft Authenticator 같은 인증 앱의 6자리 코드도 받아요. 비밀번호가 새어도 앱이 없으면 들어올 수 없어요. ' +
        "(카카오·구글 관리자 로그인은 해당 계정의 보안을 따라요)" + (st.on ? " 남은 복구 코드 <b>" + num(st.recovery_left) + "개</b>." + (st.recovery_left < 3 ? " 껐다가 다시 켜면 새로 받아요." : "") : "") + "</p>" +
        '<div id="totpBody"></div>' +
        '<div class="kk-check">' + (st.on ? '<input class="inp" id="totpOff" inputmode="numeric" maxlength="12" placeholder="코드" style="max-width:140px"><button class="chip" id="totpOffGo">끄기</button>'
          : '<button class="chip solid" id="totpSetup">인증 앱 연결하기</button>') + '<span id="totpRes"></span></div>';
      if ($("totpSetup")) $("totpSetup").onclick = function () {
        api("POST", "/api/admin/totp/setup").then(function (s) {
          show($("totpSetup"), false);
          $("totpBody").innerHTML = '<div class="totp-setup"><div class="totp-qr">' + s.qr + "</div><div>" +
            "<p>① 인증 앱에서 QR을 찍거나, 직접 입력에 아래 키를 넣으세요.</p><code class=\"sha\">" + esc(s.secret.replace(/(.{4})/g, "$1 ").trim()) + "</code>" +
            '<p>② 앱에 나온 6자리를 넣고 켜기를 누르세요.</p><div class="kk-check"><input class="inp" id="totpCode" inputmode="numeric" maxlength="6" placeholder="6자리" style="max-width:140px">' +
            '<button class="chip solid" id="totpOn">켜기</button></div></div></div>';
          $("totpOn").onclick = function () {
            api("POST", "/api/admin/totp/enable", { code: $("totpCode").value }).then(function (r) {
              $("totpBody").innerHTML = "<p><b>2단계 인증을 켰어요.</b> 아래 복구 코드를 지금 적어 두세요. 다시 보여 주지 않아요. 폰을 잃어버렸을 때 인증 코드 대신 한 번씩 쓸 수 있어요.</p>" +
                '<code class="sha" id="recCodes" style="white-space:pre-wrap">' + r.recovery.map(esc).join("\n") + '</code><div class="kk-check"><button class="chip" id="recCopy">복사</button><button class="chip solid" id="recDone">적어 뒀어요</button></div>';
              $("recCopy").onclick = function () { navigator.clipboard.writeText(r.recovery.join("\n")).then(function () { toast("복사했어요"); }, function () { toast("직접 선택해서 복사하세요"); }); };
              $("recDone").onclick = function () { route(true); };
            })
              .catch(function (e) { $("totpRes").textContent = e.message; });
          };
          $("totpCode").focus();
        }).catch(function (e) { toast(e.message); });
      };
      if ($("totpOffGo")) $("totpOffGo").onclick = function () {
        if (!confirm("2단계 인증을 끌까요? 비밀번호만으로 들어올 수 있게 돼요.")) return;
        api("POST", "/api/admin/totp/disable", { code: $("totpOff").value }).then(function () { toast("2단계 인증을 껐어요"); route(true); })
          .catch(function (e) { $("totpRes").textContent = e.message; });
      };
    }).catch(function () { el.textContent = ""; });
  }
  // 보안 점검: 배포 설정·방어 장치 상태 (진단 보고서 대응)
  function secCard(sec) {
    var L = { ok: ["정상", "status-ok"], warn: ["확인 필요", "status-wait"], bad: ["위험", "status-no"], info: ["안내", ""] };
    var bad = sec.items.filter(function (x) { return x.level === "bad" || x.level === "warn"; }).length;
    return '<div class="card glass" style="margin-bottom:14px"><div class="card-h"><h2>보안 점검</h2>' +
      (bad ? '<span class="status-wait">' + bad + "개 확인 필요</span>" : '<span class="status-ok">모두 정상</span>') + "</div>" +
      '<ul class="rows">' + sec.items.map(function (x) {
        var l = L[x.level] || L.info;
        return '<li><div class="m"><div class="t">' + esc(x.name) + '</div><div class="s" style="white-space:normal">' + esc(x.detail) + "</div></div>" +
          '<div class="acts"><span class="' + l[1] + '">' + l[0] + "</span></div></li>";
      }).join("") + "</ul></div>";
  }

  function viewSystem() {
    loading();
    Promise.all([api("GET", "/api/admin/system"), api("GET", "/api/admin/stats"), api("GET", "/api/admin/backups"), api("GET", "/api/admin/update"),
      api("GET", "/api/admin/security")]).then(function (r) {
      var s = r[0], st = r[1], bk = r[2], upd = r[3], sec = r[4], yn = function (b) { return b ? "켜짐" : "꺼짐"; };
      var bkList = bk.items.length ? '<ul class="rows">' + bk.items.map(function (b) {
        return '<li><div class="m"><div class="t">' + esc(b.name) + '</div><div class="s">' + size(b.bytes) + " · " + dt(b.at) + '</div></div><div class="acts"><a class="chip" href="/api/admin/backups/' +
          encodeURIComponent(b.name) + '" download>받기</a></div></li>';
      }).join("") + "</ul>" : '<p class="empty">아직 자동 백업이 없어요. 서버가 켜진 뒤 1시간 안에 첫 백업이 만들어져요.</p>';
      area.innerHTML = secCard(sec) + '<div class="card glass" style="margin-bottom:14px" id="totpCard"></div>' + updCard(upd) + '<div class="grid2"><div class="card glass"><h2>서버</h2><dl class="kv" style="margin-top:10px">' +
        "<dt>버전</dt><dd>" + esc(s.version) + "</dd><dt>실행 시작</dt><dd>" + dt(s.started) + " (" + ago(s.started) + ")</dd><dt>주소</dt><dd>" + esc(s.base_url) +
        "</dd><dt>Python</dt><dd>" + esc(s.python) + "</dd><dt>OS</dt><dd>" + esc(s.os) + "</dd><dt>DB 크기</dt><dd>" + size(s.db_bytes) +
        "</dd><dt>저장된 파일</dt><dd>" + size(st.stored) + "</dd><dt>디스크</dt><dd>" + size(st.disk.used) + " / " + size(st.disk.total) + "</dd></dl></div>" +
        '<div class="card glass"><h2>연동과 보안</h2><dl class="kv" style="margin-top:10px">' +
        "<dt>카카오 로그인</dt><dd>" + yn(s.kakao_login) + "</dd><dt>관리자 비밀번호 로그인</dt><dd>" + yn(s.password_login) + "</dd><dt>환경변수 관리자</dt><dd>" + s.env_admins + "명</dd>" +
        "<dt>바이러스 검사 (clamd)</dt><dd>" + esc(s.clamd || "꺼짐") + "</dd><dt>/metrics 토큰</dt><dd>" + (s.metrics_token ? "설정됨" : "없음 (내부망에서만 열림)") + "</dd>" +
        "<dt>개발 모드</dt><dd>" + (s.dev_mode ? '<span class="badge red">켜짐 — 운영에서는 끄세요</span>' : "꺼짐") + "</dd></dl></div></div>" +
        '<div class="card glass" style="margin-bottom:14px"><h2>관리자 비밀번호</h2><p class="sub">' +
        (s.password_from === "admin" ? "관리자 화면에서 정한 비밀번호를 쓰고 있어요." : s.password_from === "env" ? "서버 설정 파일(/etc/sendpic.env)의 비밀번호를 쓰고 있어요. 여기서 바꾸면 이 값이 우선해요." : "아직 비밀번호 로그인이 없어요. 정하면 카카오 없이도 들어올 수 있어요.") +
        ' 바꾸면 다른 곳의 비밀번호 로그인은 모두 끊겨요.</p><div class="form">' +
        (s.password_login ? '<div class="field"><label for="pwCur">지금 비밀번호</label><input class="inp" id="pwCur" type="password" autocomplete="current-password"></div>' : "") +
        '<div class="field"><label for="pwNew">새 비밀번호</label><input class="inp" id="pwNew" type="password" autocomplete="new-password" placeholder="8자 이상"></div>' +
        '<div class="field"><label for="pwNew2">새 비밀번호 확인</label><input class="inp" id="pwNew2" type="password" autocomplete="new-password"></div></div>' +
        '<button class="chip solid" id="pwSave" style="margin-top:10px">비밀번호 바꾸기</button></div>' +
        '<div class="card glass"><div class="card-h"><div><h2>DB 백업</h2><p class="sub" style="margin:0">사용자·전송 목록·설정·광고·신고·감사 로그가 담긴 SQLite 파일이에요. 올라온 파일 자체는 들어 있지 않아요. ' +
        "하루 한 번 자동으로 만들고 최근 " + num(bk.keep) + '개를 남겨요 (설정 &gt; 운영).</p></div>' +
        '<a class="chip solid" href="/api/admin/backup" download>지금 백업 받기</a></div>' +
        '<div class="kk-check" style="margin:4px 0 10px">' + (bk.store ? '<button class="chip" id="offNow">외부 저장소로 지금 보내기</button>' : "") + '<span id="offRes">' +
        (!bk.store ? "공용 저장소(R2·S3)를 연결하면 백업을 암호화해 버킷에도 매일 보관해요." : !bk.offsite ? "아직 외부 저장소로 보낸 적이 없어요." :
          bk.offsite.ok ? '<span class="status-ok">외부 보관됨</span> ' + esc(bk.offsite.name) + " · " + size(bk.offsite.bytes) + " · " + dt(bk.offsite.at) : '<span class="status-no">실패</span> ' + esc(bk.offsite.error)) +
        '</span></div><p class="sub">외부 백업은 서버의 서명 키(<code>/etc/sendpic.env</code>의 SENDPIC_SECRET)로 암호화해요. 서버가 사라지면 이 키가 있어야 복구할 수 있으니 따로 적어 두세요.</p>' + bkList + "</div>";
      if ($("offNow")) $("offNow").onclick = function () {
        $("offNow").disabled = true; $("offRes").textContent = "보내는 중…";
        api("POST", "/api/admin/backups/offsite").then(function () { toast("외부 저장소로 보냈어요"); route(true); })
          .catch(function (e) { $("offNow").disabled = false; $("offRes").textContent = e.message; });
      };
      $("pwSave").onclick = function () {
        var n1 = $("pwNew").value, n2 = $("pwNew2").value;
        if (n1.length < 8) { toast("새 비밀번호는 8자 이상이에요"); return; }
        if (n1 !== n2) { toast("새 비밀번호 두 칸이 달라요"); return; }
        api("POST", "/api/admin/password", { current: $("pwCur") ? $("pwCur").value : "", new: n1 }).then(function () {
          toast("관리자 비밀번호를 바꿨어요"); route(true);
        }).catch(function (e) { toast(e.message); });
      };
      updBind(upd);
      totpCard();
      stamp();
    }).catch(failed);
  }

  boot();
})();
