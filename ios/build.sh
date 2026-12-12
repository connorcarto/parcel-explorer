#!/bin/zsh
# Builds Parcel Explorer for the iOS Simulator with the Swift compiler alone (no
# Xcode project). Usage:
#   ios/build.sh                 # build to ios/build/Parcel Explorer.app
#   ios/build.sh --install       # build, then install on the booted simulator(s)
# The app talks to a hosted server; SERVER_URL overrides the default baked in Config.swift.
set -euo pipefail
HERE="${0:A:h}"
APP="$HERE/build/Parcel Explorer.app"
SDK="$(xcrun --sdk iphonesimulator --show-sdk-path)"
ARCH="$(uname -m)"; [[ "$ARCH" == "x86_64" ]] || ARCH="arm64"
TARGET="$ARCH-apple-ios26.0-simulator"

rm -rf "$APP"; mkdir -p "$APP"
export SDKROOT="$SDK"              # so the link step uses the iOS Simulator sysroot too; otherwise the app is
                                   # stamped as built for macOS and iOS runs it letterboxed on large screens
SDKVER="$(xcrun --sdk iphonesimulator --show-sdk-version)"
echo "compiling for $TARGET (SDK $SDKVER)…"
swiftc -O -parse-as-library -swift-version 6 \
  -target "$TARGET" -sdk "$SDK" -module-name ParcelExplorer \
  "$HERE"/Sources/ParcelExplorer/*.swift \
  -framework SwiftUI -framework MapKit \
  -Xlinker -rpath -Xlinker @executable_path/Frameworks \
  -o "$APP/ParcelExplorer"
cp "$HERE/Info.plist" "$APP/Info.plist"
# The platform/SDK stamps Xcode writes; iOS reads them to decide the app understands modern screens.
/usr/libexec/PlistBuddy -c "Add :DTPlatformName string iphonesimulator" -c "Add :DTSDKName string iphonesimulator$SDKVER" \
  -c "Add :DTPlatformVersion string $SDKVER" -c "Add :DTSDKBuild string $(xcrun --sdk iphonesimulator --show-sdk-build-version)" \
  -c "Add :DTXcode string $(xcodebuild -version | awk 'NR==1{gsub(/\./,"",$2); printf "%s00", $2}')" \
  -c "Add :DTCompiler string com.apple.compilers.llvm.clang.1_0" -c "Add :BuildMachineOSBuild string $(sw_vers -buildVersion)" "$APP/Info.plist" >/dev/null
printf 'APPL????' > "$APP/PkgInfo"
if [[ -d "$HERE/Assets" ]]; then cp -R "$HERE"/Assets/* "$APP/"; fi
codesign --force --sign - "$APP" >/dev/null
echo "built: $APP"
if [[ "${1:-}" == "--install" ]]; then
  xcrun simctl install booted "$APP" && echo "installed on booted simulator(s)"
fi
