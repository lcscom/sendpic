"""보낸 뒤 바꾸기: 설정, 새 링크, 파일 하나 빼기, 여러 개 삭제 / ZIP 목록 / 요청 링크 조건"""
import io
import zipfile

from fastapi.testclient import TestClient

from test_api import upload_all


def _send(user, blobs, **opt):
    t = user.post("/api/transfers", json=dict({"files": [{"name": n, "size": len(d)} for n, d in blobs]}, **opt)).json()
    upload_all(user, t, [d for _, d in blobs])
    return t


def _mine(user, tid):
    return next((x for x in user.get("/api/my").json()["items"] if x["id"] == tid), None)


def test_edit_password_relocks(user, mod):
    t = _send(user, [("a.txt", b"aaa")], password="first1")
    tid, fid = t["id"], t["files"][0]["id"]
    with TestClient(mod.app) as a:
        assert a.post(f"/api/r/{tid}/unlock", json={"password": "first1"}).status_code == 200
        assert a.get(f"/d/{tid}/{fid}").status_code == 200
        assert user.patch(f"/api/transfers/{tid}", json={"password": "second2"}).status_code == 200
        assert a.get(f"/d/{tid}/{fid}").status_code in (401, 403)          # 예전에 푼 사람도 다시 잠김
        assert a.post(f"/api/r/{tid}/unlock", json={"password": "first1"}).status_code == 403
        assert a.post(f"/api/r/{tid}/unlock", json={"password": "second2"}).status_code == 200
        assert a.get(f"/d/{tid}/{fid}").status_code == 200
        assert a.patch(f"/api/transfers/{tid}", json={"password": ""}).status_code == 401   # 주인만
    assert user.patch(f"/api/transfers/{tid}", json={"password": "abc"}).status_code == 400
    assert user.patch(f"/api/transfers/{tid}", json={"password": ""}).status_code == 200
    with TestClient(mod.app) as b:
        assert b.get(f"/d/{tid}/{fid}").status_code == 200
    assert _mine(user, tid)["locked"] is False


def test_edit_limit_note_device(user, mod):
    t = _send(user, [("a.txt", b"aaa")], one_device=True)
    tid, fid = t["id"], t["files"][0]["id"]
    with TestClient(mod.app) as a, TestClient(mod.app) as b:
        assert a.get(f"/r/{tid}").status_code == 200
        assert a.get(f"/api/r/{tid}").status_code == 200
        assert a.get(f"/d/{tid}/{fid}").status_code == 200
        assert b.get(f"/d/{tid}/{fid}").status_code == 403
        assert _mine(user, tid)["device_used"] is True
        user.patch(f"/api/transfers/{tid}", json={"reset_device": True})
        assert b.get(f"/api/r/{tid}").status_code == 200                      # 새 기기로 다시 묶임
        assert a.get(f"/d/{tid}/{fid}").status_code == 403
    r = user.patch(f"/api/transfers/{tid}", json={"max_downloads": 1})
    assert r.status_code == 400 and "1번" in r.json()["detail"]
    assert user.patch(f"/api/transfers/{tid}", json={"max_downloads": 5, "note": "안녕", "one_device": False}).status_code == 200
    m = _mine(user, tid)
    assert (m["max_downloads"], m["note"], m["one_device"]) == (5, "안녕", False)


def test_relink(user, mod):
    t = _send(user, [("a.txt", b"hello")])
    tid, fid = t["id"], t["files"][0]["id"]
    pin = user.post(f"/api/transfers/{tid}/pin").json()["pin"]
    new = user.post(f"/api/transfers/{tid}/relink").json()["id"]
    with TestClient(mod.app) as a:
        assert a.get(f"/api/r/{tid}").status_code == 404 and a.get(f"/d/{tid}/{fid}").status_code == 404
        assert a.post("/api/redeem", json={"pin": pin}).status_code >= 400
        assert a.get(f"/d/{new}/{fid}").content == b"hello"
        assert a.post(f"/api/transfers/{new}/relink").status_code == 401
    assert _mine(user, tid) is None and _mine(user, new)["downloads"] == 1


def test_remove_one_file(user, mod):
    t = _send(user, [("a.txt", b"aaa"), ("b.txt", b"bbbbb")])
    tid, (a, b) = t["id"], [f["id"] for f in t["files"]]
    assert mod.fpath(a).exists()
    other = _send(user, [("c.txt", b"c")])
    assert user.delete(f"/api/transfers/{tid}/files/{other['files'][0]['id']}").status_code == 404   # 다른 전송의 파일
    assert user.delete(f"/api/transfers/{tid}/files/{a}").json()["left"] == 1
    assert not mod.fpath(a).exists()
    m = _mine(user, tid)
    assert m["count"] == 1 and m["total"] == 5
    assert user.delete(f"/api/transfers/{tid}/files/{b}").status_code == 400                          # 마지막 하나
    with TestClient(mod.app) as x:
        assert x.get(f"/d/{tid}/{b}").content == b"bbbbb"
        assert x.delete(f"/api/transfers/{tid}/files/{b}").status_code == 401


def test_remove_stalled_file_completes(user, mod):
    t = user.post("/api/transfers", json={"files": [{"name": "a.txt", "size": 3}, {"name": "b.txt", "size": 9}]}).json()
    a, b = t["files"]
    user.put(f"/api/transfers/{t['id']}/files/{a['id']}/chunks/0", content=b"aaa")
    assert _mine(user, t["id"])["status"] == "uploading"
    user.delete(f"/api/transfers/{t['id']}/files/{b['id']}")
    assert _mine(user, t["id"])["status"] == "ready"


def test_bulk_delete_only_mine(user, mod):
    x, y = _send(user, [("a.txt", b"a")]), _send(user, [("b.txt", b"b")])
    mod.q("UPDATE transfers SET owner='someone-else' WHERE id=?", (y["id"],))
    assert user.post("/api/transfers/delete", json={"ids": [x["id"], y["id"], "nope"]}).json() == {"deleted": 1}
    assert mod.q("SELECT id FROM transfers WHERE id=?", (y["id"],), one=True)
    mod.delete_transfer(y["id"])
    with TestClient(mod.app) as a:
        assert a.post("/api/transfers/delete", json={"ids": [x["id"]]}).status_code == 401


def test_zip_listing(user, mod):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("폴더/사진.jpg", b"x" * 100)
        z.writestr("b.txt", b"y" * 20)
    cp = io.BytesIO()                                                # 한글 윈도우식 CP949 이름
    with zipfile.ZipFile(cp, "w") as z:
        z.writestr("AAAA.txt", b"1")
    raw = cp.getvalue().replace(b"AAAA", "한글".encode("cp949"))
    t = _send(user, [("a.zip", buf.getvalue()), ("k.zip", raw), ("bad.zip", b"not a zip"), ("n.txt", b"z")])
    ids = [f["id"] for f in t["files"]]
    with TestClient(mod.app) as a:
        z = a.get(f"/api/r/{t['id']}/files/{ids[0]}/zip").json()
        assert z["count"] == 2 and z["total"] == 120 and z["items"][0]["name"] == "폴더/사진.jpg"
        assert a.get(f"/api/r/{t['id']}/files/{ids[1]}/zip").json()["items"][0]["name"] == "한글.txt"
        assert a.get(f"/api/r/{t['id']}/files/{ids[2]}/zip").status_code == 422
        assert a.get(f"/api/r/{t['id']}/files/{ids[3]}/zip").status_code == 404
    assert _mine(user, t["id"])["downloads"] == 0                    # 목록 보기는 받기로 안 셈
    user.patch(f"/api/transfers/{t['id']}", json={"password": "lock1"})
    with TestClient(mod.app) as b:
        assert b.get(f"/api/r/{t['id']}/files/{ids[0]}/zip").status_code in (401, 403)


def test_request_rules(user, mod):
    rid = user.post("/api/requests", json={"title": "사진", "days": 1, "accept": "photo", "need_name": True, "guide": "원본으로"}).json()["id"]
    with TestClient(mod.app) as a:
        i = a.get(f"/api/req/{rid}").json()
        assert i["accept"] == "photo" and i["need_name"] and i["guide"] == "원본으로" and "heic" in i["exts"]
        up = lambda **b: a.post(f"/api/req/{rid}/transfers", json=b).status_code
        assert up(files=[{"name": "a.jpg", "size": 3}]) == 400                                # 이름 없음
        assert up(name="김", files=[{"name": "a.exe", "size": 3}]) == 400
        assert up(name="김", files=[{"name": "a.JPG", "size": 3}]) == 200
    assert user.post("/api/requests", json={"accept": "weird"}).status_code == 200            # 모르는 값은 전부 받기
