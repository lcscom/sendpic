"""끊김·재시도·재시작·동시 요청에서도 파일과 기록이 온전한지"""
import asyncio
import re
import time

import pytest
from fastapi.testclient import TestClient

from test_api import MB, make, upload_all
from test_storage import conf, s3  # noqa: F401


def _status(mod, tid):
    return mod.q("SELECT * FROM transfers WHERE id=?", (tid,), one=True)


def test_stalled_add_keeps_original(user, anon, mod):
    """며칠 전 보낸 전송에 파일을 더하다 멈춰도 원래 파일은 그대로. 멈춘 파일만 6시간 뒤 빠짐"""
    t = make(user, [{"name": "a.txt", "size": 3}]); upload_all(user, t, [b"aaa"]); tid = t["id"]
    now = int(time.time())
    mod.q("UPDATE transfers SET created=?, expires=? WHERE id=?", (now - 3 * 86400, now + 86400, tid))
    add = user.post(f"/api/transfers/{tid}/files", json={"files": [{"name": "b.bin", "size": 2 * MB, "chunk_size": MB}]}).json()
    bid = add["files"][0]["id"]
    user.put(f"/api/transfers/{tid}/files/{bid}/chunks/0", content=b"x" * MB)
    mod.cleanup()
    assert _status(mod, tid)["status"] == "uploading"                              # 올리는 중이면 안 건드림
    assert anon.get(f"/d/{tid}/{t['files'][0]['id']}").content == b"aaa"
    mod.q("UPDATE transfers SET up_at=? WHERE id=?", (now - 7 * 3600, tid)); mod.cleanup()
    r = _status(mod, tid)
    assert r["status"] == "ready" and r["total"] == 3 and not mod.fpath(bid).exists()
    assert anon.get(f"/d/{tid}/{t['files'][0]['id']}").content == b"aaa"


def test_abandoned_first_upload_still_removed(user, mod):
    t = make(user, [{"name": "a.txt", "size": 3}]); old = int(time.time()) - 25 * 3600
    mod.q("UPDATE transfers SET created=?, expires=? WHERE id=?", (old, int(time.time()) + 9999, t["id"])); mod.cleanup()
    assert _status(mod, t["id"]) is None


def test_short_ttl_counts_from_finish(user, mod):
    """1시간 보관인데 올리는 데 50분 걸려도, 다 올린 때부터 1시간. 하루는 넘지 않음"""
    t = make(user, [{"name": "a.txt", "size": 3}], ttl=3600); now = int(time.time())
    mod.q("UPDATE transfers SET created=created-4000, expires=expires-4000, up_at=? WHERE id=?", (now, t["id"])); mod.cleanup()
    assert _status(mod, t["id"])                                                    # 올리는 중에는 지우지 않음
    upload_all(user, t, [b"aaa"]); r = _status(mod, t["id"])
    assert abs(r["expires"] - (now + 3600)) < 5 and r["expires"] <= r["created"] + 86400


def test_lost_responses_are_idempotent(user, mod):
    """만들기·조각·마무리의 응답만 끊겨 같은 요청이 다시 와도 결과는 하나"""
    b = {"files": [{"name": "a.txt", "size": 3}], "cid": "c-123"}
    t1, t2 = user.post("/api/transfers", json=b).json(), user.post("/api/transfers", json=b).json()
    assert t1["id"] == t2["id"] and t1["files"] == t2["files"]
    u = f"/api/transfers/{t1['id']}/files/{t1['files'][0]['id']}/chunks/0"
    assert user.put(u, content=b"aaa").status_code == 200 and user.put(u, content=b"bbb").status_code == 200
    assert mod.fpath(t1["files"][0]["id"]).read_bytes() == b"aaa"                   # 다 받은 파일은 다시 쓰지 않음
    for _ in range(3):
        assert user.post(f"/api/transfers/{t1['id']}/complete").status_code == 200


def test_request_complete_twice(user, anon, mod):
    rid = user.post("/api/requests", json={"title": "x"}).json()["id"]
    t = anon.post(f"/api/req/{rid}/transfers", json={"files": [{"name": "a.txt", "size": 3}]}).json()
    h = {"X-SP-Up": t["up"]}; tid, fid = t["id"], t["files"][0]["id"]
    assert anon.put(f"/api/transfers/{tid}/files/{fid}/chunks/0", content=b"aaa", headers=h).status_code == 200
    assert [anon.post(f"/api/transfers/{tid}/complete", headers=h).status_code for _ in range(3)] == [200] * 3
    assert mod.q("SELECT uploads FROM requests WHERE id=?", (rid,), one=True)["uploads"] == 1
    a = user.post(f"/api/transfers/{tid}/files", json={"files": [{"name": "b.txt", "size": 1}]}).json()   # 주인이 파일을 더해도 알림은 한 번
    user.put(f"/api/transfers/{tid}/files/{a['files'][0]['id']}/chunks/0", content=b"b"); user.post(f"/api/transfers/{tid}/complete")
    assert mod.q("SELECT uploads FROM requests WHERE id=?", (rid,), one=True)["uploads"] == 1


def test_disk_full_and_deleted_midway(user, mod, monkeypatch):
    t = make(user, [{"name": "a.txt", "size": 3}]); fid = t["files"][0]["id"]; u = f"/api/transfers/{t['id']}/files/{fid}/chunks/0"

    def full(*a):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(mod, "_pwrite", full)
    assert user.put(u, content=b"aaa").status_code == 507

    def gone(*a):
        mod.delete_transfer(t["id"])
    monkeypatch.setattr(mod, "_pwrite", gone)
    assert user.put(u, content=b"aaa").status_code == 404
    assert not mod.q("SELECT 1 FROM chunks WHERE fid=?", (fid,)) and not mod.fpath(fid).exists()


def _drain(gen):
    async def go():
        out = b""
        async for d in gen:
            out += d
        return out
    return asyncio.run(go())


def test_cut_stream_is_an_error(user, mod, monkeypatch):
    """올라오는 대로 받다가 전송이 멈추거나 지워지면, 잘린 파일을 정상인 척 끝내지 않음"""
    t = make(user, [{"name": "a.bin", "size": 2 * MB, "chunk_size": MB}]); fid = t["files"][0]["id"]
    user.put(f"/api/transfers/{t['id']}/files/{fid}/chunks/0", content=b"x" * MB)
    monkeypatch.setattr(mod, "FOLLOW_IDLE_SEC", 0.3)
    with pytest.raises(mod.CutOff):
        _drain(mod._follow(fid))
    with pytest.raises(mod.CutOff):
        _drain(mod._zip_iter([("a.bin", fid)]))
    mod.delete_transfer(t["id"])
    with pytest.raises(mod.CutOff):
        _drain(mod._follow(fid))


def test_offload_while_downloading(user, mod, s3):  # noqa: F811
    """받는 중에 서버 사본이 저장소로 옮겨져도 끝까지 받음"""
    assert user.put("/api/storage", json=conf("my-bucket")).status_code == 200
    data = bytes(range(256)) * 12288                                               # 3MB
    t = make(user, [{"name": "a.bin", "size": len(data), "chunk_size": MB}]); upload_all(user, t, [data]); fid = t["files"][0]["id"]

    async def go():
        g = mod._follow(fid); out = await g.__anext__()
        await mod.offload_once()
        assert not mod.fpath(fid).exists()
        async for d in g:
            out += d
        return out
    assert asyncio.run(go()) == data

    async def late():      # 상태를 읽은 직후 옮겨진 경우: 저장소에서 이어 읽음
        real, calls = mod.remote_of_fid, []
        mod.remote_of_fid = lambda x: calls.append(x) or (None if len(calls) == 1 else real(x))
        try:
            return b"".join([d async for d in mod._follow(fid)])
        finally:
            mod.remote_of_fid = real
    assert asyncio.run(late()) == data


def test_scan_resumes_after_restart(user, mod, monkeypatch):
    t = make(user, [{"name": "a.txt", "size": 3}]); upload_all(user, t, [b"aaa"])
    monkeypatch.setattr(mod, "CLAMD", "127.0.0.1:1"); monkeypatch.setattr(mod, "_clamd_scan", lambda p: "stream: OK")
    mod.q("UPDATE transfers SET scan='pending' WHERE id=?", (t["id"],))
    asyncio.run(mod.resume_scans())
    assert _status(mod, t["id"])["scan"] == "clean"


def test_cleanup_survives_one_failure(user, mod, monkeypatch):
    a, b = make(user, [{"name": "a", "size": 1}]), make(user, [{"name": "b", "size": 1}])
    mod.q("UPDATE transfers SET expires=1, created=1 WHERE id IN (?,?)", (a["id"], b["id"]))
    real = mod.delete_transfer
    monkeypatch.setattr(mod, "delete_transfer", lambda x: (_ for _ in ()).throw(OSError("busy")) if x == a["id"] else real(x))
    mod.cleanup()
    assert _status(mod, a["id"]) and not _status(mod, b["id"])
    real(a["id"])


@pytest.fixture(scope="module")
def live():
    """진짜 uvicorn: 연결을 중간에 끊는 상황은 TestClient 로 재현되지 않음"""
    import os, socket, subprocess, sys, tempfile
    from pathlib import Path
    httpx = pytest.importorskip("httpx")
    with socket.socket() as k:
        k.bind(("127.0.0.1", 0)); port = k.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    env = dict(os.environ, SENDPIC_DATA=tempfile.mkdtemp(), SENDPIC_DEV="1", SENDPIC_BASE_URL=base, SENDPIC_MIN_FREE_GB="0", SENDPIC_USER_QUOTA_GB="1")
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app:app", "--port", str(port)], cwd=Path(__file__).parents[1], env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            httpx.get(base + "/healthz"); break
        except httpx.HTTPError:
            time.sleep(0.1)
    c = httpx.Client(base_url=base, timeout=30); c.get("/auth/kakao/login")
    yield c, base
    c.close(); p.kill(); p.wait()


def test_aborted_download_is_not_done(live):
    import httpx
    c, base = live; data = b"0123456789abcdef" * (65536 * 24)                        # 24MB
    t = c.post("/api/transfers", json={"files": [{"name": "b.bin", "size": len(data), "chunk_size": 8 * MB}]}).json(); tid, fid = t["id"], t["files"][0]["id"]
    for k in range(3):
        c.put(f"/api/transfers/{tid}/files/{fid}/chunks/{k}", content=data[k * 8 * MB:(k + 1) * 8 * MB])
    c.post(f"/api/transfers/{tid}/complete")
    states = lambda: sorted(e["state"] for e in c.get(f"/api/transfers/{tid}/events").json()["events"])
    with httpx.Client(base_url=base) as g:
        with g.stream("GET", f"/d/{tid}/{fid}") as r:
            next(r.iter_bytes(65536))
    time.sleep(1); assert states() == ["start"]
    r = httpx.get(f"{base}/d/{tid}/{fid}", headers={"Range": "bytes=65536-"}, timeout=30); time.sleep(0.5)      # 이어받아 끝까지
    assert r.status_code == 206 and r.content == data[65536:] and states() == ["done", "start"]


def test_zip_cut_by_delete_fails(live):
    import threading
    import httpx
    c, base = live
    t = c.post("/api/transfers", json={"files": [{"name": "s.bin", "size": 3 * MB, "chunk_size": MB}]}).json(); tid = t["id"]
    c.put(f"/api/transfers/{tid}/files/{t['files'][0]['id']}/chunks/0", content=b"q" * MB); out = []

    def go():
        try:
            out.append(httpx.get(f"{base}/d/{tid}/all.zip", timeout=30).status_code)
        except httpx.HTTPError:
            out.append("cut")
    th = threading.Thread(target=go); th.start(); time.sleep(1); c.delete(f"/api/transfers/{tid}"); th.join()
    assert out == ["cut"]


BAD = [b"", b"{", b"null", b"[]", b'"x"', b"123", b'{"files":5}', b'{"files":[1]}', b'{"files":[{"name":null,"size":"a"}]}',
       b'{"files":[{"name":"a","size":1,"chunk_size":"x"}]}', b'{"ttl":"x","text":"a","max_downloads":"q"}', b'{"ids":5}', b'{"pin":[1]}',
       b'{"max_downloads":"x","password":5,"note":{}}', b'{"fps":7}', b'{"k":5}', b'{"days":"x","title":5}', b'{"password":{"a":1}}', b"\xff\xfe"]


def test_garbage_input_never_500(mod):
    """모든 쓰기 주소에 깨진 본문을 보내도 서버 오류가 나지 않음"""
    broken = []
    with TestClient(mod.app, raise_server_exceptions=False) as c:
        r = c.get("/auth/kakao/login", follow_redirects=False); c.cookies.set("sp_sess", r.cookies["sp_sess"]); mod._create_hits.clear()
        t = make(c, [{"name": "a.txt", "size": 3}]); upload_all(c, t, [b"abc"])
        rid = c.post("/api/requests", json={"title": "x"}).json()["id"]
        for route in mod.app.routes:
            for m in getattr(route, "methods", None) or []:
                p = route.path
                if m not in ("POST", "PUT", "PATCH") or any(k in p for k in ("me/delete", "update", "logout")):
                    continue
                u = p.replace("{tid}", t["id"]).replace("{fid}", str(t["files"][0]["id"])).replace("{rid}", rid)
                u = re.sub(r"\{[^}]+\}", "1", u)
                broken += [(m, p, b) for b in BAD if c.request(m, u, content=b, headers={"content-type": "application/json"}).status_code >= 500]
        mod.q("DELETE FROM requests WHERE id=?", (rid,))
    mod._fails.clear(); mod._locks.clear()
    assert not broken, broken


def test_disk_reservation(user, mod, monkeypatch):
    """올리는 중인 전송이 앞으로 쓸 양까지 빼고 받음 → 여럿이 동시에 올려도 디스크가 넘치지 않음"""
    base = mod.free_space()
    t = make(user, [{"name": "a.bin", "size": 20 * MB, "chunk_size": MB}])
    due = lambda: mod.q("SELECT SUM(f.size-f.received) s FROM files f JOIN transfers t ON t.id=f.tid WHERE t.id=? AND t.status='uploading'", (t["id"],), one=True)["s"]
    assert due() == 20 * MB and base - mod.free_space() > 15 * MB
    user.put(f"/api/transfers/{t['id']}/files/{t['files'][0]['id']}/chunks/0", content=b"x" * MB); assert due() == 19 * MB
    monkeypatch.setattr(mod, "MIN_FREE", mod.free_space() - 5 * MB)
    assert user.post("/api/transfers", json={"files": [{"name": "b", "size": 9 * MB}]}).status_code == 507
    mod.delete_transfer(t["id"])


def test_corrupt_chunk_not_recorded(user, anon, mod):
    import hashlib
    d = b"k" * (3 * MB); t = make(user, [{"name": "a.bin", "size": len(d), "chunk_size": 4 * MB}]); fid = t["files"][0]["id"]
    u, h = f"/api/transfers/{t['id']}/files/{fid}/chunks/0", {"X-Chunk-SHA256": hashlib.sha256(d).hexdigest()}
    assert user.put(u, content=b"z" * len(d), headers=h).status_code == 422
    assert mod.q("SELECT contig, received FROM files WHERE id=?", (fid,), one=True)["received"] == 0
    assert user.put(u, content=d, headers=h).status_code == 200
    assert user.put(u, content=b"z" * len(d)).status_code == 200                    # 이미 받은 조각은 덮어쓰지 않음
    user.post(f"/api/transfers/{t['id']}/complete"); assert anon.get(f"/d/{t['id']}/{fid}").content == d


def test_resume_from_card(user, mod):
    t = make(user, [{"name": "a.txt", "size": 3, "fp": "fa"}]); upload_all(user, t, [b"aaa"]); tid = t["id"]
    user.post(f"/api/transfers/{tid}/files", json={"files": [{"name": "b.bin", "size": 2 * MB, "chunk_size": MB, "fp": "fb"}]})
    m = next(x for x in user.get("/api/my").json()["items"] if x["id"] == tid)
    assert m["status"] == "uploading" and m["live"] and m["left"] == ["b.bin"]
    r = user.post("/api/transfers/resumable", json={"fps": ["zz"], "tid": tid}).json()
    assert r == {"found": False, "left": ["b.bin"]}
    for body in ({"fps": ["fb", "zz"], "tid": tid}, {"fps": ["fb"]}):                # 다른 파일이 섞여도, 새로 보내기에서 골라도
        r = user.post("/api/transfers/resumable", json=body).json()
        assert r["found"] and r["id"] == tid and [f["fp"] for f in r["files"]] == ["fb"] and r["total"] == 2 * MB
    mod.delete_transfer(tid)


def test_limited_transfer_not_direct(user, mod):
    """받기 횟수를 정한 전송은 기기끼리 직접 보내지 않음 (횟수를 셀 수 없음)"""
    for dl, want in ((0, True), (1, False)):
        t = make(user, [{"name": "a.bin", "size": 5}], max_downloads=dl)
        with user.websocket_connect("/ws?device=PC") as me, TestClient(mod.app) as g:
            me.send_json({"type": "watch", "tid": t["id"]}); me.send_json({"type": "ping"})
            while me.receive_json()["type"] != "pong":
                pass
            with g.websocket_connect(f"/ws?device=iPhone&tid={t['id']}") as w:
                w.send_json({"type": "ping"})
                while w.receive_json()["type"] != "pong":
                    pass
                me.send_json({"type": "ping"}); got = []
                while (m := me.receive_json())["type"] != "pong":
                    got.append(m["type"])
        assert ("waiting" in got) is want, (dl, got)
        mod.delete_transfer(t["id"])
