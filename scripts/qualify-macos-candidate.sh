#!/usr/bin/env bash
# Qualification only, no publication and no production keys.
set -euo pipefail
test "${GITHUB_ACTIONS:-}" = true
test "${RUNNER_ENVIRONMENT:-}" = github-hosted
test "${RUNNER_OS:-}" = macOS
test "$(git -C desktop rev-parse HEAD)" = "$DESKTOP_SHA"
export LV24_SEO_ALLOW_FILE_SECRETS=0
export PYTHONUTF8=1
unset TAURI_SIGNING_PRIVATE_KEY TAURI_SIGNING_PRIVATE_KEY_PASSWORD
root=$(mktemp -d "$RUNNER_TEMP/lv24-mac-qual.XXXXXX")
mkdir -p evidence
evidence="$PWD/evidence"
wheel="$PWD/dist/lv24_seo-0.18.0-py3-none-any.whl"
report="$PWD/qualified-release/qualification.json"
digest=$(python3 - "$wheel" "$report" "$BACKEND_SHA" <<'PY'
import hashlib,json,sys
from pathlib import Path
w,p=map(Path,sys.argv[1:3])
r=json.loads(p.read_text())
assert r["source_commit"]==sys.argv[3] and r["version"]=="0.18.0" and r["published"] is False
assert w.is_file() and not w.is_symlink()
entry=r["artifacts"][w.name]
h=hashlib.sha256(w.read_bytes()).hexdigest()
assert h==entry["sha256"] and w.stat().st_size==entry["size"]
print(h)
PY
)
cp "$report" "$evidence/qualification.json"
cd desktop
npm ci
uv python install 3.12
uv run --no-project --python 3.12 python scripts/build-sidecar.py --engine-version 0.18.0 --engine-wheel "$wheel" --wheel-sha256 "$digest" --target "$TARGET" --out "$root/sidecar"
cp "$root/sidecar/build-info.json" "$evidence/build-info.json"
mkdir -p src-tauri/engine
test ! -e src-tauri/engine/lv24-seo
cp -R "$root/sidecar/lv24-seo" src-tauri/engine/lv24-seo
while IFS= read -r -d '' f; do
  if file -b "$f" | grep -q 'Mach-O'; then codesign --force --sign - "$f"; fi
done < <(find src-tauri/engine/lv24-seo -type f -print0)
engine=src-tauri/engine/lv24-seo/lv24-seo
"$engine" version --json > "$evidence/engine-before-bundle.json"
shasum -a 256 "$engine" | cut -d' ' -f1 > "$root/engine.sha"
printf '%s\n' '{"bundle":{"createUpdaterArtifacts":false,"macOS":{"signingIdentity":"-","hardenedRuntime":false}}}' > "$root/tauri.json"
npm run tauri build -- --target "$TARGET" --bundles dmg,app --config "$root/tauri.json" -- --locked
git diff --exit-code -- package-lock.json src-tauri/Cargo.lock src-tauri/tauri.conf.json
bundle="src-tauri/target/$TARGET/release/bundle"
dmg=$(find "$bundle/dmg" -maxdepth 1 -name '*.dmg' -type f -print -quit)
test -n "$dmg"
shasum -a 256 "$dmg" > "$evidence/dmg.sha256"
mkdir "$root/mount"
hdiutil attach -readonly -nobrowse -mountpoint "$root/mount" "$dmg"
trap 'hdiutil detach "$root/mount" || true' EXIT
app=$(find "$root/mount" -maxdepth 1 -name '*.app' -type d -print -quit)
test -n "$app"
ditto "$app" "$root/qualified.app"
hdiutil detach "$root/mount"
trap - EXIT
app="$root/qualified.app"
codesign --verify --deep --strict "$app"
embedded="$app/Contents/Resources/engine/lv24-seo/lv24-seo"
test "$(shasum -a 256 "$embedded" | cut -d' ' -f1)" = "$(cat "$root/engine.sha")"
"$embedded" version --json > "$evidence/engine-after-dmg.json"
python3 - "$evidence/engine-after-dmg.json" <<'PY'
import json,sys
p=json.load(open(sys.argv[1]))
assert p["ok"] is True and p["data"]["version"]=="0.18.0"
PY
shell="$app/Contents/MacOS/lv24-seo-desktop"
file "$shell" "$embedded" > "$evidence/architecture.txt"
case "$TARGET" in
aarch64-apple-darwin) grep -q arm64 "$evidence/architecture.txt";;
x86_64-apple-darwin) grep -q x86_64 "$evidence/architecture.txt";;
*) exit 1;;
esac
mkdir "$root/home"
export HOME="$root/home" CFFIXED_USER_HOME="$root/home"
export XDG_CONFIG_HOME="$root/home/config" XDG_DATA_HOME="$root/home/data" XDG_CACHE_HOME="$root/home/cache"
"$shell" > "$evidence/gui.log" 2>&1 &
pid=$!
trap 'kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true' EXIT
cat > "$root/window.swift" <<'SWIFT'
import CoreGraphics
import Foundation
let pid = Int(CommandLine.arguments[1])!
let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? []
let ok = windows.contains { ($0[kCGWindowOwnerPID as String] as? Int) == pid && ($0[kCGWindowLayer as String] as? Int) == 0 }
exit(ok ? 0 : 1)
SWIFT
swiftc "$root/window.swift" -o "$root/window-check"
for i in $(seq 1 30); do
  kill -0 "$pid"
  if "$root/window-check" "$pid"; then
    sleep 3
    kill -0 "$pid"
    printf 'source=%s\ndesktop=%s\ntarget=%s\nwheel_sha256=%s\nDMG/extracted engine/codesign/native window PASS\n' "$BACKEND_SHA" "$DESKTOP_SHA" "$TARGET" "$digest" > "$evidence/runtime.txt"
    exit 0
  fi
  sleep 1
done
echo "Native window not observed on this runner" >&2
exit 1
