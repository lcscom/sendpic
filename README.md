# SendPic (샌드픽) — s.withpic.app

파일을 고르면 바로 **6자리 받을 번호(30초마다 바뀜)와 QR**이 나오는 파일 전송 웹앱입니다.

| 구분 | 동작 |
|---|---|
| 보내기 | 카카오 로그인 필수. 파일을 고르는 즉시 번호와 QR이 나오고, 업로드는 백그라운드에서 진행 |
| 받기 | 로그인 없음. 번호 6자리를 입력하거나 QR을 찍으면 받기 화면으로 이동해 개별 또는 ZIP으로 받음 |
| 같은 Wi-Fi | LocalSend처럼 "같은 Wi-Fi 기기" 목록 표시. 기기를 누르면 상대가 받기를 누른 뒤 WebRTC로 바로 전송(서버 미경유) |
| 번호 + 같은 Wi-Fi | 받는 사람이 같은 망이면 서버 업로드를 잠시 멈추고 기기끼리 바로 보낸 뒤, 보관용 서버 업로드를 이어감 |
| 보관 | VM 디스크 `/var/lib/sendpic`에 1시간/하루/7일(기본). 받기 횟수 제한(1번/5번) |
| 보안 | 번호 30초 만료, IP당 10분에 15번 틀리면 차단, 받기 링크는 추측 불가한 22자 ID, HMAC 서명 세션 쿠키 |

## 1. 설치 (Ubuntu VM)

```bash
git clone https://github.com/lcscom/sendpic.git && cd sendpic
sudo bash install.sh            # 포트 변경: sudo PORT=8095 bash install.sh
sudo nano /etc/sendpic.env      # KAKAO_REST_API_KEY, KAKAO_CLIENT_SECRET 입력
sudo systemctl restart sendpic
```

업데이트: `git pull && sudo bash install.sh` (설정 파일·데이터는 유지)

## 2. 카카오 디벨로퍼스 설정

1. 내 애플리케이션 → 앱 추가 → **REST API 키**를 `KAKAO_REST_API_KEY`에 넣기
2. 앱 설정 → 플랫폼 → Web → 사이트 도메인 `https://s.withpic.app`
3. 카카오 로그인 → 활성화 ON → Redirect URI `https://s.withpic.app/auth/kakao/callback`
4. 동의항목 → 닉네임, 프로필 사진
5. 보안 → Client Secret 사용 시 `KAKAO_CLIENT_SECRET`에 입력

업로드를 특정 계정만 하게 하려면 `SENDPIC_ALLOWED_KAKAO_IDS`에 카카오 회원번호를 쉼표로 넣으세요. 막힌 로그인의 회원번호는 `journalctl -u sendpic`에 `blocked kakao id:`로 남습니다.

## 3. Cloudflare Tunnel

대시보드 관리형: Zero Trust → Networks → Tunnels → 해당 VM 터널 → Public Hostname 추가 → `s.withpic.app` → `HTTP` `localhost:8095`

config.yml 관리형:

```yaml
ingress:
  - hostname: s.withpic.app
    service: http://localhost:8095
  - service: http_status:404
```

```bash
cloudflared tunnel route dns <터널이름> s.withpic.app
sudo systemctl restart cloudflared
```

WebSocket(`/ws`)은 Cloudflare Tunnel에서 기본 통과합니다. 업로드는 8MB 단위로 나눠 보내서 Cloudflare의 요청당 100MB 제한에 걸리지 않습니다.

## 4. 기기 호환성

- 대상: 아이폰 6s(iOS 15 Safari) 이상, 픽셀 1(Android 10 Chrome) 이상, PC 브라우저
- ES2017까지만 사용(`?.`, `??`, `Blob.arrayBuffer` 미사용). 업로드는 XHR(진행률), 파일 읽기는 FileReader
- 번호 입력은 `type=tel` + `inputmode=numeric` + `autocomplete=one-time-code`
- 바로 보내기: WebRTC DataChannel 16KB 메시지, bufferedAmount 흐름 제어(구형 Safari용 폴링), 받는 쪽 확인(ack) 후 종료, 10~15초 멈추면 서버 경로로 자동 전환
- 바로 받은 파일은 "저장" 또는 "사진에 저장"(Web Share, iOS 15+/Android)
- 바로 보내기는 받는 기기 메모리에 모으므로 1GB까지. 넘으면 번호 방식(서버)으로 보냄
- 글꼴 Pretendard는 서버에 직접 포함(`static/fonts`, SIL OFL 1.1) — 외부 CDN 의존 없음
- 다크 모드, 동작 줄이기 설정 지원

## 5. 같은 Wi-Fi 판정

브라우저는 LocalSend가 쓰는 UDP 멀티캐스트(224.0.0.167:53317)와 LAN HTTPS 서버를 쓸 수 없습니다. 그래서 서버가 같은 공인 IP(IPv6는 /64 대역)인 기기끼리 묶고, 연결 신호(offer/answer/ICE)만 중계합니다. 파일 데이터는 기기끼리 바로 오갑니다. 회사처럼 공인 IP 하나를 여럿이 쓰는 망에서는 다른 사람 기기도 보일 수 있지만, 받는 쪽이 받기를 눌러야만 전송되고, 보내기는 로그인 사용자만 가능합니다.

## 6. 운영

```bash
journalctl -u sendpic -f                 # 로그
du -sh /var/lib/sendpic/files            # 사용량
sudo systemctl restart sendpic
```

만료된 전송, 받기 횟수를 다 쓴 전송, 24시간 넘게 완료되지 않은 업로드는 5분마다 자동 삭제됩니다.

## 로컬 개발

```bash
pip install -r requirements.txt
SENDPIC_DEV=1 SENDPIC_DATA=./data SENDPIC_BASE_URL=http://localhost:8095 SENDPIC_MIN_FREE_GB=0 \
  uvicorn app:app --port 8095
```

`SENDPIC_DEV=1`이고 카카오 키가 없으면 로그인 버튼이 테스트 사용자로 바로 로그인됩니다. 운영에서는 설정하지 마세요.

## 참고한 오픈소스 로직

- [LocalSend](https://github.com/localsend/localsend) / [protocol](https://github.com/localsend/protocol): 주변 기기 발견(별칭·기기 종류), 요청 → 수락/거절, 같은 망 직접 전송
- [PairDrop](https://github.com/schlagmichdoch/PairDrop): 브라우저에서 공인 IP 기준 같은 망 묶기 + WebRTC 신호 중계
- [PsiTransfer](https://github.com/psi-4ward/psitransfer): 오프셋 기반 이어 올리기(tus 방식), 1회 다운로드
- [Send (timvisee)](https://github.com/timvisee/send) / [SkySend](https://github.com/Skyfay/SkySend): 받기 횟수 제한, 보낸 사람 삭제, 내 전송 기록

코드는 새로 작성했으며 위 프로젝트의 소스를 포함하지 않습니다.
