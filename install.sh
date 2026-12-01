#!/bin/sh
# Installs everything in bin/ (trio, team, the gask/xask/cask/lask helpers, setup, train, MCP server,
# layout, live view, status line) into ~/.local/bin.
#   git clone https://github.com/Kolltiech/trio && cd trio && ./install.sh
#   curl -fsSL https://raw.githubusercontent.com/Kolltiech/trio/main/install.sh | sh
# Piped from curl, it clones (or updates) the repo under ${XDG_DATA_HOME:-~/.local/share}/trio/repo
# and installs from there. Safe to run again.
# Overrides: TRIO_BIN_DIR (or PREFIX) = where scripts go, TRIO_REPO_URL, TRIO_REPO_REF (pin a tag or commit).
set -eu
# everything runs inside main(), called on the last line, so a truncated `curl | sh` cannot run half a script
main() {
  BIN="${TRIO_BIN_DIR:-${PREFIX:-$HOME/.local/bin}}"
  URL="${TRIO_REPO_URL:-https://github.com/Kolltiech/trio}"
  here="$(cd "$(dirname "$0")" 2>/dev/null && pwd || true)"
  if [ -n "$here" ] && [ -f "$here/bin/trio_common.py" ]; then
    src="$here"
  else
    command -v git >/dev/null 2>&1 || { echo "install: git is needed to fetch trio" >&2; exit 1; }
    src="${XDG_DATA_HOME:-$HOME/.local/share}/trio/repo"
    if [ -d "$src/.git" ]; then
      echo "updating $src"
      git -C "$src" fetch -q --tags origin
      if [ -z "${TRIO_REPO_REF:-}" ] && git -C "$src" symbolic-ref -q HEAD >/dev/null 2>&1; then
        git -C "$src" pull --ff-only -q
      fi
    else
      echo "cloning $URL into $src"
      mkdir -p "$(dirname "$src")"
      git clone -q "$URL" "$src"
    fi
    [ -z "${TRIO_REPO_REF:-}" ] || git -C "$src" checkout -q "$TRIO_REPO_REF"
  fi
  command -v python3 >/dev/null 2>&1 || echo "note: python3 is needed (team, lask, trio-mcp, trio-train, trio-setup)"

  mkdir -p "$BIN"
  n=0
  for f in "$src"/bin/*; do
    [ -f "$f" ] || continue
    name="$(basename "$f")"
    cp "$f" "$BIN/$name"
    case "$name" in *.py) chmod 644 "$BIN/$name" ;; *) chmod 755 "$BIN/$name" ;; esac
    n=$((n + 1))
  done
  ln -sf agents "$BIN/trio"
  echo "installed $n files + the 'trio' link -> $BIN"
  case ":$PATH:" in
    *":$BIN:"*) ;;
    *) echo "note: $BIN is not on your PATH. Add this to your shell profile:  export PATH=\"$BIN:\$PATH\"" ;;
  esac
  for c in tmux zsh claude grok gemini codex; do
    command -v "$c" >/dev/null 2>&1 || echo "note: '$c' is not installed (its pane/role is skipped until it is)"
  done
  echo "next: run  trio setup"
}
main "$@"
