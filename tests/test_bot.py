"""봇 감지: 자동화 도구 표식, Turnstile 사람 확인(428 → /api/human → 쿠키), adaptive/always/off"""
import pytest

CURL = {"User-Agent": "curl/8.5.0"}
CHROME = {"User-Agent": "Mozilla/5.0 (Linux; Android 10; Pixel) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Mobile Safari/537.36"}


@pytest.fixture()
def bot(mod, monkeypatch):
    """UA 검사를 켜고(테스트는 DEV 라 꺼져 있음) 설정을 원래대로 돌려놓음"""
    monkeypatch.setattr(mod, "BOT_UA_CHECK", True)
    keep = {k: mod._settings.get(k) for k in ("bot_mode", "turnstile_site_key", "turnstile_secret", "block_automation")}
    mod._fails.clear(); mod._locks.clear(); mod._gfails.clear(); mod._surge.update(on=False)
    yield mod
    for k, v in keep.items():
        if v is None:
            mod._settings.pop(k, None)
        else:
            mod._settings[k] = v
    mod._fails.clear(); mod._locks.clear(); mod._gfails.clear()


def _keys(mod):
    mod._settings.update(turnstile_site_key="0x4AAAAAAAsitekey", turnstile_secret="0x4AAAAAAAsecret")


def test_automation_blocked_without_turnstile(anon, bot):
    assert anon.post("/api/redeem", json={"pin": "000000"}, headers=CURL).status_code == 403
    assert anon.post("/api/redeem", json={"pin": "000000"}, headers=CHROME).status_code == 404     # 사람: 평소대로
    assert anon.post("/api/redeem", json={"pin": "000000"}, headers=dict(CHROME, **{"X-SP-Auto": "1"})).status_code == 403   # webdriver
    assert anon.post("/api/redeem", json={"pin": "000000"}, headers={"User-Agent": ""}).status_code == 403
    bot._settings["block_automation"] = False
    assert anon.post("/api/redeem", json={"pin": "000000"}, headers=CURL).status_code == 404
    bot._settings["block_automation"] = True
    bot._settings["bot_mode"] = "off"
    assert anon.post("/api/redeem", json={"pin": "000000"}, headers=CURL).status_code == 404


def test_turnstile_challenge_then_cookie(anon, bot, monkeypatch):
    _keys(bot)
    calls = []

    def fake(token, ip):
        calls.append((token, ip))
        return {"success": token == "good", "hostname": "testserver"}
    monkeypatch.setattr(bot, "verify_turnstile", fake)
    r = anon.post("/api/redeem", json={"pin": "000000"}, headers=CURL)
    assert r.status_code == 428 and r.headers["x-sp-challenge"] == "0x4AAAAAAAsitekey"
    assert anon.post("/api/human", json={"token": "bad"}).status_code == 403
    r = anon.post("/api/human", json={"token": "good"})
    assert r.status_code == 200 and "sp_human" in r.cookies
    anon.cookies.set("sp_human", r.cookies["sp_human"])
    assert anon.post("/api/redeem", json={"pin": "000000"}, headers=CURL).status_code == 404       # 통과 뒤엔 다시 묻지 않음
    assert calls[-1] == ("good", "testclient")
    # 다른 사이트 이름으로 발급된 토큰은 거절
    monkeypatch.setattr(bot, "verify_turnstile", lambda t, ip: {"success": True, "hostname": "evil.example"})
    monkeypatch.setattr(bot, "DEV_INSECURE", False)
    assert anon.post("/api/human", json={"token": "x"}).status_code == 403


def test_adaptive_after_failures_and_always(anon, bot, monkeypatch):
    _keys(bot)
    for _ in range(3):
        assert anon.post("/api/redeem", json={"pin": "000000"}, headers=CHROME).status_code == 404
    assert anon.post("/api/redeem", json={"pin": "000000"}, headers=CHROME).status_code == 428     # 3번 틀린 뒤엔 확인
    bot._fails.clear()
    assert anon.post("/api/redeem", json={"pin": "000000"}, headers=CHROME).status_code == 404
    bot._settings["bot_mode"] = "always"
    assert anon.post("/api/redeem", json={"pin": "000000"}, headers=CHROME).status_code == 428
    assert anon.post("/api/admin/login", json={"password": "x"}, headers=CHROME).status_code == 428
    # QR 링크는 받기 화면으로 넘겨 확인 뒤 이어서
    r = anon.get("/123456", headers=CHROME, follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/?p=123456"


def test_human_endpoint_needs_keys(anon, bot):
    bot._settings.update(turnstile_site_key="", turnstile_secret="")
    assert anon.post("/api/human", json={"token": "x"}).status_code == 400


def test_security_card_shows_bot(anon, bot):
    assert anon.post("/api/admin/login", json={"password": "admin-pw"}, headers=CHROME).status_code == 200
    items = {x["id"]: x for x in anon.get("/api/admin/security").json()["items"]}
    assert items["bot"]["level"] == "warn" and "Turnstile 키 없음" in items["bot"]["detail"]
    _keys(bot)
    items = {x["id"]: x for x in anon.get("/api/admin/security").json()["items"]}
    assert items["bot"]["level"] == "ok"
