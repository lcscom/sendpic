"""보안 진단 보고서(2026-12-20) F1~F7 조치 확인"""
import csv
import io
import os
import re
import subprocess
import sys
from pathlib import Path


def _admin(c):
    assert c.post("/api/admin/login", json={"password": "admin-pw"}).status_code == 200


# F1 — HTML 응답은 요청마다 새 nonce 를 쓰는 script-src, 모든 <script> 에 같은 nonce
def test_f1_csp_nonce_on_every_page(anon):
    seen = set()
    for path in ("/", "/admin", "/privacy", "/"):
        r = anon.get(path)
        csp = r.headers["content-security-policy"]
        m = re.search(r"script-src 'nonce-([A-Za-z0-9_-]+)' 'strict-dynamic'", csp)
        assert m, csp
        assert "script-src-attr 'none'" in csp and "object-src 'none'" in csp and "base-uri 'self'" in csp
        n = m.group(1)
        seen.add(n)
        tags = re.findall(r"<script\b[^>]*>", r.text)
        assert (tags or path == "/privacy") and all(f'nonce="{n}"' in t for t in tags), (path, tags)
        assert not re.search(r"\son[a-z]+\s*=", re.sub(r"<script\b.*?</script>", "", r.text, flags=re.S)), path  # 인라인 핸들러 없음
    assert len(seen) == 4      # 요청마다 다름
    # JSON API 에는 script-src 를 붙이지 않음 (서비스 워커 등 영향 없음), 공통 정책은 유지
    h = anon.get("/healthz").headers["content-security-policy"]
    assert "script-src" not in h and "frame-ancestors 'self'" in h


def test_f1_no_inline_handlers_in_js():
    root = Path(__file__).resolve().parents[1] / "static"
    for f in ("app.js", "admin.js"):
        src = (root / f).read_text(encoding="utf-8")
        assert not re.search(r"""[\s'"]on(error|load|click|change|input|submit)=\\?['"]""", src), f


# F5 — 인라인 설정 JSON 은 </script> 로 벗어날 수 없음
def test_f5_config_json_sealed(anon, mod):
    _admin(anon)
    evil = "</script><script>alert(1)</script><!--"
    assert anon.put("/api/admin/settings", json={"values": {"kakao_js_key": evil}}).status_code == 200
    try:
        body = anon.get("/").text
        assert "<script>alert(1)" not in body and "</script><script>alert" not in body
        assert "\\u003c/script\\u003e\\u003cscript\\u003ealert(1)" in body
        assert mod.script_json({"a": "\u2028<&>"}) == '{"a": "\\u2028\\u003c\\u0026\\u003e"}'
    finally:
        anon.put("/api/admin/settings", json={"values": {"kakao_js_key": ""}})


# F2 — CSV 내보내기의 수식 시작 글자 중화
def test_f2_csv_formula_neutralized(anon, mod, user):
    assert mod.csv_cell("=HYPERLINK(\"http://x\",\"a\")").startswith("'=")
    for v in ("+1", "-1+2", "@SUM(A1)", "\t=1", "\r=1", "＝1"):
        assert mod.csv_cell(v).startswith("'"), v
    assert mod.csv_cell("hello") == "hello" and mod.csv_cell(-5) == -5 and mod.csv_cell("a=b") == "a=b"
    uid = mod.q("SELECT kakao_id FROM users ORDER BY last_login DESC LIMIT 1", one=True)["kakao_id"]
    mod.q("UPDATE users SET nickname=? WHERE kakao_id=?", ("=cmd|' /C calc'!A0", uid))
    _admin(anon)
    rows = list(csv.reader(io.StringIO(anon.get("/api/admin/export/users.csv").content.decode("utf-8-sig"))))
    nick = [r[1] for r in rows if r[0] == uid][0]
    assert nick == "'=cmd|' /C calc'!A0"


# F3 — 여러 IP 에서 분산 대입하면 급증으로 보고 IP 당 3번으로 줄이고 관리자에게 경고
def test_f3_global_pin_surge(anon, mod):
    from fastapi import HTTPException
    mod._gfails.clear(); mod._fails.clear(); mod._locks.clear(); mod._surge.update(on=False, since=0, peak=0)
    old = mod._settings.get("pin_surge")
    mod._settings["pin_surge"] = 20
    try:
        for i in range(20):                               # IP 20개에서 1번씩 — IP별 한도(15)에는 안 걸림
            try:
                mod.redeem_pin("000000", f"10.0.{i}.1")
            except HTTPException as e:
                assert e.status_code == 404
        ip = "10.9.9.9"
        codes = []
        for _ in range(4):
            try:
                mod.redeem_pin("000000", ip)
            except HTTPException as e:
                codes.append(e.status_code)
        assert codes == [404, 404, 404, 429]               # 급증 중에는 3번 틀리면 잠금
        assert mod._surge["on"]
        assert any(r["action"] == "번호 실패 급증" for r in mod.q("SELECT action FROM audit"))
        _admin(anon)
        live = anon.get("/api/admin/live").json()["pin_surge"]
        assert live["on"] and live["now"] >= 20
        sec = {x["id"]: x for x in anon.get("/api/admin/security").json()["items"]}
        assert sec["pin"]["level"] == "bad"
    finally:
        mod._gfails.clear(); mod._fails.clear(); mod._locks.clear(); mod._surge.update(on=False)
        if old is None:
            mod._settings.pop("pin_surge", None)
        else:
            mod._settings["pin_surge"] = old


# F4 — 같은 공인 IP 기기가 많으면(공유 IP) 주변 기기 목록을 숨기고 신호도 막음
def test_f4_nearby_hidden_on_crowded_ip(anon, mod):
    old = mod._settings.get("nearby_max")
    try:
        mod._settings["nearby_max"] = 2
        with anon.websocket_connect("/ws") as a, anon.websocket_connect("/ws") as b:
            ida = a.receive_json()["id"]; a.receive_json()
            b.receive_json()
            pb = b.receive_json(); pa = a.receive_json()
            assert pb["state"] == "on" and [p["id"] for p in pb["peers"]] == [ida]
            with anon.websocket_connect("/ws") as c:      # 3대째 → 공유 IP 로 봄
                c.receive_json()
                for w in (a, b, c):
                    m = w.receive_json()
                    while m.get("type") != "peers":
                        m = w.receive_json()
                    assert m["state"] == "crowded" and m["peers"] == []
                assert not mod.room_open(mod.room_of("testclient"))
        mod._settings["nearby_max"] = 0
        with anon.websocket_connect("/ws") as a:
            a.receive_json()
            assert a.receive_json()["state"] == "off"
    finally:
        if old is None:
            mod._settings.pop("nearby_max", None)
        else:
            mod._settings["nearby_max"] = old


# F6 — 승인 모드 파일과 상태, 업데이트 스크립트의 서명 확인·승인 분기
def test_f6_update_approval_mode(anon, mod):
    _admin(anon)
    anon.put("/api/admin/settings", json={"values": {"update_approval": True}})
    assert (mod.DATA_DIR / "autoupdate.approve").exists()
    u = anon.get("/api/admin/update").json()
    assert u["approval"] is True and u["signed"] is False
    sec = {x["id"]: x for x in anon.get("/api/admin/security").json()["items"]}
    assert sec["update"]["level"] == "ok" and "승인" in sec["update"]["detail"]
    anon.put("/api/admin/settings", json={"values": {"update_approval": False}})
    assert not (mod.DATA_DIR / "autoupdate.approve").exists()
    sec = {x["id"]: x for x in anon.get("/api/admin/security").json()["items"]}
    assert sec["update"]["level"] == "warn"        # 자동 설치 + 서명 확인 없음


def test_f6_updater_script_has_guards():
    src = (Path(__file__).resolve().parents[1] / "install.sh").read_text(encoding="utf-8")
    body = src[src.index("cat > /usr/local/bin/sendpic-update"):src.index("chmod 755 /usr/local/bin/sendpic-update")]
    i_verify, i_approve, i_reset = body.index("verify-commit"), body.index("autoupdate.approve"), body.index('reset -q --hard origin/main')
    assert i_verify < i_reset and i_approve < i_reset    # 서명 확인·승인 분기가 새 코드 설치보다 먼저
    assert "allowed_signers" in body and "status blocked" in body and "status available" in body


# F7 — 비밀 키 파일 유지, 운영 주소에서는 DEV 로그인 꺼짐
def _run(code, env):
    root = Path(__file__).resolve().parents[1]
    e = {k: v for k, v in os.environ.items() if not k.startswith("SENDPIC_")}
    e.update(env)
    return subprocess.run([sys.executable, "-c", code], cwd=root, env=e, capture_output=True, text=True, timeout=60)


def test_f7_secret_persisted_and_dev_guard(tmp_path):
    env = {"SENDPIC_DATA": str(tmp_path), "SENDPIC_BASE_URL": "https://s.example.com", "SENDPIC_DEV": "1"}
    code = "import app; print(app.SECRET.decode(), app.SECRET_FROM, app.DEV_INSECURE)"
    r1 = _run(code, env); r2 = _run(code, env)
    assert r1.returncode == 0, r1.stderr
    s1, src, dev = r1.stdout.split()[-3:]
    assert src == "file" and dev == "False" and len(s1) == 64
    assert r2.stdout.split()[-3] == s1                         # 재시작해도 같은 키
    assert oct((tmp_path / ".secret").stat().st_mode & 0o777) == "0o600"
    assert "개발용 로그인을 끕니다" in r1.stdout
    r3 = _run(code, dict(env, SENDPIC_BASE_URL="http://127.0.0.1:8000", SENDPIC_SECRET="x" * 40))
    assert r3.stdout.split()[-2:] == ["env", "True"]


def test_security_card_requires_admin(anon):
    anon.cookies.clear()
    assert anon.get("/api/admin/security").status_code in (401, 403)
