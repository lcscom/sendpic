"""브라우저 E2E — 실제 서버를 띄우고 5개 언어 × 폰/데스크톱으로 보내기·받기·갤러리를 돌림.
실행: E2E=1 pytest tests/e2e  (E2E_BROWSER=chromium|webkit, 기본 chromium)
보는 것: JS 오류 0, 가로 넘침 0, 화면에 한국어가 남지 않음(ko 제외), 글자가 버튼 밖으로 잘리지 않음,
        업로드 → 6자리 번호 → 다른 기기에서 받기 → 바이트 그대로, 사진 갤러리 선택 다운로드."""
import io
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import pytest

if not os.environ.get("E2E"):
    pytest.skip("E2E=1 일 때만 실행", allow_module_level=True)

from PIL import Image  # noqa: E402
from playwright.sync_api import sync_playwright  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
LANGS = ["ko", "en", "zh", "ja", "es"]
SIZES = {"small": (320, 640), "phone": (375, 740), "desktop": (1366, 860)}
SHOTS = Path(os.environ.get("E2E_SHOTS", tempfile.gettempdir() + "/sendpic-e2e"))
HAN = re.compile(r"[\uac00-\ud7a3]")


def _free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


@pytest.fixture(scope="session")
def base():
    port = _free_port()
    data = tempfile.mkdtemp(prefix="sendpic-e2e-")
    # 가짜 Turnstile 확인 서버: token 'tok' 만 통과
    import http.server, json as _j, threading

    class _V(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("content-length", 0))).decode()
            ok = "response=tok" in body
            out = _j.dumps({"success": ok, "hostname": "127.0.0.1"}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers(); self.wfile.write(out)

        def log_message(self, *a):
            pass
    vs = http.server.HTTPServer(("127.0.0.1", 0), _V)
    threading.Thread(target=vs.serve_forever, daemon=True).start()
    env = dict(os.environ, SENDPIC_DATA=data, SENDPIC_DEV="1", SENDPIC_BASE_URL=f"http://127.0.0.1:{port}",
               SENDPIC_MIN_FREE_GB="0", SENDPIC_SECRET="e2e", SENDPIC_ADMIN_PASSWORD="e2e-admin",
               SENDPIC_TURNSTILE_VERIFY=f"http://127.0.0.1:{vs.server_port}/verify")
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app:app", "--port", str(port)], cwd=ROOT, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close(); break
        except OSError:
            time.sleep(0.1)
    yield url
    proc.terminate(); proc.wait(10)


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        name = os.environ.get("E2E_BROWSER", "chromium")
        # 크로미움은 새 헤드리스(channel=chromium): 알림 권한·푸시가 실제 브라우저처럼 동작
        b = p.chromium.launch(channel="chromium") if name == "chromium" else getattr(p, name).launch()
        yield b
        b.close()


def _ctx(browser, lang, size):
    w, h = SIZES[size]
    mobile = size != "desktop"
    c = browser.new_context(viewport={"width": w, "height": h}, locale=lang, is_mobile=mobile and browser.browser_type.name != "firefox",
                            has_touch=mobile, accept_downloads=True, extra_http_headers={"Accept-Language": lang})
    c.add_cookies([{"name": "sp_lang", "value": lang, "url": "http://127.0.0.1"}])
    return c


def _page(ctx, errs):
    pg = ctx.new_page()
    pg.on("pageerror", lambda e: errs.append(f"pageerror: {e}"))
    pg.on("console", lambda m: m.type == "error" and "favicon" not in m.text and errs.append(f"console: {m.text}"))
    return pg


LAYOUT_JS = """() => {
  const out = {overflow: document.documentElement.scrollWidth - innerWidth, clipped: [], korean: [], offscreen: []};
  const vis = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  for (const el of document.querySelectorAll('button, .btn, a, label, h1, h2, h3, p, span, .chip')) {
    if (!vis(el)) continue;
    const s = getComputedStyle(el);
    const rr = el.getBoundingClientRect();
    if (!el.closest('.lb, .sheet, .gal, .aurora') && (rr.right > innerWidth + 1 || rr.left < -1))
      out.offscreen.push((el.id || el.className || el.tagName) + ': ' + el.textContent.trim().slice(0, 30));
    if (el.scrollWidth > el.clientWidth + 2 && s.overflow !== 'visible' && s.textOverflow !== 'ellipsis' && el.clientWidth > 0)
      out.clipped.push((el.id || el.className || el.tagName) + ': ' + el.textContent.trim().slice(0, 40));
  }
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) { const n = walk.currentNode, p = n.parentElement;
    if (!p || p.closest('script,style,option') || !vis(p)) continue;
    if (/[\\uac00-\\ud7a3]/.test(n.textContent)) out.korean.push(n.textContent.trim().slice(0, 50)); }
  for (const el of document.querySelectorAll('[placeholder],[aria-label]'))
    for (const a of ['placeholder', 'aria-label']) { const v = el.getAttribute(a);
      if (v && /[\\uac00-\\ud7a3]/.test(v)) out.korean.push(a + ': ' + v); }
  return out; }"""


def _check(pg, lang, where, allow_korean=()):
    r = pg.evaluate(LAYOUT_JS)
    assert r["overflow"] <= 0, f"{where}: 가로 넘침 {r['overflow']}px"
    assert not r["clipped"], f"{where}: 잘린 글자 {r['clipped']}"
    assert not r["offscreen"], f"{where}: 화면 밖으로 나간 요소 {r['offscreen']}"
    if lang != "ko":
        # 허용: 언어 이름 "한국어", 테스트 사용자 이름(과 그 첫 글자인 아바타)
        left = [k for k in r["korean"] if not any(a in k or (k and k in a) for a in allow_korean)]
        assert not left, f"{where}: 번역 안 된 글자 {left}"


AXE = os.environ.get("AXE_PATH") or str(ROOT / "node_modules/axe-core/axe.min.js")


def _axe(pg, where):
    """접근성(WCAG 2.1 A·AA) 검사 — 심각(serious)·치명(critical) 위반이 있으면 실패"""
    if not Path(AXE).exists():
        pytest.skip("axe-core 없음 (npm i --no-save axe-core@4)")
    if not pg.evaluate("() => !!window.axe"):
        pg.add_script_tag(path=AXE)
    res = pg.evaluate("""() => axe.run(document, {runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']},
                                                  resultTypes: ['violations']})""")
    bad = [(v["id"], v["impact"], [n["target"][0] for n in v["nodes"]][:4]) for v in res["violations"]
           if v["impact"] in ("serious", "critical")]
    assert not bad, f"{where}: 접근성 위반 {bad}"


def _png(color, w=640, h=480):
    b = io.BytesIO(); Image.new("RGB", (w, h), color).save(b, "PNG"); return b.getvalue()


@pytest.mark.parametrize("size", list(SIZES))
@pytest.mark.parametrize("lang", LANGS)
def test_send_and_receive(base, browser, lang, size):
    errs = []
    SHOTS.mkdir(parents=True, exist_ok=True)
    tag = f"{os.environ.get('E2E_BROWSER', 'chromium')}_{lang}_{size}"

    # 1) 처음 화면 (로그인 전)
    snd = _ctx(browser, lang, size)
    try:
        snd.grant_permissions(["notifications"])   # 알림을 허용한 사용자
    except Exception:
        pass
    sp = _page(snd, errs)
    sp.goto(base + "/")
    sp.wait_for_selector("#home")
    assert sp.get_attribute("html", "lang") == lang
    assert sp.locator(".lang-sel:visible").first.input_value() == lang
    _check(sp, lang, f"{tag} 홈", allow_korean=("한국어",))
    _axe(sp, f"{tag} 홈")
    sp.screenshot(path=str(SHOTS / f"{tag}_1_home.png"), full_page=True)

    # 2) 로그인(개발 모드) → 사진 3장 + 텍스트 파일 1개 보내기
    sp.goto(base + "/auth/kakao/login"); sp.wait_for_selector("#sendReady:not(.hide)")
    files = [{"name": f"photo{i}.png", "mimeType": "image/png", "buffer": _png(c)} for i, c in enumerate(["#e33", "#3a6", "#36c"])]
    doc = os.urandom(300_000)
    files.append({"name": "notes.bin", "mimeType": "application/octet-stream", "buffer": doc})
    sp.set_input_files("#fileInput", files)
    sp.wait_for_selector("#sending:not(.hide)")
    sp.wait_for_function("() => /^\\d{6}$/.test(document.querySelector('#sDigits').textContent.replace(/\\D/g, ''))", timeout=20000)
    sp.wait_for_function("() => document.querySelector('#sPct') && /100/.test(document.querySelector('#sPct').textContent)", timeout=30000)
    pin = re.sub(r"\D", "", sp.inner_text("#sDigits"))
    sp.wait_for_timeout(900)
    _check(sp, lang, f"{tag} 보냄", allow_korean=("한국어", "테스트"))
    _axe(sp, f"{tag} 보냄")
    # 받기 알림 줄 (헤드리스 크로미움은 푸시 지원, 웹킷은 없으면 숨김)
    if browser.browser_type.name == "chromium":
        sp.wait_for_selector("#sPushBox:not(.hide)")
        assert sp.inner_text("#sPush").strip()
    sp.screenshot(path=str(SHOTS / f"{tag}_2_sent.png"), full_page=True)

    # 계정 메뉴 (머리글 프로필 버튼)
    sp.click("#acctBtn"); sp.wait_for_selector("#acctMenu:not(.hide)")
    _check(sp, lang, f"{tag} 계정 메뉴", allow_korean=("한국어", "테스트"))
    sp.keyboard.press("Escape"); sp.wait_for_selector("#acctMenu", state="hidden")

    # 3) 다른 기기(같은 언어)에서 번호로 받기
    rcv = _ctx(browser, lang, size); rp = _page(rcv, errs)
    rp.goto(base + "/")
    rp.wait_for_selector("#cells", state="visible")
    _check(rp, lang, f"{tag} 번호 넣기", allow_korean=("한국어",))
    rp.screenshot(path=str(SHOTS / f"{tag}_2b_pin.png"), full_page=True)
    rp.locator("#pinInput").click(force=True)
    rp.keyboard.type(pin)
    rp.wait_for_selector("#receive:not(.hide)", timeout=15000)
    rp.wait_for_selector("#rGal .tile", timeout=15000)
    assert rp.locator("#rGal .tile").count() == 3
    _check(rp, lang, f"{tag} 받기", allow_korean=("한국어", "테스트"))
    _axe(rp, f"{tag} 받기")
    rp.screenshot(path=str(SHOTS / f"{tag}_3_receive.png"), full_page=True)

    # 사진 하나 크게 보기 → 닫기
    rp.locator("#rGal .tile").first.click()
    rp.wait_for_selector("#lb:not(.hide)")
    _check(rp, lang, f"{tag} 사진 보기", allow_korean=("한국어", "테스트"))
    rp.screenshot(path=str(SHOTS / f"{tag}_4_viewer.png"))
    rp.click("#lbX"); rp.wait_for_selector("#lb", state="hidden")

    # 텍스트 아닌 파일 하나만 골라 받기 → 바이트 그대로
    tid = rp.evaluate("location.pathname.split('/').pop()")
    import urllib.request
    with urllib.request.urlopen(f"{base}/api/r/{tid}") as r:
        import json
        meta = json.load(r)
    fid = next(f["id"] for f in meta["files"] if f["name"] == "notes.bin")
    got = rp.request.get(f"{base}/d/{tid}/{fid}").body()
    assert got == doc

    # 전체 ZIP 에 4개가 다 들어 있음
    z = zipfile.ZipFile(io.BytesIO(rp.request.get(f"{base}/d/{tid}/all.zip").body()))
    assert sorted(z.namelist()) == ["notes.bin", "photo0.png", "photo1.png", "photo2.png"]

    # 보낸 사람: 내 전송 카드 → 번호 받기 → 더 보기 메뉴
    sp.goto(base + "/"); sp.wait_for_selector(".mcard")
    assert sp.locator(".mcard .mthumb img").count() >= 1
    sp.locator('.mcard [data-a="pin"]').first.click(); sp.wait_for_selector(".mcard.pinned .livepin b")
    assert re.fullmatch(r"\d{6}", sp.inner_text(".mcard.pinned .livepin b"))
    _check(sp, lang, f"{tag} 내 전송", allow_korean=("한국어", "테스트"))
    _axe(sp, f"{tag} 내 전송")
    sp.screenshot(path=str(SHOTS / f"{tag}_6_mine.png"), full_page=True)
    sp.locator('.mcard [data-a="more"]').first.click(); sp.wait_for_selector(".mlist .mi")
    assert sp.locator(".mlist .mi").count() >= 3
    _check(sp, lang, f"{tag} 더 보기", allow_korean=("한국어", "테스트"))
    sp.click("#shCloseM")

    # 받은 기기의 받기 탭에 '이 기기에서 받은 전송'으로 남음 → 누르면 번호 없이 다시 열림
    rp.goto(base + "/")
    rp.wait_for_selector("#recent:not(.hide)")
    assert rp.locator("#recentList li").count() == 1
    _check(rp, lang, f"{tag} 받은 전송", allow_korean=("한국어", "테스트"))
    _axe(rp, f"{tag} 받기 탭")
    rp.screenshot(path=str(SHOTS / f"{tag}_5_recent.png"), full_page=True)
    rp.click("#recentList a")
    rp.wait_for_selector("#rGal .tile")

    snd.close(); rcv.close()
    assert not errs, errs


def test_paste_sends(base, browser):
    """붙여 넣기(Ctrl+V): 이미지 → 바로 보내기(이름에 시각), 글 → 텍스트 보내기 창"""
    errs = []
    c = _ctx(browser, "en", "desktop"); pg = _page(c, errs)
    pg.goto(base + "/auth/kakao/login"); pg.wait_for_selector("#sendReady:not(.hide)")
    assert pg.is_visible("#pasteHint") and "Ctrl+V" in pg.inner_text("#pasteHint")
    pg.evaluate("""() => { const dt = new DataTransfer(); dt.setData('text/plain', 'hello from clipboard');
                         document.body.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true})); }""")
    assert pg.input_value("#homeText") == "hello from clipboard" and pg.is_enabled("#homeTextGo")
    pg.evaluate("""async () => { const b = await (await fetch('/static/icon-192.png')).blob();
                         const dt = new DataTransfer(); dt.items.add(new File([b], 'image.png', {type: 'image/png'}));
                         document.body.dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true})); }""")
    pg.wait_for_selector("#sending:not(.hide)")
    pg.wait_for_function("() => /paste-\\d{8}-\\d{6}\\.png/.test(document.querySelector('#sFiles').textContent)")
    # 입력 칸에 붙여 넣는 건 가로채지 않음
    pg.goto(base + "/");
    pg.evaluate("""() => { const dt = new DataTransfer(); dt.setData('text/plain', '123');
                         document.querySelector('#pinInput').dispatchEvent(new ClipboardEvent('paste', {clipboardData: dt, bubbles: true})); }""")
    assert pg.input_value("#homeText") == ""
    c.close()
    assert not errs, errs


@pytest.mark.parametrize("lang", LANGS)
def test_language_switch_and_privacy(base, browser, lang):
    errs = []
    c = _ctx(browser, "ko", "desktop"); pg = _page(c, errs)
    pg.goto(base + "/")
    pg.locator(".lang-sel:visible").first.select_option(lang)
    pg.wait_for_function(f"() => document.documentElement.lang === '{lang}'")
    assert any(k["name"] == "sp_lang" and k["value"] == lang for k in c.cookies())
    pg.goto(base + "/privacy")
    assert pg.get_attribute("html", "lang") == lang
    _check(pg, lang, f"privacy {lang}", allow_korean=("한국어",))
    c.close()
    assert not errs, errs


def test_hero_text_ticket_picks(base, browser):
    """첫 화면 = 로그인 + 번호 칸, 텍스트 받기 링크 누르기, 티켓 '준비 완료', 픽 카드 '가장 저렴'"""
    errs = []
    c = _ctx(browser, "ko", "phone"); pg = _page(c, errs)
    pg.goto(base + "/")
    pg.wait_for_selector("#sendLogin:not(.hide) .btn.kakao")
    _axe(pg, "첫 화면")
    pg.wait_for_selector("#cells", state="visible")

    sc = _ctx(browser, "ko", "phone")                    # 보내는 사람은 다른 기기 (같은 로그인이면 본인 받기라 '받음'에 안 셈)
    s = sc.new_page(); s.on("pageerror", lambda e: errs.append(str(e)))
    s.goto(base + "/auth/kakao/login"); s.wait_for_selector("#sendReady:not(.hide)")
    s.fill("#homeText", "회의 https://example.com/a?b=1, 끝"); s.click("#homeTextGo")
    s.wait_for_selector("#sTk.ok")
    pin = re.sub(r"\D", "", s.inner_text("#sDigits"))
    pg.goto(base + "/" + pin)
    pg.wait_for_selector("#rText a")
    assert pg.get_attribute("#rText a", "href") == "https://example.com/a?b=1"   # 끝의 쉼표는 주소에서 뺌
    assert pg.get_attribute("#rText a", "rel").startswith("noopener")
    assert "끝" in pg.inner_text("#rText") and not pg.is_visible("#rSkel")
    _axe(pg, "텍스트 받기")
    # 받으면 보낸 쪽 티켓이 '받음'으로
    s.wait_for_selector("#sTk.got", timeout=10000)

    s.goto(base + "/"); s.click("#pickChip"); s.wait_for_selector(".pick-pk .pkc")
    assert s.locator(".pkc.best .pk-badge").count() == 1
    c.close(); sc.close()
    assert not errs, errs


def test_shrink_memo(base, browser):
    """사진 '빠르게'(줄여서 .jpg), 메모가 받는 화면에, 테마 직접 고르기"""
    errs = []
    c = _ctx(browser, "ko", "phone"); s = _page(c, errs)
    s.goto(base + "/auth/kakao/login"); s.wait_for_selector("#sendReady:not(.hide)")
    s.click("#optT"); s.click('.seg[data-name="photo"] button[data-v="2560"]')
    s.fill("#noteInput", "주말 사진이에요")
    b = io.BytesIO(); Image.effect_noise((3200, 2400), 60).convert("RGB").save(b, "PNG"); big = b.getvalue()
    s.set_input_files("#fileInput", [{"name": "big.png", "mimeType": "image/png", "buffer": big}])
    s.wait_for_selector("#sending:not(.hide)")
    s.wait_for_function("() => /100/.test(document.querySelector('#sPct').textContent)", timeout=30000)
    assert "big.jpg" in s.inner_text("#sFiles")
    pin = re.sub(r"\D", "", s.inner_text("#sDigits"))
    r = c.new_page(); r.goto(base + "/" + pin); r.wait_for_selector("#rMemo:not(.hide)")
    assert r.inner_text("#rMemo") == "주말 사진이에요"
    tid = r.evaluate("location.pathname.split('/').pop()")
    import json, urllib.request
    f = json.load(urllib.request.urlopen(f"{base}/api/r/{tid}"))["files"][0]
    assert f["name"] == "big.jpg" and f["size"] < len(big) / 3
    with Image.open(io.BytesIO(r.request.get(f"{base}/d/{tid}/{f['id']}").body())) as im:
        assert max(im.size) == 2560
    # 테마 고르기는 없음 (기본 화면만)
    r.goto(base + "/")
    assert r.locator(".theme-sel").count() == 0 and r.evaluate("document.documentElement.getAttribute('data-theme')") is None
    assert r.evaluate("getComputedStyle(document.body).backgroundColor") == "rgb(255, 255, 255)"
    c.close()
    assert not errs, errs


def test_device_dark_and_admin_csp(base, browser):
    """기본 화면: 받기 화면은 기기 다크 모드를 따름(홈은 항상 흰 바탕), 접근성 통과. 관리자 화면도 CSP 아래에서 정상"""
    c = browser.new_context(viewport={"width": 375, "height": 740}, locale="ko-KR", color_scheme="dark"); pg = c.new_page()
    errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    csp = []; pg.on("console", lambda m: csp.append(m.text) if "Content Security Policy" in m.text or "Refused to" in m.text else None)
    pg.goto(base + "/auth/kakao/login"); pg.wait_for_selector("#sendReady:not(.hide)")
    pg.fill("#homeText", "다크 확인"); pg.click("#homeTextGo"); pg.wait_for_selector("#sTk.ok")
    assert pg.evaluate("getComputedStyle(document.body).backgroundColor") == "rgb(255, 255, 255)"     # 보내는 동안에도 흰 화면 그대로
    link = pg.evaluate("fetch('/api/my').then(function(r){return r.json()}).then(function(r){return '/r/'+r.items[0].id})")
    pg.goto(base + link); pg.wait_for_selector("#rTitle")
    assert pg.evaluate("getComputedStyle(document.body).backgroundColor") == "rgb(10, 13, 26)"        # 받기 화면은 기기 설정대로
    pg.wait_for_timeout(500); _axe(pg, "다크 모드")
    pg.goto(base + "/"); assert pg.evaluate("getComputedStyle(document.body).backgroundColor") == "rgb(255, 255, 255)"
    assert pg.locator("#acctBtn").count() == 1
    pg.click("#acctBtn"); assert pg.locator("#mTheme").count() == 0
    # 관리자 화면도 CSP 아래에서 정상 동작 (스크립트가 막히면 로그인 폼이 안 그려짐)
    c.close()
    c2 = _ctx(browser, "ko-KR", "desktop"); ap = c2.new_page()
    ap.on("pageerror", lambda e: errs.append(str(e)))
    ap.on("console", lambda m: csp.append(m.text) if "Content Security Policy" in m.text or "Refused to" in m.text else None)
    ap.goto(base + "/admin"); ap.wait_for_selector("#pwForm:not(.hide)", timeout=8000)
    ap.fill("#pwForm input[type=password]", "e2e-admin"); ap.keyboard.press("Enter")
    ap.wait_for_selector("nav a, .side a", timeout=8000)
    ap.goto(base + "/admin#system"); ap.wait_for_selector("text=보안 점검", timeout=8000)
    c2.close()
    assert not errs, errs
    assert not csp, csp       # CSP 위반 0건


TS_STUB = ("window.turnstile={render:function(el,o){el.textContent='stub';setTimeout(function(){o.callback('tok')},300);return 1},"
           "remove:function(){},reset:function(){}};")


def test_bot_human_check_flow(base, browser):
    """봇 감지: 서버가 사람 확인을 요구하면 확인 창 → /api/human → 같은 요청을 이어서 (CSP 아래에서)"""
    # 서비스 워커를 거치면 WebKit 에서는 가짜 Turnstile 로 바꿔치기가 안 됨 → 이 테스트에서만 막음
    c = browser.new_context(viewport={"width": 375, "height": 740}, locale="ko-KR", service_workers="block",
                            extra_http_headers={"Accept-Language": "ko-KR"})
    c.route("https://challenges.cloudflare.com/**", lambda r: r.fulfill(status=200, content_type="application/javascript", body=TS_STUB))
    adm = c.request
    assert adm.post(base + "/api/admin/login", data={"password": "e2e-admin"}).ok
    assert adm.put(base + "/api/admin/settings", data={"values": {"bot_mode": "always", "turnstile_site_key": "0x4AAAAAAAsite",
                                                                   "turnstile_secret": "0x4AAAAAAAsecret"}}).ok
    try:
        pg = c.new_page()
        errs, csp, logs = [], [], []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        pg.on("console", lambda m: (logs.append(m.text), csp.append(m.text) if "Content Security Policy" in m.text else None))
        pg.on("requestfailed", lambda r: logs.append("FAILED " + r.url + " " + str(r.failure)))
        pg.on("response", lambda r: logs.append(f"{r.status} {r.url}") if "/api/" in r.url or "cloudflare" in r.url else None)
        pg.goto(base + "/"); pg.wait_for_selector("#cells", state="visible")
        pg.locator("#pinInput").click(force=True); pg.keyboard.type("000000")    # 6자리면 바로 확인
        pg.wait_for_selector(".hc-bg", timeout=5000)                       # 확인 창
        assert pg.locator("#hcTitle").inner_text() == "사람인지 확인할게요"
        try:
            pg.wait_for_selector(".hc-bg", state="detached", timeout=8000)    # 통과하면 닫히고
        except Exception:
            raise AssertionError("확인 창이 닫히지 않음: " + pg.locator(".hc-err").inner_text() + " / " + pg.locator(".hc-w").inner_text()
                                 + " / errs=" + repr(errs) + " / logs=" + repr(logs[-15:]))
        pg.wait_for_selector("#toast:not(.hide)", timeout=5000)            # 원래 요청이 이어져 '번호가 맞지 않아요'
        assert "sp_human" in {k["name"] for k in c.cookies()}
        # 같은 방문에서는 다시 묻지 않음
        pg.wait_for_timeout(600); pg.locator("#pinInput").click(force=True); pg.keyboard.type("111111")
        pg.wait_for_timeout(800); assert pg.locator(".hc-bg").count() == 0
        assert not errs, errs
        assert not csp, csp
    finally:
        adm.put(base + "/api/admin/settings", data={"values": {"bot_mode": "adaptive", "turnstile_site_key": "", "turnstile_secret": ""}})
        c.close()


def test_one_page_home(base, browser):
    """홈 한 화면: 로그인 전 = 로그인 + 번호 칸만, 로그인 후 = 파일·텍스트가 함께 + 내 전송에 바로 '파일 추가'. 항상 흰 바탕"""
    errs = []
    shot = lambda p, n: os.environ.get("SHOTS") and p.screenshot(path=os.path.join(os.environ["SHOTS"], n + ".png"))
    c = browser.new_context(viewport={"width": 360, "height": 640}, locale="ko-KR", color_scheme="dark", has_touch=True)
    pg = c.new_page(); pg.on("pageerror", lambda e: errs.append(str(e))); pg.on("dialog", lambda d: d.accept())
    inview = lambda sel: pg.evaluate("function(s){var r=document.querySelector(s).getBoundingClientRect();return r.height>0&&r.top>=0&&r.bottom<=innerHeight}", sel)
    pg.goto(base + "/"); pg.wait_for_selector("#sendLogin:not(.hide)")
    assert inview("#sendLogin .btn.kakao") and inview("#cells")                       # 스크롤 없이 둘 다
    assert not pg.locator("#sendReady").is_visible() and not pg.locator("#recvT").is_visible() and not pg.locator("#mine").is_visible()
    assert pg.evaluate("getComputedStyle(document.body).backgroundColor") == "rgb(255, 255, 255)"
    _axe(pg, "홈 로그인 전"); shot(pg, "h1_out")
    pg.click("#pinInput", force=True); pg.keyboard.type("000000"); pg.wait_for_selector("#toast:not(.hide)")   # 6자리면 버튼 없이 바로
    # 로그인 → 파일·텍스트가 한 화면에, 메뉴 없음
    pg.goto(base + "/auth/kakao/login"); pg.wait_for_selector("#sendReady:not(.hide)")
    assert pg.locator(".tab, .ltile").count() == 0
    assert inview("#picker") and inview("#homeTextGo") and not pg.locator("#sendLogin").is_visible() and not pg.locator("#optBox").is_visible()
    pg.click("#recvT"); assert pg.locator("#cells").is_visible(); pg.click("#recvT"); assert not pg.locator("#cells").is_visible()
    # 텍스트 보내기
    pg.fill("#homeText", "한 화면에서 바로"); pg.click("#homeTextGo"); pg.wait_for_selector("#sTk.ok"); shot(pg, "h3_sent")
    pg.click("#sHome"); pg.wait_for_selector("#sendReady:not(.hide)")
    pg.set_input_files("#fileInput", [{"name": "보고서.txt", "mimeType": "text/plain", "buffer": b"one"}])
    pg.wait_for_selector("#sAdd:not(.hide)", timeout=15000); shot(pg, "h4_file"); pg.click("#sHome")
    pg.wait_for_selector('.mcard:has-text("보고서.txt")'); _axe(pg, "홈 로그인 후"); shot(pg, "h2_in")
    assert pg.locator(".mcard").count() <= 3
    pg.evaluate("document.querySelector('.mcard').scrollIntoView()"); shot(pg, "h5_mine")
    # 이미 보낸 전송 카드에서 바로 파일 추가 → 같은 전송에 2개
    card = pg.locator('.mcard:has-text("보고서.txt")').first; tid = card.get_attribute("data-id")
    with pg.expect_file_chooser() as fc:
        card.locator('[data-a="add"]').click()
    fc.value.set_files([{"name": "추가.txt", "mimeType": "text/plain", "buffer": b"two"}])
    pg.wait_for_selector("#sAdd:not(.hide)", timeout=15000)
    n = pg.evaluate("function(t){return fetch('/api/r/'+t).then(function(r){return r.json()}).then(function(d){return d.files.length})}", tid)
    assert n == 2
    c.close()
    for lang in ("en-US", "ja-JP"):
        c2 = _ctx(browser, lang, "desktop"); p2 = c2.new_page(); p2.goto(base + "/"); p2.wait_for_selector("#sendLogin:not(.hide)")
        _check(p2, lang, f"홈 {lang}", allow_korean=("한국어",)); c2.close()
    assert not errs, errs


def test_features10_ui(base, browser):
    """파일 요청 링크(로그인 없이 올리기) → 요청한 사람 내 전송·통계·답장, 터미널 시트, QR 이미지, 한 기기 옵션"""
    errs, csp = [], []

    def watch(p):
        p.on("pageerror", lambda e: errs.append(str(e)))
        p.on("console", lambda m: csp.append(m.text) if "Content Security Policy" in m.text else None)
    own = _ctx(browser, "ko-KR", "phone"); op = own.new_page(); watch(op)
    op.goto(base + "/auth/kakao/login"); op.wait_for_selector("#sendReady:not(.hide)")
    # 요청 링크 만들기
    op.click("#acctBtn"); op.click("#mReq"); op.fill("#rqT", "행사 사진 보내 주세요"); op.click("#rqNew button[type=submit]")
    op.wait_for_selector(".rq-row")
    link = op.evaluate("document.querySelector('.rq-row [data-c]').getAttribute('data-c')")
    assert "/u/" in link
    op.click(".rq-row [data-q]"); op.wait_for_selector("img.rq-qr")                      # 요청 링크 QR
    assert op.evaluate("new Promise(function(ok){var i=document.querySelector('img.rq-qr'); if(i.complete) ok(i.naturalWidth>0); else {i.onload=function(){ok(true)}; i.onerror=function(){ok(false)}}})")
    op.click("#rqBack"); op.wait_for_selector(".rq-row")
    # 로그인 없는 사람이 올림
    guest = _ctx(browser, "ko-KR", "phone"); gp = guest.new_page(); watch(gp)
    gp.goto(link); gp.wait_for_selector("#reqView:not(.hide)")
    assert "행사 사진" in gp.locator("#rqTitle").inner_text()
    _axe(gp, "요청 링크 화면")
    gp.set_input_files("#rqInput", [{"name": "photo1.png", "mimeType": "image/png", "buffer": _png("#22aa66")},
                                     {"name": "memo.txt", "mimeType": "text/plain", "buffer": b"hello" * 200}])
    gp.fill("#rqName", "김손님"); gp.click("#rqGo")
    gp.wait_for_selector("#rqDone:not(.hide)", timeout=15000)
    # 요청한 사람: 내 전송에 '김손님님이 올림', 통계 카드
    op.goto(base + "/"); op.click("#mineAllT"); op.wait_for_selector(".mcard")
    assert op.locator(".mbadge.req").first.inner_text() == "김손님님이 올림"
    op.wait_for_selector("#mineStats:not(.hide)")
    assert "요청함으로 받음" in op.locator("#mineStats").inner_text()
    # 받는 사람이 답장 → 보낸 사람 카드에 보임
    tid = op.evaluate("document.querySelector('.mcard').getAttribute('data-id')")
    rp = guest.new_page(); watch(rp); rp.goto(base + "/r/" + tid); rp.wait_for_selector("#rReply:not(.hide)")
    rp.click("#rReplyQ button >> nth=0"); rp.wait_for_selector("#rReplyDone:has-text('보냈어요')")
    # 파일 지문: 목록 보기에서 '지문' → SHA-256 시트
    rp.reload(); rp.wait_for_selector("#rReply:not(.hide)")
    if rp.locator('button[data-v="list"]').is_visible():
        rp.click('button[data-v="list"]')
    rp.wait_for_selector(".shabtn", timeout=10000)
    # 사진 크게 보기에서도 지문
    if rp.locator('button[data-v="grid"]').is_visible():
        rp.click('button[data-v="grid"]'); rp.click(".tile >> nth=0"); rp.wait_for_selector("#lb:not(.hide)")
        rp.click("#lbSha"); rp.wait_for_selector("code.sha"); assert not rp.locator("#lb").is_visible()
        rp.keyboard.press("Escape"); rp.reload(); rp.wait_for_selector("#rReply:not(.hide)"); rp.click('button[data-v="list"]')
    rp.click(".shabtn >> nth=0"); rp.wait_for_selector("code.sha")
    assert len(rp.locator("code.sha").inner_text().strip()) == 64
    op.reload(); op.click("#mineAllT"); op.wait_for_selector(".mreply")
    assert "잘 받았어요" in op.locator(".mreply").first.inner_text()
    # 터미널에서 보내기 시트: 토큰 받기 → curl 명령
    op.click("#acctBtn"); op.click("#mCli"); op.click("#cliNew"); op.wait_for_selector("#cliTok")
    tok = op.locator("#cliTok").inner_text()
    assert tok.startswith("sp_") and tok in op.locator("#cliCmd").inner_text()
    import urllib.request as _u
    rq = _u.Request(base + "/api/cli/hello.txt", data=b"hi from curl", method="PUT", headers={"Authorization": "Bearer " + tok})
    assert "/r/" in _u.urlopen(rq).read().decode()
    # 한 기기에서만 + QR 이미지
    op.goto(base + "/"); op.wait_for_selector("#sendReady:not(.hide)")
    op.click("#optT"); op.click("#oneSwitch"); assert "한 기기에서만" in op.locator("#optSum").inner_text(); assert op.locator("#oneNote").is_visible()
    op.set_input_files("#fileInput", [{"name": "one.txt", "mimeType": "text/plain", "buffer": b"one device"}])
    op.wait_for_selector("#sending:not(.hide)")
    with op.expect_download() as dl:
        op.click("#sImg")
    assert dl.value.suggested_filename == "SendPic-QR.png"
    own.close(); guest.close()
    assert not errs, errs
    assert not csp, csp


def test_old_browser_css_layout(base, browser):
    """옛 브라우저가 보는 CSS(gap·clamp 없음 + 대체 규칙)로도 버튼이 서로 붙거나 화면 밖으로 나가지 않음"""
    import subprocess, sys as _sys
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    sim = subprocess.run([_sys.executable, "tools/css_compat.py", "--simulate", "static/app.css"], cwd=root, capture_output=True, text=True).stdout
    c = browser.new_context(viewport={"width": 360, "height": 640}, locale="ko-KR", service_workers="block")
    c.route("**/static/app.css*", lambda r: r.fulfill(status=200, content_type="text/css", body=sim))
    pg = c.new_page(); errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(base + "/auth/kakao/login"); pg.wait_for_selector("#sendReady:not(.hide)")
    pg.set_input_files("#fileInput", [{"name": "a.txt", "mimeType": "text/plain", "buffer": b"old browser"}])
    pg.wait_for_selector("#sending:not(.hide)"); pg.wait_for_selector("#sCopy")
    gaps = pg.evaluate("""() => { var b = [].filter.call(document.querySelectorAll('#sCopy, #sKakaoT, #sMail, #sImg'), function (e) { return e.offsetParent; })
        .map(function (e) { return e.getBoundingClientRect(); }).sort(function (a, c) { return a.top - c.top || a.left - c.left; });
        var out = []; for (var i = 1; i < b.length; i++) out.push(Math.abs(b[i].top - b[i-1].top) < 4 ? b[i].left - b[i-1].right : b[i].top - b[i-1].bottom); return out; }""")
    assert gaps and min(gaps) >= 4, gaps
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    c.close()
    assert not errs, errs


def test_sendpic_sh_real_run(base, browser, tmp_path):
    """터미널 스크립트를 실제로 실행: 여러 조각·한글 이름·빈 파일, 틀린 토큰은 이유 출력, 토큰이 명령줄(ps)에 안 보임"""
    import hashlib, subprocess, time as _t, urllib.request as _u
    c = _ctx(browser, "ko-KR", "phone"); pg = c.new_page()
    pg.goto(base + "/auth/kakao/login"); pg.wait_for_selector("#sendReady:not(.hide)")
    tok = pg.evaluate("fetch('/api/me/token',{method:'POST'}).then(function(r){return r.json()}).then(function(j){return j.token})")
    sh = tmp_path / "sendpic"; sh.write_bytes(_u.urlopen(base + "/sendpic.sh").read())
    big = tmp_path / "큰 파일.bin"; big.write_bytes(os.urandom(20 * 1024 * 1024 + 7))
    (tmp_path / "empty.txt").write_bytes(b"")
    env = dict(os.environ, SENDPIC_TOKEN=tok, NO_PROXY="127.0.0.1", no_proxy="127.0.0.1")
    p = subprocess.Popen(["sh", str(sh), "-H", "1", str(big), str(tmp_path / "empty.txt")], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    seen = False
    while p.poll() is None:
        for d in os.listdir("/proc") if os.path.isdir("/proc") else []:
            if d.isdigit():
                try:
                    seen = seen or tok.encode() in open(f"/proc/{d}/cmdline", "rb").read()
                except OSError:
                    pass
        _t.sleep(0.02)
    out, err = p.communicate()
    assert p.returncode == 0, err
    assert not seen, "토큰이 명령줄에 보임"
    tid = out.split("/r/")[1].split()[0]
    j = pg.evaluate("(t) => fetch('/api/r/'+t).then(function(r){return r.json()})", tid)
    f = [x for x in j["files"] if x["name"] == "큰 파일.bin"][0]
    assert hashlib.sha256(_u.urlopen(f"{base}/d/{tid}/{f['id']}").read()).digest() == hashlib.sha256(big.read_bytes()).digest()
    bad = subprocess.run(["sh", str(sh), str(big)], env=dict(env, SENDPIC_TOKEN="sp_wrong"), capture_output=True, text=True)
    assert bad.returncode == 1 and "401" in bad.stderr and "토큰" in bad.stderr, bad.stderr
    c.close()


def test_heic_jpg_button_and_resume_upload(base, browser):
    """크게 보기의 JPG 버튼으로 실제로 받기 + 요청 링크 업로드가 끊긴 뒤 남은 조각만 이어 올리기"""
    import io
    import pillow_heif
    from PIL import Image
    pillow_heif.register_heif_opener()

    def heic(color):
        b = io.BytesIO(); Image.new("RGB", (80, 60), color).save(b, format="HEIF"); return b.getvalue()
    c = _ctx(browser, "ko-KR", "phone"); pg = c.new_page(); errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(base + "/auth/kakao/login"); pg.wait_for_selector("#sendReady:not(.hide)")
    pg.set_input_files("#fileInput", [{"name": f"IMG_{i}.HEIC", "mimeType": "image/heic", "buffer": heic(col)} for i, col in enumerate(("#c33", "#3c3"))])
    pg.wait_for_selector("#sending:not(.hide)"); pg.wait_for_timeout(1500)
    tid = pg.evaluate("fetch('/api/my').then(function(r){return r.json()}).then(function(j){return j.items.filter(function(x){return x.first==='IMG_0.HEIC'})[0].id})")
    pg.goto(base + "/r/" + tid); pg.wait_for_selector(".tile"); pg.click(".tile >> nth=0"); pg.wait_for_selector("#lbJpg:not(.hide)")
    with pg.expect_download() as dl:
        pg.click("#lbJpg")
    assert dl.value.suggested_filename.endswith(".jpg")
    with Image.open(dl.value.path()) as im:
        assert im.format == "JPEG" and im.size == (80, 60)
    # 요청 링크: 조각 몇 개가 거절되면 멈추고, 다시 누르면 남은 것만
    rid = pg.evaluate("fetch('/api/requests',{method:'POST',headers:{'Content-Type':'application/json'},body:'{\"title\":\"r\"}'}).then(function(r){return r.json()}).then(function(j){return j.id})")
    g = browser.new_context(viewport={"width": 375, "height": 740}, locale="ko-KR", service_workers="block"); gp = g.new_page()
    st = {"block": True, "puts": 0, "made": 0}

    def chunk(r):
        st["puts"] += 1
        if st["block"] and not r.request.url.endswith("/chunks/0"):
            return r.fulfill(status=400, content_type="application/json", body='{"detail":"끊김"}')
        r.continue_()
    g.route("**/chunks/*", chunk)
    gp.on("request", lambda r: st.__setitem__("made", st["made"] + 1) if r.url.endswith("/transfers") else None)
    gp.goto(base + "/u/" + rid); gp.wait_for_function("document.getElementById('rqLimit').textContent")
    gp.set_input_files("#rqInput", [{"name": "v.bin", "mimeType": "application/octet-stream", "buffer": os.urandom(20 * 1024 * 1024)}])
    gp.click("#rqGo"); gp.wait_for_selector("#rqGo:has-text('이어서 올리기')", timeout=20000)
    st["total"] = -(-20 * 1024 * 1024 // gp.evaluate("(r) => fetch('/api/req/'+r).then(function(x){return x.json()}).then(function(j){return j.chunk_size})", rid))
    before = st["puts"]; st["block"] = False
    gp.click("#rqGo"); gp.wait_for_selector("#rqDone:not(.hide)", timeout=20000)
    assert st["made"] == 1 and 0 < st["puts"] - before <= st["total"] - 1, st        # 새 전송 없이, 이미 올린 조각은 빼고
    c.close(); g.close()
    assert not errs, errs


def test_edit_after_send_ui(base, browser):
    """보낸 뒤 바꾸기: 설정·새 링크·파일 빼기·여러 개 삭제, 사진 찍기 버튼, ZIP 목록, 요청 링크 조건"""
    import io as _io
    import zipfile as _z
    errs = []
    shot = lambda p, n: os.environ.get("SHOTS") and p.screenshot(path=os.path.join(os.environ["SHOTS"], n + ".png"))
    own = _ctx(browser, "ko-KR", "phone"); op = own.new_page()
    op.on("pageerror", lambda e: errs.append(str(e))); op.on("dialog", lambda d: d.accept())
    op.goto(base + "/auth/kakao/login"); op.wait_for_selector("#sendReady:not(.hide)")
    assert not op.locator("#camBtn").is_visible()                       # 컴퓨터에서는 숨김
    ph = browser.new_context(user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 15_8 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/15.6 Mobile/15E148 Safari/604.1",
                             viewport={"width": 375, "height": 667}, locale="ko-KR", storage_state=own.storage_state())
    mp = ph.new_page(); mp.goto(base + "/"); mp.wait_for_selector("#camBtn:not(.hide)")
    assert mp.get_attribute("#camInput", "capture") == "environment"
    shot(mp, "send")
    mp.set_input_files("#camInput", [{"name": "image.png", "mimeType": "image/png", "buffer": _png("#aa2266")}])
    mp.wait_for_selector("#sending:not(.hide)"); ph.close()
    buf = _io.BytesIO()
    with _z.ZipFile(buf, "w") as z:
        z.writestr("문서/계약서.txt", "x" * 50)

    def make(files):
        return op.evaluate("""async function(fs){
          var j=function(m,u,b){return fetch(u,{method:m,headers:{'Content-Type':'application/json'},body:JSON.stringify(b)}).then(function(r){return r.json()})};
          var t=await j('POST','/api/transfers',{files:fs.map(function(f){return {name:f[0],size:f[1].length}})});
          for(var i=0;i<fs.length;i++) await fetch('/api/transfers/'+t.id+'/files/'+t.files[i].id+'/chunks/0',{method:'PUT',body:new Uint8Array(fs[i][1])});
          await fetch('/api/transfers/'+t.id+'/complete',{method:'POST'}); return t.id }""", files)
    tid = make([["묶음.zip", list(buf.getvalue())], ["메모.txt", list(b"memo")]])
    extra = [make([["d%d.txt" % i, list(b"dd")]]) for i in range(2)]
    card = '.mcard[data-id="%s"]' % tid
    op.goto(base + "/"); op.click("#mineAllT"); op.wait_for_selector(card)
    # 설정 바꾸기: 비밀번호 + 횟수
    op.click(card + ' [data-a="more"]'); op.wait_for_selector('.mlist [data-a="edit"]'); shot(op, "more")
    op.click('.mlist [data-a="edit"]'); op.wait_for_selector("#edF"); _axe(op, "설정 바꾸기")
    op.click("#edPwS"); op.fill("#edPw", "open99"); op.click('#edDl [data-v="5"]'); shot(op, "edit")
    op.click("#edF button[type=submit]"); op.wait_for_selector(card + ' .mbadge:has-text("비밀번호")')
    assert "0/5번" in op.locator(card).inner_text()
    # 새 링크: 예전 주소는 404
    op.click(card + ' [data-a="more"]'); op.click('.mlist [data-a="relink"]'); op.wait_for_selector(card, state="detached")
    new = op.evaluate("fetch('/api/my').then(function(r){return r.json()}).then(function(r){return r.items.filter(function(x){return x.count===2&&x.first==='묶음.zip'})[0].id})")
    assert new != tid
    card = '.mcard[data-id="%s"]' % new
    # 받는 사람: 새 비밀번호 → ZIP 안 목록
    guest = _ctx(browser, "ko-KR", "phone"); gp = guest.new_page(); gp.on("pageerror", lambda e: errs.append(str(e)))
    gp.goto(base + "/r/" + new); gp.fill("#rPw", "open99"); gp.press("#rPw", "Enter")
    gp.click('.pvbtn:has-text("묶음.zip")'); gp.wait_for_selector('#zpL li:has-text("계약서.txt")'); shot(gp, "zip")
    _axe(gp, "ZIP 목록")
    # 파일 하나 빼기
    op.click(card + ' [data-a="more"]'); op.click('.mlist [data-a="files"]'); op.wait_for_selector("#mfL li"); shot(op, "files")
    op.click('#mfL [data-n="메모.txt"]'); op.wait_for_selector('#mfL li:has-text("메모.txt")', state="detached"); op.wait_for_selector("#mfL li")
    assert op.locator("#mfL button").count() == 0                      # 마지막 하나는 못 뺌
    op.click("#mfX")
    # 여러 개 선택 삭제
    op.click("#mineSelBtn"); assert op.locator("#mineSelDel").is_disabled()
    for e in extra:
        op.click('.mcard[data-id="%s"] .ck' % e)
    assert "2개 선택" in op.locator("#mineSelN").inner_text(); shot(op, "select"); _axe(op, "여러 개 선택")
    op.click("#mineSelDel"); op.wait_for_selector('.mcard[data-id="%s"]' % extra[0], state="detached")
    assert op.locator(card).count() == 1 and not op.locator("#mineSelBar").is_visible()
    # 요청 링크 조건
    op.click("#acctBtn"); op.click("#mReq"); op.fill("#rqT", "졸업 사진"); op.click('#rqK [data-k="photo"]')
    op.fill("#rqG", "원본으로 올려 주세요"); op.check("#rqN"); shot(op, "reqform"); _axe(op, "요청 링크 만들기")
    op.click("#rqNew button[type=submit]"); op.wait_for_selector('.rq-row:has-text("졸업 사진")')
    link = op.evaluate("[].filter.call(document.querySelectorAll('.rq-row'),function(x){return x.textContent.indexOf('졸업')>=0})[0].querySelector('[data-c]').getAttribute('data-c')")
    gp.goto(link); gp.wait_for_selector("#rqGuide:not(.hide)")
    gp.set_input_files("#rqInput", [{"name": "p.png", "mimeType": "image/png", "buffer": _png("#22aa66")}, {"name": "x.txt", "mimeType": "text/plain", "buffer": b"x"}])
    assert gp.locator("#rqFiles li").count() == 1
    gp.click("#rqGo"); gp.wait_for_selector('#toast:has-text("이름을 적어 주세요")'); shot(gp, "reqview")
    gp.fill("#rqName", "이손님"); gp.click("#rqGo"); gp.wait_for_selector("#rqDone:not(.hide)", timeout=15000)
    own.close(); guest.close()
    assert not errs, errs


def test_unstable_network(base, browser):
    """응답 유실·서버 오류·읽을 수 없는 파일·번호 갱신 실패에서도 멈추지 않고, 전송은 하나만 생김"""
    errs = []
    c = browser.new_context(viewport={"width": 390, "height": 800}, locale="ko-KR", service_workers="block"); pg = c.new_page()
    pg.on("pageerror", lambda e: errs.append(str(e))); pg.on("dialog", lambda d: d.accept())
    pg.goto(base + "/auth/kakao/login"); pg.wait_for_selector("#sendReady:not(.hide)")
    before = len(pg.request.get(base + "/api/my").json()["items"])
    n = {"create": 0, "chunk": 0, "done": 0, "pin": 0}

    def create(r):                              # 만들기는 됐는데 응답이 끊김
        n["create"] += 1
        if n["create"] == 1:
            r.fetch(); r.abort(); return
        r.continue_()

    def chunk(r):                               # 첫 두 번은 저장 공간 부족 → 멈추고 버튼, 그 뒤 정상
        n["chunk"] += 1
        if n["chunk"] <= 1:
            r.fulfill(status=507, json={"detail": "서버 저장 공간이 부족합니다."}); return
        r.continue_()

    def done(r):
        n["done"] += 1
        if n["done"] == 1:
            r.fetch(); r.abort(); return
        r.continue_()
    pg.route("**/api/transfers", lambda r: create(r) if r.request.method == "POST" else r.continue_())
    pg.route("**/chunks/*", chunk); pg.route("**/complete", done)
    pg.set_input_files("#fileInput", [{"name": "불안정.txt", "mimeType": "text/plain", "buffer": b"hello" * 2000}])
    pg.wait_for_selector("#sRetry:not(.hide)", timeout=20000)
    assert "저장 공간" in pg.inner_text("#sStatus"); _axe(pg, "업로드 멈춤")
    pg.click("#sRetry"); pg.wait_for_selector("#sAdd:not(.hide)", timeout=20000)
    assert not pg.is_visible("#sRetry") and n["create"] == 2 and n["done"] == 2
    items = pg.request.get(base + "/api/my").json()["items"]
    assert len(items) == before + 1 and items[0]["status"] == "ready"
    # 번호 갱신이 계속 실패해도 서버를 연달아 두드리지 않음
    def pin(r):
        n["pin"] += 1; r.abort()
    pg.route("**/pin", pin); pg.wait_for_function("() => /받지 못했어요/.test(document.querySelector('#sSec').textContent)", timeout=45000)
    pg.wait_for_timeout(4000); assert n["pin"] <= 3, n
    pg.unroute("**/pin"); pg.wait_for_function("() => /초 뒤/.test(document.querySelector('#sSec').textContent)", timeout=20000)
    # 고른 뒤 읽을 수 없게 된 파일: 끝없이 다시 시도하지 않고 알려 줌
    pg.click("#sHome"); pg.wait_for_selector("#sendReady:not(.hide)")
    pg.evaluate("FileReader.prototype.readAsArrayBuffer=function(){var t=this;setTimeout(function(){t.onerror&&t.onerror(new Event('error'))},5)}")
    pg.set_input_files("#fileInput", [{"name": "사라진.txt", "mimeType": "text/plain", "buffer": b"gone"}])
    pg.wait_for_function("() => /읽을 수 없어요/.test(document.querySelector('#sStatus').textContent)", timeout=15000)
    assert not pg.is_visible("#sRetry")
    c.close()
    assert not errs, errs


def test_receive_survives_outage_and_card_resume(base, browser):
    """받는 화면은 서버가 잠깐 끊겨도 목록을 유지. 멈춘 업로드는 내 전송 카드에서 이어 올림. 홈 목록은 실시간으로 바뀜"""
    errs = []
    shot = lambda p, n: os.environ.get("SHOTS") and p.screenshot(path=os.path.join(os.environ["SHOTS"], n + ".png"))
    c = browser.new_context(viewport={"width": 390, "height": 800}, locale="ko-KR", service_workers="block"); pg = c.new_page()
    pg.on("pageerror", lambda e: errs.append(str(e))); pg.on("dialog", lambda d: d.accept())
    pg.goto(base + "/auth/kakao/login"); pg.wait_for_selector("#sendReady:not(.hide)")
    f1 = {"name": "이어받기.txt", "mimeType": "text/plain", "buffer": b"hello" * 3000}
    pg.set_input_files("#fileInput", [f1]); pg.wait_for_selector("#sAdd:not(.hide)", timeout=20000)
    tid = pg.request.get(base + "/api/my").json()["items"][0]["id"]
    # 받는 화면: 3번 연속 502 → 목록 유지 + 안내 → 복구되면 안내 사라짐
    g = browser.new_context(viewport={"width": 390, "height": 800}, locale="ko-KR", service_workers="block").new_page()
    g.on("pageerror", lambda e: errs.append(str(e))); g.goto(base + "/r/" + tid); g.wait_for_selector('#rFiles :text("이어받기.txt")')
    n = [0]

    def bad(r):
        n[0] += 1
        r.fulfill(status=502, body="bad gateway") if n[0] <= 3 else r.continue_()
    g.route("**/api/r/" + tid, bad)
    g.wait_for_selector('#rNote:has-text("다시 확인하는 중")', timeout=20000)
    assert g.locator('#rFiles :text("이어받기.txt")').count() >= 1 and "받을 수 없는" not in g.inner_text("#rTitle"); shot(g, "outage")
    g.wait_for_function("() => !/다시 확인하는 중/.test(document.querySelector('#rNote').textContent)", timeout=20000)
    # 홈: 누가 받으면 새로고침 없이 목록이 바뀜
    pg.goto(base + "/"); card = '.mcard[data-id="%s"]' % tid; pg.wait_for_selector(card); pg.wait_for_timeout(800)
    assert "0번 받음" in pg.inner_text(card)
    g.evaluate("u=>fetch(u).then(r=>r.arrayBuffer())", g.get_attribute('#rFiles a[href^="/d/"]', "href"))
    pg.wait_for_function("s => /1번 받음/.test(document.querySelector(s).textContent)", arg=card, timeout=10000)
    # 업로드 도중 화면을 닫음 → 카드에 멈춤 표시 → 이어서 올리기
    pg.route("**/chunks/*", lambda r: r.abort())
    stopf = os.path.join(tempfile.mkdtemp(), "멈춘파일.txt"); open(stopf, "wb").write(b"stop" * 5000)
    pg.set_input_files("#fileInput", stopf)
    pg.wait_for_selector("#sending:not(.hide)"); pg.wait_for_timeout(500); pg.unroute("**/chunks/*")
    st = next(x for x in pg.request.get(base + "/api/my").json()["items"] if x["first"] == "멈춘파일.txt")
    def stale(r):                                   # 1분 넘게 조용한 것처럼
        d = r.fetch().json(); [x.update(live=False) for x in d["items"] if "live" in x]; r.fulfill(json=d)
    pg.route("**/api/my", stale); pg.goto(base + "/"); sc = '.mcard[data-id="%s"]' % st["id"]; pg.wait_for_selector(sc + ' [data-a="resume"]')
    assert "0%에서 멈춤" in pg.inner_text(sc)
    pg.evaluate("s => document.querySelector(s).scrollIntoView()", sc); shot(pg, "stalled")
    pg.click(sc + ' [data-a="resume"]'); pg.wait_for_selector("#rsGo"); assert "멈춘파일.txt" in pg.inner_text(".rs-n"); _axe(pg, "이어서 올리기"); shot(pg, "resume")
    pg.click("#rsX")
    with pg.expect_file_chooser() as fc:
        pg.click(sc + ' [data-a="resume"]'); pg.click("#rsGo")
    fc.value.set_files([{"name": "다른.txt", "mimeType": "text/plain", "buffer": b"x"}])
    pg.wait_for_selector('#toast:has-text("처음 고른 파일과 달라요")')
    with pg.expect_file_chooser() as fc:
        pg.click(sc + ' [data-a="resume"]'); pg.click("#rsGo")
    fc.value.set_files(stopf); pg.wait_for_selector("#sAdd:not(.hide)", timeout=20000)
    assert pg.request.get(base + "/api/r/" + st["id"]).json()["status"] == "ready"
    c.close(); g.context.close()
    assert not errs, errs


def test_zz_leave_account(base, browser):
    """회원 탈퇴: 확인을 체크해야 눌리고, 탈퇴하면 로그아웃되고 파일이 사라짐. 개인정보처리방침에서도 바로 감"""
    c = _ctx(browser, "ko-KR", "phone"); pg = c.new_page(); errs = []; pg.on("pageerror", lambda e: errs.append(str(e)))
    pg.goto(base + "/auth/kakao/login"); pg.wait_for_selector("#sendReady:not(.hide)")
    pg.goto(base + "/privacy"); pg.click('a[href="/#leave"]'); pg.wait_for_selector("#lvGo")
    assert pg.locator("#lvGo").is_disabled()
    _axe(pg, "탈퇴 시트")
    if os.environ.get("SHOT"):
        pg.wait_for_timeout(400); pg.screenshot(path=os.environ["SHOT"])
    pg.check("#lvCk"); pg.click("#lvGo"); pg.wait_for_selector("text=탈퇴했어요")
    assert pg.evaluate("fetch('/api/my').then(function(r){return r.status})") == 401
    c.close()
    assert not errs, errs
