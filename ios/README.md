# 케어픽(CarePic) iOS 앱

`https://care.withpic.app` 을 WKWebView 로 띄우는 아이폰 앱(iPhone 전용, 세로 고정).

- Bundle ID: `app.withpic.care` · 표시 이름: `CarePic` (한국어: `케어픽`)
- 버전: `CFBundleShortVersionString` = `MARKETING_VERSION`(1.0), `CFBundleVersion` = `CURRENT_PROJECT_VERSION`(2)
- 위치: 웹의 `navigator.geolocation` 요청에 iOS 기본 위치 권한 대화상자가 뜬다(`NSLocationWhenInUseUsageDescription`)
- 마이크: 웹의 `getUserMedia` 요청을 `requestMediaCapturePermissionFor` 에서 케어픽 도메인만 허용한다(`NSMicrophoneUsageDescription`, `NSSpeechRecognitionUsageDescription`)
- 말하기: `SpeechBridge.swift` 가 아이폰의 음성 인식(SFSpeechRecognizer)을 웹의 `speech.js` 에 이어 준다. 안드로이드의 `SpeechBridge` 와 같은 약속(`__carepicSpeech`)
- 전화(`tel:)`·문자(`sms:`)·메일(`mailto:`)·지도(`geo:`)와 외부 링크(고용24·노인일자리여기 등)는 시스템 앱/사파리로 연다
- 안전 영역: 웹뷰를 상태바·홈 인디케이터 안쪽에 고정하고 남는 영역은 웹 배경색(`#f4f5f7` / 어두운 모드 `#0f1114`)으로 채운다
- 오프라인: 연결 실패 시 다시 시도 화면 표시

## 빌드 · 업로드

순서와 확인할 것은 `docs/IOS_BUILD.md`.

`lcscom/sendpic` 저장소의 `carepic-ios-build` 브랜치에 이 `ios/` 폴더가 있고,
`lcscom/sendpic` 의 `.github/workflows/carepic-ios.yml`(`macos-26-intel`)이 그것을 체크아웃해 XcodeGen 으로 프로젝트를 만들고,
아카이브(서명 없음 → 임시 서명) 후 App Store Connect API 키로 `-exportArchive -allowProvisioningUpdates` 서명·업로드한다.
비밀값(`.p8`, 팀 ID, API 키)은 저장소에 두지 않는다.
