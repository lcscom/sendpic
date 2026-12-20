# 샌드픽(SendPic) iOS 앱

`s.withpic.app`(샌드픽 — 6자리 번호/QR/같은 Wi-Fi 파일 전송)을 `WKWebView`로 띄우는 iPhone + iPad 유니버설 앱입니다.

- 번들 ID: `app.withpic.send` · 앱 이름: 샌드픽 (영어: SendPic)
- iOS 16.0+ · Swift 5.9 · `MARKETING_VERSION 1.0.0` · `CURRENT_PROJECT_VERSION 1` · 팀 `S7224PG95Q`
- 프로젝트 생성: `brew install xcodegen && cd ios && xcodegen generate`
- CI: `.github/workflows/ios.yml`(템플릿: `ios/ci/ios.yml`) → `ios/ci/testflight.sh`
  - 항상: 시뮬레이터 빌드(서명 없음)로 Swift 컴파일 확인
  - `APPLE_TEAM_ID`, `ASC_KEY_ID`, `ASC_ISSUER_ID`, `ASC_KEY_P8_B64` Secrets가 있으면 App Store Connect(TestFlight)로 자동 업로드
  - GitHub App 토큰에 `workflows` 권한이 없어 `.github/workflows/ios.yml`은 저장소에 직접 푸시할 수 없습니다. GitHub 웹 화면에서 `ios/ci/ios.yml` 내용을 `.github/workflows/ios.yml`로 추가하거나, `workflows` 권한이 있는 토큰으로 옮겨 주세요.

## 기능

- **안전 영역/다크모드**: `WKWebView`를 전체 화면으로 두고(`contentInsetAdjustmentBehavior = .never`) 웹이 `viewport-fit=cover` + `env(safe-area-inset-*)`로 직접 처리. `underPageBackgroundColor`가 시스템 다크모드를 따라가고 웹의 오로라·라이트/다크 테마가 자연스럽게 연동됩니다.
- **팝업/대화상자**: `WKUIDelegate`로 alert/confirm/prompt 처리, `target=_blank`(`window.open`)는 같은 웹뷰 또는 외부 브라우저로 연결.
- **파일 선택**: `<input type="file">`은 WKWebView 기본 동작(사진 보관함·카메라·파일)을 그대로 사용합니다.
- **파일 다운로드**: http(s) 다운로드(`Content-Disposition: attachment`, `/d/…`)는 `WKDownloadDelegate`가 받아 `UIActivityViewController` 공유/저장 시트를 띄웁니다. `blob:`/`data:` 저장 링크는 주입 스크립트(`hooksJS`)가 가로채 384KB 청크(base64)로 `window.webkit.messageHandlers.sendpic`에 전달 → 임시 파일에 쓰고 같은 공유 시트를 띄웁니다(250MB 초과 시 안내).
- **카카오 로그인**: `s.withpic.app`·`kauth.kakao.com`·`accounts.kakao.com` 등 카카오 도메인은 웹뷰 안에서 쿠키를 유지한 채 진행. `kakaotalk://`, `kakaokompassauth://`, `kakaoplus://`, `kakaolink://`는 `LSApplicationQueriesSchemes`로 확인 후 열고, 미설치 시 안내합니다.
- **PDF 미리보기**(`/p/…`)와 광고 등 외부 링크는 사파리로 엽니다.
- **오프라인**: 국문 재시도 화면(라이트/다크 자동).
- **권한 문구**(Info.plist, 한국어+영어): 카메라(QR 스캔·사진 첨부), 사진 보관함 읽기/추가(전송·사진 앱 저장), 로컬 네트워크(같은 Wi-Fi 기기 직결 전송).

## CI / TestFlight

0. `ios/ci/ios.yml`을 저장소의 `.github/workflows/ios.yml`로 복사해 등록합니다(워크플로 권한이 있는 계정·토큰 또는 GitHub 웹 UI).
1. GitHub 저장소 `lcscom/sendpic` Secrets에 아래 4개를 넣습니다.
   - `APPLE_TEAM_ID` = `S7224PG95Q`
   - `ASC_KEY_ID`, `ASC_ISSUER_ID`, `ASC_KEY_P8_B64`(App Store Connect API 키 `.p8`을 `base64 -w0`)
2. `main`에 `ios/**` 변경을 푸시하거나 Actions에서 `ios` 워크플로를 수동 실행(`workflow_dispatch`).
3. 빌드 번호는 `github.run_number`로 자동 증가하고, `ExportOptions.plist`(`method app-store-connect`, `destination upload`, 자동 서명)로 TestFlight에 올라갑니다.
