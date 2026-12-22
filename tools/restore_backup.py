#!/usr/bin/env python3
"""DB 백업 되돌리기 — 자동 백업(.db)이나 외부 저장소 백업(.db.enc)

  sudo /opt/sendpic/venv/bin/python /opt/sendpic-src/tools/restore_backup.py            # 이 서버의 백업 목록
  sudo /opt/sendpic/venv/bin/python /opt/sendpic-src/tools/restore_backup.py 파일경로    # 되돌리기

지금 DB 는 지우지 않고 sendpic.db.before-날짜 로 남겨요. .enc 는 백업할 때의 SENDPIC_SECRET 이 필요해요(/etc/sendpic.env).
옵션: --data 폴더  --env 파일  --no-service(서비스를 멈추고 켜지 않음)
"""
import argparse
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
ap = argparse.ArgumentParser()
ap.add_argument("file", nargs="?")
ap.add_argument("--data", default="/var/lib/sendpic")
ap.add_argument("--env", default="/etc/sendpic.env")
ap.add_argument("--no-service", action="store_true")
a = ap.parse_args()
data = Path(a.data)
if not a.file:
    for f in sorted((data / "backups").glob("sendpic-*.db"), reverse=True):
        print(f"{f}  {f.stat().st_size / 1024:.0f}KB  {time.strftime('%Y-%m-%d %H:%M', time.localtime(f.stat().st_mtime))}")
    sys.exit(0)
src = Path(a.file)
blob = src.read_bytes()
if blob[:4] == b"SPB1":
    import storage
    sec = next((x.split("=", 1)[1].strip().strip("\"'") for x in Path(a.env).read_text().splitlines() if x.startswith("SENDPIC_SECRET=")), "")
    try:
        blob = storage.open_backup(blob, sec.encode())
    except Exception:
        sys.exit("백업을 풀지 못했어요. 백업할 때의 SENDPIC_SECRET 이 맞는지 확인하세요.")
fd, tmp = tempfile.mkstemp(dir=data, suffix=".restore")
with os.fdopen(fd, "wb") as fh:
    fh.write(blob)
try:
    c = sqlite3.connect(tmp)
    ok = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    users, tr = (c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("users", "transfers"))
    c.close()
except sqlite3.DatabaseError:
    ok = False
if not ok:
    os.unlink(tmp)
    sys.exit("백업 파일이 깨졌거나 샌드픽 DB 가 아니에요. 지금 DB 는 그대로예요.")
db = data / "sendpic.db"
if not a.no_service:
    subprocess.run(["systemctl", "stop", "sendpic"], check=True)
own = (db if db.exists() else data).stat()
if db.exists():
    old = data / f"sendpic.db.before-{time.strftime('%Y%m%d-%H%M%S')}"
    c = sqlite3.connect(db); c.execute("PRAGMA wal_checkpoint(TRUNCATE)"); c.close()
    shutil.copy2(db, old); os.chown(old, own.st_uid, own.st_gid)
    print("지금 DB 보관:", old)
for x in ("sendpic.db-wal", "sendpic.db-shm"):
    (data / x).unlink(missing_ok=True)
os.chown(tmp, own.st_uid, own.st_gid); os.chmod(tmp, 0o600)
os.replace(tmp, db)
if not a.no_service:
    subprocess.run(["systemctl", "start", "sendpic"], check=True)
print(f"되돌렸어요: 사용자 {users}명, 전송 {tr}건")
