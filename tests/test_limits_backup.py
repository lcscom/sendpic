"""받기 횟수 제한 우회(Range·동시 요청), 이어받기 자격, 외부 백업·복원"""
import io
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from test_api import upload_all
from test_storage import conf, s3  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]


def _send(user, data, n=1, **kw):
    t = user.post("/api/transfers", json=dict({"max_downloads": n, "files": [{"name": k, "size": len(v)} for k, v in data]}, **kw)).json()
    upload_all(user, t, [v for _, v in data])
    return t["id"], [f["id"] for f in t["files"]]


def ip(n):
    return {"CF-Connecting-IP": f"203.0.113.{n}"}


def test_range_header_cannot_skip_limit(user, mod):
    tid, (a, b) = _send(user, [("a.txt", b"SECRET"), ("b.txt", b"bbb")])
    c, other = TestClient(mod.app), TestClient(mod.app)
    # ZIP 은 Range 를 붙여도 매번 셈
    r = c.get(f"/d/{tid}/all.zip?ids={b}", headers={"Range": "bytes=1-", **ip(1)})
    assert r.status_code == 200
    assert c.get(f"/d/{tid}/all.zip?ids={b}", headers={"Range": "bytes=1-", **ip(1)}).status_code == 410
    # 파일: 처음부터 Range 로 와도 1회로 셈 → 같은 사람은 이어받기 가능, 다른 사람은 막힘
    assert c.get(f"/d/{tid}/{a}", headers={"Range": "bytes=1-", **ip(1)}).content == b"ECRET"
    assert mod.q("SELECT downloads FROM files WHERE id=?", (a,), one=True)["downloads"] == 1
    assert c.get(f"/d/{tid}/{a}", headers={"Range": "bytes=3-", **ip(1)}).status_code == 206
    assert c.get(f"/d/{tid}/{a}", headers={"Range": "bytes=3-", **ip(9)}).status_code == 206     # 와이파이→LTE: 쿠키로 이어받기
    assert c.get(f"/d/{tid}/{a}", headers=ip(1)).status_code == 410
    assert other.get(f"/d/{tid}/{a}", headers={"Range": "bytes=1-", **ip(2)}).status_code == 410
    mod.cleanup()
    assert mod.q("SELECT 1 FROM transfers WHERE id=?", (tid,))                    # 이어받을 15분 동안은 남김
    mod.q("UPDATE events SET at=at-1000 WHERE tid=?", (tid,)); mod.cleanup()
    assert not mod.q("SELECT 1 FROM transfers WHERE id=?", (tid,))


def test_parallel_downloads_respect_limit(user, mod):
    tid, (a,) = _send(user, [("a.txt", b"x" * 100)], n=2)
    codes = []

    def go(i):
        codes.append(TestClient(mod.app).get(f"/d/{tid}/{a}", headers=ip(20 + i)).status_code)
    th = [threading.Thread(target=go, args=(i,)) for i in range(8)]
    [x.start() for x in th]; [x.join() for x in th]
    assert sorted(codes) == [200, 200] + [410] * 6


def test_jpg_failure_gives_count_back(user, mod):
    if not mod.HEIF_OK:
        pytest.skip("pillow-heif 없음")
    from PIL import Image
    b = io.BytesIO(); Image.new("RGB", (32, 32), "#3346e8").save(b, format="HEIF")
    tid, (bad, good) = _send(user, [("bad.heic", b"not an image"), ("ok.heic", b.getvalue())])
    c = TestClient(mod.app)
    assert c.get(f"/d/{tid}/{bad}/jpg", headers=ip(3)).status_code == 422
    assert c.get(f"/d/{tid}/{bad}", headers=ip(3)).status_code == 200           # 변환에 실패해도 원본을 받을 기회가 남음
    assert c.get(f"/d/{tid}/{good}/jpg", headers=ip(3)).status_code == 200
    assert c.get(f"/d/{tid}/{good}/jpg", headers=ip(3)).status_code == 410


def test_offsite_backup_and_restore(anon, mod, s3, tmp_path):  # noqa: F811
    assert anon.post("/api/admin/login", json={"password": "admin-pw"}).status_code == 200
    assert anon.post("/api/admin/backups/offsite").status_code == 400           # 저장소 연결 전
    sec = {x["id"]: x for x in anon.get("/api/admin/security").json()["items"]}
    assert sec["backup"]["level"] == "warn"
    assert anon.put("/api/admin/storage", json=conf("admin-bucket")).json()["ok"]
    try:
        for d in range(1, 10):
            s3.put_object(Bucket="admin-bucket", Key=f"sendpic/_backup/sendpic-202001{d:02d}.db.enc", Body=b"old")
        r = anon.post("/api/admin/backups/offsite")
        assert r.status_code == 200 and r.json()["ok"], r.text
        keys = sorted(o["Key"] for o in s3.list_objects_v2(Bucket="admin-bucket", Prefix="sendpic/_backup/")["Contents"])
        assert len(keys) == mod.cfg("backup_keep") and time.strftime("%Y%m%d") in keys[-1]      # 최근 N개만
        blob = s3.get_object(Bucket="admin-bucket", Key=keys[-1])["Body"].read()
        assert blob[:4] == b"SPB1" and b"SQLite format" not in blob and b"dev-user" not in blob
        assert {x["id"]: x for x in anon.get("/api/admin/security").json()["items"]}["backup"]["level"] == "ok"
        # 새 서버에서 되돌리기
        data = tmp_path / "data"; data.mkdir(); enc = tmp_path / "b.db.enc"; enc.write_bytes(blob)
        (data / "sendpic.db").write_bytes(b"")
        env = tmp_path / "env"; tool = [sys.executable, str(ROOT / "tools/restore_backup.py"), str(enc), "--data", str(data), "--env", str(env), "--no-service"]
        env.write_text("SENDPIC_SECRET=wrong\n")
        assert subprocess.run(tool, capture_output=True).returncode != 0         # 다른 키로는 못 풂
        env.write_text("SENDPIC_SECRET=test-secret\n")
        p = subprocess.run(tool, capture_output=True, text=True)
        assert p.returncode == 0 and "되돌렸어요" in p.stdout, p.stderr
        import sqlite3
        got = sqlite3.connect(data / "sendpic.db").execute("SELECT COUNT(*) FROM users").fetchone()[0]
        assert got == mod.q("SELECT COUNT(*) c FROM users", one=True)["c"]
        assert list(data.glob("sendpic.db.before-*"))
        enc.write_bytes(b"garbage")
        assert subprocess.run(tool, capture_output=True).returncode != 0         # 깨진 파일이면 지금 DB 를 건드리지 않음
        assert sqlite3.connect(data / "sendpic.db").execute("SELECT COUNT(*) FROM users").fetchone()[0] == got
    finally:
        anon.delete("/api/admin/storage")
