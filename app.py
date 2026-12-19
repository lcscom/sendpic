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
import base64
import hashlib
import hmac
import io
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
import urllib.request
import zipfile
from pathlib import Path

import segno
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from fastapi.responses import (FileResponse, HTMLResponse, JSONResponse, RedirectResponse,
                               Response, StreamingResponse)

# ---------------------------------------------------------------- 설정 (/etc/sendpic.env)
E = os.environ.get
DATA_DIR = Path(E("SENDPIC_DATA", "/var/lib/sendpic"))
BASE_URL = E("SENDPIC_BASE_URL", "https://s.withpic.app").rstrip("/")
SECRET = (E("SENDPIC_SECRET") or secrets.token_hex(32)).encode()
KAKAO_KEY = E("KAKAO_REST_API_KEY", "")
KAKAO_SECRET = E("KAKAO_CLIENT_SECRET", "")
KAKAO_JS_KEY = E("KAKAO_JS_KEY", "")                       # 카카오톡 공유 버튼용 (선택)
ADMIN_IDS = {x.strip() for x in E("SENDPIC_ADMIN_KAKAO_IDS", "").split(",") if x.strip()}
USER_QUOTA = int(float(E("SENDPIC_USER_QUOTA_GB", "30")) * 1024**3)   # 사용자별 보관 용량 한도
CLAMD = E("SENDPIC_CLAMD", "")                 # 바이러스 검사(선택): /run/clamav/clamd.ctl 또는 127.0.0.1:3310
SCAN_STRICT = E("SENDPIC_SCAN_STRICT", "") == "1"   # 1이면 검사 실패(크기 초과 등)도 받기 차단
METRICS_TOKEN = E("SENDPIC_METRICS_TOKEN", "")
ALLOWED_IDS = {x.strip() for x in E("SENDPIC_ALLOWED_KAKAO_IDS", "").split(",") if x.strip()}
TTL_SEC = int(float(E("SENDPIC_TTL_DAYS", "7")) * 86400)
PIN_TTL = int(E("SENDPIC_PIN_SECONDS", "30"))
MAX_TRANSFER = int(float(E("SENDPIC_MAX_GB", "10")) * 1024**3)
MAX_FILES = int(E("SENDPIC_MAX_FILES", "200"))
MIN_FREE = int(float(E("SENDPIC_MIN_FREE_GB", "5")) * 1024**3)
DEV_INSECURE = E("SENDPIC_DEV", "") == "1"   # 로컬 테스트용(카카오 없이 로그인)
SESSION_SEC = 30 * 86400
CHUNK_SIZE = int(float(E("SENDPIC_CHUNK_MB", "8")) * 1024 * 1024)  # 병렬 업로드 조각 기본값
CHUNK_MIN, CHUNK_LIMIT = 1024 * 1024, 64 * 1024 * 1024            # 파일별 조각 크기 허용 범위 (Cloudflare 100MB 제한 이하)
FOLLOW_IDLE_SEC = 600                 # 올라오는 대로 받기: 이 시간 동안 새 데이터가 없으면 끊음
STALE_UPLOAD_SEC = 24 * 3600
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
                         ("transfers", "scan_detail", "TEXT")):
    if _col not in [r[1] for r in _db.execute(f"PRAGMA table_info({_tbl})").fetchall()]:
        _db.execute(f"ALTER TABLE {_tbl} ADD COLUMN {_col} {_ddl}")


def q(sql, args=(), one=False):
    with _lock:
        rows = _db.execute(sql, args).fetchall()
    return (rows[0] if rows else None) if one else rows


def insert(sql, args):
    with _lock:
        return _db.execute(sql, args).lastrowid


@asynccontextmanager
async def lifespan(_app):
    async def loop():
        while True:
            try:
                cleanup()
            except Exception as e:  # noqa
                print("cleanup error:", e)
            await asyncio.sleep(300)
    task = asyncio.create_task(loop())
    yield
    task.cancel()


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
    if len(lst) >= FAIL_LIMIT:
        level += 1
        lock = min(86400, FAIL_WINDOW * 2 ** (level - 1))
        _locks[ip] = (now + lock, level)
        _fails[ip] = []
        raise HTTPException(429, f"번호를 너무 많이 틀렸어요. {lock // 60}분 뒤에 다시 넣으세요.",
                            headers={"Retry-After": str(lock)})


def record_fail(ip):
    _fails.setdefault(ip, []).append(time.time())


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


def thumb_path(fid) -> Path:
    return FILES_DIR / f"{fid}.thumb.jpg"


def delete_transfer(tid):
    for f in q("SELECT id FROM files WHERE tid=?", (tid,)):
        for pth in (fpath(f["id"]), thumb_path(f["id"])):
            try:
                pth.unlink()
            except FileNotFoundError:
                pass
    q("DELETE FROM events WHERE tid=?", (tid,))
    q("DELETE FROM chunks WHERE fid IN (SELECT id FROM files WHERE tid=?)", (tid,))
    q("DELETE FROM files WHERE tid=?", (tid,))
    q("DELETE FROM pins WHERE tid=?", (tid,))
    q("DELETE FROM transfers WHERE id=?", (tid,))


def cleanup():
    now = int(time.time())
    for t in q("SELECT id FROM transfers WHERE expires<? OR (status='uploading' AND created<?)",
               (now, now - STALE_UPLOAD_SEC)):
        delete_transfer(t["id"])
    for t in q("""SELECT t.id FROM transfers t WHERE t.max_dl>0 AND t.status='ready'
                  AND NOT EXISTS(SELECT 1 FROM files f WHERE f.tid=t.id AND f.downloads<t.max_dl)"""):
        delete_transfer(t["id"])
    q("DELETE FROM pins WHERE expires<?", (now,))
    for k in [k for k, v in _locks.items() if v[0] < now - 86400]:
        del _locks[k]   # 하루 동안 조용하면 단계 초기화
    for k in list(_fails):
        _fails[k] = [x for x in _fails[k] if now - x < FAIL_WINDOW]
        if not _fails[k]:
            del _fails[k]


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


def unlocked(t, cookies) -> bool:
    if not t["pw_hash"]:
        return True
    return read_cookie(cookies.get("spu_" + t["id"], "")) == t["id"]


def gate(t, req: Request, want_ready=False):
    """받기 공통 검사: 비밀번호 해제 여부 + 바이러스 검사 결과"""
    if not unlocked(t, req.cookies):
        raise HTTPException(401, "비밀번호를 넣어야 받을 수 있어요.")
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
        record_fail(ip)
        raise HTTPException(404, "인증번호가 틀렸거나 만료되었습니다.")
    live_transfer(row["tid"])
    return row["tid"]


# ---------------------------------------------------------------- 페이지
def _ver():
    return str(int(max((STATIC_DIR / n).stat().st_mtime for n in ("app.js", "app.css"))))


def _esc(v):
    return (str(v).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;"))


def page(tid=None):
    html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
    cfg = json.dumps({"base": BASE_URL, "pinTtl": PIN_TTL, "ttlDays": round(TTL_SEC / 86400), "kakaoJs": KAKAO_JS_KEY})
    # 카카오톡·메신저에 링크를 붙였을 때 보이는 카드 (파일 이름은 노출하지 않고 개수만)
    title, desc, url = "SendPic", "파일을 올리면 6자리 번호로 바로 받는 파일 전송", BASE_URL + "/"
    t = q("SELECT * FROM transfers WHERE id=? AND expires>?", (tid, int(time.time())), one=True) if tid and TID_RE.match(tid) else None
    if t:
        owner = q("SELECT nickname FROM users WHERE kakao_id=?", (t["owner"],), one=True)
        who = (owner["nickname"] + "님이 보낸 ") if owner else ""
        n = q("SELECT COUNT(*) c FROM files WHERE tid=?", (tid,), one=True)["c"]
        title = f"{who}{'텍스트' if t['kind'] == 'text' else f'파일 {n}개'}"
        desc = "링크를 누르면 바로 받을 수 있어요. " + time.strftime("%m월 %d일 %H:%M까지", time.localtime(t["expires"]))
        url = f"{BASE_URL}/r/{tid}"
    og = (f'<meta property="og:type" content="website"><meta property="og:site_name" content="SendPic">'
          f'<meta property="og:title" content="{_esc(title)}"><meta property="og:description" content="{_esc(desc)}">'
          f'<meta property="og:url" content="{_esc(url)}"><meta property="og:image" content="{BASE_URL}/static/og.jpg">'
          f'<meta property="og:image:width" content="1200"><meta property="og:image:height" content="630">'
          f'<meta name="twitter:card" content="summary_large_image">')
    html = html.replace("__CONFIG__", cfg).replace("__V__", _ver()).replace("<!--OG-->", og)
    return nocache(HTMLResponse(html))


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/")
def index():
    return page()


@app.get("/r/{tid}")
def receive_page(tid: str):
    return page(tid)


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


@app.get("/healthz")
def health():
    return {"ok": True}


# ---------------------------------------------------------------- 카카오 로그인
@app.get("/auth/kakao/login")
def kakao_login():
    if DEV_INSECURE and not KAKAO_KEY:
        return _login_done("dev-user", "테스트 사용자", "")
    if not KAKAO_KEY:
        raise HTTPException(500, "KAKAO_REST_API_KEY 미설정")
    state = secrets.token_urlsafe(16)
    url = "https://kauth.kakao.com/oauth/authorize?" + urllib.parse.urlencode(
        {"client_id": KAKAO_KEY, "redirect_uri": REDIRECT_URI, "response_type": "code", "state": state})
    resp = RedirectResponse(url, status_code=302)
    set_cookie(resp, "sp_state", make_cookie(state, 600), 600)
    return resp


def _http_json(url, data=None, headers=None):
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    r = urllib.request.Request(url, data=body, headers=headers or {})
    with urllib.request.urlopen(r, timeout=10) as resp:
        return json.loads(resp.read().decode())


def _login_done(kid, nickname, image):
    now = int(time.time())
    q("""INSERT INTO users(kakao_id,nickname,image,created,last_login) VALUES(?,?,?,?,?)
         ON CONFLICT(kakao_id) DO UPDATE SET nickname=excluded.nickname, image=excluded.image,
         last_login=excluded.last_login""", (kid, nickname, image, now, now))
    resp = RedirectResponse("/", status_code=302)
    set_cookie(resp, "sp_sess", make_cookie(kid, SESSION_SEC), SESSION_SEC)
    resp.delete_cookie("sp_state", path="/")
    return resp


@app.get("/auth/kakao/callback")
def kakao_callback(req: Request, code: str = "", state: str = "", error: str = ""):
    if error or not code or not state or read_cookie(req.cookies.get("sp_state", "")) != state:
        return RedirectResponse("/?e=login", status_code=302)
    try:
        data = {"grant_type": "authorization_code", "client_id": KAKAO_KEY,
                "redirect_uri": REDIRECT_URI, "code": code}
        if KAKAO_SECRET:
            data["client_secret"] = KAKAO_SECRET
        tok = _http_json("https://kauth.kakao.com/oauth/token", data,
                         {"Content-Type": "application/x-www-form-urlencoded;charset=utf-8"})
        me = _http_json("https://kapi.kakao.com/v2/user/me",
                        headers={"Authorization": "Bearer " + tok["access_token"]})
    except Exception as e:  # noqa
        print("kakao error:", e)
        return RedirectResponse("/?e=login", status_code=302)
    kid = str(me["id"])
    if ALLOWED_IDS and kid not in ALLOWED_IDS:
        print("blocked kakao id:", kid)
        return RedirectResponse("/?e=denied", status_code=302)
    prof = (me.get("kakao_account") or {}).get("profile") or {}
    return _login_done(kid, prof.get("nickname") or "카카오 사용자", prof.get("thumbnail_image_url") or "")


@app.post("/auth/logout")
def logout():
    resp = JSONResponse({"ok": True})
    resp.delete_cookie("sp_sess", path="/")
    return resp


@app.get("/api/me")
def me(req: Request):
    u = user_from_cookies(req.cookies)
    return nocache(JSONResponse({"user": dict(nickname=u["nickname"], image=u["image"], admin=is_admin(u)) if u else None}))


def is_admin(u):
    return bool(u) and (u["kakao_id"] in ADMIN_IDS or (DEV_INSECURE and u["kakao_id"] == "dev-user"))


# ---------------------------------------------------------------- 보내기 (로그인 필요)
@app.post("/api/transfers")
async def create_transfer(req: Request):
    u = require_user(req)
    body = await req.json()
    if body.get("text") is not None:
        return create_text(u, body)
    files = body.get("files") or []
    if not files or len(files) > MAX_FILES:
        raise HTTPException(400, f"파일은 1~{MAX_FILES}개까지 보낼 수 있습니다.")
    total = check_space(u, files)
    ttl = max(600, min(int(body.get("ttl") or TTL_SEC), TTL_SEC))
    max_dl = max(0, min(int(body.get("max_downloads") or 0), 100))
    pw_hash, pw_salt = password_of(body)
    now = int(time.time())
    tid = secrets.token_urlsafe(16)
    q("INSERT INTO transfers(id,owner,created,expires,status,total,max_dl,pw_hash,pw_salt) VALUES(?,?,?,?,?,?,?,?,?)",
      (tid, u["kakao_id"], now, now + ttl, "uploading", total, max_dl, pw_hash, pw_salt))
    out = insert_files(tid, files)
    res = {"id": tid, "link": f"{BASE_URL}/r/{tid}", "expires": now + ttl, "locked": bool(pw_hash),
           "max_downloads": max_dl, "chunk_size": CHUNK_SIZE, "files": out}
    res.update(issue_pin(tid))
    return res


def password_of(body):
    pw = str(body.get("password") or "")
    if not pw:
        return None, None
    if not 4 <= len(pw) <= 64:
        raise HTTPException(400, "비밀번호는 4~64자로 정하세요.")
    return hash_pw(pw)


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
    used = q("SELECT COALESCE(SUM(total),0) s FROM transfers WHERE owner=? AND expires>?",
             (u["kakao_id"], int(time.time())), one=True)["s"]
    if used + total > USER_QUOTA:
        raise HTTPException(413, f"보관 용량 한도({USER_QUOTA / 1024**3:g}GB)를 넘어요. 지금 {used / 1024**3:.1f}GB 사용 중이에요. "
                                 "내 전송에서 다 받은 전송을 지우세요.")
    if shutil.disk_usage(FILES_DIR).free - total < MIN_FREE:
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
    files = (await req.json()).get("files") or []
    if len(files) + q("SELECT COUNT(*) c FROM files WHERE tid=?", (tid,), one=True)["c"] > MAX_FILES:
        raise HTTPException(400, f"전송 1건에는 파일을 {MAX_FILES}개까지 담을 수 있어요.")
    total = check_space(u, files)
    q("UPDATE transfers SET total=total+?, status='uploading', scan=? WHERE id=?", (total, "", tid))
    out = insert_files(tid, files)
    res = {"id": tid, "link": f"{BASE_URL}/r/{tid}", "expires": t["expires"], "locked": bool(t["pw_hash"]),
           "max_downloads": t["max_dl"], "chunk_size": CHUNK_SIZE, "files": out, "added": True}
    res.update(issue_pin(tid))
    return res


TEXT_MAX = 100_000


def create_text(u, body):
    """텍스트·링크 보내기 (airbridge의 클립보드 공유를 번호 방식으로)"""
    text = str(body.get("text") or "")
    if not text.strip():
        raise HTTPException(400, "보낼 내용을 입력하세요.")
    if len(text) > TEXT_MAX:
        raise HTTPException(413, f"텍스트는 {TEXT_MAX:,}자까지 보낼 수 있습니다.")
    ttl = max(600, min(int(body.get("ttl") or TTL_SEC), TTL_SEC))
    max_dl = max(0, min(int(body.get("max_downloads") or 0), 100))
    now = int(time.time())
    tid = secrets.token_urlsafe(16)
    pw_hash, pw_salt = password_of(body)
    q("INSERT INTO transfers(id,owner,created,expires,status,total,max_dl,kind,text,pw_hash,pw_salt,scan) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
      (tid, u["kakao_id"], now, now + ttl, "ready", len(text.encode()), max_dl, "text", text, pw_hash, pw_salt,
       "clean" if CLAMD else ""))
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
    fps = sorted(str(x) for x in ((await req.json()).get("fps") or []))
    if not fps or "" in fps:
        return {"found": False}
    now = int(time.time())
    for t in q("SELECT * FROM transfers WHERE owner=? AND status='uploading' AND kind='files' AND expires>? "
               "ORDER BY created DESC LIMIT 20", (u["kakao_id"], now)):
        fs = q("SELECT * FROM files WHERE tid=? ORDER BY id", (t["id"],))
        if sorted(f["fp"] for f in fs) != fps:
            continue
        q("UPDATE transfers SET created=? WHERE id=?", (now, t["id"]))   # 미완료 정리 시계 다시 시작
        out = [{"id": f["id"], "fp": f["fp"], "chunk_size": f["chunk_size"] or CHUNK_SIZE,
                "chunks": [r["idx"] for r in q("SELECT idx FROM chunks WHERE fid=?", (f["id"],))]} for f in fs]
        res = {"found": True, "id": t["id"], "link": f"{BASE_URL}/r/{t['id']}", "expires": t["expires"],
               "received": sum(f["received"] for f in fs), "total": t["total"], "files": out}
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
        f = _db.execute("SELECT size, chunk_size, contig FROM files WHERE id=?", (fid,)).fetchone()
        cs = f["chunk_size"] or CHUNK_SIZE
        idx = f["contig"] // cs
        have = {r[0] for r in _db.execute("SELECT idx FROM chunks WHERE fid=? AND idx>=?", (fid, idx))}
        while idx in have:
            idx += 1
        contig = min(f["size"], idx * cs)
        rec = _db.execute("SELECT COALESCE(SUM(len),0) FROM chunks WHERE fid=?", (fid,)).fetchone()[0]
        _db.execute("UPDATE files SET contig=?, received=? WHERE id=?", (contig, rec, fid))
    return rec, contig


@app.put("/api/transfers/{tid}/files/{fid}/chunks/{idx}")
async def put_chunk(tid: str, fid: int, idx: int, req: Request):
    """여러 조각을 동시에 받는다 (S3 multipart / tus concatenation 방식). 같은 조각 재전송은 덮어쓰기."""
    owned(tid, require_user(req))
    f = q("SELECT * FROM files WHERE id=? AND tid=?", (fid, tid), one=True)
    if not f:
        raise HTTPException(404, "파일을 찾을 수 없습니다.")
    cs = f["chunk_size"] or CHUNK_SIZE
    count = max(1, -(-f["size"] // cs))
    if idx < 0 or idx >= count:
        raise HTTPException(400, "잘못된 조각 번호")
    expect = min(cs, f["size"] - idx * cs)
    body = bytearray()
    async for part in req.stream():
        body += part
        if len(body) > expect:
            raise HTTPException(413, "조각 크기 초과")
    if len(body) != expect:
        raise HTTPException(400, f"조각 크기가 맞지 않습니다 ({len(body)}/{expect})")
    await asyncio.to_thread(_pwrite, fpath(fid), body, idx * cs)   # 디스크 쓰기는 별도 스레드 → 동시 요청이 서로 막지 않음
    q("INSERT OR REPLACE INTO chunks(fid,idx,len) VALUES(?,?,?)", (fid, idx, expect))
    rec, contig = _advance(fid)
    return {"received": rec, "contig": contig}


@app.get("/api/transfers/{tid}/files/{fid}/chunks")
def list_chunks(tid: str, fid: int, req: Request):
    """이미 받은 조각 번호 (재시도·이어 올리기용)"""
    owned(tid, require_user(req))
    return {"chunks": [r["idx"] for r in q("SELECT idx FROM chunks WHERE fid=? ORDER BY idx", (fid,))]}


@app.post("/api/transfers/{tid}/complete")
async def complete(tid: str, req: Request):
    owned(tid, require_user(req))
    if q("SELECT id FROM files WHERE tid=? AND contig<>size", (tid,)):
        raise HTTPException(400, "아직 업로드되지 않은 파일이 있습니다.")
    q("UPDATE transfers SET status='ready' WHERE id=?", (tid,))
    if CLAMD:
        q("UPDATE transfers SET scan='pending', scan_detail=NULL WHERE id=?", (tid,))
        task = asyncio.create_task(scan_transfer(tid))
        _bg_tasks.add(task)                      # 참조를 붙잡아 두어 작업이 중간에 사라지지 않게
        task.add_done_callback(_bg_tasks.discard)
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


async def scan_transfer(tid):
    result, detail = "clean", []
    for f in q("SELECT id, name FROM files WHERE tid=? ORDER BY id", (tid,)):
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


@app.delete("/api/transfers/{tid}")
def remove(tid: str, req: Request):
    owned(tid, require_user(req))
    delete_transfer(tid)
    return {"ok": True}


@app.get("/api/my")
def my(req: Request):
    u = require_user(req)
    out = []
    for t in q("SELECT * FROM transfers WHERE owner=? AND expires>=? ORDER BY created DESC LIMIT 50",
               (u["kakao_id"], int(time.time()))):
        fs = q("SELECT name,size,downloads FROM files WHERE tid=? ORDER BY id", (t["id"],))
        last = q("SELECT at, device FROM events WHERE tid=? AND state='done' ORDER BY id DESC LIMIT 1", (t["id"],), one=True)
        out.append({"id": t["id"], "status": t["status"], "created": t["created"], "expires": t["expires"], "kind": t["kind"],
                    "last_at": last["at"] if last else None, "last_device": last["device"] if last else None,
                    "total": t["total"], "max_downloads": t["max_dl"], "count": len(fs),
                    "first": fs[0]["name"] if fs else "", "downloads": max([f["downloads"] for f in fs] or [0])})
    return nocache(JSONResponse({"items": out}))


# ---------------------------------------------------------------- 받기 (로그인 불필요)
@app.post("/api/redeem")
async def redeem(req: Request):
    body = await req.json()
    return {"id": redeem_pin(str(body.get("pin", "")).strip(), ip_of(req.headers, req.client))}


@app.get("/api/r/{tid}")
def info(tid: str, req: Request):
    t = live_transfer(tid)
    m = t["max_dl"]
    owner = q("SELECT nickname FROM users WHERE kakao_id=?", (t["owner"],), one=True)
    if not unlocked(t, req.cookies):   # 비밀번호 전: 파일 이름·크기는 보여주지 않음
        return nocache(JSONResponse({"id": tid, "kind": t["kind"], "locked": True, "expires": t["expires"],
                                     "sender": owner["nickname"] if owner else "",
                                     "count": q("SELECT COUNT(*) c FROM files WHERE tid=?", (tid,), one=True)["c"]}))
    files = [dict(id=f["id"], name=f["name"], path=f["path"], size=f["size"], received=f["received"],
                  contig=f["contig"], left=(max(0, m - f["downloads"]) if m else None),
                  preview=(not m and t["kind"] == "files" and preview_type(f["name"]) or None),
                  thumb=bool(not m and t["kind"] == "files" and f["name"].rsplit(".", 1)[-1].lower() in THUMB_EXT))
             for f in q("SELECT * FROM files WHERE tid=? ORDER BY id", (tid,))]
    return nocache(JSONResponse({"id": tid, "kind": t["kind"], "status": t["status"], "expires": t["expires"], "total": t["total"],
                                 "max_downloads": m, "sender": owner["nickname"] if owner else "", "locked": False,
                                 "protected": bool(t["pw_hash"]), "scan": t["scan"] if CLAMD else None,
                                 "scan_detail": t["scan_detail"] if CLAMD and t["scan"] == "infected" else None,
                                 "files": files}))


@app.post("/api/r/{tid}/unlock")
async def unlock(tid: str, req: Request):
    t = live_transfer(tid)
    if not t["pw_hash"]:
        return {"ok": True}
    ip = ip_of(req.headers, req.client)
    check_blocked(ip)                                       # 번호와 같은 점진적 잠금 적용
    pw = str((await req.json()).get("password") or "")
    h, _ = await asyncio.to_thread(hash_pw, pw, t["pw_salt"])
    if not hmac.compare_digest(h, t["pw_hash"]):
        record_fail(ip)
        raise HTTPException(403, "비밀번호가 맞지 않아요.")
    resp = JSONResponse({"ok": True})
    ttl = max(60, t["expires"] - int(time.time()))
    set_cookie(resp, "spu_" + tid, make_cookie(tid, ttl), ttl)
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
    for ws in list(_watchers.get(tid, ())):
        try:
            await ws.send_text(json.dumps(payload))
        except Exception:
            _watchers.get(tid, set()).discard(ws)


async def log_event(tid, fid, kind, name, req_meta, state):
    device, who = req_meta
    now = int(time.time())
    q("INSERT INTO events(tid,fid,kind,name,device,who,state,at) VALUES(?,?,?,?,?,?,?,?)",
      (tid, fid, kind, name, device, who, state, now))
    await notify(tid, {"type": "dl", "tid": tid, "kind": kind, "name": name, "device": device, "state": state, "at": now})


def meta_of(req: Request):
    return device_of(req.headers.get("user-agent", "")), who_of(req)


@app.get("/api/transfers/{tid}/events")
def events(tid: str, req: Request):
    owned(tid, require_user(req))
    rows = q("SELECT kind,name,device,state,at FROM events WHERE tid=? ORDER BY id DESC LIMIT 200", (tid,))
    return nocache(JSONResponse({"events": [dict(r) for r in rows]}))


@app.post("/api/transfers/{tid}/extend")
def extend(tid: str, req: Request):
    """보관 기간을 지금부터 최대 기간(기본 7일)으로 다시 늘림"""
    t = owned(tid, require_user(req))
    new = max(t["expires"], int(time.time()) + TTL_SEC)
    q("UPDATE transfers SET expires=? WHERE id=?", (new, tid))
    return {"expires": new}


@app.post("/api/r/{tid}/text")
async def open_text(tid: str, req: Request):
    t = live_transfer(tid)
    gate(t, req)
    if t["kind"] != "text":
        raise HTTPException(404)
    f = q("SELECT * FROM files WHERE tid=?", (tid,), one=True)
    if t["max_dl"] and f["downloads"] >= t["max_dl"]:
        raise HTTPException(410, "열람 가능 횟수를 모두 사용했습니다.")
    q("UPDATE files SET downloads=downloads+1 WHERE id=?", (f["id"],))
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
    if t["max_dl"]:
        raise HTTPException(403, "받기 횟수가 정해진 파일은 미리 볼 수 없어요.")   # 미리보기로 횟수 제한 우회 방지
    f = q("SELECT * FROM files WHERE id=? AND tid=?", (fid, tid), one=True)
    kind = f and preview_type(f["name"])
    if not kind:
        raise HTTPException(404)
    if f["contig"] < f["size"]:
        raise HTTPException(409, "아직 올라오는 중이에요.")
    ext = f["name"].rsplit(".", 1)[-1].lower()
    resp = FileResponse(fpath(fid), media_type=PREVIEW[kind][ext], content_disposition_type="inline",
                        filename=f["name"])
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "private, max-age=300"
    if kind != "pdf":   # 브라우저 내장 PDF 뷰어는 sandbox에서 막히므로 PDF만 제외
        resp.headers["Content-Security-Policy"] = "sandbox; default-src 'none'; img-src 'self'; media-src 'self'; style-src 'unsafe-inline'"
    return resp


THUMB_EXT = {"jpg", "jpeg", "png", "gif", "webp", "bmp"}


def _make_thumb(src, dst):
    from PIL import Image, ImageOps
    Image.MAX_IMAGE_PIXELS = 80_000_000          # 압축 폭탄 방지
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im)         # 휴대폰 사진 회전 정보 반영
        im.thumbnail((240, 240))
        if im.mode not in ("RGB", "L"):
            bg = Image.new("RGB", im.size, (255, 255, 255))
            bg.paste(im, mask=im.convert("RGBA").split()[-1])
            im = bg
        tmp = dst.with_suffix(".tmp")
        im.convert("RGB").save(tmp, "JPEG", quality=78, optimize=False)
        os.replace(tmp, dst)


@app.get("/t/{tid}/{fid}")
async def thumbnail(tid: str, fid: int, req: Request):
    """사진 목록용 작은 썸네일 (서버에서 240px로 줄여 저장, 데이터 절약)"""
    t = live_transfer(tid)
    if not unlocked(t, req.cookies) or (CLAMD and t["scan"] == "infected"):
        raise HTTPException(403)
    if t["max_dl"]:
        raise HTTPException(403)
    f = q("SELECT * FROM files WHERE id=? AND tid=?", (fid, tid), one=True)
    if not f or f["name"].rsplit(".", 1)[-1].lower() not in THUMB_EXT or f["size"] > 60 * 1024 * 1024:
        raise HTTPException(404)
    if f["contig"] < f["size"]:
        raise HTTPException(409)
    dst = thumb_path(fid)
    if not dst.exists():
        try:
            await asyncio.to_thread(_make_thumb, fpath(fid), dst)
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


async def _follow(fid, start=0, piece=1 << 20):
    """파일을 앞에서부터 읽되, 아직 안 올라온 부분은 올라올 때까지 기다리며 흘려보낸다."""
    pos, idle_since = start, time.time()
    while True:
        f = q("SELECT size, contig FROM files WHERE id=?", (fid,), one=True)
        if not f:
            return                                   # 전송 삭제됨
        if pos >= f["size"]:
            return
        if f["contig"] > pos:
            n = min(piece, f["contig"] - pos)
            data = await asyncio.to_thread(_pread, fpath(fid), pos, n)
            pos += len(data)
            idle_since = time.time()
            yield data
            continue
        if time.time() - idle_since > FOLLOW_IDLE_SEC:
            return
        await asyncio.sleep(0.25)


def _pread(path, off, n):
    with open(path, "rb") as fh:
        fh.seek(off)
        return fh.read(n)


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
    if t["max_dl"]:   # 횟수를 다 쓴 파일은 ZIP에서도 빼서 제한 우회 방지
        rows = [f for f in rows if f["downloads"] < t["max_dl"]]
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
    if first_request(req):   # 고른 파일만 횟수 차감
        q(f"UPDATE files SET downloads=downloads+1 WHERE id IN ({','.join('?' * len(rows))})",
          tuple(f["id"] for f in rows))
        label = f"ZIP {len(rows)}개" + ("" if len(rows) == len(q("SELECT id FROM files WHERE tid=?", (tid,))) else " (골라 받기)")
        m = meta_of(req)
        await log_event(tid, None, "zip", label, m, "start")
        bg = BackgroundTask(log_event, tid, None, "zip", label, m, "done")   # 스트림을 끝까지 보낸 뒤 실행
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
    first = first_request(req)
    if first and t["max_dl"] and f["downloads"] >= t["max_dl"]:
        raise HTTPException(410, "다운로드 가능 횟수를 모두 사용했습니다.")
    bg = None
    if first:
        q("UPDATE files SET downloads=downloads+1 WHERE id=?", (fid,))
        m = meta_of(req)
        await log_event(tid, fid, "file", f["name"], m, "start")
        bg = BackgroundTask(log_event, tid, fid, "file", f["name"], m, "done")   # 끝까지 보낸 뒤에만 '다 받음'
    if f["contig"] >= f["size"]:   # 다 올라온 파일: Range(이어받기·다운로드 관리자 분할 받기) 지원
        return nocache(FileResponse(fpath(fid), filename=f["name"], media_type="application/octet-stream", background=bg))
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


# ---------------------------------------------------------------- 관리자 (SENDPIC_ADMIN_KAKAO_IDS)
def require_admin(req: Request):
    u = require_user(req)
    if not is_admin(u):
        raise HTTPException(403, "관리자만 볼 수 있어요.")
    return u


@app.get("/admin")
def admin_page():
    html = (STATIC_DIR / "admin.html").read_text(encoding="utf-8").replace("__V__", _ver())
    return nocache(HTMLResponse(html))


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
    return nocache(JSONResponse({
        "disk": {"total": du.total, "used": du.used, "free": du.free},
        "stored": await asyncio.to_thread(_dir_size, FILES_DIR),
        "transfers": row["n"], "transfer_bytes": row["bytes"], "uploading": row["up"] or 0,
        "users": q("SELECT COUNT(*) c FROM users", one=True)["c"], "received_24h": day,
        "online": sum(len(r) for r in _rooms.values()), "quota": USER_QUOTA}))


@app.get("/api/admin/transfers")
def admin_transfers(req: Request):
    require_admin(req)
    rows = q("""SELECT t.*, u.nickname, (SELECT COUNT(*) FROM files f WHERE f.tid=t.id) n,
                       (SELECT COUNT(*) FROM events e WHERE e.tid=t.id AND e.state='done') got
                FROM transfers t LEFT JOIN users u ON u.kakao_id=t.owner WHERE t.expires>? ORDER BY t.created DESC LIMIT 500""",
             (int(time.time()),))
    return nocache(JSONResponse({"items": [{"id": r["id"], "owner": r["nickname"] or r["owner"], "kind": r["kind"],
                                            "status": r["status"], "files": r["n"], "total": r["total"], "created": r["created"],
                                            "expires": r["expires"], "max_dl": r["max_dl"], "received": r["got"],
                                            "locked": bool(r["pw_hash"]), "scan": r["scan"]} for r in rows]}))


@app.delete("/api/admin/transfers/{tid}")
def admin_delete(tid: str, req: Request):
    require_admin(req)
    delete_transfer(tid)
    return {"ok": True}


@app.get("/api/admin/users")
def admin_users(req: Request):
    require_admin(req)
    now = int(time.time())
    rows = q("""SELECT u.*, (SELECT COUNT(*) FROM transfers t WHERE t.owner=u.kakao_id AND t.expires>?) n,
                       (SELECT COALESCE(SUM(total),0) FROM transfers t WHERE t.owner=u.kakao_id AND t.expires>?) bytes
                FROM users u ORDER BY u.last_login DESC LIMIT 500""", (now, now))
    return nocache(JSONResponse({"items": [{"kakao_id": r["kakao_id"], "nickname": r["nickname"], "last_login": r["last_login"],
                                            "transfers": r["n"], "bytes": r["bytes"],
                                            "allowed": (not ALLOWED_IDS) or r["kakao_id"] in ALLOWED_IDS} for r in rows],
                                 "allowlist": bool(ALLOWED_IDS)}))


# ---------------------------------------------------------------- 같은 망 직접 전송 (LocalSend 방식)
# 브라우저는 UDP 멀티캐스트를 못 쓰므로, 같은 공인 IP(IPv6는 /64)를 '같은 망'으로 묶고
# 서버는 WebRTC 시그널링(offer/answer/ice)과 LocalSend식 요청/수락 메시지만 중계한다.
ADJ = ["반짝이는", "용감한", "조용한", "빠른", "상냥한", "푸른", "따뜻한", "씩씩한", "느긋한", "영리한"]
NOUN = ["수달", "고래", "여우", "펭귄", "부엉이", "판다", "다람쥐", "돌고래", "고양이", "토끼"]
_rooms: dict = {}   # room -> {peer_id: peer}


def room_of(ip: str) -> str:
    try:
        a = ipaddress.ip_address(ip)
        if a.version == 6:
            return str(ipaddress.ip_network(f"{ip}/64", strict=False))
        return ip
    except ValueError:
        return ip


async def _broadcast_peers(room):
    peers = _rooms.get(room, {})
    for p in list(peers.values()):
        lst = [dict(id=o["id"], alias=o["alias"], device=o["device"], canSend=o["canSend"])
               for o in peers.values() if o["id"] != p["id"]]
        try:
            await p["ws"].send_text(json.dumps({"type": "peers", "peers": lst}))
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
        if not _t or not unlocked(_t, ws.cookies) or (CLAMD and _t["scan"] == "infected"):
            tid = ""   # 비밀번호를 풀지 않은 받는 사람에게는 직접 전송하지 않음
    alias = f"{secrets.choice(ADJ)} {secrets.choice(NOUN)}"
    if u:
        alias = f"{u['nickname']}의 {dev}"
    peer = {"id": pid, "ws": ws, "alias": alias, "device": dev, "canSend": bool(u), "tid": tid,
            "owner": u["kakao_id"] if u else None}
    _rooms.setdefault(room, {})[pid] = peer
    await ws.send_text(json.dumps({"type": "hello", "id": pid, "alias": alias}))
    await _broadcast_peers(room)
    if tid:  # 인증번호로 들어온 받는 사람 → 같은 망에서 그 전송을 올리는 중인 보낸 사람에게만 알림
        for o in list(_rooms.get(room, {}).values()):
            if o.get("sending") == tid:
                await o["ws"].send_text(json.dumps({"type": "waiting", "peer": pid, "tid": tid}))
    try:
        while True:
            raw = await ws.receive_text()
            if len(raw) > 64 * 1024:
                continue
            msg = json.loads(raw)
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
                        # 이미 같은 망에서 이 전송을 기다리는 받는 사람이 있으면 알림
                        for o in _rooms.get(room, {}).values():
                            if o["tid"] == t:
                                await ws.send_text(json.dumps({"type": "waiting", "peer": o["id"], "tid": t}))
                continue
            to = _rooms.get(room, {}).get(msg.get("to", ""))
            if not to:
                continue
            # 파일 전송 요청은 로그인한 사용자만 (업로드 정책과 동일)
            if typ == "request" and not peer["canSend"]:
                await ws.send_text(json.dumps({"type": "error", "message": "보내려면 카카오 로그인이 필요합니다."}))
                continue
            if typ in ("request", "accept", "decline", "cancel", "offer", "answer", "ice", "done"):
                msg["from"] = pid
                msg["alias"] = peer["alias"]
                await to["ws"].send_text(json.dumps(msg))
    except WebSocketDisconnect:
        pass
    except Exception as e:  # noqa
        print("ws error:", e)
    finally:
        _rooms.get(room, {}).pop(pid, None)
        for t_, set_ in list(_watchers.items()):
            set_.discard(ws)
            if not set_:
                _watchers.pop(t_, None)
        if room in _rooms and not _rooms[room]:
            del _rooms[room]
        await _broadcast_peers(room)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    return resp


@app.get("/{pin}")
def pin_link(pin: str, req: Request):
    """QR 스캔용: s.withpic.app/123456 → 받기 화면으로 바로 이동"""
    if not PIN_RE.match(pin):
        raise HTTPException(404)
    try:
        tid = redeem_pin(pin, ip_of(req.headers, req.client))
    except HTTPException as e:
        return RedirectResponse("/?e=" + ("limit" if e.status_code == 429 else "pin"), status_code=302)
    return RedirectResponse(f"/r/{tid}", status_code=302)
