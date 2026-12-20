#!/usr/bin/env bash
# ==============================================================================
# 예전 샌드픽 VM에서 데이터 내보내기 → 새 VM의 setup-vm.sh 가 복원
#
#   sudo bash export-data.sh            # 내보낸 뒤 예전 서비스 다시 켬 (미리 옮겨 보기)
#   sudo bash export-data.sh --final    # 내보낸 뒤 서비스·터널을 꺼 둠 (실제 이전: 이후 업로드가 새지 않게)
#
# 담기는 것: /var/lib/sendpic 전체(DB·올라온 파일·자동 백업) + /etc/sendpic.env(_sendpic.env 로)
# 결과 파일에는 카카오 키·관리자 비밀번호·서명 비밀값이 들어 있으니 옮긴 뒤 지우세요.
# ==============================================================================
set -euo pipefail
DATA=/var/lib/sendpic
ENV_FILE=/etc/sendpic.env
FINAL=0; [ "${1:-}" = "--final" ] && FINAL=1
OUT="/root/sendpic-data-$(date +%Y%m%d-%H%M).tgz"

[ "$(id -u)" = 0 ] || { echo "sudo로 실행하세요: sudo bash $0"; exit 1; }
[ -f "$ENV_FILE" ] || { echo "$ENV_FILE 가 없어요."; exit 1; }
[ -f "$DATA/sendpic.db" ] || { echo "$DATA/sendpic.db 가 없어요. 샌드픽이 설치된 VM에서 실행하세요."; exit 1; }

NEED=$(du -sb "$DATA" | awk '{print $1}')
FREE=$(df -B1 --output=avail /root | tail -1)
echo "데이터 크기: $(numfmt --to=iec "$NEED"), /root 여유: $(numfmt --to=iec "$FREE")"
[ "$FREE" -gt "$NEED" ] || { echo "여유 공간이 부족해요. 다른 디스크로 옮겨 실행하거나 정리하세요."; exit 1; }

echo "샌드픽을 잠시 멈추고 일관된 상태로 묶어요..."
systemctl stop sendpic
# WAL 내용을 DB 파일에 합쳐 두기 (서비스를 멈추면 대부분 이미 합쳐짐)
sqlite3 "$DATA/sendpic.db" "PRAGMA wal_checkpoint(TRUNCATE);" >/dev/null 2>&1 || true

umask 077
tar -czf "$OUT" -C "$DATA" --exclude=./sendpic.db-wal --exclude=./sendpic.db-shm . \
    -C "$(dirname "$ENV_FILE")" --transform 's,^sendpic\.env$,./_sendpic.env,' sendpic.env

if [ "$FINAL" = 1 ]; then
  systemctl disable --now cloudflared >/dev/null 2>&1 || true
  systemctl disable sendpic >/dev/null 2>&1 || true
  echo "최종 이전 모드: sendpic·cloudflared 를 꺼 두었어요 (되돌리기: sudo systemctl enable --now sendpic cloudflared)"
else
  systemctl start sendpic
  echo "샌드픽을 다시 켰어요. 실제로 옮길 때는 --final 로 한 번 더 실행하세요."
fi

echo
echo "만든 파일: $OUT ($(du -h "$OUT" | cut -f1))"
echo "SHA-256 : $(sha256sum "$OUT" | cut -d' ' -f1)"
echo
echo "새 VM으로 복사 (새 VM 주소로 바꿔 실행):"
echo "  scp $OUT <계정>@<새 VM IP>:/tmp/"
echo "새 VM에서:  sudo bash setup-vm.sh  → '복원할 파일 경로' 에 /tmp/$(basename "$OUT")"
