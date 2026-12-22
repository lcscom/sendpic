#!/bin/sh
# SendPic 터미널 보내기 — 큰 파일·여러 파일을 조각으로 올리고 번호·링크를 받아요. curl 과 dd 만 있으면 돼요.
#   설치:  curl -fsSL __BASE__/sendpic.sh -o sendpic && chmod +x sendpic
#   사용:  SENDPIC_TOKEN=sp_... ./sendpic [-H 시간] 파일 [파일...]
#   토큰:  웹 계정 메뉴 > 터미널에서 보내기.  ~/.sendpic 파일에 토큰만 적어 둬도 돼요.
set -eu
BASE="${SENDPIC_URL:-__BASE__}"
TOKEN="${SENDPIC_TOKEN:-}"
[ -z "$TOKEN" ] && [ -f "$HOME/.sendpic" ] && TOKEN=$(head -n 1 "$HOME/.sendpic" | tr -d ' \r\n')
HOURS=""
if [ "${1:-}" = "-H" ]; then HOURS="?hours=$2"; shift 2; fi
if [ -z "$TOKEN" ] || [ $# -eq 0 ]; then
  echo "사용: SENDPIC_TOKEN=sp_... $0 [-H 시간] 파일 [파일...]" >&2; exit 2
fi
AUTH="Authorization: Bearer $TOKEN"
TMP=$(mktemp); trap 'rm -f "$TMP" "$TMP.c"' EXIT INT TERM
for f in "$@"; do
  [ -f "$f" ] || { echo "파일이 아니에요: $f" >&2; exit 2; }
  printf '%s\t%s\n' "$(wc -c < "$f" | tr -d ' ')" "$(basename "$f")" >> "$TMP"
done
PLAN=$(curl -fsS -X POST -H "$AUTH" -H "Content-Type: text/plain" --data-binary "@$TMP" "$BASE/api/cli/begin$HOURS") || { echo "시작하지 못했어요 (토큰·용량을 확인하세요)" >&2; exit 1; }
TID=$(printf '%s\n' "$PLAN" | awk '$1=="T"{print $2}')
CS=$(printf '%s\n' "$PLAN" | awk '$1=="T"{print $3}')
n=0
for f in "$@"; do
  n=$((n + 1))
  FID=$(printf '%s\n' "$PLAN" | awk '$1=="F"' | sed -n "${n}p" | awk '{print $2}')
  SIZE=$(wc -c < "$f" | tr -d ' ')
  CHUNKS=$(( (SIZE + CS - 1) / CS )); [ "$CHUNKS" -eq 0 ] && CHUNKS=1
  i=0
  while [ "$i" -lt "$CHUNKS" ]; do
    dd if="$f" of="$TMP.c" bs="$CS" skip="$i" count=1 2>/dev/null
    try=0
    until curl -fsS -X PUT -H "$AUTH" -H "Content-Type: application/octet-stream" --data-binary "@$TMP.c" \
          "$BASE/api/transfers/$TID/files/$FID/chunks/$i" >/dev/null; do
      try=$((try + 1)); [ "$try" -ge 6 ] && { echo "올리지 못했어요: $f ($((i + 1))/$CHUNKS)" >&2; exit 1; }
      sleep $((try * 2))
    done
    i=$((i + 1))
    printf '\r%s  %d/%d' "$(basename "$f")" "$i" "$CHUNKS" >&2
  done
  printf '\n' >&2
done
curl -fsS -X POST -H "$AUTH" "$BASE/api/cli/finish/$TID"
