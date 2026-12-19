"""SendPic API 자동 테스트 — pytest -q"""
import io
import random
import zipfile

import pytest

MB = 1024 * 1024


def make(user, files, **kw):
    body = {"files": files}
    body.update(kw)
    r = user.post("/api/transfers", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def upload_all(user, t, blobs):
    for f, data in zip(t["files"], blobs):
        cs = f["chunk_size"]
        idxs = list(range(-(-len(data) // cs)))
        random.shuffle(idxs)                                    # 순서 무관 병렬 업로드
        for i in idxs:
            r = user.put(f"/api/transfers/{t['id']}/files/{f['id']}/chunks/{i}", content=data[i * cs:(i + 1) * cs])
            assert r.status_code == 200, r.text
    assert user.post(f"/api/transfers/{t['id']}/complete").status_code == 200


def test_health_and_pages(anon):
    assert anon.get("/healthz").json() == {"ok": True}
    html = anon.get("/").text
    assert "SendPic" in html and 'property="og:image"' in html and "__CONFIG__" not in html


def test_upload_requires_login(anon):
    assert anon.post("/api/transfers", json={"files": [{"name": "a", "size": 1}]}).status_code == 401


def test_parallel_upload_pin_and_download(user, anon):
    data = random.randbytes(int(2.5 * MB))
    t = make(user, [{"name": "big.bin", "size": len(data), "chunk_size": MB, "fp": "x1"}])
    assert len(t["pin"]) == 6
    upload_all(user, t, [data])
    rid = anon.post("/api/redeem", json={"pin": t["pin"]}).json()["id"]
    assert rid == t["id"]
    fid = t["files"][0]["id"]
    assert anon.get(f"/d/{rid}/{fid}").content == data
    r = anon.get(f"/d/{rid}/{fid}", headers={"Range": "bytes=10-19"})
    assert r.status_code == 206 and r.content == data[10:20]


def test_wrong_chunk_size_rejected(user):
    t = make(user, [{"name": "a.bin", "size": 3 * MB, "chunk_size": MB}])
    r = user.put(f"/api/transfers/{t['id']}/files/{t['files'][0]['id']}/chunks/0", content=b"x")
    assert r.status_code == 400


def test_select_zip_and_download_limit(user, anon):
    blobs = [b"a" * 1000, b"b" * 2000, b"c" * 3000]
    t = make(user, [{"name": n, "size": len(b), "chunk_size": MB} for n, b in zip(("a.txt", "b.txt", "c.txt"), blobs)],
             max_downloads=1)
    upload_all(user, t, blobs)
    ids = [f["id"] for f in t["files"]]
    z = zipfile.ZipFile(io.BytesIO(anon.get(f"/d/{t['id']}/all.zip?ids={ids[0]},{ids[2]}").content))
    assert z.namelist() == ["a.txt", "c.txt"]
    # 1회 제한: 이미 받은 a, c 는 빠지고 b 만 남음
    z = zipfile.ZipFile(io.BytesIO(anon.get(f"/d/{t['id']}/all.zip").content))
    assert z.namelist() == ["b.txt"]
    assert anon.get(f"/d/{t['id']}/{ids[0]}").status_code == 410
    assert anon.get(f"/p/{t['id']}/{ids[1]}").status_code == 403    # 횟수 제한 파일은 미리보기 불가


def test_folder_paths_are_sanitized(user, anon):
    t = make(user, [{"name": "x.txt", "size": 1, "path": "../../etc/x.txt", "chunk_size": MB},
                    {"name": "y.txt", "size": 1, "path": "사진/여행/y.txt", "chunk_size": MB}])
    upload_all(user, t, [b"x", b"y"])
    z = zipfile.ZipFile(io.BytesIO(anon.get(f"/d/{t['id']}/all.zip").content))
    assert z.namelist() == ["etc/x.txt", "사진/여행/y.txt"]


def test_text_transfer(user, anon):
    t = user.post("/api/transfers", json={"text": "안녕 https://example.com", "max_downloads": 1}).json()
    assert anon.get(f"/api/r/{t['id']}").json()["kind"] == "text"
    assert anon.post(f"/api/r/{t['id']}/text").json()["text"].startswith("안녕")
    assert anon.post(f"/api/r/{t['id']}/text").status_code == 410
    ev = user.get(f"/api/transfers/{t['id']}/events").json()["events"]
    assert ev and ev[0]["kind"] == "text" and ev[0]["state"] == "done"


def test_resume_lookup(user):
    t = make(user, [{"name": "r.bin", "size": 2 * MB, "chunk_size": MB, "fp": "resume-fp"}])
    user.put(f"/api/transfers/{t['id']}/files/{t['files'][0]['id']}/chunks/1", content=b"z" * MB)
    r = user.post("/api/transfers/resumable", json={"fps": ["resume-fp"]}).json()
    assert r["found"] and r["id"] == t["id"] and r["files"][0]["chunks"] == [1]
    assert not user.post("/api/transfers/resumable", json={"fps": ["other"]}).json()["found"]


def test_preview_headers_and_thumbnail(user, anon):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), (40, 80, 200)).save(buf, "PNG")
    png = buf.getvalue()
    t = make(user, [{"name": "p.png", "size": len(png), "chunk_size": MB}, {"name": "n.txt", "size": 5, "chunk_size": MB}])
    upload_all(user, t, [png, b"hello"])
    pid, tid = t["files"][0]["id"], t["files"][1]["id"]
    r = anon.get(f"/p/{t['id']}/{tid}")
    assert r.headers["content-security-policy"].startswith("sandbox") and r.headers["x-content-type-options"] == "nosniff"
    th = anon.get(f"/t/{t['id']}/{pid}")
    assert th.status_code == 200 and th.headers["content-type"] == "image/jpeg"
    im = Image.open(io.BytesIO(th.content))
    assert max(im.size) <= 240
    info = anon.get(f"/api/r/{t['id']}").json()
    assert info["files"][0]["thumb"] is True and info["files"][1]["preview"] == "text"


def test_events_extend_and_og(user, anon):
    t = make(user, [{"name": "e.bin", "size": 10, "chunk_size": MB}], ttl=3600)
    upload_all(user, t, [b"0123456789"])
    anon.get(f"/d/{t['id']}/{t['files'][0]['id']}", headers={"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 15_8)"})
    ev = user.get(f"/api/transfers/{t['id']}/events").json()["events"]
    assert {(e["device"], e["state"]) for e in ev} == {("iPhone", "start"), ("iPhone", "done")}
    before = t["expires"]
    assert user.post(f"/api/transfers/{t['id']}/extend").json()["expires"] > before
    html = anon.get(f"/r/{t['id']}").text
    assert "파일 1개" in html and "e.bin" not in html              # 링크 카드에 파일 이름은 노출하지 않음


def test_quota(user):
    r = user.post("/api/transfers", json={"files": [{"name": "huge", "size": 200 * MB}]})
    assert r.status_code == 413 and "한도" in r.json()["detail"]


def test_pin_bruteforce_lockout(anon):
    codes = [anon.post("/api/redeem", json={"pin": "000000"}, headers={"CF-Connecting-IP": "9.8.7.6"}).status_code
             for _ in range(17)]
    assert codes.count(404) == 15 and codes[-1] == 429


def test_websocket_origin_check(anon):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with anon.websocket_connect("/ws", headers={"origin": "https://evil.example"}) as ws:
            ws.receive_text()
    with anon.websocket_connect("/ws", headers={"origin": "http://testserver"}) as ws:
        assert '"hello"' in ws.receive_text()


def test_admin(user, anon):
    assert anon.get("/api/admin/stats").status_code == 401
    s = user.get("/api/admin/stats").json()          # 개발 모드의 테스트 사용자는 관리자
    assert s["transfers"] >= 1 and "disk" in s
    items = user.get("/api/admin/transfers").json()["items"]
    tid = items[0]["id"]
    assert user.delete(f"/api/admin/transfers/{tid}").json()["ok"]
    assert anon.get(f"/api/r/{tid}").status_code == 404


def test_password_protection(user, anon):
    data = b"secret-data"
    t = make(user, [{"name": "s.txt", "size": len(data), "chunk_size": MB}], password="1234abcd")
    assert t["locked"]
    upload_all(user, t, [data])
    fid = t["files"][0]["id"]
    info = anon.get(f"/api/r/{t['id']}").json()
    assert info["locked"] and "files" not in info and info["count"] == 1      # 비밀번호 전에는 파일 이름 비공개
    for url in (f"/d/{t['id']}/{fid}", f"/d/{t['id']}/all.zip", f"/p/{t['id']}/{fid}"):
        assert anon.get(url).status_code == 401
    assert anon.post(f"/api/r/{t['id']}/unlock", json={"password": "wrong"}).status_code == 403
    r = anon.post(f"/api/r/{t['id']}/unlock", json={"password": "1234abcd"})
    assert r.status_code == 200
    anon.cookies.set("spu_" + t["id"], r.cookies["spu_" + t["id"]])
    assert anon.get(f"/d/{t['id']}/{fid}").content == data
    assert anon.get(f"/api/r/{t['id']}").json()["files"][0]["name"] == "s.txt"


def test_password_gates_same_wifi(user, anon, mod):
    t = make(user, [{"name": "w.txt", "size": 1, "chunk_size": MB}], password="abcd")
    upload_all(user, t, [b"w"])
    with user.websocket_connect("/ws") as s:
        s.receive_text(); s.receive_text()
        s.send_text('{"type":"watch","tid":"%s"}' % t["id"])
        with anon.websocket_connect(f"/ws?tid={t['id']}") as r:     # 잠금 해제 안 한 받는 사람
            r.receive_text()
            msgs = [s.receive_text() for _ in range(1)]
            assert all('"waiting"' not in m for m in msgs)


def test_add_files_keeps_link(user, anon):
    t = make(user, [{"name": "1.txt", "size": 1, "chunk_size": MB}])
    upload_all(user, t, [b"1"])
    r = user.post(f"/api/transfers/{t['id']}/files", json={"files": [{"name": "2.txt", "size": 2, "chunk_size": MB}]})
    a = r.json()
    assert r.status_code == 200 and a["id"] == t["id"] and a["added"] and len(a["pin"]) == 6
    assert anon.get(f"/api/r/{t['id']}").json()["status"] == "uploading"
    upload_all(user, a, [b"22"])
    names = [f["name"] for f in anon.get(f"/api/r/{t['id']}").json()["files"]]
    assert names == ["1.txt", "2.txt"]


@pytest.fixture()
def fake_clamd(mod):
    """clamd INSTREAM 흉내: 내용에 EICAR 표식이 있으면 FOUND"""
    import socket
    import struct
    import threading
    srv = socket.socket(); srv.bind(("127.0.0.1", 0)); srv.listen(8)
    port = srv.getsockname()[1]

    def handle(c):
        with c:
            buf = b""
            while not buf.endswith(b"\0"):
                buf += c.recv(1)
            data = b""
            while True:
                hdr = b""
                while len(hdr) < 4:
                    hdr += c.recv(4 - len(hdr))
                n = struct.unpack("!I", hdr)[0]
                if n == 0:
                    break
                while n:
                    part = c.recv(min(n, 65536)); data += part; n -= len(part)
            c.sendall(b"stream: Eicar-Test-Signature FOUND\0" if b"EICAR-STANDARD-ANTIVIRUS-TEST-FILE" in data else b"stream: OK\0")

    def loop():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=handle, args=(c,), daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
    old = mod.CLAMD
    mod.CLAMD = f"127.0.0.1:{port}"
    yield
    mod.CLAMD = old
    srv.close()


def _wait_scan(anon, tid):
    import time
    for _ in range(100):
        s = anon.get(f"/api/r/{tid}").json().get("scan")
        if s not in ("pending", ""):
            return s
        time.sleep(0.05)
    return s


def test_virus_scan_clean_and_infected(user, anon, fake_clamd):
    ok = make(user, [{"name": "ok.txt", "size": 5, "chunk_size": MB}])
    upload_all(user, ok, [b"hello"])
    bad_data = b"X5O!P%@AP[4\\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
    bad = make(user, [{"name": "bad.com", "size": len(bad_data), "chunk_size": MB}])
    upload_all(user, bad, [bad_data])
    assert _wait_scan(anon, ok["id"]) == "clean"
    assert anon.get(f"/d/{ok['id']}/{ok['files'][0]['id']}").content == b"hello"
    assert _wait_scan(anon, bad["id"]) == "infected"
    assert anon.get(f"/d/{bad['id']}/{bad['files'][0]['id']}").status_code == 403
    assert "Eicar" in anon.get(f"/api/r/{bad['id']}").json()["scan_detail"]


def test_metrics(anon):
    assert anon.get("/metrics").status_code == 404                     # 외부·토큰 없음
    r = anon.get("/metrics", headers={"Authorization": "Bearer metrics-token"})
    assert r.status_code == 200 and "sendpic_transfers" in r.text and "sendpic_disk_free_bytes" in r.text
