#!/bin/sh
# SendPic 터미널 보내기 — 큰 파일·여러 파일을 조각으로 올리고 번호·링크를 받아요. curl 과 dd 만 있으면 돼요.
#   설치:  curl -fsSL __BASE__/sendpic.sh -o sendpic && chmod +x sendpic
#   사용:  SENDPIC_TOKEN=sp_... ./sendpic [-H 시간] 파일 [파일...]
#   토큰:  웹 계정 메뉴 > 터미널에서 보내기.  ~/.sendpic 파일에 토큰만 적어 둬도 돼요 (chmod 600).
set -eu
BASE="${SENDPIC_URL:-__BASE__}"
TOKEN="${SENDPIC_TOKEN:-}"
if [ -z "$TOKEN" ] && [ -f "$HOME/.sendpic" ]; then TOKEN=$(head -n 1 "$HOME/.sendpic" | tr -d ' \r\n'); fi
HOURS=""
if [ "${1:-}" = "-H" ] && [ $# -ge 2 ]; then HOURS="?hours=$2"; shift 2; fi
if [ -z "$TOKEN" ] || [ $# -eq 0 ]; then
  echo "사용: SENDPIC_TOKEN=sp_... $0 [-H 시간] 파일 [파일...]" >&2; exit 2
fi
umask 077
DIR=$(mktemp -d)
trap 'rm -rf "$DIR"' EXIT
trap 'echo >&2; echo "멈췄어요. 올리다 만 파일은 서버에서 자동으로 지워져요." >&2; exit 130' INT TERM
# 토큰은 명령줄이 아니라 나만 읽는 파일로 넘김 (같은 서버의 다른 사용자가 ps 로 볼 수 없게)
printf 'header = "Authorization: Bearer %s"\n' "$TOKEN" > "$DIR/auth"

# call 메서드 주소 [curl 옵션...] → 응답은 $DIR/out, 상태 코드는 $CODE
call() {
  m=$1; u=$2; shift 2
  CODE=$(curl -sS -K "$DIR/auth" -X "$m" -o "$DIR/out" -w '%{http_code}' "$@" "$BASE$u") || CODE=000
}
why() { sed -n 's/.*"detail" *: *"\([^"]*\)".*/\1/p' "$DIR/out" 2>/dev/null | head -n 1; }
die() { echo "$1 (${CODE}) $(why)" >&2; exit 1; }

for f in "$@"; do
  [ -f "$f" ] || { echo "파일이 아니에요: $f" >&2; exit 2; }
  printf '%s\t%s\n' "$(wc -c < "$f" | tr -d ' ')" "$(basename -- "$f")" >> "$DIR/list"
done
call POST "/api/cli/begin$HOURS" -H "Content-Type: text/plain" --data-binary "@$DIR/list"
[ "$CODE" = 200 ] || die "시작하지 못했어요"
cp "$DIR/out" "$DIR/plan"
TID=$(awk '$1=="T"{print $2}' "$DIR/plan")
CS=$(awk '$1=="T"{print $3}' "$DIR/plan")
n=0
for f in "$@"; do
  n=$((n + 1))
  FID=$(awk '$1=="F"' "$DIR/plan" | sed -n "${n}p" | awk '{print $2}')
  SIZE=$(wc -c < "$f" | tr -d ' ')
  CHUNKS=$(( (SIZE + CS - 1) / CS ))
  i=0
  while [ "$i" -lt "$CHUNKS" ]; do
    dd if="$f" of="$DIR/chunk" bs="$CS" skip="$i" count=1 2>/dev/null
    try=0
    while :; do
      call PUT "/api/transfers/$TID/files/$FID/chunks/$i" -H "Content-Type: application/octet-stream" --data-binary "@$DIR/chunk"
      case "$CODE" in
        200) break ;;
        000|408|422|429|5??) try=$((try + 1)); [ "$try" -lt 6 ] || die "올리지 못했어요: $f ($((i + 1))/$CHUNKS)"; sleep $((try * 2)) ;;
        *) die "올리지 못했어요: $f ($((i + 1))/$CHUNKS)" ;;
      esac
    done
    i=$((i + 1))
    printf '\r%s  %d%%' "$(basename -- "$f")" $((i * 100 / CHUNKS)) >&2
  done
  printf '\n' >&2
done
call POST "/api/cli/finish/$TID"
[ "$CODE" = 200 ] || die "마무리하지 못했어요"
cat "$DIR/out"
