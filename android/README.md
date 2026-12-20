# 샌드픽(SendPic) Android 앱

`s.withpic.app`(샌드픽 — 6자리 번호/QR/같은 Wi-Fi 파일 전송)을 띄우는 네이티브 WebView 앱입니다.

- 패키지: `app.withpic.send` · 앱 이름: 샌드픽 (영어 로케일: SendPic)
- `minSdk 26` · `targetSdk 36` · `compileSdk 36` · `versionCode 1` · `versionName "1.0.0"`
- 릴리스 키: 로컬 빌드 시 환경변수 `KS_FILE`, `KS_PASS`, `KS_ALIAS`, `KS_KEY_PASS`로 서명합니다.
  키스토어·비밀번호는 저장소에 넣지 않습니다(`*.jks`는 `.gitignore` 처리).

## 기능

- **다크/라이트 + Edge-to-Edge**: `setContentView` 후 시스템 바 설정(Android 16 크래시 방지), `WindowInsetsCompat`로 상태바·내비게이션바·키보드(IME)·디스플레이 컷아웃만큼 안쪽 여백. 라이트/다크 테마에 맞춰 상태바 아이콘과 배경색이 바뀝니다(`values`, `values-night`).
- **파일 선택**: `<input type="file">` → "파일에서 고르기"(SAF, 복수 선택 `EXTRA_ALLOW_MULTIPLE`) / "카메라로 찍기"(`ACTION_IMAGE_CAPTURE` + FileProvider) 선택 창. 카메라 권한은 선택했을 때만 런타임 요청.
- **WebView 권한**: `onPermissionRequest`는 `s.withpic.app` 출처의 카메라만 허용(런타임 권한). 마이크(`RECORD_AUDIO`)는 쓰지 않아 선언하지 않았고 요청도 거부합니다.
- **공유 → 샌드픽**: `ACTION_SEND` / `ACTION_SEND_MULTIPLE`(텍스트·파일 여러 개)을 받아 `/__native_share` 로컬 응답으로 웹에 전달 → 웹의 `sendpic-share` IndexedDB에 넣고 `/?share=1`로 이동(로그인 전이면 로그인 뒤 이어서 보내기).
- **다운로드**: http(s)는 `DownloadManager`(세션 쿠키·User-Agent 전달, `Downloads/SendPic/`에 저장). `blob:`/`data:`는 주입 스크립트가 384KB 청크(base64)로 JS 브리지(`SendPicAndroid`)에 넘겨 MediaStore(Android 10+) / 공용 Downloads(Android 9 이하)에 저장합니다.
- **카카오 로그인**: `/auth/kakao/login` → `kauth.kakao.com` 흐름을 WebView 쿠키와 함께 진행. `kakaotalk://`, `kakaokompassauth://`, `kakaoplus://`, `kakaolink://`, `intent://` 스킴을 처리하고 앱이 없으면 안내합니다.
- **내비게이션**: 우리 도메인(`s.withpic.app`)과 카카오 로그인 도메인만 앱 안에서 열고, 광고 등 외부 링크는 브라우저로 엽니다. PDF 미리보기(`/p/…`)는 외부 브라우저.
- **뒤로가기**: 웹 히스토리를 우선 사용.
- **오프라인/5xx**: 국문 재시도 화면.
- **Play 정책**: 불필요한 권한(`REQUEST_INSTALL_PACKAGES`, `RECORD_AUDIO`, `AD_ID`, VPN 등) 없음. 카메라는 `required="false"`, `WRITE_EXTERNAL_STORAGE`는 `maxSdkVersion="28"`만 사용.

## 빌드

```bash
cd android
# 로컬 예시 (JDK 17, Android SDK 36)
KS_FILE=/path/sendpic-release.jks KS_PASS=... KS_ALIAS=sendpic KS_KEY_PASS=... \
  ./gradlew :app:bundleRelease :app:assembleRelease
```

산출물:
- `app/build/outputs/bundle/release/app-release.aab` → Play Console 업로드용
- `app/build/outputs/apk/release/app-release.apk` → 직접 설치용(릴리스 서명)
- `app/build/outputs/apk/debug/app-debug.apk`
