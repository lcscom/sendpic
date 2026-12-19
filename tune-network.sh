#!/usr/bin/env bash
# SendPic VM 네트워크 튜닝 (선택). 사용: sudo bash tune-network.sh   되돌리기: sudo bash tune-network.sh --undo
# - QUIC(cloudflared 기본 프로토콜) UDP 버퍼 상향: quic-go 권장값 7.5MB
#   https://github.com/quic-go/quic-go/wiki/UDP-Buffer-Sizes
# - TCP 혼잡 제어 BBR + fq: 지연·손실이 있는 구간에서 TCP 처리량 개선 (커널 4.9+)
set -euo pipefail
CONF=/etc/sysctl.d/99-sendpic-net.conf
[ "$(id -u)" = 0 ] || { echo "sudo로 실행하세요"; exit 1; }
if [ "${1:-}" = "--undo" ]; then rm -f "$CONF"; sysctl --system >/dev/null; echo "튜닝을 되돌렸어요 (재부팅 후 완전 적용)"; exit 0; fi

{
  echo "# SendPic 네트워크 튜닝 — tune-network.sh 가 생성"
  echo "net.core.rmem_max=7500000"
  echo "net.core.wmem_max=7500000"
  if modprobe tcp_bbr 2>/dev/null && grep -qw bbr /proc/sys/net/ipv4/tcp_available_congestion_control; then
    echo "net.core.default_qdisc=fq"
    echo "net.ipv4.tcp_congestion_control=bbr"
  else
    echo "# BBR 미지원 커널 — 혼잡 제어는 기본값 유지"
  fi
} > "$CONF"
sysctl -p "$CONF" >/dev/null
echo "적용 완료:"; cat "$CONF" | grep -v '^#'
echo "cloudflared 재시작 권장: sudo systemctl restart cloudflared"
