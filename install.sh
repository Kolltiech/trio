#!/bin/sh
# Installs trio, team, gask and xask into ~/.local/bin (override with PREFIX=/some/bin).
#   git clone https://github.com/Kolltiech/trio && cd trio && ./install.sh
set -eu
PREFIX="${PREFIX:-$HOME/.local/bin}"
here="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$PREFIX"
for f in agents team gask xask; do
  cp "$here/bin/$f" "$PREFIX/$f"
  chmod +x "$PREFIX/$f"
done
ln -sf agents "$PREFIX/trio"
echo "installed: trio (agents), team, gask, xask -> $PREFIX"
case ":$PATH:" in *":$PREFIX:"*) ;; *) echo "note: add $PREFIX to your PATH";; esac
for c in tmux claude grok gemini; do
  command -v "$c" >/dev/null 2>&1 || echo "note: '$c' is not installed (its pane/role is skipped until it is)"
done
