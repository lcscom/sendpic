#!/usr/bin/env bash
# 샌드픽 설치/업데이트 (Ubuntu 22.04/24.04). 사용: sudo bash install.sh
set -euo pipefail
PORT="${PORT:-8095}"
APP_DIR=/opt/sendpic
DATA_DIR=/var/lib/sendpic
ENV_FILE=/etc/sendpic.env
SRC="$(cd "$(dirname "$0")" && pwd)"

[ "$(id -u)" = 0 ] || { echo "sudo로 실행하세요: sudo bash install.sh"; exit 1; }
apt-get update -qq && apt-get install -y -qq python3 python3-venv >/dev/null
id sendpic >/dev/null 2>&1 || useradd --system --home "$DATA_DIR" --shell /usr/sbin/nologin sendpic
mkdir -p "$APP_DIR" "$DATA_DIR/files"
cp -R "$SRC"/*.py "$SRC/static" "$SRC/requirements.txt" "$APP_DIR/"   # app.py + i18n_catalog.py + webpush.py
# 설치된 코드 버전 (관리자 화면 > 시스템 > 업데이트 에 표시)
SRC="$SRC" python3 - > "$APP_DIR/version.json" <<'PY' || true
import json, os, subprocess
def git(*a):
    try: return subprocess.run(["git", "-C", os.environ["SRC"], *a], capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception: return ""
print(json.dumps({"sha": git("rev-parse", "HEAD"), "short": git("rev-parse", "--short", "HEAD"),
                  "subject": git("log", "-1", "--format=%s"), "at": int(git("log", "-1", "--format=%ct") or 0)}, ensure_ascii=False))
PY
[ -d "$APP_DIR/venv" ] || python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install -q --upgrade pip
"$APP_DIR/venv/bin/pip" install -q -r "$APP_DIR/requirements.txt"

if [ ! -f "$ENV_FILE" ]; then
  cp "$SRC/sendpic.env.example" "$ENV_FILE"
  echo "SENDPIC_SECRET=$(python3 -c 'import secrets;print(secrets.token_hex(32))')" >> "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  NEW_ENV=1
fi
chown -R sendpic:sendpic "$DATA_DIR"

cat > /etc/systemd/system/sendpic.service <<UNIT
[Unit]
Description=SendPic file transfer (s.withpic.app)
After=network-online.target
Wants=network-online.target

[Service]
User=sendpic
Group=sendpic
EnvironmentFile=$ENV_FILE
WorkingDirectory=$APP_DIR
ExecStart=$APP_DIR/venv/bin/uvicorn app:app --host 127.0.0.1 --port $PORT --loop uvloop --http httptools --proxy-headers --forwarded-allow-ips 127.0.0.1 --timeout-keep-alive 75 --timeout-graceful-shutdown 5
TimeoutStopSec=20
Restart=always
RestartSec=3
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=$DATA_DIR

[Install]
WantedBy=multi-user.target
UNIT

# ---------------------------------------------------------------- 자동 업데이트 (GitHub 에서 3분마다 확인)
# 소스가 git 저장소일 때만. 관리자 화면 '지금 업데이트'는 $DATA_DIR/update.request 파일을 만들고,
# root 의 path 유닛이 그 파일을 보고 업데이트함 (웹 앱에 root 권한을 주지 않음)
if git -C "$SRC" rev-parse HEAD >/dev/null 2>&1; then
  cat > /usr/local/bin/sendpic-update <<UPD
#!/usr/bin/env bash
# 샌드픽 업데이트: sudo sendpic-update (바로 재설치)  /  --auto (바뀐 게 있을 때만, 타이머·관리자 버튼)
set -uo pipefail
SRC="$SRC"; DATA="$DATA_DIR"; PORT="$PORT"
STATUS="\$DATA/update.json"; LOG="\$DATA/update.log"; REQ="\$DATA/update.request"
[ "\$(id -u)" = 0 ] || { echo "sudo sendpic-update 로 실행하세요"; exit 1; }
exec 9>/run/sendpic-update.lock; flock -n 9 || { echo "이미 업데이트 중"; exit 0; }
MODE=manual; [ "\${1:-}" = "--auto" ] && MODE=auto
if [ -f "\$REQ" ]; then rm -f "\$REQ"; MODE=button; fi
[ "\$MODE" = auto ] && [ -f "\$DATA/autoupdate.off" ] && exit 0
status() {   # status 결과 메시지 [이전sha]
  RESULT="\$1" MSG="\$2" PREV="\${3:-}" MODE="\$MODE" SRC="\$SRC" STATUS="\$STATUS" python3 - <<'PY'
import json, os, subprocess, time
def git(*a):
    try: return subprocess.run(["git", "-C", os.environ["SRC"], *a], capture_output=True, text=True, timeout=20).stdout.strip()
    except Exception: return ""
p = os.environ["STATUS"]
try: old = json.load(open(p))
except Exception: old = {}
now = int(time.time())
d = {"checked_at": now, "mode": os.environ["MODE"], "result": os.environ["RESULT"], "message": os.environ["MSG"],
     "current": git("rev-parse", "--short", "HEAD"), "current_subject": git("log", "-1", "--format=%s"),
     "latest": git("rev-parse", "--short", "origin/main"), "latest_subject": git("log", "-1", "--format=%s", "origin/main"),
     "last_update_at": now if os.environ["RESULT"] in ("updated", "rolled_back") else old.get("last_update_at"),
     "previous": os.environ.get("PREV") or old.get("previous")}
tmp = p + ".tmp"; json.dump(d, open(tmp, "w"), ensure_ascii=False); os.chmod(tmp, 0o644); os.replace(tmp, p)
PY
  chown sendpic:sendpic "\$STATUS" 2>/dev/null || true
}
CUR=\$(git -C "\$SRC" rev-parse HEAD)
if ! git -C "\$SRC" fetch -q --depth 1 origin main 2>>"\$LOG"; then status failed "GitHub 에 접속하지 못했어요"; exit 1; fi
NEW=\$(git -C "\$SRC" rev-parse origin/main)
if [ "\$CUR" = "\$NEW" ] && [ "\$MODE" != manual ]; then status up_to_date "최신 버전이에요"; exit 0; fi
# 커밋 서명 확인 (공급망 보호): /etc/sendpic/allowed_signers 가 있으면 그 키로 서명된 커밋만 설치
SIGNERS=/etc/sendpic/allowed_signers
if [ -s "\$SIGNERS" ]; then
  if ! git -C "\$SRC" -c gpg.format=ssh -c gpg.ssh.allowedSignersFile="\$SIGNERS" verify-commit "\$NEW" >>"\$LOG" 2>&1; then
    echo "[\$(date '+%F %T')] ✗ 서명 확인 실패: \${NEW:0:7} — 설치하지 않음" >> "\$LOG"; echo "\$NEW" > "\$DATA/update.failed"
    status blocked "새 버전(\${NEW:0:7})의 커밋 서명을 확인하지 못해 설치하지 않았어요"; exit 1
  fi
fi
# 승인 모드: 타이머는 새 버전을 알리기만 하고, 설치는 관리자 화면의 '지금 업데이트'(button) 나 sudo sendpic-update 로
if [ "\$MODE" = auto ] && [ -f "\$DATA/autoupdate.approve" ]; then
  status available "새 버전이 있어요. 관리자 화면에서 '지금 업데이트'를 누르면 설치해요"; exit 0
fi
# 실패해서 되돌린 커밋은 더 새 커밋이 올라올 때까지 자동으로는 다시 설치하지 않음 (버튼·명령은 다시 시도)
if [ "\$MODE" = auto ] && [ "\$NEW" = "\$(cat "\$DATA/update.failed" 2>/dev/null)" ]; then exit 0; fi
echo "[\$(date '+%F %T')] \$MODE: \${CUR:0:7} → \${NEW:0:7}" >> "\$LOG"
status updating "업데이트하는 중" "\${CUR:0:7}"
git -C "\$SRC" reset -q --hard origin/main
if PORT="\$PORT" bash "\$SRC/install.sh" >> "\$LOG" 2>&1; then
  rm -f "\$DATA/update.failed"
  status updated "업데이트했어요" "\${CUR:0:7}"; echo "✓ 업데이트: \$(git -C "\$SRC" log -1 --oneline)"
else
  # 새 버전이 뜨지 않으면 이전 버전으로 되돌림
  echo "✗ 새 버전 실패 → 되돌림" >> "\$LOG"; echo "\$NEW" > "\$DATA/update.failed"
  git -C "\$SRC" reset -q --hard "\$CUR"
  PORT="\$PORT" bash "\$SRC/install.sh" >> "\$LOG" 2>&1
  status rolled_back "새 버전이 실행되지 않아 이전 버전으로 되돌렸어요 (update.log 확인)" "\${NEW:0:7}"; exit 1
fi
UPD
  chmod 755 /usr/local/bin/sendpic-update

  cat > /etc/systemd/system/sendpic-autoupdate.service <<UNIT
[Unit]
Description=SendPic auto update from GitHub
After=network-online.target
[Service]
Type=oneshot
ExecStart=/usr/local/bin/sendpic-update --auto
UNIT
  cat > /etc/systemd/system/sendpic-autoupdate.timer <<UNIT
[Unit]
Description=SendPic auto update every 3 minutes
[Timer]
OnBootSec=2min
OnUnitActiveSec=3min
RandomizedDelaySec=15
[Install]
WantedBy=timers.target
UNIT
  cat > /etc/systemd/system/sendpic-update-now.path <<UNIT
[Unit]
Description=SendPic update button (admin UI)
[Path]
PathExists=$DATA_DIR/update.request
Unit=sendpic-autoupdate.service
[Install]
WantedBy=multi-user.target
UNIT
  UPDATER=1
fi

systemctl daemon-reload
systemctl enable sendpic >/dev/null 2>&1
if [ "${UPDATER:-0}" = 1 ]; then
  systemctl enable --now sendpic-autoupdate.timer sendpic-update-now.path >/dev/null 2>&1 || true
fi
systemctl restart sendpic
# 느린 VM 에서도 켜질 때까지 최대 40초 기다림 (일찍 실패로 보고 되돌리지 않게)
for _ in $(seq 40); do curl -fsS -m 3 "http://127.0.0.1:$PORT/healthz" >/dev/null 2>&1 && break; sleep 1; done
curl -fsS -m 5 "http://127.0.0.1:$PORT/healthz" >/dev/null && echo "✓ 샌드픽 실행 중: http://127.0.0.1:$PORT" || { echo "✗ 실행 실패: journalctl -u sendpic -n 50"; exit 1; }

if [ "${NEW_ENV:-0}" = 1 ]; then
  echo
  echo "▶ 다음 단계: /admin 로그인 → 연동 메뉴에서 카카오 키 입력 (관리자 비밀번호는 $ENV_FILE 의 SENDPIC_ADMIN_PASSWORD)"
fi
echo "▶ Cloudflare Tunnel: s.withpic.app → http://localhost:$PORT  (README.md 참고)"
