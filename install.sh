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
ExecStart=$APP_DIR/venv/bin/uvicorn app:app --host 127.0.0.1 --port $PORT --loop uvloop --http httptools --proxy-headers --forwarded-allow-ips 127.0.0.1 --timeout-keep-alive 75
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

systemctl daemon-reload
systemctl enable sendpic >/dev/null 2>&1
systemctl restart sendpic
sleep 2
curl -fsS "http://127.0.0.1:$PORT/healthz" >/dev/null && echo "✓ 샌드픽 실행 중: http://127.0.0.1:$PORT" || { echo "✗ 실행 실패: journalctl -u sendpic -n 50"; exit 1; }

if [ "${NEW_ENV:-0}" = 1 ]; then
  echo
  echo "▶ 다음 단계: /admin 로그인 → 연동 메뉴에서 카카오 키 입력 (관리자 비밀번호는 $ENV_FILE 의 SENDPIC_ADMIN_PASSWORD)"
fi
echo "▶ Cloudflare Tunnel: s.withpic.app → http://localhost:$PORT  (README.md 참고)"
