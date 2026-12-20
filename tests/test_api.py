"""SendPic API 자동 테스트 — pytest -q"""
import io
import random
import time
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
    r = anon.get("/healthz")
    assert r.json() == {"ok": True} and r.headers["x-frame-options"] == "SAMEORIGIN"
    assert "frame-ancestors 'self'" in r.headers["content-security-policy"]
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
    assert user.post(f"/api/transfers/{t['id']}/extend").status_code in (200, 402)   # 연장은 픽 (아래 테스트)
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


# ---------------------------------------------------------------- 광고 · 설정 · 신고 · 관리자
def _png(w=600, h=250):
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (w, h), (80, 100, 255)).save(b, "PNG")
    return b.getvalue()


def test_admin_password_login(anon):
    assert anon.get("/api/admin/whoami").json()["admin"] is False
    assert anon.post("/api/admin/login", json={"password": "wrong"}).status_code == 403
    r = anon.post("/api/admin/login", json={"password": "admin-pw"})
    assert r.status_code == 200
    anon.cookies.set("sp_admin", r.cookies["sp_admin"])
    assert anon.get("/api/admin/whoami").json()["who"] == "password"
    assert anon.get("/api/admin/system").json()["password_login"]
    assert "admin.js" in anon.get("/admin").text


def test_settings_apply_live(user, anon, mod):
    items = {i["key"]: i for i in user.get("/api/admin/settings").json()["items"]}
    assert "ttl_days" in items and items["notice_level"]["type"].startswith("choice:")
    assert user.put("/api/admin/settings", json={"values": {"adsense_client": "pub-123"}}).status_code == 400
    assert user.put("/api/admin/settings", json={"values": {"ttl_days": 0}}).status_code == 400
    r = user.put("/api/admin/settings", json={"values": {"max_files": 3, "notice_text": "점검 안내", "notice_level": "warn"}})
    assert r.json()["changed"] == 3 and mod.MAX_FILES == 3
    assert anon.get("/api/notice").json() == {"text": "점검 안내", "level": "warn", "link": ""}
    assert user.post("/api/transfers", json={"files": [{"name": f"{i}", "size": 1} for i in range(4)]}).status_code == 400
    user.put("/api/admin/settings", json={"reset": ["max_files", "notice_text", "notice_level"]})
    assert mod.MAX_FILES != 3 and anon.get("/api/notice").json() == {"text": ""}
    audit = user.get("/api/admin/audit").json()["items"]
    assert any(a["action"] == "설정 변경" for a in audit)


def test_direct_ad_and_adsense_fallback(user, anon):
    assert anon.get("/api/ads?slot=home").json()["type"] == "none"
    assert anon.get("/ads.txt").status_code == 404
    user.put("/api/admin/settings", json={"values": {"adsense_client": "ca-pub-1234567890", "adsense_slot_home": "998877"}})
    assert anon.get("/api/ads?slot=home").json() == {"type": "adsense", "client": "ca-pub-1234567890", "slot": "998877"}
    assert anon.get("/ads.txt").text.strip() == "google.com, pub-1234567890, DIRECT, f08c47fec0942fa0"

    assert user.post("/api/admin/ads", json={"title": "x", "link": "javascript:alert(1)"}).status_code == 400
    aid = user.post("/api/admin/ads", json={"title": "봄 할인", "link": "https://example.com/sale", "placement": "home"}).json()["id"]
    assert anon.get("/api/ads?slot=home").json()["type"] == "adsense"          # 이미지 없으면 게재 안 됨
    assert user.put(f"/api/admin/ads/{aid}/image", content=b"not an image").status_code == 400
    assert user.put(f"/api/admin/ads/{aid}/image", content=_png()).json()["width"] == 600
    a = anon.get("/api/ads?slot=home").json()
    assert a["type"] == "direct" and a["id"] == aid and anon.get(a["img"]).status_code == 200
    assert anon.get("/api/ads?slot=recv").json()["type"] == "none"            # 다른 자리에는 안 나옴
    # 노출은 화면에 보였다고 알려 올 때만, 같은 토큰은 한 번만
    ad = lambda: [x for x in user.get("/api/admin/ads").json()["items"] if x["id"] == aid][0]   # noqa: E731
    assert ad()["impressions"] == 0
    assert anon.post("/api/ads/seen", json={"tok": a["tok"]}).json()["ok"]
    assert not anon.post("/api/ads/seen", json={"tok": a["tok"]}).json()["ok"]
    assert not anon.post("/api/ads/seen", json={"tok": "forged.token"}).json()["ok"]
    # 토큰 없는 클릭은 이동만 하고 집계 안 함, 토큰 클릭은 1번만
    r = anon.get(f"/ad/{aid}/click", follow_redirects=False)
    assert r.status_code == 302 and r.headers["location"] == "https://example.com/sale" and ad()["clicks"] == 0
    assert anon.get(a["href"], follow_redirects=False).status_code == 302
    anon.get(a["href"], follow_redirects=False)
    got = ad()
    assert got["impressions"] == 1 and got["clicks"] == 1 and got["live"] and got["week"]["clk"] == 1
    assert user.get("/api/admin/ads").json()["slots"]["home"] == {"imp": 1, "clk": 1}
    days = user.get("/api/admin/daily?days=3").json()["days"]
    assert len(days) == 3 and days[-1]["ad_clk"] >= 1

    # 광고 없는 사용자에게는 아무것도 안 보임
    user.patch("/api/admin/users/dev-user", json={"ad_free": True})
    assert user.get("/api/ads?slot=home").json()["type"] == "none"
    assert user.get("/api/me").json()["user"]["ad_free"] is True
    user.patch("/api/admin/users/dev-user", json={"ad_free": False})
    user.put("/api/admin/settings", json={"values": {"ads_enabled": False}})
    assert anon.get("/api/ads?slot=home").json()["type"] == "none"
    assert user.delete(f"/api/admin/ads/{aid}").json()["ok"]
    user.put("/api/admin/settings", json={"reset": ["ads_enabled", "adsense_client", "adsense_slot_home"]})


def test_report_and_block(user, anon, mod):
    t = user.post("/api/transfers", json={"text": "신고될 글"}).json()
    assert anon.post(f"/api/r/{t['id']}/report", json={"reason": "nope"}).status_code == 400
    assert anon.post(f"/api/r/{t['id']}/report", json={"reason": "malware", "detail": "사기 링크"}).json() == {"ok": True}
    assert anon.post(f"/api/r/{t['id']}/report", json={"reason": "malware"}).json()["dup"]
    assert user.get("/api/admin/stats").json()["reports_open"] >= 1
    rep = [r for r in user.get("/api/admin/reports").json()["items"] if r["tid"] == t["id"]][0]
    assert rep["reason"] == "악성 파일·사기" and rep["summary"] == "신고될 글" and rep["alive"]
    assert user.post(f"/api/admin/reports/{rep['id']}", json={"action": "delete"}).json()["ok"]
    assert anon.get(f"/api/r/{t['id']}").status_code == 404
    assert not [r for r in user.get("/api/admin/reports").json()["items"] if r["tid"] == t["id"]]

    # 자기 자신은 차단 못 함. 다른 사용자를 차단하면 업로드 불가, 풀면 다시 가능
    assert user.patch("/api/admin/users/dev-user", json={"blocked": True}).status_code == 400
    mod.q("INSERT OR IGNORE INTO users(kakao_id,nickname,image,created,last_login) VALUES('u2','둘째','',0,0)")
    anon.cookies.set("sp_sess", mod.make_cookie("u2", 3600))
    assert anon.post("/api/transfers", json={"text": "x"}).status_code == 200
    assert user.patch("/api/admin/users/u2", json={"blocked": True}).json()["ok"]
    assert anon.post("/api/transfers", json={"text": "x"}).status_code == 403
    user.patch("/api/admin/users/u2", json={"blocked": False})
    assert anon.post("/api/transfers", json={"text": "x"}).status_code == 200


def test_privacy_and_backup(user, anon):
    user.put("/api/admin/settings", json={"values": {"contact": "help@withpic.app"}})
    html = anon.get("/privacy").text
    assert "help@withpic.app" in html and "__CONTACT__" not in html
    user.put("/api/admin/settings", json={"reset": ["contact"]})
    assert anon.get("/api/admin/backup").status_code == 401
    r = user.get("/api/admin/backup")
    assert r.status_code == 200 and r.content[:16] == b"SQLite format 3\x00"


def test_cross_site_writes_blocked(user):
    evil = {"Origin": "https://evil.example"}
    assert user.post("/api/transfers", json={"text": "x"}, headers=evil).status_code == 403
    assert user.post("/api/transfers", json={"text": "x"}, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert user.post("/api/transfers", json={"text": "x"}, headers={"Origin": "http://testserver"}).status_code == 200
    assert user.get("/api/me", headers=evil).status_code == 200            # 읽기는 그대로


def test_create_rate_limit(user, mod):
    user.put("/api/admin/settings", json={"values": {"rate_per_hour": 2}})
    mod._create_hits.clear()
    assert user.post("/api/transfers", json={"text": "1"}).status_code == 200
    assert user.post("/api/transfers", json={"text": "2"}).status_code == 200
    r = user.post("/api/transfers", json={"text": "3"})
    assert r.status_code == 429 and int(r.headers["retry-after"]) > 0
    user.put("/api/admin/settings", json={"reset": ["rate_per_hour"]})
    mod._create_hits.clear()


def test_chunk_checksum(user, anon):
    import hashlib
    data = random.randbytes(300_000)
    t = make(user, [{"name": "c.bin", "size": len(data)}])
    url = f"/api/transfers/{t['id']}/files/{t['files'][0]['id']}/chunks/0"
    bad = user.put(url, content=data, headers={"X-Chunk-SHA256": "0" * 64})
    assert bad.status_code == 422
    assert user.put(url, content=data, headers={"X-Chunk-SHA256": hashlib.sha256(data).hexdigest()}).status_code == 200
    assert user.post(f"/api/transfers/{t['id']}/complete").status_code == 200
    assert anon.get(f"/d/{t['id']}/{t['files'][0]['id']}").content == data


def test_admin_bulk_paging_csv_backups(user, mod):
    ids = [user.post("/api/transfers", json={"text": f"b{i}"}).json()["id"] for i in range(3)]
    page = user.get("/api/admin/transfers?limit=2").json()
    assert len(page["items"]) == 2 and page["total"] >= 3
    nxt = user.get("/api/admin/transfers?limit=2&offset=2").json()["items"]
    assert not {x["id"] for x in nxt} & {x["id"] for x in page["items"]}
    assert user.post("/api/admin/transfers/bulk-delete", json={"ids": ids + ["../x"]}).json()["deleted"] == 3
    csv = user.get("/api/admin/export/daily.csv?days=3")
    assert csv.status_code == 200 and csv.content.startswith(b"\xef\xbb\xbf") and csv.text.count("\n") == 4
    for w in ("transfers", "users", "ads"):
        assert user.get(f"/api/admin/export/{w}.csv").status_code == 200
    assert user.get("/api/admin/export/nope.csv").status_code == 404
    mod.auto_backup()
    b = user.get("/api/admin/backups").json()["items"]
    assert b and b[0]["name"].startswith("sendpic-")
    assert user.get(f"/api/admin/backups/{b[0]['name']}").content[:6] == b"SQLite"
    assert user.get("/api/admin/backups/..%2Fsendpic.db").status_code == 404
    mod.prune_logs()


def test_big_transfer_deleted_within_a_day(user, mod):
    user.put("/api/admin/settings", json={"values": {"big_gb": 0.0001}})          # 약 105KB 이상을 '큰 전송'으로
    assert user.put("/api/admin/settings", json={"values": {"big_ttl_hours": 25}}).status_code == 400
    now = time.time()
    big = make(user, [{"name": "big.bin", "size": 200_000}], ttl=604800)
    assert big["big"] and big["expires"] <= now + 86400 + 2
    r = user.post(f"/api/transfers/{big['id']}/extend")
    assert r.status_code == 400 and "연장" in r.json()["detail"]

    small = make(user, [{"name": "s.bin", "size": 1000}], ttl=604800)
    assert not small["big"] and small["expires"] <= now + 86400 + 2          # 무료 보관은 최대 하루
    added = user.post(f"/api/transfers/{small['id']}/files", json={"files": [{"name": "more.bin", "size": 200_000}]}).json()
    assert added["big"] and added["expires"] <= time.time() + 86400 + 2

    # 기준 시간을 줄이면 이미 있는 큰 전송에도 바로 적용
    user.put("/api/admin/settings", json={"values": {"big_ttl_hours": 2}})
    exp = mod.q("SELECT expires, big_since FROM transfers WHERE id=?", (big["id"],), one=True)
    assert exp["expires"] <= exp["big_since"] + 7200
    assert mod.q("SELECT expires FROM transfers WHERE id=?", (small["id"],), one=True)["expires"] <= time.time() + 7200 + 2
    user.put("/api/admin/settings", json={"reset": ["big_gb", "big_ttl_hours"]})


def test_one_day_and_pick_extension(user, anon, mod):
    now = time.time()
    t = make(user, [{"name": "a.bin", "size": 1000}], ttl=604800)          # 7일을 달라고 해도
    assert t["expires"] <= now + 86400 + 2                                  # 하루로 잘림
    assert user.put("/api/admin/settings", json={"values": {"ttl_days": 7}}).status_code == 400
    assert user.put("/api/admin/settings", json={"values": {"pick_packages": "10원"}}).status_code == 400
    assert user.put("/api/admin/settings", json={"values": {"pay_url": "http://x"}}).status_code == 400
    mod.q("UPDATE users SET picks=0 WHERE kakao_id='dev-user'")

    info = user.get("/api/picks").json()
    assert info["picks"] == 0 and info["cost"] == 10 and info["days"] == 7 and info["packages"][0] == {"picks": 10, "won": 1000}
    r = user.post(f"/api/transfers/{t['id']}/extend")
    assert r.status_code == 402 and "10픽" in r.json()["detail"]
    assert user.get("/picks/buy?picks=10", follow_redirects=False).status_code == 404     # 결제 주소 없으면 준비 중

    # 관리자가 픽 지급 → 연장 → 차감·기록
    assert user.patch("/api/admin/users/dev-user", json={"picks": 15, "reason": "입금 확인"}).json()["ok"]
    assert user.get("/api/me").json()["user"]["picks"] == 15
    r = user.post(f"/api/transfers/{t['id']}/extend").json()
    assert r["picks"] == 5 and r["expires"] >= now + 7 * 86400 - 5
    assert user.post(f"/api/transfers/{t['id']}/extend").status_code == 400            # 이미 최대
    mine = [x for x in user.get("/api/my").json()["items"] if x["id"] == t["id"]][0]
    assert mine["premium"] and mine["expires"] == r["expires"]
    assert user.patch("/api/admin/users/dev-user", json={"picks": -50}).status_code == 400
    log = user.get("/api/admin/picks").json()
    assert [x["delta"] for x in log["items"][:2]] == [-10, 15] and log["outstanding"] >= 5

    # 결제 주소를 넣으면 충전하기가 회원번호·상품을 붙여 이동
    user.put("/api/admin/settings", json={"values": {"pay_url": "https://pay.example.com/sendpic"}})
    loc = user.get("/picks/buy?picks=30", follow_redirects=False).headers["location"]
    assert loc == "https://pay.example.com/sendpic?uid=dev-user&picks=30&won=2500"
    user.put("/api/admin/settings", json={"reset": ["pay_url"]})

    # 큰 전송은 픽으로도 연장 불가
    user.put("/api/admin/settings", json={"values": {"big_gb": 0.0001}})
    big = make(user, [{"name": "b.bin", "size": 200_000}])
    assert user.post(f"/api/transfers/{big['id']}/extend").status_code == 400
    user.put("/api/admin/settings", json={"reset": ["big_gb"]})


def test_welcome_picks(anon, mod):
    mod.q("INSERT OR REPLACE INTO settings(key,value) VALUES('welcome_picks','3')")
    mod.apply_settings()
    mod._login_done("newbie", "새사람", "")
    mod._login_done("newbie", "새사람", "")                                   # 두 번 로그인해도 한 번만
    assert mod.q("SELECT picks FROM users WHERE kakao_id='newbie'", one=True)["picks"] == 3
    mod.q("DELETE FROM settings WHERE key='welcome_picks'")
    mod.apply_settings()


def test_kakao_keys_from_admin(user, anon, mod):
    r = user.put("/api/admin/settings", json={"values": {"kakao_rest_key": "abcdef1234567890", "kakao_client_secret": "s3cr3t-value"}})
    assert r.status_code == 200 and mod.KAKAO_KEY == "abcdef1234567890"
    items = {i["key"]: i for i in user.get("/api/admin/settings").json()["items"]}
    assert items["kakao_rest_key"]["value"] == "" and items["kakao_rest_key"]["set"] and items["kakao_rest_key"]["hint"] == "abcd…90"
    assert "abcdef1234567890" not in user.get("/api/admin/settings").text            # 키 원문은 화면에 안 감
    assert "abcdef1234567890" not in str(user.get("/api/admin/audit").json())        # 감사 로그에도
    user.put("/api/admin/settings", json={"values": {"kakao_rest_key": ""}})          # 빈 칸 저장 = 그대로
    assert mod.KAKAO_KEY == "abcdef1234567890"
    loc = anon.get("/auth/kakao/login", follow_redirects=False).headers["location"]
    assert loc.startswith("https://kauth.kakao.com/oauth/authorize") and "client_id=abcdef1234567890" in loc
    user.put("/api/admin/settings", json={"reset": ["kakao_rest_key", "kakao_client_secret"]})
    assert mod.KAKAO_KEY == ""


def test_admin_password_change(anon, mod):
    c = anon
    r = c.post("/api/admin/login", json={"password": "admin-pw"})
    c.cookies.set("sp_admin", r.cookies["sp_admin"])
    assert c.post("/api/admin/password", json={"current": "wrong", "new": "NewPass-123"}).status_code == 403
    assert c.post("/api/admin/password", json={"current": "admin-pw", "new": "short"}).status_code == 400
    r = c.post("/api/admin/password", json={"current": "admin-pw", "new": "NewPass-123!"})
    assert r.status_code == 200
    c.cookies.set("sp_admin", r.cookies["sp_admin"])
    assert c.get("/api/admin/whoami").json()["who"] == "password"                    # 바꾼 사람은 계속 로그인
    assert c.post("/api/admin/login", json={"password": "admin-pw"}).status_code == 403   # 예전 비밀번호 안 됨
    assert c.post("/api/admin/login", json={"password": "NewPass-123!"}).status_code == 200
    assert c.get("/api/admin/system").json()["password_from"] == "admin"
    mod.q("DELETE FROM settings WHERE key='_admin_pw'")                            # 다른 테스트를 위해 되돌림
    mod._locks.clear(); mod._fails.clear()


def _recv_until(ws, typ, n=6):
    import json as _j
    for _ in range(n):
        m = _j.loads(ws.receive_text())
        if m.get("type") == typ:
            return m
    raise AssertionError(f"{typ} 안 옴")


def test_tethering_pairs_across_networks(user, anon):
    """핫스팟을 켠 폰(셀룰러 IPv6)과 붙은 노트북(IPv4)처럼 공인 IP 방이 달라도 같은 전송이면 짝을 맺고 신호를 주고받음"""
    import json as _j
    t = make(user, [{"name": "h.bin", "size": 10, "chunk_size": MB}])
    phone = {"cf-connecting-ip": "2001:db8:1:2::10"}
    laptop = {"cf-connecting-ip": "203.0.113.7"}
    with user.websocket_connect("/ws?device=Android", headers=phone) as s:
        hello = _recv_until(s, "hello")
        assert "테스트 사용자" not in hello["alias"]                        # 주변 기기 목록에 카카오 닉네임 노출 안 함
        s.send_text(_j.dumps({"type": "watch", "tid": t["id"]}))
        with anon.websocket_connect(f"/ws?tid={t['id']}&device=Windows", headers=laptop) as r:
            rid = _recv_until(r, "hello")["id"]
            w = _recv_until(s, "waiting")
            assert w["peer"] == rid and w["near"] is False
            s.send_text(_j.dumps({"type": "request", "to": rid, "sid": "x1", "tid": t["id"], "files": []}))
            got = _recv_until(r, "request")
            assert got["from"] == hello["id"]
            r.send_text(_j.dumps({"type": "accept", "to": hello["id"], "sid": "x1"}))
            assert _recv_until(s, "accept")["sid"] == "x1"
        # 이어지지 않은 다른 망 기기에는 신호가 가지 않음
        with anon.websocket_connect("/ws", headers={"cf-connecting-ip": "198.51.100.9"}) as stranger:
            sid_ = _recv_until(stranger, "hello")["id"]
            s.send_text(_j.dumps({"type": "request", "to": sid_, "sid": "x2", "files": []}))
            s.send_text('{"type":"ping"}')
            stranger.send_text('{"type":"ping"}')
            assert _recv_until(stranger, "pong")["type"] == "pong"            # request 대신 pong 이 먼저 = 전달 안 됨


def test_diag_stat_and_client_errors(user, anon):
    assert "t" in anon.get("/api/diag/ping").json()
    d = anon.get("/api/diag/down?mb=1")
    assert len(d.content) == 1024 * 1024 and d.headers["cache-control"] == "no-store"
    assert anon.post("/api/diag/up", content=b"x" * 300_000).json()["bytes"] == 300_000
    anon.post("/api/stat", json={"k": ["p2p_try", "p2p_ok", "p2p_host", "evil_key"]})
    day = user.get("/api/admin/daily?days=1").json()["days"][-1]
    assert day["p2p_ok"] >= 1 and day["p2p_host"] >= 1 and "evil_key" not in day
    for _ in range(3):
        anon.post("/api/client-error", json={"msg": "TypeError: x is undefined", "src": "app.js:10:5", "page": "/"})
    errs = [e for e in user.get("/api/admin/errors").json()["items"] if e["msg"].startswith("TypeError: x")]
    assert len(errs) == 1 and errs[0]["n"] == 3                             # 같은 오류는 한 줄로 묶어 횟수
    assert anon.get("/api/admin/errors").status_code == 401


def test_gallery_thumbnails(user, anon, mod, tmp_path):
    import subprocess, shutil as _sh
    from PIL import Image
    big = io.BytesIO(); Image.new("RGB", (3000, 2000), (200, 60, 60)).save(big, "JPEG"); big = big.getvalue()
    files = [("a.jpg", big)]
    try:
        import pillow_heif
        h = io.BytesIO(); pillow_heif.from_pillow(Image.new("RGB", (800, 600), (10, 120, 200))).save(h, quality=60); files.append(("b.HEIC", h.getvalue()))
    except Exception:
        pass
    if _sh.which("ffmpeg"):
        v = tmp_path / "v.mp4"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=10", "-t", "2", "-pix_fmt", "yuv420p", str(v)], check=True)
        files.append(("c.mp4", v.read_bytes()))
    files.append(("d.pdf", b"%PDF-1.4"))
    t = make(user, [{"name": n, "size": len(b), "chunk_size": 32 * MB} for n, b in files])
    upload_all(user, t, [b for _, b in files])
    info = {f["name"]: f for f in anon.get(f"/api/r/{t['id']}").json()["files"]}
    assert info["a.jpg"]["media"] == "image" and info["a.jpg"]["thumb"] and info["d.pdf"]["media"] is None
    fid = info["a.jpg"]["id"]
    for s_, want in ((240, 240), (480, 480), (1600, 1600), (999, 480), (1300, 1600)):
        r = anon.get(f"/t/{t['id']}/{fid}?s={s_}")
        assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
        assert max(Image.open(io.BytesIO(r.content)).size) == want
    if "b.HEIC" in info:
        assert info["b.HEIC"]["thumb"]
        assert Image.open(io.BytesIO(anon.get(f"/t/{t['id']}/{info['b.HEIC']['id']}?s=480").content)).size == (480, 360)
    if "c.mp4" in info:
        assert info["c.mp4"]["media"] == "video" and info["c.mp4"]["thumb"]
        r = anon.get(f"/t/{t['id']}/{info['c.mp4']['id']}?s=480")
        assert r.status_code == 200 and Image.open(io.BytesIO(r.content)).size[0] == 480
    assert anon.get(f"/t/{t['id']}/{info['d.pdf']['id']}").status_code == 404
    # 선택한 사진만 ZIP
    z = zipfile.ZipFile(io.BytesIO(anon.get(f"/d/{t['id']}/all.zip?ids={fid}").content))
    assert z.namelist() == ["a.jpg"]
    user.delete(f"/api/transfers/{t['id']}")
    assert not list(mod.FILES_DIR.glob(f"{fid}.thumb*"))                   # 지우면 크기별 썸네일도 같이
