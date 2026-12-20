#!/bin/bash
# Instagram sorter: the phone page and iPhone widget, part 1 of 2 (the Cloudflare bits a script can do).
# Run after mac/install.sh:   bash ~/instagram-sorter/mac/setup-phone.sh
# Part 2 (locking the page with Cloudflare Access) is done by hand in the browser: see MAC-SETUP.md, step 7.
set -euo pipefail

DEST="${SORTER_HOME:-$HOME/instagram-sorter}"
PY="$DEST/.venv/bin/python"
say()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok()   { printf '  ✓ %s\n' "$*"; }
fail() { printf '\n\033[31mStopped: %s\033[0m\n' "$*" >&2; exit 1; }

[ -x "$PY" ] || fail "run mac/install.sh first."
for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [ -x "$b" ] && eval "$("$b" shellenv)"; done

say "1/4  Node.js (runs Cloudflare's upload tool)"
command -v npx >/dev/null 2>&1 || brew install --quiet node
ok "node $(node --version)"

say "2/4  Log in to Cloudflare (a browser window opens; make a free account there if you have none)"
npx --yes wrangler@4 login

say "3/4  Your page's name"
echo "  Lowercase letters, digits and dashes. Your page will be https://<name>.pages.dev"
read -r -p "  Name: " NAME < /dev/tty
[[ "$NAME" =~ ^[a-z0-9][a-z0-9-]{0,57}$ ]] || fail "'$NAME' is not a valid name (lowercase letters, digits, dashes)."
npx --yes wrangler@4 pages project create "$NAME" --production-branch main || \
  echo "  (If it says the project exists already, that's fine when it is yours.)"
npx --yes wrangler@4 kv namespace create "$NAME-taps" || \
  echo "  (If it says the store exists already, that's fine.)"
ok "Cloudflare project $NAME and tap store $NAME-taps"

say "4/4  Tell the sorter the name"
"$PY" - "$NAME" <<'PYEOF'
import json, sys
from sorter import config
p = config.data_dir() / "publish.json"
p.parent.mkdir(parents=True, exist_ok=True)
try:
    d = json.loads(p.read_text(encoding="utf-8"))
except (OSError, ValueError):
    d = {}
d["cloudflare_project"] = sys.argv[1]
p.write_text(json.dumps(d, indent=2), encoding="utf-8")
print(f"  ✓ wrote {p}")
PYEOF

cat <<EOF

Not done yet. Do NOT press Publish until the page is locked.
Open MAC-SETUP.md, step 7 ("Lock the phone page"), and follow it in the browser. It takes about 10 minutes.
Your project name is: $NAME
EOF
