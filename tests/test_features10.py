"""기능 고도화 10: 파일 요청 링크, 터미널 보내기, 관리자 2단계 인증, 한 기기에서만, HEIC→JPG, 파일 지문, 통계, 답장"""
import asyncio
import hashlib
import io
import time

import pytest
from fastapi.testclient import TestClient

from test_api import upload_all


def _admin(c, **extra):
    return c.post("/api/admin/login", json=dict({"password": "admin-pw"}, **extra))


def _new(mod):
    return TestClient(mod.app)


# ---------------------------------------------------------------- 1) 파일 요청 링크
def test_file_request_flow(user, mod):
    r = user.post("/api/requests", json={"title": "계약서 보내 주세요", "days": 3}).json()
    rid = r["id"]
    assert r["link"].endswith("/u/" + rid)
    assert any(x["id"] == rid for x in user.get("/api/requests").json()["items"])
    with _new(mod) as anon:
        page = anon.get("/u/" + rid)
        assert page.status_code == 200 and "launch-on" not in page.text and rid in page.text
        info = anon.get(f"/api/req/{rid}").json()
        assert info["title"] == "계약서 보내 주세요" and info["owner"]
        data = b"hello request " * 5000
        t = anon.post(f"/api/req/{rid}/transfers", json={"name": "김철수", "note": "보냅니다",
                                                          "files": [{"name": "doc.pdf", "size": len(data)}]}).json()
        h = {"X-SP-Up": t["up"]}
        f = t["files"][0]
        assert anon.put(f"/api/transfers/{t['id']}/files/{f['id']}/chunks/0", content=data, headers=h).status_code == 200
        # 토큰 없이·틀린 토큰은 거절
        assert anon.put(f"/api/transfers/{t['id']}/files/{f['id']}/chunks/0", content=data).status_code == 401
        assert anon.put(f"/api/transfers/{t['id']}/files/{f['id']}/chunks/0", content=data, headers={"X-SP-Up": "x" * 40}).status_code == 403
        assert anon.post(f"/api/transfers/{t['id']}/complete", headers=h).status_code == 200
        # 다 올린 뒤에는 같은 토큰으로 더 못 씀
        assert anon.put(f"/api/transfers/{t['id']}/files/{f['id']}/chunks/0", content=data, headers=h).status_code == 403
    items = user.get("/api/my").json()["items"]
    mine = [x for x in items if x["id"] == t["id"]][0]
    assert mine["from_name"] == "김철수" and mine["via_req"]
    assert user.get(f"/d/{t['id']}/{f['id']}").content == data          # 요청한 사람은 본인 전송처럼 받음
    assert [x for x in user.get("/api/requests").json()["items"] if x["id"] == rid][0]["uploads"] == 1
    assert user.get("/api/my/stats").json()["inbox"] >= 1
    assert user.delete(f"/api/requests/{rid}").json() == {"ok": True}
    with _new(mod) as anon:
        assert anon.get(f"/api/req/{rid}").status_code == 404
        assert anon.post(f"/api/req/{rid}/transfers", json={"files": [{"name": "a", "size": 1}]}).status_code == 404


# ---------------------------------------------------------------- 2) 터미널에서 보내기
def test_cli_upload(user, mod):
    assert user.get("/api/me/token").json()["has"] is False
    tok = user.post("/api/me/token").json()["token"]
    assert tok.startswith("sp_") and user.get("/api/me/token").json()["has"]
    data = b"cli-bytes" * 1000
    with _new(mod) as anon:
        r = anon.put("/api/cli/report%20v2.txt", content=data, headers={"Authorization": "Bearer " + tok})
        assert r.status_code == 200 and "번호" in r.text and "/r/" in r.text, r.text
        j = anon.put("/api/cli/a.bin", content=b"x" * 10, headers={"Authorization": "Bearer " + tok, "Accept": "application/json"}).json()
        assert len(j["pin"]) == 6 and j["sha256"] == hashlib.sha256(b"x" * 10).hexdigest()
        assert anon.post("/api/redeem", json={"pin": j["pin"]}).json()["id"] == j["id"]
        assert anon.put("/api/cli/a.bin", content=b"x", headers={"Authorization": "Bearer sp_wrong"}).status_code == 401
        assert anon.put("/api/cli/a.bin", content=b"", headers={"Authorization": "Bearer " + tok}).status_code == 413
    name = [x for x in user.get("/api/my").json()["items"] if x["first"] == "report v2.txt"]
    assert name and name[0]["total"] == len(data)
    user.delete("/api/me/token")
    with _new(mod) as anon:
        assert anon.put("/api/cli/a.bin", content=b"x", headers={"Authorization": "Bearer " + tok}).status_code == 401


# ---------------------------------------------------------------- 3) 관리자 2단계 인증
def test_admin_totp(mod):
    with _new(mod) as c:
        assert _admin(c).status_code == 200
        s = c.post("/api/admin/totp/setup").json()
        assert s["uri"].startswith("otpauth://totp/SendPic") and "<svg" in s["qr"]
        assert c.post("/api/admin/totp/enable", json={"code": "000000"}).status_code == 400
        now = int(time.time() // 30)
        assert c.post("/api/admin/totp/enable", json={"code": mod.totp_at(s["secret"], now)}).json() == {"ok": True}
        sec = {x["id"]: x for x in c.get("/api/admin/security").json()["items"]}
        assert sec["totp"]["level"] == "ok"
    try:
        with _new(mod) as c:
            r = _admin(c)
            assert r.status_code == 401 and r.headers.get("x-sp-otp") == "1"
            assert _admin(c, otp="123456").status_code == 403
            mod._fails.clear(); mod._locks.clear()
            nxt = mod.totp_at(s["secret"], now + 1)
            assert _admin(c, otp=nxt).status_code == 200
            assert _admin(c, otp=nxt).status_code == 403             # 같은 코드는 다시 못 씀
            mod._fails.clear(); mod._locks.clear()
    finally:
        with _new(mod) as c:   # 끄기 (다른 테스트를 위해): 비밀번호 로그인만으로 들어갈 수 없으므로 DB 에서
            mod._totp_put({})
    # RFC 6238 시험 벡터 (SHA1, 비밀값 "12345678901234567890", T=59 → 287082)
    import base64
    k = base64.b32encode(b"12345678901234567890").decode()
    assert mod.totp_at(k, 59 // 30) == "287082"


# ---------------------------------------------------------------- 4) 한 기기에서만
def test_one_device(user, mod):
    data = b"only-one" * 100
    t = user.post("/api/transfers", json={"one_device": True, "files": [{"name": "a.txt", "size": len(data)}]}).json()
    upload_all(user, t, [data])
    fid = t["files"][0]["id"]
    with _new(mod) as a, _new(mod) as b:
        assert a.get(f"/api/r/{t['id']}").json()["one_device"] is True
        assert a.get(f"/d/{t['id']}/{fid}").content == data
        assert b.get(f"/api/r/{t['id']}").status_code == 403             # 다른 기기
        assert b.get(f"/d/{t['id']}/{fid}").status_code == 403
        assert a.get(f"/d/{t['id']}/{fid}").status_code == 200           # 처음 기기는 계속
    assert user.get(f"/d/{t['id']}/{fid}").status_code == 200           # 보낸 사람 본인은 늘


# ---------------------------------------------------------------- 5) HEIC → JPG, 6) 지문
def test_heic_to_jpg_and_sha(user, mod, anon):
    if not mod.HEIF_OK:
        pytest.skip("pillow-heif 없음")
    from PIL import Image
    b = io.BytesIO(); Image.new("RGB", (64, 48), "#3346e8").save(b, format="HEIF"); heic = b.getvalue()
    t = user.post("/api/transfers", json={"files": [{"name": "IMG_0001.HEIC", "size": len(heic)}]}).json()
    upload_all(user, t, [heic])
    fid = t["files"][0]["id"]
    asyncio.run(mod.hash_once(10))
    f = anon.get(f"/api/r/{t['id']}").json()["files"][0]
    assert f["jpg"] is True and f["sha256"] == hashlib.sha256(heic).hexdigest()
    r = anon.get(f"/d/{t['id']}/{fid}/jpg")
    assert r.status_code == 200 and r.content[:3] == b"\xff\xd8\xff" and "IMG_0001.jpg" in r.headers["content-disposition"]
    with Image.open(io.BytesIO(r.content)) as im:
        assert im.size == (64, 48)
    assert anon.get(f"/d/{t['id']}/{fid}/jpg").status_code == 200


# ---------------------------------------------------------------- 7) 통계
def test_my_stats(user, mod):
    before = user.get("/api/my/stats").json()
    data = b"s" * 1234
    t = user.post("/api/transfers", json={"files": [{"name": "s.bin", "size": len(data)}]}).json()
    upload_all(user, t, [data])
    with _new(mod) as anon:
        anon.get(f"/d/{t['id']}/{t['files'][0]['id']}")
    after = user.get("/api/my/stats").json()
    assert after["sent"] == before["sent"] + 1 and after["bytes"] == before["bytes"] + len(data)
    assert after["got"] == before["got"] + 1 and after["active"] >= 1 and after["quota"] == mod.USER_QUOTA


# ---------------------------------------------------------------- 10) 답장
def test_reply(user, mod):
    t = user.post("/api/transfers", json={"text": "안녕"}).json()
    assert user.post(f"/api/r/{t['id']}/reply", json={"text": "자기 답장"}).status_code == 400   # 본인 불가
    with _new(mod) as anon:
        assert anon.post(f"/api/r/{t['id']}/reply", json={"text": ""}).status_code == 400
        assert anon.post(f"/api/r/{t['id']}/reply", json={"text": "x" * 101}).status_code == 400
        assert anon.post(f"/api/r/{t['id']}/reply", json={"text": "잘 받았어요 👍"}).json() == {"ok": True}
        for _ in range(2):
            anon.post(f"/api/r/{t['id']}/reply", json={"text": "또"})
        assert anon.post(f"/api/r/{t['id']}/reply", json={"text": "또"}).status_code == 429   # 시간당 3번
    mine = [x for x in user.get("/api/my").json()["items"] if x["id"] == t["id"]][0]
    assert mine["replies"][-1]["text"] == "잘 받았어요 👍"
    ev = user.get(f"/api/transfers/{t['id']}/events").json()["events"]
    assert any(e["kind"] == "reply" for e in ev)


# ---------------------------------------------------------------- 터미널: 큰 파일·여러 파일 (조각 업로드) + 관리자 끊기
def test_cli_chunked_and_admin_revoke(user, mod):
    tok = user.post("/api/me/token").json()["token"]
    H = {"Authorization": "Bearer " + tok}
    cs = mod.CHUNK_SIZE
    a, b = b"A" * (cs + 123), b"hello"
    with _new(mod) as c:
        assert c.post("/api/cli/begin", content="5\tx.txt\n").status_code == 401
        plan = c.post("/api/cli/begin", content=f"{len(a)}\tbig.bin\n{len(b)}\tnote.txt\n", headers=H).text.split("\n")
        _, tid, got_cs = plan[0].split(); fids = [int(l.split()[1]) for l in plan[1:] if l.startswith("F ")]
        assert int(got_cs) == cs and len(fids) == 2
        assert c.post(f"/api/cli/finish/{tid}", headers=H).status_code == 400          # 아직 다 안 올림
        assert c.put(f"/api/transfers/{tid}/files/{fids[0]}/chunks/0", content=a[:cs], headers=H).status_code == 200
        assert c.put(f"/api/transfers/{tid}/files/{fids[0]}/chunks/1", content=a[cs:], headers=H).status_code == 200
        assert c.put(f"/api/transfers/{tid}/files/{fids[1]}/chunks/0", content=b, headers={"Authorization": "Bearer sp_nope"}).status_code == 401
        assert c.put(f"/api/transfers/{tid}/files/{fids[1]}/chunks/0", content=b, headers=H).status_code == 200
        r = c.post(f"/api/cli/finish/{tid}", headers=H)
        assert r.status_code == 200 and "big.bin 외 1개" in r.text and f"/r/{tid}" in r.text
        assert c.get(f"/d/{tid}/{fids[0]}").content == a
        s = c.get("/sendpic.sh")
        assert s.status_code == 200 and "__BASE__" not in s.text and "/api/cli/begin" in s.text
        # 관리자가 끊으면 토큰·요청 링크 모두 무효
        rid = user.post("/api/requests", json={"title": "x"}).json()["id"]
        assert _admin(c).status_code == 200
        me = [u for u in c.get("/api/admin/users").json()["items"] if u["token"]][0]
        assert me["requests"] >= 1
        assert c.patch(f"/api/admin/users/{me['kakao_id']}", json={"revoke_access": True}).status_code == 200
        assert c.post("/api/cli/begin", content="5\tx.txt\n", headers=H).status_code == 401
        assert c.get(f"/api/req/{rid}").status_code == 404
