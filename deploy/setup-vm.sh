#!/usr/bin/env bash
# ==============================================================================
# SendPic(s.withpic.app) — Ubuntu 24.04 VM 전체 설치 스크립트
#
#   원클릭:  curl -fsSL https://raw.githubusercontent.com/lcscom/sendpic/main/deploy/setup-vm.sh | sudo bash
#   (또는)   curl -fsSL https://raw.githubusercontent.com/lcscom/sendpic/main/deploy/setup-vm.sh -o setup-vm.sh && sudo bash setup-vm.sh
#
# 하는 일 (순서대로, 다시 실행해도 안전)
#   1. 호스트 이름 변경 (+ 템플릿 복제 VM이면 machine-id·SSH 호스트 키 새로 만들기)
#   2. 디스크 전체 용량으로 확장(LVM·일반 파티션) + 시간대·패키지·자동 보안 업데이트·스왑·방화벽(SSH만 허용)
#   3. GitHub lcscom/sendpic 받아서 설치 (systemd 서비스, 127.0.0.1:8095)
#   4. 예전 VM 데이터 복원 (선택, export-data.sh 파일 — 예전 키·서명 비밀값도 이어받음)
#   5. /etc/sendpic.env 키 입력 (카카오·관리자) + 정책: 모든 전송 하루 보관(7일은 픽), 사용자별 100GB, 1GB 이상은 24시간·연장 불가
#   6. 네트워크 튜닝 (QUIC 버퍼, BBR)
#   7. ClamAV 바이러스 검사 (선택)
#   8. Cloudflare Tunnel (cloudflared) 연결
#   9. 업데이트 명령 sendpic-update 설치
#  10. 점검 (로컬·외부 주소)
#  11. 고정 IP (선택, 맨 마지막에 적용) 후 결과 요약
#
# 묻지 않고 돌리려면 아래 변수를 환경변수로 넘기세요. 비어 있으면 화면에서 물어봐요.
#   NEW_HOSTNAME        새 호스트 이름 (기본 kr-sendpic)
#   RESET_IDENTITY      1이면 machine-id·SSH 호스트 키 재생성 (템플릿 복제 VM)
#   KAKAO_REST_API_KEY  KAKAO_CLIENT_SECRET  KAKAO_JS_KEY
#   ADMIN_KAKAO_IDS     관리자 카카오 회원번호(쉼표)
#   ADMIN_PASSWORD      관리자 비밀번호 (비우면 자동 생성해 끝에 한 번 보여줌)
#   RESTORE_TGZ         예전 VM에서 export-data.sh 로 만든 파일 경로
#   ENABLE_CLAMAV       1이면 ClamAV 설치·연결
#   CF_TUNNEL_TOKEN     Cloudflare Zero Trust > Networks > Tunnels 의 설치 토큰
#   STATIC_IP           예: 192.168.111.180/24  (비우면 DHCP 그대로)
#   STATIC_GW           예: 192.168.111.1
#   STATIC_DNS          예: 192.168.111.1,1.1.1.1
#   ASSUME_YES          1이면 질문 없이 기본값 사용
# ==============================================================================
set -euo pipefail

REPO_URL="https://github.com/lcscom/sendpic.git"
SRC_DIR=/opt/sendpic-src
ENV_FILE=/etc/sendpic.env
DATA_DIR=/var/lib/sendpic
PORT=8095
DOMAIN="s.withpic.app"
LOG=/var/log/sendpic-setup.log

[ "$(id -u)" = 0 ] || { echo "sudo로 실행하세요: sudo bash $0"; exit 1; }
touch "$LOG" && chmod 600 "$LOG"
exec > >(tee -a "$LOG") 2>&1
echo "=== $(date '+%F %T') SendPic VM 설치 시작 ==="

# ---------------------------------------------------------------- 도우미
step() { printf '\n\033[1;34m▶ %s\033[0m\n' "$*"; }
ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
warn() { printf '  \033[33m!\033[0m %s\n' "$*"; }
die()  { printf '  \033[31m✗ %s\033[0m\n' "$*"; exit 1; }

TTY=/dev/tty
[ -r "$TTY" ] || ASSUME_YES=1        # 화면이 없으면 질문 없이 진행

# ask 변수명 "질문" "기본값" [secret]
ask() {
  local var="$1" q="$2" def="${3:-}" secret="${4:-}" ans
  if [ -n "${!var:-}" ]; then return; fi
  if [ "${ASSUME_YES:-0}" = 1 ]; then printf -v "$var" '%s' "$def"; return; fi
  if [ -n "$secret" ]; then
    read -r -s -p "  $q${def:+ [$def]}: " ans <"$TTY"; echo
  else
    read -r -p "  $q${def:+ [$def]}: " ans <"$TTY"
  fi
  printf -v "$var" '%s' "${ans:-$def}"
}
# yes 변수명 "질문" 기본(y|n)
yes_no() {
  local var="$1" q="$2" def="${3:-n}" ans
  if [ -n "${!var:-}" ]; then return; fi
  if [ "${ASSUME_YES:-0}" = 1 ]; then [ "$def" = y ] && printf -v "$var" 1 || printf -v "$var" 0; return; fi
  read -r -p "  $q [$( [ "$def" = y ] && echo Y/n || echo y/N )]: " ans <"$TTY"
  ans="${ans:-$def}"
  case "$ans" in [Yy]*) printf -v "$var" 1 ;; *) printf -v "$var" 0 ;; esac
}
# /etc/sendpic.env 의 KEY=값 을 바꾸거나 추가 (값에 줄바꿈 금지)
set_env() {
  local key="$1" val="$2"
  case "$val" in *$'\n'*|*' '*|*'"'*|*"'"*|*'\\'*) die "$key 값에 공백·따옴표·역슬래시는 쓸 수 없어요" ;; esac
  if grep -q "^${key}=" "$ENV_FILE"; then
    local tmp; tmp="$(mktemp)"
    K="$key" V="$val" awk 'BEGIN{FS="="} $1==ENVIRON["K"]{print ENVIRON["K"] "=" ENVIRON["V"]; next} {print}' "$ENV_FILE" >"$tmp"
    cat "$tmp" >"$ENV_FILE"; rm -f "$tmp"
  else
    echo "${key}=${val}" >>"$ENV_FILE"
  fi
}
get_env() { grep -E "^$1=" "${2:-$ENV_FILE}" 2>/dev/null | tail -1 | cut -d= -f2- || true; }
RESTORED_ENV=/root/sendpic.env.restored
# 지금 설정에 값이 없으면 복원한 예전 설정 값을 씀
env_or_restored() { local v; v="$(get_env "$1")"; [ -n "$v" ] || v="$(get_env "$1" "$RESTORED_ENV")"; printf '%s' "$v"; }

. /etc/os-release
[ "${VERSION_ID:-}" = "24.04" ] || warn "Ubuntu 24.04 기준 스크립트예요 (지금: ${PRETTY_NAME:-알 수 없음}). 계속 진행해요."
export DEBIAN_FRONTEND=noninteractive

# ---------------------------------------------------------------- 1. 호스트 이름
step "1/11 호스트 이름"
ask NEW_HOSTNAME "새 호스트 이름" "kr-sendpic"
[[ "$NEW_HOSTNAME" =~ ^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$ ]] || die "호스트 이름은 영문 소문자·숫자·하이픈만 (63자 이내): $NEW_HOSTNAME"
OLD_HOSTNAME="$(hostname)"
if [ "$OLD_HOSTNAME" != "$NEW_HOSTNAME" ]; then
  hostnamectl set-hostname "$NEW_HOSTNAME"
  ok "호스트 이름: $OLD_HOSTNAME → $NEW_HOSTNAME"
else
  ok "호스트 이름 그대로: $NEW_HOSTNAME"
fi
# /etc/hosts 의 127.0.1.1 줄 맞추기 (sudo 가 이름 못 찾는 경고 방지)
if grep -q '^127\.0\.1\.1' /etc/hosts; then
  sed -i "s/^127\.0\.1\.1.*/127.0.1.1 $NEW_HOSTNAME/" /etc/hosts
else
  echo "127.0.1.1 $NEW_HOSTNAME" >>/etc/hosts
fi
# cloud-init 이 재부팅 때 예전 이름으로 되돌리지 않게
if [ -d /etc/cloud/cloud.cfg.d ]; then
  echo "preserve_hostname: true" >/etc/cloud/cloud.cfg.d/99-sendpic-hostname.cfg
fi

yes_no RESET_IDENTITY "템플릿에서 복제한 VM인가요? (machine-id·SSH 호스트 키를 새로 만들어요)" n
if [ "$RESET_IDENTITY" = 1 ]; then
  rm -f /etc/machine-id /var/lib/dbus/machine-id
  systemd-machine-id-setup >/dev/null
  ln -sf /etc/machine-id /var/lib/dbus/machine-id
  rm -f /etc/ssh/ssh_host_*
  ssh-keygen -A >/dev/null
  systemctl restart ssh 2>/dev/null || systemctl restart sshd 2>/dev/null || true
  ok "machine-id·SSH 호스트 키 재생성 (다음 접속 때 'REMOTE HOST IDENTIFICATION HAS CHANGED' 가 나오면 ssh-keygen -R <IP>)"
  warn "machine-id 가 바뀌어 DHCP 주소가 바뀔 수 있어요. 고정 IP를 쓰거나 재부팅 후 주소를 확인하세요."
fi

# ---------------------------------------------------------------- 2. 기본 환경
step "2/11 디스크 확장·시간대·패키지·보안 업데이트·스왑·방화벽"
apt-get update -qq
apt-get install -y -qq cloud-guest-utils lvm2 >/dev/null     # growpart, pvresize/lvextend

# 루트 파일시스템을 디스크 전체로 확장 (샌드픽 데이터 /var/lib/sendpic 이 루트에 있으므로 이걸로 충분)
# Ubuntu 설치 기본값은 LVM 논리 볼륨을 디스크의 일부(예: 100GB 중 50GB)만 잡음 → 남은 공간을 모두 붙임
expand_root() {
  local src fstype dev disk part rc vg pv free
  src="$(findmnt -no SOURCE /)"; fstype="$(findmnt -no FSTYPE /)"
  echo "  확장 전: $(df -h --output=size,used,avail / | tail -1 | awk '{print "크기 "$1", 사용 "$2", 남음 "$3}')"
  # vCenter 에서 VMDK 를 키운 직후라도 재부팅 없이 새 크기를 보게
  for r in /sys/class/block/*/device/rescan; do [ -w "$r" ] && echo 1 >"$r" 2>/dev/null || true; done
  if lvs "$src" >/dev/null 2>&1; then
    vg="$(lvs --noheadings -o vg_name "$src" | tr -d ' ')"
    for pv in $(pvs --noheadings -o pv_name -S vg_name="$vg" | tr -d ' '); do
      dev="$(basename "$pv")"
      if [ -f "/sys/class/block/$dev/partition" ]; then
        disk="/dev/$(lsblk -no pkname "$pv" | head -1)"; part="$(cat "/sys/class/block/$dev/partition")"
        rc=0; growpart "$disk" "$part" >/dev/null 2>&1 || rc=$?
        [ "$rc" -le 1 ] || warn "growpart $disk $part 실패 (코드 $rc)"
      fi
      pvresize "$pv" >/dev/null
    done
    free="$(vgs --noheadings --units b --nosuffix -o vg_free "$vg" | tr -d ' ')"
    if [ "${free:-0}" -gt $((1024 * 1024 * 1024)) ]; then
      lvextend -r -l +100%FREE "$src" >/dev/null
      ok "LVM 확장: $src (+$(numfmt --to=iec "$free"))"
    else
      ok "LVM 남은 공간 없음 — 이미 디스크 전체 사용 중"
    fi
  else
    dev="$(basename "$(readlink -f "$src")")"
    if [ -f "/sys/class/block/$dev/partition" ]; then
      disk="/dev/$(lsblk -no pkname "/dev/$dev" | head -1)"; part="$(cat "/sys/class/block/$dev/partition")"
      rc=0; growpart "$disk" "$part" >/dev/null 2>&1 || rc=$?
      if [ "$rc" = 0 ]; then
        case "$fstype" in
          ext4|ext3) resize2fs "/dev/$dev" >/dev/null 2>&1 ;;
          xfs) xfs_growfs / >/dev/null ;;
          *) warn "파일시스템 $fstype 는 자동 확장을 지원하지 않아요" ;;
        esac
        ok "파티션 확장: $disk$part ($fstype)"
      elif [ "$rc" = 1 ]; then ok "파티션 남은 공간 없음 — 이미 디스크 전체 사용 중"
      else warn "growpart $disk $part 실패 (코드 $rc)"; fi
    else
      warn "루트($src)가 파티션이 아니라 자동 확장을 건너뛰어요"
    fi
  fi
  echo "  확장 후: $(df -h --output=size,used,avail / | tail -1 | awk '{print "크기 "$1", 사용 "$2", 남음 "$3}')"
  echo "  디스크 전체: $(lsblk -dno NAME,SIZE -e 7,11 | tr '\n' ' ')"
}
expand_root || warn "디스크 자동 확장 중 오류 — 설치는 계속해요. 나중에: sudo lvextend -r -l +100%FREE $(findmnt -no SOURCE /)"
timedatectl set-timezone Asia/Seoul
ok "시간대 Asia/Seoul ($(date '+%F %T'))"
apt-get -y -qq -o Dpkg::Options::=--force-confold full-upgrade >/dev/null
apt-get install -y -qq git curl ca-certificates gnupg jq sqlite3 ufw unattended-upgrades \
  open-vm-tools python3 python3-venv fonts-noto-cjk >/dev/null
ok "패키지 업데이트·필수 패키지 설치"

cat >/etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::AutocleanInterval "7";
EOF
ok "자동 보안 업데이트 켬 (재부팅은 자동으로 하지 않음)"

if [ -z "$(swapon --show --noheadings)" ]; then
  MEM_MB=$(awk '/MemTotal/{print int($2/1024)}' /proc/meminfo)
  SWAP_MB=$(( MEM_MB < 4096 ? 2048 : 4096 ))
  fallocate -l "${SWAP_MB}M" /swapfile && chmod 600 /swapfile && mkswap /swapfile >/dev/null && swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' >>/etc/fstab
  echo 'vm.swappiness=10' >/etc/sysctl.d/99-sendpic-swap.conf && sysctl -p /etc/sysctl.d/99-sendpic-swap.conf >/dev/null
  ok "스왑 ${SWAP_MB}MB 생성"
else
  ok "스왑 있음 — 그대로"
fi

# 외부 노출은 Cloudflare Tunnel(밖으로 나가는 연결)만 쓰므로 들어오는 포트는 SSH 하나면 충분
ufw default deny incoming >/dev/null
ufw default allow outgoing >/dev/null
ufw allow OpenSSH >/dev/null
ufw --force enable >/dev/null
ok "방화벽: 들어오는 연결은 SSH만 허용 (샌드픽은 127.0.0.1:$PORT, 터널로만 노출)"

# ---------------------------------------------------------------- 3. 샌드픽 설치
step "3/11 샌드픽 받기·설치"
if [ -d "$SRC_DIR/.git" ]; then
  git -C "$SRC_DIR" fetch -q origin main && git -C "$SRC_DIR" reset -q --hard origin/main
  ok "소스 갱신: $(git -C "$SRC_DIR" log --oneline -1)"
else
  rm -rf "$SRC_DIR"
  git clone -q --depth 1 "$REPO_URL" "$SRC_DIR"
  ok "소스 받음: $(git -C "$SRC_DIR" log --oneline -1)"
fi
PORT=$PORT bash "$SRC_DIR/install.sh"

# ---------------------------------------------------------------- 4. 데이터 복원
step "4/11 예전 VM 데이터 복원 (선택)"
if [ -z "${RESTORE_TGZ:-}" ] && [ "${ASSUME_YES:-0}" != 1 ]; then
  echo "  예전 VM에서 'sudo bash export-data.sh' 로 만든 파일을 이 VM에 복사했다면 경로를 넣으세요."
  ask RESTORE_TGZ "복원할 파일 경로 (없으면 Enter)" ""
fi
if [ -n "${RESTORE_TGZ:-}" ]; then
  [ -f "$RESTORE_TGZ" ] || die "파일이 없어요: $RESTORE_TGZ"
  tar -tzf "$RESTORE_TGZ" ./sendpic.db >/dev/null 2>&1 || die "샌드픽 데이터 파일이 아니에요 (sendpic.db 없음): $RESTORE_TGZ"
  systemctl stop sendpic
  if [ -f "$DATA_DIR/sendpic.db" ]; then
    mv "$DATA_DIR" "${DATA_DIR}.before-restore-$(date +%Y%m%d%H%M%S)"
    mkdir -p "$DATA_DIR"
  fi
  tar -xzf "$RESTORE_TGZ" -C "$DATA_DIR" --exclude=./_sendpic.env
  if tar -tzf "$RESTORE_TGZ" ./_sendpic.env >/dev/null 2>&1; then
    tar -xzf "$RESTORE_TGZ" -O ./_sendpic.env >"$RESTORED_ENV" && chmod 600 "$RESTORED_ENV"
    ok "예전 설정 파일도 들어 있어요 — 비어 있는 키는 예전 값을 이어서 써요"
  fi
  rm -f "$DATA_DIR"/sendpic.db-wal "$DATA_DIR"/sendpic.db-shm
  chown -R sendpic:sendpic "$DATA_DIR"
  [ "$(sqlite3 "$DATA_DIR/sendpic.db" "PRAGMA integrity_check;")" = ok ] || die "복원한 DB 무결성 검사 실패"
  systemctl start sendpic
  ok "복원 완료: 사용자 $(sqlite3 "$DATA_DIR/sendpic.db" 'SELECT COUNT(*) FROM users') 명, 보관 전송 $(sqlite3 "$DATA_DIR/sendpic.db" "SELECT COUNT(*) FROM transfers WHERE expires>strftime('%s','now')") 건"
else
  ok "새로 시작 (복원 안 함)"
fi

# ---------------------------------------------------------------- 5. 키 입력
step "5/11 /etc/sendpic.env 설정"
set_env SENDPIC_BASE_URL "https://$DOMAIN"
set_env SENDPIC_DATA "$DATA_DIR"
echo "  카카오 디벨로퍼스 > 내 애플리케이션 > 앱 키 (지금 비워 두면 나중에 $ENV_FILE 에 넣어도 돼요)"
KAKAO_REST_API_KEY="${KAKAO_REST_API_KEY:-$(env_or_restored KAKAO_REST_API_KEY)}"
KAKAO_CLIENT_SECRET="${KAKAO_CLIENT_SECRET:-$(env_or_restored KAKAO_CLIENT_SECRET)}"
KAKAO_JS_KEY="${KAKAO_JS_KEY:-$(env_or_restored KAKAO_JS_KEY)}"
ADMIN_KAKAO_IDS="${ADMIN_KAKAO_IDS:-$(env_or_restored SENDPIC_ADMIN_KAKAO_IDS)}"
ADMIN_PASSWORD="${ADMIN_PASSWORD:-$(env_or_restored SENDPIC_ADMIN_PASSWORD)}"
ask KAKAO_REST_API_KEY "REST API 키" ""
ask KAKAO_CLIENT_SECRET "Client Secret (카카오 로그인 > 보안, 안 쓰면 Enter)" "" secret
ask KAKAO_JS_KEY "JavaScript 키 (카카오톡 공유 버튼, 안 쓰면 Enter)" ""
ask ADMIN_KAKAO_IDS "관리자 카카오 회원번호 (쉼표 구분, 모르면 Enter — 첫 로그인 뒤 /admin 사용자 메뉴에서 확인)" ""
GENERATED_PW=""
if [ -z "$ADMIN_PASSWORD" ]; then
  ask ADMIN_PASSWORD "관리자 비밀번호 (Enter 면 자동 생성)" "" secret
  if [ -z "$ADMIN_PASSWORD" ]; then
    ADMIN_PASSWORD="$(python3 -c 'import secrets;print(secrets.token_urlsafe(18))')"
    GENERATED_PW="$ADMIN_PASSWORD"
  fi
fi
set_env KAKAO_REST_API_KEY "$KAKAO_REST_API_KEY"
set_env KAKAO_CLIENT_SECRET "$KAKAO_CLIENT_SECRET"
set_env KAKAO_JS_KEY "$KAKAO_JS_KEY"
set_env SENDPIC_ADMIN_KAKAO_IDS "$ADMIN_KAKAO_IDS"
set_env SENDPIC_ADMIN_PASSWORD "$ADMIN_PASSWORD"
# 보관 정책: 모든 전송은 하루 안에 만료(7일은 픽으로), 사용자별 동시 보관 100GB, 합계 1GB 이상은 24시간·연장 불가
set_env SENDPIC_TTL_DAYS 1
set_env SENDPIC_PREMIUM_DAYS 7
set_env SENDPIC_USER_QUOTA_GB 100
set_env SENDPIC_BIG_GB 1
set_env SENDPIC_BIG_TTL_HOURS 24
if [ -f "$DATA_DIR/sendpic.db" ]; then
  # 예전 DB 의 관리자 화면 설정이 위 값을 덮어쓰지 않게 (설정 화면에서 다시 바꿀 수는 있음)
  sqlite3 "$DATA_DIR/sendpic.db" "DELETE FROM settings WHERE key IN ('ttl_days','premium_days','quota_gb','big_gb','big_ttl_hours');" 2>/dev/null || true
fi
OLD_SECRET="$(get_env SENDPIC_SECRET "$RESTORED_ENV")"
if [ -n "$OLD_SECRET" ]; then
  set_env SENDPIC_SECRET "$OLD_SECRET"     # 예전 비밀값을 이어받으면 로그인·잠금 해제 쿠키가 그대로 유효
  ok "예전 서명 비밀값 이어받음 (사용자 다시 로그인 불필요)"
fi
[ -n "$(get_env SENDPIC_SECRET)" ] || set_env SENDPIC_SECRET "$(python3 -c 'import secrets;print(secrets.token_hex(32))')"
chmod 600 "$ENV_FILE"
ok "설정 저장 (로그인 리디렉트 URI: https://$DOMAIN/auth/kakao/callback)"
ok "정책: 모든 전송 하루 보관(7일은 픽), 사용자별 100GB, 1GB 이상은 24시간·연장 불가"
[ -n "$KAKAO_REST_API_KEY" ] || warn "REST API 키가 비어 있어요. 넣기 전에는 카카오 로그인(업로드)이 안 돼요."

# ---------------------------------------------------------------- 6. 네트워크 튜닝
step "6/11 네트워크 튜닝"
bash "$SRC_DIR/tune-network.sh" | sed 's/^/  /'

# ---------------------------------------------------------------- 7. ClamAV
step "7/11 바이러스 검사 ClamAV (선택, 메모리 약 1.5GB 사용)"
MEM_MB=$(awk '/MemTotal/{print int($2/1024)}' /proc/meminfo)
yes_no ENABLE_CLAMAV "ClamAV 를 설치해 업로드 파일을 검사할까요? (메모리 ${MEM_MB}MB)" "$( [ "$MEM_MB" -ge 6000 ] && echo y || echo n )"
if [ "$ENABLE_CLAMAV" = 1 ]; then
  apt-get install -y -qq clamav-daemon clamav-freshclam >/dev/null
  MAX_GB="$(get_env SENDPIC_MAX_GB)"; MAX_GB="${MAX_GB:-10}"
  # clamd 한계는 4GB 미만 — 그보다 큰 파일은 '검사 실패'로 처리됨 (엄격 모드가 아니면 받기는 허용)
  LIM=$(( MAX_GB >= 4 ? 4000 : MAX_GB * 1024 ))M
  for k in StreamMaxLength MaxScanSize MaxFileSize; do
    if grep -q "^$k " /etc/clamav/clamd.conf; then sed -i "s/^$k .*/$k $LIM/" /etc/clamav/clamd.conf
    else echo "$k $LIM" >>/etc/clamav/clamd.conf; fi
  done
  systemctl stop clamav-freshclam || true
  freshclam --quiet || warn "바이러스 DB 첫 갱신 실패 — 자동 갱신 서비스가 다시 시도해요"
  systemctl enable --now clamav-freshclam >/dev/null 2>&1
  systemctl enable clamav-daemon >/dev/null 2>&1
  systemctl restart clamav-daemon
  for _ in $(seq 1 60); do [ -S /run/clamav/clamd.ctl ] && break; sleep 2; done
  if [ -S /run/clamav/clamd.ctl ]; then
    set_env SENDPIC_CLAMD /run/clamav/clamd.ctl
    ok "ClamAV 연결 (파일당 검사 한도 $LIM)"
  else
    warn "clamd 가 아직 안 떴어요. 'systemctl status clamav-daemon' 확인 후 $ENV_FILE 에 SENDPIC_CLAMD=/run/clamav/clamd.ctl"
  fi
else
  ok "건너뜀"
fi
systemctl restart sendpic

# ---------------------------------------------------------------- 8. Cloudflare Tunnel
step "8/11 Cloudflare Tunnel"
if ! command -v cloudflared >/dev/null; then
  install -d -m 0755 /usr/share/keyrings
  curl -fsSL https://pkg.cloudflare.com/cloudflare-main.gpg -o /usr/share/keyrings/cloudflare-main.gpg
  echo 'deb [signed-by=/usr/share/keyrings/cloudflare-main.gpg] https://pkg.cloudflare.com/cloudflared any main' \
    >/etc/apt/sources.list.d/cloudflared.list
  apt-get update -qq && apt-get install -y -qq cloudflared >/dev/null
fi
ok "cloudflared $(cloudflared --version 2>/dev/null | awk '{print $3}')"
if systemctl is-enabled cloudflared >/dev/null 2>&1; then
  ok "터널 서비스가 이미 있어요 — 그대로 둠 (바꾸려면: sudo cloudflared service uninstall 후 다시 실행)"
else
  echo "  Cloudflare 대시보드 > Zero Trust > Networks > Tunnels > (터널) > 설치 명령의 eyJ... 토큰"
  echo "  공개 호스트 이름: $DOMAIN → 서비스 HTTP  localhost:$PORT"
  ask CF_TUNNEL_TOKEN "터널 토큰 (나중에 하려면 Enter)" "" secret
  if [ -n "${CF_TUNNEL_TOKEN:-}" ]; then
    cloudflared service install "$CF_TUNNEL_TOKEN" >/dev/null 2>&1
    systemctl enable --now cloudflared >/dev/null 2>&1
    systemctl restart cloudflared
    ok "터널 연결 서비스 설치"
  else
    warn "터널 건너뜀 — 나중에: sudo cloudflared service install <토큰>"
  fi
fi

# ---------------------------------------------------------------- 9. 업데이트 명령
step "9/11 업데이트 명령 sendpic-update"
cat >/usr/local/bin/sendpic-update <<EOF
#!/usr/bin/env bash
# 샌드픽 최신 버전으로 업데이트: sudo sendpic-update
set -euo pipefail
[ "\$(id -u)" = 0 ] || { echo "sudo sendpic-update 로 실행하세요"; exit 1; }
git -C $SRC_DIR fetch -q origin main
git -C $SRC_DIR reset -q --hard origin/main
echo "버전: \$(git -C $SRC_DIR log --oneline -1)"
PORT=$PORT bash $SRC_DIR/install.sh
EOF
chmod 755 /usr/local/bin/sendpic-update
ok "이후 업데이트는 'sudo sendpic-update' 한 줄"

# ---------------------------------------------------------------- 11번 점검 먼저 (고정 IP 바꾸기 전에)
step "10/11 점검"
sleep 2
systemctl is-active --quiet sendpic && ok "sendpic 서비스 실행 중" || die "sendpic 서비스 실패: journalctl -u sendpic -n 80"
[[ "$(curl -fsS "http://127.0.0.1:$PORT/healthz" || true)" == *'"ok":true'* ]] && ok "로컬 상태 점검 /healthz 정상" || die "로컬 /healthz 실패"
if systemctl is-active --quiet cloudflared; then
  ok "cloudflared 실행 중"
  PUBLIC_OK=0
  for _ in $(seq 1 15); do
    if [[ "$(curl -fsS --max-time 5 "https://$DOMAIN/healthz" 2>/dev/null || true)" == *'"ok":true'* ]]; then PUBLIC_OK=1; break; fi
    sleep 2
  done
  [ "$PUBLIC_OK" = 1 ] && ok "외부 주소 https://$DOMAIN 정상 응답" \
    || warn "https://$DOMAIN 응답 없음 — 대시보드의 공개 호스트 이름(→ http://localhost:$PORT)과 예전 VM 터널 중지 여부 확인"
fi

# ---------------------------------------------------------------- 10. 고정 IP (맨 마지막)
step "11/11 고정 IP (선택)"
IFACE="$(ip -o -4 route show to default | awk '{print $5; exit}')"
CUR_IP="$(ip -o -4 addr show dev "$IFACE" | awk '{print $4; exit}')"
CUR_GW="$(ip -o -4 route show to default | awk '{print $3; exit}')"
if [ -z "${STATIC_IP:-}" ] && [ "${ASSUME_YES:-0}" != 1 ]; then
  echo "  지금: $IFACE $CUR_IP (게이트웨이 $CUR_GW). DHCP 그대로 두려면 Enter"
  ask STATIC_IP "고정 IP/프리픽스 (예: ${CUR_IP})" ""
fi
NEW_IP_NOTE=""
if [ -n "${STATIC_IP:-}" ]; then
  [[ "$STATIC_IP" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}/[0-9]{1,2}$ ]] || die "형식이 틀렸어요 (예: 192.168.111.180/24): $STATIC_IP"
  ask STATIC_GW "게이트웨이" "$CUR_GW"
  ask STATIC_DNS "DNS (쉼표 구분)" "$CUR_GW,1.1.1.1"
  DNS_YAML="$(echo "$STATIC_DNS" | tr -d ' ' | sed 's/,/, /g')"
  mkdir -p /etc/netplan/disabled
  for f in /etc/netplan/*.yaml; do
    [ "$f" = /etc/netplan/60-sendpic-static.yaml ] && continue
    [ -e "$f" ] && mv "$f" /etc/netplan/disabled/
  done
  [ -d /etc/cloud/cloud.cfg.d ] && echo "network: {config: disabled}" >/etc/cloud/cloud.cfg.d/99-disable-network-config.cfg
  cat >/etc/netplan/60-sendpic-static.yaml <<EOF
network:
  version: 2
  renderer: networkd
  ethernets:
    $IFACE:
      dhcp4: false
      addresses: [$STATIC_IP]
      routes:
        - to: default
          via: $STATIC_GW
      nameservers:
        addresses: [$DNS_YAML]
EOF
  chmod 600 /etc/netplan/60-sendpic-static.yaml
  netplan generate
  NEW_IP_NOTE="${STATIC_IP%/*}"
  ok "고정 IP 설정 파일 작성 (예전 설정은 /etc/netplan/disabled/)"
  warn "5초 뒤 네트워크를 다시 적용해요. SSH 로 접속 중이면 끊기고, 새 주소 ${NEW_IP_NOTE} 로 다시 접속하세요."
fi

# ---------------------------------------------------------------- 요약
echo
echo "================================================================"
echo " 샌드픽 설치 완료  $(date '+%F %T')"
echo "----------------------------------------------------------------"
echo " 호스트 이름   : $NEW_HOSTNAME"
echo " IP            : ${NEW_IP_NOTE:-${CUR_IP%/*}} ($IFACE)"
echo " 서비스        : http://127.0.0.1:$PORT  →  https://$DOMAIN"
echo " 관리자        : https://$DOMAIN/admin"
if [ -n "$GENERATED_PW" ]; then
  # 비밀번호는 설치 기록(로그)에 남기지 않고 화면에만, 화면이 없으면 root 전용 파일로
  if [ -w "$TTY" ]; then
    printf ' 관리자 비밀번호(자동 생성, 지금만 보여요): %s\n' "$GENERATED_PW" >"$TTY"
  else
    umask 077; printf '%s\n' "$GENERATED_PW" >/root/sendpic-admin-password.txt
    echo " 관리자 비밀번호: /root/sendpic-admin-password.txt (확인 후 지우세요)"
  fi
fi
echo " 설정 파일     : $ENV_FILE  (바꾼 뒤 sudo systemctl restart sendpic)"
echo " 데이터        : $DATA_DIR  (자동 백업 $DATA_DIR/backups) — 디스크 $(df -h --output=size,avail / | tail -1 | awk '{print $1" 중 "$2" 남음"}')"
echo " 정책          : 모든 전송 하루 보관(7일은 /admin#picks 가격의 픽) · 사용자별 100GB · 1GB 이상 24시간·연장 불가"
echo " 업데이트      : sudo sendpic-update"
echo " 로그          : journalctl -u sendpic -f   /  설치 기록 $LOG"
echo "----------------------------------------------------------------"
echo " 카카오 디벨로퍼스 확인"
echo "   · 플랫폼 > Web 사이트 도메인: https://$DOMAIN"
echo "   · 카카오 로그인 > Redirect URI: https://$DOMAIN/auth/kakao/callback"
echo "================================================================"

if [ -n "$NEW_IP_NOTE" ]; then
  sleep 5
  netplan apply
fi
