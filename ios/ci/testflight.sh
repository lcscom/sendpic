#!/usr/bin/env bash
# 샌드픽(SendPic) iOS 빌드·TestFlight 업로드 (GitHub Actions macos-26 러너에서 실행)
#  · 항상: XcodeGen 으로 프로젝트를 만들고 시뮬레이터용으로 컴파일(서명 없음) → 코드가 깨졌는지 확인
#  · 아래 환경변수가 모두 있으면: 서명·아카이브 후 App Store Connect(TestFlight) 로 올림
#      APPLE_TEAM_ID   팀 ID(10자) — S7224PG95Q
#      ASC_KEY_ID      App Store Connect API 키 ID
#      ASC_ISSUER_ID   발급자 ID
#      ASC_KEY_P8_B64  .p8 파일 base64 (base64 -w0 AuthKey_XXXX.p8)
#  · Apple: 2026-04-28부터 App Store Connect 업로드는 Xcode 26 / iOS 26 SDK 이상 필요 → macos-26 러너
set -euo pipefail
cd "$(dirname "$0")/.."          # ios/

echo "== Xcode =="
xcodebuild -version

echo "== XcodeGen =="
command -v xcodegen >/dev/null || brew install xcodegen
xcodegen generate
test -f SendPic.xcodeproj/project.pbxproj

# 생성된 Info.plist 에 꼭 있어야 하는 권한 문구
for k in NSCameraUsageDescription NSPhotoLibraryUsageDescription NSPhotoLibraryAddUsageDescription NSLocalNetworkUsageDescription; do
  grep -q "$k" SendPic/Info.plist || { echo "::error::Info.plist 에 $k 가 없어요"; exit 1; }
done
test -f SendPic/Assets.xcassets/AppIcon.appiconset/icon-1024.png || { echo "::error::앱 아이콘 1024px 가 없어요"; exit 1; }

MARKETING=$(grep -m1 'MARKETING_VERSION' project.yml | sed -E 's/.*"([^"]+)".*/\1/')
MARKETING=${MARKETING:-1.0.0}
BUILD_NO=${GITHUB_RUN_NUMBER:-1}
echo "SendPic $MARKETING ($BUILD_NO)"

echo "== 시뮬레이터 빌드(서명 없음) =="
if ! xcodebuild -project SendPic.xcodeproj -scheme SendPic -configuration Debug \
  -sdk iphonesimulator -destination 'generic/platform=iOS Simulator' \
  MARKETING_VERSION="$MARKETING" CURRENT_PROJECT_VERSION="$BUILD_NO" \
  CODE_SIGNING_ALLOWED=NO build > build.log 2>&1; then
  grep -E "error:" build.log | head -60 || true
  tail -n 60 build.log
  exit 1
fi
grep -E "warning:" build.log | grep -v "^ld: warning" | sort -u | head -40 || true
tail -n 3 build.log

HAS_ASC=false
if [ -n "${ASC_KEY_ID:-}" ] && [ -n "${ASC_ISSUER_ID:-}" ] && [ -n "${ASC_KEY_P8_B64:-}" ] && [ -n "${APPLE_TEAM_ID:-}" ]; then HAS_ASC=true; fi

if [ "$HAS_ASC" != true ]; then
  echo "### 시뮬레이터 빌드만 했어요 — APPLE_TEAM_ID·ASC_KEY_ID·ASC_ISSUER_ID·ASC_KEY_P8_B64 비밀값을 넣으면 TestFlight 로 올려요" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
  exit 0
fi

echo "== API 키 준비 =="
mkdir -p "$RUNNER_TEMP/asc"
printf '%s' "$ASC_KEY_P8_B64" | base64 --decode > "$RUNNER_TEMP/asc/AuthKey.p8"
chmod 600 "$RUNNER_TEMP/asc/AuthKey.p8"

# CI 기계는 매번 새것이라 자동 서명으로 아카이브하면 실행마다 개발 인증서를 새로 만들어
# 'maximum number of certificates' 로 막힘 → 아카이브는 임시 서명(-)으로 두고,
# 진짜 서명은 내보내기 단계에서 Apple 클라우드 배포 인증서로(-allowProvisioningUpdates)
echo "== 아카이브 =="
if ! xcodebuild -project SendPic.xcodeproj -scheme SendPic -configuration Release \
  -destination 'generic/platform=iOS' -archivePath "$RUNNER_TEMP/SendPic.xcarchive" \
  DEVELOPMENT_TEAM="$APPLE_TEAM_ID" MARKETING_VERSION="$MARKETING" CURRENT_PROJECT_VERSION="$BUILD_NO" \
  CODE_SIGNING_ALLOWED=NO archive > archive.log 2>&1; then
  grep -E "error:" archive.log | head -60 || true
  tail -n 60 archive.log
  exit 1
fi
tail -n 3 archive.log
APP=$(ls -d "$RUNNER_TEMP/SendPic.xcarchive/Products/Applications/"*.app | head -1)
find "$APP" \( -name "*.dylib" -o -name "*.framework" \) | while read -r f; do codesign -f -s - "$f"; done
codesign -f -s - "$APP"

echo "== TestFlight 업로드 =="
cp ExportOptions.plist "$RUNNER_TEMP/ExportOptions.plist"
/usr/libexec/PlistBuddy -c "Set :teamID $APPLE_TEAM_ID" "$RUNNER_TEMP/ExportOptions.plist" 2>/dev/null \
  || /usr/libexec/PlistBuddy -c "Add :teamID string $APPLE_TEAM_ID" "$RUNNER_TEMP/ExportOptions.plist"
if ! xcodebuild -exportArchive -archivePath "$RUNNER_TEMP/SendPic.xcarchive" \
  -exportOptionsPlist "$RUNNER_TEMP/ExportOptions.plist" -exportPath "$RUNNER_TEMP/export" \
  -allowProvisioningUpdates \
  -authenticationKeyPath "$RUNNER_TEMP/asc/AuthKey.p8" \
  -authenticationKeyID "$ASC_KEY_ID" \
  -authenticationKeyIssuerID "$ASC_ISSUER_ID" > export.log 2>&1; then
  tail -n 80 export.log
  exit 1
fi
tail -n 5 export.log
rm -rf "$RUNNER_TEMP/asc"
echo "### TestFlight 업로드 요청 완료 — 샌드픽 $MARKETING ($BUILD_NO)" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
