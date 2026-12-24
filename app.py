"""
샌드픽(SendPic) — s.withpic.app 파일 전송 서버

보내기 : 카카오 로그인 필수. 업로드 시작 즉시 6자리 인증번호(30초마다 갱신) + QR 발급
받기   : 로그인 없이 인증번호 6자리 입력 또는 QR 스캔 → 바로 다운로드
같은 망: LocalSend처럼 '주변 기기' 자동 표시 → WebRTC로 기기 간 직접 전송(서버 미경유)
보관   : 서버 VM 디스크, 기본 7일 후 자동 삭제 (다운로드 횟수 제한 옵션)

참고 오픈소스 로직
- LocalSend      : 주변 기기 발견(별칭·기기종류), 요청→수락/거절 세션, 같은 망 직접 전송
- PairDrop       : 브라우저에서는 공인 IP 기준 같은 망 그룹 + WebRTC 시그널링
- PsiTransfer    : 오프셋 기반 이어 올리기(tus 방식), 1회 다운로드
- Send/SkySend   : 다운로드 횟수 제한, 보낸 사람 삭제, 내 전송 기록
"""
import asyncio
import itertools
import base64
import hashlib
import hmac
import io
import tempfile
import ipaddress
import json
import os
import re
import secrets
import shutil
import sqlite3
import threading
import time
import urllib.parse
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import segno
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.datastructures import MutableHeaders
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse, RedirectResponse,
                               Response, StreamingResponse)

# ---------------------------------------------------------------- 설정 (/etc/sendpic.env)
E = os.environ.get
DATA_DIR = Path(E("SENDPIC_DATA", "/var/lib/sendpic"))
BASE_URL = E("SENDPIC_BASE_URL", "https://s.withpic.app").rstrip("/")
ENV_BASE_URL = BASE_URL     # 관리자 설정 '사이트 주소'가 비어 있으면 이 값


def _load_secret() -> bytes:
    """서명·암호화 키. 환경변수가 없으면 데이터 폴더의 .secret(0600)에 한 번 만들어 계속 씀 (F7)
    — 재시작마다 바뀌면 모든 로그인이 풀리고 저장소 설정을 풀 수 없게 됨"""
    v = E("SENDPIC_SECRET", "").strip()
    if v:
        return v.encode()
    f = DATA_DIR / ".secret"
    try:
        old = f.read_text().strip()
        if len(old) >= 32:
            return old.encode()
    except OSError:
        pass
    v = secrets.token_hex(32)
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(v)
    except OSError:
        print("[sendpic] 경고: SENDPIC_SECRET 이 없고 .secret 도 저장하지 못했어요 — 재시작하면 로그인이 풀려요", flush=True)
    return v.encode()


SECRET = _load_secret()
SECRET_FROM = "env" if E("SENDPIC_SECRET", "").strip() else "file"
KAKAO_KEY = E("KAKAO_REST_API_KEY", "")
KAKAO_SECRET = E("KAKAO_CLIENT_SECRET", "")
KAKAO_JS_KEY = E("KAKAO_JS_KEY", "")                       # 카카오톡 공유 버튼용 (선택)
ADMIN_IDS = {x.strip() for x in E("SENDPIC_ADMIN_KAKAO_IDS", "").split(",") if x.strip()}
USER_QUOTA = int(float(E("SENDPIC_USER_QUOTA_GB", "100")) * 1024**3)   # 사용자별 보관 용량 한도
CLAMD = E("SENDPIC_CLAMD", "")                 # 바이러스 검사(선택): /run/clamav/clamd.ctl 또는 127.0.0.1:3310
SCAN_STRICT = E("SENDPIC_SCAN_STRICT", "") == "1"   # 1이면 검사 실패(크기 초과 등)도 받기 차단
METRICS_TOKEN = E("SENDPIC_METRICS_TOKEN", "")
ALLOWED_IDS = {x.strip() for x in E("SENDPIC_ALLOWED_KAKAO_IDS", "").split(",") if x.strip()}
TTL_SEC = int(min(1.0, float(E("SENDPIC_TTL_DAYS", "1"))) * 86400)   # 기본 보관: 최대 하루 (로직 고정)
PREMIUM_SEC = int(float(E("SENDPIC_PREMIUM_DAYS", "7")) * 86400)        # 픽으로 늘리는 보관 기간
# 큰 전송 정책: 합계가 BIG_BYTES 이상이면 보관 기간을 BIG_TTL 이하로 강제 (연장 불가). 디스크를 빨리 비우기 위함
BIG_BYTES = int(float(E("SENDPIC_BIG_GB", "1")) * 1024**3)
BIG_TTL = int(min(24.0, float(E("SENDPIC_BIG_TTL_HOURS", "24"))) * 3600)
PIN_TTL = int(E("SENDPIC_PIN_SECONDS", "30"))
MAX_TRANSFER = int(float(E("SENDPIC_MAX_GB", "10")) * 1024**3)
MAX_FILES = int(E("SENDPIC_MAX_FILES", "200"))
MIN_FREE = int(float(E("SENDPIC_MIN_FREE_GB", "5")) * 1024**3)
_LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "testserver")
_base_host = (urllib.parse.urlsplit(BASE_URL).hostname or "").lower()
DEV_REQUESTED = E("SENDPIC_DEV", "") == "1"
# 로컬 테스트용(카카오 없이 로그인). 실수로 운영 서버에 켜도 동작하지 않도록 사이트 주소가 로컬일 때만 (F7)
DEV_INSECURE = DEV_REQUESTED and (_base_host in _LOCAL_HOSTS or _base_host.endswith((".localhost", ".test")))
if DEV_REQUESTED and not DEV_INSECURE:
    print(f"[sendpic] 경고: SENDPIC_DEV=1 이지만 사이트 주소({_base_host})가 로컬이 아니라 개발용 로그인을 끕니다", flush=True)
SESSION_SEC = 30 * 86400
CHUNK_SIZE = int(float(E("SENDPIC_CHUNK_MB", "8")) * 1024 * 1024)  # 병렬 업로드 조각 기본값
CHUNK_MIN, CHUNK_LIMIT = 1024 * 1024, 64 * 1024 * 1024            # 파일별 조각 크기 허용 범위 (Cloudflare 100MB 제한 이하)
FOLLOW_IDLE_SEC = 600                 # 올라오는 대로 받기: 이 시간 동안 새 데이터가 없으면 끊음
STALE_UPLOAD_SEC = 24 * 3600
STALE_ADD_SEC = 6 * 3600                 # 보낸 전송에 더하다 멈춘 파일, 요청 링크로 올리다 만 전송
REDIRECT_URI = BASE_URL + "/auth/kakao/callback"

FILES_DIR = DATA_DIR / "files"
STATIC_DIR = Path(__file__).parent / "static"
PIN_RE = re.compile(r"^\d{6}$")
TID_RE = re.compile(r"^[A-Za-z0-9_-]{16,40}$")
FILES_DIR.mkdir(parents=True, exist_ok=True)

_lock = threading.Lock()
_db = sqlite3.connect(DATA_DIR / "sendpic.db", check_same_thread=False, isolation_level=None)
_db.row_factory = sqlite3.Row
_db.executescript("""
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS users(kakao_id TEXT PRIMARY KEY, nickname TEXT, image TEXT,
    created INTEGER, last_login INTEGER);
CREATE TABLE IF NOT EXISTS transfers(id TEXT PRIMARY KEY, owner TEXT NOT NULL, created INTEGER NOT NULL,
    expires INTEGER NOT NULL, status TEXT NOT NULL, total INTEGER NOT NULL, max_dl INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY AUTOINCREMENT, tid TEXT NOT NULL, name TEXT NOT NULL,
    size INTEGER NOT NULL, received INTEGER NOT NULL DEFAULT 0, downloads INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS pins(pin TEXT PRIMARY KEY, tid TEXT NOT NULL, expires INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS chunks(fid INTEGER NOT NULL, idx INTEGER NOT NULL, len INTEGER NOT NULL,
    PRIMARY KEY(fid, idx));
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, tid TEXT NOT NULL, fid INTEGER,
    kind TEXT NOT NULL, name TEXT, device TEXT, who TEXT, state TEXT NOT NULL, at INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS events_tid ON events(tid);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS client_errors(id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, sig TEXT NOT NULL,
    first_at INTEGER NOT NULL, last_at INTEGER NOT NULL, n INTEGER NOT NULL DEFAULT 1, msg TEXT, src TEXT, page TEXT, ua TEXT,
    UNIQUE(day, sig));
CREATE TABLE IF NOT EXISTS pick_log(id INTEGER PRIMARY KEY AUTOINCREMENT, kakao_id TEXT NOT NULL, at INTEGER NOT NULL,
    delta INTEGER NOT NULL, balance INTEGER NOT NULL, reason TEXT, ref TEXT);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL, actor TEXT, action TEXT, target TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS daily(day TEXT NOT NULL, key TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(day, key));
CREATE TABLE IF NOT EXISTS ads(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, link TEXT NOT NULL, placement TEXT NOT NULL,
    weight INTEGER NOT NULL DEFAULT 1, starts INTEGER, ends INTEGER, active INTEGER NOT NULL DEFAULT 1, img TEXT,
    impressions INTEGER NOT NULL DEFAULT 0, clicks INTEGER NOT NULL DEFAULT 0, created INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS reports(id INTEGER PRIMARY KEY AUTOINCREMENT, tid TEXT NOT NULL, reason TEXT NOT NULL, detail TEXT,
    who TEXT, at INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'open', owner TEXT, summary TEXT);
CREATE TABLE IF NOT EXISTS push_subs(endpoint TEXT PRIMARY KEY, kakao_id TEXT NOT NULL, p256dh TEXT NOT NULL,
    auth TEXT NOT NULL, lang TEXT NOT NULL DEFAULT 'ko', created INTEGER NOT NULL, last_ok INTEGER);
CREATE INDEX IF NOT EXISTS push_owner ON push_subs(kakao_id);
CREATE TABLE IF NOT EXISTS stores(id INTEGER PRIMARY KEY AUTOINCREMENT, owner TEXT NOT NULL, conf TEXT NOT NULL,
    created INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS requests(id TEXT PRIMARY KEY, owner TEXT NOT NULL, title TEXT, created INTEGER NOT NULL,
    expires INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1, uploads INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS user_stats(kakao_id TEXT NOT NULL, month TEXT NOT NULL, sent INTEGER NOT NULL DEFAULT 0,
    bytes INTEGER NOT NULL DEFAULT 0, got INTEGER NOT NULL DEFAULT 0, inbox INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(kakao_id, month));
CREATE INDEX IF NOT EXISTS files_tid ON files(tid);
CREATE INDEX IF NOT EXISTS tr_owner ON transfers(owner);
""")


for _tbl, _col, _ddl in (("files", "chunk_size", "INTEGER NOT NULL DEFAULT 0"),
                         ("files", "contig", "INTEGER NOT NULL DEFAULT 0"),
                         ("files", "path", "TEXT NOT NULL DEFAULT ''"),      # 폴더 보내기: 상대 경로
                         ("files", "fp", "TEXT NOT NULL DEFAULT ''"),        # 이어 올리기용 파일 지문
                         ("transfers", "kind", "TEXT NOT NULL DEFAULT 'files'"),
                         ("transfers", "text", "TEXT"),
                         ("transfers", "pw_hash", "TEXT"),                    # 비밀번호 보호 (scrypt)
                         ("transfers", "pw_salt", "TEXT"),
                         ("transfers", "scan", "TEXT NOT NULL DEFAULT ''"),   # ''|pending|clean|infected|error
                         ("transfers", "scan_detail", "TEXT"),
                         ("transfers", "big_since", "INTEGER"),
                         ("transfers", "premium", "INTEGER NOT NULL DEFAULT 0"),
                         ("transfers", "note", "TEXT"),                       # 보낸 사람 메모 (받는 화면에 표시)
                         ("transfers", "store_id", "INTEGER"),                # 외부 저장소 (stores.id), 없으면 서버 디스크
                         ("files", "rkey", "TEXT"),                           # 외부 저장소의 객체 키
                         ("files", "rstate", "TEXT NOT NULL DEFAULT ''"),     # ''=서버 디스크, up=저장소로 옮김
                         ("files", "rerr", "TEXT"),
                         ("files", "rnext", "INTEGER NOT NULL DEFAULT 0"),
                         ("transfers", "warned", "INTEGER NOT NULL DEFAULT 0"),  # 만료 임박 알림을 보냈는지
                         ("requests", "accept", "TEXT NOT NULL DEFAULT ''"),   # 요청 링크: '' 전부 | photo | doc
                         ("requests", "need_name", "INTEGER NOT NULL DEFAULT 0"),
                         ("requests", "guide", "TEXT"),
                         ("transfers", "up_at", "INTEGER NOT NULL DEFAULT 0"),    # 마지막으로 조각이 올라온 때 (멈춘 업로드 판단)
                         ("transfers", "done_at", "INTEGER"),                 # 처음 다 올라온 때. 있으면 이미 받는 사람에게 나간 전송
                         ("transfers", "ttl", "INTEGER NOT NULL DEFAULT 0"),  # 고른 보관 시간(초)
                         ("transfers", "cid", "TEXT"),                        # 만들기 요청 번호 (응답만 끊겨 다시 보내도 전송이 두 개 생기지 않게)
                         ("transfers", "via_req", "TEXT"),                    # 파일 요청 링크로 받은 전송 (requests.id)
                         ("transfers", "from_name", "TEXT"),                  # 요청 링크로 올린 사람이 적은 이름
                         ("transfers", "one_device", "INTEGER NOT NULL DEFAULT 0"),  # 처음 연 한 기기에서만 받기
                         ("transfers", "dev_lock", "TEXT"),
                         ("files", "sha256", "TEXT NOT NULL DEFAULT ''"),     # 파일 지문 (받는 사람이 확인)
                         ("users", "api_token", "TEXT"),                      # 터미널 보내기 토큰의 SHA-256
                         ("users", "blocked", "INTEGER NOT NULL DEFAULT 0"),   # 차단: 로그인·보내기 불가
                         ("users", "ad_free", "INTEGER NOT NULL DEFAULT 0"),
                         ("users", "picks", "INTEGER NOT NULL DEFAULT 0")):  # 광고 없음 (유료 플랜 대비)
    if _col not in [r[1] for r in _db.execute(f"PRAGMA table_info({_tbl})").fetchall()]:
        _db.execute(f"ALTER TABLE {_tbl} ADD COLUMN {_col} {_ddl}")
        if _col == "done_at":
            _db.execute("UPDATE transfers SET done_at=created WHERE status='ready' OR id IN (SELECT tid FROM events)")


ADMIN_PASSWORD = E("SENDPIC_ADMIN_PASSWORD", "")
ENV_ADMIN_IDS = set(ADMIN_IDS)
APP_VERSION = "2026.12.20.2"
STARTED = int(time.time())

# key: (형식, 기본값, 이름, 묶음, 설명)
SETTINGS = {
    "ttl_days": ("float", TTL_SEC / 86400, "기본 보관 기간(일)", "전송", "무료로 보관하는 기간. 최대 1일 — 그보다 길게는 픽으로만"),
    "pin_seconds": ("int", PIN_TTL, "번호 유효 시간(초)", "전송", "6자리 받을 번호가 바뀌는 간격"),
    "max_gb": ("float", MAX_TRANSFER / 1024**3, "전송 1건 최대 용량(GB)", "전송", ""),
    "max_files": ("int", MAX_FILES, "전송 1건 최대 파일 수", "전송", ""),
    "quota_gb": ("float", USER_QUOTA / 1024**3, "사용자별 보관 한도(GB)", "전송", "한 사람이 동시에 보관할 수 있는 총 용량"),
    "premium_days": ("float", PREMIUM_SEC / 86400, "픽 보관 기간(일)", "픽", "픽을 쓰면 보관을 지금부터 이 기간으로 늘림"),
    "extend_cost": ("int", 10, "보관 연장 가격(픽)", "픽", "전송 1건을 픽 보관 기간으로 늘리는 데 드는 픽"),
    "welcome_picks": ("int", 0, "가입 축하 픽", "픽", "처음 로그인한 사용자에게 한 번 주는 픽. 0이면 없음"),
    "pick_packages": ("list", ["10:1000", "30:2500", "100:7000"], "픽 상품", "픽", "'픽:원' 형식으로 한 줄에 하나. 충전 화면에 이 순서로 보임"),
    "pay_url": ("str", "", "결제 주소", "픽", "충전하기를 누르면 열 결제 페이지(https). 사용자 회원번호·상품이 ?uid=&picks=&won= 로 붙음. 비우면 '준비 중' 안내"),
    "big_gb": ("float", BIG_BYTES / 1024**3, "큰 전송 기준(GB)", "전송", "합계가 이 크기 이상인 전송은 아래 시간 안에 반드시 삭제 (보관 연장 불가)"),
    "big_ttl_hours": ("float", BIG_TTL / 3600, "큰 전송 보관 시간", "전송", "1~24시간. 이미 올라온 큰 전송에도 바로 적용"),
    "min_free_gb": ("float", MIN_FREE / 1024**3, "디스크 여유 하한(GB)", "전송", "남은 공간이 이보다 적으면 새 업로드를 막음"),
    "rate_per_hour": ("int", 60, "사용자별 시간당 전송 수", "전송", "한 사람이 1시간에 만들 수 있는 전송(파일·텍스트) 수. 스팸 방지"),
    "auto_update": ("bool", True, "자동 업데이트 (3분마다)", "운영", "GitHub 에 새 버전이 올라오면 3분 안에 받아 설치. 새 버전이 실행되지 않으면 이전 버전으로 자동으로 되돌림"),
    "update_approval": ("bool", False, "업데이트 설치 전 승인", "운영", "켜면 3분마다 새 버전을 확인만 하고, 설치는 관리자가 '지금 업데이트'를 눌러야 해요 (운영 서버 권장: 저장소가 탈취돼도 바로 설치되지 않음)"),
    "pin_surge": ("int", 120, "번호 실패 급증 기준(10분)", "보안", "모든 접속을 합쳐 10분 동안 번호를 이만큼 이상 틀리면 급증으로 보고, IP마다 3번만 허용하고 관리자 화면에 경고. 0이면 끔"),
    "bot_mode": ("choice:adaptive,always,off", "adaptive", "봇 확인 방식", "봇 방지", "adaptive=자동화 도구 표식·연속 실패·대입 급증 때만 확인, always=번호 받기·비밀번호·신고·관리자 로그인마다 확인, off=끔"),
    "turnstile_site_key": ("str", "", "Turnstile 사이트 키", "봇 방지", "Cloudflare 대시보드 > Turnstile > 사이트 추가(위젯 모드: 관리형). 넣으면 의심스러운 요청에 '사람 확인' 창을 띄워요"),
    "turnstile_secret": ("secret", "", "Turnstile 비밀 키", "봇 방지", "같은 화면의 Secret key. 서버가 Cloudflare 에 토큰을 확인할 때만 써요"),
    "block_automation": ("bool", True, "자동화 도구 차단", "봇 방지", "curl·python-requests·헤드리스 브라우저처럼 보이는 요청: Turnstile 이 있으면 확인을 요구하고, 없으면 거절"),
    "nearby_max": ("int", 6, "같은 망 자동 묶기 최대 기기 수", "보안", "같은 공인 IP에 동시에 이보다 많은 기기가 있으면 회사망·통신사 공유 IP로 보고 '주변 기기' 목록을 보여 주지 않아요 (번호·QR 로는 계속 보냄). 0이면 주변 기기 기능 끔"),
    "backup_keep": ("int", 7, "자동 백업 보관 개수", "운영", "하루 한 번 DB를 자동 백업해 최근 N개를 남김. 0이면 끔"),
    "log_days": ("int", 90, "받기 기록 보관(일)", "운영", "받은 기록·처리 끝난 신고를 이 기간이 지나면 정리 (감사 로그는 1년)"),
    "allowed_ids": ("list", sorted(ALLOWED_IDS), "업로드 허용 카카오 회원번호", "사용자", "비우면 카카오 로그인한 누구나 보낼 수 있음"),
    "admin_ids": ("list", [], "관리자 카카오 회원번호(추가)", "사용자", "환경변수 SENDPIC_ADMIN_KAKAO_IDS 에 더해 관리자로 인정"),
    "ads_enabled": ("bool", True, "광고 표시", "광고", "끄면 모든 광고 자리가 비어요"),
    "adsense_client": ("str", "", "애드센스 게시자 ID", "광고", "ca-pub- 로 시작. 직접 광고가 없을 때 애드센스를 보여 줌"),
    "adsense_slot_home": ("str", "", "애드센스 광고 단위: 홈", "광고", ""),
    "adsense_slot_recv": ("str", "", "애드센스 광고 단위: 받기 화면", "광고", ""),
    "adsense_slot_send": ("str", "", "애드센스 광고 단위: 업로드 대기", "광고", ""),
    "site_url": ("str", "", "사이트 주소", "카카오", "사용자가 접속하는 주소 (예: https://s.withpic.app). 카카오 Redirect URI·받기 링크·QR 이 이 주소로 만들어져요. 비우면 설치할 때 정한 주소"),
    "kakao_rest_key": ("secret", KAKAO_KEY, "카카오 REST API 키", "카카오", "카카오 디벨로퍼스 > 앱 > 앱 키 > REST API 키. 이게 있어야 카카오 로그인(업로드)이 돼요"),
    "kakao_client_secret": ("secret", KAKAO_SECRET, "카카오 Client Secret", "카카오", "카카오 로그인 > 보안 > Client Secret 을 '사용함'으로 켰을 때만"),
    "google_client_id": ("str", "", "구글 OAuth 클라이언트 ID", "구글", "Google Cloud 콘솔 > API 및 서비스 > 사용자 인증 정보 > OAuth 클라이언트 ID(웹 애플리케이션). 넣으면 '구글로 시작하기'가 켜져요"),
    "google_client_secret": ("secret", "", "구글 OAuth 클라이언트 보안 비밀", "구글", "같은 화면의 클라이언트 보안 비밀번호"),
    "kakao_js_key": ("str", KAKAO_JS_KEY, "카카오 JavaScript 키", "카카오", "카카오톡 공유 버튼용. 비우면 버튼 숨김 (플랫폼 > Web 에 사이트 도메인 등록 필요)"),
    "clamd": ("str", CLAMD, "바이러스 검사 clamd 주소", "연동", "/run/clamav/clamd.ctl 또는 127.0.0.1:3310. 비우면 검사 안 함"),
    "metrics_token": ("secret", METRICS_TOKEN, "/metrics 토큰", "연동", "외부 Prometheus 가 /metrics 를 읽을 때 Bearer 토큰. 같은 VM 에서는 필요 없음"),
    "scan_strict": ("bool", SCAN_STRICT, "검사 실패도 받기 차단", "보안", "바이러스 검사를 끝내지 못한 파일도 막음"),
    "push_enabled": ("bool", True, "받기 알림(웹 푸시)", "연동", "받는 사람이 다 받으면 보낸 사람 폰에 알림. 키는 처음 실행 때 자동으로 만들어 저장 (안드로이드 크롬·PC, 아이폰은 홈 화면에 추가한 앱에서 iOS 16.4+)"),
    "notice_text": ("str", "", "공지 문구", "공지", "비우면 공지 띠가 사라짐"),
    "notice_level": ("choice:info,warn", "info", "공지 종류", "공지", "info=안내, warn=주의"),
    "notice_link": ("str", "", "공지 링크", "공지", "누르면 열 주소 (선택)"),
    "contact": ("str", "", "문의 연락처", "정책", "개인정보처리방침·신고 안내에 표시할 이메일"),
}
_settings: dict = {}


def cfg(key):
    return _settings.get(key, SETTINGS[key][1])


def _coerce(key, v):
    kind = SETTINGS[key][0]
    if kind == "int":
        return int(float(v))
    if kind == "float":
        return float(v)
    if kind == "secret":
        return str(v).strip()
    if kind == "bool":
        return v in (True, "1", "true", "on", 1)
    if kind == "list":
        items = v if isinstance(v, list) else str(v).replace("\n", ",").split(",")
        return [str(x).strip() for x in items if str(x).strip()]
    if kind.startswith("choice:"):
        v = str(v)
        if v not in kind.split(":", 1)[1].split(","):
            raise ValueError(key)
        return v
    return str(v).strip()


def apply_settings():
    """DB 설정을 읽어 실행 중 값에 반영 (재시작 없이 적용)"""
    global PREMIUM_SEC, BIG_BYTES, BIG_TTL, TTL_SEC, PIN_TTL, MAX_TRANSFER, MAX_FILES, USER_QUOTA, MIN_FREE, ALLOWED_IDS, ADMIN_IDS, KAKAO_JS_KEY, SCAN_STRICT, \
        KAKAO_KEY, KAKAO_SECRET, CLAMD, METRICS_TOKEN, BASE_URL, REDIRECT_URI, _SELF_ORIGIN
    _settings.clear()
    for r in _db.execute("SELECT key, value FROM settings").fetchall():
        if r[0] in SETTINGS:
            try:
                _settings[r[0]] = _coerce(r[0], json.loads(r[1]))
            except Exception:
                pass
    TTL_SEC = int(min(1.0, cfg("ttl_days")) * 86400)
    PREMIUM_SEC = int(cfg("premium_days") * 86400)
    BIG_BYTES = int(cfg("big_gb") * 1024**3)
    BIG_TTL = int(min(24.0, max(1.0, cfg("big_ttl_hours"))) * 3600)
    PIN_TTL = max(10, int(cfg("pin_seconds")))
    MAX_TRANSFER = int(cfg("max_gb") * 1024**3)
    MAX_FILES = int(cfg("max_files"))
    USER_QUOTA = int(cfg("quota_gb") * 1024**3)
    MIN_FREE = int(cfg("min_free_gb") * 1024**3)
    ALLOWED_IDS = set(cfg("allowed_ids"))
    ADMIN_IDS = ENV_ADMIN_IDS | set(cfg("admin_ids"))
    KAKAO_JS_KEY = cfg("kakao_js_key")
    KAKAO_KEY = cfg("kakao_rest_key")
    KAKAO_SECRET = cfg("kakao_client_secret")
    # 사이트 주소: 카카오 Redirect URI·링크·QR·출처 검사가 모두 이 값을 따름 (재시작 없이 바로 적용)
    BASE_URL = (cfg("site_url") or ENV_BASE_URL).rstrip("/")
    REDIRECT_URI = BASE_URL + "/auth/kakao/callback"
    _u = urllib.parse.urlsplit(BASE_URL)
    _SELF_ORIGIN = f"{_u.scheme}://{_u.netloc}"
    CLAMD = cfg("clamd")
    METRICS_TOKEN = cfg("metrics_token")
    # 자동 업데이트 끄기: root 의 업데이트 스크립트가 이 파일을 보고 건너뜀
    for name, on in (("autoupdate.off", not cfg("auto_update")), ("autoupdate.approve", cfg("update_approval"))):
        try:
            f = DATA_DIR / name
            if on:
                f.touch()
            else:
                f.unlink(missing_ok=True)
        except OSError:
            pass
    SCAN_STRICT = bool(cfg("scan_strict"))


def bump(key, n=1):
    """일별 통계 (전송 삭제 후에도 추이가 남도록 따로 누적)"""
    day = time.strftime("%Y-%m-%d")
    with _lock:
        _db.execute("INSERT INTO daily(day,key,n) VALUES(?,?,?) ON CONFLICT(day,key) DO UPDATE SET n=n+excluded.n", (day, key, n))


def audit(actor, action, target="", detail=""):
    with _lock:
        _db.execute("INSERT INTO audit(at,actor,action,target,detail) VALUES(?,?,?,?,?)",
                    (int(time.time()), actor, action, str(target)[:200], str(detail)[:500]))


def q(sql, args=(), one=False):
    with _lock:
        rows = _db.execute(sql, args).fetchall()
    return (rows[0] if rows else None) if one else rows


apply_settings()


def insert(sql, args):
    with _lock:
        return _db.execute(sql, args).lastrowid


BACKUP_DIR = DATA_DIR / "backups"


def backup_to(dst):
    """실행 중에도 안전한 sqlite 온라인 백업"""
    with _lock:
        b = sqlite3.connect(dst)
        _db.backup(b)
        b.close()


def auto_backup():
    """하루 한 번 DB 자동 백업, 최근 N개만 남김"""
    keep = int(cfg("backup_keep"))
    if keep <= 0:
        return
    BACKUP_DIR.mkdir(exist_ok=True)
    name = BACKUP_DIR / f"sendpic-{time.strftime('%Y%m%d')}.db"
    if not name.exists():
        tmp = name.with_suffix(".tmp")
        backup_to(tmp)
        c = sqlite3.connect(tmp)
        ok = c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"      # 못 쓰는 백업을 남기지 않음
        c.close()
        if not ok:
            tmp.unlink(missing_ok=True)
            print("[sendpic] 경고: DB 백업이 무결성 검사를 통과하지 못했어요", flush=True)
            return
        tmp.replace(name)
    for old in sorted(BACKUP_DIR.glob("sendpic-*.db"))[:-keep]:
        old.unlink(missing_ok=True)
    offsite_backup(name, keep)


def offsite_backup(path, keep) -> dict:
    """공용 저장소(R2·S3)가 연결돼 있으면 백업을 암호화해 버킷에도 보관 — VM 이 통째로 사라져도 복구"""
    c = store_conf(active_store(ADMIN_STORE))
    if not c:
        return {}
    st = _read_setting_json("_offsite") or {}
    if st.get("name") == path.name and st.get("ok") and st.get("bucket") == c["bucket"]:
        return st
    st = {"name": path.name, "bucket": c["bucket"], "at": int(time.time()), "ok": False, "error": ""}
    try:
        st["bytes"] = storage.put_backup(c, path, SECRET, keep)
        st["ok"] = True
    except Exception as e:  # noqa
        st["error"] = storage.explain(e)
        print("offsite backup error:", st["error"], flush=True)
    with _lock:
        _db.execute("INSERT INTO settings(key,value) VALUES('_offsite',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(st),))
    return st


def prune_logs():
    now = int(time.time())
    keep = max(7, int(cfg("log_days"))) * 86400
    q("DELETE FROM events WHERE at<?", (now - keep,))
    q("DELETE FROM reports WHERE status<>'open' AND at<?", (now - keep,))
    q("DELETE FROM audit WHERE at<?", (now - 365 * 86400,))
    q("DELETE FROM client_errors WHERE last_at<?", (now - 30 * 86400,))
    q("DELETE FROM daily WHERE day<?", (time.strftime("%Y-%m-%d", time.localtime(now - 400 * 86400)),))
    for k in [k for k, v in _ad_tokens.items() if v < now]:
        del _ad_tokens[k]
    for k in list(_create_hits):
        _create_hits[k] = [x for x in _create_hits[k] if now - x < 3600]
        if not _create_hits[k]:
            del _create_hits[k]


@asynccontextmanager
async def lifespan(_app):
    async def loop():
        n = 0
        while True:
            try:
                await asyncio.to_thread(cleanup)       # 지울 것이 많아도 다른 요청을 막지 않게
                await resume_scans()
                await warn_expiring()
                if n % 12 == 0:                     # 1시간마다
                    await asyncio.to_thread(auto_backup)
                    prune_logs()
            except Exception as e:  # noqa
                print("cleanup error:", e)
            n += 1
            await asyncio.sleep(300)
    async def offload_loop():
        while True:
            try:
                n = await hash_once() + await offload_once()
            except Exception as e:  # noqa
                print("offload loop error:", e); n = 0
            await asyncio.sleep(2 if n else 15)
    task = asyncio.create_task(loop())
    task2 = asyncio.create_task(offload_loop())
    yield
    task.cancel(); task2.cancel()


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


# ---------------------------------------------------------------- 세션 (HMAC 서명 쿠키)
def _sign(v: str) -> str:
    return hmac.new(SECRET, v.encode(), hashlib.sha256).hexdigest()[:32]


def make_cookie(v: str, ttl: int) -> str:
    raw = base64.urlsafe_b64encode(f"{v}|{int(time.time()) + ttl}".encode()).decode()
    return raw + "." + _sign(raw)


def read_cookie(c: str):
    try:
        raw, sig = c.rsplit(".", 1)
        if not hmac.compare_digest(sig, _sign(raw)):
            return None
        v, exp = base64.urlsafe_b64decode(raw.encode()).decode().rsplit("|", 1)
        return v if int(exp) > time.time() else None
    except Exception:
        return None


def user_from_cookies(cookies):
    kid = read_cookie(cookies.get("sp_sess", ""))
    return q("SELECT * FROM users WHERE kakao_id=?", (kid,), one=True) if kid else None


def require_user(req: Request):
    u = user_from_cookies(req.cookies)
    if not u:
        raise HTTPException(401, "카카오 로그인이 필요합니다.")
    if u["blocked"]:
        raise HTTPException(403, "이용이 제한된 계정이에요. 문의처로 연락해 주세요.")
    return u


def set_cookie(resp, name, val, ttl):
    resp.set_cookie(name, val, max_age=ttl, httponly=True, samesite="lax",
                    secure=BASE_URL.startswith("https"), path="/")


# ---------------------------------------------------------------- 인증번호 무차별 대입 방지
_fails: dict = {}
_locks: dict = {}   # ip -> (잠금 해제 시각, 단계) : 걸릴 때마다 잠금 시간 2배 (최대 24시간)
FAIL_LIMIT, FAIL_WINDOW = 15, 600


def ip_of(headers, client) -> str:
    return headers.get("cf-connecting-ip") or (client.host if client else "?")


def check_blocked(ip):
    now = time.time()
    until, level = _locks.get(ip, (0, 0))
    if until > now:
        mins = int((until - now) // 60) + 1
        raise HTTPException(429, f"번호를 너무 많이 틀렸어요. {mins}분 뒤에 다시 넣으세요.",
                            headers={"Retry-After": str(int(until - now))})
    lst = [t for t in _fails.get(ip, []) if now - t < FAIL_WINDOW]
    _fails[ip] = lst
    if len(lst) >= (3 if surge_active() else FAIL_LIMIT):
        level += 1
        lock = min(86400, FAIL_WINDOW * 2 ** (level - 1))
        _locks[ip] = (now + lock, level)
        _fails[ip] = []
        raise HTTPException(429, f"번호를 너무 많이 틀렸어요. {lock // 60}분 뒤에 다시 넣으세요.",
                            headers={"Retry-After": str(lock)})


_gfails: list = []          # 모든 IP 의 번호 실패 시각 (분산 대입 감지, F3)
_surge = {"on": False, "since": 0, "peak": 0}


def surge_active() -> bool:
    lim = cfg("pin_surge")
    if lim <= 0:
        return False
    now = time.time()
    while _gfails and now - _gfails[0] > FAIL_WINDOW:
        _gfails.pop(0)
    on = len(_gfails) >= lim
    if on and not _surge["on"]:
        _surge.update(on=True, since=int(now), peak=len(_gfails))
        audit("시스템", "번호 실패 급증", "", f"10분 동안 {len(_gfails)}번 실패 — IP당 3번으로 제한")
        print(f"[sendpic] 보안 경고: 번호 실패 급증 10분 {len(_gfails)}번 (여러 IP 분산 대입 의심)", flush=True)
    elif on:
        _surge["peak"] = max(_surge["peak"], len(_gfails))
    elif _surge["on"] and len(_gfails) < lim // 2:
        _surge["on"] = False
        audit("시스템", "번호 실패 급증 끝", "", f"최고 {_surge['peak']}번/10분")
    return _surge["on"]


def record_fail(ip, pin=False):
    _fails.setdefault(ip, []).append(time.time())
    if pin:
        _gfails.append(time.time())
        if len(_gfails) > 100000:
            del _gfails[:50000]


# ---------------------------------------------------------------- 봇 감지 (Cloudflare Turnstile + 자동화 도구 표식)
# 평소에는 아무것도 묻지 않고, 의심스러울 때만 '사람 확인'을 요구 (adaptive):
#   ① User-Agent 가 자동화 도구(curl·python-requests·헤드리스 브라우저 등)이거나 비어 있음
#   ② 브라우저가 navigator.webdriver 를 알림 (X-SP-Auto: 1)
#   ③ 이 IP 가 최근 10분에 3번 이상 틀림   ④ 번호 대입 급증 중
# 확인을 통과하면 IP 에 묶인 서명 쿠키(sp_human, 30분)를 줘서 다시 묻지 않음
AUTOMATION_RE = re.compile(r"curl|wget|python-requests|python-urllib|aiohttp|httpx|go-http-client|java/|okhttp|libwww|"
                           r"scrapy|headlesschrome|phantomjs|selenium|puppeteer|playwright|node-fetch|axios/|bot\b|spider|crawler", re.I)
BOT_UA_CHECK = not DEV_INSECURE           # 로컬 개발·테스트(헤드리스 브라우저)에서는 UA 검사만 끔
HUMAN_SEC = 1800
TURNSTILE_VERIFY = "https://challenges.cloudflare.com/turnstile/v0/siteverify"
if DEV_INSECURE and E("SENDPIC_TURNSTILE_VERIFY"):          # 브라우저 테스트용 가짜 확인 서버 (로컬 개발에서만)
    TURNSTILE_VERIFY = E("SENDPIC_TURNSTILE_VERIFY")


def turnstile_ready() -> bool:
    return bool(cfg("turnstile_site_key") and cfg("turnstile_secret"))


def looks_automated(headers) -> bool:
    if not BOT_UA_CHECK:
        return False
    if headers.get("x-sp-auto") == "1":
        return True
    ua = headers.get("user-agent", "")
    return not ua.strip() or bool(AUTOMATION_RE.search(ua))


def _human_tag(ip):
    return "human:" + hashlib.sha256((ip + "|sp-human").encode()).hexdigest()[:16]


def human_ok(cookies, ip) -> bool:
    return read_cookie(cookies.get("sp_human", "")) == _human_tag(ip)


def bot_gate(req, action: str):
    """민감한 요청 앞에서 호출. 확인이 필요하면 428(+사이트 키) 또는 403"""
    mode = cfg("bot_mode")
    if mode == "off":
        return
    ip = ip_of(req.headers, req.client)
    auto = looks_automated(req.headers)
    recent = [t for t in _fails.get(ip, []) if time.time() - t < FAIL_WINDOW]
    if not (mode == "always" or auto or len(recent) >= 3 or surge_active()):
        return
    if human_ok(req.cookies, ip):
        return
    if turnstile_ready():
        bump("bot_challenge")
        raise HTTPException(428, "사람인지 확인이 필요해요. 확인을 마치면 이어서 진행해요.",
                            headers={"X-SP-Challenge": cfg("turnstile_site_key")})
    if auto and cfg("block_automation"):
        bump("bot_block")
        raise HTTPException(403, "자동화 도구로 보이는 요청은 받지 않아요.")


def verify_turnstile(token: str, ip: str) -> dict:
    data = urllib.parse.urlencode({"secret": cfg("turnstile_secret"), "response": token, "remoteip": ip}).encode()
    r = urllib.request.Request(TURNSTILE_VERIFY, data=data, headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(r, timeout=8) as f:
        return json.loads(f.read().decode())


# ---------------------------------------------------------------- 공통
def safe_path(path: str) -> str:
    """폴더 보내기의 상대 경로: 각 단계를 정리하고 .. / 절대경로 / 빈 단계는 버림"""
    parts = []
    for seg in str(path or "").replace("\\", "/").split("/"):
        seg = re.sub(r"[\x00-\x1f\x7f]", "", seg).strip()
        if seg in ("", ".", ".."):
            continue
        parts.append(seg[:120])
    return "/".join(parts[-20:])[:600]


def safe_name(name: str) -> str:
    name = name.replace("\\", "/").split("/")[-1]
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip().strip(".")
    return name[:200] or "file"


def fpath(fid) -> Path:
    return FILES_DIR / str(fid)


def thumb_path(fid, size=240) -> Path:
    return FILES_DIR / (f"{fid}.thumb.jpg" if size == 240 else f"{fid}.thumb{size}.jpg")


THUMB_SIZES = (240, 480, 1600)   # 목록·갤러리 칸·크게 보기 (원본은 /p 또는 받기)


def delete_transfer(tid):
    t = q("SELECT store_id FROM transfers WHERE id=?", (tid,), one=True)
    keys = [r["rkey"] for r in q("SELECT rkey FROM files WHERE tid=? AND rkey IS NOT NULL", (tid,))]
    if t and t["store_id"] and keys:
        remote_delete(t["store_id"], keys)
    for f in q("SELECT id FROM files WHERE tid=?", (tid,)):
        for pth in [fpath(f["id"])] + [thumb_path(f["id"], z) for z in THUMB_SIZES]:
            try:
                pth.unlink()
            except FileNotFoundError:
                pass
    q("DELETE FROM events WHERE tid=?", (tid,))
    q("DELETE FROM chunks WHERE fid IN (SELECT id FROM files WHERE tid=?)", (tid,))
    q("DELETE FROM files WHERE tid=?", (tid,))
    q("DELETE FROM pins WHERE tid=?", (tid,))
    q("DELETE FROM transfers WHERE id=?", (tid,))


def is_big(total):
    return total >= BIG_BYTES


def enforce_big_ttl():
    """큰 전송은 올린 시각 기준 BIG_TTL 이 지나면 무조건 만료 (설정을 낮추면 기존 전송에도 즉시 적용)"""
    q("UPDATE transfers SET big_since=created WHERE total>=? AND big_since IS NULL", (BIG_BYTES,))
    q("UPDATE transfers SET expires=big_since+? WHERE total>=? AND expires>big_since+?", (BIG_TTL, BIG_BYTES, BIG_TTL))


def add_picks(kid, delta, reason, ref=""):
    """픽 잔액 변경 (원자적). 잔액이 모자라면 False"""
    with _lock:
        cur = _db.execute("SELECT picks FROM users WHERE kakao_id=?", (kid,)).fetchone()
        if not cur or cur[0] + delta < 0:
            return False
        bal = cur[0] + delta
        _db.execute("UPDATE users SET picks=? WHERE kakao_id=?", (bal, kid))
        _db.execute("INSERT INTO pick_log(kakao_id,at,delta,balance,reason,ref) VALUES(?,?,?,?,?,?)",
                    (kid, int(time.time()), delta, bal, reason, ref))
    return True


def pick_packages():
    out = []
    for it in cfg("pick_packages"):
        try:
            p_, w = it.split(":")
            out.append({"picks": int(p_), "won": int(w)})
        except ValueError:
            pass
    return out


def _wipe(rows):
    """하나가 실패해도 나머지 정리는 계속 (디스크가 차는 것을 막음)"""
    for t in rows:
        try:
            delete_transfer(t["id"])
        except Exception as e:  # noqa
            print("cleanup skip:", t["id"], e)


def drop_partial(tid):
    """다 올라오지 않은 파일만 빼고 전송을 되살림"""
    for f in q("SELECT id, size FROM files WHERE tid=? AND contig<size", (tid,)):
        q("DELETE FROM files WHERE id=?", (f["id"],)); q("DELETE FROM chunks WHERE fid=?", (f["id"],))
        q("UPDATE transfers SET total=MAX(total-?,0) WHERE id=?", (f["size"], tid))
        fpath(f["id"]).unlink(missing_ok=True)
    q("UPDATE transfers SET status='ready' WHERE id=?", (tid,))
    if CLAMD:
        q("UPDATE transfers SET scan='pending' WHERE id=? AND scan<>'infected'", (tid,))


def cleanup():
    now = int(time.time())
    enforce_big_ttl()
    # 보관 시간이 끝난 전송. 1시간 보관처럼 짧게 골라도 지금 올리는 중이면 하루까지는 기다림
    _wipe(q("SELECT id FROM transfers WHERE expires<? AND NOT (status='uploading' AND up_at>? AND created>?)", (now, now - 900, now - TTL_SEC)))
    # 멈춘 업로드. 이미 한 번 나간 전송에 파일을 더하다 멈춘 것이면 덜 올라온 파일만 빼고 원래 전송은 살림
    for t in q("SELECT * FROM transfers WHERE status='uploading' AND MAX(created, up_at)<?", (now - STALE_ADD_SEC,)):
        if t["done_at"]:
            drop_partial(t["id"])
        elif t["via_req"] or max(t["created"], t["up_at"]) < now - STALE_UPLOAD_SEC:
            _wipe([t])
    for t in q("""SELECT t.id FROM transfers t WHERE t.max_dl>0 AND t.status='ready'
                  AND NOT EXISTS(SELECT 1 FROM files f WHERE f.tid=t.id AND f.downloads<t.max_dl)
                  AND NOT EXISTS(SELECT 1 FROM events e WHERE e.tid=t.id AND e.kind='file' AND e.at>?)""", (now - 900,)):   # 끊긴 사람이 이어받을 15분
        _wipe([t])
    q("DELETE FROM pins WHERE expires<?", (now,))
    q("DELETE FROM requests WHERE expires<? OR (active=0 AND created<?)", (now - 30 * 86400, now - 30 * 86400))
    # 탈퇴한 회원의 가명 기록: 픽(결제) 5년, 신고 1년
    q("DELETE FROM pick_log WHERE kakao_id LIKE 'deleted:%' AND at<?", (now - 5 * 365 * 86400,))
    q("DELETE FROM reports WHERE owner LIKE 'deleted:%' AND at<?", (now - 365 * 86400,))
    # 꺼진 저장소 설정 중 더 이상 쓰는 전송이 없는 것은 지움 (비밀 키를 오래 남기지 않음)
    q("DELETE FROM stores WHERE active=0 AND id NOT IN (SELECT store_id FROM transfers WHERE store_id IS NOT NULL)")
    for k in [k for k, v in list(_locks.items()) if v[0] < now - 86400]:
        _locks.pop(k, None)   # 하루 동안 조용하면 단계 초기화
    for k in list(_fails):
        _fails[k] = [x for x in _fails[k] if now - x < FAIL_WINDOW]
        if not _fails[k]:
            del _fails[k]


async def body_of(req) -> dict:
    """JSON 요청 본문. 비었거나 깨졌거나 객체가 아니면 서버 오류(500) 대신 400"""
    try:
        b = await req.json()
    except (ValueError, RecursionError):
        b = None
    if not isinstance(b, dict):
        raise HTTPException(400, "잘못된 요청이에요.")
    return b


def num(v, default=0) -> int:
    try:
        return int(v or default)
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(400, "잘못된 요청이에요.")


def items_of(v) -> list:
    """목록이어야 하는 값: 없으면 빈 목록, 다른 형식이면 400"""
    if v is None or v == "":
        return []
    if not isinstance(v, list):
        raise HTTPException(400, "잘못된 요청이에요.")
    return v


def files_of(b) -> list:
    """보낼 파일 목록 검사: 이름·크기 형식이 틀리면 전송을 만들기 전에 400"""
    fs = items_of(b.get("files"))
    for f in fs:
        if not isinstance(f, dict):
            raise HTTPException(400, "잘못된 파일 정보")
        f["size"] = num(f.get("size", -1)) if f.get("size") is not None else -1
        f["chunk_size"] = num(f.get("chunk_size"), CHUNK_SIZE)
        if not 0 <= f["size"] < 1 << 53:
            raise HTTPException(400, "잘못된 파일 정보")
    return fs


def nocache(resp):
    resp.headers["Cache-Control"] = "no-store"
    return resp


def owned(tid, user):
    t = q("SELECT * FROM transfers WHERE id=?", (tid,), one=True) if TID_RE.match(tid) else None
    if not t or t["owner"] != user["kakao_id"]:
        raise HTTPException(404, "전송을 찾을 수 없습니다.")
    return t


def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    h = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1, dklen=32).hex()
    return h, salt


def is_owner(t, cookies) -> bool:
    """카카오로 로그인한 보낸 사람 본인: 어느 기기에서든 번호·비밀번호 없이 자기 전송을 받음 (받기 횟수·기록에 안 셈)"""
    u = user_from_cookies(cookies)
    return bool(u) and not u["blocked"] and u["kakao_id"] == t["owner"]


def unlocked(t, cookies) -> bool:
    if not t["pw_hash"]:
        return True
    if is_owner(t, cookies):
        return True
    return read_cookie(cookies.get("spu_" + t["id"], "")) == unlock_tag(t)


def unlock_tag(t) -> str:
    """잠금 해제 쿠키 값: 비밀번호를 바꾸면(salt 가 바뀜) 예전에 푼 사람도 다시 넣어야 함"""
    return t["id"] + ":" + (t["pw_salt"] or "")[:12]


def gate(t, req: Request, want_ready=False):
    """받기 공통 검사: 비밀번호 해제 여부 + 바이러스 검사 결과"""
    if not unlocked(t, req.cookies):
        raise HTTPException(401, "비밀번호를 넣어야 받을 수 있어요.")
    if not device_ok(t, req):
        raise HTTPException(403, "이 전송은 처음 연 한 기기에서만 받을 수 있어요.")
    if CLAMD:
        if t["scan"] == "infected":
            raise HTTPException(403, "악성 파일이 발견되어 받을 수 없어요.")
        if t["scan"] != "clean" and not (t["scan"] == "error" and not SCAN_STRICT):
            raise HTTPException(409, "바이러스 검사가 끝나면 받을 수 있어요.")


def live_transfer(tid):
    t = q("SELECT * FROM transfers WHERE id=?", (tid,), one=True) if TID_RE.match(tid) else None
    if not t or t["expires"] < time.time():
        raise HTTPException(404, "없거나 만료된 전송입니다.")
    return t


def issue_pin(tid):
    now = int(time.time())
    q("DELETE FROM pins WHERE tid=? OR expires<?", (tid, now))
    for _ in range(50):
        pin = f"{secrets.randbelow(1_000_000):06d}"
        try:
            q("INSERT INTO pins(pin,tid,expires) VALUES(?,?,?)", (pin, tid, now + PIN_TTL))
            return {"pin": pin, "pin_ttl": PIN_TTL, "pin_url": f"{BASE_URL}/{pin}"}
        except sqlite3.IntegrityError:
            continue
    raise HTTPException(503, "인증번호 발급 실패, 다시 시도하세요.")


def redeem_pin(pin, ip):
    check_blocked(ip)
    row = q("SELECT * FROM pins WHERE pin=? AND expires>=?", (pin, int(time.time())), one=True) \
        if PIN_RE.match(pin) else None
    if not row:
        record_fail(ip, pin=True)
        raise HTTPException(404, "인증번호가 틀렸거나 만료되었습니다.")
    live_transfer(row["tid"])
    return row["tid"]


# ---------------------------------------------------------------- 페이지
def _ver():
    return str(int(max((STATIC_DIR / n).stat().st_mtime for n in ("app.js", "app.css"))))


def _esc(v):
    return (str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


# ---------------------------------------------------------------- 다국어 (ko·en·zh·ja·es)
import i18n_catalog as I18N   # noqa: E402

LANGS = I18N.LANGS
_HAN = re.compile(r"[가-힣]")


def req_lang(req) -> str:
    """쿠키(sp_lang, 사용자가 고른 언어) → 브라우저 Accept-Language → 그 밖의 언어는 영어"""
    c = (req.cookies.get("sp_lang") or "") if req is not None else ""
    if c in LANGS:
        return c
    al = (req.headers.get("accept-language") or "") if req is not None else ""
    best = []
    for part in al.split(","):
        bits = part.strip().split(";q=")
        tag = bits[0].strip().lower()
        try:
            qv = float(bits[1]) if len(bits) > 1 else 1.0
        except ValueError:
            qv = 0.0
        if tag:
            best.append((qv, tag))
    for _, tag in sorted(best, key=lambda x: -x[0]):
        base = tag.split("-")[0]
        if base in LANGS:
            return base
    return "en" if al else "ko"


def tr(lang: str, ko: str, **v) -> str:
    """한국어 기준 문장 → 언어별 문장 ({name} 채움, {name|단수|복수} 지원)"""
    t = ko
    if lang != "ko":
        row = I18N.CATALOG.get(ko)
        if row:
            t = row[LANGS.index(lang) - 1] or ko

    def sub(m):
        k, one, other = m.group(1), m.group(2), m.group(3)
        if k not in v:
            return m.group(0)
        if one is not None:
            return one if str(v[k]) == "1" else other
        return str(v[k])
    return re.sub(r"\{(\w+)(?:\|([^|}]*)\|([^}]*))?\}", sub, t)


# 서버 오류 메시지(한국어 템플릿)를 그대로 두고, 응답 직전에 사용자의 언어로 바꿈
_SRV_PAT = []
for _k in I18N.SERVER_KEYS:
    _rx = re.escape(_k)
    _rx = re.sub(r"\\\{(\w+)\\\}", lambda m: f"(?P<{m.group(1)}>.+?)", _rx)
    _SRV_PAT.append((re.compile("^" + _rx + "$"), _k))


def tr_detail(lang: str, msg):
    if lang == "ko" or not isinstance(msg, str) or not _HAN.search(msg):
        return msg
    for rx, k in _SRV_PAT:
        m = rx.match(msg)
        if m:
            return tr(lang, k, **m.groupdict())
    return msg


def tr_html(lang: str, html: str) -> str:
    """정적 HTML 의 한국어 글자·속성·data-i18n 블록을 서버에서 번역 (JS 실행 전 깜빡임 없음)"""
    html = re.sub(r"\n?[ \t]*<!--(?!OG-->).*?-->", "", html, flags=re.S)   # 개발용 주석은 보내지 않음
    if lang == "ko":
        return html
    cat = I18N.CATALOG
    i = LANGS.index(lang) - 1

    html = re.sub(r'(<(\w+)[^>]*\sdata-i18n="([^"]+)"[^>]*>)(.*?)(</\2>)',
                  lambda m: m.group(1) + (cat[_html_unesc(m.group(3))][i] if _html_unesc(m.group(3)) in cat else m.group(4)) + m.group(5),
                  html, flags=re.S)

    def text(m):
        raw = m.group(1)
        k = raw.strip()
        row = cat.get(_html_unesc(k))
        return ">" + (raw.replace(k, _esc(row[i])) if row and _HAN.search(k) else raw) + "<"
    html = re.sub(r">([^<>]*[가-힣][^<>]*)<", text, html)

    def attr(m):
        k = _html_unesc(m.group(2))
        row = cat.get(k)
        return f'{m.group(1)}="{_esc(row[i]) if row else m.group(2)}"'
    html = re.sub(r'\b(placeholder|aria-label|title|alt|content)="([^"]*[가-힣][^"]*)"', attr, html)
    return html.replace('<html lang="ko">', f'<html lang="{lang}">')


def _html_unesc(s):
    import html as _h
    return _h.unescape(s)


def lang_script(lang):
    return (f'<script src="/i18n/{lang}.js?v={_ver()}"></script><script src="/static/i18n.js?v={_ver()}"></script>')


from fastapi.exception_handlers import http_exception_handler as _default_http_handler  # noqa: E402
from starlette.exceptions import HTTPException as _StarletteHTTPException  # noqa: E402


@app.exception_handler(_StarletteHTTPException)
async def _localized_http_error(request: Request, exc: _StarletteHTTPException):
    lang = req_lang(request)
    if lang != "ko" and isinstance(exc.detail, str):
        exc = _StarletteHTTPException(exc.status_code, tr_detail(lang, exc.detail), headers=getattr(exc, "headers", None))
    return await _default_http_handler(request, exc)


@app.get("/i18n/{lang}.js")
def i18n_js(lang: str):
    """언어 사전 (한국어 기준 문장 → 번역). 버전이 주소에 붙어 있어 오래 캐시"""
    if lang not in LANGS:
        raise HTTPException(404)
    d = {} if lang == "ko" else {k: v[LANGS.index(lang) - 1] for k, v in I18N.CATALOG.items() if v[LANGS.index(lang) - 1]}
    body = "window.SP_DICT=" + json.dumps(d, ensure_ascii=False, separators=(",", ":")) + ";"
    return Response(body, media_type="application/javascript; charset=utf-8",
                    headers={"Cache-Control": "public, max-age=31536000, immutable"})


def script_json(obj) -> str:
    """인라인 <script> 안에 넣는 JSON: </script>·<!--·U+2028 등으로 스크립트 블록을 벗어나지 못하게 봉인 (F5)"""
    return (json.dumps(obj).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


_SCRIPT_TAG = re.compile(r"<script\b(?![^>]*\bnonce=)")


def with_nonce(html: str, req) -> str:
    """페이지의 모든 <script> 에 요청마다 새로 만든 nonce 를 붙임 (CSP script-src 'nonce-…' 와 짝, F1)"""
    n = getattr(getattr(req, "state", None), "csp_nonce", "") if req is not None else ""
    return _SCRIPT_TAG.sub(f'<script nonce="{n}"', html) if n else html


def page(tid=None, req=None, upreq=None):
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    conf = script_json({"base": BASE_URL, "pinTtl": PIN_TTL, "ttlDays": round(TTL_SEC / 86400), "bigBytes": BIG_BYTES, "bigHours": BIG_TTL // 3600, "ttlHours": TTL_SEC // 3600,
                       "premiumDays": round(PREMIUM_SEC / 86400), "extendCost": cfg("extend_cost"), "kakaoJs": KAKAO_JS_KEY,
                       "reasons": REPORT_REASONS, "vapid": vapid()["public"] if cfg("push_enabled") else "",
                       "google": google_ready(), "kakao": bool(KAKAO_KEY) or DEV_INSECURE, "upreq": upreq or "",
                       "heicJpg": HEIF_OK})
    # 카카오톡·메신저에 링크를 붙였을 때 보이는 카드 (파일 이름은 노출하지 않고 개수만)
    lang = req_lang(req)
    title, desc, url = "SendPic", tr(lang, "파일을 올리면 6자리 번호로 바로 받는 파일 전송"), BASE_URL + "/"
    t = q("SELECT * FROM transfers WHERE id=? AND expires>?", (tid, int(time.time())), one=True) if tid and TID_RE.match(tid) else None
    if t:
        owner = q("SELECT nickname FROM users WHERE kakao_id=?", (t["owner"],), one=True)
        n = q("SELECT COUNT(*) c FROM files WHERE tid=?", (tid,), one=True)["c"]
        what = tr(lang, "텍스트") if t["kind"] == "text" else tr(lang, "파일 {n}개", n=n)
        title = tr(lang, "{name}님이 보낸 {what}", name=owner["nickname"], what=what) if owner else what
        exp = time.localtime(t["expires"])
        desc = tr(lang, "링크를 누르면 바로 받을 수 있어요.") + " " + tr(lang, "{d} {t}까지", d=_fmt_date(lang, exp), t=time.strftime("%H:%M", exp))
        url = f"{BASE_URL}/r/{tid}"
    og = (f'<meta property="og:type" content="website"><meta property="og:site_name" content="SendPic">'
          f'<meta property="og:title" content="{_esc(title)}"><meta property="og:description" content="{_esc(desc)}">'
          f'<meta property="og:url" content="{_esc(url)}"><meta property="og:image" content="{BASE_URL}/static/og.jpg">'
          f'<meta property="og:image:width" content="1200"><meta property="og:image:height" content="630">'
          f'<meta name="twitter:card" content="summary_large_image">')
    html = tr_html(lang, html)
    # 키보드가 올라오면 화면 높이를 줄이는 뷰포트 값: 크롬·안드로이드 WebView 만 아는 값이라 그쪽에만 (사파리는 콘솔 경고)
    ua = req.headers.get("user-agent", "") if req is not None else ""
    if "Chrome/" in ua or "Chromium/" in ua:
        html = html.replace('viewport-fit=cover">', 'viewport-fit=cover, interactive-widget=resizes-content">', 1)
    if not tid and not upreq:   # 홈: 항상 흰 바탕. 로그인 여부에 맞는 칸을 처음부터 보여 줌 (스크립트가 돌기 전에도 깜빡임 없이)
        show_ids = ['id="sendReady" class="'] if req is not None and user_from_cookies(req.cookies) else [
            'id="sendLogin" class="', '<section class="pane hide" data-pane="recv']
        for m in show_ids:
            html = html.replace(m + "hide", m, 1) if m.endswith('"') else html.replace(m, m.replace("pane hide", "pane"), 1)
        html = html.replace(f'<html lang="{lang}">', f'<html lang="{lang}" class="launch-on">', 1)
        # 삼성 인터넷·크롬의 강제 다크가 색을 뒤집지 않게: 이 화면은 밝은 화면만
        html = html.replace('content="light dark"', 'content="only light"', 1)
        html = re.sub(r'<meta name="theme-color"[^>]*>\n', "", html, count=1).replace(
            '<meta name="theme-color" content="#0B1024" media="(prefers-color-scheme: dark)">', '<meta name="theme-color" content="#FFFFFF">', 1)
    html = html.replace("__CONFIG__", conf).replace("__V__", _ver()).replace("<!--OG-->", og)
    html = html.replace('<script>window.SP = ', lang_script(lang) + '<script>window.SP = ')
    resp = nocache(HTMLResponse(with_nonce(html, req)))
    resp.headers["Content-Language"] = lang
    resp.headers["Vary"] = "Cookie, Accept-Language"
    return resp


_MON_EN = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
_MON_ES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sept", "oct", "nov", "dic"]


def _fmt_date(lang, tm):
    m, d = tm.tm_mon, tm.tm_mday
    return {"ko": f"{m}월 {d}일", "ja": f"{m}月{d}日", "zh": f"{m}月{d}日", "en": f"{_MON_EN[m - 1]} {d}",
            "es": f"{d} {_MON_ES[m - 1]}"}.get(lang, f"{m}/{d}")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def index(req: Request):
    return page(req=req)


@app.get("/r/{tid}")
def receive_page(tid: str, req: Request):
    return page(tid, req)


@app.get("/sw.js")
def service_worker():
    return FileResponse(STATIC_DIR / "sw.js", media_type="text/javascript", headers={"Cache-Control": "no-cache"})


@app.get("/manifest.webmanifest")
def manifest():
    return FileResponse(STATIC_DIR / "manifest.webmanifest", media_type="application/manifest+json",
                        headers={"Cache-Control": "no-cache"})


@app.post("/share-target")
def share_target_fallback():
    """서비스 워커가 아직 없을 때(처음 설치 직후 등) 공유가 들어오면 안내만"""
    return RedirectResponse("/?e=share", status_code=303)


_diag_hits: dict = {}


def _diag_limit(req: Request, kind: str, per: int, window: int = 600):
    key, now = (kind, who_of(req)), time.time()
    hits = [x for x in _diag_hits.get(key, []) if now - x < window]
    if len(hits) >= per:
        raise HTTPException(429, "잠시 뒤 다시 해 주세요.", headers={"Retry-After": "60"})
    _diag_hits[key] = hits + [now]
    if len(_diag_hits) > 20000:
        _diag_hits.clear()


@app.get("/api/diag/ping")
def diag_ping():
    """지연 측정용 (캐시 금지, 아주 작은 응답)"""
    return nocache(JSONResponse({"t": time.time()}))


_DIAG_BLOCK = os.urandom(1024 * 1024)   # 압축되지 않는 1MB (Cloudflare 압축으로 속도가 부풀지 않게)


@app.get("/api/diag/down")
def diag_down(req: Request, mb: int = 4):
    """내려받기 속도 측정용 무작위 데이터 (최대 8MB)"""
    _diag_limit(req, "down", 12)
    mb = max(1, min(mb, 8))
    return Response(_DIAG_BLOCK * mb, media_type="application/octet-stream",
                    headers={"Cache-Control": "no-store", "Content-Encoding": "identity"})


@app.post("/api/diag/up")
async def diag_up(req: Request):
    """올리기 속도 측정용: 받은 만큼 버리고 크기만 돌려줌 (최대 8MB)"""
    _diag_limit(req, "up", 12)
    n, t0 = 0, time.time()
    async for part in req.stream():
        n += len(part)
        if n > 8 * 1024 * 1024:
            raise HTTPException(413)
    return nocache(JSONResponse({"bytes": n, "server_sec": round(time.time() - t0, 3)}))


STAT_KEYS = {"p2p_try", "p2p_ok", "p2p_fail", "p2p_host", "p2p_srflx", "p2p_prflx", "p2p_relay", "net_switch", "upload_retry", "stall_abort"}


@app.post("/api/stat")
async def client_stat(req: Request):
    """브라우저가 알려 주는 전송 통계 (직접 전송 성공률·망 전환 등). 허용된 키만, IP당 시간당 200건"""
    _diag_limit(req, "stat", 200, 3600)
    body = await body_of(req)
    for k in [str(x) for x in items_of(body.get("k"))[:10]]:
        if k in STAT_KEYS:
            bump(k)
    return {"ok": True}


@app.post("/api/client-error")
async def client_error(req: Request):
    """브라우저 자바스크립트 오류 수집 (같은 오류는 하루 한 줄로 묶어 횟수만 셈). IP당 시간당 30건"""
    _diag_limit(req, "err", 30, 3600)
    b = await body_of(req)
    msg = str(b.get("msg") or "")[:500]
    if not msg:
        return {"ok": False}
    src = str(b.get("src") or "")[:300]
    page = str(b.get("page") or "")[:120]
    ua = str(req.headers.get("user-agent") or "")[:200]
    sig = hashlib.sha1((msg + "|" + src).encode()).hexdigest()[:16]
    now = int(time.time())
    q("""INSERT INTO client_errors(day,sig,first_at,last_at,n,msg,src,page,ua) VALUES(?,?,?,?,1,?,?,?,?)
         ON CONFLICT(day,sig) DO UPDATE SET n=n+1, last_at=excluded.last_at, ua=excluded.ua""",
      (time.strftime("%Y-%m-%d"), sig, now, now, msg, src, page, ua))
    return {"ok": True}


@app.get("/api/admin/errors")
def admin_errors(req: Request):
    require_admin(req)
    rows = q("SELECT * FROM client_errors ORDER BY last_at DESC LIMIT 300")
    return nocache(JSONResponse({"items": [dict(r) for r in rows]}))


@app.get("/healthz")
def health():
    """DB 쿼리와 디스크 여유까지 확인 (모니터링·로드밸런서용). 문제가 있으면 503"""
    problems = []
    try:
        q("SELECT 1", one=True)
    except Exception:
        problems.append("db")
    if shutil.disk_usage(FILES_DIR).free < MIN_FREE:
        problems.append("disk")
    if problems:
        return JSONResponse({"ok": False, "problems": problems}, status_code=503)
    return {"ok": True}


# ---------------------------------------------------------------- 카카오 로그인
@app.get("/auth/kakao/login")
def kakao_login(next: str = ""):
    nxt = next if next in ("/admin",) else ""   # 돌아갈 곳은 정해진 주소만 (열린 리디렉션 방지)
    if DEV_INSECURE and not KAKAO_KEY:
        return _login_done("dev-user", "테스트 사용자", "", nxt)
    if not KAKAO_KEY:   # 관리자 화면 > 연동에서 REST API 키를 넣기 전
        return RedirectResponse("/?e=nokakao", status_code=302)
    state = secrets.token_urlsafe(16)
    url = "https://kauth.kakao.com/oauth/authorize?" + urllib.parse.urlencode(
        {"client_id": KAKAO_KEY, "redirect_uri": REDIRECT_URI, "response_type": "code", "state": state})
    resp = RedirectResponse(url, status_code=302)
    set_cookie(resp, "sp_state", make_cookie(state + "|" + nxt, 600), 600)
    return resp


def _http_json(url, data=None, headers=None):
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    r = urllib.request.Request(url, data=body, headers=headers or {})
    with urllib.request.urlopen(r, timeout=10) as resp:
        return json.loads(resp.read().decode())


def _welcome(kid):
    n = int(cfg("welcome_picks"))
    # 탈퇴 뒤 다시 가입해도 가입 축하 픽은 한 번만 (탈퇴 회원 가명으로도 확인)
    if n > 0 and not q("SELECT 1 FROM pick_log WHERE kakao_id IN (?,?) AND reason='가입 축하'", (kid, gone_id(kid)), one=True):
        add_picks(kid, n, "가입 축하")


def _login_done(kid, nickname, image, nxt=""):
    now = int(time.time())
    old = q("SELECT blocked FROM users WHERE kakao_id=?", (kid,), one=True)
    if old and old["blocked"]:
        return RedirectResponse("/?e=blocked", status_code=302)
    if not old:
        bump("users_new")
    q("""INSERT INTO users(kakao_id,nickname,image,created,last_login) VALUES(?,?,?,?,?)
         ON CONFLICT(kakao_id) DO UPDATE SET nickname=excluded.nickname, image=excluded.image,
         last_login=excluded.last_login""", (kid, nickname, image, now, now))
    _welcome(kid)
    resp = RedirectResponse(nxt or "/#send", status_code=302)   # 로그인은 보내려고 하는 것 → 보내기 화면으로
    set_cookie(resp, "sp_sess", make_cookie(kid, SESSION_SEC), SESSION_SEC)
    resp.delete_cookie("sp_state", path="/")
    return resp


# 카카오 로그인 오류 해석 (developers.kakao.com 문제 해결 문서 기준)
KAKAO_ERR = {
    "KOE004": "카카오 로그인이 꺼져 있어요. 카카오 디벨로퍼스에서 카카오 로그인을 '사용함(ON)'으로 바꾸세요.",
    "KOE005": "테스트 앱이라 팀원만 로그인할 수 있어요. 앱을 출시하거나 로그인할 계정을 팀원으로 추가하세요.",
    "KOE006": "등록하지 않은 Redirect URI 예요. 아래 Redirect URI 를 카카오 디벨로퍼스에 그대로 등록하세요.",
    "KOE009": "등록되지 않은 플랫폼에서 요청했어요. 카카오 디벨로퍼스 플랫폼(Web) 설정을 확인하세요.",
    "KOE010": "Client Secret 이 빠졌거나 틀렸어요. 카카오 디벨로퍼스의 Client Secret 을 '카카오 Client Secret' 칸에 넣거나, 콘솔에서 Client Secret 기능을 끄세요.",
    "KOE101": "REST API 키가 틀렸어요(없는 키·오타). 앱 키의 'REST API 키'를 다시 복사해 넣으세요. JavaScript 키·네이티브 앱 키가 아니에요.",
    "KOE114": "인가 코드를 다른 앱에서 받았어요. 같은 앱의 REST API 키를 쓰세요.",
    "KOE205": "앱에 설정하지 않은 동의항목을 요청했어요. 카카오 디벨로퍼스 동의항목 설정을 확인하세요.",
    "KOE303": "인가 요청과 토큰 요청의 Redirect URI 가 달라요. 사이트 주소 설정이 실제 접속 주소와 같은지 확인하세요.",
    "KOE320": "인가 코드가 만료됐거나 이미 쓰였어요. 다시 로그인하면 돼요.",
    "state": "로그인 확인 쿠키가 없어요. 사이트 주소 설정이 실제 접속 주소와 다르거나, 로그인을 다른 브라우저(카카오톡 안 브라우저 등)에서 마쳤을 때 생겨요.",
    "access_denied": "사용자가 동의를 취소했어요.",
}


def _kakao_note(stage, code, msg=""):
    """마지막 카카오 로그인 오류를 남겨 관리자 화면에서 원인을 보여 줌"""
    rec = {"at": int(time.time()), "stage": stage, "code": code or "", "msg": (msg or "")[:300],
           "advice": KAKAO_ERR.get(code or "", ""), "redirect_uri": REDIRECT_URI}
    q("INSERT INTO settings(key,value) VALUES('_kakao_last',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(rec),))
    bump("kakao_fail")
    print("kakao login error:", rec)


def _kakao_http_error(e):
    """urllib HTTPError 본문 {error, error_description, error_code} → (코드, 메시지)"""
    try:
        body = json.loads(e.read().decode("utf-8", "replace"))
        return body.get("error_code") or body.get("error") or str(e.code), body.get("error_description") or ""
    except Exception:
        return str(getattr(e, "code", "")), str(e)


def _login_fail(code):
    return RedirectResponse("/?e=login" + (f"&c={urllib.parse.quote(code)}" if code else ""), status_code=302)


@app.get("/auth/kakao/callback")
def kakao_callback(req: Request, code: str = "", state: str = "", error: str = "", error_description: str = "",
                   error_code: str = ""):
    saved = (read_cookie(req.cookies.get("sp_state", "")) or "").split("|")
    if error:
        c = error_code or error
        _kakao_note("authorize", c, error_description)
        return _login_fail(c)
    if not code or not state or saved[0] != state:
        _kakao_note("state", "state", f"host={req.headers.get('host', '')} site={BASE_URL}")
        return _login_fail("state")
    nxt = saved[1] if len(saved) > 1 and saved[1] in ("/admin",) else ""
    try:
        data = {"grant_type": "authorization_code", "client_id": KAKAO_KEY,
                "redirect_uri": REDIRECT_URI, "code": code}
        if KAKAO_SECRET:
            data["client_secret"] = KAKAO_SECRET
        try:
            tok = _http_json("https://kauth.kakao.com/oauth/token", data,
                             {"Content-Type": "application/x-www-form-urlencoded;charset=utf-8"})
        except urllib.error.HTTPError as e:
            c, m = _kakao_http_error(e)
            _kakao_note("token", c, m)
            return _login_fail(c)
        try:
            me = _http_json("https://kapi.kakao.com/v2/user/me",
                            headers={"Authorization": "Bearer " + tok["access_token"]})
        except urllib.error.HTTPError as e:
            c, m = _kakao_http_error(e)
            _kakao_note("profile", c, m)
            return _login_fail(c)
    except Exception as e:  # noqa — 네트워크 등
        _kakao_note("network", "", str(e))
        return _login_fail("net")
    kid = str(me["id"])
    if ALLOWED_IDS and kid not in ALLOWED_IDS and kid not in ADMIN_IDS:   # 관리자는 허용 목록과 무관하게 로그인
        print("blocked kakao id:", kid)
        return RedirectResponse("/?e=denied", status_code=302)
    prof = (me.get("kakao_account") or {}).get("profile") or {}
    q("DELETE FROM settings WHERE key='_kakao_last'")
    return _login_done(kid, prof.get("nickname") or "카카오 사용자", prof.get("thumbnail_image_url") or "", nxt)


# ---------------------------------------------------------------- 구글 로그인 (OpenID Connect)
# 엔드포인트: https://accounts.google.com/.well-known/openid-configuration
GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO = "https://openidconnect.googleapis.com/v1/userinfo"


def google_redirect():
    return BASE_URL + "/auth/google/callback"


def google_ready():
    return bool(cfg("google_client_id") and cfg("google_client_secret"))


def _google_note(stage, code, msg=""):
    rec = {"at": int(time.time()), "stage": stage, "code": code or "", "msg": (msg or "")[:300], "redirect_uri": google_redirect()}
    q("INSERT INTO settings(key,value) VALUES('_google_last',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(rec),))
    print("google login error:", rec)


@app.get("/auth/google/login")
def google_login(next: str = ""):
    nxt = next if next in ("/admin",) else ""
    if not google_ready():
        return RedirectResponse("/?e=nogoogle", status_code=302)
    state = secrets.token_urlsafe(16)
    url = GOOGLE_AUTH + "?" + urllib.parse.urlencode({"client_id": cfg("google_client_id"), "redirect_uri": google_redirect(),
                                                      "response_type": "code", "scope": "openid profile", "state": state,
                                                      "prompt": "select_account"})
    resp = RedirectResponse(url, status_code=302)
    set_cookie(resp, "sp_gstate", make_cookie(state + "|" + nxt, 600), 600)
    return resp


@app.get("/auth/google/callback")
def google_callback(req: Request, code: str = "", state: str = "", error: str = ""):
    saved = (read_cookie(req.cookies.get("sp_gstate", "")) or "").split("|")
    if error:
        _google_note("authorize", error)
        return RedirectResponse("/?e=login&c=" + urllib.parse.quote(error), status_code=302)
    if not code or not state or saved[0] != state:
        _google_note("state", "state", f"host={req.headers.get('host', '')} site={BASE_URL}")
        return RedirectResponse("/?e=login&c=state", status_code=302)
    nxt = saved[1] if len(saved) > 1 and saved[1] in ("/admin",) else ""
    try:
        tok = _http_json(GOOGLE_TOKEN, {"code": code, "client_id": cfg("google_client_id"), "client_secret": cfg("google_client_secret"),
                                        "redirect_uri": google_redirect(), "grant_type": "authorization_code"},
                         {"Content-Type": "application/x-www-form-urlencoded"})
        me = _http_json(GOOGLE_USERINFO, headers={"Authorization": "Bearer " + tok["access_token"]})
    except urllib.error.HTTPError as e:
        c, m = _kakao_http_error(e)
        _google_note("token", c, m)
        return RedirectResponse("/?e=login&c=" + urllib.parse.quote(c or "google"), status_code=302)
    except Exception as e:  # noqa
        _google_note("network", "", str(e))
        return RedirectResponse("/?e=login&c=net", status_code=302)
    if not me.get("sub"):
        _google_note("profile", "nosub")
        return RedirectResponse("/?e=login&c=google", status_code=302)
    kid = "google:" + str(me["sub"])      # 카카오 회원번호(숫자)와 겹치지 않게 접두어
    if ALLOWED_IDS and kid not in ALLOWED_IDS and kid not in ADMIN_IDS:
        return RedirectResponse("/?e=denied", status_code=302)
    q("DELETE FROM settings WHERE key='_google_last'")
    return _login_done(kid, me.get("name") or me.get("given_name") or "Google", me.get("picture") or "", nxt)


@app.post("/auth/logout")
def logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("sp_sess", path="/")
    return resp


@app.get("/api/me")
def me(req: Request):
    u = user_from_cookies(req.cookies)
    return nocache(JSONResponse({"user": dict(nickname=u["nickname"], image=u["image"], admin=is_admin(u),
                                              ad_free=bool(u["ad_free"]), picks=u["picks"]) if u else None}))


def is_admin(u):
    return bool(u) and (u["kakao_id"] in ADMIN_IDS or (DEV_INSECURE and u["kakao_id"] == "dev-user"))


# ---------------------------------------------------------------- 보내기 (로그인 필요)
_create_hits: dict = {}


def rate_check(u):
    """사용자별 시간당 전송 수 제한 (스팸·자동화 남용 방지)"""
    now, lim = time.time(), int(cfg("rate_per_hour"))
    hits = [x for x in _create_hits.get(u["kakao_id"], []) if now - x < 3600]
    if lim > 0 and len(hits) >= lim:
        wait = int(3600 - (now - hits[0])) + 1
        raise HTTPException(429, f"1시간에 {lim}건까지 보낼 수 있어요. {max(1, wait // 60)}분 뒤 다시 해 주세요.",
                            headers={"Retry-After": str(wait)})
    _create_hits[u["kakao_id"]] = hits + [now]


@app.post("/api/transfers")
async def create_transfer(req: Request):
    u = require_user(req)
    body = await body_of(req)
    cid = str(body.get("cid") or "")[:40] or None
    if cid and (old := q("SELECT * FROM transfers WHERE owner=? AND cid=?", (u["kakao_id"], cid), one=True)):
        # 만들기는 됐는데 응답이 끊겨 같은 요청이 다시 온 것 → 새로 만들지 않고 그 전송을 돌려줌
        res = {"id": old["id"], "link": f"{BASE_URL}/r/{old['id']}", "expires": old["expires"], "locked": bool(old["pw_hash"]),
               "max_downloads": old["max_dl"], "chunk_size": CHUNK_SIZE, "big": is_big(old["total"]),
               "files": [{"id": f["id"], "chunk_size": f["chunk_size"]} for f in q("SELECT id, chunk_size FROM files WHERE tid=? ORDER BY id", (old["id"],))]}
        res.update(issue_pin(old["id"]))
        return res
    rate_check(u)
    if body.get("text") is not None:
        return await create_text(u, body)
    files = files_of(body)
    if not files or len(files) > MAX_FILES:
        raise HTTPException(400, f"파일은 1~{MAX_FILES}개까지 보낼 수 있습니다.")
    total = check_space(u, files)
    ttl = max(600, min(num(body.get("ttl"), TTL_SEC), TTL_SEC))
    if is_big(total):
        ttl = min(ttl, BIG_TTL)
    max_dl = max(0, min(num(body.get("max_downloads")), 100))
    pw_hash, pw_salt = await password_of(body)
    now = int(time.time())
    tid = secrets.token_urlsafe(16)
    q("INSERT INTO transfers(id,owner,created,expires,status,total,max_dl,pw_hash,pw_salt,big_since,note,store_id,one_device,ttl,cid) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
      (tid, u["kakao_id"], now, now + ttl, "uploading", total, max_dl, pw_hash, pw_salt, now if is_big(total) else None, note_of(body),
       choose_store(u), 1 if body.get("one_device") else 0, ttl, cid))
    bump("transfers"); bump("bytes", total); bump_user(u["kakao_id"], sent=1, bytes=total)
    out = insert_files(tid, files)
    res = {"id": tid, "link": f"{BASE_URL}/r/{tid}", "expires": now + ttl, "locked": bool(pw_hash),
           "max_downloads": max_dl, "chunk_size": CHUNK_SIZE, "files": out, "big": is_big(total)}
    res.update(issue_pin(tid))
    return res


NOTE_MAX = 200


def note_of(body):
    """보낸 사람 메모: 200자, 줄바꿈은 최대 3줄, 제어 문자 제거"""
    n = str(body.get("note") or "").strip()
    if not n:
        return None
    n = re.sub(r"[\x00-\x08\x0b-\x1f\x7f\u200b-\u200f\u202a-\u202e]", "", n)
    n = "\n".join([ln.strip() for ln in n.splitlines() if ln.strip()][:3])
    if len(n) > NOTE_MAX:
        raise HTTPException(400, f"메모는 {NOTE_MAX}자까지 쓸 수 있어요.")
    return n or None


async def password_of(body):
    pw = str(body.get("password") or "")
    if not pw:
        return None, None
    if not 4 <= len(pw) <= 64:
        raise HTTPException(400, "비밀번호는 4~64자로 정하세요.")
    return await asyncio.to_thread(hash_pw, pw)     # 일부러 느린 계산(scrypt) → 다른 요청을 막지 않게


def free_space() -> int:
    """지금 남은 디스크에서, 올리는 중인 파일이 앞으로 더 쓸 양을 뺀 값 (미리 잡은 크기는 희소 파일이라 남은 용량에 안 보임)"""
    due = q("""SELECT COALESCE(SUM(f.size-f.received),0) s FROM files f JOIN transfers t ON t.id=f.tid
               WHERE t.status='uploading' AND f.received<f.size""", one=True)["s"]
    return shutil.disk_usage(FILES_DIR).free - due


def check_space(u, files):
    if not files or len(files) > MAX_FILES:
        raise HTTPException(400, f"파일은 1~{MAX_FILES}개까지 보낼 수 있습니다.")
    total = 0
    for f in files:
        if int(f.get("size", -1)) < 0:
            raise HTTPException(400, "잘못된 파일 정보")
        total += int(f["size"])
    if total > MAX_TRANSFER:
        raise HTTPException(413, f"전송 1건은 최대 {MAX_TRANSFER / 1024**3:g}GB까지입니다.")
    used = q("""SELECT COALESCE(SUM(total),0) s FROM transfers WHERE owner=? AND expires>?
                AND (store_id IS NULL OR store_id NOT IN (SELECT id FROM stores WHERE owner=?))""",
             (u["kakao_id"], int(time.time()), u["kakao_id"]), one=True)["s"]
    if active_store(u["kakao_id"]):
        used = 0   # 내 저장소를 쓰는 사람은 서버 보관 한도 대신 자기 버킷 용량을 씀
    if used + total > USER_QUOTA:
        raise HTTPException(413, f"보관 용량 한도({USER_QUOTA / 1024**3:g}GB)를 넘어요. 지금 {used / 1024**3:.1f}GB 사용 중이에요. "
                                 "내 전송에서 다 받은 전송을 지우세요.")
    if free_space() - total < MIN_FREE:
        raise HTTPException(507, "서버 저장 공간이 부족합니다.")
    return total


def insert_files(tid, files):
    out = []
    for f in files:
        size = int(f["size"])
        cs = int(f.get("chunk_size") or CHUNK_SIZE)
        cs = max(CHUNK_MIN, min(cs, CHUNK_LIMIT))       # 파일 크기별 조각 크기 (클라이언트 제안, 서버가 범위 제한)
        name = safe_name(str(f.get("name", "file")))
        path = safe_path(f.get("path") or "")
        if path and not path.endswith(name):
            path = ""
        fid = insert("INSERT INTO files(tid,name,size,chunk_size,path,fp) VALUES(?,?,?,?,?,?)",
                     (tid, name, size, cs, path, str(f.get("fp") or "")[:128]))
        with open(fpath(fid), "wb") as fh:
            fh.truncate(size)   # 희소 파일로 미리 크기 확보 → 조각을 순서와 무관하게 제자리에 기록
        out.append({"id": fid, "chunk_size": cs})
    return out


@app.post("/api/transfers/{tid}/files")
async def add_files(tid: str, req: Request):
    """이미 보낸 전송에 파일 추가 — 번호·링크·받는 사람 화면은 그대로"""
    u = require_user(req)
    t = owned(tid, u)
    if t["kind"] != "files" or t["expires"] < time.time():
        raise HTTPException(400, "파일을 더할 수 없는 전송이에요.")
    if CLAMD and t["scan"] == "infected":
        raise HTTPException(400, "파일을 더할 수 없는 전송이에요.")
    files = files_of(await body_of(req))
    if len(files) + q("SELECT COUNT(*) c FROM files WHERE tid=?", (tid,), one=True)["c"] > MAX_FILES:
        raise HTTPException(400, f"전송 1건에는 파일을 {MAX_FILES}개까지 담을 수 있어요.")
    total = check_space(u, files)
    expires, since = t["expires"], t["big_since"]
    if is_big(t["total"] + total):   # 더해서 커지면 그때부터 큰 전송 보관 시간 안에 삭제
        since = since or int(time.time())
        expires = min(expires, since + BIG_TTL)
    q("UPDATE transfers SET total=total+?, status='uploading', up_at=?, expires=?, big_since=?, done_at=COALESCE(done_at, CASE WHEN status='ready' THEN created END) WHERE id=?",
      (total, int(time.time()), expires, since, tid))
    out = insert_files(tid, files)
    res = {"id": tid, "link": f"{BASE_URL}/r/{tid}", "expires": expires, "locked": bool(t["pw_hash"]),
           "max_downloads": t["max_dl"], "chunk_size": CHUNK_SIZE, "files": out, "added": True,
           "big": is_big(t["total"] + total)}
    res.update(issue_pin(tid))
    return res


TEXT_MAX = 100_000


async def create_text(u, body):
    """텍스트·링크 보내기 (airbridge의 클립보드 공유를 번호 방식으로)"""
    text = str(body.get("text") or "")
    if not text.strip():
        raise HTTPException(400, "보낼 내용을 입력하세요.")
    if len(text) > TEXT_MAX:
        raise HTTPException(413, f"텍스트는 {TEXT_MAX:,}자까지 보낼 수 있습니다.")
    ttl = max(600, min(num(body.get("ttl"), TTL_SEC), TTL_SEC))
    max_dl = max(0, min(num(body.get("max_downloads")), 100))
    now = int(time.time())
    tid = secrets.token_urlsafe(16)
    pw_hash, pw_salt = await password_of(body)
    q("INSERT INTO transfers(id,owner,created,expires,status,total,max_dl,kind,text,pw_hash,pw_salt,scan,one_device) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
      (tid, u["kakao_id"], now, now + ttl, "ready", len(text.encode()), max_dl, "text", text, pw_hash, pw_salt,
       "clean" if CLAMD else "", 1 if body.get("one_device") else 0))
    bump("transfers"); bump("texts"); bump_user(u["kakao_id"], sent=1, bytes=len(text.encode()))
    q("INSERT INTO files(tid,name,size,received,contig,chunk_size) VALUES(?,?,?,?,?,?)",
      (tid, "텍스트", len(text.encode()), len(text.encode()), len(text.encode()), CHUNK_SIZE))
    res = {"id": tid, "link": f"{BASE_URL}/r/{tid}", "expires": now + ttl, "max_downloads": max_dl,
           "kind": "text", "files": []}
    res.update(issue_pin(tid))
    return res


@app.post("/api/transfers/resumable")
async def find_resumable(req: Request):
    """같은 파일들(지문 일치)을 다시 고르면, 끊긴 업로드를 찾아 이어 올린다 (새로고침·앱 종료 대비)"""
    u = require_user(req)
    b = await body_of(req)
    fps = sorted(str(x) for x in items_of(b.get("fps")))
    only = str(b.get("tid") or "")           # 내 전송 카드에서 고른 전송. 그때는 남은 파일이 다 들어 있기만 하면 됨
    if not fps or (not only and "" in fps):
        return {"found": False}
    now = int(time.time())
    for t in q("SELECT * FROM transfers WHERE owner=? AND status='uploading' AND kind='files' AND expires>? AND (?='' OR id=?) "
               "ORDER BY created DESC LIMIT 20", (u["kakao_id"], now, only, only)):
        fs = q("SELECT * FROM files WHERE tid=? ORDER BY id", (t["id"],))
        left = [f for f in fs if f["contig"] < f["size"]]
        if only:
            if any(f["fp"] not in fps for f in left):
                return {"found": False, "left": [f["name"] for f in left if f["fp"] not in fps][:3]}
            fs = left
        elif sorted(f["fp"] for f in fs) != fps:
            if not left or sorted(f["fp"] for f in left) != fps:
                continue
            fs = left                        # 보낸 전송에 더하다 멈춘 파일만 다시 고른 경우
        q("UPDATE transfers SET up_at=? WHERE id=?", (now, t["id"]))   # 미완료 정리 시계 다시 시작
        out = [{"id": f["id"], "fp": f["fp"], "chunk_size": f["chunk_size"] or CHUNK_SIZE,
                "chunks": [r["idx"] for r in q("SELECT idx FROM chunks WHERE fid=?", (f["id"],))]} for f in fs]
        res = {"found": True, "id": t["id"], "link": f"{BASE_URL}/r/{t['id']}", "expires": t["expires"],
               "received": sum(f["received"] for f in fs), "total": sum(f["size"] for f in fs), "files": out,
               "locked": bool(t["pw_hash"]), "big": is_big(t["total"])}
        res.update(issue_pin(t["id"]))
        return res
    return {"found": False}


def _pwrite(path, data, off):
    fd = os.open(path, os.O_WRONLY)
    try:
        view, done = memoryview(data), 0
        while done < len(view):
            done += os.pwrite(fd, view[done:], off + done)
    finally:
        os.close(fd)


def _advance(fid):
    """조각 기록 후 받은 바이트·앞에서부터 연속으로 채워진 위치(contig)를 갱신"""
    with _lock:
        f = _db.execute("SELECT tid, size, chunk_size, contig FROM files WHERE id=?", (fid,)).fetchone()
        if not f:                            # 올리는 사이에 파일이나 전송이 지워짐
            _db.execute("DELETE FROM chunks WHERE fid=?", (fid,))
            return None
        cs = f["chunk_size"] or CHUNK_SIZE
        idx = f["contig"] // cs
        have = {r[0] for r in _db.execute("SELECT idx FROM chunks WHERE fid=? AND idx>=?", (fid, idx))}
        while idx in have:
            idx += 1
        contig = min(f["size"], idx * cs)
        rec = _db.execute("SELECT COALESCE(SUM(len),0) FROM chunks WHERE fid=?", (fid,)).fetchone()[0]
        _db.execute("UPDATE files SET contig=?, received=? WHERE id=?", (contig, rec, fid))
        _db.execute("UPDATE transfers SET up_at=? WHERE id=?", (int(time.time()), f["tid"]))
    return rec, contig


@app.put("/api/transfers/{tid}/files/{fid}/chunks/{idx}")
async def put_chunk(tid: str, fid: int, idx: int, req: Request):
    """여러 조각을 동시에 받는다 (S3 multipart / tus concatenation 방식). 같은 조각 재전송은 덮어쓰기."""
    up_auth(tid, req)
    f = q("SELECT * FROM files WHERE id=? AND tid=?", (fid, tid), one=True)
    if not f:
        raise HTTPException(404, "파일을 찾을 수 없습니다.")
    cs = f["chunk_size"] or CHUNK_SIZE
    count = max(1, -(-f["size"] // cs))
    if idx < 0 or idx >= count:
        raise HTTPException(400, "잘못된 조각 번호")
    expect = min(cs, f["size"] - idx * cs)
    # 이미 받은 조각: 응답만 끊겨 다시 온 것. 받는 중인 사람이 있을 수 있어 다시 쓰지 않고 흘려버림
    if f["contig"] >= f["size"] or q("SELECT 1 FROM chunks WHERE fid=? AND idx=?", (fid, idx), one=True):
        async for _ in req.stream():
            pass
        return {"received": f["received"], "contig": f["contig"]}
    # 조각을 메모리에 모으지 않고 1MB 씩 제자리에 씀 (여럿이 큰 파일을 올려도 메모리가 늘지 않음).
    # 다 쓰고 크기·해시가 맞을 때만 '받은 조각'으로 기록하므로, 중간에 끊기거나 깨진 조각은 아무도 읽지 않음
    got, h, buf, base = 0, hashlib.sha256(), bytearray(), idx * cs
    want = (req.headers.get("x-chunk-sha256") or "").lower()

    async def flush():
        nonlocal buf
        data, buf = buf, bytearray()

        def work():
            _pwrite(fpath(fid), data, base + got - len(data))
            if want:
                h.update(data)
        await asyncio.to_thread(work)
    try:
        async for part in req.stream():
            got += len(part)
            if got > expect:
                raise HTTPException(413, "조각 크기 초과")
            buf += part
            if len(buf) >= 1 << 20:
                await flush()
        if got != expect:
            raise HTTPException(400, f"조각 크기가 맞지 않습니다 ({got}/{expect})")
        if buf:
            await flush()
    except FileNotFoundError:
        raise HTTPException(404, "파일을 찾을 수 없습니다.")
    except OSError as e:
        print("write error:", fid, e)
        raise HTTPException(507, "서버 저장 공간이 부족합니다.")
    if want and not hmac.compare_digest(h.hexdigest(), want):   # 전송 중 손상되면 기록하지 않고 다시 받음
        raise HTTPException(422, "조각이 전송 중 손상되었어요. 다시 보낼게요.")
    q("INSERT OR REPLACE INTO chunks(fid,idx,len) VALUES(?,?,?)", (fid, idx, expect))
    adv = _advance(fid)
    if not adv:
        raise HTTPException(404, "파일을 찾을 수 없습니다.")
    rec, contig = adv
    return {"received": rec, "contig": contig}


@app.get("/api/transfers/{tid}/files/{fid}/chunks")
def list_chunks(tid: str, fid: int, req: Request):
    """이미 받은 조각 번호 (재시도·이어 올리기용)"""
    up_auth(tid, req)
    return {"chunks": [r["idx"] for r in q("SELECT idx FROM chunks WHERE fid=? ORDER BY idx", (fid,))]}


@app.post("/api/transfers/{tid}/complete")
async def complete(tid: str, req: Request):
    t = q("SELECT * FROM transfers WHERE id=?", (tid,), one=True) if TID_RE.match(tid) else None
    tok = req.headers.get("x-sp-up", "")
    if not (tok and t and t["via_req"] and t["status"] == "ready" and hmac.compare_digest(tok, up_token(tid))):
        t = up_auth(tid, req)
    if t["status"] == "ready":       # 마무리 응답이 끊겨 다시 온 요청: 알림·통계를 두 번 내지 않음
        return {"ok": True, "scan": "pending" if CLAMD and t["scan"] == "pending" else None}
    if q("SELECT id FROM files WHERE tid=? AND contig<>size", (tid,)):
        raise HTTPException(400, "아직 업로드되지 않은 파일이 있습니다.")
    now, first = int(time.time()), not t["done_at"]
    expires = t["expires"]
    if first and t["ttl"]:           # 보관 시간은 다 올라온 때부터 (느린 망에서 올리다 다 지나가지 않게). 만든 때부터 하루는 넘지 않음
        expires = min(max(expires, now + t["ttl"]), t["created"] + (min(TTL_SEC, BIG_TTL) if is_big(t["total"]) else TTL_SEC))
        expires = max(expires, t["expires"])
    with _lock:                      # 동시에 두 번 와도 한 번만
        if not _db.execute("UPDATE transfers SET status='ready', done_at=COALESCE(done_at,?), expires=? WHERE id=? AND status='uploading'",
                           (now, expires, tid)).rowcount:
            return {"ok": True, "scan": "pending" if CLAMD else None}
    if CLAMD:
        q("UPDATE transfers SET scan='pending', scan_detail=NULL WHERE id=?", (tid,))
        task = asyncio.create_task(scan_transfer(tid))
        _bg_tasks.add(task)                      # 참조를 붙잡아 두어 작업이 중간에 사라지지 않게
        task.add_done_callback(_bg_tasks.discard)
    ht = asyncio.create_task(hash_transfer(tid)); _bg_tasks.add(ht); ht.add_done_callback(_bg_tasks.discard)
    if first:
        await after_ready(tid)
    return {"ok": True, "scan": "pending" if CLAMD else None}


# ---------------------------------------------------------------- 바이러스 검사 (clamd INSTREAM)
_bg_tasks: set = set()
def _clamd_scan(path):
    import socket
    import struct
    if ":" in CLAMD and not CLAMD.startswith("/"):
        host, port = CLAMD.rsplit(":", 1)
        sock = socket.create_connection((host, int(port)), timeout=60)
    else:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(60)
        sock.connect(CLAMD)
    with sock:
        sock.sendall(b"zINSTREAM\0")
        with open(path, "rb") as fh:
            while True:
                b = fh.read(1 << 20)
                if not b:
                    break
                sock.sendall(struct.pack("!I", len(b)) + b)
        sock.sendall(struct.pack("!I", 0))
        reply = b""
        while not reply.endswith(b"\0"):
            part = sock.recv(4096)
            if not part:
                break
            reply += part
    return reply.rstrip(b"\0").decode(errors="replace")       # "stream: OK" / "stream: Eicar-... FOUND" / "... ERROR"


_scanning: set = set()


async def resume_scans():
    """서버가 다시 시작되는 등으로 멈춘 검사를 이어서 함 (받는 사람이 '검사 중'에 갇히지 않게)"""
    if not CLAMD:
        return
    for t in q("SELECT id FROM transfers WHERE scan='pending' AND status='ready'"):
        if t["id"] not in _scanning:
            await scan_transfer(t["id"])


async def scan_transfer(tid):
    _scanning.add(tid)
    try:
        await _scan_transfer(tid)
    finally:
        _scanning.discard(tid)


async def _scan_transfer(tid):
    result, detail = "clean", []
    for f in q("SELECT id, name FROM files WHERE tid=? AND rstate='' ORDER BY id", (tid,)):   # 저장소로 옮긴 파일은 옮기기 전에 검사함
        try:
            r = await asyncio.to_thread(_clamd_scan, fpath(f["id"]))
        except Exception as e:  # noqa
            r = f"ERROR {e}"
        if r.endswith("FOUND"):
            result = "infected"
            detail.append(f"{f['name']}: {r.split(':', 1)[-1].replace('FOUND', '').strip()}")
        elif not r.endswith("OK") and result != "infected":
            result = "error"
            detail.append(f"{f['name']}: {r}")
    if not q("SELECT id FROM transfers WHERE id=?", (tid,), one=True):
        return
    q("UPDATE transfers SET scan=?, scan_detail=? WHERE id=?", (result, "; ".join(detail)[:500] or None, tid))
    print(f"scan {tid}: {result} {detail}")
    await notify(tid, {"type": "scan", "tid": tid, "result": result, "detail": "; ".join(detail)[:300]})


@app.post("/api/transfers/{tid}/pin")
def new_pin(tid: str, req: Request):
    t = owned(tid, require_user(req))
    if t["expires"] < time.time():
        raise HTTPException(410, "만료된 전송입니다.")
    return nocache(JSONResponse(issue_pin(tid)))


@app.patch("/api/transfers/{tid}")
async def edit_transfer(tid: str, req: Request):
    """보낸 뒤 설정 바꾸기: 비밀번호·받기 횟수·한 기기·메모. 보낸 항목만 바꿈"""
    t = owned(tid, require_user(req))
    if t["expires"] < time.time():
        raise HTTPException(404, "없거나 만료된 전송입니다.")
    b = await body_of(req)
    sets, args = [], []
    if "password" in b:                      # "" 이면 비밀번호 없앰
        h, salt = await password_of(b)
        sets += ["pw_hash=?", "pw_salt=?"]; args += [h, salt]
    if "max_downloads" in b:
        n = max(0, min(num(b.get("max_downloads")), 100))
        used = q("SELECT MAX(downloads) m FROM files WHERE tid=?", (tid,), one=True)["m"] or 0
        if n and n <= used:
            raise HTTPException(400, f"이미 {used}번 받아 갔어요. 그보다 큰 횟수로 정하거나 제한을 없애세요.")
        sets.append("max_dl=?"); args.append(n)
    if "one_device" in b:
        on = 1 if b["one_device"] else 0
        sets.append("one_device=?"); args.append(on)
        if on != t["one_device"]:
            sets.append("dev_lock=NULL")
    if b.get("reset_device"):                # 받는 사람이 기기를 바꿨을 때: 다음에 여는 기기로 다시 묶음
        sets.append("dev_lock=NULL")
    if "note" in b and t["kind"] == "files":
        sets.append("note=?"); args.append(note_of(b))
    if sets:
        q(f"UPDATE transfers SET {', '.join(dict.fromkeys(sets))} WHERE id=?", (*args, tid))
    return {"ok": True}


@app.post("/api/transfers/{tid}/relink")
async def relink(tid: str, req: Request):
    """새 링크 발급: 예전 링크·번호는 바로 못 쓰게 됨 (파일을 다시 올리지 않음)"""
    t = owned(tid, require_user(req))
    if t["status"] != "ready" or t["expires"] < time.time():
        raise HTTPException(400, "다 올라온 전송만 새 링크를 만들 수 있어요.")
    new = secrets.token_urlsafe(16)
    with _lock:
        _db.execute("BEGIN IMMEDIATE")
        try:
            _db.execute("UPDATE transfers SET id=?, dev_lock=NULL WHERE id=?", (new, tid))
            for tb in ("files", "events", "reports"):
                _db.execute(f"UPDATE {tb} SET tid=? WHERE tid=?", (new, tid))
            _db.execute("DELETE FROM pins WHERE tid=?", (tid,))
            _db.execute("COMMIT")
        except Exception:
            _db.execute("ROLLBACK")
            raise
    if CLAMD and t["scan"] == "pending":     # 예전 주소로 돌던 검사는 결과를 못 남기므로 새 주소로 다시
        task = asyncio.create_task(scan_transfer(new)); _bg_tasks.add(task); task.add_done_callback(_bg_tasks.discard)
    return {"id": new, "link": f"{BASE_URL}/r/{new}"}


@app.delete("/api/transfers/{tid}/files/{fid}")
async def remove_file(tid: str, fid: int, req: Request):
    """보낸 전송에서 파일 하나만 빼기 (링크·번호는 그대로)"""
    t = owned(tid, require_user(req))
    fs = q("SELECT * FROM files WHERE tid=?", (tid,))
    f = next((x for x in fs if x["id"] == fid), None)
    if not f or t["kind"] != "files":
        raise HTTPException(404)
    if len(fs) == 1:
        raise HTTPException(400, "마지막 파일이에요. 전송을 삭제하세요.")
    q("DELETE FROM files WHERE id=?", (fid,))
    q("DELETE FROM chunks WHERE fid=?", (fid,))
    q("UPDATE transfers SET total=MAX(total-?,0) WHERE id=?", (f["size"], tid))
    if t["store_id"] and f["rkey"]:
        remote_delete(t["store_id"], [f["rkey"]])
    for p in [fpath(fid)] + [thumb_path(fid, z) for z in THUMB_SIZES]:
        p.unlink(missing_ok=True)
    if t["status"] == "uploading" and all(x["contig"] >= x["size"] for x in fs if x["id"] != fid):
        await complete(tid, req)             # 멈춘 파일을 빼서 나머지가 다 올라온 상태면 전송 완료
    return {"ok": True, "left": len(fs) - 1}


@app.post("/api/transfers/delete")
async def remove_many(req: Request):
    """여러 전송 한꺼번에 삭제 (내 것만)"""
    u = require_user(req)
    ids = [str(x) for x in items_of((await body_of(req)).get("ids"))][:100]
    n = 0
    for tid in ids:
        t = q("SELECT owner FROM transfers WHERE id=?", (tid,), one=True)
        if t and t["owner"] == u["kakao_id"]:
            await asyncio.to_thread(delete_transfer, tid); n += 1
    return {"deleted": n}


ZIP_LIST = 300


@app.get("/api/r/{tid}/files/{fid}/zip")
async def zip_listing(tid: str, fid: int, req: Request):
    """압축 파일을 받기 전에 안에 든 파일 목록 보기 (풀지 않고 목차만 읽음)"""
    t = live_transfer(tid)
    gate(t, req)
    f = q("SELECT * FROM files WHERE id=? AND tid=?", (fid, tid), one=True)
    _diag_limit(req, "ziplist", 60, 600)
    if not f or f["name"].rsplit(".", 1)[-1].lower() != "zip" or f["contig"] < f["size"]:
        raise HTTPException(404)
    rem = remote_of(t, f)

    def name_of(i):
        if i.flag_bits & 0x800:
            return i.filename
        try:                                 # 한글 윈도우에서 만든 ZIP: 이름이 CP949
            return i.orig_filename.encode("cp437").decode("cp949")
        except (UnicodeEncodeError, UnicodeDecodeError):
            return i.filename

    def run():
        import zipfile
        rd = (lambda a, b: storage.read_range(rem[0], rem[1], a, b)) if rem else (lambda a, b: _read_local(fpath(fid), a, b))
        with zipfile.ZipFile(io.BufferedReader(storage.RangeFile(rd, f["size"]), 1 << 16)) as z:
            infos = [i for i in z.infolist() if not i.is_dir()]
            return {"count": len(infos), "total": sum(i.file_size for i in infos), "locked": any(i.flag_bits & 1 for i in infos),
                    "items": [{"name": name_of(i)[:300], "size": i.file_size} for i in infos[:ZIP_LIST]]}
    try:
        return nocache(JSONResponse(await asyncio.to_thread(run)))
    except Exception:
        raise HTTPException(422, "압축 파일 목록을 읽지 못했어요.")


def _read_local(path, a, b):
    with open(path, "rb") as fh:
        fh.seek(a)
        return fh.read(b - a)


@app.delete("/api/transfers/{tid}")
def remove(tid: str, req: Request):
    owned(tid, require_user(req))
    delete_transfer(tid)
    return {"ok": True}


@app.get("/api/my")
def my(req: Request):
    u = require_user(req)
    out = []
    for t in q("SELECT * FROM transfers WHERE owner=? AND expires>=? ORDER BY created DESC LIMIT 300",
               (u["kakao_id"], int(time.time()))):
        fs = q("SELECT id,name,size,contig,received,downloads FROM files WHERE tid=? ORDER BY id", (t["id"],))
        last = q("SELECT at, device FROM events WHERE tid=? AND state='done' ORDER BY id DESC LIMIT 1", (t["id"],), one=True)
        out.append({"id": t["id"], "status": t["status"], "created": t["created"], "expires": t["expires"], "kind": t["kind"],
                    "premium": bool(t["premium"]), "big": is_big(t["total"]),
                    "last_at": last["at"] if last else None, "last_device": last["device"] if last else None,
                    "total": t["total"], "max_downloads": t["max_dl"], "count": len(fs),
                    "first": fs[0]["name"] if fs else "", "downloads": max([f["downloads"] for f in fs] or [0]),
                    # 내 전송 목록에 보일 사진 썸네일 (최대 3장, 다 올라온 사진·동영상만)
                    "thumbs": list(itertools.islice((f["id"] for f in fs if t["kind"] == "files" and f["contig"] >= f["size"] and _thumbable(f)), 3)),
                    "replies": [dict(text=r["name"], device=r["device"], at=r["at"]) for r in
                                q("SELECT name, device, at FROM events WHERE tid=? AND kind='reply' ORDER BY id DESC LIMIT 3", (t["id"],))],
                    "from_name": t["from_name"], "via_req": bool(t["via_req"]), "one_device": bool(t["one_device"]),
                    "device_used": bool(t["dev_lock"]), "locked": bool(t["pw_hash"]), "note": t["note"],
                    **(_left_of(t, fs) if t["status"] == "uploading" else {})})
    return nocache(JSONResponse({"items": out}))


def _left_of(t, fs):
    """덜 올라온 전송: 얼마나 올라왔는지, 지금 올리는 중인지, 다시 골라야 할 파일"""
    left = [f for f in fs if f["contig"] < f["size"]]
    return {"pct": sum(f["received"] for f in fs) * 100 // max(1, sum(f["size"] for f in fs)),
            "live": max(t["up_at"], t["created"]) > time.time() - 60, "left": [f["name"] for f in left][:3], "left_n": len(left)}


# ---------------------------------------------------------------- 받기 (로그인 불필요)
@app.post("/api/human")
async def human_check(req: Request):
    """Turnstile 토큰을 Cloudflare 에 확인하고, 통과하면 30분짜리 '사람 확인' 쿠키를 줌"""
    _diag_limit(req, "human", 20, 600)
    if not turnstile_ready():
        raise HTTPException(400, "사람 확인이 설정되지 않았어요.")
    token = str((await body_of(req)).get("token") or "")
    if not token or len(token) > 4096:
        raise HTTPException(400, "사람 확인을 다시 해 주세요.")
    ip = ip_of(req.headers, req.client)
    try:
        r = await asyncio.to_thread(verify_turnstile, token, ip)
    except Exception:
        raise HTTPException(503, "사람 확인 서버에 연결하지 못했어요. 잠시 뒤 다시 해 주세요.")
    host = urllib.parse.urlsplit(BASE_URL).hostname or ""
    if not r.get("success") or (r.get("hostname") and host and r["hostname"] != host and not DEV_INSECURE):
        bump("bot_fail")
        raise HTTPException(403, "사람 확인을 통과하지 못했어요. 다시 해 주세요.")
    bump("bot_pass")
    resp = JSONResponse({"ok": True})
    set_cookie(resp, "sp_human", make_cookie(_human_tag(ip), HUMAN_SEC), HUMAN_SEC)
    return resp


@app.post("/api/redeem")
async def redeem(req: Request):
    bot_gate(req, "redeem")
    body = await body_of(req)
    return {"id": redeem_pin(str(body.get("pin", "")).strip(), ip_of(req.headers, req.client))}


@app.get("/api/r/{tid}")
def info(tid: str, req: Request):
    t = live_transfer(tid)
    mine = is_owner(t, req.cookies)
    new_dev = None
    if t["one_device"] and not mine:   # 한 기기에서만: 이 기기 표식을 정하고 처음 연 기기로 묶음
        if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", req.cookies.get("sp_dev", "") or ""):
            new_dev = secrets.token_urlsafe(18)
            req._cookies = dict(req.cookies, sp_dev=new_dev)
        if unlocked(t, req.cookies) and not device_ok(t, req):
            raise HTTPException(403, "이 전송은 처음 연 한 기기에서만 받을 수 있어요.")
        t = q("SELECT * FROM transfers WHERE id=?", (tid,), one=True)
    m = 0 if mine else t["max_dl"]     # 본인에게는 받기 횟수 제한·미리보기 제한 없음
    owner = q("SELECT nickname FROM users WHERE kakao_id=?", (t["owner"],), one=True)
    if not unlocked(t, req.cookies):   # 비밀번호 전: 파일 이름·크기는 보여주지 않음
        r0 = nocache(JSONResponse({"id": tid, "kind": t["kind"], "locked": True, "expires": t["expires"],
                                   "sender": owner["nickname"] if owner else "",
                                   "count": q("SELECT COUNT(*) c FROM files WHERE tid=?", (tid,), one=True)["c"]}))
        if new_dev:
            set_cookie(r0, "sp_dev", new_dev, 400 * 86400)
        return r0
    files = [dict(id=f["id"], name=f["name"], path=f["path"], size=f["size"], received=f["received"],
                  contig=f["contig"], left=(max(0, m - f["downloads"]) if m else None),
                  preview=(not m and t["kind"] == "files" and preview_type(f["name"]) or None),
                  thumb=bool(not m and t["kind"] == "files" and (media_kind(f["name"]) == "image" and f["name"].rsplit(".", 1)[-1].lower() in THUMB_EXT
                                                                 or media_kind(f["name"]) == "video" and FFMPEG)),
                  media=(media_kind(f["name"]) if t["kind"] == "files" else None),
                  sha256=(f["sha256"] if len(f["sha256"]) == 64 else None),
                  jpg=bool(HEIF_OK and t["kind"] == "files" and f["name"].rsplit(".", 1)[-1].lower() in ("heic", "heif")))
             for f in q("SELECT * FROM files WHERE tid=? ORDER BY id", (tid,))]
    resp = nocache(JSONResponse({"id": tid, "kind": t["kind"], "status": t["status"], "expires": t["expires"], "total": t["total"],
                                 "max_downloads": m, "sender": owner["nickname"] if owner else "", "locked": False,
                                 "protected": bool(t["pw_hash"]), "scan": t["scan"] if CLAMD else None,
                                 "scan_detail": t["scan_detail"] if CLAMD and t["scan"] == "infected" else None,
                                 "note": t["note"], "mine": mine, "files": files, "one_device": bool(t["one_device"]),
                                 "from_name": t["from_name"] if mine else None}))
    if new_dev:
        set_cookie(resp, "sp_dev", new_dev, 400 * 86400)
    return resp


@app.post("/api/r/{tid}/unlock")
async def unlock(tid: str, req: Request):
    t = live_transfer(tid)
    if not t["pw_hash"]:
        return {"ok": True}
    ip = ip_of(req.headers, req.client)
    check_blocked(ip)                                       # 번호와 같은 점진적 잠금 적용
    bot_gate(req, "unlock")
    pw = str((await body_of(req)).get("password") or "")
    h, _ = await asyncio.to_thread(hash_pw, pw, t["pw_salt"])
    if not hmac.compare_digest(h, t["pw_hash"]):
        record_fail(ip)
        raise HTTPException(403, "비밀번호가 맞지 않아요.")
    resp = JSONResponse({"ok": True})
    ttl = max(60, t["expires"] - int(time.time()))
    set_cookie(resp, "spu_" + tid, make_cookie(unlock_tag(t), ttl), ttl)
    return resp


# ---------------------------------------------------------------- 받기 기록 · 보낸 사람 실시간 알림
_watchers: dict = {}   # tid -> set(WebSocket) : 보낸 사람(소유자)의 열린 화면들


def device_of(ua: str) -> str:
    ua = ua or ""
    if "iPad" in ua or ("Macintosh" in ua and "Mobile" in ua):
        return "iPad"
    for key, name in (("iPhone", "iPhone"), ("Android", "Android"), ("Windows", "Windows PC"),
                      ("Macintosh", "Mac"), ("CrOS", "Chromebook"), ("Linux", "Linux")):
        if key in ua:
            return name
    if ua.startswith("curl") or "Wget" in ua:
        return "명령줄"
    return "기기"


def who_of(req: Request) -> str:
    """같은 사람이 여러 번 받았는지 구분용 (IP 원문은 저장하지 않음)"""
    ip = ip_of(req.headers, req.client)
    return hmac.new(SECRET, ip.encode(), hashlib.sha256).hexdigest()[:10]


async def notify(tid, payload):
    """보낸 사람의 열린 화면에 실시간으로: 그 전송 화면과, 홈을 열어 둔 화면(내 전송 목록이 바로 바뀌게)"""
    seen, msg = _watchers.get(tid, set()), json.dumps(payload)
    for ws in list(seen):
        try:
            await ws.send_text(msg)
        except Exception:
            _watchers.get(tid, set()).discard(ws)
    o = q("SELECT owner FROM transfers WHERE id=?", (tid,), one=True)
    if o:
        for p in list(_peers.values()):
            if p["owner"] == o["owner"] and not p["tid"] and p["ws"] not in seen:
                await _send(p, payload)


# ---------------------------------------------------------------- 외부 저장소 (Cloudflare R2 · AWS S3)
import storage  # noqa: E402

ADMIN_STORE = "_admin"          # 관리자 공용 저장소의 owner 값
_store_cache: dict = {}


def store_conf(sid):
    """stores.id → 설정 (복호화, 캐시). 설정을 바꾸면 새 행이 생기므로 행 내용은 바뀌지 않음"""
    if not sid:
        return None
    c = _store_cache.get(sid)
    if c is None:
        r = q("SELECT conf FROM stores WHERE id=?", (sid,), one=True)
        if not r:
            return None
        try:
            c = storage.unseal(r["conf"], SECRET)
        except Exception:
            return None
        _store_cache[sid] = c
    return c


def active_store(owner):
    r = q("SELECT id FROM stores WHERE owner=? AND active=1 ORDER BY id DESC LIMIT 1", (owner,), one=True)
    return r["id"] if r else None


def choose_store(u):
    """새 전송을 어디에 보관할지: 내 저장소 → 관리자 공용 저장소 → 서버 디스크"""
    return active_store(u["kakao_id"]) or active_store(ADMIN_STORE)


def remote_of_fid(fid):
    """서버 사본이 없고 저장소로 옮긴 파일 → (설정, 키)"""
    f = q("SELECT f.rkey, f.rstate, t.store_id FROM files f JOIN transfers t ON t.id=f.tid WHERE f.id=?", (fid,), one=True)
    if not f or f["rstate"] != "up" or fpath(fid).exists():
        return None
    c = store_conf(f["store_id"])
    return (c, f["rkey"]) if c else None


def remote_of(t, f):
    if f["rstate"] != "up" or fpath(f["id"]).exists():
        return None
    c = store_conf(t["store_id"])
    return (c, f["rkey"]) if c else None


def remote_delete(sid, keys):
    c = store_conf(sid)
    if not c:
        return

    def run():
        try:
            storage.delete_keys(c, keys)
        except Exception as e:  # noqa
            print("remote delete error:", sid, storage.explain(e))
    threading.Thread(target=run, daemon=True).start()


def _offload_one(f):
    """다 올라온 파일 하나: 썸네일을 미리 만들고 → 저장소로 올리고 → 서버 사본 삭제"""
    conf = store_conf(f["store_id"])
    if not conf:
        q("UPDATE files SET rerr=?, rnext=? WHERE id=?", ("저장소 설정을 읽지 못했어요", int(time.time()) + 600, f["id"]))
        return
    src = fpath(f["id"])
    kind = media_kind(f["name"])
    try:   # 옮기기 전에 지문 (옮긴 뒤엔 서버에 사본이 없음)
        if not (q("SELECT sha256 FROM files WHERE id=?", (f["id"],), one=True) or {"sha256": "x"})["sha256"]:
            q("UPDATE files SET sha256=? WHERE id=?", (_sha_file(src), f["id"]))
    except OSError:
        pass
    try:
        if kind in ("image", "video") and _thumbable(f):
            for z in THUMB_SIZES:
                dst = thumb_path(f["id"], z)
                if not dst.exists():
                    try:
                        _make_thumb(src, dst, z, kind == "video")
                    except Exception:
                        pass
        key = storage.object_key(conf, f["tid"], f["id"])
        storage.put_file(conf, src, key)
        q("UPDATE files SET rkey=?, rstate='up', rerr=NULL WHERE id=?", (key, f["id"]))
        if q("SELECT 1 FROM files WHERE id=?", (f["id"],), one=True):
            src.unlink(missing_ok=True)
        else:                       # 올리는 동안 전송이 지워졌으면 저장소 객체도 지움
            storage.delete_keys(conf, [key])
        bump("offload_files"); bump("offload_bytes", f["size"])
    except Exception as e:  # noqa
        msg = storage.explain(e)
        q("UPDATE files SET rerr=?, rnext=? WHERE id=?", (msg, int(time.time()) + 600, f["id"]))
        print("offload error:", f["id"], msg)


def _sha_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for b in iter(lambda: fh.read(4 << 20), b""):
            h.update(b)
    return h.hexdigest()


async def hash_once(limit=2):
    """다 올라온 파일의 SHA-256 지문 계산 (받는 사람이 받은 파일과 비교할 수 있게)"""
    rows = q("""SELECT f.id FROM files f JOIN transfers t ON t.id=f.tid WHERE t.status='ready' AND t.kind='files'
                AND f.sha256='' AND f.rstate='' AND f.contig>=f.size ORDER BY f.id LIMIT ?""", (limit,))
    for f in rows:
        try:
            h = await asyncio.to_thread(_sha_file, fpath(f["id"]))
            q("UPDATE files SET sha256=? WHERE id=? AND rstate=''", (h, f["id"]))
        except OSError:
            q("UPDATE files SET sha256='-' WHERE id=?", (f["id"],))
    return len(rows)


async def hash_transfer(tid):
    """업로드가 끝나면 그 전송의 지문을 바로 계산 (루프를 기다리지 않음)"""
    for f in q("SELECT id FROM files WHERE tid=? AND sha256='' AND rstate='' AND contig>=size", (tid,)):
        try:
            h = await asyncio.to_thread(_sha_file, fpath(f["id"]))
            q("UPDATE files SET sha256=? WHERE id=? AND sha256=''", (h, f["id"]))
        except OSError:
            pass


async def offload_once(limit=4):
    now = int(time.time())
    rows = q("""SELECT f.id, f.tid, f.name, f.size, t.store_id FROM files f JOIN transfers t ON t.id=f.tid
                WHERE t.store_id IS NOT NULL AND t.status='ready' AND t.expires>? AND t.scan NOT IN ('pending')
                AND f.rstate='' AND f.contig>=f.size AND f.rnext<=? ORDER BY f.id LIMIT ?""", (now + 60, now, limit))
    for f in rows:
        await asyncio.to_thread(_offload_one, dict(f))
    return len(rows)


def _store_req(body, owner):
    """화면에서 받은 저장소 설정 → 검사. 비밀 키를 비워 두면 지금 쓰는 키를 그대로"""
    conf = dict(body or {})
    cur = store_conf(active_store(owner))
    for k in ("secret_key", "access_key"):
        if not str(conf.get(k) or "").strip() and cur:
            conf[k] = cur[k]
    try:
        return storage.validate(conf)
    except storage.StoreError as e:
        raise HTTPException(400, str(e))


def _store_status(owner):
    sid = active_store(owner)
    conf = store_conf(sid)
    ids = [r["id"] for r in q("SELECT id FROM stores WHERE owner=?", (owner,))]
    st = {"remote_files": 0, "remote_bytes": 0, "waiting": 0, "error": None}
    if ids:
        marks = ",".join("?" * len(ids))
        r = q(f"""SELECT SUM(f.rstate='up') n, COALESCE(SUM(CASE WHEN f.rstate='up' THEN f.size END),0) b,
                  SUM(f.rstate='' AND f.contig>=f.size) w FROM files f JOIN transfers t ON t.id=f.tid
                  WHERE t.store_id IN ({marks})""", tuple(ids), one=True)
        e = q(f"""SELECT f.rerr FROM files f JOIN transfers t ON t.id=f.tid WHERE t.store_id IN ({marks})
                  AND f.rerr IS NOT NULL ORDER BY f.id DESC LIMIT 1""", tuple(ids), one=True)
        st = {"remote_files": r["n"] or 0, "remote_bytes": r["b"] or 0, "waiting": r["w"] or 0, "error": e["rerr"] if e else None}
    return {"active": bool(conf), "conf": storage.public(conf), **st}


def _store_save(owner, conf, who):
    res = storage.test(conf)
    if not res["ok"]:
        raise HTTPException(400, "저장소에 연결하지 못해 저장하지 않았어요: " + res["error"])
    q("UPDATE stores SET active=0 WHERE owner=?", (owner,))    # 예전 설정은 이미 보낸 전송을 위해 남겨 둠
    q("INSERT INTO stores(owner,conf,created,active) VALUES(?,?,?,1)", (owner, storage.seal(conf, SECRET), int(time.time())))
    audit(who, "저장소 연결", owner, f"{conf['provider']} {conf['bucket']}")
    return res


@app.get("/api/storage")
def my_storage(req: Request):
    u = require_user(req)
    return nocache(JSONResponse({**_store_status(u["kakao_id"]), "admin_store": bool(active_store(ADMIN_STORE))}))


@app.post("/api/storage/test")
async def my_storage_test(req: Request):
    u = require_user(req)
    conf = _store_req(await body_of(req), u["kakao_id"])
    return await asyncio.to_thread(storage.test, conf)


@app.put("/api/storage")
async def my_storage_save(req: Request):
    u = require_user(req)
    conf = _store_req(await body_of(req), u["kakao_id"])
    res = await asyncio.to_thread(_store_save, u["kakao_id"], conf, f"user:{u['nickname']}")
    return {"ok": True, **res}


@app.delete("/api/storage")
def my_storage_off(req: Request):
    u = require_user(req)
    q("UPDATE stores SET active=0 WHERE owner=?", (u["kakao_id"],))
    return {"ok": True}


@app.get("/api/admin/storage")
def admin_storage(req: Request):
    require_admin(req)
    users = q("SELECT COUNT(DISTINCT owner) c FROM stores WHERE active=1 AND owner<>?", (ADMIN_STORE,), one=True)["c"]
    return nocache(JSONResponse({**_store_status(ADMIN_STORE), "user_stores": users}))


@app.post("/api/admin/storage/test")
async def admin_storage_test(req: Request):
    require_admin(req)
    conf = _store_req(await body_of(req), ADMIN_STORE)
    return await asyncio.to_thread(storage.test, conf)


@app.put("/api/admin/storage")
async def admin_storage_save(req: Request):
    who = require_admin(req)
    conf = _store_req(await body_of(req), ADMIN_STORE)
    res = await asyncio.to_thread(_store_save, ADMIN_STORE, conf, who)
    return {"ok": True, **res}


@app.delete("/api/admin/storage")
def admin_storage_off(req: Request):
    who = require_admin(req)
    q("UPDATE stores SET active=0 WHERE owner=?", (ADMIN_STORE,))
    audit(who, "저장소 끊기", ADMIN_STORE, "서버 디스크로 돌아감 (이미 옮긴 파일은 저장소에서 계속 받음)")
    return {"ok": True}


# ---------------------------------------------------------------- 받기 알림 (웹 푸시)
import webpush  # noqa: E402

WARN_BEFORE = 3600   # 만료 1시간 전


async def warn_expiring():
    """아무도 받지 않은 채 1시간 안에 지워질 전송 → 보낸 사람에게 한 번 알림 (푸시를 켠 사람만)"""
    if not cfg("push_enabled"):
        return
    now = int(time.time())
    rows = q("""SELECT t.id, t.owner, t.expires FROM transfers t WHERE t.warned=0 AND t.status='ready'
                AND t.expires > ? AND t.expires <= ? AND t.created < ?
                AND NOT EXISTS (SELECT 1 FROM events e WHERE e.tid=t.id AND e.state='done')
                AND EXISTS (SELECT 1 FROM push_subs p WHERE p.kakao_id=t.owner) LIMIT 50""",
             (now, now + WARN_BEFORE, now - WARN_BEFORE))
    if not rows:
        return
    v = vapid()
    subject = "mailto:" + (cfg("contact") or "admin@withpic.app") if "@" in (cfg("contact") or "@") else BASE_URL
    for t in rows:
        q("UPDATE transfers SET warned=1 WHERE id=?", (t["id"],))
        f = q("SELECT name, (SELECT COUNT(*) FROM files WHERE tid=?) c FROM files WHERE tid=? ORDER BY id LIMIT 1", (t["id"], t["id"]), one=True)
        mins = max(1, (t["expires"] - now) // 60)
        for sub in q("SELECT * FROM push_subs WHERE kakao_id=?", (t["owner"],)):
            lang = sub["lang"] if sub["lang"] in LANGS else "ko"
            what = (f["name"] + (" " + tr(lang, "외 {n}개", n=f["c"] - 1) if f["c"] > 1 else "")) if f else tr(lang, "텍스트")
            body = tr(lang, "아직 아무도 {what}을(를) 받지 않았어요. {mins}분 뒤에 지워져요.", what=what, mins=mins)
            code = await asyncio.to_thread(webpush.send, dict(sub), {"title": "SendPic", "body": body, "tag": "exp-" + t["id"], "url": "/?tab=mine"}, v, subject)
            if code in (404, 410):
                q("DELETE FROM push_subs WHERE endpoint=?", (sub["endpoint"],))
            bump("push_ok" if 200 <= code < 300 else "push_fail")

_vapid_cache: dict = {}
_push_last: dict = {}
PUSH_GAP = 20          # 같은 전송 알림은 20초에 한 번 (여러 파일을 연달아 받을 때 폭탄 방지)
_ZIP_RE = re.compile(r"^ZIP (\d+)개( \(골라 받기\))?$")


def vapid():
    if not _vapid_cache:
        row = q("SELECT value FROM settings WHERE key='_vapid'", one=True)
        if row:
            _vapid_cache.update(json.loads(row["value"]))
        else:
            v = webpush.new_vapid()
            q("INSERT OR IGNORE INTO settings(key,value) VALUES('_vapid',?)", (json.dumps(v),))
            _vapid_cache.update(json.loads(q("SELECT value FROM settings WHERE key='_vapid'", one=True)["value"]))
    return _vapid_cache


def ev_what(lang, kind, name):
    """받기 기록의 '무엇을' — DB 에는 한국어 라벨로 남아 있으므로 언어별로 바꿈"""
    if kind == "text":
        return tr(lang, "텍스트")
    m = _ZIP_RE.match(name or "") if kind == "zip" else None
    if m:
        return tr(lang, "고른 {n}개 (ZIP)" if m.group(2) else "전체 {n}개 (ZIP)", n=int(m.group(1)))
    return name


async def push_owner(tid, kind, name, device):
    if not cfg("push_enabled"):
        return
    now = time.time()
    if now - _push_last.get(tid, 0) < PUSH_GAP:
        return
    t = q("SELECT owner FROM transfers WHERE id=?", (tid,), one=True)
    subs = q("SELECT * FROM push_subs WHERE kakao_id=?", (t["owner"],)) if t else []
    if not subs:
        return
    _push_last[tid] = now
    if len(_push_last) > 5000:
        for k in [k for k, v in _push_last.items() if now - v > PUSH_GAP]:
            _push_last.pop(k, None)
    v, subject = vapid(), "mailto:" + (cfg("contact") or "admin@withpic.app") if "@" in (cfg("contact") or "@") else BASE_URL

    def one(sub):
        lang = sub["lang"] if sub["lang"] in LANGS else "ko"
        dev = tr(lang, device)
        body = tr(lang, "{device}에서 텍스트를 열어 봤어요", device=dev) if kind == "text" else \
            tr(lang, "{device}에서 {what} 다 받았어요", device=dev, what=ev_what(lang, kind, name))
        return sub["endpoint"], webpush.send(dict(sub), {"title": "SendPic", "body": body, "tag": tid, "url": "/?tab=mine"}, v, subject)

    for ep, code in await asyncio.gather(*[asyncio.to_thread(one, s_) for s_ in subs]):
        if code in (404, 410):
            q("DELETE FROM push_subs WHERE endpoint=?", (ep,))
        elif 200 <= code < 300:
            q("UPDATE push_subs SET last_ok=? WHERE endpoint=?", (int(now), ep))
        bump("push_ok" if 200 <= code < 300 else "push_fail")


@app.post("/api/push/subscribe")
async def push_subscribe(req: Request):
    u = require_user(req)
    if not cfg("push_enabled"):
        raise HTTPException(404, "알림을 쓸 수 없어요.")
    b = await body_of(req)
    ep, keys = str(b.get("endpoint", "")), b.get("keys") or {}
    p256dh, auth = str(keys.get("p256dh", "")), str(keys.get("auth", ""))
    try:
        ok = webpush.endpoint_ok(ep) and len(ep) < 1024 and len(webpush.unb64u(p256dh)) == 65 and len(webpush.unb64u(auth)) == 16
    except Exception:
        ok = False
    if not ok:
        raise HTTPException(400, "알림 구독 정보가 올바르지 않아요.")
    q("INSERT INTO push_subs(endpoint,kakao_id,p256dh,auth,lang,created) VALUES(?,?,?,?,?,?) "
      "ON CONFLICT(endpoint) DO UPDATE SET kakao_id=excluded.kakao_id,p256dh=excluded.p256dh,auth=excluded.auth,lang=excluded.lang",
      (ep, u["kakao_id"], p256dh, auth, req_lang(req), int(time.time())))
    # 한 사람당 기기 10대까지 (오래된 것부터 정리)
    q("DELETE FROM push_subs WHERE kakao_id=? AND endpoint NOT IN "
      "(SELECT endpoint FROM push_subs WHERE kakao_id=? ORDER BY created DESC LIMIT 10)", (u["kakao_id"], u["kakao_id"]))
    return {"ok": True}


@app.post("/api/push/unsubscribe")
async def push_unsubscribe(req: Request):
    u = require_user(req)
    b = await body_of(req)
    q("DELETE FROM push_subs WHERE endpoint=? AND kakao_id=?", (str(b.get("endpoint", "")), u["kakao_id"]))
    return {"ok": True}


async def log_event(tid, fid, kind, name, req_meta, state):
    device, who = req_meta
    now = int(time.time())
    if state == "done":
        bump("downloads")
    q("INSERT INTO events(tid,fid,kind,name,device,who,state,at) VALUES(?,?,?,?,?,?,?,?)",
      (tid, fid, kind, name, device, who, state, now))
    await notify(tid, {"type": "dl", "tid": tid, "kind": kind, "name": name, "device": device, "state": state, "at": now})
    if state == "done":
        o = q("SELECT owner FROM transfers WHERE id=?", (tid,), one=True)
        if o:
            bump_user(o["owner"], got=1)
        try:
            await push_owner(tid, kind, name, device)
        except Exception as e:   # 알림 실패가 받기를 막지 않게
            print("push error:", e)


async def log_done(req, tid, fid, kind, name, meta):
    """응답을 다 보낸 뒤 실행. 받는 쪽이 중간에 끊었으면 기록하지 않음"""
    ev = req.scope.get("sp_gone")
    if not (ev and ev.is_set()):
        await log_event(tid, fid, kind, name, meta, "done")


def to_end(req, size) -> bool:
    """이 요청이 파일의 끝까지 받는지 (Range 가 없거나, 끝이 열려 있거나, 마지막 바이트를 포함)"""
    m = re.match(r"bytes=(\d*)-(\d*)$", (req.headers.get("range") or "").strip())
    return not m or not m.group(1) or not m.group(2) or int(m.group(2)) >= size - 1


def meta_of(req: Request):
    return device_of(req.headers.get("user-agent", "")), who_of(req)


@app.get("/api/transfers/{tid}/events")
def events(tid: str, req: Request):
    owned(tid, require_user(req))
    rows = q("SELECT kind,name,device,state,at FROM events WHERE tid=? ORDER BY id DESC LIMIT 200", (tid,))
    return nocache(JSONResponse({"events": [dict(r) for r in rows]}))


@app.get("/api/picks")
def picks_info(req: Request):
    """충전 화면: 잔액·가격·상품·결제 주소 여부"""
    u = require_user(req)
    log = q("SELECT at, delta, balance, reason FROM pick_log WHERE kakao_id=? ORDER BY id DESC LIMIT 20", (u["kakao_id"],))
    return nocache(JSONResponse({"picks": u["picks"], "cost": cfg("extend_cost"), "days": round(PREMIUM_SEC / 86400),
                                 "packages": pick_packages(), "pay": bool(cfg("pay_url")), "contact": cfg("contact"),
                                 "log": [dict(r) for r in log]}))


@app.get("/picks/buy")
def picks_buy(req: Request, picks: int = 0):
    """충전하기 → 관리자가 정한 결제 페이지로 (회원번호·상품을 붙여서). 결제 확인 후 관리자가 픽 지급"""
    u = require_user(req)
    url = cfg("pay_url")
    pk = [x for x in pick_packages() if x["picks"] == picks]
    if not url or not pk:
        raise HTTPException(404, "충전이 아직 준비되지 않았어요.")
    bump("pick_buy_click")
    sep = "&" if "?" in url else "?"
    return RedirectResponse(url + sep + urllib.parse.urlencode({"uid": u["kakao_id"], "picks": pk[0]["picks"], "won": pk[0]["won"]}),
                            status_code=302)


@app.post("/api/transfers/{tid}/extend")
def extend(tid: str, req: Request):
    """픽을 써서 보관을 지금부터 픽 보관 기간(기본 7일)으로 늘림. 무료 보관은 하루"""
    u = require_user(req)
    t = owned(tid, u)
    if is_big(t["total"]):
        raise HTTPException(400, f"{BIG_BYTES / 1024**3:g}GB 이상 전송은 {BIG_TTL // 3600}시간 안에 삭제되고, 보관 연장을 할 수 없어요.")
    now, cost = int(time.time()), int(cfg("extend_cost"))
    if t["expires"] >= now + PREMIUM_SEC - 3600:
        raise HTTPException(400, "이미 최대 기간으로 보관 중이에요.")
    if not add_picks(u["kakao_id"], -cost, f"보관 {round(PREMIUM_SEC / 86400)}일 연장", tid):
        bal = q("SELECT picks FROM users WHERE kakao_id=?", (u["kakao_id"],), one=True)["picks"]
        raise HTTPException(402, f"픽이 모자라요. {cost}픽이 필요하고 지금 {bal}픽 있어요.")
    new = now + PREMIUM_SEC
    q("UPDATE transfers SET expires=?, premium=1 WHERE id=?", (new, tid))
    bump("pick_spent", cost); bump("extends")
    bal = q("SELECT picks FROM users WHERE kakao_id=?", (u["kakao_id"],), one=True)["picks"]
    return {"expires": new, "picks": bal, "cost": cost}


@app.post("/api/r/{tid}/text")
async def open_text(tid: str, req: Request):
    t = live_transfer(tid)
    gate(t, req)
    if t["kind"] != "text":
        raise HTTPException(404)
    f = q("SELECT * FROM files WHERE tid=?", (tid,), one=True)
    if is_owner(t, req.cookies):
        return nocache(JSONResponse({"text": t["text"]}))
    if not take_download(t, f["id"]):
        raise HTTPException(410, "열람 가능 횟수를 모두 사용했습니다.")
    await log_event(tid, f["id"], "text", "텍스트", meta_of(req), "done")
    return nocache(JSONResponse({"text": t["text"]}))


# 미리보기(Quick Look): 브라우저가 바로 보여줄 수 있는 형식만, 스크립트 실행 불가(CSP sandbox + nosniff)
PREVIEW = {
    "image": {"jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png", "gif": "image/gif",
              "webp": "image/webp", "heic": "image/heic", "avif": "image/avif", "bmp": "image/bmp"},
    "video": {"mp4": "video/mp4", "m4v": "video/mp4", "mov": "video/quicktime", "webm": "video/webm"},
    "audio": {"mp3": "audio/mpeg", "m4a": "audio/mp4", "aac": "audio/aac", "wav": "audio/wav",
              "ogg": "audio/ogg", "flac": "audio/flac"},
    "pdf": {"pdf": "application/pdf"},
    "text": {e: "text/plain; charset=utf-8" for e in ("txt", "md", "csv", "log", "json", "xml", "yaml", "yml",
                                                      "ini", "conf", "py", "js", "ts", "java", "c", "cpp",
                                                      "h", "go", "rs", "sh", "sql", "css", "html", "htm")},
}


def preview_type(name):
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    for kind, m in PREVIEW.items():
        if ext in m:
            return kind
    return None


@app.get("/p/{tid}/{fid}")
def preview(tid: str, fid: int, req: Request):
    t = live_transfer(tid)
    gate(t, req)
    if t["max_dl"] and not is_owner(t, req.cookies):
        raise HTTPException(403, "받기 횟수가 정해진 파일은 미리 볼 수 없어요.")   # 미리보기로 횟수 제한 우회 방지
    f = q("SELECT * FROM files WHERE id=? AND tid=?", (fid, tid), one=True)
    kind = f and preview_type(f["name"])
    if not kind:
        raise HTTPException(404)
    if f["contig"] < f["size"]:
        raise HTTPException(409, "아직 올라오는 중이에요.")
    ext = f["name"].rsplit(".", 1)[-1].lower()
    rem = remote_of(t, f)
    if rem:
        if req.query_params.get("proxy"):   # 텍스트 미리보기처럼 JS 로 읽을 때: 앞부분만 서버가 대신 읽어 줌 (CORS 없이)
            data = storage.read_head(rem[0], rem[1], 262144)
            return Response(data, media_type=PREVIEW[kind][ext], headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})
        return nocache(RedirectResponse(storage.presign(rem[0], rem[1], f["name"], inline=True, ctype=PREVIEW[kind][ext]), status_code=302))
    resp = FileResponse(fpath(fid), media_type=PREVIEW[kind][ext], content_disposition_type="inline",
                        filename=f["name"])
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "private, max-age=300"
    if kind != "pdf":   # 브라우저 내장 PDF 뷰어는 sandbox에서 막히므로 PDF만 제외
        resp.headers["Content-Security-Policy"] = "sandbox; default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'"
    return resp


THUMB_EXT = {"jpg", "jpeg", "png", "gif", "webp", "bmp"}
HEIF_OK = False
try:   # 아이폰 사진(HEIC)도 썸네일로 — pillow-heif 가 있으면 (JPG 로 바꿔 받기도)
    import pillow_heif
    pillow_heif.register_heif_opener()
    THUMB_EXT |= {"heic", "heif"}
    HEIF_OK = True
except Exception:  # noqa
    pass
VIDEO_EXT = {"mp4", "m4v", "mov", "webm"}
FFMPEG = shutil.which("ffmpeg")              # 있으면 동영상 첫 장면을 썸네일로


def media_kind(name):
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return "image" if ext in THUMB_EXT or ext in ("avif",) else "video" if ext in VIDEO_EXT else None


def _make_thumb(src, dst, size=240, video=False):
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = 80_000_000          # 압축 폭탄 방지
    if video:
        import subprocess
        frame = dst.with_suffix(".frame.jpg")
        for at in ("1", "0"):                     # 1초 장면, 너무 짧으면 첫 장면
            r = subprocess.run([FFMPEG, "-nostdin", "-v", "error", "-y", "-ss", at, "-i", str(src), "-frames:v", "1",
                                "-vf", f"scale='min({size},iw)':-2", "-q:v", "4", str(frame)], timeout=20, capture_output=True)
            if r.returncode == 0 and frame.exists() and frame.stat().st_size:
                break
        else:
            raise ValueError("no frame")
        src = frame
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im)         # 휴대폰 사진 회전 정보 반영
        im.thumbnail((size, size))
        if im.mode not in ("RGB", "L"):
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.convert("RGBA").split()[-1])
            im = bg
        tmp = dst.with_suffix(".tmp")
        im.convert("RGB").save(tmp, "JPEG", quality=78 if size <= 480 else 84, optimize=False)   # 메타데이터(GPS 등)는 다시 저장하며 빠짐
        os.replace(tmp, dst)
    if video:
        src.unlink(missing_ok=True)


_thumb_sem = asyncio.Semaphore(2)


def _thumbable(f):
    kind = media_kind(f["name"])
    return (kind == "image" and f["name"].rsplit(".", 1)[-1].lower() in THUMB_EXT and f["size"] <= 60 * 1024 * 1024) \
        or (kind == "video" and bool(FFMPEG))


@app.get("/t/{tid}/{fid}")
async def thumbnail(tid: str, fid: int, req: Request, s: int = 240):
    """사진 썸네일: 240(목록)·480(갤러리 칸)·1600(크게 보기) — 원본 대신 줄인 사진으로 데이터 절약. 동영상은 첫 장면"""
    size = min(THUMB_SIZES, key=lambda z: abs(z - s))
    t = live_transfer(tid)
    me_ = user_from_cookies(req.cookies)
    mine = bool(me_) and me_["kakao_id"] == t["owner"]      # 보낸 사람은 자기 사진을 늘 볼 수 있음 (내 전송 목록)
    if not mine and (not unlocked(t, req.cookies) or t["max_dl"] or not device_ok(t, req)):
        raise HTTPException(403)
    if CLAMD and t["scan"] == "infected":
        raise HTTPException(403)
    f = q("SELECT * FROM files WHERE id=? AND tid=?", (fid, tid), one=True)
    kind = f and media_kind(f["name"])
    if not kind or (kind == "image" and f["size"] > 60 * 1024 * 1024) or (kind == "video" and not FFMPEG):
        raise HTTPException(404)
    if f["contig"] < f["size"]:
        raise HTTPException(409)
    dst = thumb_path(fid, size)
    if not dst.exists():
        async with _thumb_sem:      # 큰 사진 수십 장을 한꺼번에 열어도 서버가 버티게 동시 2개
            if not dst.exists():
                try:
                    src, tmp = fpath(fid), None
                    rem = remote_of(t, f)
                    if rem:
                        tmp = FILES_DIR / f".{fid}.thumbsrc"
                        await asyncio.to_thread(storage.download_file, rem[0], rem[1], tmp)
                        src = tmp
                    try:
                        await asyncio.to_thread(_make_thumb, src, dst, size, kind == "video")
                    finally:
                        if tmp:
                            tmp.unlink(missing_ok=True)
                except Exception:
                    raise HTTPException(404)
    return FileResponse(dst, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400",
                                                               "X-Content-Type-Options": "nosniff"})


@app.get("/api/qr.svg")
def qr(d: str):
    if not d.startswith(BASE_URL + "/") or len(d) > 200:
        raise HTTPException(400)
    buf = io.BytesIO()
    segno.make(d, error="m").save(buf, kind="svg", scale=8, border=2, dark="#0f172a", xmldecl=False)
    svg = buf.getvalue()
    return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "public, max-age=3600"})


def first_request(req: Request) -> bool:
    """이어받기(Range) 요청은 다운로드 횟수에 중복 집계하지 않음"""
    r = req.headers.get("range", "")
    return req.method == "GET" and (not r or r.replace(" ", "").startswith("bytes=0-"))


def take_download(t, fid) -> bool:
    """받기 1회 차감. 제한에 걸리면 False (확인과 차감을 한 문장으로 — 동시에 눌러도 한도를 넘지 않음)"""
    with _lock:
        return _db.execute("UPDATE files SET downloads=downloads+1 WHERE id=? AND (?=0 OR downloads<?)",
                           (fid, t["max_dl"] or 0, t["max_dl"] or 0)).rowcount > 0


def may_resume(t, fid, req) -> bool:
    """이어받기(중간부터 Range)를 횟수에 안 세도 되는지: 이 파일을 이미 받기 시작한 사람만.
    자격 = 처음 받을 때 준 서명 쿠키, 또는 같은 접속지의 받기 기록 (쿠키를 안 쓰는 다운로드 관리자)"""
    if read_cookie(req.cookies.get("sp_dl", "")) == f"dl:{fid}":
        return True
    return bool(q("SELECT 1 FROM events WHERE tid=? AND fid=? AND kind='file' AND who=? LIMIT 1", (t["id"], fid, who_of(req)), one=True))


async def _follow(fid, start=0, piece=1 << 20):
    """파일을 앞에서부터 읽되, 아직 안 올라온 부분은 올라올 때까지 기다리며 흘려보낸다.
    저장소로 옮긴 파일(서버 사본 없음)은 저장소에서 읽어 흘려보냄 (ZIP·프록시 받기)"""
    rem = remote_of_fid(fid)
    if rem:
        it = storage.iter_object(rem[0], rem[1], piece)
        while True:
            data = await asyncio.to_thread(next, it, None)
            if data is None:
                return
            yield data
    pos, idle_since, fh = start, time.time(), None
    try:
        while True:
            f = q("SELECT size, contig FROM files WHERE id=?", (fid,), one=True)
            if not f:
                raise CutOff("deleted")              # 전송 삭제됨 → 연결을 끊어 '받기 실패'로 보이게 (잘린 파일을 정상처럼 끝내지 않음)
            if pos >= f["size"]:
                return
            if f["contig"] > pos:
                n = min(piece, f["contig"] - pos)
                if fh is None:
                    try:
                        fh = open(fpath(fid), "rb")  # 한 번 열어 두면 저장소로 옮기며 서버 사본을 지워도 끝까지 읽힘
                    except FileNotFoundError:
                        rem = remote_of_fid(fid)     # 받기 직전에 저장소로 옮겨짐
                        if not rem:
                            raise CutOff("missing")
                        while pos < f["size"]:
                            data = await asyncio.to_thread(storage.read_range, rem[0], rem[1], pos, min(pos + piece, f["size"]))
                            if not data:
                                raise CutOff("short")
                            pos += len(data)
                            yield data
                        return
                data = await asyncio.to_thread(os.pread, fh.fileno(), n, pos)
                if not data:
                    raise CutOff("short")
                pos += len(data)
                idle_since = time.time()
                yield data
                continue
            if time.time() - idle_since > FOLLOW_IDLE_SEC:
                raise CutOff("idle")
            await asyncio.sleep(0.25)
    finally:
        if fh:
            fh.close()


class CutOff(Exception):
    """흘려보내던 파일이 끝까지 오지 않음"""


def _dl_headers(name, size):
    from urllib.parse import quote
    return {"Content-Disposition": f"attachment; filename*=utf-8''{quote(name)}",
            "Content-Length": str(size), "Cache-Control": "no-store", "X-Accel-Buffering": "no"}


@app.get("/d/{tid}/all.zip")
async def dl_zip(tid: str, req: Request, ids: str = ""):
    """전체 또는 고른 파일만 ZIP으로 (ids=1,2,3)"""
    t = live_transfer(tid)
    if t["kind"] != "files":
        raise HTTPException(404)
    gate(t, req)
    rows = q("SELECT * FROM files WHERE tid=? ORDER BY id", (tid,))
    if ids:
        want = {int(x) for x in ids.split(",") if x.strip().isdigit()}
        rows = [f for f in rows if f["id"] in want]
        if not rows:
            raise HTTPException(404, "고른 파일이 없습니다.")
    mine = is_owner(t, req.cookies)
    if not mine:   # 고른 파일만 횟수 차감. ZIP 은 Range 를 지원하지 않아 요청마다 셈. 다 쓴 파일은 빼서 제한 우회 방지
        rows = [f for f in rows if take_download(t, f["id"])]
        if not rows:
            raise HTTPException(410, "다운로드 가능 횟수를 모두 사용했습니다.")
    seen, items = set(), []
    for f in rows:
        base = f["path"] or f["name"]        # 폴더 보내기면 폴더 구조 그대로
        name, i = base, 1
        stem, dot, ext = base.rpartition(".")
        while name in seen:
            name = f"{stem} ({i}).{ext}" if dot and "/" not in ext else f"{base} ({i})"
            i += 1
        seen.add(name)
        items.append((name, f["id"]))
    bg = None
    if not mine:
        label = f"ZIP {len(rows)}개" + ("" if len(rows) == len(q("SELECT id FROM files WHERE tid=?", (tid,))) else " (골라 받기)")
        m = meta_of(req)
        await log_event(tid, None, "zip", label, m, "start")
        bg = BackgroundTask(log_done, req, tid, None, "zip", label, m)   # 스트림을 끝까지 보낸 뒤 실행
    return StreamingResponse(_zip_iter(items), background=bg, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="sendpic-{time.strftime("%Y%m%d")}.zip"',
        "Cache-Control": "no-store", "X-Accel-Buffering": "no"})


class _Sink:
    def __init__(self):
        self.buf = []

    def write(self, b):
        self.buf.append(bytes(b))
        return len(b)

    def flush(self):
        pass

    def take(self):
        out = b"".join(self.buf)
        self.buf = []
        return out


async def _zip_iter(items):
    """ZIP(무압축)을 흘려보낸다. 아직 올라오는 중인 파일도 올라오는 대로 이어서 담는다."""
    sink = _Sink()
    z = zipfile.ZipFile(sink, "w", zipfile.ZIP_STORED, allowZip64=True)
    for name, fid in items:
        zi = zipfile.ZipInfo(name, date_time=time.localtime()[:6])
        zi.flag_bits |= 0x800  # UTF-8 파일명
        with z.open(zi, "w", force_zip64=True) as dst:
            async for data in _follow(fid):
                dst.write(data)
                yield sink.take()
        yield sink.take()
    z.close()
    yield sink.take()


@app.get("/d/{tid}/{fid}")
async def dl_file(tid: str, fid: int, req: Request):
    t = live_transfer(tid)
    if t["kind"] != "files":
        raise HTTPException(404)
    gate(t, req)
    f = q("SELECT * FROM files WHERE id=? AND tid=?", (fid, tid), one=True)
    if not f:
        raise HTTPException(404)
    rem = remote_of(t, f)
    # Range 를 실제로 지키는 응답(서버 파일·저장소 주소)만 '이어받기'로 봄. 전체를 흘려보내는 응답은 늘 1회로 셈
    ranged = (bool(rem) and not req.query_params.get("proxy")) or (not rem and f["contig"] >= f["size"])
    first = not is_owner(t, req.cookies) and (first_request(req) or not ranged    # 본인은 횟수·기록·알림에 안 셈
                                              or (bool(t["max_dl"]) and not may_resume(t, fid, req)))
    if first and not take_download(t, fid):
        raise HTTPException(410, "다운로드 가능 횟수를 모두 사용했습니다.")
    bg = None

    def grant(resp):   # 횟수 제한이 있는 파일: 끊겨도 이어받을 수 있게 이 파일 주소에만 가는 표식
        if first and t["max_dl"]:
            resp.set_cookie("sp_dl", make_cookie(f"dl:{fid}", 86400), max_age=86400, httponly=True, samesite="lax",
                            secure=BASE_URL.startswith("https"), path=f"/d/{tid}/{fid}")
        return resp
    if first:
        m = meta_of(req)
        await log_event(tid, fid, "file", f["name"], m, "start")
        if not ranged or to_end(req, f["size"]):
            bg = BackgroundTask(log_done, req, tid, fid, "file", f["name"], m)   # 끝까지 보낸 뒤에만 '다 받음'
    elif ranged and not is_owner(t, req.cookies) and to_end(req, f["size"]):      # 끊겼다 이어받아 끝까지 간 경우
        m = meta_of(req)
        if q("SELECT 1 FROM events WHERE tid=? AND fid=? AND who=? AND state='start'", (tid, fid, m[1]), one=True) and \
                not q("SELECT 1 FROM events WHERE tid=? AND fid=? AND who=? AND state='done'", (tid, fid, m[1]), one=True):
            bg = BackgroundTask(log_done, req, tid, fid, "file", f["name"], m)
    if rem:
        if req.query_params.get("proxy"):
            return StreamingResponse(_follow(fid), media_type="application/octet-stream", background=bg,
                                     headers=_dl_headers(f["name"], f["size"]))
        url = await asyncio.to_thread(storage.presign, rem[0], rem[1], f["name"])
        return nocache(grant(RedirectResponse(url, status_code=302, background=bg)))
    if f["contig"] >= f["size"]:   # 다 올라온 파일: Range(이어받기·다운로드 관리자 분할 받기) 지원
        return nocache(grant(FileResponse(fpath(fid), filename=f["name"], media_type="application/octet-stream", background=bg)))
    # 아직 올라오는 중: 크기를 미리 알려주고 올라오는 대로 흘려보냄 (업로드 끝날 때까지 기다리지 않음)
    return StreamingResponse(_follow(fid), media_type="application/octet-stream", background=bg,
                             headers=_dl_headers(f["name"], f["size"]))


# ---------------------------------------------------------------- Prometheus 지표
@app.get("/metrics")
async def metrics(req: Request):
    """로컬(같은 VM의 Prometheus/node 등)에서만, 또는 Bearer 토큰으로 접근"""
    local = (req.client and req.client.host in ("127.0.0.1", "::1")) and not req.headers.get("cf-connecting-ip")
    if not local and not (METRICS_TOKEN and hmac.compare_digest(req.headers.get("authorization", ""), "Bearer " + METRICS_TOKEN)):
        raise HTTPException(404)
    now = int(time.time())
    du = shutil.disk_usage(FILES_DIR)
    tr = q("SELECT COUNT(*) n, COALESCE(SUM(total),0) b, SUM(CASE WHEN status='uploading' THEN 1 ELSE 0 END) up FROM transfers WHERE expires>?", (now,), one=True)
    ev = {r["kind"] + "_" + r["state"]: r["c"] for r in q("SELECT kind, state, COUNT(*) c FROM events GROUP BY kind, state")}
    lines = [
        "# HELP sendpic_transfers 보관 중인 전송 수", "# TYPE sendpic_transfers gauge", f"sendpic_transfers {tr['n']}",
        "# TYPE sendpic_transfers_uploading gauge", f"sendpic_transfers_uploading {tr['up'] or 0}",
        "# TYPE sendpic_transfer_bytes gauge", f"sendpic_transfer_bytes {tr['b']}",
        "# TYPE sendpic_users gauge", f"sendpic_users {q('SELECT COUNT(*) c FROM users', one=True)['c']}",
        "# TYPE sendpic_online_devices gauge", f"sendpic_online_devices {sum(len(r) for r in _rooms.values())}",
        "# TYPE sendpic_disk_free_bytes gauge", f"sendpic_disk_free_bytes {du.free}",
        "# TYPE sendpic_disk_total_bytes gauge", f"sendpic_disk_total_bytes {du.total}",
        "# TYPE sendpic_downloads_total counter",
    ] + [f'sendpic_downloads_total{{kind="{k.rsplit("_", 1)[0]}",state="{k.rsplit("_", 1)[1]}"}} {v}' for k, v in sorted(ev.items())]
    return Response("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")


# ---------------------------------------------------------------- 광고 (직접 광고 우선, 없으면 애드센스)
ADS_DIR = DATA_DIR / "ads"
ADS_DIR.mkdir(parents=True, exist_ok=True)
SLOTS = ("home", "recv", "send")
_ad_ips: dict = {}


def _ad_candidates(slot):
    now = int(time.time())
    return q("""SELECT * FROM ads WHERE active=1 AND img IS NOT NULL AND (placement=? OR placement='all')
                AND (starts IS NULL OR starts<=?) AND (ends IS NULL OR ends>=?)""", (slot, now, now))


@app.get("/api/ads")
def serve_ad(req: Request, slot: str, tid: str = ""):
    """광고 자리마다 1개: 기간·노출 비중(weight)으로 고름. 광고 없는 사용자·전송에는 표시 안 함"""
    none = nocache(JSONResponse({"type": "none"}))
    if slot not in SLOTS or not cfg("ads_enabled"):
        return none
    u = user_from_cookies(req.cookies)
    if u and u["ad_free"]:
        return none
    if tid and TID_RE.match(tid):
        own = q("SELECT u.ad_free FROM transfers t JOIN users u ON u.kakao_id=t.owner WHERE t.id=?", (tid,), one=True)
        if own and own["ad_free"]:
            return none
    ads = _ad_candidates(slot)
    if ads:
        total = sum(max(1, a["weight"]) for a in ads)
        pick, acc = secrets.randbelow(total), 0
        for a in ads:
            acc += max(1, a["weight"])
            if pick < acc:
                tok = make_cookie(f"{a['id']}:{slot}:{secrets.token_hex(6)}", 3600)   # 노출 1건 = 서명 토큰 1개 (1시간)
                return nocache(JSONResponse({"type": "direct", "id": a["id"], "title": a["title"], "tok": tok,
                                             "img": f"/ad-img/{a['id']}?v={a['img']}",
                                             "href": f"/ad/{a['id']}/click?t={urllib.parse.quote(tok)}"}))
    client, unit = cfg("adsense_client"), cfg(f"adsense_slot_{slot}")
    if client and unit:
        return nocache(JSONResponse({"type": "adsense", "client": client, "slot": unit}))
    return none


_ad_tokens: dict = {}   # "imp:<토큰>" / "clk:<토큰>" → 만료 시각 (같은 토큰 중복 집계 방지)


def _ad_token(tok, aid=None):
    v = read_cookie(tok or "")
    if not v or v.count(":") != 2:
        return None
    a, slot, _n = v.split(":")
    if slot not in SLOTS or (aid is not None and str(aid) != a):
        return None
    return int(a), slot


@app.post("/api/ads/seen")
async def ad_seen(req: Request):
    """광고가 화면에 절반 이상 1초 넘게 보였을 때만 노출로 집계 (IAB 기준과 같은 방식)"""
    tok = str((await body_of(req)).get("tok") or "")
    t = _ad_token(tok)
    if not t or ("imp:" + tok) in _ad_tokens:
        return {"ok": False}
    _ad_tokens["imp:" + tok] = int(time.time()) + 3600
    aid, slot = t
    q("UPDATE ads SET impressions=impressions+1 WHERE id=?", (aid,))
    bump("ad_imp"); bump(f"ad_imp:{aid}"); bump(f"ad_imp@{slot}")
    return {"ok": True}


@app.get("/ad/{aid}/click")
def ad_click(aid: int, req: Request, t: str = ""):
    """누르면 바로 광고주 주소로 이동. 집계는 노출 때 받은 토큰 1개당 1번, 같은 IP는 1분에 1번"""
    a = q("SELECT * FROM ads WHERE id=?", (aid,), one=True)
    if not a or not re.match(r"^https?://", a["link"] or ""):
        raise HTTPException(404)
    tk = _ad_token(t, aid)
    key, now = (aid, who_of(req)), time.time()
    if tk and ("clk:" + t) not in _ad_tokens and now - _ad_ips.get(key, 0) > 60:
        _ad_tokens["clk:" + t] = int(now) + 3600
        _ad_ips[key] = now
        q("UPDATE ads SET clicks=clicks+1 WHERE id=?", (aid,))
        bump("ad_clk"); bump(f"ad_clk:{aid}"); bump(f"ad_clk@{tk[1]}")
    if len(_ad_ips) > 50000:
        _ad_ips.clear()
    resp = RedirectResponse(a["link"], status_code=302)
    resp.headers["Referrer-Policy"] = "origin"          # 광고주는 s.withpic.app 에서 왔다는 것만 앎
    return resp


@app.get("/ad-img/{aid}")
def ad_img(aid: int):
    a = q("SELECT img FROM ads WHERE id=?", (aid,), one=True)
    if not a or not a["img"]:
        raise HTTPException(404)
    pth = ADS_DIR / a["img"]
    if not pth.exists():
        raise HTTPException(404)
    return FileResponse(pth, headers={"Cache-Control": "public, max-age=86400", "X-Content-Type-Options": "nosniff"})


@app.get("/ads.txt")
def ads_txt():
    client = cfg("adsense_client")
    if not client.startswith("ca-pub-"):
        raise HTTPException(404)
    return Response(f"google.com, {client[3:]}, DIRECT, f08c47fec0942fa0\n", media_type="text/plain")


@app.get("/privacy")
def privacy(req: Request):
    lang = req_lang(req)
    html = tr_html(lang, (STATIC_DIR / "privacy.html").read_text(encoding="utf-8"))
    html = (html.replace("__CONTACT__", _esc(cfg("contact") or tr(lang, "관리자에게 문의")))
                .replace("__PREMIUM_DAYS__", str(round(PREMIUM_SEC / 86400)))
                .replace("__BACKUP_DAYS__", str(int(cfg("backup_keep")))).replace("__V__", _ver()))
    resp = nocache(HTMLResponse(with_nonce(html, req)))
    resp.headers["Content-Language"] = lang
    return resp


# ---------------------------------------------------------------- 공지 · 신고
@app.get("/api/notice")
def notice():
    t = cfg("notice_text")
    return nocache(JSONResponse({"text": t, "level": cfg("notice_level"), "link": cfg("notice_link")} if t else {"text": ""}))


REPORT_REASONS = {"illegal": "불법 촬영물·불법 정보", "copyright": "저작권 침해", "malware": "악성 파일·사기",
                  "privacy": "개인정보 노출", "adult": "음란물", "other": "기타"}
_report_ips: dict = {}


@app.post("/api/r/{tid}/report")
async def report(tid: str, req: Request):
    bot_gate(req, "report")
    t = live_transfer(tid)
    body = await body_of(req)
    reason = body.get("reason")
    if reason not in REPORT_REASONS:
        raise HTTPException(400, "신고 사유를 고르세요.")
    who, now = who_of(req), time.time()
    hits = [x for x in _report_ips.get(who, []) if now - x < 3600]
    if len(hits) >= 5:
        raise HTTPException(429, "신고가 너무 많아요. 잠시 뒤에 다시 해 주세요.")
    _report_ips[who] = hits + [now]
    if q("SELECT id FROM reports WHERE tid=? AND who=? AND status='open'", (tid, who), one=True):
        return {"ok": True, "dup": True}
    names = [f["name"] for f in q("SELECT name FROM files WHERE tid=? ORDER BY id LIMIT 5", (tid,))]
    summary = (t["text"] or "")[:120] if t["kind"] == "text" else ", ".join(names)
    q("INSERT INTO reports(tid,reason,detail,who,at,owner,summary) VALUES(?,?,?,?,?,?,?)",
      (tid, reason, str(body.get("detail") or "")[:500], who, int(now), t["owner"], summary))
    bump("reports")
    return {"ok": True}


# ---------------------------------------------------------------- 관리자 인증 (카카오 관리자 계정 또는 관리자 비밀번호)
def _admin_pw_row():
    r = q("SELECT value FROM settings WHERE key='_admin_pw'", one=True)
    return json.loads(r["value"]) if r else None


def admin_pw_enabled():
    return bool(_admin_pw_row() or ADMIN_PASSWORD)


def admin_pw_ok(pw: str) -> bool:
    """DB 에 저장한 비밀번호(scrypt 해시)가 있으면 그걸, 없으면 환경변수 비밀번호를 씀"""
    row = _admin_pw_row()
    if row:
        h, _ = hash_pw(pw, row["salt"])
        return hmac.compare_digest(h, row["hash"])
    return bool(ADMIN_PASSWORD) and hmac.compare_digest(pw.encode(), ADMIN_PASSWORD.encode())


def _admin_pw_version():
    row = _admin_pw_row()
    return row["salt"][:8] if row else "env"


def admin_actor(req: Request):
    u = user_from_cookies(req.cookies)
    if u and is_admin(u) and not u["blocked"]:
        return f"kakao:{u['nickname']}"
    if admin_pw_enabled() and read_cookie(req.cookies.get("sp_admin", "")) == "admin:" + _admin_pw_version():
        return "password"   # 비밀번호를 바꾸면 예전 로그인은 모두 끊김
    return None


def require_admin(req: Request):
    who = admin_actor(req)
    if not who:
        if not user_from_cookies(req.cookies) and not req.cookies.get("sp_admin"):
            raise HTTPException(401, "관리자 로그인이 필요해요.")
        raise HTTPException(403, "관리자만 볼 수 있어요.")
    return who


def pw_strength(pw: str) -> dict:
    """비밀번호 세기만 기록 (비밀번호 자체는 저장하지 않음): 길이와 글자 종류(소문자·대문자·숫자·기호) 수"""
    kinds = sum(1 for f in (str.islower, str.isupper, str.isdigit) if any(f(c) for c in pw)) + (1 if any(not c.isalnum() for c in pw) else 0)
    return {"len": len(pw), "kinds": kinds, "strong": len(pw) >= 12 and kinds >= 3}


def _note_pw_strength(pw):
    with _lock:
        _db.execute("INSERT INTO settings(key,value) VALUES('_admin_pw_strength',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (json.dumps(pw_strength(pw)),))
        _db.commit()


def _backup_health():
    last = max((int(f.stat().st_mtime) for f in BACKUP_DIR.glob("sendpic-*.db")), default=0) if BACKUP_DIR.exists() else 0
    off = _read_setting_json("_offsite") or {}
    if int(cfg("backup_keep")) <= 0:
        return "warn", "DB 백업", "자동 백업이 꺼져 있어요 (설정 > 운영)"
    if last and time.time() - last > 2 * 86400:
        return "bad", "DB 백업", "마지막 백업이 이틀 넘게 지났어요"
    if not active_store(ADMIN_STORE):
        return "warn", "DB 백업", "이 서버 안에만 있어요 — 연동에서 R2 를 연결하면 암호화해 밖에도 보관해요"
    if not off.get("ok"):
        return ("bad", "DB 백업", "외부 저장소로 보내지 못했어요: " + off["error"]) if off.get("error") else ("info", "DB 백업", "외부 저장소로 곧 처음 보내요")
    return "ok", "DB 백업", "매일 서버와 외부 저장소(암호화)에 보관"


@app.get("/api/admin/security")
def admin_security(req: Request):
    """보안 점검: 배포 설정과 방어 장치가 제대로 켜져 있는지 한 화면에 (진단 보고서 F1~F7 대응)"""
    require_admin(req)
    st = _read_setting_json("_admin_pw_strength") or (pw_strength(ADMIN_PASSWORD) if ADMIN_PASSWORD and not _admin_pw_row() else None)
    upd = "off" if not cfg("auto_update") else ("approve" if cfg("update_approval") else "auto")
    items = [
        ("secret", "ok" if SECRET_FROM == "env" else "warn", "서명 키",
         "SENDPIC_SECRET 고정값 사용" if SECRET_FROM == "env" else "환경변수가 없어 데이터 폴더 .secret 파일을 씀 — /etc/sendpic.env 에 SENDPIC_SECRET 을 넣는 것을 권장"),
        ("dev", "warn" if DEV_REQUESTED else "ok", "개발용 로그인",
         "꺼짐" if not DEV_REQUESTED else ("SENDPIC_DEV=1 이지만 운영 주소라 막혀 있어요 — 설정에서 지우세요" if not DEV_INSECURE else "켜짐 (로컬 테스트 전용)")),
        ("https", "ok" if BASE_URL.startswith("https://") else "warn", "HTTPS", BASE_URL),
        ("admin_pw", "ok" if st and st.get("strong") else ("warn" if st else "info"), "관리자 비밀번호",
         ("강함" if st.get("strong") else f"{st.get('len')}자 · 글자 종류 {st.get('kinds')}가지 — 12자 이상, 3종류 이상 권장") if st else "다음 로그인 때 세기를 확인해요"),
        ("totp", "ok" if totp_on() else "warn", "관리자 2단계 인증",
         "켜짐 — 비밀번호와 인증 앱 코드가 모두 필요" if totp_on() else "꺼짐 — 시스템 화면에서 인증 앱(OTP)을 연결하세요"),
        ("csp", "ok", "스크립트 보호(CSP)", "요청마다 nonce · strict-dynamic · 인라인 핸들러 차단"),
        ("update", "ok" if upd != "auto" or _signers_ok() else "warn", "자동 업데이트",
         {"off": "꺼짐 (수동)", "approve": "새 버전 확인만, 설치는 관리자 승인", "auto": "3분마다 자동 설치"}[upd] +
         (" · 커밋 서명 확인 켜짐" if _signers_ok() else " · 커밋 서명 확인 꺼짐 (/etc/sendpic/allowed_signers 없음)")),
        ("pin", "bad" if _surge["on"] else ("ok" if cfg("pin_surge") > 0 else "warn"), "번호 대입 감시",
         ("지금 급증 중 — IP당 3번으로 제한" if _surge["on"] else f"10분 {cfg('pin_surge')}번 넘으면 경보") if cfg("pin_surge") > 0 else "꺼짐"),
        ("bot", ("ok" if turnstile_ready() else "warn") if cfg("bot_mode") != "off" else "warn", "봇 감지",
         ("꺼짐" if cfg("bot_mode") == "off" else ({"adaptive": "의심스러울 때만 사람 확인", "always": "민감한 요청마다 사람 확인"}[cfg("bot_mode")] +
          (" · Cloudflare Turnstile 연결됨" if turnstile_ready() else " · Turnstile 키 없음 — 자동화 도구 표식만 막아요 (연동에서 키 입력)")))),
        ("backup", *_backup_health()),
        ("nearby", "ok" if cfg("nearby_max") > 0 else "info", "주변 기기 자동 묶기",
         f"같은 IP 기기 {cfg('nearby_max')}대 이하일 때만" if cfg("nearby_max") > 0 else "꺼짐"),
    ]
    return nocache(JSONResponse({"items": [dict(id=a, level=b, name=c, detail=d) for a, b, c, d in items]}))


@app.post("/api/admin/login")
async def admin_login(req: Request):
    if not admin_pw_enabled():
        raise HTTPException(400, "관리자 비밀번호가 설정되지 않았어요. SENDPIC_ADMIN_PASSWORD 를 넣거나 카카오 관리자 계정으로 로그인하세요.")
    ip = ip_of(req.headers, req.client)
    check_blocked(ip)
    bot_gate(req, "admin_login")
    _body = await body_of(req)
    pw, _body_otp = str(_body.get("password") or ""), str(_body.get("otp") or "")
    if not admin_pw_ok(pw):
        record_fail(ip)
        raise HTTPException(403, "비밀번호가 맞지 않아요.")
    d = _totp_get()
    if d.get("on"):
        otp = _body_otp
        if not otp:
            raise HTTPException(401, "2단계 인증 코드를 넣으세요.", headers={"X-SP-OTP": "1"})
        how = totp_use(d, otp)
        if not how:
            record_fail(ip)
            raise HTTPException(403, "인증 코드가 맞지 않아요.", headers={"X-SP-OTP": "1"})
        if how == "rec":
            audit("password", "복구 코드로 관리자 로그인", ip, f"남은 복구 코드 {len(d['rec'])}개")
    _note_pw_strength(pw)
    resp = JSONResponse({"ok": True})
    set_cookie(resp, "sp_admin", make_cookie("admin:" + _admin_pw_version(), 12 * 3600), 12 * 3600)
    audit("password", "관리자 로그인", ip_of(req.headers, req.client))
    return resp


@app.post("/api/admin/password")
async def admin_change_password(req: Request):
    """관리자 비밀번호 바꾸기 — 지금 비밀번호 확인 후 새 비밀번호를 해시로 저장 (환경변수보다 우선)"""
    who = require_admin(req)
    body = await body_of(req)
    cur, new = str(body.get("current") or ""), str(body.get("new") or "")
    if admin_pw_enabled() and not admin_pw_ok(cur):
        ip = ip_of(req.headers, req.client)
        record_fail(ip)
        raise HTTPException(403, "지금 비밀번호가 맞지 않아요.")
    if len(new) < 8 or len(new) > 128 or new.strip() != new:
        raise HTTPException(400, "새 비밀번호는 앞뒤 공백 없이 8~128자로 정하세요.")
    h, salt = hash_pw(new)
    _note_pw_strength(new)
    with _lock:
        _db.execute("INSERT INTO settings(key,value) VALUES('_admin_pw',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (json.dumps({"hash": h, "salt": salt}),))
    audit(who, "관리자 비밀번호 변경")
    resp = JSONResponse({"ok": True})
    if who == "password":   # 바꾼 사람은 새 비밀번호로 계속 로그인 상태
        set_cookie(resp, "sp_admin", make_cookie("admin:" + _admin_pw_version(), 12 * 3600), 12 * 3600)
    return resp


@app.post("/api/admin/logout")
def admin_logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("sp_admin", path="/")
    return resp


@app.get("/api/admin/whoami")
def admin_whoami(req: Request):
    who = admin_actor(req)
    return nocache(JSONResponse({"admin": bool(who), "who": who, "password_login": admin_pw_enabled(),
                                 "kakao": bool(KAKAO_KEY) or DEV_INSECURE, "google": google_ready()}))


@app.get("/admin")
def admin_page(req: Request):
    html = (STATIC_DIR / "admin.html").read_text(encoding="utf-8").replace("__V__", _ver())
    return nocache(HTMLResponse(with_nonce(html, req)))


def _dir_size(d):
    return sum(e.stat().st_blocks * 512 for e in os.scandir(d) if e.is_file())   # 희소 파일은 실제 사용량 기준


@app.get("/api/admin/stats")
async def admin_stats(req: Request):
    require_admin(req)
    du = shutil.disk_usage(FILES_DIR)
    now = int(time.time())
    row = q("""SELECT COUNT(*) n, COALESCE(SUM(total),0) bytes,
                      SUM(CASE WHEN status='uploading' THEN 1 ELSE 0 END) up FROM transfers WHERE expires>?""", (now,), one=True)
    day = q("SELECT COUNT(*) c FROM events WHERE state='done' AND at>?", (now - 86400,), one=True)["c"]
    ads = q("SELECT COALESCE(SUM(impressions),0) i, COALESCE(SUM(clicks),0) c, SUM(active) a FROM ads", one=True)
    return nocache(JSONResponse({
        "disk": {"total": du.total, "used": du.used, "free": du.free},
        "stored": await asyncio.to_thread(_dir_size, FILES_DIR),
        "transfers": row["n"], "transfer_bytes": row["bytes"], "uploading": row["up"] or 0,
        "users": q("SELECT COUNT(*) c FROM users", one=True)["c"], "received_24h": day,
        "online": sum(len(r) for r in _rooms.values()), "quota": USER_QUOTA,
        "reports_open": q("SELECT COUNT(*) c FROM reports WHERE status='open'", one=True)["c"],
        "ads": {"impressions": ads["i"], "clicks": ads["c"], "active": ads["a"] or 0}}))


@app.get("/api/admin/daily")
def admin_daily(req: Request, days: int = 14):
    require_admin(req)
    days = max(1, min(days, 90))
    keys = ("transfers", "bytes", "downloads", "users_new", "ad_imp", "ad_clk", "reports", "p2p_try", "p2p_ok", "p2p_fail", "p2p_host", "p2p_srflx", "p2p_prflx", "p2p_relay", "net_switch", "upload_retry", "stall_abort")
    out = []
    for i in range(days - 1, -1, -1):
        d = time.strftime("%Y-%m-%d", time.localtime(time.time() - i * 86400))
        row = {k: 0 for k in keys}
        for r in q("SELECT key, n FROM daily WHERE day=?", (d,)):
            if r["key"] in row:
                row[r["key"]] = r["n"]
        row["day"] = d
        out.append(row)
    return nocache(JSONResponse({"days": out}))


def _admin_transfer_rows(limit=500, offset=0):
    now = int(time.time())
    total = q("SELECT COUNT(*) c FROM transfers WHERE expires>?", (now,), one=True)["c"]
    rows = q("""SELECT t.*, u.nickname, (SELECT COUNT(*) FROM files f WHERE f.tid=t.id) n,
                       (SELECT COUNT(*) FROM events e WHERE e.tid=t.id AND e.state='done') got,
                       (SELECT COUNT(*) FROM reports r WHERE r.tid=t.id AND r.status='open') rep
                FROM transfers t LEFT JOIN users u ON u.kakao_id=t.owner WHERE t.expires>?
                ORDER BY t.created DESC, t.id LIMIT ? OFFSET ?""", (now, limit, offset))
    return total, rows


@app.get("/api/admin/transfers")
def admin_transfers(req: Request, offset: int = 0, limit: int = 500):
    require_admin(req)
    total, rows = _admin_transfer_rows(max(1, min(limit, 1000)), max(0, offset))
    return nocache(JSONResponse({"total": total, "offset": offset, "items": [{"id": r["id"], "owner": r["nickname"] or r["owner"], "owner_id": r["owner"],
                                            "kind": r["kind"], "status": r["status"], "files": r["n"], "total": r["total"],
                                            "created": r["created"], "expires": r["expires"], "max_dl": r["max_dl"],
                                            "received": r["got"], "reports": r["rep"], "big": r["total"] >= BIG_BYTES,
                                            "locked": bool(r["pw_hash"]), "scan": r["scan"]} for r in rows]}))


@app.post("/api/admin/transfers/bulk-delete")
async def admin_bulk_delete(req: Request):
    who = require_admin(req)
    ids = [i for i in items_of((await body_of(req)).get("ids")) if isinstance(i, str) and TID_RE.match(i)][:500]
    for tid in ids:
        delete_transfer(tid)
        q("UPDATE reports SET status='done' WHERE tid=? AND status='open'", (tid,))
    audit(who, "전송 한꺼번에 삭제", f"{len(ids)}건", ", ".join(ids)[:500])
    return {"ok": True, "deleted": len(ids)}


def csv_cell(v):
    """엑셀·구글 시트가 수식으로 실행하지 못하게 = + - @ 탭 CR 로 시작하는 글자 앞에 ' 를 붙임 (CSV 수식 주입, F2)"""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r", "\uff1d", "\uff0b", "\uff0d", "\uff20"):
        return "'" + v
    return v


def _csv(name, header, rows):
    import csv
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([csv_cell(h) for h in header])
    w.writerows([csv_cell(v) for v in r] for r in rows)
    data = "\ufeff" + buf.getvalue()          # BOM: 엑셀에서 한글이 깨지지 않게
    return Response(data.encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="sendpic-{name}-{time.strftime("%Y%m%d")}.csv"',
                             "Cache-Control": "no-store"})


@app.get("/api/admin/export/{what}.csv")
def admin_export(what: str, req: Request, days: int = 90):
    who = require_admin(req)
    iso = lambda t: time.strftime("%Y-%m-%d %H:%M", time.localtime(t)) if t else ""   # noqa: E731
    if what == "daily":
        keys = ("transfers", "bytes", "texts", "downloads", "users_new", "ad_imp", "ad_clk", "reports", "p2p_try", "p2p_ok", "p2p_fail", "net_switch", "bot_challenge", "bot_pass", "bot_block")
        days = max(1, min(days, 400))
        out = []
        for i in range(days - 1, -1, -1):
            d = time.strftime("%Y-%m-%d", time.localtime(time.time() - i * 86400))
            vals = {r["key"]: r["n"] for r in q("SELECT key, n FROM daily WHERE day=?", (d,))}
            out.append([d] + [vals.get(k, 0) for k in keys])
        resp = _csv("daily", ["날짜", "새 전송", "올린 용량(바이트)", "텍스트", "받기", "새 사용자", "광고 노출", "광고 클릭", "신고",
                              "직접 전송 시도", "직접 전송 성공", "직접 전송 실패", "망 전환", "사람 확인 요청", "사람 확인 통과", "봇 차단"], out)
    elif what == "transfers":
        _, rows = _admin_transfer_rows(100000)
        resp = _csv("transfers", ["ID", "보낸 사람", "회원번호", "종류", "상태", "파일 수", "용량(바이트)", "받기", "올린 시각", "만료", "신고", "비밀번호"],
                    [[r["id"], r["nickname"] or "", r["owner"], r["kind"], r["status"], r["n"], r["total"], r["got"],
                      iso(r["created"]), iso(r["expires"]), r["rep"], "Y" if r["pw_hash"] else ""] for r in rows])
    elif what == "users":
        rows = q("SELECT * FROM users ORDER BY created")
        resp = _csv("users", ["회원번호", "닉네임", "가입", "최근 로그인", "차단", "광고 없음"],
                    [[r["kakao_id"], r["nickname"], iso(r["created"]), iso(r["last_login"]), "Y" if r["blocked"] else "",
                      "Y" if r["ad_free"] else ""] for r in rows])
    elif what == "ads":
        rows = q("SELECT * FROM ads ORDER BY id")
        resp = _csv("ads", ["ID", "이름", "주소", "자리", "가중치", "시작", "끝", "켜짐", "노출", "클릭", "클릭률(%)"],
                    [[r["id"], r["title"], r["link"], r["placement"], r["weight"], iso(r["starts"]), iso(r["ends"]),
                      "Y" if r["active"] else "", r["impressions"], r["clicks"],
                      round(r["clicks"] * 100 / r["impressions"], 2) if r["impressions"] else ""] for r in rows])
    else:
        raise HTTPException(404)
    audit(who, "CSV 내보내기", what)
    return resp


@app.get("/api/admin/transfers/{tid}")
def admin_transfer_detail(tid: str, req: Request):
    require_admin(req)
    t = q("SELECT * FROM transfers WHERE id=?", (tid,), one=True)
    if not t:
        raise HTTPException(404)
    files = [dict(name=f["path"] or f["name"], size=f["size"], downloads=f["downloads"])
             for f in q("SELECT * FROM files WHERE tid=? ORDER BY id", (tid,))]
    ev = [dict(r) for r in q("SELECT kind,name,device,state,at FROM events WHERE tid=? ORDER BY id DESC LIMIT 50", (tid,))]
    return nocache(JSONResponse({"id": tid, "kind": t["kind"], "text": (t["text"] or "")[:2000], "files": files, "events": ev,
                                 "scan_detail": t["scan_detail"]}))


@app.delete("/api/admin/transfers/{tid}")
def admin_delete(tid: str, req: Request):
    who = require_admin(req)
    t = q("SELECT owner, total FROM transfers WHERE id=?", (tid,), one=True)
    delete_transfer(tid)
    q("UPDATE reports SET status='done' WHERE tid=? AND status='open'", (tid,))
    audit(who, "전송 삭제", tid, f"owner={t['owner'] if t else '-'} size={t['total'] if t else '-'}")
    return {"ok": True}


@app.get("/api/admin/users")
def admin_users(req: Request):
    require_admin(req)
    now = int(time.time())
    rows = q("""SELECT u.*, (SELECT COUNT(*) FROM transfers t WHERE t.owner=u.kakao_id AND t.expires>?) n,
                       (SELECT COALESCE(SUM(total),0) FROM transfers t WHERE t.owner=u.kakao_id AND t.expires>?) bytes,
                       (SELECT COUNT(*) FROM reports r WHERE r.owner=u.kakao_id) rep,
                       (SELECT COUNT(*) FROM requests x WHERE x.owner=u.kakao_id AND x.active=1 AND x.expires>?) reqs
                FROM users u ORDER BY u.last_login DESC LIMIT 1000""", (now, now, now))
    return nocache(JSONResponse({"items": [{"kakao_id": r["kakao_id"], "nickname": r["nickname"], "image": r["image"],
                                            "created": r["created"], "last_login": r["last_login"],
                                            "transfers": r["n"], "bytes": r["bytes"], "reports": r["rep"],
                                            "blocked": bool(r["blocked"]), "ad_free": bool(r["ad_free"]), "picks": r["picks"],
                                            "token": bool(r["api_token"]), "requests": r["reqs"],
                                            "admin": r["kakao_id"] in ADMIN_IDS,
                                            "allowed": (not ALLOWED_IDS) or r["kakao_id"] in ALLOWED_IDS} for r in rows],
                                 "allowlist": bool(ALLOWED_IDS)}))


@app.patch("/api/admin/users/{kid}")
async def admin_user_update(kid: str, req: Request):
    who = require_admin(req)
    if not q("SELECT kakao_id FROM users WHERE kakao_id=?", (kid,), one=True):
        raise HTTPException(404)
    body = await body_of(req)
    me = user_from_cookies(req.cookies)
    if body.get("blocked") and who.startswith("kakao:") and me and me["kakao_id"] == kid:
        raise HTTPException(400, "자기 자신은 차단할 수 없어요.")
    if body.get("revoke_access"):   # 터미널 토큰 끊기 + 열린 파일 요청 링크 모두 마감 (악용·분실 대응)
        q("UPDATE users SET api_token=NULL WHERE kakao_id=?", (kid,))
        q("UPDATE requests SET active=0 WHERE owner=?", (kid,))
        audit(who, "토큰·요청 링크 끊기", kid)
    if body.get("blocked"):         # 차단하면 토큰·요청 링크도 함께 끊음
        q("UPDATE users SET api_token=NULL WHERE kakao_id=?", (kid,))
        q("UPDATE requests SET active=0 WHERE owner=?", (kid,))
    for col in ("blocked", "ad_free"):
        if col in body:
            q(f"UPDATE users SET {col}=? WHERE kakao_id=?", (1 if body[col] else 0, kid))
            audit(who, {"blocked": "사용자 차단" if body[col] else "차단 해제",
                        "ad_free": "광고 없음 켬" if body[col] else "광고 없음 끔"}[col], kid)
    if body.get("picks"):   # 픽 지급(+)·회수(-) — 결제 확인 후 수동 지급 등
        delta = int(body["picks"])
        if not -100000 <= delta <= 100000:
            raise HTTPException(400, "한 번에 10만 픽까지 바꿀 수 있어요.")
        reason = str(body.get("reason") or ("관리자 지급" if delta > 0 else "관리자 회수"))[:100]
        if not add_picks(kid, delta, reason, who):
            raise HTTPException(400, "회수할 픽이 보유 픽보다 많아요.")
        audit(who, "픽 지급" if delta > 0 else "픽 회수", kid, f"{delta:+d} ({reason})")
    if body.get("purge"):   # 차단과 함께 그 사람의 전송 모두 삭제
        for t in q("SELECT id FROM transfers WHERE owner=?", (kid,)):
            delete_transfer(t["id"])
        audit(who, "사용자 전송 모두 삭제", kid)
    return {"ok": True}


@app.get("/api/admin/picks")
def admin_picks(req: Request):
    require_admin(req)
    rows = q("""SELECT l.*, u.nickname FROM pick_log l LEFT JOIN users u ON u.kakao_id=l.kakao_id ORDER BY l.id DESC LIMIT 300""")
    tot = q("SELECT COALESCE(SUM(picks),0) s FROM users", one=True)["s"]
    return nocache(JSONResponse({"outstanding": tot, "cost": cfg("extend_cost"),
                                 "items": [{"at": r["at"], "kakao_id": r["kakao_id"], "nickname": r["nickname"] or r["kakao_id"],
                                            "delta": r["delta"], "balance": r["balance"], "reason": r["reason"]} for r in rows]}))


@app.get("/api/admin/reports")
def admin_reports(req: Request, status: str = "open"):
    require_admin(req)
    rows = q("""SELECT r.*, u.nickname, (SELECT 1 FROM transfers t WHERE t.id=r.tid) alive FROM reports r
                LEFT JOIN users u ON u.kakao_id=r.owner WHERE (?='all' OR r.status=?) ORDER BY r.at DESC LIMIT 500""",
             (status, status))
    return nocache(JSONResponse({"items": [{"id": r["id"], "tid": r["tid"], "reason": REPORT_REASONS.get(r["reason"], r["reason"]),
                                            "detail": r["detail"], "at": r["at"], "status": r["status"], "owner": r["nickname"] or r["owner"],
                                            "owner_id": r["owner"], "summary": r["summary"], "alive": bool(r["alive"])} for r in rows]}))


@app.post("/api/admin/reports/{rid}")
async def admin_report_action(rid: int, req: Request):
    who = require_admin(req)
    r = q("SELECT * FROM reports WHERE id=?", (rid,), one=True)
    if not r:
        raise HTTPException(404)
    act = (await body_of(req)).get("action")
    if act == "delete":
        delete_transfer(r["tid"])
        q("UPDATE reports SET status='done' WHERE tid=?", (r["tid"],))
    elif act == "block":
        delete_transfer(r["tid"])
        q("UPDATE users SET blocked=1 WHERE kakao_id=?", (r["owner"],))
        q("UPDATE reports SET status='done' WHERE tid=?", (r["tid"],))
    elif act == "dismiss":
        q("UPDATE reports SET status='dismissed' WHERE id=?", (rid,))
    else:
        raise HTTPException(400)
    audit(who, {"delete": "신고 처리: 전송 삭제", "block": "신고 처리: 삭제+보낸 사람 차단", "dismiss": "신고 기각"}[act],
          r["tid"], REPORT_REASONS.get(r["reason"], ""))
    return {"ok": True}


@app.get("/api/admin/settings")
def admin_settings(req: Request):
    require_admin(req)
    stored = {r["key"] for r in q("SELECT key FROM settings")}
    def row(k, v):
        secret = v[0] == "secret"
        val = cfg(k)
        return {"key": k, "type": v[0], "value": "" if secret else val, "default": "" if secret else v[1],
                "set": bool(val) if secret else None, "hint": (val[:4] + "…" + val[-2:]) if secret and len(val) > 8 else None,
                "label": v[2], "group": v[3], "help": v[4], "custom": k in stored}
    last = q("SELECT value FROM settings WHERE key='_kakao_last'", one=True)
    return nocache(JSONResponse({"items": [row(k, v) for k, v in SETTINGS.items()],
                                 "redirect_uri": REDIRECT_URI, "site": BASE_URL,
                                 "kakao_last": json.loads(last["value"]) if last else None,
                                 "google_redirect_uri": google_redirect(),
                                 "google_last": _read_setting_json("_google_last")}))


def _read_setting_json(key):
    r = q("SELECT value FROM settings WHERE key=?", (key,), one=True)
    return json.loads(r["value"]) if r else None


@app.post("/api/admin/kakao/check")
def admin_kakao_check(req: Request):
    """카카오에 가짜 인가 코드로 토큰을 요청해 키·시크릿을 점검.
    KOE320(코드 없음)이 오면 REST API 키와 Client Secret 은 맞는 것. Redirect URI 등록(KOE006)은 카카오 로그인 화면에서만 확인됨"""
    require_admin(req)
    if not KAKAO_KEY:
        return {"ok": False, "code": "nokey", "advice": "REST API 키를 먼저 넣고 저장하세요.", "redirect_uri": REDIRECT_URI}
    data = {"grant_type": "authorization_code", "client_id": KAKAO_KEY, "redirect_uri": REDIRECT_URI, "code": "sendpic-config-check"}
    if KAKAO_SECRET:
        data["client_secret"] = KAKAO_SECRET
    try:
        _http_json("https://kauth.kakao.com/oauth/token", data, {"Content-Type": "application/x-www-form-urlencoded;charset=utf-8"})
        return {"ok": True, "code": "", "advice": "키가 정상이에요.", "redirect_uri": REDIRECT_URI}
    except urllib.error.HTTPError as e:
        c, m = _kakao_http_error(e)
        if c == "KOE320":
            return {"ok": True, "code": c, "advice": "REST API 키와 Client Secret 이 맞아요. 이제 Redirect URI 가 등록돼 있으면 로그인이 돼요.",
                    "msg": m, "redirect_uri": REDIRECT_URI}
        return {"ok": False, "code": c, "msg": m, "advice": KAKAO_ERR.get(c, "카카오가 알려 준 오류예요. 메시지를 확인하세요."), "redirect_uri": REDIRECT_URI}
    except Exception as e:
        return {"ok": False, "code": "net", "msg": str(e)[:200], "advice": "서버가 kauth.kakao.com 에 접속하지 못했어요. VM 의 인터넷 연결·DNS·방화벽을 확인하세요.",
                "redirect_uri": REDIRECT_URI}


@app.put("/api/admin/settings")
async def admin_settings_save(req: Request):
    who = require_admin(req)
    body = await body_of(req)
    changed = []
    for k, v in (body.get("values") or {}).items():
        if k not in SETTINGS:
            continue
        if SETTINGS[k][0] == "secret" and not str(v).strip():
            continue
        try:
            val = _coerce(k, v)
        except Exception:
            raise HTTPException(400, f"'{SETTINGS[k][2]}' 값이 올바르지 않아요.")
        if k == "adsense_client" and val and not re.match(r"^ca-pub-\d{6,20}$", val):
            raise HTTPException(400, "애드센스 게시자 ID는 ca-pub-숫자 형식이에요.")
        if k in ("ttl_days", "quota_gb", "max_gb", "big_gb") and val <= 0:
            raise HTTPException(400, f"'{SETTINGS[k][2]}'는 0보다 커야 해요.")
        if k == "ttl_days" and val > 1:
            raise HTTPException(400, "기본 보관 기간은 1일을 넘길 수 없어요. 더 긴 보관은 픽으로 해요.")
        if k == "premium_days" and not 2 <= val <= 30:
            raise HTTPException(400, "픽 보관 기간은 2~30일이에요.")
        if k == "extend_cost" and val < 1:
            raise HTTPException(400, "보관 연장 가격은 1픽 이상이에요.")
        if k == "pick_packages":
            for it in val:
                if not re.match(r"^\d{1,5}:\d{1,9}$", it):
                    raise HTTPException(400, "픽 상품은 '픽:원' 형식이에요. 예: 10:1000")
        if k == "site_url" and val:
            val = val.rstrip("/")
            if not re.match(r"^https?://[A-Za-z0-9.-]+(:\d{1,5})?$", val):
                raise HTTPException(400, "사이트 주소는 https://도메인 형식이에요 (경로 없이). 예: https://s.withpic.app")
        if k == "pay_url" and val and not re.match(r"^https://", val):
            raise HTTPException(400, "결제 주소는 https:// 로 시작해야 해요.")
        if k == "big_ttl_hours" and not 1 <= val <= 24:
            raise HTTPException(400, "큰 전송 보관 시간은 1~24시간이에요.")
        if val != cfg(k):
            changed.append(f"{k}=(바꿈)" if SETTINGS[k][0] == "secret" else f"{k}={val}")
        with _lock:
            _db.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (k, json.dumps(val)))
    for k in body.get("reset") or []:
        if k in SETTINGS:
            with _lock:
                _db.execute("DELETE FROM settings WHERE key=?", (k,))
            changed.append(f"{k}=기본값")
    apply_settings()
    enforce_big_ttl()
    if changed:
        audit(who, "설정 변경", "", ", ".join(changed))
    return {"ok": True, "changed": len(changed)}


@app.get("/api/admin/ads")
def admin_ads(req: Request):
    require_admin(req)
    since = time.strftime("%Y-%m-%d", time.localtime(time.time() - 6 * 86400))
    week = {}
    for r in q("SELECT key, SUM(n) n FROM daily WHERE day>=? AND (key LIKE 'ad_imp:%' OR key LIKE 'ad_clk:%') GROUP BY key", (since,)):
        kind, aid = r["key"].split(":")
        week.setdefault(int(aid), {"imp": 0, "clk": 0})["imp" if kind == "ad_imp" else "clk"] = r["n"]
    slots = {s_: {"imp": 0, "clk": 0} for s_ in SLOTS}
    for r in q("SELECT key, SUM(n) n FROM daily WHERE day>=? AND (key LIKE 'ad_imp@%' OR key LIKE 'ad_clk@%') GROUP BY key", (since,)):
        kind, sl = r["key"].split("@")
        if sl in slots:
            slots[sl]["imp" if kind == "ad_imp" else "clk"] = r["n"]
    rows = q("SELECT * FROM ads ORDER BY active DESC, id DESC")
    now = int(time.time())
    return nocache(JSONResponse({"items": [dict(dict(r), week=week.get(r["id"], {"imp": 0, "clk": 0}),
                                                live=bool(r["active"] and r["img"] and (not r["starts"] or r["starts"] <= now)
                                                          and (not r["ends"] or r["ends"] >= now))) for r in rows],
                                 "adsense": {"client": cfg("adsense_client"), "slots": {s_: cfg(f"adsense_slot_{s_}") for s_ in SLOTS}},
                                 "slots": slots, "enabled": cfg("ads_enabled")}))


def _ad_fields(body):
    title = str(body.get("title") or "").strip()[:80]
    link = str(body.get("link") or "").strip()
    place = body.get("placement") or "all"
    if not title:
        raise HTTPException(400, "광고 이름을 넣으세요.")
    if not re.match(r"^https?://[^\s]+$", link):
        raise HTTPException(400, "이동할 주소는 http:// 또는 https:// 로 시작해야 해요.")
    if place not in SLOTS + ("all",):
        raise HTTPException(400, "광고 자리를 고르세요.")
    starts = int(body["starts"]) if body.get("starts") else None
    ends = int(body["ends"]) if body.get("ends") else None
    return title, link, place, max(1, min(num(body.get("weight"), 1), 100)), starts, ends, 1 if body.get("active", True) else 0


@app.post("/api/admin/ads")
async def admin_ad_create(req: Request):
    who = require_admin(req)
    f = _ad_fields(await body_of(req))
    aid = insert("INSERT INTO ads(title,link,placement,weight,starts,ends,active,created) VALUES(?,?,?,?,?,?,?,?)",
                 f + (int(time.time()),))
    audit(who, "광고 등록", aid, f[0])
    return {"id": aid}


@app.put("/api/admin/ads/{aid}")
async def admin_ad_update(aid: int, req: Request):
    who = require_admin(req)
    if not q("SELECT id FROM ads WHERE id=?", (aid,), one=True):
        raise HTTPException(404)
    f = _ad_fields(await body_of(req))
    q("UPDATE ads SET title=?,link=?,placement=?,weight=?,starts=?,ends=?,active=? WHERE id=?", f + (aid,))
    audit(who, "광고 수정", aid, f[0])
    return {"ok": True}


@app.put("/api/admin/ads/{aid}/image")
async def admin_ad_image(aid: int, req: Request):
    """광고 이미지 (본문에 이미지 그대로, 2MB 이하). 형식은 서버에서 다시 확인"""
    who = require_admin(req)
    if not q("SELECT id FROM ads WHERE id=?", (aid,), one=True):
        raise HTTPException(404)
    data = b""
    async for part in req.stream():
        data += part
        if len(data) > 2 * 1024 * 1024:
            raise HTTPException(413, "광고 이미지는 2MB 이하로 올려 주세요.")
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data)) as im:
            fmt = (im.format or "").lower()
            w, h = im.size
    except Exception:
        raise HTTPException(400, "이미지 파일이 아니에요.")
    ext = {"jpeg": "jpg", "png": "png", "webp": "webp", "gif": "gif"}.get(fmt)
    if not ext:
        raise HTTPException(400, "JPG·PNG·WebP·GIF만 올릴 수 있어요.")
    for old in ADS_DIR.glob(f"{aid}.*"):
        old.unlink()
    name = f"{aid}.{int(time.time())}.{ext}"
    (ADS_DIR / name).write_bytes(data)
    q("UPDATE ads SET img=? WHERE id=?", (name, aid))
    audit(who, "광고 이미지 변경", aid, f"{w}x{h}")
    return {"ok": True, "img": f"/ad-img/{aid}?v={name}", "width": w, "height": h}


@app.delete("/api/admin/ads/{aid}")
def admin_ad_delete(aid: int, req: Request):
    who = require_admin(req)
    a = q("SELECT * FROM ads WHERE id=?", (aid,), one=True)
    if not a:
        raise HTTPException(404)
    for old in ADS_DIR.glob(f"{aid}.*"):
        old.unlink()
    q("DELETE FROM ads WHERE id=?", (aid,))
    audit(who, "광고 삭제", aid, a["title"])
    return {"ok": True}


@app.get("/api/admin/audit")
def admin_audit(req: Request):
    require_admin(req)
    return nocache(JSONResponse({"items": [dict(r) for r in q("SELECT * FROM audit ORDER BY id DESC LIMIT 300")]}))


@app.get("/api/admin/system")
def admin_system(req: Request):
    require_admin(req)
    import platform
    import sys
    dbp = DATA_DIR / "sendpic.db"
    return nocache(JSONResponse({
        "version": APP_VERSION, "started": STARTED, "python": sys.version.split()[0], "os": platform.platform(),
        "db_bytes": dbp.stat().st_size if dbp.exists() else 0, "base_url": BASE_URL,
        "kakao_login": bool(KAKAO_KEY), "clamd": CLAMD or None, "dev_mode": DEV_INSECURE,
        "password_login": admin_pw_enabled(), "password_from": "admin" if _admin_pw_row() else ("env" if ADMIN_PASSWORD else None),
        "env_admins": len(ENV_ADMIN_IDS), "metrics_token": bool(METRICS_TOKEN)}))


# ---------------------------------------------------------------- 업데이트 (GitHub)
def _read_json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


@app.get("/api/admin/live")
def admin_live(req: Request):
    """지금 상황: 올리는 중인 전송, 열려 있는 화면(실시간 연결), 같은 Wi-Fi 바로 보내기 대기, 오늘 수치"""
    require_admin(req)
    now = int(time.time())
    day = time.strftime("%Y-%m-%d")
    up = q("SELECT COUNT(*) c, COALESCE(SUM(total),0) b FROM transfers WHERE status='uploading' AND created > ?", (now - 6 * 3600,), one=True)
    today = {r["key"]: r["n"] for r in q("SELECT key, n FROM daily WHERE day=?", (day,))}
    return nocache(JSONResponse({
        "at": now, "uploading": up["c"], "uploading_bytes": up["b"],
        "pin_surge": {"on": _surge["on"], "since": _surge["since"], "peak": _surge["peak"], "now": len(_gfails), "limit": cfg("pin_surge")},
        "online": len(_peers), "live_transfers": q("SELECT COUNT(*) c FROM transfers WHERE expires>?", (now,), one=True)["c"],
        "today": {"transfers": today.get("transfers", 0), "bytes": today.get("bytes", 0), "downloads": today.get("downloads", 0),
                  "users_new": today.get("users_new", 0)}}))


def _signers_ok() -> bool:
    try:
        return Path("/etc/sendpic/allowed_signers").stat().st_size > 0
    except OSError:
        return False


@app.get("/api/admin/update")
def admin_update_status(req: Request):
    require_admin(req)
    st = _read_json(DATA_DIR / "update.json")
    return nocache(JSONResponse({
        "installed": _read_json(Path(__file__).resolve().parent / "version.json"),
        "status": st, "agent": st is not None, "pending": (DATA_DIR / "update.request").exists(),
        "auto": bool(cfg("auto_update")), "approval": bool(cfg("update_approval")),
        "signed": _signers_ok(), "app_version": APP_VERSION, "started": STARTED}))


@app.post("/api/admin/update")
def admin_update_now(req: Request):
    """'지금 업데이트': 요청 파일만 만듦 → root 의 sendpic-update-now.path 가 보고 GitHub 에서 받아 설치 (보통 1분 안)"""
    who = require_admin(req)
    p = DATA_DIR / "update.request"
    p.write_text(str(int(time.time())))
    audit(who, "업데이트 요청", "", "관리자 화면 '지금 업데이트'")
    return {"ok": True}


@app.get("/api/admin/backups")
def admin_backups(req: Request):
    require_admin(req)
    items = []
    if BACKUP_DIR.exists():
        for f in sorted(BACKUP_DIR.glob("sendpic-*.db"), reverse=True):
            st = f.stat()
            items.append({"name": f.name, "bytes": st.st_size, "at": int(st.st_mtime)})
    return nocache(JSONResponse({"items": items, "keep": cfg("backup_keep"), "store": bool(active_store(ADMIN_STORE)),
                                 "offsite": _read_setting_json("_offsite") or None}))


@app.post("/api/admin/backups/offsite")
async def admin_offsite_now(req: Request):
    """지금 DB 를 백업해 외부 저장소로 보냄"""
    who = require_admin(req)
    if not active_store(ADMIN_STORE):
        raise HTTPException(400, "먼저 연동에서 공용 저장소(R2·S3)를 연결하세요.")
    BACKUP_DIR.mkdir(exist_ok=True)
    name = BACKUP_DIR / f"sendpic-{time.strftime('%Y%m%d')}.db"

    def run():
        tmp = name.with_suffix(".now")
        backup_to(tmp); tmp.replace(name)
        with _lock:
            _db.execute("DELETE FROM settings WHERE key='_offsite'")
        return offsite_backup(name, max(1, int(cfg("backup_keep"))))
    st = await asyncio.to_thread(run)
    audit(who, "외부 백업", name.name, "성공" if st.get("ok") else st.get("error", ""))
    if not st.get("ok"):
        raise HTTPException(502, "외부 백업에 실패했어요: " + st.get("error", ""))
    return st


@app.get("/api/admin/backups/{name}")
def admin_backup_file(name: str, req: Request):
    who = require_admin(req)
    if not re.match(r"^sendpic-\d{8}\.db$", name) or not (BACKUP_DIR / name).exists():
        raise HTTPException(404)
    audit(who, "자동 백업 받기", name)
    return FileResponse(BACKUP_DIR / name, filename=name, media_type="application/octet-stream")


@app.get("/api/admin/backup")
async def admin_backup(req: Request):
    """DB 백업 파일 받기 (실행 중에도 안전한 sqlite 온라인 백업)"""
    who = require_admin(req)
    dst = DATA_DIR / f"backup-{time.strftime('%Y%m%d-%H%M%S')}.db"

    await asyncio.to_thread(backup_to, dst)
    audit(who, "DB 백업 받기")
    return FileResponse(dst, filename=dst.name, media_type="application/octet-stream",
                        background=BackgroundTask(lambda: dst.unlink(missing_ok=True)))


# ================================================================ 기능 고도화 (요청함·터미널·2단계 인증·한 기기·HEIC·지문·통계·답장)
def month_key(ts=None):
    return time.strftime("%Y-%m", time.localtime(ts or time.time()))


def bump_user(kid, **kw):
    """사용자별 이번 달 통계 (전송이 만료돼 지워져도 남음)"""
    if not kid or not kw:
        return
    cols = [k for k in kw if k in ("sent", "bytes", "got", "inbox")]
    if not cols:
        return
    q(f"""INSERT INTO user_stats(kakao_id, month, {", ".join(cols)}) VALUES(?,?,{",".join("?" * len(cols))})
          ON CONFLICT(kakao_id, month) DO UPDATE SET {", ".join(f"{c}={c}+excluded.{c}" for c in cols)}""",
      (kid, month_key(), *[int(kw[c]) for c in cols]))


async def push_user(kid, key, tag, url="/?tab=mine", **kw):
    """사용자 폰에 알림 한 줄 (언어별로 번역)"""
    if not cfg("push_enabled"):
        return
    subs = q("SELECT * FROM push_subs WHERE kakao_id=?", (kid,))
    if not subs:
        return
    v, subject = vapid(), "mailto:" + (cfg("contact") or "admin@withpic.app") if "@" in (cfg("contact") or "@") else BASE_URL

    def one(sub):
        lang = sub["lang"] if sub["lang"] in LANGS else "ko"
        return sub["endpoint"], webpush.send(dict(sub), {"title": "SendPic", "body": tr(lang, key, **kw), "tag": tag, "url": url}, v, subject)
    for ep, code in await asyncio.gather(*[asyncio.to_thread(one, s_) for s_ in subs]):
        if code in (404, 410):
            q("DELETE FROM push_subs WHERE endpoint=?", (ep,))
        bump("push_ok" if 200 <= code < 300 else "push_fail")


def _clean_line(v, n):
    v = re.sub(r"[\x00-\x1f\x7f\u200b-\u200f\u202a-\u202e]", "", str(v or "")).strip()
    return v[:n]


# ---- 1) 파일 요청 링크: 로그인한 사람이 링크를 만들면, 누구나 로그인 없이 그 사람에게 파일을 올림
REQ_MAX_ACTIVE = 20
REQ_KINDS = {
    "photo": set("jpg jpeg png gif webp bmp heic heif avif dng tif tiff mp4 m4v mov webm 3gp avi mkv".split()),
    "doc": set("pdf doc docx hwp hwpx xls xlsx ppt pptx txt csv rtf odt ods odp md".split()),
}


def up_token(tid):
    return hmac.new(SECRET, ("up|" + tid).encode(), hashlib.sha256).hexdigest()[:40]


def up_auth(tid, req: Request):
    """업로드 권한: 보낸 사람 본인, 또는 요청 링크로 만든 전송의 업로드 토큰(올리는 중에만)"""
    tok = req.headers.get("x-sp-up", "")
    if tok:
        t = q("SELECT * FROM transfers WHERE id=?", (tid,), one=True) if TID_RE.match(tid) else None
        if t and t["via_req"] and t["status"] == "uploading" and hmac.compare_digest(tok, up_token(tid)):
            return t
        raise HTTPException(403, "업로드 권한이 없어요. 처음부터 다시 올려 주세요.")
    tu = token_user(req, must=False)      # 터미널(sendpic.sh): Bearer 토큰의 주인
    return owned(tid, tu or require_user(req))


def live_request(rid):
    r = q("SELECT * FROM requests WHERE id=?", (rid,), one=True) if TID_RE.match(rid or "") else None
    if not r or not r["active"] or r["expires"] < time.time():
        raise HTTPException(404, "없거나 마감된 파일 요청이에요.")
    return r


@app.post("/api/requests")
async def make_request(req: Request):
    u = require_user(req)
    b = await body_of(req)
    if q("SELECT COUNT(*) c FROM requests WHERE owner=? AND active=1 AND expires>?", (u["kakao_id"], int(time.time())), one=True)["c"] >= REQ_MAX_ACTIVE:
        raise HTTPException(400, f"파일 요청은 동시에 {REQ_MAX_ACTIVE}개까지 열 수 있어요.")
    days = max(1, min(num(b.get("days"), 7), 30))
    rid, now = secrets.token_urlsafe(16), int(time.time())
    title = _clean_line(b.get("title"), 60) or None
    accept = b.get("accept") if b.get("accept") in REQ_KINDS else ""
    q("INSERT INTO requests(id,owner,title,created,expires,accept,need_name,guide) VALUES(?,?,?,?,?,?,?,?)",
      (rid, u["kakao_id"], title, now, now + days * 86400, accept, 1 if b.get("need_name") else 0, note_of({"note": b.get("guide")})))
    return {"id": rid, "link": f"{BASE_URL}/u/{rid}", "title": title, "expires": now + days * 86400}


@app.get("/api/requests")
def my_requests(req: Request):
    u = require_user(req)
    rows = q("SELECT * FROM requests WHERE owner=? AND active=1 AND expires>? ORDER BY created DESC", (u["kakao_id"], int(time.time())))
    return nocache(JSONResponse({"items": [dict(id=r["id"], title=r["title"], link=f"{BASE_URL}/u/{r['id']}", expires=r["expires"],
                                                uploads=r["uploads"], created=r["created"], accept=r["accept"],
                                                need_name=bool(r["need_name"])) for r in rows]}))


@app.delete("/api/requests/{rid}")
def close_request(rid: str, req: Request):
    u = require_user(req)
    q("UPDATE requests SET active=0 WHERE id=? AND owner=?", (rid, u["kakao_id"]))
    return {"ok": True}


@app.get("/api/req/{rid}")
def request_info(rid: str):
    r = live_request(rid)
    o = q("SELECT nickname, blocked FROM users WHERE kakao_id=?", (r["owner"],), one=True)
    if not o or o["blocked"]:
        raise HTTPException(404, "없거나 마감된 파일 요청이에요.")
    return nocache(JSONResponse({"id": rid, "title": r["title"], "owner": o["nickname"], "expires": r["expires"],
                                 "accept": r["accept"], "exts": sorted(REQ_KINDS.get(r["accept"], ())),
                                 "need_name": bool(r["need_name"]), "guide": r["guide"],
                                 "max_bytes": MAX_TRANSFER, "max_files": MAX_FILES, "chunk_size": CHUNK_SIZE}))


@app.post("/api/req/{rid}/transfers")
async def request_upload(rid: str, req: Request):
    bot_gate(req, "request")
    _diag_limit(req, "requp", 60, 3600)      # 행사장처럼 한 공인 IP 를 여럿이 쓰는 곳도 막히지 않게
    r = live_request(rid)
    owner = q("SELECT * FROM users WHERE kakao_id=?", (r["owner"],), one=True)
    if not owner or owner["blocked"]:
        raise HTTPException(404, "없거나 마감된 파일 요청이에요.")
    b = await body_of(req)
    files = files_of(b)
    if r["need_name"] and not _clean_line(b.get("name"), 30):
        raise HTTPException(400, "이름을 적어 주세요.")
    ok = REQ_KINDS.get(r["accept"])
    if ok and any(str(f.get("name", "")).rsplit(".", 1)[-1].lower() not in ok for f in files):
        raise HTTPException(400, "사진·동영상만 받는 링크예요." if r["accept"] == "photo" else "문서만 받는 링크예요.")
    total = check_space(owner, files)
    now = int(time.time())
    if not active_store(owner["kakao_id"]):   # 링크가 퍼져도 주인의 보관 한도를 절반 넘게 채우지 못하게
        guest = q("SELECT COALESCE(SUM(total),0) s FROM transfers WHERE owner=? AND via_req IS NOT NULL AND expires>?",
                  (owner["kakao_id"], now), one=True)["s"]
        if guest + total > USER_QUOTA // 2:
            raise HTTPException(413, "요청한 사람의 보관 공간이 부족해요. 요청한 사람에게 알려 주세요.")
    ttl = min(TTL_SEC, BIG_TTL) if is_big(total) else TTL_SEC
    tid = secrets.token_urlsafe(16)
    q("""INSERT INTO transfers(id,owner,created,expires,status,total,max_dl,big_since,note,store_id,via_req,from_name)
         VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
      (tid, owner["kakao_id"], now, now + ttl, "uploading", total, 0, now if is_big(total) else None, note_of(b),
       choose_store(owner), rid, _clean_line(b.get("name"), 30) or None))
    bump("transfers"); bump("bytes", total)
    return {"id": tid, "files": insert_files(tid, files), "chunk_size": CHUNK_SIZE, "up": up_token(tid)}


async def after_ready(tid):
    """전송이 다 올라온 뒤: 요청함으로 받은 것이면 요청한 사람에게 알림"""
    t = q("SELECT * FROM transfers WHERE id=?", (tid,), one=True)
    if not t or not t["via_req"]:
        return
    n = q("SELECT COUNT(*) c FROM files WHERE tid=?", (tid,), one=True)["c"]
    q("UPDATE requests SET uploads=uploads+1 WHERE id=?", (t["via_req"],))
    bump_user(t["owner"], inbox=1)
    await notify(tid, {"type": "mine", "tid": tid})
    try:
        if t["from_name"]:
            await push_user(t["owner"], "{name}님이 파일 요청함에 {n}개를 올렸어요", tid, name=t["from_name"], n=n)
        else:
            await push_user(t["owner"], "누군가 파일 요청함에 {n}개를 올렸어요", tid, n=n)
    except Exception as e:  # noqa
        print("push error:", e)


@app.get("/u/{rid}")
def request_page(rid: str, req: Request):
    return page(req=req, upreq=rid)


# ---- 2) 터미널에서 보내기: 개인 토큰 + curl -T
def hours_ttl(req, base):
    """?hours= 값 → 보관 초 (10분 ~ base). 숫자가 아니면 400"""
    v = req.query_params.get("hours")
    if not v:
        return base
    try:
        return max(600, min(int(float(v) * 3600), base))
    except (ValueError, OverflowError):
        raise HTTPException(400, "보관 시간(hours)은 숫자로 적어 주세요. 예: 2")


CLI_MAX = 95 * 1024 * 1024        # Cloudflare 터널의 요청 1건 한도(100MB) 아래


def _tok_hash(t):
    return hashlib.sha256(("sp-tok|" + t).encode()).hexdigest()


@app.get("/api/me/token")
def token_status(req: Request):
    u = require_user(req)
    return nocache(JSONResponse({"has": bool(u["api_token"]), "max_bytes": CLI_MAX}))


@app.post("/api/me/token")
def token_new(req: Request):
    u = require_user(req)
    tok = "sp_" + secrets.token_urlsafe(24)
    q("UPDATE users SET api_token=? WHERE kakao_id=?", (_tok_hash(tok), u["kakao_id"]))
    audit(u["kakao_id"], "터미널 토큰 발급")
    return nocache(JSONResponse({"token": tok, "max_bytes": CLI_MAX}))


@app.delete("/api/me/token")
def token_del(req: Request):
    u = require_user(req)
    q("UPDATE users SET api_token=NULL WHERE kakao_id=?", (u["kakao_id"],))
    return {"ok": True}


def token_user(req: Request, must=True):
    """Authorization: Bearer sp_… 토큰의 주인 (터미널 보내기 전용)"""
    auth = req.headers.get("authorization", "")
    tok = auth[7:].strip() if auth.lower().startswith("bearer ") else ""
    u = q("SELECT * FROM users WHERE api_token=?", (_tok_hash(tok),), one=True) if tok.startswith("sp_") else None
    if not u:
        if not must:
            return None
        raise HTTPException(401, "토큰이 맞지 않아요. 계정 메뉴 > 터미널에서 보내기에서 새로 받으세요.")
    if u["blocked"]:
        raise HTTPException(403, "이용이 제한된 계정이에요. 문의처로 연락해 주세요.")
    return u


def cli_result(req, tid, names, ttl_end, sha=None):
    """터미널에 찍을 결과: 번호·링크·보관 기한 (Accept: application/json 이면 JSON)"""
    pin = issue_pin(tid)
    link = f"{BASE_URL}/r/{tid}"
    if "json" in req.headers.get("accept", ""):
        return {"id": tid, "link": link, "pin": pin["pin"], "pin_ttl": PIN_TTL, "expires": ttl_end, "sha256": sha}
    lang = req_lang(req)
    exp = time.strftime("%m-%d %H:%M", time.localtime(ttl_end))
    return Response(tr(lang, "보냈어요: {name}", name=names) + "\n"
                    + tr(lang, "번호 {pin} ({s}초 동안)", pin=pin["pin"], s=PIN_TTL) + "\n"
                    + tr(lang, "링크 {link}", link=link) + "\n"
                    + tr(lang, "{at}까지 보관", at=exp) + "\n", media_type="text/plain; charset=utf-8")


# 큰 파일·여러 파일: sendpic.sh 가 begin → 조각 PUT(기존 업로드 주소, 이어 올리기) → finish 순서로 부름
@app.get("/sendpic.sh")
def cli_script():
    body = (STATIC_DIR / "sendpic.sh").read_text(encoding="utf-8").replace("__BASE__", BASE_URL)
    return Response(body, media_type="text/x-shellscript; charset=utf-8", headers={"Cache-Control": "no-cache"})


@app.post("/api/cli/begin")
async def cli_begin(req: Request):
    """줄마다 '크기<TAB>이름' → 'T 전송ID 조각크기' 한 줄 + 파일마다 'F 파일ID 크기' (셸에서 읽기 쉬운 글자 형식)"""
    u = token_user(req)
    rate_check(u)
    files = []
    for line in (await req.body()).decode("utf-8", "replace").splitlines():
        if "\t" not in line:
            continue
        sz, nm = line.split("\t", 1)
        if not sz.strip().isdigit():
            raise HTTPException(400, "파일 크기가 숫자가 아니에요.")
        files.append({"name": nm.strip(), "size": int(sz)})
    if not files:
        raise HTTPException(400, "보낼 파일이 없어요.")
    total = check_space(u, files)
    ttl = hours_ttl(req, min(TTL_SEC, BIG_TTL) if is_big(total) else TTL_SEC)
    now, tid = int(time.time()), secrets.token_urlsafe(16)
    q("INSERT INTO transfers(id,owner,created,expires,status,total,max_dl,big_since,store_id) VALUES(?,?,?,?,?,?,?,?,?)",
      (tid, u["kakao_id"], now, now + ttl, "uploading", total, 0, now if is_big(total) else None, choose_store(u)))
    made = insert_files(tid, files)
    bump("transfers"); bump("bytes", total); bump_user(u["kakao_id"], sent=1, bytes=total)
    out = f"T {tid} {CHUNK_SIZE}\n" + "".join(f"F {m['id']} {f['size']}\n" for m, f in zip(made, files))
    return Response(out, media_type="text/plain; charset=utf-8")


@app.post("/api/cli/finish/{tid}")
async def cli_finish(tid: str, req: Request):
    u = token_user(req)
    t = owned(tid, u)
    r = await complete(tid, req)
    if isinstance(r, dict) and not r.get("ok"):
        return r
    names = [f["name"] for f in q("SELECT name FROM files WHERE tid=? ORDER BY id", (tid,))]
    label = names[0] if len(names) == 1 else tr(req_lang(req), "{name} 외 {n}개", name=names[0], n=len(names) - 1)
    return cli_result(req, tid, label, t["expires"])


@app.put("/api/cli/{name:path}")
async def cli_upload(name: str, req: Request):
    """curl -T 파일 -H "Authorization: Bearer 토큰" https://…/api/cli/ → 번호·링크를 글자로 돌려줌"""
    u = token_user(req)
    try:
        size = int(req.headers.get("content-length", ""))
    except ValueError:
        raise HTTPException(411, "파일 크기(Content-Length)가 필요해요. curl -T 로 보내세요.")
    if size <= 0 or size > CLI_MAX:
        raise HTTPException(413, f"터미널에서는 파일 1개 {CLI_MAX // 1024**2}MB까지 보낼 수 있어요. 더 큰 파일은 웹에서 보내세요.")
    rate_check(u)
    fname = safe_name(urllib.parse.unquote(name.rsplit("/", 1)[-1]) or req.query_params.get("name") or "file")
    total = check_space(u, [{"size": size}])
    ttl = hours_ttl(req, TTL_SEC)
    now, tid = int(time.time()), secrets.token_urlsafe(16)
    q("INSERT INTO transfers(id,owner,created,expires,status,total,max_dl,store_id) VALUES(?,?,?,?,?,?,?,?)",
      (tid, u["kakao_id"], now, now + ttl, "uploading", total, 0, choose_store(u)))
    fid = insert_files(tid, [{"name": fname, "size": size}])[0]["id"]
    got, h = 0, hashlib.sha256()
    try:
        with open(fpath(fid), "r+b") as fh:
            async for part in req.stream():
                got += len(part)
                if got > size:
                    raise HTTPException(400, "보낸 크기가 Content-Length 와 달라요.")
                h.update(part)
                await asyncio.to_thread(fh.write, part)
    except Exception:
        delete_transfer(tid)
        raise
    if got != size:
        delete_transfer(tid)
        raise HTTPException(400, "파일이 끝까지 오지 않았어요. 다시 보내 주세요.")
    q("UPDATE files SET contig=size, received=size, sha256=? WHERE id=?", (h.hexdigest(), fid))
    q("UPDATE transfers SET status='ready', done_at=? WHERE id=?", (int(time.time()), tid))
    bump("transfers"); bump("bytes", total); bump_user(u["kakao_id"], sent=1, bytes=total)
    if CLAMD:
        q("UPDATE transfers SET scan='pending' WHERE id=?", (tid,))
        task = asyncio.create_task(scan_transfer(tid)); _bg_tasks.add(task); task.add_done_callback(_bg_tasks.discard)
    return cli_result(req, tid, fname, now + ttl, h.hexdigest())


# ---- 회원 탈퇴
def gone_id(kid) -> str:
    """탈퇴한 회원의 가명 (되돌릴 수 없는 HMAC). 픽 결제·신고 기록에만 남김"""
    return "deleted:" + hmac.new(SECRET, ("gone|" + kid).encode(), hashlib.sha256).hexdigest()[:16]


@app.post("/api/me/delete")
async def delete_me(req: Request):
    """회원 탈퇴: 보낸 파일·요청 링크·저장소 키·알림·통계·계정 정보를 바로 지움"""
    u = require_user(req)
    if (await body_of(req)).get("confirm") is not True:
        raise HTTPException(400, "탈퇴 확인이 필요해요.")
    kid, gone = u["kakao_id"], gone_id(u["kakao_id"])
    q("UPDATE users SET api_token=NULL WHERE kakao_id=?", (kid,))     # 먼저 새 업로드부터 막음
    q("DELETE FROM requests WHERE owner=?", (kid,))
    for t in q("SELECT id FROM transfers WHERE owner=?", (kid,)):
        delete_transfer(t["id"])
    for r in q("SELECT id FROM stores WHERE owner=?", (kid,)):
        _store_cache.pop(r["id"], None)
    q("DELETE FROM stores WHERE owner=?", (kid,))
    q("DELETE FROM push_subs WHERE kakao_id=?", (kid,))
    q("DELETE FROM user_stats WHERE kakao_id=?", (kid,))
    q("UPDATE pick_log SET kakao_id=? WHERE kakao_id=?", (gone, kid))
    q("UPDATE reports SET owner=? WHERE owner=?", (gone, kid))
    q("UPDATE audit SET target=? WHERE target=?", (gone, kid))
    q("UPDATE audit SET actor=? WHERE actor IN (?,?)", (gone, kid, "kakao:" + kid))
    q("DELETE FROM users WHERE kakao_id=?", (kid,))
    audit(gone, "회원 탈퇴")
    resp = JSONResponse({"ok": True})
    for c in ("sp_sess", "sp_dev", "sp_human"):
        resp.delete_cookie(c, path="/")
    return resp


# ---- 3) 관리자 2단계 인증 (TOTP, RFC 6238)
import base64 as _b64  # noqa: E402
import struct as _struct  # noqa: E402


def totp_at(secret_b32, step):
    key = _b64.b32decode(secret_b32 + "=" * (-len(secret_b32) % 8), casefold=True)
    d = hmac.new(key, _struct.pack(">Q", step), hashlib.sha1).digest()
    o = d[-1] & 15
    return f"{(_struct.unpack('>I', d[o:o + 4])[0] & 0x7fffffff) % 1000000:06d}"


def totp_check(secret_b32, code, last_step=0):
    """맞으면 쓴 단계 번호, 아니면 0. 앞뒤 30초 허용, 이미 쓴 코드는 거절(재사용 방지)"""
    code = re.sub(r"\D", "", str(code or ""))
    if len(code) != 6 or not secret_b32:
        return 0
    now = int(time.time() // 30)
    for st in (now, now - 1, now + 1):
        if st > last_step and hmac.compare_digest(totp_at(secret_b32, st), code):
            return st
    return 0


def _totp_get():
    d = _read_setting_json("_admin_totp") or {}
    if "sealed" in d:
        try:
            return storage.unseal(d["sealed"], SECRET)
        except Exception:      # 서명 키가 바뀌어 풀 수 없음 → 열어 주지 않고 잠근 채로 (tools/totp_off.py 로 해제)
            return {"on": True, "secret": "", "rec": []}
    return d                   # 예전 형식(평문)은 다음 저장 때 암호화됨


def _rec_hash(code):
    return hmac.new(SECRET, ("totp-rec|" + re.sub(r"\D", "", str(code or ""))).encode(), hashlib.sha256).hexdigest()


def totp_use(d, code) -> str:
    """인증 앱 코드나 복구 코드를 확인하고 '사용함'으로 저장. 'otp' | 'rec' | ''"""
    st = totp_check(d.get("secret", ""), code, d.get("last", 0))
    if st:
        d["last"] = st; _totp_put(d)
        return "otp"
    digits = re.sub(r"\D", "", str(code or ""))
    if len(digits) == 10 and _rec_hash(digits) in d.get("rec", []):
        d["rec"] = [r for r in d["rec"] if r != _rec_hash(digits)]; _totp_put(d)
        return "rec"
    return ""


def _totp_put(d):
    d = {"sealed": storage.seal(d, SECRET)} if d else {}
    with _lock:
        _db.execute("INSERT INTO settings(key,value) VALUES('_admin_totp',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(d),))
        _db.commit()


def totp_on():
    return bool(_totp_get().get("on"))


@app.get("/api/admin/totp")
def admin_totp_status(req: Request):
    require_admin(req)
    d = _totp_get()
    return nocache(JSONResponse({"on": bool(d.get("on")), "recovery_left": len(d.get("rec", []))}))


@app.post("/api/admin/totp/setup")
def admin_totp_setup(req: Request):
    """새 비밀값을 만들어 보여 줌 (확인 코드를 넣기 전까지는 켜지지 않음)"""
    require_admin(req)
    d = _totp_get()
    if d.get("on"):
        raise HTTPException(400, "이미 켜져 있어요. 끈 뒤 다시 설정하세요.")
    sec = _b64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
    d.update(pending=sec); _totp_put(d)
    host = urllib.parse.urlsplit(BASE_URL).hostname or "sendpic"
    uri = f"otpauth://totp/SendPic:{urllib.parse.quote('admin@' + host)}?secret={sec}&issuer=SendPic&digits=6&period=30"
    buf = io.BytesIO()
    segno.make(uri, error="m").save(buf, kind="svg", scale=5, border=2, dark="#0f172a", xmldecl=False)
    return nocache(JSONResponse({"secret": sec, "uri": uri, "qr": buf.getvalue().decode()}))


@app.post("/api/admin/totp/enable")
async def admin_totp_enable(req: Request):
    who = require_admin(req)
    d = _totp_get()
    st = totp_check(d.get("pending", ""), (await body_of(req)).get("code"))
    if not st:
        raise HTTPException(400, "인증 코드가 맞지 않아요. 앱에 보이는 6자리를 넣으세요.")
    codes = [f"{secrets.randbelow(10 ** 10):010d}" for _ in range(8)]
    _totp_put({"on": True, "secret": d["pending"], "last": st, "rec": [_rec_hash(c) for c in codes]})
    audit(who, "관리자 2단계 인증 켜기")
    return nocache(JSONResponse({"ok": True, "recovery": [c[:5] + "-" + c[5:] for c in codes]}))


@app.post("/api/admin/totp/disable")
async def admin_totp_disable(req: Request):
    who = require_admin(req)
    d = _totp_get()
    if d.get("on") and not totp_use(d, (await body_of(req)).get("code")):
        raise HTTPException(400, "인증 코드가 맞지 않아요.")
    _totp_put({})
    audit(who, "관리자 2단계 인증 끄기")
    return {"ok": True}


# ---- 4) 한 기기에서만 받기
def dev_hash(v):
    return hashlib.sha256(("dev|" + v).encode()).hexdigest()[:24]


def device_ok(t, req) -> bool:
    if not t["one_device"] or is_owner(t, req.cookies):
        return True
    d = req.cookies.get("sp_dev", "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{16,64}", d or ""):
        return False
    if not t["dev_lock"]:
        q("UPDATE transfers SET dev_lock=? WHERE id=? AND dev_lock IS NULL", (dev_hash(d), t["id"]))
        t2 = q("SELECT dev_lock FROM transfers WHERE id=?", (t["id"],), one=True)
        return t2["dev_lock"] == dev_hash(d)
    return hmac.compare_digest(t["dev_lock"], dev_hash(d))


# ---- 5) 아이폰 사진(HEIC) → JPG 로 받기
@app.get("/d/{tid}/{fid}/jpg")
async def dl_jpg(tid: str, fid: int, req: Request):
    t = live_transfer(tid)
    if t["kind"] != "files" or not HEIF_OK:
        raise HTTPException(404)
    gate(t, req)
    f = q("SELECT * FROM files WHERE id=? AND tid=?", (fid, tid), one=True)
    if not f or f["name"].rsplit(".", 1)[-1].lower() not in ("heic", "heif") or f["contig"] < f["size"]:
        raise HTTPException(404)
    if f["size"] > 80 * 1024 * 1024:
        raise HTTPException(413, "사진이 너무 커서 바꿀 수 없어요. 원본으로 받으세요.")
    first = not is_owner(t, req.cookies)
    if first and not take_download(t, fid):    # 변환을 기다리는 동안 여러 번 눌러도 한도를 넘지 않게 먼저 차감
        raise HTTPException(410, "다운로드 가능 횟수를 모두 사용했습니다.")

    def conv():
        from PIL import Image, ImageOps
        rem = remote_of(t, f)
        if rem:
            with tempfile.NamedTemporaryFile(suffix=".heic") as tmp:
                storage.download_file(rem[0], rem[1], tmp.name)
                return conv_path(tmp.name)
        return conv_path(fpath(fid))

    def conv_path(path):
        from PIL import Image, ImageOps
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            out = io.BytesIO()
            im.save(out, "JPEG", quality=92, optimize=False)
            return out.getvalue()
    try:
        data = await asyncio.to_thread(conv)
    except Exception:
        if first:
            q("UPDATE files SET downloads=MAX(downloads-1,0) WHERE id=?", (fid,))   # 못 받았으니 돌려줌
        raise HTTPException(422, "이 사진은 JPG로 바꾸지 못했어요. 원본으로 받으세요.")
    if first:
        await log_event(tid, fid, "file", f["name"], meta_of(req), "done")
    name = f["name"].rsplit(".", 1)[0] + ".jpg"
    return nocache(Response(data, media_type="image/jpeg", headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + urllib.parse.quote(name)}))


# ---- 7) 내 전송 통계
@app.get("/api/my/stats")
def my_stats(req: Request):
    u = require_user(req)
    now = int(time.time())
    m = q("SELECT * FROM user_stats WHERE kakao_id=? AND month=?", (u["kakao_id"], month_key()), one=True)
    cur = q("""SELECT COUNT(*) n, COALESCE(SUM(total),0) b FROM transfers WHERE owner=? AND expires>?
               AND (store_id IS NULL OR store_id NOT IN (SELECT id FROM stores WHERE owner=?))""",
            (u["kakao_id"], now, u["kakao_id"]), one=True)
    own = bool(active_store(u["kakao_id"]))
    return nocache(JSONResponse({"month": month_key(), "sent": m["sent"] if m else 0, "bytes": m["bytes"] if m else 0,
                                 "got": m["got"] if m else 0, "inbox": m["inbox"] if m else 0,
                                 "active": q("SELECT COUNT(*) c FROM transfers WHERE owner=? AND expires>?", (u["kakao_id"], now), one=True)["c"],
                                 "stored": cur["b"], "quota": None if own else USER_QUOTA, "own_store": own}))


# ---- 10) 받은 사람의 한 줄 답장
REPLY_MAX = 100


@app.post("/api/r/{tid}/reply")
async def reply(tid: str, req: Request):
    t = live_transfer(tid)
    gate(t, req)
    if is_owner(t, req.cookies):
        raise HTTPException(400, "내가 보낸 전송에는 답장할 수 없어요.")
    bot_gate(req, "reply")
    _diag_limit(req, "reply:" + tid, 3, 3600)
    text = _clean_line((await body_of(req)).get("text"), REPLY_MAX + 1)
    if not text:
        raise HTTPException(400, "답장을 적어 주세요.")
    if len(text) > REPLY_MAX:
        raise HTTPException(400, f"답장은 {REPLY_MAX}자까지 쓸 수 있어요.")
    device, who = meta_of(req)
    now = int(time.time())
    q("INSERT INTO events(tid,fid,kind,name,device,who,state,at) VALUES(?,?,?,?,?,?,?,?)", (tid, None, "reply", text, device, who, "done", now))
    await notify(tid, {"type": "reply", "tid": tid, "text": text, "device": device, "at": now})
    try:
        await push_user(t["owner"], "{device}에서 답장: {text}", tid, device=device, text=text)
    except Exception as e:  # noqa
        print("push error:", e)
    return {"ok": True}


# ---------------------------------------------------------------- 같은 망 직접 전송 (LocalSend 방식)
# 브라우저는 UDP 멀티캐스트를 못 쓰므로, 같은 공인 IP(IPv6는 /64)를 '같은 망'으로 묶고
# 서버는 WebRTC 시그널링(offer/answer/ice)과 LocalSend식 요청/수락 메시지만 중계한다.
# 주변 기기 목록의 무작위 이름 — 언어마다 자연스러운 어순으로
ALIAS_WORDS = {
    "ko": ("{a} {n}", ["반짝이는", "용감한", "조용한", "빠른", "상냥한", "푸른", "따뜻한", "씩씩한", "느긋한", "영리한"],
           ["수달", "고래", "여우", "펭귄", "부엉이", "판다", "다람쥐", "돌고래", "고양이", "토끼"]),
    "en": ("{a} {n}", ["Shiny", "Brave", "Quiet", "Swift", "Kind", "Blue", "Warm", "Bold", "Calm", "Clever"],
           ["Otter", "Whale", "Fox", "Penguin", "Owl", "Panda", "Squirrel", "Dolphin", "Cat", "Rabbit"]),
    "zh": ("{a}的{n}", ["闪亮", "勇敢", "安静", "敏捷", "温柔", "蔚蓝", "温暖", "坚强", "悠闲", "聪明"],
           ["水獭", "鲸鱼", "狐狸", "企鹅", "猫头鹰", "熊猫", "松鼠", "海豚", "小猫", "兔子"]),
    "ja": ("{a}{n}", ["きらきらの", "勇敢な", "静かな", "すばやい", "やさしい", "青い", "あたたかい", "元気な", "のんびりした", "かしこい"],
           ["ラッコ", "クジラ", "キツネ", "ペンギン", "フクロウ", "パンダ", "リス", "イルカ", "ネコ", "ウサギ"]),
    "es": ("{n} {a}", ["brillante", "valiente", "veloz", "amable", "azul", "audaz", "feliz", "alegre", "genial", "ágil"],
           ["Nutria", "Ballena", "Zorro", "Pingüino", "Búho", "Panda", "Ardilla", "Delfín", "Gato", "Conejo"]),
}
_rooms: dict = {}   # room -> {peer_id: peer}
_peers: dict = {}   # peer_id -> peer (전체) — 같은 전송으로 이어진 짝은 방이 달라도 신호를 주고받음
#   테더링: 핫스팟을 켠 폰은 셀룰러 IPv6, 붙은 노트북은 폰을 거친 IPv4 로 나가 '공인 IP 방'이 갈리는 일이 흔함.
#   통신사 망(CGNAT)은 낯선 사람과 공인 IP 를 같이 씀 → 방은 '주변 기기 목록'에만 쓰고, 파일 전송 짝은 전송 번호로 확인.


def room_of(ip: str) -> str:
    try:
        a = ipaddress.ip_address(ip)
        if a.version == 6:
            return str(ipaddress.ip_network(f"{ip}/64", strict=False))
        return ip
    except ValueError:
        return ip


def room_open(room) -> bool:
    """주변 기기 자동 목록을 보여 줄 '방'인지 (F4): 기능이 켜져 있고, 같은 공인 IP 기기가 기준 이하일 때만.
    회사망·통신사 공유 IP(CGNAT)·VPN 출구처럼 낯선 사람이 많이 섞이는 IP 에서는 서로 보이지 않게 함"""
    lim = cfg("nearby_max")
    return lim > 0 and len(_rooms.get(room, {})) <= lim


async def _broadcast_peers(room):
    peers = _rooms.get(room, {})
    ok = room_open(room)
    state = "on" if ok else ("off" if cfg("nearby_max") <= 0 else "crowded")
    for p in list(peers.values()):
        lst = [dict(id=o["id"], alias=o["alias"], device=o["device"], canSend=o["canSend"])
               for o in peers.values() if o["id"] != p["id"]] if ok else []
        try:
            await p["ws"].send_text(json.dumps({"type": "peers", "peers": lst, "state": state}))
        except Exception:
            pass


async def _send(peer, obj):
    try:
        await peer["ws"].send_text(json.dumps(obj))
    except Exception:
        pass


@app.websocket("/ws")
async def ws_signal(ws: WebSocket):
    origin = ws.headers.get("origin")
    if origin and origin.rstrip("/") != BASE_URL:      # 다른 사이트가 사용자 쿠키로 접속하는 것 차단
        await ws.close(code=1008)
        return
    await ws.accept()
    ip = ip_of(ws.headers, ws.client)
    room = room_of(ip)
    u = user_from_cookies(ws.cookies)
    pid = secrets.token_hex(6)
    dev = (ws.query_params.get("device") or "web")[:20]
    tid = ws.query_params.get("tid") or ""
    if tid and not TID_RE.match(tid):
        tid = ""
    if tid:
        _t = q("SELECT * FROM transfers WHERE id=?", (tid,), one=True)
        if not _t or not unlocked(_t, ws.cookies) or (CLAMD and _t["scan"] == "infected") or not device_ok(_t, ws) or _t["max_dl"]:
            tid = ""   # 비밀번호를 풀지 않았거나, 받기 횟수를 세야 하는 전송은 기기끼리 직접 보내지 않음
    # 주변 기기 목록에는 카카오 닉네임을 쓰지 않음 (같은 통신사 공인 IP 를 쓰는 낯선 사람에게 이름이 보이지 않게)
    fmt_, adj_, noun_ = ALIAS_WORDS.get(req_lang(ws), ALIAS_WORDS["en"])
    alias = fmt_.format(a=secrets.choice(adj_), n=secrets.choice(noun_))
    peer = {"id": pid, "ws": ws, "alias": alias, "device": dev, "canSend": bool(u), "tid": tid,
            "owner": u["kakao_id"] if u else None, "room": room}
    _rooms.setdefault(room, {})[pid] = peer
    _peers[pid] = peer
    await ws.send_text(json.dumps({"type": "hello", "id": pid, "alias": alias}))
    await _broadcast_peers(room)
    if tid:  # 번호로 들어온 받는 사람 → 그 전송을 올리는 중인 보낸 사람에게 알림 (망이 달라도: 테더링·IPv4/IPv6 혼재)
        for o in list(_peers.values()):
            if o.get("sending") == tid and o is not peer:
                await _send(o, {"type": "waiting", "peer": pid, "tid": tid, "near": o["room"] == room})
    try:
        while True:
            raw = await ws.receive_text()
            if len(raw) > 64 * 1024:
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            typ = msg.get("type")
            if typ == "ping":
                await ws.send_text('{"type":"pong"}')
                continue
            if typ == "watch":          # 보낸 사람이 지금 업로드 중인 전송 id 등록
                t = msg.get("tid", "")
                if u and TID_RE.match(t):
                    row = q("SELECT owner FROM transfers WHERE id=?", (t,), one=True)
                    if row and row["owner"] == u["kakao_id"]:
                        peer["sending"] = t
                        _watchers.setdefault(t, set()).add(ws)
                        # 이미 이 전송을 기다리는 받는 사람이 있으면 알림 (망과 무관)
                        for o in list(_peers.values()):
                            if o["tid"] == t:
                                await ws.send_text(json.dumps({"type": "waiting", "peer": o["id"], "tid": t, "near": o["room"] == room}))
                continue
            to = _peers.get(msg.get("to", ""))
            if not to:
                continue
            linked = bool((peer.get("sending") and peer["sending"] == to["tid"]) or (peer["tid"] and peer["tid"] == to.get("sending")))
            if not linked and (to["room"] != room or not room_open(room)):
                continue        # 같은 전송으로 이어지지 않았으면 '열린' 같은 망 안에서만 신호 전달
            # 파일 전송 요청은 로그인한 사용자만 (업로드 정책과 동일)
            if typ == "request" and not peer["canSend"]:
                await ws.send_text(json.dumps({"type": "error", "message": "보내려면 카카오 로그인이 필요합니다."}))
                continue
            if typ in ("request", "accept", "decline", "cancel", "offer", "answer", "ice", "done"):
                msg["from"] = pid
                msg["alias"] = peer["alias"]
                await _send(to, msg)        # 상대 연결이 끊겼어도 내 연결은 유지
    except WebSocketDisconnect:
        pass
    except Exception as e:  # noqa
        print("ws error:", e)
    finally:
        _rooms.get(room, {}).pop(pid, None)
        _peers.pop(pid, None)
        for t_, set_ in list(_watchers.items()):
            set_.discard(ws)
            if not set_:
                _watchers.pop(t_, None)
        if room in _rooms and not _rooms[room]:
            del _rooms[room]
        await _broadcast_peers(room)


_SELF_ORIGIN = f"{urllib.parse.urlsplit(BASE_URL).scheme}://{urllib.parse.urlsplit(BASE_URL).netloc}"


def _cross_site(request: Request) -> bool:
    """변경 요청(POST/PUT/PATCH/DELETE)이 다른 사이트에서 왔는지. 브라우저가 붙이는 Origin·Sec-Fetch-Site 로 판단"""
    if request.headers.get("sec-fetch-site", "") == "cross-site":
        return True
    origin = request.headers.get("origin")
    if not origin or origin == "null":
        return False
    host = request.headers.get("host", "")
    return origin != _SELF_ORIGIN and urllib.parse.urlsplit(origin).netloc != host


class _Gone(Exception):
    """받는 쪽이 중간에 끊음"""


class SecurityHeaders:
    """보안 헤더 + 끊긴 연결 감지. BaseHTTPMiddleware 는 스트림 중간의 오류를 정상 종료처럼 끝내고, 받는 사람이 끊어도
    '다 보냄'으로 처리해서 순수 ASGI 로 만듦 → 잘린 파일은 받기 실패로 보이고, 끊은 사람은 '다 받음'으로 기록되지 않음"""

    def __init__(self, app_):
        self.app = app_

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        if request.method in ("POST", "PUT", "PATCH", "DELETE") and _cross_site(request):
            r = JSONResponse({"detail": tr_detail(req_lang(request), "다른 사이트에서 온 요청은 처리하지 않아요.")}, status_code=403)
            return await r(scope, receive, send)
        nonce = secrets.token_urlsafe(18)
        scope.setdefault("state", {})["csp_nonce"] = nonce
        watch = request.method == "GET" and scope["path"].startswith("/d/")
        gone, over = asyncio.Event(), [False]
        scope["sp_gone"] = gone

        async def send2(msg):
            if msg["type"] == "http.response.start":
                _secure_headers(MutableHeaders(raw=msg.setdefault("headers", [])), nonce)
            elif watch and gone.is_set():
                raise _Gone()
            if msg["type"] == "http.response.body" and not msg.get("more_body"):
                over[0] = True               # 마지막 조각: 이 뒤의 연결 종료는 정상
            await send(msg)
        if not watch:
            return await self.app(scope, receive, send2)
        first = [True]

        async def receive2():
            if first[0]:
                first[0] = False
                return {"type": "http.request", "body": b"", "more_body": False}
            await gone.wait()
            return {"type": "http.disconnect"}

        async def listen():
            while (await receive())["type"] != "http.disconnect":
                pass
            if not over[0]:
                gone.set()
        lt = asyncio.create_task(listen())
        try:
            await self.app(scope, receive2, send2)
        except _Gone:
            pass
        finally:
            lt.cancel()


def _secure_headers(h, nonce):
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("Referrer-Policy", "same-origin")
    h.setdefault("X-Frame-Options", "SAMEORIGIN")                     # 다른 사이트가 화면을 몰래 끼워 넣지 못하게 (클릭재킹)
    csp = h.get("content-security-policy")
    pol = "frame-ancestors 'self'; base-uri 'self'; object-src 'none'"
    if not csp and h.get("content-type", "").startswith("text/html"):
        # 스크립트는 nonce 가 붙은 것만 (인라인 주입·외부 주입 차단). 'strict-dynamic' 으로 그 스크립트가 불러오는
        # 카카오 SDK·애드센스는 허용. 'self' https: 는 strict-dynamic 을 모르는 옛 브라우저(iOS 15.0~15.3)용 대체 규칙
        pol = (f"script-src 'nonce-{nonce}' 'strict-dynamic' 'self' https:; script-src-attr 'none'; "
               "worker-src 'self'; manifest-src 'self'; form-action 'self'; " + pol)
    h["Content-Security-Policy"] = (csp + "; " if csp else "") + pol
    h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=(), usb=()")
    h.setdefault("Cross-Origin-Opener-Policy", "same-origin-allow-popups")   # 카카오 공유·광고 새 창은 허용
    if BASE_URL.startswith("https://"):
        h.setdefault("Strict-Transport-Security", "max-age=31536000")


@app.get("/{pin}")
def pin_link(pin: str, req: Request):
    """QR 스캔용: s.withpic.app/123456 → 받기 화면으로 바로 이동"""
    if not PIN_RE.match(pin):
        raise HTTPException(404)
    try:
        bot_gate(req, "redeem")
    except HTTPException as e:   # 사람 확인이 필요하면 받기 화면에서 확인 뒤 이 번호로 이어서
        return RedirectResponse(f"/?p={pin}" if e.status_code == 428 else "/?e=bot", status_code=302)
    try:
        tid = redeem_pin(pin, ip_of(req.headers, req.client))
    except HTTPException as e:
        return RedirectResponse("/?e=" + ("limit" if e.status_code == 429 else "pin"), status_code=302)
    return RedirectResponse(f"/r/{tid}", status_code=302)


# ---------------------------------------------------------------- 응답 압축 (화면·스크립트·JSON 만)
# 파일 내려받기(/d)·미리보기(/p)·썸네일(/t)은 이미 압축된 데이터이거나 Range 이어받기가 필요해서 제외
from starlette.middleware.gzip import GZipMiddleware  # noqa: E402

_GZ_SKIP = ("/d/", "/p/", "/t/", "/ws", "/metrics")


class SelectiveGZip:
    def __init__(self, app_):
        self.plain, self.gz = app_, GZipMiddleware(app_, minimum_size=800, compresslevel=6)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "") if scope["type"] == "http" else ""
        if scope["type"] != "http" or path.startswith(_GZ_SKIP) or path.endswith((".png", ".jpg", ".zip", ".webp")):
            return await self.plain(scope, receive, send)
        return await self.gz(scope, receive, send)


app.add_middleware(SecurityHeaders)
app.add_middleware(SelectiveGZip)
