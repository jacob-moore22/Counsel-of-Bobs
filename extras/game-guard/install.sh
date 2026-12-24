#!/usr/bin/env bash
# Installs ai-game-guard for LM Studio's Flatpak.  bash extras/game-guard/install.sh
set -e
HERE="$(cd "$(dirname "$0")" && pwd)"
APP_ID=ai.lmstudio.lm-studio
flatpak info "$APP_ID" >/dev/null 2>&1 || { echo "LM Studio's Flatpak ($APP_ID) isn't installed."; exit 1; }

LMS_BIN="$HOME/.var/app/$APP_ID/.lmstudio/bin/lms"
FLAG=""
if [ -f "$LMS_BIN" ] && grep -aq -- '--run-as-service' "$LMS_BIN"; then FLAG="--run-as-service"
else echo "NOTE: couldn't confirm a no-window start; LM Studio may show its window when it starts."; fi

mkdir -p "$HOME/.local/bin" "$HOME/.config/systemd/user"
sed "s/__HEADLESS_FLAG__/$FLAG/" "$HERE/ai-game-guard" > "$HOME/.local/bin/ai-game-guard"
chmod +x "$HOME/.local/bin/ai-game-guard"
cp "$HERE/ai-game-guard.service" "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
systemctl --user enable --now ai-game-guard.service
echo "ai-game-guard is running. Its log: journalctl --user -u ai-game-guard -f"
