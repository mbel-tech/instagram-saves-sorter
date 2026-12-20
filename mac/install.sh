#!/bin/bash
# Instagram sorter: one-time install on a Mac (Apple Silicon or Intel).
#
# Run it in Terminal with:
#   curl -fsSL https://raw.githubusercontent.com/mbel-tech/instagram-saves-sorter/main/mac/install.sh | bash
# or, from a copy of the code:  bash mac/install.sh
#
# Safe to run again: it skips what is already done and updates the rest.
# What it does:
#   1. installs Homebrew (free) if it is missing, then Python 3.12, ffmpeg and git with it
#   2. downloads the sorter to ~/instagram-sorter (or updates it there)
#   3. makes a private Python environment in ~/instagram-sorter/.venv and installs the sorter with the AI, product-picture and Google Doc parts
#   4. asks for your Claude API key and keeps it in your Mac's Keychain (never in a file)
#   5. makes "Instagram sorter" on your Desktop, and a `py` command so the app's own tips work as written
#   6. starts the sorter and opens it in your browser
set -euo pipefail

REPO_URL="${SORTER_REPO_URL:-https://github.com/mbel-tech/instagram-saves-sorter.git}"
DEST="${SORTER_HOME:-$HOME/instagram-sorter}"
KEYCHAIN_SERVICE="instagram-sorter"

say()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok()   { printf '  ✓ %s\n' "$*"; }
ask()  { local a; read -r -p "  $1 " a < /dev/tty || a=""; printf '%s' "$a"; }
yes()  { case "$(ask "$1 [y/N]")" in [yY]*|[sS]*) return 0;; *) return 1;; esac; }
fail() { printf '\n\033[31mStopped: %s\033[0m\n' "$*" >&2; exit 1; }

[ "$(uname -s)" = "Darwin" ] || fail "this script is for macOS. On Windows follow the README."

say "1/6  Homebrew, Python 3.12, ffmpeg and git"
if ! command -v brew >/dev/null 2>&1; then
  for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [ -x "$b" ] && eval "$("$b" shellenv)"; done
fi
if ! command -v brew >/dev/null 2>&1; then
  echo "  Homebrew is missing. Its installer asks for your Mac password (the one you log in with)."
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" < /dev/tty
  for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [ -x "$b" ] && eval "$("$b" shellenv)"; done
  command -v brew >/dev/null 2>&1 || fail "Homebrew did not install. Open https://brew.sh, install it, then run this again."
  # so new Terminal windows find brew too
  grep -q 'brew shellenv' "$HOME/.zprofile" 2>/dev/null || echo "eval \"\$($(command -v brew) shellenv)\"" >> "$HOME/.zprofile"
fi
ok "Homebrew $(brew --version | head -1 | awk '{print $2}')"
brew install --quiet python@3.12 ffmpeg git
PY312="$(brew --prefix python@3.12)/bin/python3.12"
[ -x "$PY312" ] || fail "Python 3.12 is not where Homebrew said ($PY312)."
ok "$("$PY312" --version), ffmpeg, git"

say "2/6  The sorter's code in $DEST"
if [ -d "$DEST/.git" ]; then
  git -C "$DEST" pull --ff-only || fail "could not update $DEST (files edited by hand?). Run: git -C \"$DEST\" status"
  ok "updated"
elif [ -e "$DEST" ]; then
  fail "$DEST exists but is not the sorter. Move it away or set SORTER_HOME to another folder."
else
  git clone --quiet "$REPO_URL" "$DEST"
  ok "downloaded"
fi
cd "$DEST"

say "3/6  Python environment and the sorter (the AI and product-picture parts are about 2 GB; this takes 10 to 20 minutes)"
[ -x .venv/bin/python ] || "$PY312" -m venv .venv
PY="$DEST/.venv/bin/python"
"$PY" -m pip install --quiet --upgrade pip
"$PY" -m pip install --quiet -e ".[ai,products,gdocs]"
ok "installed in $DEST/.venv"

say "4/6  Your Claude API key"
if security find-generic-password -s "$KEYCHAIN_SERVICE" -a ANTHROPIC_API_KEY >/dev/null 2>&1; then
  ok "already in your Keychain (to change it, run this script with SORTER_NEW_KEY=1)"
fi
if [ "${SORTER_NEW_KEY:-0}" = "1" ] || ! security find-generic-password -s "$KEYCHAIN_SERVICE" -a ANTHROPIC_API_KEY >/dev/null 2>&1; then
  echo "  Make one at https://console.anthropic.com/settings/keys (it starts with sk-ant-)."
  echo "  Set a monthly spend limit there too (Settings > Limits). Press Enter to skip for now."
  read -r -s -p "  Paste the key (it is not shown): " KEY < /dev/tty || KEY=""
  echo
  if [ -n "$KEY" ]; then
    security add-generic-password -U -s "$KEYCHAIN_SERVICE" -a ANTHROPIC_API_KEY -w "$KEY"
    unset KEY
    ok "kept in your Keychain as \"$KEYCHAIN_SERVICE\""
  else
    echo "  Skipped. Run this script again with SORTER_NEW_KEY=1 to add it later."
  fi
fi

say "5/6  Desktop icon and the py command"
ALIAS="alias py='$PY'"
if ! grep -qF "$ALIAS" "$HOME/.zshrc" 2>/dev/null; then
  sed -i '' '/# instagram-sorter py/d' "$HOME/.zshrc" 2>/dev/null || true
  echo "$ALIAS  # instagram-sorter py" >> "$HOME/.zshrc"
fi
ok "py -m sorter works in new Terminal windows"
if yes "Also start the sorter by itself when you log in to the Mac?"; then
  "$PY" -m sorter shortcut --startup
else
  "$PY" -m sorter shortcut --no-startup
fi
if yes "Turn on the weekly check (Sundays 10:00: reads your newest saves, read-only, slowly)?"; then
  "$PY" -m sorter schedule on
fi

say "6/6  Starting the sorter"
echo "  It opens http://127.0.0.1:8765 in your browser."
echo "  Next: open Settings there and drop your Instagram export zip on the Import box."
echo "  To stop it, press Ctrl+C here. To start it again, double-click \"Instagram sorter\" on your Desktop."
exec "$PY" -m sorter --open
