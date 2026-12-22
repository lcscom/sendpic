# SendPic (샌드픽) — s.withpic.app

파일을 고르면 바로 **6자리 받을 번호(30초마다 바뀜)와 QR**이 나오는 파일 전송 웹앱입니다.

| 구분 | 동작 |
|---|---|
| 보내기 | 카카오 또는 구글 로그인 필수. 파일을 고르는 즉시 번호와 QR이 나오고, 업로드는 백그라운드에서 진행 |
| 받기 | 로그인 없음. 번호 6자리를 입력하거나 QR을 찍으면 받기 화면으로 이동해 개별 또는 ZIP으로 받음 |
| 같은 Wi-Fi | LocalSend처럼 "같은 Wi-Fi 기기" 목록 표시. 기기를 누르면 상대가 받기를 누른 뒤 WebRTC로 바로 전송(서버 미경유) |
| 번호 + 같은 Wi-Fi | 받는 사람이 같은 망이면 서버 업로드를 잠시 멈추고 기기끼리 바로 보낸 뒤, 보관용 서버 업로드를 이어감 |
| 보관 | VM 디스크 `/var/lib/sendpic`에 1시간/하루/7일(기본). 받기 횟수 제한(1번/5번) |
| 비밀번호 보호 | 보낼 때 비밀번호를 켜면, 받는 사람은 번호(또는 링크) + 비밀번호를 모두 알아야 받음. 비밀번호 전에는 파일 이름·크기도 비공개, 같은 Wi-Fi 바로 받기도 차단. scrypt 저장, 틀리면 번호와 같은 점진적 잠금 |
| 사진 앱에 저장 | 받는 화면에서 고른 사진·영상을 받아 공유 시트로 넘김 → 아이폰 "이미지 저장"으로 사진 앱에 바로 (ZIP보다 편함, 500MB까지). 아이폰은 누른 직후에만 공유를 허용해서 "준비 → 저장하기" 두 번 누르기 |
| 파일 추가 | 보낸 뒤에도 "이 번호로 파일 더 보내기" / 내 전송 "파일 추가" — 번호·링크 그대로, 열려 있는 받는 화면에 자동으로 나타남 |
| 바이러스 검사(선택) | `SENDPIC_CLAMD`를 넣으면 업로드가 끝난 뒤 clamd(INSTREAM)로 검사, 통과한 파일만 받기. 악성이면 받기 차단·보낸 사람에게 알림 |
| 운영 지표 | `/metrics` (Prometheus 형식: 전송 수·용량·디스크·접속 기기·받기 횟수). 같은 VM에서는 바로, 외부는 `SENDPIC_METRICS_TOKEN` |
| 받기 알림 | 받는 사람이 받기 시작·다 받음 → 보낸 사람 화면에 실시간 표시(기기 종류, 시각), 내 전송에서 받은 기록 다시 보기. IP 원문은 저장하지 않음 |
| 사진 썸네일 | 받는 목록에 서버가 240px로 줄인 썸네일 표시(첫 요청 때 만들어 저장, 휴대폰 회전 정보 반영) |
| 카카오톡 공유 | `KAKAO_JS_KEY`를 넣으면 번호 화면에 카카오톡 버튼. 링크를 메신저에 붙이면 미리보기 카드(파일 개수·보관 기한만, 파일 이름은 숨김) |
| 기간 연장 | 내 전송에서 보관 기간을 지금부터 다시 최대 기간으로 |
| 용량 한도 | 사용자별 보관 용량 한도 `SENDPIC_USER_QUOTA_GB` (기본 30GB) |
| 관리자 | `/admin` — 왼쪽 메뉴 + 오른쪽 내용의 관리 콘솔 (아래 "관리자 콘솔") |
| 광고 | 홈·받기 화면·업로드 대기 3자리. 직접 광고(이미지+주소, 기간·가중치)를 먼저, 없으면 구글 애드센스. 누르면 광고주 주소로 바로 이동. 사용자별 "광고 없음" 지원 |
| 광고 집계 | 노출은 광고가 화면에 절반 이상 1초 넘게 보였을 때만(IAB 표시 노출 기준), 클릭은 노출 때 받은 서명 토큰 1개당 1번 + 같은 IP 1분에 1번. 토큰 없이 클릭 주소를 직접 부르면 이동만 하고 집계 안 함. 자리별 7일 수치 |
| 보관 기간 | 모든 전송은 무료로 최대 하루 보관(1시간·하루 선택). 7일 보관은 보낸 뒤 "7일 보관하기"로 픽을 써서(기본 10픽). 합계 1GB 이상은 24시간 안에 무조건 삭제, 픽으로도 연장 불가. 사용자별 동시 보관 100GB |
| 픽 | 머리글에 보유 픽, 충전 화면(상품 '픽:원' 목록, 결제 주소가 있으면 회원번호·상품을 붙여 이동, 없으면 준비 중+문의처), 가입 축하 픽(선택), 모든 증감은 픽 기록·감사 로그 |
| 사진 갤러리 | 받는 화면에서 사진·동영상이 2개 이상이면 격자로(폰 3열, 넓은 화면 자동), 사진/목록 전환(기기에 기억). 칸마다 고르기, Shift 범위·Ctrl/⌘ 선택, 고른 것만 ZIP·사진 앱 저장. 누르면 크게 보기: 1600px 사진으로 빠르게·원본 보기, 좌우 스와이프·화살표 키, 아래로 내려 닫기, 휴대폰 '뒤로'는 크게 보기만 닫음, 동영상 재생. 썸네일 240·480·1600px(서버 캐시, 동시 생성 2개, 위치 정보 등 메타데이터 제거), 아이폰 HEIC(pillow-heif)·동영상 첫 장면(ffmpeg) 지원 |
| 테더링·망 전환 | 기기끼리 바로 보내기 짝을 공인 IP가 아니라 전송 번호로 맺음 → 핫스팟을 켠 폰(셀룰러 IPv6)과 붙은 노트북(IPv4)처럼 망이 갈려도 연결. 망이 바뀌면(Wi-Fi↔셀룰러↔핫스팟) 진행 중인 조각을 바로 끊고 새 망으로 재전송, 25초 정체 감지, 조각 크기에 맞춘 시간 제한, 업로드 완료·전송 생성은 연결될 때까지 재시도, 실시간 연결은 20초 keepalive + 지수 백오프·지터. 바로 보내는 동안 서버 업로드도 1개로 계속(끊겨도 서버본이 남음), DataChannel 은 상대 max-message-size 안에서 64KB·8MB 버퍼 |
| 연결 진단 | 화면 아래 "연결 진단": 서버 응답 시간·내려받기·올리기 속도·실시간 연결·WebRTC 후보(같은 망/인터넷 경유/막힘)·네트워크 종류를 재고 할 일을 알려 줌, 결과 복사 |
| 개인정보 | 주변 기기 목록에 카카오 닉네임 대신 무작위 이름 (같은 통신사 공인 IP 를 쓰는 낯선 사람에게 이름이 보이지 않게) |
| 조각 무결성 | 브라우저가 조각마다 SHA-256을 계산해 보내고(WebCrypto), 서버가 다르면 저장하지 않고 422 → 그 조각만 자동으로 다시 보냄 |
| 신고·공지 | 받는 화면 "신고하기"(사유 6가지) → 관리자 신고함. 관리자가 공지를 켜면 모든 화면 위에 띠로 표시(닫으면 문구가 바뀔 때까지 숨김) |
| 개인정보처리방침 | `/privacy` — 보관 기간·쿠키·광고·신고 안내 (문의처는 관리자 설정) |
| 골라 받기 | 여러 파일을 받을 때 체크박스로 필요한 것만 선택 → 1개면 그 파일, 여러 개면 고른 것만 ZIP (`/d/<id>/all.zip?ids=…`), 받기 횟수도 고른 파일만 차감 |
| 화면 | 크리스탈 글래스 UI(오로라 배경·유리 패널, 라이트=펄/다크=나이트), 폰 320px~태블릿·PC 반응형(720px 이상 두 단), 동작 줄이기 설정 존중 |
| 폴더 보내기 | PC에서 폴더를 고르거나 끌어놓으면 하위 폴더까지 경로 유지, ZIP으로 받을 때 폴더 구조 그대로 |
| 텍스트·링크 보내기 | 붙여 넣은 텍스트를 번호로 전달, 받는 쪽은 바로 보기·복사·링크 열기 (최대 10만 자) |
| 미리보기 | 받는 쪽에서 파일 이름을 누르면 사진·동영상·음악·PDF·텍스트를 받기 전에 확인 (받기 횟수 제한 파일은 제외) |
| 이어 올리기 | 업로드 도중 새로고침·앱 종료 후 같은 파일을 다시 고르면 서버에 있는 조각은 건너뛰고 남은 부분만 올림 |
| Android 공유 | 홈 화면에 추가(PWA)하면 갤러리·브라우저의 "공유 → SendPic"으로 바로 보내기 (iOS Safari는 웹앱 공유 대상 미지원) |
| 보안 | 번호 30초 만료, 틀린 번호 15번이면 10분 잠금 → 반복 시 2배씩 최대 24시간, 받기 링크는 추측 불가한 22자 ID, HMAC 서명 세션 쿠키, WebSocket 출처 검사, 미리보기는 CSP sandbox + nosniff |
| 보안 헤더 | 다른 사이트의 변경 요청 차단(Origin·Sec-Fetch-Site 검사, CSRF), 다른 사이트에 화면 끼워 넣기 차단(X-Frame-Options·frame-ancestors, 클릭재킹), Permissions-Policy, HTTPS면 HSTS |
| 남용 방지 | 사용자별 시간당 전송 수 제한(기본 60건, 넘으면 429 + Retry-After) |
| 다국어 | 한국어·영어·중국어(간체)·일본어·스페인어. 처음엔 브라우저 언어로(그 밖의 언어는 영어), 화면 아래 🌐 언어 고르기로 바꾸면 1년 기억(`sp_lang` 쿠키). 서버가 HTML을 번역해서 보내 깜빡임 없음, 서버 오류 메시지·링크 미리보기 카드·개인정보처리방침·주변 기기 무작위 이름까지 번역, 날짜·시각은 그 언어 형식. 사전은 `i18n_catalog.py`(한국어 문장 → 4개 언어), `{n\|단수\|복수}` 복수형 지원. 관리자 콘솔은 한국어 |
| 받기 알림(웹 푸시) | 보낸 뒤 "알림 받기"를 누르면, 받는 사람이 다 받았을 때 화면을 꺼 둬도 폰으로 알림(받는 기기·파일, 보낸 사람 언어로). 같은 전송은 20초에 한 번으로 묶음, 화면을 보고 있으면 띄우지 않음, 누르면 내 전송으로. 라이브러리 없이 cryptography 로 VAPID 서명·aes128gcm 암호화(RFC 8291/8292) 구현(`webpush.py`), 키는 처음 실행 때 만들어 DB에 저장, 푸시 서버는 FCM·Mozilla·Apple·Windows 만 허용(SSRF 방지), 끝난 구독(404·410)은 자동 정리. 안드로이드 크롬·PC 브라우저, 아이폰은 홈 화면에 추가한 앱(iOS 16.4+)에서. 관리자 설정 "받기 알림"으로 끄기 |
| 붙여 넣기·끌어놓기 | PC에서 Ctrl/⌘+V로 캡처 이미지·파일을 붙여 넣으면 바로 보내기(이름에 시각 붙임), 글을 붙여 넣으면 텍스트 보내기 창. 화면 어디에 끌어놓아도 보내기. 입력 칸에 붙여 넣는 건 그대로 |
| 이 기기에서 받은 전송 | 받기 탭에 최근 받은 전송 20개(보관 기간이 남은 것만) — 번호 없이 다시 열기, 기록 지우기. 기기(localStorage)에만 저장 |
| 응답 압축 | 화면·스크립트·JSON 은 gzip, 파일 내려받기·미리보기·썸네일은 압축하지 않음(Range 이어받기 유지) |
| 접근성 | WCAG 2.1 AA 대비(보조 글자색·삭제 버튼 색 조정), 보이는 글자와 음성 이름 일치. E2E 가 화면마다 axe-core 로 검사 |
| 자동 업데이트 | GitHub main 을 3분마다 확인해 새 커밋이 있으면 받아 설치(systemd 타이머 `sendpic-autoupdate.timer`). 새 버전이 실행되지 않으면 이전 버전으로 자동 되돌리고, 그 커밋은 더 새 커밋이 올라올 때까지 자동으로 다시 설치하지 않음. 관리자 > 시스템 > 업데이트에 실행 중인 버전·GitHub 최신·마지막 확인·결과, '지금 업데이트' 버튼(웹 앱은 요청 파일만 만들고 root 의 `sendpic-update-now.path` 가 실행 — 웹에 root 권한 없음), 자동 업데이트 켜기/끄기. 기록은 `/var/lib/sendpic/update.log` |
| 카카오 로그인 진단 | 로그인 실패 때 카카오 오류 코드(KOE006·KOE010·KOE101 등)와 단계를 저장해 관리자 > 연동에 원인·해결 방법 표시, '카카오 연결 점검' 버튼(키·Client Secret 확인), 사이트 주소(=Redirect URI 기준)를 관리자 화면에서 변경 |
| 바로 공유 | 보낸 화면과 '내 전송' ⋯ 메뉴에서 카카오톡·이메일·문자·기기 공유 시트로 링크·번호 전달 (카카오 JS 키가 없으면 링크 복사 후 안내) |
| 구글 로그인 | 관리자 > 연동에 OAuth 클라이언트 ID·보안 비밀을 넣으면 '구글로 시작하기' 표시. 회원번호는 `google:<sub>`, 관리자 허용 목록에도 같은 형식으로 추가 |
| 공용 저장소 | 관리자 > 연동에서 Cloudflare R2(무료 구간 월 10GB, 내보내기 무료) 또는 AWS S3 버킷 연결. 업로드 완료 뒤 버킷으로 옮기고 서버 사본 삭제, 받기는 서명된 임시 주소(15분)로 직접 다운로드 |
| 내 저장소 | 카카오·구글 로그인 사용자가 계정 메뉴 > 내 저장소에서 자기 R2·S3 버킷 연결. 연결하면 내 전송은 내 버킷에 보관, 서버 한도 미적용. 키는 AES-GCM 으로 암호화 저장, 화면에 다시 보여 주지 않음. 엔드포인트는 계정 ID·리전으로만 만들어 임의 주소 연결 불가 |
| 첫 화면 | 메뉴·탭 없이 한 화면. 로그인 전: 로그인 + 번호 6자리 칸(다 넣으면 바로 받음). 로그인 후: 파일 고르기와 텍스트 칸이 함께, 보내기 옵션·번호로 받기는 접힌 줄, 아래에 내 전송 최근 3개(카드에서 바로 '번호 받기'·'+ 파일 추가', '모두 보기'에서 찾기·선택 삭제·통계). 같은 Wi-Fi 기기는 있을 때만 나타남. 항상 흰 바탕이고 삼성 인터넷·크롬의 강제 다크를 `color-scheme: only light` 로 막음 |
| 옛 브라우저 호환 | `tools/css_compat.py` 가 Chrome 70(Android 8 WebView)·iOS 12~14 에서 깨지는 CSS(대체 없는 clamp/min/max, flex gap, inset, aspect-ratio, :focus-visible 묶음)를 CI 에서 막고, flex gap 대체 여백을 `@supports not (inset:0)` 블록으로 자동 생성(`--write`). `--simulate` 로 옛 브라우저가 보는 CSS 를 만들어 브라우저 테스트. `interactive-widget` 뷰포트 값은 크롬 계열에만 |
| 파일 요청 링크 | 계정 메뉴 > 파일 요청 링크: 제목·기간(하루/7일/30일)으로 링크(`/u/…`)를 만들면, 받은 사람이 로그인 없이 나에게 파일을 올림. 올라오면 내 전송에 '○○님이 올림'으로 들어오고 알림. 업로드는 전송별 서명 토큰으로만, 다 올린 뒤에는 막힘. 받을 종류(모든 파일/사진·동영상/문서), 이름 필수, 안내 문구를 정할 수 있고 서버에서도 확장자로 검사. 마감 버튼. 손님 업로드는 주인 보관 한도의 절반까지, 올리다 만 것은 6시간 뒤 정리 |
| 보낸 뒤 설정 바꾸기 | 내 전송 > ⋯ > 설정 바꾸기: 비밀번호·받기 횟수·한 기기·메모를 링크 그대로 바꿈 (`PATCH /api/transfers/{id}`). 비밀번호를 바꾸면 예전에 푼 사람도 다시 넣어야 함. 한 기기로 묶인 전송은 다른 기기로 바꿔 줄 수 있음 |
| 새 링크로 바꾸기 | 파일을 다시 올리지 않고 주소만 새로 만듦. 예전 링크·번호는 바로 무효 |
| 파일 하나 빼기·여러 개 삭제 | 보낸 전송에서 파일 하나만 지우기(마지막 하나는 전송 삭제로), 내 전송에서 여러 개 골라 한꺼번에 삭제 |
| ZIP 안 보기 | 받기 전에 압축 파일 이름을 누르면 안에 든 파일 목록과 풀었을 때 크기를 보여 줌(최대 300개). 목차만 읽고 풀지 않음, 받기 횟수에 안 셈. 한글 윈도우 CP949 이름 지원 |
| 사진 찍어 보내기 | 휴대폰에서만 보임. 카메라가 바로 열리고 찍으면 전송 시작 |
| 터미널에서 보내기 | 계정 메뉴 > 터미널에서 보내기: 개인 토큰(한 번만 표시, SHA-256 으로 저장) → `curl -T 파일 -H "Authorization: Bearer 토큰" https://s.withpic.app/api/cli/` 한 줄로 번호·링크. 파일 1개 95MB까지(Cloudflare 요청 한도), `?hours=1`, JSON 응답 |
| 터미널 큰 파일 | `curl -fsSL https://s.withpic.app/sendpic.sh -o sendpic && chmod +x sendpic` → `SENDPIC_TOKEN=sp_… ./sendpic [-H 시간] 파일…`: 여러 파일·95MB 넘는 파일을 조각으로 올리고(조각마다 6번 재시도) 번호·링크 출력. curl·dd 만 필요. 관리자 > 사용자에서 '토큰·요청 링크 끊기'(차단 시 자동) |
| 관리자 2단계 인증 | 관리자 > 시스템 > 2단계 인증: 인증 앱(OTP, RFC 6238) QR 연결. 켜면 비밀번호 로그인에 6자리 코드 필요, 같은 코드 재사용 거절 |
| 2단계 인증 복구 | 켤 때 복구 코드 8개를 한 번만 표시(각 1회용, 해시로 저장). 앱과 복구 코드를 모두 잃으면 서버에서 `sudo python3 /opt/sendpic-src/tools/totp_off.py`. 비밀값은 AES-GCM 으로 암호화 저장 |
| 외부 백업·복원 | 공용 저장소(R2·S3)를 연결하면 매일 DB 백업을 AES-GCM 으로 암호화해 버킷 `sendpic/_backup/` 에도 보관(최근 N개). 되돌리기: `sudo /opt/sendpic/venv/bin/python /opt/sendpic-src/tools/restore_backup.py [파일]` (목록·무결성 검사·지금 DB 보관). `.enc` 는 `/etc/sendpic.env` 의 SENDPIC_SECRET 이 필요하니 따로 보관 |
| 받기 횟수 제한 | 확인·차감을 한 번에 처리해 동시 요청도 한도를 넘지 않음. `Range` 로 중간부터 받는 요청은 이미 받기 시작한 사람만 이어받기로 인정, ZIP 은 늘 1회. 횟수를 다 쓴 뒤 15분은 이어받을 수 있게 남긴 다음 삭제 |
| 회원 탈퇴 | 계정 메뉴 > 회원 탈퇴 또는 `/#leave`(스토어에 넣을 계정 삭제 주소). 보낸 파일·요청 링크·저장소 키·알림·통계·계정을 바로 삭제. 픽 내역 5년·신고 1년은 가명으로 보관 후 자동 삭제 |
| 한 기기에서만 | 보내기 옵션: 링크가 퍼져도 처음 연 기기 1대에서만 받기(기기 쿠키 해시로 고정). 썸네일·미리보기·ZIP·직접 전송까지 적용, 보낸 사람 본인은 늘 가능 |
| HEIC → JPG | 받기 목록에서 아이폰 사진(HEIC)을 'JPG'로 바로 받기 (서버 변환, 회전 보정) |
| 파일 지문 | 업로드가 끝나면 파일별 SHA-256 계산(저장소로 옮기기 전에도). 받기 목록 '지문'에서 값·확인 명령(certutil/shasum) |
| 내 전송 통계 | 이번 달 보낸 건수·용량·받아 간 횟수·요청함으로 받은 수, 보관 용량 막대 |
| 중복 제외 | 같은 파일(이름·크기·수정 시각·경로)을 두 번 골라도 한 번만 보냄 |
| QR 이미지 | 보낸 화면 'QR 이미지': 링크 QR + 받는 법 + 보관 기한을 PNG 한 장으로 (폰은 공유 시트) |
| 한마디 답장 | 받는 사람이 '잘 받았어요 👍' 등 100자 답장 → 보낸 화면 실시간 표시·알림·내 전송 카드 (전송당 IP별 시간당 3번, 봇 감지 적용) |
| 메모 | 보낼 때 받는 사람에게 남길 말(200자·3줄). 받는 화면 위에 표시, 비밀번호 전송은 연 뒤에만 |
| 사진 줄여 보내기 | 보내기 옵션 '사진: 원본/빠르게'. 빠르게는 긴 변 2560px JPEG(품질 0.85)로 줄여 보냄 — 회전 반영, 위치 정보 등 메타데이터 제거, 더 커지면 원본 유지. 선택은 기기에 기억 |
| QR 찍어서 받기 | 받기 탭의 카메라 버튼(BarcodeDetector 지원 브라우저: 안드로이드·맥 크롬 등). 이 사이트의 받기 주소만 따라감. 아이폰은 기본 카메라 |
| 찾기·정렬 | 내 전송: 이름 찾기, 전체·안 받음·받음(4개 이상일 때). 받기 화면: 파일 9개 이상이면 이름 찾기·이름순·큰 파일부터·종류별 |
| 만료 임박 알림 | 아무도 받지 않은 채 1시간 안에 지워질 전송 → 보낸 사람에게 푸시 한 번 |
| 빠른 재방문 | 서비스 워커가 화면 파일(/static, 버전 붙은 주소)을 캐시하고, 오프라인이면 마지막 첫 화면을 보여 줌. 파일 내려받기·API 는 캐시 안 함 |
| 관리자 실시간 현황 | 대시보드 맨 위: 지금 올리는 중·열려 있는 화면·오늘 전송/받기/가입 (10초마다) |
| 내 전송 다시 받기 | 카카오로 로그인한 보낸 사람 본인은 보관 기간이 남은 자기 전송을 어느 기기에서든 번호·비밀번호 없이 받음(내 전송의 ↓ 버튼). 받기 횟수 제한·미리보기 제한 없음, 받기 횟수·받은 기록·받기 알림에 세지 않음. 남은 그대로 번호·비밀번호 필요 |
| 운영 자동화 | 하루 한 번 DB 자동 백업(최근 7개, `/var/lib/sendpic/backups`), 받기 기록·처리된 신고 90일·감사 로그 1년 지나면 정리, `/healthz`는 DB·디스크 여유까지 확인해 문제 있으면 503 |

## 사용자 흐름

```mermaid
flowchart TD
  A[s.withpic.app] --> B{로그인했나요?}
  B -- 아니요 --> C[로그인 / 번호 6자리 칸]
  C -- 카카오·구글 --> D
  C -- 번호 6자리 --> R[받기]
  Q[QR·링크] --> R
  B -- 예 --> D[파일 고르기 + 텍스트 칸]
  D -- 고르면 바로 --> E[번호·QR·공유]
  E -- 여기에 파일 더 추가 --> E
  D --> M[내 전송 최근 3개]
  M -- 번호 받기 / + 파일 추가 --> E
  E -. 번호·링크 전달 .-> R
```

## 1. 설치 (Ubuntu VM)

```bash
git clone https://github.com/lcscom/sendpic.git && cd sendpic
sudo bash install.sh            # 포트 변경: sudo PORT=8095 bash install.sh
sudo nano /etc/sendpic.env      # KAKAO_REST_API_KEY, KAKAO_CLIENT_SECRET 입력
sudo systemctl restart sendpic
```

업데이트: `git pull && sudo bash install.sh` (설정 파일·데이터는 유지)

### Docker로 실행 (선택)

```bash
cp sendpic.env.example .env      # 카카오 키 등 입력
docker compose up -d --build     # 127.0.0.1:8095, 데이터는 sendpic-data 볼륨
```

### 바이러스 검사 켜기 (선택)

```bash
sudo apt-get install -y clamav-daemon
# /etc/clamav/clamd.conf 에서 큰 파일도 검사되도록 (기본 25M~100M 이면 큰 파일은 검사 실패로 처리됨)
#   StreamMaxLength 4000M / MaxScanSize 4000M / MaxFileSize 4000M
sudo systemctl restart clamav-daemon
echo "SENDPIC_CLAMD=/run/clamav/clamd.ctl" | sudo tee -a /etc/sendpic.env
sudo usermod -aG clamav sendpic && sudo systemctl restart sendpic
```

## 관리자 콘솔 (`/admin`)

| 메뉴 | 할 수 있는 일 |
|---|---|
| 대시보드 | 전송 품질(바로 보내기 성공률·연결된 길: 같은 Wi-Fi·핫스팟 안/인터넷 경유, 망 전환 후 이어 올림, 조각 재전송), 보관 전송·디스크·24시간 받기·처리할 신고, 최근 14일 새 전송/올린 용량/받기/광고 클릭 차트(막대에 올리면 일별 값), 일별 숫자 표, 최근 90일 CSV(엑셀에서 한글 안 깨짐). 30초마다 자동 갱신 |
| 전송 | 번호·보낸 사람 검색, 올리는 중/신고됨/비밀번호 필터, 파일·받은 기록 보기, 삭제, 여러 개 골라 한꺼번에 삭제, 500건씩 더 불러오기, CSV |
| 신고 | 처리 전/전체, 받기 화면 열어 보기, 기각 / 전송 삭제 / 삭제 + 보낸 사람 차단 |
| 사용자 | 차단·차단 풀기(자기 자신은 차단 불가), 광고 없음, 전송 모두 삭제 |
| 픽 | 잔액 합계·사용·지급, 픽 기록 300건, 연장 가격·픽 보관 기간·가입 축하 픽·상품·결제 주소 설정. 지급·회수는 사용자 메뉴의 "픽 지급" |
| 광고 | 자리별 7일 노출·클릭률, 직접 광고 등록·수정·켜기/끄기·삭제(이미지 2MB, 권장 1200×500), 노출·클릭·클릭률·7일 수치, CSV, 애드센스 게시자 ID·광고 단위 |
| 연동 | 카카오 REST API 키·Client Secret·JavaScript 키, ClamAV 주소, /metrics 토큰을 화면에서 입력(저장 즉시 적용, 키 원문은 다시 보여 주지 않음). 카카오 디벨로퍼스에 넣을 사이트 도메인·Redirect URI 복사 |
| 설정 | 보관 기간·번호 유효 시간·용량·파일 수·사용자 한도·시간당 전송 수·디스크 여유·허용/관리자 회원번호·카카오 JS 키·검사 정책·자동 백업 개수·기록 보관 기간 — 저장 즉시 적용, 항목별 기본값 되돌리기 |
| 공지 | 문구·종류(안내/주의)·링크, 미리 보기 |
| 오류 | 사용자 브라우저의 자바스크립트 오류 (같은 오류는 하루 한 줄로 묶어 횟수, 30일 보관) |
| 감사 로그 | 관리자 작업 기록 (누가·언제·무엇을) |
| 시스템 | 관리자 비밀번호 바꾸기(해시 저장, 바꾸면 다른 곳 로그인 끊김), 버전·DB 크기·연동 상태, 지금 백업 받기, 자동 백업 목록에서 골라 받기 |

로그인은 두 가지입니다. 휴대폰에서는 화면 폭이 좁으면 왼쪽 메뉴가 위쪽 가로 메뉴로 바뀝니다.

- 카카오: `SENDPIC_ADMIN_KAKAO_IDS`(또는 설정 화면의 관리자 회원번호)에 있는 계정. 업로드 허용 목록과 무관하게 로그인됩니다.
- 비밀번호: `/etc/sendpic.env`에 `SENDPIC_ADMIN_PASSWORD=긴-비밀번호` (12시간 유지, 틀리면 번호와 같은 점진적 잠금)

### 애드센스 연결

1. 애드센스에 `s.withpic.app` 사이트 추가 → 관리자 > 광고 > 게시자 ID(`ca-pub-…`) 저장 → `/ads.txt`가 자동 생성
2. 애드센스 > 광고 > 광고 단위 기준 > 디스플레이 광고 3개(홈·받기·업로드 대기)를 만들고 `data-ad-slot` 숫자를 각 칸에 저장
3. 승인 전까지는 직접 광고만 보여도 됩니다. 애드센스 심사에는 `/privacy` 페이지와 문의처(설정 > 정책)가 필요합니다

## VM 새로 설치 (Ubuntu 24.04, 원클릭)

새 VM에 SSH로 들어가 한 줄:

```bash
curl -fsSL https://raw.githubusercontent.com/lcscom/sendpic/main/deploy/setup-vm.sh | sudo bash
```

호스트 이름 변경 → 디스크 전체로 확장(LVM·파티션) → 업데이트·스왑·방화벽 → 설치 → 예전 데이터 복원 → 키 입력 → 네트워크 튜닝 → ClamAV(선택) → Cloudflare Tunnel → `sendpic-update` → 점검 → 고정 IP(선택) 순서로 진행하고, 모르는 항목은 Enter로 넘어가요. 묻지 않고 돌리려면 스크립트 머리말의 환경변수(`NEW_HOSTNAME`, `CF_TUNNEL_TOKEN`, `STATIC_IP` 등)를 넘기고 `ASSUME_YES=1`.

- 예전 VM에서 옮기기: 예전 VM에서 `sudo bash deploy/export-data.sh --final` → 만든 파일을 새 VM에 복사 → 설치 중 '복원할 파일 경로'에 입력 (카카오 키·서명 비밀값도 이어받아 사용자 재로그인 불필요)
- vCenter 인벤토리 이름: `deploy/rename-vm.ps1 -VCenter <vCenter> -OldName <지금 이름> -NewName kr-sendpic` (PowerCLI)
- 업데이트: `sudo sendpic-update`

## 2. 카카오 디벨로퍼스 설정

1. 내 애플리케이션 → 앱 추가 → **REST API 키**를 `KAKAO_REST_API_KEY`에 넣기
2. 앱 설정 → 플랫폼 → Web → 사이트 도메인 `https://s.withpic.app`
3. 카카오 로그인 → 활성화 ON → Redirect URI `https://s.withpic.app/auth/kakao/callback`
4. (선택) 구글: Google Cloud 콘솔 > 사용자 인증 정보 > OAuth 클라이언트 ID(웹) → 승인된 리디렉션 URI `https://s.withpic.app/auth/google/callback` → 관리자 > 연동에 ID·보안 비밀 입력
5. (선택) Cloudflare R2: 버킷 생성 → API 토큰 관리 > Object Read & Write 토큰 → 관리자 > 연동 > 공용 저장소에 계정 ID·버킷·키 입력 후 '연결하고 저장'
4. 동의항목 → 닉네임, 프로필 사진
5. (선택) 카카오톡 공유: 앱 키 → JavaScript 키를 `KAKAO_JS_KEY`에, JavaScript SDK 도메인에 `https://s.withpic.app` 등록
6. 보안 → Client Secret 사용 시 `KAKAO_CLIENT_SECRET`에 입력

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

## 5. 대용량 속도 (서버 경유)

| 방법 | 동작 |
|---|---|
| 파일 크기별 조각 | 64MB 미만 4MB, 256MB 미만 8MB, 1GB 미만 16MB, 그 이상 32MB (휴대폰은 최대 8MB). 큰 파일일수록 요청 수와 왕복이 줄어듦 |
| 병렬 조각 업로드 | 파일을 조각으로 나눠 **동시에 여러 개** 올림. 서버는 미리 크기를 잡아 둔 파일에 조각을 제자리(`pwrite`)로 기록해서 순서가 섞여도 됨 (S3 multipart / tus concatenation 방식) |
| 동시 개수 자동 조절 | 휴대폰 2→최대 4개, PC 3→최대 6개. 3초마다 속도를 재서 빨라지면 늘리고 느려지면 되돌림. 오류가 나면 절반으로 줄이고 그 조각만 다시 보냄. 429/503이면 `Retry-After`만큼 쉬었다가 재개 |
| 올라오는 대로 받기 | 받는 사람이 업로드 완료를 기다리지 않음. 앞에서부터 이어진 부분까지 바로 흘려보내므로 전체 시간이 "업로드+다운로드"에서 "둘 중 긴 쪽" 정도로 줄어듦. ZIP도 같은 방식 |
| 이어받기 | 다 올라온 파일은 HTTP Range 지원 → 끊기면 이어받기, 다운로드 관리자의 분할 받기 가능 |
| 서버 처리 | 디스크 쓰기를 별도 스레드로 넘겨 동시 요청끼리 막지 않음, uvloop + httptools |
| VM 튜닝(선택) | `sudo bash tune-network.sh` — QUIC용 UDP 버퍼 7.5MB(quic-go 권장), TCP BBR + fq. 되돌리기 `--undo` |

로컬 측정 (64MB, 지연 프록시로 RTT 60ms 재현):

| 조건 | 동시 1개 (기존) | 동시 3개 | 동시 6개 |
|---|---|---|---|
| 지연만 있음 | 89 MB/s | 153 MB/s | 205 MB/s |
| 연결당 6MB/s 상한 | 5.3 MB/s | 14.3 MB/s | 21.4 MB/s |

병렬은 **연결 하나가 회선을 다 못 쓰는 경우**(지연이 크거나 경로 중간에 흐름당 제한이 있는 경우)에 효과가 큽니다. 보내는 사람의 업로드 회선 전체가 이미 꽉 차 있으면 더 빨라지지 않으며, 자동 조절이 동시 개수를 늘리지 않습니다.

**Cloudflare Tunnel 팁**
- 요청당 본문 상한: Free/Pro 100MB → 조각을 8MB로 보내므로 해당 없음 (`SENDPIC_CHUNK_MB`로 조절, 100 미만)
- 터널 프로토콜은 QUIC가 기본·권장입니다. 회사망 등에서 UDP가 막히거나 느리면 `cloudflared tunnel run --protocol http2 <터널>`로 바꿔 비교해 보세요.
- 같은 VM에서 실제 속도 비교: 큰 파일을 보내며 화면의 "MB/s, 동시 N개" 표시 확인

## 6. 같은 Wi-Fi 판정

브라우저는 LocalSend가 쓰는 UDP 멀티캐스트(224.0.0.167:53317)와 LAN HTTPS 서버를 쓸 수 없습니다. 그래서 서버가 같은 공인 IP(IPv6는 /64 대역)인 기기끼리 묶고, 연결 신호(offer/answer/ICE)만 중계합니다. 파일 데이터는 기기끼리 바로 오갑니다. 회사처럼 공인 IP 하나를 여럿이 쓰는 망에서는 다른 사람 기기도 보일 수 있지만, 받는 쪽이 받기를 눌러야만 전송되고, 보내기는 로그인 사용자만 가능합니다.

## 7. 운영

```bash
journalctl -u sendpic -f                 # 로그
du -sh /var/lib/sendpic/files            # 사용량
sudo systemctl restart sendpic
```

만료된 전송, 받기 횟수를 다 쓴 전송, 24시간 넘게 완료되지 않은 업로드는 5분마다 자동 삭제됩니다.

## 테스트

```bash
pip install -r requirements.txt -r requirements-dev.txt
python tools/i18n_keys.py --check   # 화면·서버의 모든 한국어 문장이 4개 언어로 번역됐는지, {자리표시자}가 맞는지
pytest -q                           # API·다국어·푸시(암호화 왕복·VAPID 서명 검증)·압축 자동 테스트 70개
npm i --no-save acorn@8 && node tools/check_es2017.js   # 구형 기기(iOS 15·Android 10)가 못 읽는 문법·함수 검사

# 브라우저 E2E: 실제 서버를 띄워 5개 언어 × 320px·375px·데스크톱으로
# 로그인 → 사진 3장+파일 보내기 → 다른 기기에서 번호로 받기 → 갤러리·크게 보기 → 바이트 그대로 받기·ZIP 확인.
# 화면마다 JS 오류, 가로 넘침, 화면 밖으로 나간 버튼, 잘린 글자, 번역 안 된 한국어, 접근성(axe-core, WCAG AA)을 검사하고 스크린숏을 남김.
# 붙여 넣기 보내기·받은 전송 목록·받기 알림 줄도 확인
pip install playwright && python -m playwright install chromium && npm i --no-save axe-core@4
E2E=1 E2E_BROWSER=chromium E2E_SHOTS=shots pytest -q tests/e2e
```

GitHub에 올릴 때마다 `.github/workflows/test.yml`이 위 검사를 모두 돌리고, E2E는 Chromium과 WebKit(사파리 엔진) 둘 다로 돌려 스크린숏을 아티팩트로 남깁니다.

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
- [AirBridge](https://github.com/ursishant/airbridge) (MIT): 파일 크기별 조각 크기, 파일 지문으로 서버의 받은 조각을 조회해 이어 올리기, 폴더 트리 유지, 클립보드(텍스트) 공유, Quick Look 미리보기(sandbox CSP·nosniff), PWA 공유 대상, WebSocket 출처 검사(CSWSH), 점진적 잠금, Retry-After 처리

코드는 새로 작성했으며 위 프로젝트의 소스를 포함하지 않습니다.

## 보안 진단 조치 (2026-12-20 보고서)

| ID | 항목 | 조치 |
|---|---|---|
| F1 | CSP script-src 부재 | HTML 응답마다 새 nonce 로 `script-src 'nonce-…' 'strict-dynamic' 'self' https:`, `script-src-attr 'none'`, `worker-src`·`manifest-src`·`form-action 'self'`. 모든 `<script>` 에 nonce, JS 의 인라인 `onerror` 는 위임 리스너로 교체. 카카오 SDK·애드센스는 strict-dynamic 으로 허용 |
| F2 | CSV 수식 주입 | `= + - @ 탭 CR`(전각 포함)으로 시작하는 셀 앞에 `'` — 모든 내보내기에 공통 적용 |
| F3 | 6자리 PIN 분산 대입 | 모든 IP 합산 10분 실패가 기준(기본 120) 넘으면 급증: IP당 3번 허용, 감사 로그·대시보드 경고. 설정 > 보안 '번호 실패 급증 기준' |
| F4 | 공인 IP 주변 기기 그룹핑 | 같은 공인 IP 기기가 기준(기본 6대) 넘으면 공유 IP 로 보고 목록 숨김·시그널 차단 (번호·QR 전송은 그대로). 0이면 기능 끔 |
| F5 | `__CONFIG__` `<` 미이스케이프 | 인라인 JSON 의 `< > &` U+2028/2029 를 `\uXXXX` 로 봉인 |
| F6 | 자동 업데이트 공급망 | '설치 전 승인' 모드(확인만, 설치는 관리자 버튼). `/etc/sendpic/allowed_signers` 가 있으면 SSH 서명이 맞는 커밋만 설치 — 설치 스크립트 실행 전에 확인 |
| F7 | 비밀값·DEV 기본값 | SENDPIC_SECRET 이 없으면 데이터 폴더 `.secret`(0600)에 한 번 만들어 유지. `SENDPIC_DEV=1` 은 사이트 주소가 로컬일 때만 동작. 관리자 > 시스템 '보안 점검' 카드에서 서명 키·DEV·HTTPS·관리자 비밀번호 세기·CSP·업데이트·대입 감시 상태 확인 |
| + | 봇 감지 | Cloudflare Turnstile 사람 확인(관리자 > 연동에 키 입력). 기본 '의심될 때만': 자동화 도구 UA·`navigator.webdriver`·같은 IP 3번 실패·대입 급증일 때 번호 받기·전송 비밀번호·신고·관리자 로그인 앞에서 확인, 통과하면 IP에 묶인 30분 쿠키. 키가 없으면 자동화 도구로 보이는 요청만 거절 |

커밋 서명 확인 켜기 (선택):
```bash
# 커밋에 쓰는 SSH 공개키를 등록 (형식: 이메일 키타입 공개키)
sudo mkdir -p /etc/sendpic
echo "you@example.com ssh-ed25519 AAAA..." | sudo tee /etc/sendpic/allowed_signers
# 로컬에서 서명 커밋: git config commit.gpgsign true; git config gpg.format ssh; git config user.signingkey ~/.ssh/id_ed25519.pub
```

