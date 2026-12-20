"""메모, 만료 임박 알림, 관리자 실시간 현황"""
import asyncio
import time

from test_api import make, upload_all
from test_push import EP, Browser


def test_note_shown_and_validated(user, anon):
    t = make(user, [{"name": "a.txt", "size": 2}], note="  회의 자료예요\n\n\n둘째 줄\u202e\n셋째\n넷째  ")
    upload_all(user, t, [b"hi"])
    d = anon.get(f"/api/r/{t['id']}").json()
    assert d["note"] == "회의 자료예요\n둘째 줄\n셋째"          # 빈 줄·제어 문자 빼고 3줄까지
    r = user.post("/api/transfers", json={"files": [{"name": "a", "size": 1}], "note": "가" * 201}, headers={"Accept-Language": "en"})
    assert r.status_code == 400 and r.json()["detail"] == "Notes can be up to 200 characters."
    # 비밀번호 걸린 전송은 열기 전엔 메모도 숨김
    t2 = make(user, [{"name": "b.txt", "size": 2}], note="비밀", password="abcd")
    assert "note" not in anon.get(f"/api/r/{t2['id']}").json()


def test_warn_expiring_once(user, anon, mod, monkeypatch):
    sent = []

    class R:
        status = 201
        def __enter__(self): return self
        def __exit__(self, *a): return False
    monkeypatch.setattr(mod.webpush.urllib.request, "urlopen", lambda rq, timeout=0: (sent.append(rq), R())[1])
    br = Browser()
    user.post("/api/push/subscribe", json=br.sub(), headers={"Accept-Language": "ko"})
    t = make(user, [{"name": "보고서.pdf", "size": 2}])
    upload_all(user, t, [b"hi"])
    now = int(time.time())
    mod.q("UPDATE transfers SET created=?, expires=? WHERE id=?", (now - 7200, now + 1500, t["id"]))
    asyncio.run(mod.warn_expiring())
    mine = [rq for rq in sent if br.decrypt(rq.data)["tag"] == "exp-" + t["id"]]
    assert len(mine) == 1
    msg = br.decrypt(mine[0].data)
    assert "보고서.pdf" in msg["body"] and "25분 뒤에 지워져요" in msg["body"]
    asyncio.run(mod.warn_expiring())                      # 두 번째에는 다시 안 보냄
    assert len([rq for rq in sent if br.decrypt(rq.data)["tag"] == "exp-" + t["id"]]) == 1
    # 누가 이미 받은 전송은 알리지 않음
    t2 = make(user, [{"name": "b.txt", "size": 2}]); upload_all(user, t2, [b"hi"])
    anon.get(f"/d/{t2['id']}/{t2['files'][0]['id']}")
    mod.q("UPDATE transfers SET created=?, expires=? WHERE id=?", (now - 7200, now + 1500, t2["id"]))
    n = len(sent); asyncio.run(mod.warn_expiring())
    assert not [rq for rq in sent[n:] if br.decrypt(rq.data)["tag"] == "exp-" + t2["id"]]
    user.post("/api/push/unsubscribe", json={"endpoint": EP})


def test_admin_live(anon, user):
    assert anon.get("/api/admin/live").status_code in (401, 403)
    assert anon.post("/api/admin/login", json={"password": "admin-pw"}).status_code == 200
    d = anon.get("/api/admin/live").json()
    assert set(d) >= {"uploading", "online", "live_transfers", "today"} and d["today"]["transfers"] >= 0


def test_owner_downloads_own_transfer(user, anon, mod):
    """카카오 로그인한 보낸 사람 본인: 비밀번호·받기 횟수 없이 받고, 횟수·기록·알림에 안 셈. 남은 여전히 막힘"""
    data = b"owner-data"
    t = make(user, [{"name": "a.txt", "size": len(data)}, {"name": "b.txt", "size": 2}], password="abcd", max_downloads=1)
    upload_all(user, t, [data, b"hi"])
    tid, fid = t["id"], t["files"][0]["id"]
    d = user.get(f"/api/r/{tid}").json()
    assert d["mine"] is True and d["locked"] is False and all(f["left"] is None for f in d["files"])
    for _ in range(3):                                         # 횟수 1번짜리지만 본인은 몇 번이든
        assert user.get(f"/d/{tid}/{fid}").content == data
    assert user.get(f"/d/{tid}/all.zip").status_code == 200
    assert user.get(f"/p/{tid}/{fid}").status_code == 200     # 횟수 제한 전송도 본인은 미리보기
    assert mod.q("SELECT downloads FROM files WHERE id=?", (fid,), one=True)["downloads"] == 0
    assert user.get(f"/api/transfers/{tid}/events").json()["events"] == []
    # 남(로그인 안 함)은 여전히 비밀번호 필요
    assert anon.get(f"/api/r/{tid}").json()["locked"] is True
    assert anon.get(f"/d/{tid}/{fid}").status_code in (401, 403)


def test_owner_text_not_counted(user, mod):
    r = user.post("/api/transfers", json={"text": "비밀 메모", "max_downloads": 1}).json()
    for _ in range(2):
        assert user.post(f"/api/r/{r['id']}/text").json()["text"] == "비밀 메모"
    assert user.get(f"/api/transfers/{r['id']}/events").json()["events"] == []
