#!/bin/zsh -f
# Run the browser preview from the extracted WHFM folder.
root=${0:A:h}
python="$root/.venv/bin/python"

fail() {
    print -ru2 -- "$1"
    print -u2 "See docs/macos.md for setup."
    if [[ -t 0 ]]; then
        print -nu2 "Press Return to close. "
        read -r
    fi
    exit 1
}

if [[ ! -f "$root/whfm/__main__.py" || ! -f "$root/web/index.html" || ! -r "$root/requirements.txt" ]]; then
    fail "Extract the complete WHFM ZIP before opening start.command."
fi
[[ "$root" != *:* ]] || fail "Move WHFM to a folder without a colon in its path."
[[ "$HOME" == /* ]] || fail "WHFM needs an absolute HOME folder for its test profile."
pin=$(<"$root/requirements.txt")
pin=${pin%$'\r'}
[[ "$pin" == "Pillow=="<->.<->.<-> ]] || fail "WHFM needs the original requirements.txt from the ZIP."

# Keep the default library, MCC, Reclaimer and Xbox cache under a separate test profile.
# WHFM starts another copy with the HOME from before, which then adds the test profile itself.
export WHFM_START_HOME="$HOME"
export HOME="$HOME/Library/Application Support/WHFM Mac Test"
export LOCALAPPDATA="$HOME/AppData/Local"
print -ru2 -- "WHFM macOS preview. Use synthetic data only. Test home = $HOME"

supported() {
    [[ -x "$1" && ${1:A} != /usr/bin/python3 ]] &&
        "$1" -I -B -c 'import sys; sys.exit(sys.version_info < (3, 12))' 2>/dev/null
}

pillow_ready() {
    "$python" -I -B -c 'from PIL import ImageCms, features, __version__
import sys
sys.exit(__version__ != sys.argv[1] or not features.check("webp"))' "${pin#Pillow==}" 2>/dev/null
}

# Finder may open Terminal with a minimal PATH. Skip the Apple developer tools stub.
base=""
if [[ ! -e "$root/.venv" && ! -L "$root/.venv" ]]; then
    folders=("$path[@]")
    if [[ -t 0 ]]; then
        folders+=(/usr/local/bin /opt/homebrew/bin /Library/Frameworks/Python.framework/Versions/Current/bin)
    fi
    for folder in "$folders[@]"; do
        [[ "$folder" == /* ]] || continue
        for candidate in "$folder"/python3 "$folder"/python3.<12-99>(NOn); do
            if supported "$candidate"; then
                base="$candidate"
                break 2
            fi
        done
    done
    [[ -n "$base" ]] || fail "Install Python 3.12 or newer from https://www.python.org/downloads/macos/ and open start.command again."
elif ! supported "$python"; then
    fail "WHFM needs Python 3.12 or newer. The existing .venv cannot be used. Extract a fresh copy of the ZIP."
fi

if [[ -n "$base" ]] || ! pillow_ready; then
    print -ru2 -- "WHFM needs ${pin/==/ } with ImageCms and WebP."
    print -ru2 -- "Set up .venv in the WHFM folder and download Pillow if needed? [y/N]"
    if ! read -r answer || [[ "${answer:l}" != y && "${answer:l}" != yes ]]; then
        print -u2 "Setup cancelled. See docs/macos.md for manual setup."
        exit 1
    fi
    if [[ -n "$base" ]]; then
        # Another launch may have created it while the prompt was open.
        mkdir "$root/.venv" || fail "Cannot create .venv. Check the folder or wait for the other setup to finish."
        print -u2 "Creating the WHFM Python environment..."
        "$base" -I -B -m venv "$root/.venv" || fail "Cannot create .venv. Extract the ZIP into a writable folder."
    fi
    if [[ -L "$root/.venv" ]] || ! "$python" -I -B -c 'import sys
from pathlib import Path
sys.exit(sys.prefix == sys.base_prefix or not Path(sys.prefix).samefile(sys.argv[1]))' "$root/.venv"; then
        fail "WHFM can only install Pillow in its own .venv. Extract a fresh copy of the ZIP."
    fi
    "$python" -I -B -c 'import importlib.util, sys; sys.exit(importlib.util.find_spec("pip") is None)' ||
        fail "The Python environment is missing pip. Extract a fresh copy of the ZIP into a new folder."
    print -u2 "Installing Pillow..."
    "$python" -I -B -m pip --isolated --disable-pip-version-check --no-input install --only-binary=:all: "$pin" ||
        fail "Pillow installation failed. Check your connection and open start.command again."
    pillow_ready || fail "WHFM needs ${pin/==/ } with ImageCms and WebP. Check your Python installation."
fi

# Keep relative --state-dir paths relative to the caller.
unset PYTHONHOME
export PYTHONPATH="$root"
exec "$python" -B -s -P -m whfm --port 5180 "$@"
