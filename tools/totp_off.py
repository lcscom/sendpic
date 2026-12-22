#!/usr/bin/env python3
"""관리자 2단계 인증 강제 해제 — 인증 앱과 복구 코드를 모두 잃었을 때 서버에서 실행

  sudo python3 /opt/sendpic-src/tools/totp_off.py [데이터 폴더, 기본 /var/lib/sendpic]
"""
import sqlite3
import sys
import time
from pathlib import Path

db = Path(sys.argv[1] if len(sys.argv) > 1 else "/var/lib/sendpic") / "sendpic.db"
if not db.exists():
    sys.exit(f"DB 를 찾지 못했어요: {db}")
c = sqlite3.connect(db, timeout=20)
n = c.execute("DELETE FROM settings WHERE key='_admin_totp'").rowcount
if n:
    c.execute("INSERT INTO audit(at,actor,action) VALUES(?,?,?)", (int(time.time()), "server", "관리자 2단계 인증 강제 해제"))
c.commit()
print("2단계 인증을 껐어요. 비밀번호로 로그인한 뒤 다시 켜세요." if n else "2단계 인증이 켜져 있지 않아요.")
