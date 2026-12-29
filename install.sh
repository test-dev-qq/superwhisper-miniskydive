#!/bin/sh
# Install the independent Superwhisper -> MiniSkydive voice bridge.
# No sudo, no LaunchAgent, and no changes to Superwhisper or MiniSkydive.
set -eu
umask 077

REPO_DIR=$(cd -- "$(dirname -- "$0")" >/dev/null 2>&1 && pwd -P)
APP_DIR="$HOME/Library/Application Support/SuperwhisperMiniSkydive"
BIN_DIR="$HOME/.local/bin"
BIN_PATH="$BIN_DIR/swms"
MARKER=".swms-install"
LAUNCHER_MARKER="# superwhisper-miniskydive launcher"

if [ "$(uname -s)" != "Darwin" ] && [ "${SWMS_ALLOW_NON_MACOS:-0}" != "1" ]; then
    echo "This integration targets macOS. Run it on a Mac." >&2
    echo "(For script tests on another OS, set SWMS_ALLOW_NON_MACOS=1.)" >&2
    exit 1
fi

if [ ! -f "$REPO_DIR/src/swms/__main__.py" ]; then
    echo "Run install.sh from a complete superwhisper-miniskydive checkout." >&2
    exit 1
fi

if ! command -v python3 >/dev/null 2>&1; then
    echo "Python 3.9 or newer is required (install Xcode Command Line Tools: xcode-select --install)." >&2
    exit 1
fi
if ! python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)'; then
    echo "Python 3.9 or newer is required; found: $(python3 --version 2>&1)" >&2
    exit 1
fi

if [ -e "$BIN_PATH" ] && ! grep -q "$LAUNCHER_MARKER" "$BIN_PATH" 2>/dev/null; then
    echo "Refusing to overwrite existing $BIN_PATH (it was not created by this project)." >&2
    exit 1
fi

if [ -d "$APP_DIR" ] && [ ! -f "$APP_DIR/$MARKER" ] && [ -n "$(ls -A "$APP_DIR" 2>/dev/null)" ]; then
    echo "Refusing to overwrite non-empty $APP_DIR (marker $MARKER is missing)." >&2
    exit 1
fi

mkdir -p "$APP_DIR/src" "$BIN_DIR"

# Replace only our own package directory. State and unrelated files are preserved.
rm -rf "$APP_DIR/src/swms"
cp -R "$REPO_DIR/src/swms" "$APP_DIR/src/swms"
cp "$REPO_DIR/LICENSE" "$APP_DIR/LICENSE"
printf '%s\n' "superwhisper-miniskydive" > "$APP_DIR/$MARKER"

TMP_BIN=$(mktemp "$BIN_DIR/.swms.XXXXXX")
cleanup_tmp_bin() {
    if [ -n "${TMP_BIN:-}" ]; then
        rm -f "$TMP_BIN"
    fi
}
trap cleanup_tmp_bin 0 1 2 15
cat > "$TMP_BIN" <<'EOF'
#!/bin/sh
# superwhisper-miniskydive launcher
# Installed by install.sh. Re-run install.sh from the repository to update.
PYTHONPATH="$HOME/Library/Application Support/SuperwhisperMiniSkydive/src${PYTHONPATH:+:$PYTHONPATH}" exec /usr/bin/env python3 -m swms "$@"
EOF
chmod 755 "$TMP_BIN"
mv "$TMP_BIN" "$BIN_PATH"
TMP_BIN=""

echo "Installed superwhisper-miniskydive."
echo "  command: $BIN_PATH"
echo "  package: $APP_DIR"
echo
if [ "$(uname -s)" != "Darwin" ]; then
    echo "Note: this is a non-macOS test install; the voice loop only runs on macOS."
fi
case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) echo "Note: add $BIN_DIR to PATH to run 'swms' by name." ;;
esac

for app in "${SWMS_SUPERWHISPER_APP:-/Applications/superwhisper.app}" "$HOME/Applications/superwhisper.app"; do
    if [ -d "$app" ]; then
        SUPERWHISPER_FOUND=1
        break
    fi
done
if [ "${SUPERWHISPER_FOUND:-0}" != "1" ]; then
    echo "Warning: Superwhisper.app was not found in /Applications or ~/Applications." >&2
    echo "         Install it from https://superwhisper.com/download or set SWMS_SUPERWHISPER_APP." >&2
fi

MINI_APP_FOUND=0
for app in /Applications/MiniSkydive.app "$HOME/Applications/MiniSkydive.app"; do
    if [ -d "$app" ]; then
        MINI_APP_FOUND=1
        break
    fi
done
if [ "$MINI_APP_FOUND" != "1" ]; then
    echo "Warning: MiniSkydive.app was not found in /Applications or ~/Applications." >&2
    echo "         Install the macOS DMG from https://github.com/MiG-NJU/MiniSkydive/releases." >&2
fi

echo
echo "Next steps:"
echo "  1. Open Superwhisper and MiniSkydive, then finish their normal permission prompts."
echo "     This bridge itself does not request macOS privacy permissions."
echo "  2. Run: $BIN_PATH doctor"
echo "  3. Run: $BIN_PATH ask --allow-desktop-actions for real desktop actions"
echo "     (add --allow-desktop-actions to the Shortcut command too; omit it for MiniSkydive dry-run mode)"
echo "No background service was installed."
