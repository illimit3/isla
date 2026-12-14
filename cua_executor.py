#!/usr/bin/env python3
"""SOTA Local CUA Executor backed by Pi Harness + cua-driver + oMLX (Qwen4-35B-A3B).

Architecture highlights:
- Uses `pi` coding agent harness (with native Qwen XML tool-calling + preserve_thinking)
- Accessibility-first grounding via `cua-driver` (`list_windows` -> targeted `get_window_state(query=...)`)
- Batched actions via `cua-driver call run_steps` to minimize LLM round-trips
- Strict safety rails for irreversible actions (sending messages, deleting files, payments)
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Callable

CUA_SYSTEM_PROMPT = """你是运行在用户本机 macOS 上的高速 Computer Use Agent（仿 Codex `cua_repl` 架构）。

## 唯一推荐的两种工具（通过 bash 调用，严禁手拼冗长 `cua-driver` JSON！）
1. **微信搜人 / 搜群 / 填草稿 / 发消息**：
   - 一律用 `cua-wechat-draft '联系人或群聊名' '消息内容'`（1 次调用完成；仅当用户明确说“直接发送/发出去”时加 `--send`）。
2. **网页操作（Chrome 浏览器 DOM 通道 — 极速精准，优先于原生点击！）**：
   - 操作网页内容（查资料、填表单、点击网页按钮、打开链接）时，直接用 `cua-py` 调 `cua.get_browser()`：
   ```python
   tab = cua.get_browser()                  # 绑定当前 Chrome 窗口（保留所有已登录态）
   tab.tabs()                               # 列出当前标签页 [{i, tab_id, title, url}]
   tab.switch("github")                     # 按 URL/标题关键词或下标切换标签页
   tab.goto("https://arxiv.org")            # 跳转网址
   print(tab.dom(query="搜索|提交|登录"))     # 读取精简 semantic_v2 DOM 大纲及 ref（如 p0001:12）
   tab.click("p0001:12")                    # 按 DOM ref 精准点击
   tab.type("p0001:15", "Qwen4", replace=True) # 精准填入网页输入框
   tab.select("p0001:20", "选项文字")        # 下拉框选择
   ```
3. **其他原生桌面应用（QQ、QQ空间、计算器、访达、飞书等）**：
   - 一律用 **`cua-py '<Python代码>'`**（Codex 风格高层 API，跨调用自动缓存数字索引，且每次 `state()` 自动追踪该 App 最新活动/弹窗窗口，绝不死盯旧窗口！）：
   ```python
   # 可用 API（全局变量 `cua` 已内置）
   app = cua.get_app("QQ")                  # 自动匹配中英文名、必要时自动启动，并锁定最新活动窗口
   app.windows()                            # 列出该 App 所有窗口 [{id, title, z}]
   app.state(filter_regex="空间|发表|编辑器") # 返回精简编号树，如 `22 Button 空间`（支持正则过滤，极省 Token！）
   app.state(title_hint="发表说说")          # 指定切到包含该标题的子窗口/弹窗
   app.click(22)                            # 按数字索引点击（Electron suspected_noop 自动切前台重试！）
   app.click((x, y))                        # 像素坐标点击兜底
   app.paste("你好", idx=80, replace=True)  # 剪贴板粘贴（中文100%稳，自动还原用户原剪贴板）
   app.set_value(80, "你好")                # 直接给可编辑控件赋值
   app.hotkey("cmd", "f")                   # 快捷键
   app.press_key("return")                  # 单键
   ```
   - **黄金范式（把动作 + 观察合并到同一次 `cua-py` 调用里！）**：
     ```bash
     cua-py 'qq = cua.get_app("QQ"); qq.click(22); print(qq.state("说说|发表|编辑器"))'
     ```

## 安全与效率红线
- **严禁抢用户鼠标与焦点（后台无感优先）**：`cua-py` 所有点击/输入/DOM 操作默认均为后台无感模式，**不要传 `foreground=True` 也不要调 `focus()`**，除非纯后台确实无法操作且用户在指令里允许切前台。
- **默认最多 3~5 次 bash 调用完成任务**；如果某步失败超过 2 次，立刻停下简洁汇报具体卡点。
- 对外发布/发消息（微信、飞书、QQ空间、邮件）：如果用户明确说“直接发送/发表”则点发送；如果未明确授权，则填好草稿停在发送前请用户确认。
- 完成后用**简洁中文（≤80 字）**汇报结果与当前界面状态。
"""

# Heuristic router: detects whether a user prompt wants GUI/computer execution vs. pure screen Q&A
ACTION_VERBS = (
    "发消息", "发微信", "发飞书", "发动态", "发说说", "发表", "发布", "发个", "发一条", "发一段", "发给", "告诉",
    "搜索", "打开", "关闭", "点击", "点一下", "刷新", "切换", "输入", "填入",
    "帮我找", "帮我发", "帮我点", "帮我开", "帮我写", "帮我查", "帮我搜",
    "算一下", "计算器", "播放", "暂停", "新建", "保存", "复制", "粘贴", "滚动", "下载",
    "open ", "click ", "search ", "send ", "type ", "refresh", "close ",
)
ACTION_REGEX = re.compile(r"(给.{1,12}发|发.{0,4}消息|在(微信|飞书|qq|浏览器|计算器|终端|访达).{0,12}(搜|找|发|点|开|关|算|输))", re.IGNORECASE)


def is_cua_action_request(prompt: str) -> bool:
    p = (prompt or "").strip()
    if not p:
        return False
    low = p.lower()
    if any(v in low for v in ACTION_VERBS):
        return True
    return bool(ACTION_REGEX.search(p))


def run_pi_cua_task(
    user_prompt: str,
    memory_context: str = "",
    front_app: str = "",
    front_window: str = "",
    on_progress: Callable[[str], None] | None = None,
    timeout_s: int = 240,
) -> dict:
    """Delegate a multi-step GUI task to `pi` harness with `cua-driver`."""
    t0 = time.perf_counter()
    if on_progress:
        on_progress("正在由 pi Harness 规划并调用 cua-driver...")

    task_parts = [
        f"当前前台应用：{front_app or '未知'}（窗口：{front_window or '无'}）",
    ]
    if memory_context:
        task_parts.append(memory_context)
    task_parts.append(f"用户指令：{user_prompt}")
    task_parts.append("请立即使用 bash 调用 `cua-driver` 完成上述任务，完成后简洁汇报结果。")
    full_prompt = "\n\n".join(task_parts)

    workspace_dir = Path.home() / "workspace"
    workspace_dir.mkdir(parents=True, exist_ok=True)
    session_title = f"灵动岛 CUA · {user_prompt.strip()[:18]}"

    cmd = [
        "pi",
        "-p",
        "--name",
        session_title,
        "--no-extensions",
        "--no-skills",
        "--no-context-files",
        "--tools",
        "bash",
        "--provider",
        "omlx",
        "--model",
        "Qwen4-35B-A3B-oQ3e-mtp",
        "--thinking",
        "low",
        "--system-prompt",
        CUA_SYSTEM_PROMPT,
        full_prompt,
    ]

    env = os.environ.copy()
    local_bin = str(Path.home() / ".local" / "bin")
    if local_bin not in env.get("PATH", ""):
        env["PATH"] = f"{local_bin}:/opt/homebrew/bin:{env.get('PATH', '')}"

    try:
        proc = subprocess.run(
            cmd,
            cwd=str(workspace_dir),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=env,
        )
        dt = round(time.perf_counter() - t0, 2)
        out = (proc.stdout or "").strip()
        err = (proc.stderr or "").strip()
        if proc.returncode == 0 and out:
            # Strip any accidental ANSI escape codes
            clean = re.sub(r"\x1b\[[0-9;]*m", "", out).strip()
            return {
                "ok": True,
                "summary": clean[-260:],
                "latency_s": dt,
            }
        return {
            "ok": False,
            "summary": (err or out or f"pi 退出码 {proc.returncode}")[-200:],
            "latency_s": dt,
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "summary": f"CUA 任务超时（>{timeout_s}s），已安全中止。",
            "latency_s": round(time.perf_counter() - t0, 2),
        }
    except Exception as e:
        return {
            "ok": False,
            "summary": f"调用 pi Harness 失败：{e}",
            "latency_s": round(time.perf_counter() - t0, 2),
        }
