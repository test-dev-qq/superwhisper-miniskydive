#!/bin/sh
# Remove the independent Superwhisper -> MiniSkydive voice bridge.
# Only removes files created by install.sh and this bridge's own prompt/temp artifacts.
set -eu
umask 077

APP_DIR="$HOME/Library/Application Support/SuperwhisperMiniSkydive"
BIN_DIR="$HOME/.local/bin"
BIN_PATH="$BIN_DIR/swms"
LAUNCHER_MARKER="# superwhisper-miniskydive launcher"
MARKER=".swms-install"
TMP_DIR="${SWMS_TMP_DIR:-/tmp/superwhisper-agent}"
removed=0

if [ -e "$BIN_PATH" ]; then
    if grep -q "$LAUNCHER_MARKER" "$BIN_PATH" 2>/dev/null; then
        rm -f "$BIN_PATH"
        echo "Removed $BIN_PATH"
        removed=1
    else
        echo "Leaving $BIN_PATH (it was not created by this project)." >&2
    fi
fi

if [ -d "$APP_DIR" ]; then
    if [ -f "$APP_DIR/$MARKER" ]; then
        rm -rf "$APP_DIR"
        echo "Removed $APP_DIR"
        removed=1
    else
        echo "Leaving $APP_DIR (marker $MARKER is missing)." >&2
    fi
fi

if [ -d "$TMP_DIR" ] && [ ! -L "$TMP_DIR" ]; then
    # Only remove the bridge's own prompt and atomic-write artifacts, never
    # arbitrary files that happen to share the swms- prefix.
    for f in "$TMP_DIR"/swms-*-message.txt "$TMP_DIR"/swms-*-response.txt "$TMP_DIR"/.swms-tmp-*; do
        if [ -f "$f" ] && [ ! -L "$f" ]; then
            rm -f "$f"
        fi
    done
fi

if [ "$removed" = "0" ]; then
    echo "Nothing to uninstall."
else
    echo "Uninstalled superwhisper-miniskydive."
fi
echo "Superwhisper, MiniSkydive, their settings, and any macOS Shortcuts were not modified."
echo "Delete this repository checkout separately if you no longer need it."
