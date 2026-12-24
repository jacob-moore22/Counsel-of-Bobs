#!/usr/bin/env bash
# Sets up this copy: the `agents` command and the watcher that runs in the background.
#   bash install.sh                  set it up (safe to run again)
#   bash install.sh --name board     use another name, to run next to a copy you already have
#   bash install.sh --remove         take the command and the service away; your cards, chats and jobs stay
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
NAME=agents REMOVE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --name) NAME="${2:?--name needs a name}"; shift 2 ;;
    --remove) REMOVE=1; shift ;;
    *) echo "I don't know $1"; sed -n '2,5p' "$0"; exit 1 ;;
  esac
done
[[ "$NAME" =~ ^[a-z][a-z0-9-]{0,20}$ ]] || { echo "A name is lowercase letters, digits and -"; exit 1; }
CMD="$HOME/.local/bin/$NAME"
UNIT="$HOME/.config/systemd/user/$NAME-watch.service"

[ "$(uname -s)" = Linux ] || { echo "This runs on Linux only: the sandbox and the background service need it."; exit 1; }
[ "$(id -u)" != 0 ] || { echo "Run this as yourself, not as root."; exit 1; }
command -v systemctl >/dev/null && systemctl --user show-environment >/dev/null 2>&1 || { echo "This needs systemd with user services."; exit 1; }

for f in "$UNIT" "$CMD"; do   # never take over another copy
  if [ -e "$f" ] && ! grep -qF "$HERE/agents.py" "$f"; then
    echo "$f belongs to another copy or program, so nothing was changed."
    echo "Give this copy its own name, for example:  bash install.sh --name board"
    exit 1
  fi
done

if [ -n "$REMOVE" ]; then
  systemctl --user disable --now "$NAME-watch.service" 2>/dev/null || true
  rm -f "$UNIT" "$CMD"
  systemctl --user daemon-reload
  echo "Removed. Your cards, chats and jobs are still in $HERE."
  exit 0
fi

python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null || { echo "Python 3.10 or newer is needed."; exit 1; }
if ! command -v bwrap >/dev/null; then
  echo "Install bubblewrap first (it's the sandbox), then run this again:"
  if   command -v pacman >/dev/null; then echo "  sudo pacman -S bubblewrap"
  elif command -v apt    >/dev/null; then echo "  sudo apt install bubblewrap"
  elif command -v dnf    >/dev/null; then echo "  sudo dnf install bubblewrap"
  elif command -v zypper >/dev/null; then echo "  sudo zypper install bubblewrap"
  else echo "  the package is called bubblewrap"; fi
  exit 1
fi

if [ ! -e "$HERE/config.json" ]; then
  WHO="$(id -un)"
  if [ -t 0 ]; then read -r -p "Your first name (the cards use it) [$WHO]: " IN; WHO="${IN:-$WHO}"; fi
  WHO="$WHO" SERVICE="$NAME-watch" python3 - "$HERE/config.json" <<'P'
import json, os, sys
d = {"owner": os.environ["WHO"], "about_owner": "", "host": "", "weather": ""}
if os.environ["SERVICE"] != "agents-watch":
    d["service"] = os.environ["SERVICE"]
with open(sys.argv[1], "w", encoding="utf-8") as f:
    json.dump(d, f, indent=2, ensure_ascii=False)
    f.write("\n")
P
fi
python3 "$HERE/agents.py" cards >/dev/null   # stops here if config.json has a mistake in it

mkdir -p "$(dirname "$CMD")" "$(dirname "$UNIT")"
printf '#!/bin/sh\nexec python3 "%s/agents.py" "$@"\n' "$HERE" > "$CMD"
chmod +x "$CMD"
# The service gets the PATH you have now, so it finds the same programs you do (claude, codex, agy and so on).
q() { printf '%s' "$1" | sed -e 's/%/%%/g' -e 's/\\/\\\\/g' -e 's/"/\\"/g'; }
cat > "$UNIT" <<U
[Unit]
Description=Watcher for the agents board ($NAME)
After=network-online.target

[Service]
ExecStart=$(command -v python3) "$(q "$HERE")/agents.py" watch
Environment="PATH=$(q "$HOME/.local/bin:$PATH")"
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
U
systemctl --user daemon-reload
systemctl --user enable "$NAME-watch.service" >/dev/null 2>&1
systemctl --user restart "$NAME-watch.service"

echo
echo "Set up. The watcher is running."
case ":$PATH:" in
  *":$HOME/.local/bin:"*) ;;
  *) echo "~/.local/bin isn't on your PATH yet."
     case "${SHELL:-}" in */fish) echo "Run once:  fish_add_path ~/.local/bin" ;; *) echo "Add this to your shell's startup file:  export PATH=\"\$HOME/.local/bin:\$PATH\"" ;; esac ;;
esac
echo "Open the board with:  $NAME      (press a to add your first card)"
echo "Check the setup with: $NAME doctor"
