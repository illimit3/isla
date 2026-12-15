#!/usr/bin/env python3
"""Local OpenClaw-style Proactive Screen Copilot powered by oMLX (Qwen4-35B-A3B) + cua-driver.

Features:
- Ultra-lightweight watcher (3s poll, 0 GPU when idle)
- Change-triggered + 30s cooldown throttling
- Privacy blocklist (skips password managers & lock screen)
- 100% local multimodal inference via oMLX (http://127.0.0.1:8000/v1)
- Non-intrusive macOS notifications + explicit user-confirmed cua-driver execution
"""

import argparse
import base64
import io
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import numpy as np
from PIL import Image

from cua_executor import is_cua_action_request, run_pi_cua_task
from live_cua import Stopped, interruptible_read, route, run_live
from draft_cua import run_draft
from iphone_bridge import sync_to_icloud_notes
from memory_store import AgenticMemoryStore
from radar_engine import ensure_persona_files, load_soul_text, run_radar_sweep

OMLX_BASE = os.environ.get("OMLX_BASE_URL", "http://127.0.0.1:8000")
MODEL_ID = os.environ.get("OMLX_MODEL_ID", "Qwen4-35B-A3B-oQ3e-mtp")
PROVIDER_CONFIG_FILE = Path.home() / ".config" / "screen-copilot" / "provider.json"
DATA_DIR = Path.home() / ".local" / "share" / "screen-copilot"
LOG_FILE = DATA_DIR / "events.jsonl"
PID_FILE = DATA_DIR / "copilot.pid"
ISLAND_STATE_FILE = DATA_DIR / "island_state.json"
ISLAND_DECISION_FILE = DATA_DIR / "island_decision.json"
ISLAND_PROMPT_FILE = DATA_DIR / "island_prompt.json"
ISLAND_IPHONE_ACTION_FILE = DATA_DIR / "island_iphone_action.json"
LATEST_CAPTURE_FILE = DATA_DIR / "latest_capture.png"
ISLAND_PID_FILE = DATA_DIR / "island.pid"


def load_provider_config() -> dict:
    default_cfg = {
        "mode": "local",
        "local": {"base_url": OMLX_BASE, "api_key": "omlx", "model": MODEL_ID},
        "api": {"base_url": "", "api_key": "", "model": ""},
    }
    if PROVIDER_CONFIG_FILE.exists():
        try:
            raw = json.loads(PROVIDER_CONFIG_FILE.read_text(encoding="utf-8"))
            for k in ("mode", "local", "api"):
                if k in raw:
                    default_cfg[k] = raw[k]
        except Exception:
            pass
    return default_cfg


def resolve_endpoint(cfg: dict) -> tuple[str, str, str, str] | None:
    """Return (kind, base_url, api_key, model) or None if unavailable."""
    mode = str(cfg.get("mode", "local")).lower()
    loc = cfg.get("local") or {}
    api = cfg.get("api") or {}
    loc_base = (loc.get("base_url") or OMLX_BASE).rstrip("/")
    api_base = (api.get("base_url") or "").rstrip("/")
    api_ready = bool(api_base and api.get("model"))

    if mode == "api":
        return ("api", api_base, api.get("api_key") or "", api.get("model") or "") if api_ready else None

    if omlx_healthy(loc_base):
        return ("local", loc_base, loc.get("api_key") or "omlx", loc.get("model") or MODEL_ID)

    if mode == "auto" and api_ready:
        return ("api", api_base, api.get("api_key") or "", api.get("model") or "")
    return None


def shutdown_island() -> None:
    if ISLAND_PID_FILE.exists():
        try:
            ipid = int(ISLAND_PID_FILE.read_text(encoding="utf-8").strip())
            os.kill(ipid, signal.SIGTERM)
        except Exception:
            pass
        try:
            ISLAND_PID_FILE.unlink()
        except OSError:
            pass

PRIVACY_BLOCKLIST = {
    "1Password",
    "Bitwarden",
    "Keychain Access",
    "钥匙串访问",
    "loginwindow",
    "ScreenSaverEngine",
    "SecurityAgent",
}

SYSTEM_PROMPT_SUFFIX = """
核心输出纪律（严格遵守）：
1. **绝不当复读机**：如果屏幕平淡无奇（普通浏览/常规终端输出），必须返回 `"should_notify": false, "category": "silent"`，绝不要输出“终端正常使用中，无需介入”这类废话。
2. **只在真正值得探头时返回 `"should_notify": true`**：
   - `category: "assist"`：终端/IDE 明显报错卡壳，或有明确的一键省事操作；
   - `category: "share"`：看到值得收藏的硬核论文/精彩图表/可发自媒体或变现的灵感，提议点「AirDrop」甩到 iPhone 或「存到 iPhone」——**此类必须把 `can_act` 设为 `false`**（灵动岛自带原生 AirDrop 与存 iPhone 按钮，禁止编造打开备忘录的按键步骤）；
   - `category: "mood"`：仅当环境信号提示“情绪价值预算可用”且用户深夜肝活/连续专注很久/刚解完难题时，偶尔给一句真诚鼓励或应景冷笑话（`can_act` 必须为 `false`）。
3. **禁止重复提醒**：不要重复之前已经说过的内容。
4. **安全操作**：只有在存在明确、安全、可逆的 GUI 操作时才把 `can_act` 设为 `true`。

你必须**严格只输出一个 JSON 对象**（不要输出 Markdown 代码块之外的多余文字），格式如下：
{
  "should_notify": false,
  "category": "silent",
  "urgency": "low",
  "title": "不超过16字的中文简短标题",
  "summary": "不超过65字的具体发现、提案或情绪价值",
  "can_act": false,
  "action_description": "若用户点击确认，将执行什么具体动作（简短中文）",
  "action_plan": {
    "app_name": "目标应用名称",
    "steps": [
      {"type": "click_query", "query": "按钮或控件文字"},
      {"type": "type_text", "text": "要输入的文字"},
      {"type": "hotkey", "keys": ["cmd", "r"]}
    ]
  }
}
"""


def build_system_prompt() -> str:
    return f"{load_soul_text()}\n\n{SYSTEM_PROMPT_SUFFIX}"


def get_frontmost_app() -> tuple[str, str]:
    script = '''
    tell application "System Events"
        set frontApp to first application process whose frontmost is true
        set appName to name of frontApp
        set winTitle to ""
        try
            set winTitle to name of front window of frontApp
        end try
        return appName & "|||" & winTitle
    end tell
    '''
    try:
        out = subprocess.check_output(["osascript", "-e", script], text=True, timeout=3).strip()
        if "|||" in out:
            app, title = out.split("|||", 1)
            return app.strip(), title.strip()
        return out, ""
    except Exception:
        return "Unknown", ""


FULL_SCREEN_HINTS = ("整个屏幕", "全屏", "左右", "两边", "对比", "多窗口", "所有窗口", "desktop", "full screen")


def capture_active_window(app_hint: str = "", max_w: int = 1024) -> tuple[Image.Image, np.ndarray, str, str] | None:
    """Capture ONLY the currently focused frontmost window (works across monitors, sharper text, no background clutter)."""
    try:
        wins = cua_call("list_windows", {}).get("windows") or []
    except Exception:
        return None
    normal = [
        w for w in wins
        if w.get("layer", 0) == 0
        and w.get("is_on_screen", True)
        and w.get("on_current_space", True)
        and (w.get("app_name") or "") not in PRIVACY_BLOCKLIST
        and (w.get("bounds") or {}).get("width", 0) >= 200
        and (w.get("bounds") or {}).get("height", 0) >= 150
    ]
    if not normal:
        return None
    normal.sort(key=lambda w: (w.get("z_index") if w.get("z_index") is not None else 999, -w.get("window_id", 0)))

    chosen = normal[0]
    if app_hint and app_hint != "Unknown":
        aliases = APP_ALIASES.get(app_hint.lower(), [app_hint.lower()])
        for w in normal:
            if any(a in (w.get("app_name") or "").lower() for a in aliases):
                chosen = w
                break

    try:
        st = cua_call(
            "get_window_state",
            {
                "pid": chosen["pid"],
                "window_id": chosen["window_id"],
                "include_accessibility_tree": False,
                "display_only": True,
            },
        )
        b64_png = st.get("screenshot_png_b64")
        if not b64_png:
            return None
        img = Image.open(io.BytesIO(base64.b64decode(b64_png))).convert("RGB")
        thumb = np.asarray(img.resize((48, 30), Image.Resampling.BILINEAR).convert("L"), dtype=np.float32)
        if img.width > max_w:
            ratio = max_w / img.width
            img = img.resize((max_w, int(img.height * ratio)), Image.Resampling.LANCZOS)
        return img, thumb, (chosen.get("app_name") or app_hint), (chosen.get("title") or "")
    except Exception:
        return None


def capture_screen(max_w: int = 960, app_hint: str = "", force_full_screen: bool = False) -> tuple[Image.Image, np.ndarray, str, str]:
    """Active-window-first capture with automatic full-desktop fallback."""
    if not force_full_screen:
        win_cap = capture_active_window(app_hint=app_hint, max_w=max_w)
        if win_cap is not None:
            return win_cap

    last_err = None
    for attempt in range(2):
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            tmp_path = tf.name
        try:
            subprocess.run(
                [
                    "cua-driver",
                    "call",
                    "get_desktop_state",
                    json.dumps({"max_image_dimension": max_w, "screenshot_out_file": tmp_path}),
                ],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
            img = Image.open(tmp_path).convert("RGB")
            thumb = np.asarray(img.resize((48, 30), Image.Resampling.BILINEAR).convert("L"), dtype=np.float32)
            return img, thumb, app_hint, ""
        except Exception as e:
            last_err = e
            if attempt == 0:
                time.sleep(0.4)
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    raise RuntimeError(f"cua-driver get_desktop_state failed: {last_err}")


def omlx_healthy(base_url: str = OMLX_BASE) -> bool:
    try:
        with urllib.request.urlopen(f"{base_url.rstrip('/')}/health", timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False


def analyze_screen(
    img: Image.Image,
    app_name: str,
    win_title: str,
    recent_notes: list[str],
    force_observe: bool = False,
    user_instruction: str | None = None,
    memory_context: str = "",
    ambient_context: str = "",
    base_url: str = OMLX_BASE,
    api_key: str = "omlx",
    model_id: str = MODEL_ID,
    is_local: bool = True,
) -> dict:
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=80)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    user_text = (
        f"当前前台应用：{app_name}\n"
        f"当前窗口标题：{win_title or '(无标题)'}\n"
        f"当前时间：{datetime.now().strftime('%H:%M:%S')}\n"
    )
    if ambient_context:
        user_text += f"环境氛围信号：{ambient_context}\n"
    if memory_context:
        user_text += f"\n{memory_context}\n"
    if user_instruction:
        user_text += (
            f"\n【用户主动发来指令】：{user_instruction}\n"
            "请结合【长期记忆】【短期上下文】与当前屏幕截图直接回答用户的问题（注意衔接上一轮未完成的上下文，例如刚才提到的人物/任务）；"
            "或在用户明确要求操作界面时给出 `can_act: true` 与 `action_plan`。"
            "此时必须将 `should_notify` 设为 `true`，`summary` 可适当详细（最多 120 字）直接给出清晰答案。"
        )
    else:
        if recent_notes:
            user_text += "最近已提醒过（请勿重复）：\n- " + "\n- ".join(recent_notes[-3:]) + "\n"
        if force_observe:
            user_text += "（本次为首次自检模式：请正常分析当前屏幕内容，并在 summary 中简洁描述你看到了什么以及当前是否有值得提醒或协助的点。）"
        else:
            user_text += "请判断当前屏幕是否值得主动探头（assist/share/mood），无高价值内容则严格 silent，输出 JSON。"

    # System 1 passive watch uses reasoning_effort="none" (~1-2s, minimal GPU);
    # System 2 user Q&A uses reasoning_effort="low" for deeper reasoning.
    effort = "low" if user_instruction else "none"
    max_tok = 768 if user_instruction else 256
    payload = {
        "model": model_id,
        "messages": [
            {"role": "system", "content": build_system_prompt()},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_text},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                ],
            },
        ],
        "max_tokens": max_tok,
        "temperature": 0.35 if not user_instruction else 0.2,
    }
    if is_local:
        payload["reasoning_effort"] = effort
    endpoint = base_url.rstrip("/")
    if not endpoint.endswith("/v1"):
        endpoint = f"{endpoint}/v1"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(
        f"{endpoint}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
    )
    t0 = time.perf_counter()
    with urllib.request.urlopen(req, timeout=120) as resp:
        res = json.loads(resp.read().decode("utf-8"))
    dt = time.perf_counter() - t0
    content = (res["choices"][0]["message"].get("content") or "").strip()
    usage = res.get("usage", {})
    m = re.search(r"\{[\s\S]*\}", content)
    if not m:
        return {"should_notify": False, "_raw": content, "_latency_s": round(dt, 2), "_tps": usage.get("generation_tokens_per_second", 0)}
    parsed = json.loads(m.group(0))
    parsed["_latency_s"] = round(dt, 2)
    parsed["_tps"] = round(float(usage.get("generation_tokens_per_second", 0)), 1)
    return parsed


def send_notification(title: str, message: str):
    safe_title = title.replace('"', '\\"').replace("\n", " ")
    safe_msg = message.replace('"', '\\"').replace("\n", " ")
    subprocess.run(
        ["osascript", "-e", f'display notification "{safe_msg}" with title "Qwen4 桌面助手" subtitle "{safe_title}"'],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def ask_user_confirmation(title: str, summary: str, action_desc: str) -> bool:
    body = f"{summary}\n\n建议代操作：{action_desc}\n\n是否让 Qwen4 通过 cua-driver 执行？"
    safe_title = title.replace('"', '\\"')
    safe_body = body.replace('"', '\\"')
    script = (
        f'display dialog "{safe_body}" with title "Qwen4 主动助手 — {safe_title}" '
        f'buttons {{"忽略", "执行操作"}} default button "忽略" giving up after 20'
    )
    try:
        out = subprocess.check_output(["osascript", "-e", script], text=True, timeout=25)
        return "button returned:执行操作" in out and "gave up:true" not in out
    except Exception:
        return False


def cua_call(tool: str, args: dict) -> dict:
    out = subprocess.check_output(["cua-driver", "call", tool, json.dumps(args)], text=True, timeout=15)
    return json.loads(out)


APP_ALIASES = {
    "wechat": ["wechat", "微信"],
    "微信": ["微信", "wechat"],
    "lark": ["lark", "feishu", "飞书"],
    "feishu": ["feishu", "lark", "飞书"],
    "飞书": ["飞书", "lark", "feishu"],
    "finder": ["finder", "访达"],
    "访达": ["访达", "finder"],
    "calculator": ["calculator", "计算器"],
    "计算器": ["计算器", "calculator"],
    "notes": ["notes", "备忘录"],
    "备忘录": ["备忘录", "notes"],
    "system settings": ["system settings", "系统设置"],
    "系统设置": ["系统设置", "system settings"],
    "preview": ["preview", "预览"],
    "预览": ["预览", "preview"],
    "chrome": ["google chrome", "chrome"],
}


def update_island(
    status: str,
    pill_text: str,
    title: str,
    summary: str,
    meta: str = "",
    can_act: bool = False,
    action_description: str = "",
    auto_expand: bool = False,
    event_id: str | None = None,
    airdrop_file: str | None = None,
    sync_text: str | None = None,
    mark: dict | None = None,
    interruptible: bool = False,
) -> str:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    eid = event_id or f"ev_{int(time.time() * 1000)}"
    payload = {
        "id": eid,
        "status": status,
        "pill_text": pill_text,
        "title": title,
        "summary": summary,
        "action_description": action_description,
        "can_act": can_act,
        "meta": meta,
        "auto_expand": auto_expand,
        "airdrop_file": (airdrop_file if airdrop_file is not None else
                         str(LATEST_CAPTURE_FILE) if LATEST_CAPTURE_FILE.exists() else ""),
        "sync_text": sync_text or summary,
        "mark": mark,
        "interruptible": interruptible,
    }
    tmp = ISLAND_STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(ISLAND_STATE_FILE)
    return eid


def island_running() -> bool:
    try:
        if ISLAND_PID_FILE.exists():
            os.kill(int(ISLAND_PID_FILE.read_text().strip()), 0)
            return True
    except Exception:
        pass
    return False


def wait_island_decision(event_id: str, timeout_s: float = 25.0, cancel=None) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if cancel and cancel():
            return False
        if ISLAND_DECISION_FILE.exists():
            try:
                data = json.loads(ISLAND_DECISION_FILE.read_text(encoding="utf-8"))
                if data.get("id") == event_id:
                    ISLAND_DECISION_FILE.unlink(missing_ok=True)
                    return data.get("decision") == "execute"
            except Exception:
                pass
        time.sleep(0.25)
    return False


def consume_island_prompt() -> tuple[str | None, dict | None]:
    # Claim the submitted file before reading so a newer instruction survives.
    pending = ISLAND_PROMPT_FILE.with_suffix(".reading")
    try:
        ISLAND_PROMPT_FILE.replace(pending)
    except FileNotFoundError:
        return None, None
    try:
        data = json.loads(pending.read_text(encoding="utf-8"))
        return (data.get("prompt") or "").strip() or None, data.get("target")
    except (ValueError, AttributeError, OSError):
        return None, None
    finally:
        pending.unlink(missing_ok=True)


STATUS_TITLES = {"success": "操作已核验", "needs_login": "需要登录", "needs_input": "等待正文",
                 "needs_confirmation": "等待确认", "draft_ready": "已填草稿 · 未发表",
                 "failed": "操作受阻", "unverified": "结果未核验", "cancelled": "已停止"}


def handle_live(prompt, mode, endpoint, target, cancel):
    title = {"guide": "屏幕标注", "named": "应用操作", "draft": "QQ 空间草稿"}.get(mode, "当前窗口操作")

    def progress(message):
        update_island("acting", title, title, message, meta="本机", interruptible=True)

    def approve(detail, mark):
        eid = update_island("action", "确认操作", "请核对标注位置", detail[:140],
                            action_description="仅执行这一步", can_act=True, auto_expand=True,
                            mark=mark, interruptible=True, meta="25 秒")
        return wait_island_decision(eid, cancel=cancel)

    progress("正在读取当前窗口…")
    if mode == "draft":
        result = run_draft(prompt, endpoint, PRIVACY_BLOCKLIST, progress, approve, cancel)
    else:
        app = None
        if mode == "named":
            parsed = re.match(r'^/app\s+(?:"([^"]+)"|(\S+))\s+(.+)$', prompt, re.I)
            if not parsed:
                update_island("notify", title, "请输入应用和动作", "例如 /app 访达 点击下载", auto_expand=True)
                return
            app, prompt = parsed[1] or parsed[2], parsed[3]
        if app and route(prompt)[0] == "guide":
            mode, prompt = route(prompt)
        result = run_live(prompt, mode == "guide", endpoint, PRIVACY_BLOCKLIST, progress, approve,
                          cancel, target, app=app)
    event = {k: v for k, v in result.items() if k not in ("summary", "mark")}
    event.update(ts=datetime.now().isoformat(timespec="seconds"), mode="live_cua" if mode == "live" else mode)
    append_event(event)
    print("[CUA]", json.dumps(event), flush=True)
    if not cancel():
        mark = result.get("mark")
        summary = result["summary"]
        update_island("done" if result["ok"] else "notify", title,
                      "已标注 · 9 秒后消失" if mark else STATUS_TITLES.get(result["status"], title), summary,
                      meta=f"{result['latency_s']}s", auto_expand=True, mark=mark, airdrop_file="")


def handle_iphone_action() -> None:
    if not ISLAND_IPHONE_ACTION_FILE.exists():
        return
    try:
        data = json.loads(ISLAND_IPHONE_ACTION_FILE.read_text(encoding="utf-8"))
        ISLAND_IPHONE_ACTION_FILE.unlink(missing_ok=True)
    except Exception:
        ISLAND_IPHONE_ACTION_FILE.unlink(missing_ok=True)
        return
    if data.get("action") == "sync_note":
        title = data.get("title") or "Isla 速记"
        body = data.get("body") or ""
        ok, msg = sync_to_icloud_notes(title, body)
        print(f"[{datetime.now().strftime('%H:%M:%S')}] [iPhone Sync] ok={ok} {msg}", flush=True)


RADAR_TRIGGER_HINTS = ("雷达", "扫一下机会", "找点机会", "有什么新机会", "信息差", "run radar", "radar")


def is_radar_request(prompt: str) -> bool:
    low = prompt.lower()
    return any(k in low for k in RADAR_TRIGGER_HINTS)


def append_event(event: dict):
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with LOG_FILE.open("a", encoding="utf-8") as f:
        f.write(json.dumps(event, ensure_ascii=False) + "\n")


def main():
    parser = argparse.ArgumentParser(description="Local Proactive Screen Copilot (oMLX + cua-driver)")
    parser.add_argument("--poll", type=float, default=3.0, help="Lightweight watcher poll interval in seconds")
    parser.add_argument("--cooldown", type=float, default=30.0, help="Minimum seconds between Qwen4 vision calls")
    parser.add_argument("--radar-interval", type=float, default=1800.0, help="24h Opportunity Radar heartbeat interval in seconds (0=disable)")
    parser.add_argument("--diff-threshold", type=float, default=6.0, help="Mean grayscale diff (0-255) to trigger analysis")
    parser.add_argument("--once", action="store_true", help="Capture and analyze once, then exit")
    parser.add_argument("--dry-run", action="store_true", help="Do not show macOS popups or execute actions")
    args = parser.parse_args()

    ensure_persona_files()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not args.once:
        PID_FILE.write_text(str(os.getpid()), encoding="utf-8")

    running = True

    def handle_stop(signum, frame):
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, handle_stop)
    signal.signal(signal.SIGINT, handle_stop)

    last_thumb = None
    last_app_key = None
    last_call_ts = 0.0
    last_poll_ts = 0.0
    last_mood_ts = 0.0
    last_radar_ts = time.time() - max(0.0, args.radar_interval - 180.0) if args.radar_interval > 0 else 0.0
    app_focus_start_ts = time.time()
    offline_streak = 0
    recent_notes: list[str] = []
    provider_cfg = load_provider_config()
    memory = AgenticMemoryStore(DATA_DIR, OMLX_BASE, MODEL_ID)

    print(
        f"[{datetime.now().strftime('%H:%M:%S')}] Isla Copilot started "
        f"(poll={args.poll}s, cooldown={args.cooldown}s, radar={args.radar_interval}s, "
        f"long_term_memories={len(memory.active_long_term())})",
        flush=True,
    )
    if not args.dry_run:
        update_island(
            status="idle",
            pill_text="Isla · 守望中",
            title="Isla 已就绪",
            summary="超紧凑刘海模式 + 24h 信息差雷达 + iPhone 原生联动（AirDrop / iCloud 备忘录 / 提醒事项）。",
            meta="0 GPU",
            auto_expand=False,
        )

    while running:
        if not args.once:
            handle_iphone_action()
        user_prompt, target = (None, None) if args.once else consume_island_prompt()
        mode, instruction = route(user_prompt or "")
        if not mode and user_prompt and is_cua_action_request(user_prompt) and not is_radar_request(user_prompt):
            mode = "live"
        if mode == "stop":
            if not args.dry_run:
                update_island("idle", "已停止", "已停止", "已清除标注。之前执行的操作不会撤销。")
            continue

        def cancelled():
            return not running or ISLAND_PROMPT_FILE.exists()

        now = time.time()

        # Fast-path: if no manual prompt and poll interval hasn't elapsed, sleep briefly (0.35s)
        if not user_prompt and not args.once and (now - last_poll_ts) < args.poll:
            time.sleep(0.35)
            continue
        last_poll_ts = now

        # Auto-shutdown watchdog: if model service is stopped (and no API fallback), cleanly shut down island + watcher
        provider_cfg = load_provider_config()
        resolved = resolve_endpoint(provider_cfg)
        if resolved is None:
            offline_streak += 1
            if user_prompt and not args.dry_run:
                update_island("notify", "离线", "模型未连接", "指令未执行，请检查 oMLX 服务。", auto_expand=True)
            if not args.once and offline_streak >= 3:
                print(f"[{datetime.now().strftime('%H:%M:%S')}] Model service stopped -> auto-shutting down Dynamic Island and watcher.", flush=True)
                shutdown_island()
                break
            if args.once:
                print("Model service unavailable.", flush=True)
                break
            time.sleep(args.poll)
            continue
        offline_streak = 0
        ep_kind, ep_base, ep_key, ep_model = resolved

        if mode in ("guide", "live", "draft", "named"):
            if not args.dry_run:
                if ep_kind == "local":
                    handle_live(instruction, mode, (ep_base, ep_key, ep_model), target, cancelled)
                else:
                    update_island("notify", "仅支持本机", "当前未使用本地模型",
                                  "请启动 oMLX 并选择本地模式。未向云端发送截图。", auto_expand=True)
            last_call_ts = time.time()
            continue

        app_name, win_title = get_frontmost_app()

        # --- 24h OPPORTUNITY RADAR (Manual trigger or OpenClaw-style background heartbeat) ---
        hour_now = datetime.now().hour
        manual_radar = bool(not mode and user_prompt and is_radar_request(user_prompt))
        auto_radar_due = (
            not args.once
            and not user_prompt
            and args.radar_interval > 0
            and (now - last_radar_ts) >= args.radar_interval
            and (8 <= hour_now <= 23)
        )
        if manual_radar or auto_radar_due:
            last_radar_ts = now
            if manual_radar and not args.dry_run:
                update_island(
                    status="radar",
                    pill_text="雷达巡检",
                    title="正在扫描 24h 信息差雷达...",
                    summary="正在抓取 HF Daily Papers / Trending Models / GitHub AI / HN 并由本地 Qwen4 筛选高价值机会...",
                    meta="雷达",
                    auto_expand=True,
                )
            try:
                mem_ctx = memory.retrieve_context(query="AI 论文 模型 开源 赚钱 机会", app="Radar", window="")
                r_res = run_radar_sweep(
                    base_url=ep_base,
                    api_key=ep_key,
                    model_id=ep_model,
                    is_local=(ep_kind == "local"),
                    memory_context=mem_ctx,
                    force_report=manual_radar,
                )
                print(
                    f"[{datetime.now().strftime('%H:%M:%S')}] [Radar] signal={r_res.get('signal')} "
                    f"fetched={r_res.get('fetched')} unseen={r_res.get('unseen')} "
                    f"title={r_res.get('title', 'HEARTBEAT_OK')!r}",
                    flush=True,
                )
                if r_res.get("signal"):
                    r_title = r_res.get("title") or "发现新信息差机会"
                    r_sum = r_res.get("summary") or ""
                    r_note = r_res.get("note_markdown") or r_sum
                    memory.add_short_term("radar", "Radar", r_title, r_sum, trigger_consolidation=True)
                    if not args.dry_run:
                        update_island(
                            status="radar",
                            pill_text="新机会",
                            title=f"📡 {r_title}",
                            summary=r_sum + "（已同步 iPhone 备忘录）",
                            meta=f"{r_res.get('_tps', 0)} tok/s",
                            auto_expand=True,
                            sync_text=r_note,
                        )
                elif manual_radar and not args.dry_run:
                    update_island(
                        status="idle",
                        pill_text="守望中",
                        title="本轮雷达无高价值新机会",
                        summary=f"已扫描 {r_res.get('fetched', 0)} 条源（新增 {r_res.get('unseen', 0)} 条），暂未发现明显信息差。",
                        meta="HEARTBEAT_OK",
                        auto_expand=True,
                    )
            except Exception as e:
                print(f"[warn] radar sweep failed: {e}", flush=True)
                if manual_radar and not args.dry_run:
                    update_island(
                        status="notify",
                        pill_text="雷达异常",
                        title="雷达巡检出错",
                        summary=str(e)[:100],
                        meta="异常",
                        auto_expand=True,
                    )
            if manual_radar:
                continue

        # --- SYSTEM 2 FAST ROUTE: Actionable CUA task -> Pi Harness + cua-driver ---
        if user_prompt and mode == "pi":
            if args.dry_run:
                continue
            user_prompt = instruction
            if not omlx_healthy():
                if not args.dry_run:
                    update_island(
                        status="notify",
                        pill_text="Qwen4 · 服务未启动",
                        title="oMLX 未运行",
                        summary="请先在终端运行 omlx start 或 copilot-on 启动本地模型。",
                        meta="离线",
                        auto_expand=True,
                    )
                continue

            mem_ctx = memory.retrieve_context(query=user_prompt, app=app_name, window=win_title)
            memory.add_short_term("user_prompt", app_name, win_title, user_prompt, trigger_consolidation=False)
            if not args.dry_run:
                update_island(
                    status="acting",
                    pill_text="⚡ CUA 执行中...",
                    title=f"pi CUA：{user_prompt[:16]}",
                    summary="已交给 pi Harness + cua-driver 多步闭环执行（AX 优先 + 批处理）...",
                    meta="System 2",
                    interruptible=True,
                    auto_expand=True,
                )
            cua_res = run_pi_cua_task(
                user_prompt=user_prompt,
                memory_context=mem_ctx,
                front_app=app_name,
                front_window=win_title,
                cancel=cancelled,
            )
            if cancelled():
                continue
            cua_summary = cua_res.get("summary") or "执行完成。"
            cua_dt = cua_res.get("latency_s", 0)
            memory.add_short_term("action", app_name, win_title, cua_summary, trigger_consolidation=True)
            append_event({
                "ts": datetime.now().isoformat(timespec="seconds"),
                "mode": "pi_cua",
                "app": app_name,
                "prompt": user_prompt,
                "result": cua_res,
            })
            print(
                f"[{datetime.now().strftime('%H:%M:%S')}] [pi-CUA] ok={cua_res.get('ok')} "
                f"latency={cua_dt}s | {cua_summary}",
                flush=True,
            )
            if not args.dry_run:
                update_island(
                    status="done" if cua_res.get("ok") else "notify",
                    pill_text="Qwen4 · CUA 完成" if cua_res.get("ok") else "Qwen4 · CUA 提示",
                    title=STATUS_TITLES.get(cua_res.get("status"), "CUA 执行反馈"),
                    summary=cua_summary,
                    meta=f"{cua_dt}s",
                    auto_expand=True,
                )
            last_call_ts = time.time()
            continue

        if not user_prompt and app_name in PRIVACY_BLOCKLIST:
            if args.once:
                print(f"Skipped privacy-blocked app: {app_name}")
                break
            time.sleep(0.35)
            continue

        want_full = bool(user_prompt and any(h in user_prompt.lower() for h in FULL_SCREEN_HINTS))
        try:
            img, thumb, cap_app, cap_win = capture_screen(
                max_w=1280 if user_prompt else 1024,
                app_hint=app_name,
                force_full_screen=want_full,
            )
            if cap_app and cap_app != "Unknown":
                app_name = cap_app
            if cap_win:
                win_title = cap_win
        except Exception as e:
            print(f"[warn] screencapture failed: {e}", flush=True)
            if user_prompt and not args.dry_run:
                update_island(
                    status="notify",
                    pill_text="Qwen4 · 截屏重试失败",
                    title="暂时无法截屏",
                    summary="cua-driver 截屏暂时失败，请稍后重试或运行 cua-driver permissions status 检查。",
                    meta="异常",
                    auto_expand=True,
                )
            if args.once:
                break
            time.sleep(2.0)
            continue

        app_key = f"{app_name}::{win_title}"
        if app_key != last_app_key:
            app_focus_start_ts = now
        focus_mins = int((now - app_focus_start_ts) // 60)
        mood_budget_ok = (now - last_mood_ts) >= 3600.0
        hour_now = datetime.now().hour
        period = "深夜" if (hour_now >= 23 or hour_now < 6) else ("上午" if hour_now < 12 else ("下午" if hour_now < 18 else "晚上"))
        ambient_ctx = f"{period}，已在当前窗口连续停留约 {focus_mins} 分钟，情绪价值预算={'可用' if mood_budget_ok else '冷却中(请勿发mood类消息)'}"

        diff_score = float(np.mean(np.abs(thumb - last_thumb))) if last_thumb is not None else 999.0
        now = time.time()
        changed = (app_key != last_app_key) or (diff_score >= args.diff_threshold)
        cooldown_ok = (now - last_call_ts) >= args.cooldown

        if user_prompt or args.once or (changed and cooldown_ok):
            if resolved is None:
                print(f"[{datetime.now().strftime('%H:%M:%S')}] Model service not running, skipping vision call.", flush=True)
            else:
                try:
                    img.save(LATEST_CAPTURE_FILE, format="PNG")
                except Exception:
                    pass
                last_thumb = thumb
                last_app_key = app_key
                last_call_ts = now
                if not args.dry_run:
                    update_island(
                        status="thinking",
                        pill_text="思考",
                        title=f"指令：{user_prompt[:18]}" if user_prompt else "正在分析当前屏幕...",
                        summary=f"正在通过{'本地 oMLX' if ep_kind == 'local' else '云端 API'}结合记忆与屏幕推理...",
                        meta=datetime.now().strftime("%H:%M:%S"),
                        auto_expand=bool(user_prompt),
                    )
                mem_ctx = memory.retrieve_context(query=user_prompt or "", app=app_name, window=win_title)
                if user_prompt:
                    memory.add_short_term("user_prompt", app_name, win_title, user_prompt, trigger_consolidation=False)
                try:
                    result = interruptible_read(
                        (lambda: not running) if args.once else cancelled, analyze_screen, img,
                        app_name,
                        win_title,
                        recent_notes,
                        force_observe=args.once,
                        user_instruction=user_prompt,
                        memory_context=mem_ctx,
                        ambient_context=ambient_ctx,
                        base_url=ep_base,
                        api_key=ep_key,
                        model_id=ep_model,
                        is_local=(ep_kind == "local"),
                    )
                except Stopped:
                    continue
                except Exception as e:
                    print(f"[warn] oMLX analyze failed: {e}", flush=True)
                    result = {"should_notify": bool(user_prompt), "title": "调用出错", "summary": str(e), "error": str(e)}

                # Enforce mood/joke pacing cooldown so Isla stays charming and never spammy
                if not user_prompt and result.get("category") == "mood":
                    if not mood_budget_ok:
                        result["should_notify"] = False
                    elif result.get("should_notify"):
                        last_mood_ts = time.time()

                # Record into layered memory (user interactions trigger async selective long-term consolidation)
                res_title = result.get("title") or ""
                res_summary = result.get("summary") or ""
                if user_prompt or result.get("should_notify"):
                    memory.add_short_term(
                        "assistant",
                        app_name,
                        win_title,
                        f"{res_title}: {res_summary}",
                        trigger_consolidation=bool(user_prompt),
                    )
                elif res_summary:
                    memory.add_short_term("screen_obs", app_name, win_title, res_summary, trigger_consolidation=False)

                event = {
                    "ts": datetime.now().isoformat(timespec="seconds"),
                    "app": app_name,
                    "window": win_title,
                    "diff": round(diff_score, 2),
                    "result": result,
                }
                append_event(event)
                print(
                    f"[{datetime.now().strftime('%H:%M:%S')}] app={app_name!r} diff={diff_score:.1f} "
                    f"notify={result.get('should_notify')} can_act={result.get('can_act')} "
                    f"latency={result.get('_latency_s')}s ({result.get('_tps')} tok/s) | {result.get('title', '')}: {result.get('summary', '')}",
                    flush=True,
                )

                tps_meta = f"{result.get('_tps', 0)} tok/s" if result.get("_tps") else datetime.now().strftime("%H:%M")
                if not args.dry_run:
                    title = result.get("title") or "屏幕观察"
                    summary = result.get("summary") or "一切正常。"
                    if result.get("should_notify"):
                        recent_notes.append(f"{title}: {summary}")
                        if result.get("can_act") and result.get("action_plan"):
                            action_desc = result.get("action_description") or "执行建议操作"
                            if island_running():
                                eid = update_island(
                                    status="action",
                                    pill_text=f"⚡ {title}",
                                    title=title,
                                    summary=summary,
                                    action_description=action_desc,
                                    can_act=True,
                                    meta=tps_meta,
                                    auto_expand=True,
                                )
                                approved = wait_island_decision(eid, timeout_s=25.0, cancel=cancelled)
                            else:
                                approved = ask_user_confirmation(title, summary, action_desc)
                            if approved and not cancelled():
                                # Only the user-visible, approved instruction is eligible.
                                # Never execute hidden action_plan steps generated from screen text.
                                if ep_kind == "local":
                                    handle_live(action_desc, "live", (ep_base, ep_key, ep_model),
                                                target, cancelled)
                                else:
                                    update_island("notify", "仅支持本机", "操作需要本地模型",
                                                  "没有执行建议操作。", auto_expand=True)
                            else:
                                update_island(
                                    status="idle",
                                    pill_text="Qwen4 · 守望中",
                                    title=title,
                                    summary=summary,
                                    meta="已忽略",
                                    auto_expand=False,
                                )
                        else:
                            update_island(
                                status="notify",
                                pill_text=f"Qwen4 · {title}",
                                title=title,
                                summary=summary,
                                meta=tps_meta,
                                auto_expand=True,
                            )
                            if not island_running():
                                send_notification(title, summary)
                    else:
                        update_island(
                            status="idle",
                            pill_text="Qwen4 · 守望中",
                            title=title,
                            summary=summary,
                            meta=tps_meta,
                            auto_expand=False,
                        )

        if args.once:
            break
        time.sleep(0.35)

    if not args.once and PID_FILE.exists():
        try:
            if PID_FILE.read_text(encoding="utf-8").strip() == str(os.getpid()):
                PID_FILE.unlink()
        except OSError:
            pass
    print(f"[{datetime.now().strftime('%H:%M:%S')}] Screen Copilot stopped.", flush=True)


if __name__ == "__main__":
    main()
