#!/usr/bin/env bash
# Exact-wheel package qualification only, without install or publishing.
set -euo pipefail
umask 077
test "${GITHUB_ACTIONS:-}" = true
test "${RUNNER_ENVIRONMENT:-}" = github-hosted
test "${RUNNER_OS:-}" = Linux
test "$TARGET" = x86_64-unknown-linux-gnu
case "$PACKAGE_KIND" in deb|rpm|appimage) ;; *) exit 2;; esac
test "$(git -C desktop rev-parse HEAD)" = "$DESKTOP_SHA"
unset TAURI_SIGNING_PRIVATE_KEY TAURI_SIGNING_PRIVATE_KEY_PASSWORD
export LV24_SEO_ALLOW_FILE_SECRETS=0 PYTHONUTF8=1
root=$(mktemp -d "$RUNNER_TEMP/lv24-linux-qual.XXXXXX")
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
engine_digest=$(python3 - "$root/sidecar/build-info.json" "$digest" <<'PY'
import json,sys
r=json.load(open(sys.argv[1]))
assert r["qualificationOnly"] is True and r["engineWheelSha256"]==sys.argv[2]
print(r["sha256"])
PY
)
mkdir -p src-tauri/engine
test ! -e src-tauri/engine/lv24-seo
cp -R "$root/sidecar/lv24-seo" src-tauri/engine/lv24-seo
# The sidecar is distributable public code, not the private qualification home.
# AppImage rejects 0600 files / 0700 dirs in its public AppDir.
chmod -R a+rX src-tauri/engine/lv24-seo
test "$(sha256sum src-tauri/engine/lv24-seo/lv24-seo | cut -d ' ' -f1)" = "$engine_digest"
printf '%s\n' '{"bundle":{"createUpdaterArtifacts":false}}' > "$root/tauri.json"
export APPIMAGE_EXTRACT_AND_RUN=1
# Preserve the exact PyInstaller executable, including its appended archive.
export NO_STRIP=1
if [[ "$PACKAGE_KIND" == appimage ]]; then
  # linuxdeploy (including its GTK plugin) rewrites RPATH in every detected
  # ELF, corrupting the exact PyInstaller sidecar even with NO_STRIP=1.
  # Preserve only the pinned sidecar tree; normal desktop ELF relocation
  # continues through the real patchelf.
  export LV24_REAL_PATCHELF="$(command -v patchelf)"
  export LV24_PROTECTED_ENGINE="$PWD/src-tauri/target/$TARGET/release/bundle/appimage/LV24 SEO Optimizer.AppDir/usr/lib/LV24 SEO Optimizer/engine/lv24-seo"
  export LV24_PATCHELF_RECEIPT="$evidence/appimage-patchelf-skips.txt"
  : > "$LV24_PATCHELF_RECEIPT"
  cat > "$root/patchelf-preserve-engine" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
if [[ "$#" -eq 3 && "$1" == --set-rpath ]]; then
  if target=$(realpath -e -- "$3"); then
    protected=$(realpath -m -- "$LV24_PROTECTED_ENGINE")
    case "$target" in
      "$protected"/*)
        printf '%s\n' "$target" >> "$LV24_PATCHELF_RECEIPT"
        exit 0
        ;;
    esac
  fi
fi
exec "$LV24_REAL_PATCHELF" "$@"
SH
  chmod 700 "$root/patchelf-preserve-engine"
  export PATCHELF="$root/patchelf-preserve-engine"
  # Record every original file and symlink; no altered private runtime
  # dependency may pass merely because the launcher digest matches.
  cat > "$root/engine-manifest.py" <<'PY'
import hashlib, json, sys
from pathlib import Path

root = Path(sys.argv[1])
assert root.is_dir() and not root.is_symlink()
entries = {}
for path in sorted(root.rglob("*")):
    rel = path.relative_to(root).as_posix()
    if path.is_symlink():
        entries[rel] = ["symlink", str(path.readlink())]
    elif path.is_file():
        entries[rel] = ["file", hashlib.sha256(path.read_bytes()).hexdigest()]
    elif not path.is_dir():
        raise ValueError(f"Unexpected engine entry: {rel}")
print(json.dumps(entries, sort_keys=True))
PY
  python3 "$root/engine-manifest.py" src-tauri/engine/lv24-seo > "$evidence/appimage-engine-source.json"
fi
(umask 022; npm run tauri build -- --verbose --target "$TARGET" --bundles "$PACKAGE_KIND" --config "$root/tauri.json" -- --locked) 2>&1 | tee "$evidence/bundle.log"
git diff --exit-code -- package-lock.json src-tauri/Cargo.lock src-tauri/tauri.conf.json
bundle="$PWD/src-tauri/target/$TARGET/release/bundle"
printf 'source=%s\ndesktop=%s\ntarget=%s\nwheel_sha256=%s\n' "$BACKEND_SHA" "$DESKTOP_SHA" "$TARGET" "$digest" > "$evidence/runtime.txt"
for kind in "$PACKAGE_KIND"; do
  case "$kind" in
    deb) pattern='*.deb';;
    rpm) pattern='*.rpm';;
    appimage) pattern='*.AppImage';;
  esac
  mapfile -d '' packages < <(find "$bundle/$kind" -maxdepth 1 -type f -name "$pattern" -print0)
  test "${#packages[@]}" -eq 1
  package="${packages[0]}"
  sha256sum "$package" > "$evidence/$kind.sha256"
  extracted="$root/extracted-$kind"
  mkdir "$extracted"
  case "$kind" in
    deb) dpkg-deb -x "$package" "$extracted";;
    rpm)
      rpm -qpl "$package" > "$evidence/rpm-package-files.txt"
      rpm -qp --queryformat '%{PAYLOADCOMPRESSOR}\n' "$package" > "$evidence/rpm-compressor.txt"
      # Read the RPM payload directly through libarchive; no installation.
      bsdtar -tf "$package" > "$evidence/rpm-archive-files.txt"
      bsdtar -xf "$package" -C "$extracted" --no-same-owner --no-same-permissions \
        > "$evidence/rpm-extract.log" 2>&1;;
    appimage)
      (cd "$extracted"; "$package" --appimage-extract > "$evidence/appimage-extract.log")
      extracted="$extracted/squashfs-root";;
  esac
  find "$extracted" -printf "%y %m %P\n" | LC_ALL=C sort > "$evidence/$kind-extracted-inventory.txt"
  mapfile -d '' engines < <(find "$extracted" -type f -path '*/engine/lv24-seo/lv24-seo' -print0)
  mapfile -d '' shells < <(find "$extracted" -type f -path '*/bin/lv24-seo-desktop' -print0)
  if [[ "${#engines[@]}" -ne 1 || "${#shells[@]}" -ne 1 ]]; then
    printf 'Unexpected package inventory: engines=%s shells=%s\n' "${#engines[@]}" "${#shells[@]}" >&2
    exit 1
  fi
  embedded="${engines[0]}"
  shell="${shells[0]}"
  sha256sum "$embedded" "$shell" > "$evidence/$kind-extracted.sha256"
  actual_engine_digest=$(sha256sum "$embedded" | cut -d' ' -f1)
  printf 'expected_engine_sha256=%s\nactual_engine_sha256=%s\n'     "$engine_digest" "$actual_engine_digest" >> "$evidence/runtime.txt"
  if [[ "$actual_engine_digest" != "$engine_digest" ]]; then
    echo 'Packaged engine bytes differ from exact qualified sidecar; refusing runtime gate.' >&2
    exit 1
  fi
  if [[ "$kind" == appimage ]]; then
    grep -Fx -- "$LV24_PROTECTED_ENGINE/lv24-seo" "$LV24_PATCHELF_RECEIPT"
    python3 "$root/engine-manifest.py" "$(dirname "$embedded")" > "$evidence/appimage-engine-extracted.json"
    cmp "$evidence/appimage-engine-source.json" "$evidence/appimage-engine-extracted.json"
  fi
  file "$embedded" "$shell" > "$evidence/$kind-architecture.txt"
  test "$(grep -c 'x86-64' "$evidence/$kind-architecture.txt")" -eq 2
  gui="$root/gui-$kind"
  mkdir "$gui" "$gui/runtime"
  chmod 700 "$gui/runtime"
  shell_rel="${shell#"$extracted"/}"
  engine_rel="${embedded#"$extracted"/}"
  if [[ "$kind" == appimage ]]; then
    # Use the packaged entrypoint so linuxdeploy's GTK hooks resolve WebKit
    # helpers and resources relative to the extracted AppDir, not the home.
    test -x "$extracted/AppRun"
    shell_rel=AppRun
  fi
  # Test packaged binaries in an isolated home, PID and network namespace.
  # Never launch the host desktop or use credentials.
  timeout 75s bwrap --unshare-net --unshare-pid --die-with-parent --ro-bind / / --dev /dev --proc /proc \
    --tmpfs /tmp --tmpfs /home --ro-bind "$extracted" /tmp/qualification --bind "$gui" /tmp/qual-home \
    --clearenv --setenv PATH /usr/bin:/bin --setenv HOME /tmp/qual-home \
    --setenv XDG_CONFIG_HOME /tmp/qual-home/config --setenv XDG_DATA_HOME /tmp/qual-home/data \
    --setenv XDG_CACHE_HOME /tmp/qual-home/cache --setenv XDG_RUNTIME_DIR /tmp/qual-home/runtime \
    --setenv LV24_SEO_ALLOW_FILE_SECRETS 0 --setenv LANG C.UTF-8 --chdir /tmp/qual-home \
    /usr/bin/xvfb-run -a /usr/bin/dbus-run-session -- /bin/bash -c '
      set -euo pipefail
      # D-Bus activated GTK portals must inherit the Xvfb DISPLAY.
      test -n "${DISPLAY:-}"
      /usr/bin/xdpyinfo -display "$DISPLAY" >/dev/null
      "/tmp/qualification/$1" version --json > /tmp/qual-home/engine.json
      "/tmp/qualification/$2" > /tmp/qual-home/desktop.log 2>&1 &
      pid=$!
      trap "kill $pid 2>/dev/null || true; wait $pid 2>/dev/null || true" EXIT
      for i in $(seq 1 30); do
        kill -0 "$pid"
        if xdotool search --all --onlyvisible --pid "$pid" --name "LV24 SEO Optimizer" > /tmp/qual-home/windows.txt 2>/dev/null; then
          sleep 3
          kill -0 "$pid"
          exit 0
        fi
        sleep 1
      done
      exit 1
    ' _ "$engine_rel" "$shell_rel" || {
      cp "$gui"/*.log "$evidence/" 2>/dev/null || true
      exit 1
    }
  cp "$gui/engine.json" "$evidence/$kind-engine.json"
  cp "$gui/desktop.log" "$evidence/$kind-gui.log"
  cp "$gui/windows.txt" "$evidence/$kind-windows.txt"
  python3 - "$evidence/$kind-engine.json" <<'PY'
import json,sys
p=json.load(open(sys.argv[1]))
assert p["ok"] is True and p["data"]["version"]=="0.18.0"
PY
  printf '%s: extracted engine digest, version and native window PASS\n' "$kind" >> "$evidence/runtime.txt"
done
printf '%s\n' 'Unsigned extracted packages; not installed, no FUSE launch or signed updater certification.' >> "$evidence/runtime.txt"
