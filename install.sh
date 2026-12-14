#!/bin/zsh
# Install local-screen-copilot: compiles native Notch Dynamic Island + installs portable CLI wrappers to ~/.local/bin
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
BIN_DIR="$HOME/.local/bin"
CFG_DIR="$HOME/.config/screen-copilot"
DATA_DIR="$HOME/.local/share/screen-copilot"
PYTHON_BIN="${PYTHON_BIN:-$(command -v python3)}"

mkdir -p "$BIN_DIR" "$CFG_DIR" "$DATA_DIR"

echo "==> Compiling native macOS Dynamic Island (CopilotIsland.swift)..."
swiftc -O "$REPO_DIR/CopilotIsland.swift" -o "$REPO_DIR/CopilotIsland" -framework AppKit -framework QuartzCore

echo "==> Installing CLI wrappers into $BIN_DIR..."

cat > "$BIN_DIR/cua-py" <<EOF
#!/bin/zsh
set -euo pipefail
CODE="\$1"
exec "$PYTHON_BIN" -c "
import sys, time
sys.path.insert(0, '$REPO_DIR')
from cua_codex import cua
\$CODE
"
EOF

cat > "$BIN_DIR/copilot-on" <<EOF
#!/bin/zsh
set -e
SCRIPT="$REPO_DIR/screen_copilot.py"
ISLAND_BIN="$REPO_DIR/CopilotIsland"
DATA_DIR="\$HOME/.local/share/screen-copilot"
PID_FILE="\$DATA_DIR/copilot.pid"
ISLAND_PID_FILE="\$DATA_DIR/island.pid"
OUT_LOG="\$DATA_DIR/stdout.log"
mkdir -p "\$DATA_DIR"

if command -v cua-driver >/dev/null 2>&1; then
  if ! cua-driver status >/dev/null 2>&1; then
    nohup cua-driver serve --grant existing-profile >/tmp/cua-driver-serve.log 2>&1 &
    sleep 1
  fi
fi

PROVIDER_MODE=\$("$PYTHON_BIN" -c '
import json, pathlib
p = pathlib.Path.home() / ".config/screen-copilot/provider.json"
print(json.loads(p.read_text()).get("mode", "local") if p.exists() else "local")
' 2>/dev/null || echo "local")

if [ "\$PROVIDER_MODE" != "api" ]; then
  if ! curl -sf http://127.0.0.1:8000/health >/dev/null 2>&1; then
    if command -v omlx >/dev/null 2>&1; then
      echo "Starting local oMLX server..."
      omlx start
    fi
  fi
fi

if [ ! -f "\$ISLAND_PID_FILE" ] || ! kill -0 "\$(cat "\$ISLAND_PID_FILE")" 2>/dev/null; then
  nohup "\$ISLAND_BIN" >/dev/null 2>&1 &
  sleep 0.6
fi

if [ -f "\$PID_FILE" ] && kill -0 "\$(cat "\$PID_FILE")" 2>/dev/null; then
  echo "Screen Copilot already running (PID: \$(cat "\$PID_FILE"))"
  exit 0
fi

nohup "$PYTHON_BIN" "\$SCRIPT" --poll 3 --cooldown 30 --diff-threshold 6.0 >> "\$OUT_LOG" 2>&1 &
sleep 1
echo "Screen Copilot started! Run 'copilot-status' to inspect or 'copilot-off' to stop."
EOF

cat > "$BIN_DIR/copilot-off" <<'EOF'
#!/bin/zsh
DATA_DIR="$HOME/.local/share/screen-copilot"
for f in "$DATA_DIR/copilot.pid" "$DATA_DIR/island.pid"; do
  if [ -f "$f" ]; then
    PID="$(cat "$f")"
    kill "$PID" 2>/dev/null || true
    rm -f "$f"
  fi
done
echo "Screen Copilot and Dynamic Island stopped."
EOF

cat > "$BIN_DIR/copilot-status" <<'EOF'
#!/bin/zsh
DATA_DIR="$HOME/.local/share/screen-copilot"
if [ -f "$DATA_DIR/island.pid" ] && kill -0 "$(cat "$DATA_DIR/island.pid")" 2>/dev/null; then
  echo "Dynamic Island: running (PID: $(cat "$DATA_DIR/island.pid"))"
else
  echo "Dynamic Island: stopped"
fi
if [ -f "$DATA_DIR/copilot.pid" ] && kill -0 "$(cat "$DATA_DIR/copilot.pid")" 2>/dev/null; then
  echo "Watcher:        running (PID: $(cat "$DATA_DIR/copilot.pid"))"
else
  echo "Watcher:        stopped"
fi
echo "=== Recent logs ==="
tail -n 8 "$DATA_DIR/stdout.log" 2>/dev/null || echo "(no logs yet)"
EOF

cat > "$BIN_DIR/copilot-memory" <<EOF
#!/bin/zsh
DATA_DIR="\$HOME/.local/share/screen-copilot"
CMD="\${1:-show}"
case "\$CMD" in
  show)
    echo "=== Long-Term Memory (MEMORY.md) ==="
    [ -f "\$DATA_DIR/MEMORY.md" ] && cat "\$DATA_DIR/MEMORY.md" || echo "(empty)"
    echo ""
    echo "=== Short-Term Context (last 8) ==="
    if [ -f "\$DATA_DIR/short_term_memory.json" ]; then
      "$PYTHON_BIN" -c '
import json, pathlib
p = pathlib.Path.home() / ".local/share/screen-copilot/short_term_memory.json"
for x in json.loads(p.read_text(encoding="utf-8"))[-8:]:
    ts, kind, app, text = x.get("ts"), x.get("kind"), x.get("app"), x.get("text")
    print(f"- [{ts}] ({kind}/{app}) {text}")
' 2>/dev/null || true
    else
      echo "(empty)"
    fi
    ;;
  clear-short)
    rm -f "\$DATA_DIR/short_term_memory.json"
    echo "Cleared short-term memory."
    ;;
  clear-all)
    rm -f "\$DATA_DIR/short_term_memory.json" "\$DATA_DIR/long_term_memory.json" "\$DATA_DIR/MEMORY.md"
    echo "Cleared all short-term and long-term memories."
    ;;
  *)
    echo "Usage: copilot-memory [show | clear-short | clear-all]"
    ;;
esac
EOF

cp "$REPO_DIR/scripts/cua-wechat-draft" "$BIN_DIR/cua-wechat-draft"
chmod +x "$BIN_DIR/cua-py" "$BIN_DIR/copilot-on" "$BIN_DIR/copilot-off" "$BIN_DIR/copilot-status" "$BIN_DIR/copilot-memory" "$BIN_DIR/cua-wechat-draft"

if [ ! -f "$CFG_DIR/provider.json" ]; then
  cat > "$CFG_DIR/provider.json" <<'EOF'
{
  "mode": "local",
  "local": {
    "base_url": "http://127.0.0.1:8000",
    "api_key": "omlx",
    "model": "Qwen4-35B-A3B-oQ3e-mtp"
  },
  "api": {
    "base_url": "",
    "api_key": "",
    "model": ""
  }
}
EOF
fi

echo "==> Done! Ensure $BIN_DIR is in your PATH, then run: copilot-on"
