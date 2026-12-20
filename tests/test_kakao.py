"""카카오 로그인: 관리자에서 바꾼 키·사이트 주소가 바로 반영, 오류 코드 기록·점검 API"""
import io
import json
import urllib.error

import pytest

from test_push import EP  # noqa: F401  (같은 conftest 사용)


def _admin(anon):
    assert anon.post("/api/admin/login", json={"password": "admin-pw"}).status_code == 200


class _Resp:
    def __init__(self, body): self.b = json.dumps(body).encode()
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self): return self.b


def _http_err(url, code, body):
    return urllib.error.HTTPError(url, code, "err", {}, io.BytesIO(json.dumps(body).encode()))


@pytest.fixture()
def kakao(anon, mod, monkeypatch):
    """관리자 화면에서 키와 사이트 주소를 넣은 상태 (테스트 끝나면 되돌림)"""
    _admin(anon)
    r = anon.put("/api/admin/settings", json={"values": {"kakao_rest_key": "rest-key-123456789", "kakao_client_secret": "sec-abcdefgh1234",
                                                        "site_url": "https://files.example.com/"}})
    assert r.status_code == 200, r.text
    yield monkeypatch
    anon.put("/api/admin/settings", json={"reset": ["kakao_rest_key", "kakao_client_secret", "site_url"]})
    mod.q("DELETE FROM settings WHERE key='_kakao_last'")


def test_admin_settings_apply_to_login(anon, mod, kakao):
    # 저장 즉시: 로그인 시작 주소에 새 키와 새 Redirect URI
    r = anon.get("/auth/kakao/login", follow_redirects=False)
    loc = r.headers["location"]
    assert r.status_code == 302 and "client_id=rest-key-123456789" in loc
    assert "redirect_uri=https%3A%2F%2Ffiles.example.com%2Fauth%2Fkakao%2Fcallback" in loc
    s = anon.get("/api/admin/settings").json()
    assert s["redirect_uri"] == "https://files.example.com/auth/kakao/callback" and s["site"] == "https://files.example.com"
    # 받기 링크도 새 주소
    assert mod.BASE_URL == "https://files.example.com"


def test_site_url_validation(anon, kakao):
    for bad in ("files.example.com", "https://x.com/path", "javascript:alert(1)", "https://a b.com"):
        assert anon.put("/api/admin/settings", json={"values": {"site_url": bad}}).status_code == 400, bad


def test_callback_records_kakao_error(anon, mod, kakao):
    sent = {}

    def fake(rq, timeout=0):
        sent["data"] = rq.data.decode()
        raise _http_err(rq.full_url, 401, {"error": "invalid_client", "error_description": "Bad client credentials", "error_code": "KOE010"})
    kakao.setattr(mod.urllib.request, "urlopen", fake)
    r = anon.get("/auth/kakao/login", follow_redirects=False)
    state_cookie = r.cookies.get("sp_state")
    state = mod.read_cookie(state_cookie.strip('"')).split("|")[0]
    anon.cookies.set("sp_state", state_cookie)
    r = anon.get(f"/auth/kakao/callback?code=abc&state={state}", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "/?e=login&c=KOE010"
    assert "client_secret=sec-abcdefgh1234" in sent["data"] and "client_id=rest-key-123456789" in sent["data"]
    last = anon.get("/api/admin/settings").json()["kakao_last"]
    assert last["code"] == "KOE010" and last["stage"] == "token" and "Client Secret" in last["advice"]


def test_callback_state_and_authorize_errors(anon, mod, kakao):
    r = anon.get("/auth/kakao/callback?code=abc&state=nope", follow_redirects=False)
    assert r.headers["location"] == "/?e=login&c=state"
    assert anon.get("/api/admin/settings").json()["kakao_last"]["stage"] == "state"
    r = anon.get("/auth/kakao/callback?error=access_denied&error_description=User%20denied", follow_redirects=False)
    assert r.headers["location"] == "/?e=login&c=access_denied"


@pytest.mark.parametrize("code,ok", [("KOE320", True), ("KOE010", False), ("KOE101", False)])
def test_kakao_check(anon, mod, kakao, code, ok):
    kakao.setattr(mod.urllib.request, "urlopen", lambda rq, timeout=0: (_ for _ in ()).throw(_http_err(rq.full_url, 400, {"error_code": code, "error_description": "x"})))
    r = anon.post("/api/admin/kakao/check").json()
    assert r["ok"] is ok and r["code"] == code and r["advice"]


def test_kakao_check_needs_admin(user, anon):
    anon.cookies.clear()
    assert anon.post("/api/admin/kakao/check").status_code in (401, 403)


def test_update_api(anon, mod):
    """관리자 업데이트: 상태 읽기, '지금 업데이트' 요청 파일, 자동 업데이트 끄기 파일"""
    _admin(anon)
    (mod.DATA_DIR / "update.json").write_text(json.dumps({"checked_at": 1, "mode": "auto", "result": "up_to_date", "message": "최신 버전이에요",
                                                          "current": "abc1234", "latest": "abc1234"}))
    u = anon.get("/api/admin/update").json()
    assert u["agent"] and u["status"]["result"] == "up_to_date" and u["auto"] is True and not u["pending"]
    assert anon.post("/api/admin/update").json() == {"ok": True}
    assert (mod.DATA_DIR / "update.request").exists() and anon.get("/api/admin/update").json()["pending"]
    anon.put("/api/admin/settings", json={"values": {"auto_update": False}})
    assert (mod.DATA_DIR / "autoupdate.off").exists()
    anon.put("/api/admin/settings", json={"values": {"auto_update": True}})
    assert not (mod.DATA_DIR / "autoupdate.off").exists()
    (mod.DATA_DIR / "update.request").unlink()
    anon.cookies.clear()
    assert anon.post("/api/admin/update").status_code in (401, 403)
