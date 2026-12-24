#!/usr/bin/env bash
# Builds bobs and makes the `bobs` command work from any folder. Safe to run again, also to update.
#   ./install.sh               set it up; asks whether bobs should start when you log in
#   ./install.sh --login       the same, and yes to that      (--no-login: and no)
#   ./install.sh --remove      take the command away; your settings, chats and projects stay
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
HERE="$(pwd -P)"
BIN="$HERE/target/release/bobs"
LINK="$HOME/.local/bin/bobs"

LOGIN="" REMOVE=""
for a in "$@"; do
  case "$a" in
    --login) LOGIN=y ;;
    --no-login) LOGIN=n ;;
    --remove) REMOVE=1 ;;
    *) echo "I don't know $a."; sed -n '2,5p' "$HERE/install.sh"; exit 1 ;;
  esac
done

[ "$(uname -s)" = Linux ] || { echo "bobs runs on Linux only, because of its sandbox."; exit 1; }
[ "$(id -u)" != 0 ] || { echo "Run this as yourself, not as root."; exit 1; }
# Never take over a program or another copy.
if [ -e "$LINK" ] || [ -L "$LINK" ]; then
  if [ "$(readlink "$LINK" || true)" != "$BIN" ]; then
    echo "$LINK is already there and isn't this copy, so nothing was changed."
    echo "Remove it yourself if you don't need it, then run this again."
    exit 1
  fi
fi

if [ -n "$REMOVE" ]; then
  if [ -x "$BIN" ]; then
    state="$("$BIN" status)"
    case "$state" in
      "nothing is working" | "the daemon isn't running") ;;
      *) echo "Agents are still working:"; echo "$state"; echo "Wait for them, or stop them with: bobs shutdown"; exit 1 ;;
    esac
    "$BIN" service off
    "$BIN" shutdown >/dev/null
  fi
  rm -f "$LINK"
  echo "Removed. Still there, for you to keep or delete:"
  echo "  ~/.config/bobs        settings"
  echo "  ~/.local/share/bobs   chats, jobs and history"
  echo "  $HERE"
  exit 0
fi

export PATH="$PATH:$HOME/.cargo/bin"
missing=()
command -v cc >/dev/null || missing+=(gcc)
command -v bwrap >/dev/null || missing+=(bubblewrap)
if [ ${#missing[@]} -gt 0 ]; then
  echo "Install these first, then run this again:"
  if   command -v dnf    >/dev/null; then echo "  sudo dnf install ${missing[*]}"
  elif command -v apt    >/dev/null; then echo "  sudo apt install ${missing[*]/gcc/build-essential}"
  elif command -v pacman >/dev/null; then echo "  sudo pacman -S ${missing[*]}"
  elif command -v zypper >/dev/null; then echo "  sudo zypper install ${missing[*]}"
  else echo "  ${missing[*]}"; fi
  exit 1
fi
command -v cargo >/dev/null || { echo "Install Rust first, from https://rustup.rs, then run this again."; exit 1; }

echo "Building. The first time takes a few minutes at most."
CARGO_BUILD_WARNINGS=allow cargo build --release --locked --offline
mkdir -p "$(dirname "$LINK")"
ln -sfn "$BIN" "$LINK"

case "$("$BIN" service)" in off*) ON="" ;; *) ON=1 ;; esac
if [ -z "$LOGIN$ON" ] && [ -t 0 ]; then
  read -r -p "Start bobs when you log in, so jobs go on by themselves after a restart? [Y/n] " LOGIN
  case "$LOGIN" in [Nn]*) LOGIN=n ;; *) LOGIN=y ;; esac
fi
case "$LOGIN" in
  y) "$BIN" service on || echo "bobs works without that, too. It starts when you use it." ;;
  n) [ -z "$ON" ] || "$BIN" service off ;;
esac

echo
echo "bobs is installed. Open it with: bobs"
echo "Check that everything works:   bobs doctor"
if [ -e "$HOME/.local/bin/agents" ]; then
  echo "Bring things over from the Python version, in a project's folder: bobs import"
fi
case ":$PATH:" in
  *":$HOME/.local/bin:"*) ;;
  *) echo; echo "~/.local/bin isn't on your PATH yet. Add this to your shell's startup file (such as ~/.bashrc):"
     echo '  export PATH="$HOME/.local/bin:$PATH"' ;;
esac
