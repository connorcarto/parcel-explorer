#!/bin/zsh
# Builds Parcel Explorer.app with the Swift compiler (no Xcode project needed),
# bakes in the path of the server folder, and signs ad hoc. Usage:
#   mac/build.sh            # build to mac/build/Parcel Explorer.app
#   mac/build.sh --run      # build and open it
set -euo pipefail
HERE="${0:A:h}"
ROOT="${HERE:h}"                      # the parcel-explorer folder (server.py lives here)
APP="$HERE/build/Parcel Explorer.app"
SDK="$(xcrun --sdk macosx --show-sdk-path)"
TARGET="arm64-apple-macosx26.0"
[[ "$(uname -m)" == "x86_64" ]] && TARGET="x86_64-apple-macosx26.0"

rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
echo "compiling…"
swiftc -O -parse-as-library -swift-version 6 \
  -target "$TARGET" -sdk "$SDK" -module-name ParcelExplorer \
  "$HERE"/Sources/ParcelExplorer/*.swift \
  -framework SwiftUI -framework MapKit -framework WebKit \
  -o "$APP/Contents/MacOS/ParcelExplorer"
cp "$HERE/Info.plist" "$APP/Contents/Info.plist"
printf '%s\n' "$ROOT" > "$APP/Contents/Resources/server-path.txt"   # where to find server.py when developing
printf 'APPL????' > "$APP/Contents/PkgInfo"
# A copy of the server travels in the bundle as a fallback (data/ and cache/ stay in the project folder).
mkdir -p "$APP/Contents/Resources/server"
cp "$ROOT"/server.py "$ROOT"/scoring.py "$ROOT"/sources.json "$ROOT"/imagery.json "$APP/Contents/Resources/server/"
cp -R "$ROOT/web" "$APP/Contents/Resources/server/web"
[[ -f "$ROOT/.env" ]] && cp "$ROOT/.env" "$APP/Contents/Resources/server/.env" || true
# Sign with an Apple Development identity when one exists (MapKit's data service is happier
# with a real signature); SIGN_IDENTITY overrides; "-" means ad hoc.
IDENTITY="${SIGN_IDENTITY:-$(security find-identity -v -p codesigning 2>/dev/null | awk -F'"' '/Apple Development/ {print $2; exit}')}"
IDENTITY="${IDENTITY:--}"
echo "signing as: $IDENTITY"
codesign --force --sign "$IDENTITY" --options runtime --entitlements "$HERE/entitlements.plist" --deep "$APP"
echo "built: $APP"
if [[ "${1:-}" == "--run" ]]; then
  open "$APP"
fi
