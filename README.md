# Local Screen Copilot (Notch Dynamic Island + Dual-System CUA + Agentic Memory)

A lightweight, privacy-first **macOS proactive desktop copilot & Computer Use Agent (CUA)** built for Apple Silicon local VLMs (e.g. **oMLX + Qwen4-35B-A3B**) or any OpenAI-compatible multimodal API.

## Highlights

- **Native MacBook Notch Dynamic Island (`CopilotIsland.swift`)**:
  - Zero-dependency Swift/AppKit overlay that merges seamlessly into the MacBook hardware notch (`auxiliaryTopLeftArea` / `safeAreaInsets.top` + concave top ears).
  - Compact ears flank the physical camera when idle (`🟢 Qwen4 | 📷 | 守望中`); click to expand a sleek card + command input bar, press `Esc` to tuck back.
  - Auto-shuts down cleanly when the local model server stops (in `local` mode).
- **Dual-System Architecture (`screen_copilot.py` + `cua_executor.py`)**:
  - **System 1 (Fast Active-Window Watcher)**: Captures **only the currently focused active window** (works across monitors, sharper text, ignores background clutter), diff-gated + 30s cooldown, `reasoning_effort="none"` (~3s, 0 GPU when idle).
  - **System 2 (Agentic CUA Loop)**: Routes actionable commands to **`pi` Harness** (`@earendil-works/pi-coding-agent`) backed by **`cua-py`** (`cua_codex.py`), a Codex `cua_repl`-inspired API over `cua-driver`.
- **Background-First Native AX + Chrome DOM (`cua_codex.py`)**:
  - App-level active window tracking (`cua.get_app("QQ")`), compact numbered AX tree with regex filtering, and Chrome CDP `semantic_v2` DOM channel (`cua.get_browser()`), defaulting to background non-intrusive mode so it doesn't fight you for your mouse.
- **Layered Agentic Memory (`memory_store.py`)**:
  - Short-term working/episodic ring buffer + Mem0-style selective `ADD / UPDATE / INVALIDATE` long-term memory (`salience >= 0.65`, `×mentions` reinforcement, temporal validity, domain-scoped retrieval, and human-readable `MEMORY.md`).
- **Local / Cloud / Auto Provider Modes (`~/.config/screen-copilot/provider.json`)**:
  - Run 100% locally on `oMLX`, pure cloud API (`"mode": "api"` for zero local GPU/RAM), or `"auto"` (local-first with cloud fallback).

## Architecture

```text
┌────────────────────────────────────────────────────────────────┐
│            Native macOS Notch Island (CopilotIsland.swift)     │
│        Compact Notch Ears <-> Expanded Card & Prompt Input     │
└──────────────────────────────┬─────────────────────────────────┘
                               │ JSON IPC (~/.local/share/screen-copilot/)
┌──────────────────────────────▼─────────────────────────────────┐
│                screen_copilot.py (Dual-System)                 │
│  • Active-Window Capture + Diff Gate + 30s Cooldown            │
│  • Auto-Shutdown Watchdog + Local/API/Auto Provider Router     │
│  • Layered Agentic Memory (memory_store.py -> MEMORY.md)       │
└──────────────┬────────────────────────────────┬────────────────┘
               │ Q&A / Passive Watch            │ Actionable CUA Tasks
               ▼                                ▼
  oMLX / OpenAI-Compatible VLM         pi Harness (cua_executor.py)
  (e.g. Qwen4-35B-A3B-oQ3e-mtp)                 │
                                                ▼
                                     cua-py (cua_codex.py)
                              ┌─────────────────┴─────────────────┐
                              ▼                                   ▼
                     cua-driver Native AX               cua-driver Chrome CDP
                    + Atomic Skills (WeChat)             (semantic_v2 DOM)
```

## Prerequisites

- **macOS (Apple Silicon)** with Xcode Command Line Tools (`swiftc`)
- **Python 3.11+** (`pip install -r requirements.txt`)
- **[cua-driver](https://github.com/trycua/cua)** (`Accessibility` & `Screen Recording` granted; `Full Disk Access` for Chrome existing-profile DOM)
- **[pi](https://github.com/earendil-works/pi)** (`npm install -g --ignore-scripts @earendil-works/pi-coding-agent`)
- **[oMLX](https://github.com/jundot/omlx)** running a local multimodal model (e.g. `Qwen4-35B-A3B-oQ3e-mtp` on `http://127.0.0.1:8000`) **or** any OpenAI-compatible VLM API

## Quick Start

```bash
git clone https://github.com/illimit3/local-screen-copilot.git
cd local-screen-copilot
pip install -r requirements.txt
chmod +x install.sh scripts/cua-wechat-draft
./install.sh

# Start Dynamic Island + Proactive Watcher
copilot-on

# Check status & recent logs
copilot-status

# Inspect or clear short/long-term memories
copilot-memory
copilot-memory clear-all

# Stop Dynamic Island & watcher
copilot-off
```

## Switching to Cloud API / Remote vLLM

Edit `~/.config/screen-copilot/provider.json` (hot-reloaded without restarting):

```json
{
  "mode": "auto",
  "local": {
    "base_url": "http://127.0.0.1:8000",
    "api_key": "omlx",
    "model": "Qwen4-35B-A3B-oQ3e-mtp"
  },
  "api": {
    "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "api_key": "sk-your-key",
    "model": "qwen-vl-max"
  }
}
```

- `"local"`: Local `oMLX` only; Dynamic Island auto-shuts down ~10s after `omlx stop`.
- `"api"`: Cloud/remote API only (`copilot-on` skips starting local `oMLX`).
- `"auto"`: Local-first, seamlessly falls back to API when local `oMLX` is stopped.

## License

MIT
