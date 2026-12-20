#!/usr/bin/env bash
# ==============================================================================
# SendPic Cloudflare Tunnel 자동 구성 — 터널 생성·DNS 연결·서비스 등록까지 전부
#
#   curl -fsSL https://raw.githubusercontent.com/lcscom/sendpic/main/deploy/tunnel.sh | sudo bash
#
# 사람이 할 일은 처음 한 번: 화면에 나온 주소를 폰이나 PC 브라우저로 열어 withpic.app 을 누르는 것뿐.
# (Cloudflare 계정 인증서 cert.pem 이 생기면 이후로는 묻지 않음)
#
# - 터널 이름: sendpic-<호스트 이름> (있으면 다시 씀)
# - s.withpic.app DNS 를 이 터널로 덮어씀 → 예전 VM 터널에서 이 VM 으로 바로 넘어옴
# - 대시보드 토큰 방식으로 깔린 cloudflared 서비스가 있으면 이 설정 파일 방식으로 바꿈
# 환경변수: DOMAIN(기본 s.withpic.app) PORT(기본 8095) TUNNEL_NAME
# ==============================================================================
set -euo pipefail
DOMAIN="${DOMAIN:-s.withpic.app}"
PORT="${PORT:-8095}"
NAME="${TUNNEL_NAME:-sendpic-$(hostname -s)}"
CF_HOME=/root/.cloudflared
ETC=/etc/cloudflared
CONF="$ETC/config.yml"

ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }
die()  { printf '  \033[31m✗ %s\033[0m\n' "$*"; exit 1; }
[ "$(id -u)" = 0 ] || die "sudo로 실행하세요"
export HOME=/root

# 1) cloudflared 설치 (없으면)
if ! command -v cloudflared >/dev/null; then
  install -d -m 0755 /usr/share/keyrings
  curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg -o /usr/share/keyrings/cloudflare-main.gpg
  echo 'deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main' \
    >/etc/apt/sources.list.d/cloudflared.list
  apt-get update -qq && apt-get install -y -qq cloudflared >/dev/null
fi
command -v jq >/dev/null || apt-get install -y -qq jq >/dev/null
ok "cloudflared $(cloudflared --version | awk '{print $3}')"

# 2) Cloudflare 계정 인증 (처음 한 번만)
if [ ! -f "$CF_HOME/cert.pem" ]; then
  echo
  echo "  ┌──────────────────────────────────────────────────────────────┐"
  echo "  │ 아래 https://dash.cloudflare.com/argotunnel?... 주소를         │"
  echo "  │ 폰이나 PC 브라우저로 열고 withpic.app 을 눌러 승인하세요.       │"
  echo "  │ 승인하면 여기서 자동으로 이어져요.                             │"
  echo "  └──────────────────────────────────────────────────────────────┘"
  cloudflared tunnel login
  [ -f "$CF_HOME/cert.pem" ] || die "인증서가 만들어지지 않았어요. 다시 실행하세요."
fi
ok "Cloudflare 계정 인증됨"

# 3) 터널 만들기 (같은 이름이 있고 이 VM 에 자격 파일이 있으면 다시 씀)
tunnel_id() { cloudflared tunnel list -o json 2>/dev/null | jq -r --arg n "$1" '.[] | select(.name==$n) | .id' | head -1; }
TID="$(tunnel_id "$NAME")"
if [ -n "$TID" ] && [ ! -f "$CF_HOME/$TID.json" ] && [ ! -f "$ETC/$TID.json" ]; then
  warn "'$NAME' 터널이 있지만 이 VM 에 자격 파일이 없어요 — 새 이름으로 만들어요"
  NAME="$NAME-$(date +%m%d%H%M)"; TID=""
fi
if [ -z "$TID" ]; then
  cloudflared tunnel create "$NAME" >/dev/null
  TID="$(tunnel_id "$NAME")"
  [ -n "$TID" ] || die "터널을 만들지 못했어요"
  ok "터널 만듦: $NAME ($TID)"
else
  ok "터널 다시 씀: $NAME ($TID)"
fi

# 4) 설정 파일 (서비스는 /etc/cloudflared/config.yml 을 읽음)
install -d -m 0755 "$ETC"
[ -f "$ETC/$TID.json" ] || install -m 0600 "$CF_HOME/$TID.json" "$ETC/$TID.json"
cat >"$CONF" <<EOF
# SendPic — deploy/tunnel.sh 가 생성
tunnel: $TID
credentials-file: $ETC/$TID.json
ingress:
  - hostname: $DOMAIN
    service: http://localhost:$PORT
    originRequest:
      connectTimeout: 30s
      keepAliveTimeout: 90s
  - service: http_status:404
EOF
cloudflared tunnel --config "$CONF" ingress validate >/dev/null || die "설정 파일 검증 실패: $CONF"
ok "설정 파일: $CONF → http://localhost:$PORT"

# 5) DNS: s.withpic.app 을 이 터널로 (예전 터널 레코드가 있으면 덮어씀)
cloudflared tunnel route dns --overwrite-dns "$TID" "$DOMAIN" 2>&1 | sed 's/^/  /'
ok "DNS: $DOMAIN → $TID.cfargotunnel.com"

# 6) 서비스 등록 (토큰 방식으로 깔려 있었으면 설정 파일 방식으로 교체)
if [ -f /etc/systemd/system/cloudflared.service ] && ! grep -q -- "--config $CONF\|config.yml" /etc/systemd/system/cloudflared.service; then
  cloudflared service uninstall >/dev/null 2>&1 || true
  rm -f /etc/systemd/system/cloudflared.service
  systemctl daemon-reload
  warn "예전 토큰 방식 서비스를 지우고 다시 등록해요"
fi
if [ ! -f /etc/systemd/system/cloudflared.service ]; then
  cloudflared service install >/dev/null 2>&1 || die "서비스 등록 실패: cloudflared service install"
fi
systemctl daemon-reload
systemctl enable cloudflared >/dev/null 2>&1
systemctl restart cloudflared
ok "cloudflared 서비스 실행"

# 7) 외부에서 실제로 열리는지 확인
for i in $(seq 1 30); do
  if [[ "$(curl -fsS --max-time 5 "https://$DOMAIN/healthz" 2>/dev/null || true)" == *'"ok":true'* ]]; then
    ok "https://$DOMAIN 정상 응답 (${i}번째 확인)"
    echo
    echo "  예전 VM 이 같은 주소를 쓰고 있었다면 이제 이 VM 으로 넘어왔어요."
    echo "  예전 VM 은: sudo systemctl disable --now cloudflared"
    exit 0
  fi
  sleep 3
done
warn "https://$DOMAIN 응답이 아직 없어요 (DNS 반영에 1~2분 걸릴 수 있음)"
echo "  확인: journalctl -u cloudflared -n 50 --no-pager   /   curl -sS https://$DOMAIN/healthz"
