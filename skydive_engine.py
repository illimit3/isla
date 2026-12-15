#!/usr/bin/env python3
"""Isla Skydive — Real-Time Live Video Stream Computer Use Engine.

Replicates OpenAI Skydive's core architectural shift:
  Legacy:  [Request Screenshot] -> [Send] -> [Model] -> [Action] -> [Wait] -> [New Screenshot]
  Skydive: [Live Video 4 FPS continuously streaming] + [Async Model Action Pipeline] + [Visual Overlay + Double-Esc Interrupt]

Supports two backends:
  1. Local Qwen4-35B-A3B via oMLX (zero API cost, persistent Prefix KV Cache, SSE streaming, temporal multi-frame input)
  2. Gemini Live API via bidirectional WebSocket (--live-api, true full-duplex continuous video stream + async tool calls)

Includes `--compare` mode to benchmark Legacy Screenshot Loop vs. Skydive Live Video Stream head-to-head.
"""

from __future__ import annotations

import argparse
import base64
import collections
import io
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image

REPO_DIR = Path(__file__).resolve().parent
CAPTURE_BIN = REPO_DIR / "SkydiveCapture"
OMLX_BASE = os.environ.get("OMLX_BASE_URL", "http://127.0.0.1:8000")
MODEL_ID = os.environ.get("OMLX_MODEL_ID", "Qwen4-35B-A3B-oQ3e-mtp")


@dataclass
class VideoFrame:
    seq: int
    ts_ms: int
    width: int
    height: int
    jpeg_bytes: bytes
    thumb: np.ndarray
    motion_diff: float = 0.0


class LiveVideoStream:
    """Manages native ScreenCaptureKit live video stream + fullscreen visual overlay + double-Esc interrupt."""

    def __init__(self, fps: int = 4, max_width: int = 1024, quality: float = 0.72, overlay: bool = True):
        self.fps = fps
        self.max_width = max_width
        self.quality = quality
        self.overlay = overlay
        self.socket_path = f"/tmp/isla_skydive_{os.getpid()}.sock"
        self.proc: subprocess.Popen | None = None
        self.sock: socket.socket | None = None
        self.frames: collections.deque[VideoFrame] = collections.deque(maxlen=24)
        self.lock = threading.Lock()
        self.new_frame_cond = threading.Condition(self.lock)
        self.running = False
        self.interrupted = threading.Event()
        self.display_w = 1512
        self.display_h = 982
        self._seq = 0
        self._last_thumb: np.ndarray | None = None
        self._fallback_mode = False
        self._reader_thread: threading.Thread | None = None
        self._event_thread: threading.Thread | None = None

    def start(self) -> dict:
        if not CAPTURE_BIN.exists():
            raise RuntimeError(f"SkydiveCapture binary not found at {CAPTURE_BIN}")

        cmd = [
            str(CAPTURE_BIN),
            "--socket", self.socket_path,
            "--fps", str(self.fps),
            "--max-width", str(self.max_width),
            "--quality", str(self.quality),
        ]
        if not self.overlay:
            cmd.append("--no-overlay")

        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )

        # Wait for ready event from ScreenCaptureKit
        ready_info = None
        deadline = time.time() + 6.0
        while time.time() < deadline:
            line = self.proc.stdout.readline() if self.proc.stdout else ""
            if not line:
                if self.proc.poll() is not None:
                    break
                time.sleep(0.05)
                continue
            try:
                ev = json.loads(line.strip())
            except Exception:
                continue
            if ev.get("event") == "ready":
                ready_info = ev
                self.display_w = int(ev.get("display_w", 1512))
                self.display_h = int(ev.get("display_h", 982))
                break
            elif ev.get("event") == "error":
                ready_info = ev
                break

        self.running = True
        self._event_thread = threading.Thread(target=self._read_events, daemon=True)
        self._event_thread.start()

        if ready_info and ready_info.get("event") == "ready":
            # Connect to Unix socket
            for _ in range(30):
                try:
                    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s.connect(self.socket_path)
                    self.sock = s
                    break
                except OSError:
                    time.sleep(0.05)
            if self.sock is not None:
                self._reader_thread = threading.Thread(target=self._read_socket_frames, daemon=True)
                self._reader_thread.start()
                # Wait briefly for first frame
                with self.new_frame_cond:
                    self.new_frame_cond.wait_for(lambda: len(self.frames) > 0, timeout=2.5)
                if len(self.frames) > 0:
                    return {"mode": "screencapturekit", "fps": self.fps, "display": (self.display_w, self.display_h)}

        # Graceful fallback if ScreenCaptureKit permission is unavailable in subshell
        self._fallback_mode = True
        self._reader_thread = threading.Thread(target=self._fallback_pump_frames, daemon=True)
        self._reader_thread.start()
        with self.new_frame_cond:
            self.new_frame_cond.wait_for(lambda: len(self.frames) > 0, timeout=4.0)
        return {
            "mode": "cua_stream_fallback",
            "reason": (ready_info or {}).get("message", "no_frames"),
            "fps": 2,
            "display": (self.display_w, self.display_h),
        }

    def _read_events(self):
        if not self.proc or not self.proc.stdout:
            return
        for line in self.proc.stdout:
            if not self.running:
                break
            try:
                ev = json.loads(line.strip())
                if ev.get("event") == "human_interrupt":
                    self.interrupted.set()
            except Exception:
                continue

    def _recv_exact(self, n: int) -> bytes | None:
        buf = bytearray()
        while len(buf) < n and self.running and self.sock:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return bytes(buf) if len(buf) == n else None

    def _push_frame(self, ts_ms: int, w: int, h: int, jpeg_bytes: bytes):
        img = Image.open(io.BytesIO(jpeg_bytes))
        thumb = np.asarray(img.resize((48, 30), Image.Resampling.BILINEAR).convert("L"), dtype=np.float32)
        diff = float(np.mean(np.abs(thumb - self._last_thumb))) if self._last_thumb is not None else 0.0
        self._last_thumb = thumb
        with self.new_frame_cond:
            self._seq += 1
            self.frames.append(VideoFrame(
                seq=self._seq,
                ts_ms=ts_ms,
                width=w,
                height=h,
                jpeg_bytes=jpeg_bytes,
                thumb=thumb,
                motion_diff=diff,
            ))
            self.new_frame_cond.notify_all()

    def _read_socket_frames(self):
        while self.running and self.sock:
            hdr = self._recv_exact(16)
            if not hdr:
                break
            payload_len, ts_ms, w, h = struct.unpack("!IQHH", hdr)
            if payload_len == 0 or payload_len > 10_000_000:
                break
            jpg = self._recv_exact(payload_len)
            if not jpg:
                break
            try:
                self._push_frame(ts_ms, w, h, jpg)
            except Exception:
                continue

    def _fallback_pump_frames(self):
        """Continuous background frame pump via cua-driver if ScreenCaptureKit lacks TCC permission."""
        while self.running:
            t0 = time.perf_counter()
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                tmp_path = tf.name
            try:
                subprocess.run(
                    ["cua-driver", "call", "get_desktop_state",
                     json.dumps({"max_image_dimension": self.max_width, "screenshot_out_file": tmp_path})],
                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
                )
                img = Image.open(tmp_path).convert("RGB")
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=int(self.quality * 100))
                self._push_frame(int(time.time() * 1000), img.width, img.height, buf.getvalue())
            except Exception:
                pass
            finally:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
            elapsed = time.perf_counter() - t0
            sleep_s = max(0.05, (1.0 / max(1, min(2, self.fps))) - elapsed)
            time.sleep(sleep_s)

    def send_overlay(self, payload: dict):
        if not self.overlay or not self.proc or not self.proc.stdin:
            return
        try:
            self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
        except Exception:
            pass

    def latest_frame(self) -> VideoFrame | None:
        with self.lock:
            return self.frames[-1] if self.frames else None

    def recent_temporal_strip(self, max_frames: int = 2) -> list[VideoFrame]:
        """Return [older_keyframe, latest_frame] for temporal motion awareness (0ms grab from ring buffer)."""
        with self.lock:
            if not self.frames:
                return []
            if len(self.frames) == 1 or max_frames <= 1:
                return [self.frames[-1]]
            latest = self.frames[-1]
            # Pick a frame ~0.5-1.0s earlier if available
            older = self.frames[max(0, len(self.frames) - min(len(self.frames), self.fps))]
            if older.seq == latest.seq:
                return [latest]
            return [older, latest]

    def wait_post_action_settle(self, min_seq: int, min_wait_s: float = 0.12, max_wait_s: float = 0.75) -> tuple[VideoFrame | None, float]:
        """Wait for a fresh live video frame AFTER action execution and detect UI animation settle."""
        t0 = time.perf_counter()
        time.sleep(min_wait_s)
        deadline = t0 + max_wait_s
        saw_motion = False
        with self.new_frame_cond:
            while time.perf_counter() < deadline:
                if self.interrupted.is_set():
                    break
                cur = self.frames[-1] if self.frames else None
                if cur and cur.seq > min_seq:
                    if cur.motion_diff >= 1.2:
                        saw_motion = True
                    elif saw_motion or (time.perf_counter() - t0) >= 0.25:
                        return cur, (time.perf_counter() - t0) * 1000.0
                rem = max(0.02, deadline - time.perf_counter())
                self.new_frame_cond.wait(timeout=min(0.12, rem))
            return (self.frames[-1] if self.frames else None), (time.perf_counter() - t0) * 1000.0

    def stop(self):
        self.running = False
        self.send_overlay({"type": "quit"})
        if self.sock:
            try:
                self.sock.close()
            except Exception:
                pass
        if self.proc:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=2)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        try:
            os.unlink(self.socket_path)
        except OSError:
            pass


# MARK: - Fast Action Executor (Native Pixel Click + Visual Overlay)

def cua_call(tool: str, args: dict) -> dict:
    out = subprocess.check_output(["cua-driver", "call", tool, json.dumps(args)], text=True, timeout=10)
    return json.loads(out)


def _frontmost_pid() -> int | None:
    try:
        out = subprocess.check_output(
            ["osascript", "-e", 'tell application "System Events" to unix id of first application process whose frontmost is true'],
            text=True,
            timeout=2,
        ).strip()
        return int(out)
    except Exception:
        return None


def execute_skydive_action(action: dict, stream: LiveVideoStream | None, display_w: int, display_h: int) -> tuple[str, float]:
    """Execute one GUI action with instant visual overlay annotation."""
    t0 = time.perf_counter()
    atype = (action.get("action") or "").lower()
    label = action.get("label") or atype

    try:
        if atype == "click":
            nx = float(action.get("x", 500))
            ny = float(action.get("y", 500))
            px = int(round(nx / 1000.0 * display_w))
            py = int(round(ny / 1000.0 * display_h))
            if stream:
                stream.send_overlay({"type": "click", "x": px, "y": py, "label": label, "color": "blue"})
            cua_call("click", {"scope": "desktop", "x": px, "y": py, "post_action_wait": "none"})
            return f"click({px},{py}) [{label}]", (time.perf_counter() - t0) * 1000.0

        if atype == "double_click":
            nx = float(action.get("x", 500))
            ny = float(action.get("y", 500))
            px = int(round(nx / 1000.0 * display_w))
            py = int(round(ny / 1000.0 * display_h))
            if stream:
                stream.send_overlay({"type": "click", "x": px, "y": py, "label": f"2× {label}", "color": "mint"})
            cua_call("click", {"scope": "desktop", "x": px, "y": py, "count": 2, "post_action_wait": "none"})
            return f"double_click({px},{py})", (time.perf_counter() - t0) * 1000.0

        if atype == "type_text":
            text = str(action.get("text") or "")
            if stream:
                stream.send_overlay({"type": "status", "label": f"⌨️ {text[:24]}", "color": "mint"})
            if all(ord(c) < 128 for c in text) and len(text) <= 32:
                cua_call("type_text", {"scope": "desktop", "text": text, "post_action_wait": "none"})
            else:
                subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True, timeout=3)
                cua_call("press_key", {"scope": "desktop", "key": "v", "modifiers": ["cmd"], "post_action_wait": "none"})
            return f"type_text({text!r})", (time.perf_counter() - t0) * 1000.0

        if atype == "hotkey":
            keys = [str(k).lower() for k in (action.get("keys") or []) if k]
            if stream:
                stream.send_overlay({"type": "status", "label": f"⌘ {'+'.join(keys)}", "color": "orange"})
            if len(keys) == 1:
                cua_call("press_key", {"scope": "desktop", "key": keys[0], "post_action_wait": "none"})
            elif len(keys) > 1:
                mods = keys[:-1]
                main_key = keys[-1]
                cua_call("press_key", {"scope": "desktop", "key": main_key, "modifiers": mods, "post_action_wait": "none"})
            return f"hotkey({keys})", (time.perf_counter() - t0) * 1000.0

        if atype == "open_app":
            app = str(action.get("app") or "")
            if stream:
                stream.send_overlay({"type": "status", "label": f"🚀 打开 {app}", "color": "mint"})
            subprocess.run(["open", "-a", app], check=False, timeout=5)
            return f"open_app({app})", (time.perf_counter() - t0) * 1000.0

        if atype == "scroll":
            dy = int(action.get("dy", -300))
            cua_call("scroll", {"delta_y": dy})
            return f"scroll({dy})", (time.perf_counter() - t0) * 1000.0

        if atype == "done":
            return f"done: {action.get('summary', '')}", (time.perf_counter() - t0) * 1000.0
    except Exception as e:
        return f"err({atype}): {str(e)[:60]}", (time.perf_counter() - t0) * 1000.0

    return f"noop({atype})", (time.perf_counter() - t0) * 1000.0


# MARK: - Backend 1: Local Qwen4-35B-A3B Live Video Stream Pipeline (Prefix KV Cache + SSE)

SKYDIVE_SYSTEM_PROMPT = """你是 Skydive 实时视频流桌面操作代理（本地 Qwen4-35B-A3B）。
你正在持续观看用户 macOS 桌面的实时视频帧流。坐标使用 0~1000 归一化坐标（左上角 0,0，右下角 1000,1000）。

规则（极速低延迟）：
1. 尽量把确定性的连续动作打包进一次 `actions` 数组里（例如按计算器多个键、或点击后输入文字再回车），减少轮次！
2. 看到任务目标已经完成时，输出 `{"actions": [{"action": "done", "summary": "简短结果"}]}`。
3. 严禁输出多余解释，严格只输出一个 JSON 对象：
{
  "thought": "不超过15字极简判断",
  "actions": [
    {"action": "open_app", "app": "Calculator"},
    {"action": "click", "x": 500, "y": 500, "label": "按钮名"},
    {"action": "type_text", "text": "123+456"},
    {"action": "hotkey", "keys": ["return"]},
    {"action": "done", "summary": "完成结果"}
  ]
}
"""


def call_qwen4_sse(messages: list[dict], base_url: str = OMLX_BASE, model_id: str = MODEL_ID) -> tuple[dict, float, float]:
    """Stream tokens from local oMLX with reasoning_effort=none and Prefix KV Cache reuse."""
    payload = {
        "model": model_id,
        "messages": messages,
        "max_tokens": 320,
        "temperature": 0.1,
        "reasoning_effort": "none",
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    endpoint = base_url.rstrip("/")
    if not endpoint.endswith("/v1"):
        endpoint += "/v1"
    req = urllib.request.Request(
        f"{endpoint}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": "Bearer omlx"},
    )
    t0 = time.perf_counter()
    chunks = []
    tps = 0.0
    with urllib.request.urlopen(req, timeout=60) as resp:
        for raw in resp:
            line = raw.decode("utf-8", errors="ignore").strip()
            if not line.startswith("data: "):
                continue
            body = line[6:]
            if body == "[DONE]":
                break
            try:
                obj = json.loads(body)
                if obj.get("usage") and obj["usage"].get("generation_tokens_per_second"):
                    tps = float(obj["usage"]["generation_tokens_per_second"])
                delta = (obj.get("choices") or [{}])[0].get("delta", {})
                if delta.get("content"):
                    chunks.append(delta["content"])
            except Exception:
                continue
    dt_ms = (time.perf_counter() - t0) * 1000.0
    text = "".join(chunks).strip()
    m = re.search(r"\{[\s\S]*\}", text)
    if not m:
        return {"thought": "parse_err", "actions": [{"action": "done", "summary": text[:80]}]}, dt_ms, tps
    try:
        return json.loads(m.group(0)), dt_ms, tps
    except Exception:
        return {"thought": "json_err", "actions": [{"action": "done", "summary": text[:80]}]}, dt_ms, tps


@dataclass
class RunMetrics:
    mode: str
    steps: int = 0
    total_ms: float = 0.0
    capture_ms: float = 0.0
    model_ms: float = 0.0
    action_ms: float = 0.0
    settle_ms: float = 0.0
    done_summary: str = ""
    step_logs: list[dict] = field(default_factory=list)


def run_skydive_local(
    goal: str,
    max_steps: int = 8,
    fps: int = 4,
    overlay: bool = True,
    temporal_frames: int = 2,
) -> RunMetrics:
    """Skydive architecture: continuous ScreenCaptureKit video ring buffer + Prefix-cached SSE + overlapped settle."""
    metrics = RunMetrics(mode="Skydive Live Video Stream")
    stream = LiveVideoStream(fps=fps, max_width=1024, quality=0.72, overlay=overlay)
    info = stream.start()
    print(f"[Skydive] Stream started: {info}", flush=True)
    stream.send_overlay({"type": "status", "label": f"Skydive LIVE ({info['mode']}) · {fps}fps | 双击Esc中断", "color": "blue"})

    messages: list[dict] = [{"role": "system", "content": SKYDIVE_SYSTEM_PROMPT}]
    t_all = time.perf_counter()

    try:
        for step in range(1, max_steps + 1):
            if stream.interrupted.is_set():
                metrics.done_summary = "用户双击 Esc 立即中断控制权"
                stream.send_overlay({"type": "status", "label": "✋ 已让出控制权", "color": "red"})
                break

            # 0ms grab from continuous live video ring buffer!
            t_cap = time.perf_counter()
            frames = stream.recent_temporal_strip(max_frames=temporal_frames if step > 1 else 1)
            cap_ms = (time.perf_counter() - t_cap) * 1000.0
            if not frames:
                time.sleep(0.1)
                continue

            latest = frames[-1]
            content_parts: list[dict] = []
            if step == 1:
                content_parts.append({"type": "text", "text": f"任务目标：{goal}\n实时视频流当前帧（seq={latest.seq}）："})
            else:
                dt_prev = (frames[-1].ts_ms - frames[0].ts_ms) / 1000.0 if len(frames) > 1 else 0.0
                content_parts.append({
                    "type": "text",
                    "text": f"第 {step} 步实时视频流（提供 {len(frames)} 帧，跨度 {dt_prev:.2f}s，motion={latest.motion_diff:.1f}）。继续完成目标：{goal}",
                })

            for fr in frames:
                b64 = base64.b64encode(fr.jpeg_bytes).decode("ascii")
                content_parts.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})

            # Keep conversation bounded while preserving Prefix Cache (keep system + last 3 turns)
            if len(messages) > 7:
                messages = [messages[0]] + messages[-4:]
            messages.append({"role": "user", "content": content_parts})

            stream.send_overlay({"type": "status", "label": f"⚡ Step {step} 流式推理中...", "color": "blue"})
            res, model_ms, tps = call_qwen4_sse(messages)
            messages.append({"role": "assistant", "content": json.dumps(res, ensure_ascii=False)})

            actions = res.get("actions") or []
            thought = res.get("thought") or ""
            act_ms_total = 0.0
            done = False
            act_descs = []

            for act in actions:
                if stream.interrupted.is_set():
                    done = True
                    metrics.done_summary = "用户中断"
                    break
                desc, ams = execute_skydive_action(act, stream, stream.display_w, stream.display_h)
                act_ms_total += ams
                act_descs.append(desc)
                if (act.get("action") or "").lower() == "done":
                    done = True
                    metrics.done_summary = act.get("summary") or "完成"
                    break
                if len(actions) > 1:
                    time.sleep(0.08)

            settle_ms = 0.0
            if not done:
                _, settle_ms = stream.wait_post_action_settle(min_seq=latest.seq, min_wait_s=0.10, max_wait_s=0.65)

            metrics.steps += 1
            metrics.capture_ms += cap_ms
            metrics.model_ms += model_ms
            metrics.action_ms += act_ms_total
            metrics.settle_ms += settle_ms
            metrics.step_logs.append({
                "step": step, "capture_ms": round(cap_ms, 1), "model_ms": round(model_ms, 1),
                "tps": round(tps, 1), "action_ms": round(act_ms_total, 1), "settle_ms": round(settle_ms, 1),
                "thought": thought, "actions": act_descs,
            })
            print(
                f"  [Skydive Step {step}] cap={cap_ms:.1f}ms | model={model_ms:.0f}ms ({tps:.1f}t/s) "
                f"| act={act_ms_total:.0f}ms | settle={settle_ms:.0f}ms | {thought} -> {act_descs}",
                flush=True,
            )
            if done:
                stream.send_overlay({"type": "status", "label": f"✓ {metrics.done_summary[:28]}", "color": "mint"})
                time.sleep(1.0)
                break
    finally:
        metrics.total_ms = (time.perf_counter() - t_all) * 1000.0
        stream.stop()
    return metrics


def run_legacy_screenshot_loop(goal: str, max_steps: int = 8) -> RunMetrics:
    """Traditional serial loop: Request screenshot -> disk PNG -> encode -> stateless call -> Act -> blind 1s wait."""
    metrics = RunMetrics(mode="Legacy Screenshot Loop")
    t_all = time.perf_counter()
    history_text = ""

    # Get display dimensions once
    display_w, display_h = 1512, 982
    try:
        sz = cua_call("get_screen_size", {})
        display_w = int(sz.get("width", 1512))
        display_h = int(sz.get("height", 982))
    except Exception:
        pass

    for step in range(1, max_steps + 1):
        # Serial screenshot request per step
        t_cap = time.perf_counter()
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            tmp_path = tf.name
        try:
            subprocess.run(
                ["cua-driver", "call", "get_desktop_state",
                 json.dumps({"max_image_dimension": 1024, "screenshot_out_file": tmp_path})],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
            )
            img = Image.open(tmp_path).convert("RGB")
            buf = io.BytesIO()
            img.save(buf, format="JPEG", quality=80)
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        cap_ms = (time.perf_counter() - t_cap) * 1000.0

        # Stateless single-screenshot call (traditional CUA without persistent video stream)
        msgs = [
            {"role": "system", "content": SKYDIVE_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"任务目标：{goal}\n已完成历史：{history_text or '无'}\n这是最新截屏："},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                ],
            },
        ]
        res, model_ms, tps = call_qwen4_sse(msgs)
        actions = res.get("actions") or []
        thought = res.get("thought") or ""
        act_ms_total = 0.0
        done = False
        act_descs = []
        for act in actions:
            desc, ams = execute_skydive_action(act, None, display_w, display_h)
            act_ms_total += ams
            act_descs.append(desc)
            if (act.get("action") or "").lower() == "done":
                done = True
                metrics.done_summary = act.get("summary") or "完成"
                break
        history_text += f" Step{step}:{act_descs};"

        settle_ms = 0.0
        if not done:
            t_s = time.perf_counter()
            time.sleep(1.0)  # Traditional fixed post-action sleep before next screenshot
            settle_ms = (time.perf_counter() - t_s) * 1000.0

        metrics.steps += 1
        metrics.capture_ms += cap_ms
        metrics.model_ms += model_ms
        metrics.action_ms += act_ms_total
        metrics.settle_ms += settle_ms
        print(
            f"  [Legacy  Step {step}] cap={cap_ms:.1f}ms | model={model_ms:.0f}ms ({tps:.1f}t/s) "
            f"| act={act_ms_total:.0f}ms | wait={settle_ms:.0f}ms | {thought} -> {act_descs}",
            flush=True,
        )
        if done:
            break

    metrics.total_ms = (time.perf_counter() - t_all) * 1000.0
    return metrics


# MARK: - Backend 2: True Full-Duplex Gemini Live API (Continuous Video WebSocket + Async Tool Calls)

async def run_gemini_live_skydive(goal: str, fps: int = 2, max_seconds: int = 45):
    """True 1:1 Skydive Full-Duplex WebSocket using Gemini Multimodal Live API."""
    try:
        import asyncio
        import websockets
    except ImportError:
        print("需要安装 websockets: pip install websockets", file=sys.stderr)
        return

    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        print("请先设置环境变量 GEMINI_API_KEY 后再使用 --live-api 模式。", file=sys.stderr)
        return

    model = os.environ.get("GEMINI_LIVE_MODEL", "models/gemini-2.0-flash-exp")
    ws_url = f"wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1alpha.GenerativeService.BidiGenerateContent?key={api_key}"

    stream = LiveVideoStream(fps=fps, max_width=1024, quality=0.7, overlay=True)
    info = stream.start()
    print(f"[Skydive Gemini Live] Connected local video: {info}", flush=True)
    stream.send_overlay({"type": "status", "label": "Skydive Full-Duplex LIVE · Gemini", "color": "mint"})

    tools_decl = [{
        "functionDeclarations": [
            {
                "name": "desktop_action",
                "description": "Execute a desktop action using 0-1000 normalized screen coordinates.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "action": {"type": "STRING", "description": "click|double_click|type_text|hotkey|open_app|scroll|done"},
                        "x": {"type": "NUMBER"},
                        "y": {"type": "NUMBER"},
                        "text": {"type": "STRING"},
                        "app": {"type": "STRING"},
                        "keys": {"type": "ARRAY", "items": {"type": "STRING"}},
                        "label": {"type": "STRING"},
                        "summary": {"type": "STRING"},
                    },
                    "required": ["action"],
                },
            }
        ]
    }]

    stop_ev = asyncio.Event()
    try:
        async with websockets.connect(ws_url, max_size=16 * 1024 * 1024) as ws:
            setup_msg = {
                "setup": {
                    "model": model,
                    "generationConfig": {"responseModalities": ["TEXT"]},
                    "systemInstruction": {"parts": [{"text": f"You are watching a continuous live macOS desktop video stream. Accomplish the user's goal by calling desktop_action immediately as you see the screen update. Goal: {goal}"}]},
                    "tools": tools_decl,
                }
            }
            await ws.send(json.dumps(setup_msg))
            _ = await ws.recv()  # setupComplete

            async def video_pump():
                last_seq = 0
                t_start = time.time()
                while not stop_ev.is_set() and not stream.interrupted.is_set() and (time.time() - t_start) < max_seconds:
                    fr = stream.latest_frame()
                    if fr and fr.seq > last_seq:
                        last_seq = fr.seq
                        await ws.send(json.dumps({
                            "realtimeInput": {
                                "mediaChunks": [{
                                    "mimeType": "image/jpeg",
                                    "data": base64.b64encode(fr.jpeg_bytes).decode("ascii"),
                                }]
                            }
                        }))
                    await asyncio.sleep(1.0 / max(1, fps))
                stop_ev.set()

            async def action_receiver():
                async for raw in ws:
                    if stop_ev.is_set() or stream.interrupted.is_set():
                        break
                    msg = json.loads(raw)
                    tc = msg.get("toolCall")
                    if tc and tc.get("functionCalls"):
                        responses = []
                        for fc in tc["functionCalls"]:
                            args = fc.get("args") or {}
                            desc, ams = execute_skydive_action(args, stream, stream.display_w, stream.display_h)
                            print(f"  [Live Action] {desc} ({ams:.0f}ms)", flush=True)
                            responses.append({
                                "id": fc.get("id"),
                                "name": fc.get("name"),
                                "response": {"result": desc},
                            })
                            if (args.get("action") or "").lower() == "done":
                                stop_ev.set()
                        await ws.send(json.dumps({"toolResponse": {"functionResponses": responses}}))

            await ws.send(json.dumps({
                "clientContent": {
                    "turns": [{"role": "user", "parts": [{"text": f"Start now: {goal}"}]}],
                    "turnComplete": True,
                }
            }))
            await asyncio.gather(video_pump(), action_receiver())
    finally:
        stream.stop()


def print_comparison(legacy: RunMetrics, skydive: RunMetrics):
    speedup = (legacy.total_ms / skydive.total_ms) if skydive.total_ms > 0 else 1.0
    print("\n" + "=" * 68)
    print("  🏁 Skydive Live Video Stream vs. Legacy Screenshot Loop (A/B 实测)")
    print("=" * 68)
    print(f"{'指标':<22} | {'Legacy 截图循环':>18} | {'Skydive 视频流':>18}")
    print("-" * 68)
    print(f"{'总耗时 (ms)':<22} | {legacy.total_ms:>18.0f} | {skydive.total_ms:>18.0f}")
    print(f"{'截屏/取帧耗时 (ms)':<22} | {legacy.capture_ms:>18.1f} | {skydive.capture_ms:>18.1f}")
    print(f"{'模型推理耗时 (ms)':<22} | {legacy.model_ms:>18.0f} | {skydive.model_ms:>18.0f}")
    print(f"{'动作执行耗时 (ms)':<22} | {legacy.action_ms:>18.0f} | {skydive.action_ms:>18.0f}")
    print(f"{'动画等待耗时 (ms)':<22} | {legacy.settle_ms:>18.0f} | {skydive.settle_ms:>18.0f}")
    print(f"{'步数':<22} | {legacy.steps:>18d} | {skydive.steps:>18d}")
    print("-" * 68)
    print(f"  🚀 综合提速比：{speedup:.2f}x  |  取帧开销降低：{(legacy.capture_ms / max(0.1, skydive.capture_ms)):.0f}x")
    print("=" * 68)


def main():
    p = argparse.ArgumentParser(description="Isla Skydive — Live Video Stream Computer Use")
    p.add_argument("goal", nargs="?", default="打开计算器并计算 123 + 456", help="Task goal")
    p.add_argument("--fps", type=int, default=4, help="ScreenCaptureKit live stream FPS (default: 4)")
    p.add_argument("--max-steps", type=int, default=8, help="Max action cycles")
    p.add_argument("--no-overlay", action="store_true", help="Disable desktop visual overlay")
    p.add_argument("--compare", action="store_true", help="Run A/B benchmark: Legacy Screenshot Loop vs Skydive Stream")
    p.add_argument("--live-api", action="store_true", help="Use Gemini Live API full-duplex WebSocket (needs GEMINI_API_KEY)")
    args = p.parse_args()

    if args.live_api:
        import asyncio
        asyncio.run(run_gemini_live_skydive(args.goal, fps=min(2, args.fps)))
        return

    if args.compare:
        print(f"\n▶ [1/2] Running Legacy Screenshot Loop: {args.goal}", flush=True)
        m_leg = run_legacy_screenshot_loop(args.goal, max_steps=args.max_steps)
        time.sleep(1.0)
        print(f"\n▶ [2/2] Running Skydive Live Video Stream: {args.goal}", flush=True)
        m_sky = run_skydive_local(args.goal, max_steps=args.max_steps, fps=args.fps, overlay=not args.no_overlay)
        print_comparison(m_leg, m_sky)
    else:
        m = run_skydive_local(args.goal, max_steps=args.max_steps, fps=args.fps, overlay=not args.no_overlay)
        print(f"\n[Done] {m.done_summary} | total={m.total_ms:.0f}ms (cap={m.capture_ms:.1f}ms, model={m.model_ms:.0f}ms, settle={m.settle_ms:.0f}ms)")


if __name__ == "__main__":
    main()
