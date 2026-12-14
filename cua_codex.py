#!/usr/bin/env python3
"""Codex `cua_repl`-inspired high-level CUA API over macOS `cua-driver`.

Key ergonomic & speed wins borrowed from Codex CUA:
- App-level binding (`cua.get_app("QQ")`) that auto-tracks newly opened/active windows
- Compact numbered AX tree (`22 按钮 空间`) + in-process regex filtering (`app.state("发表|编辑器")`)
- Simple integer index actions (`app.click(22)`, `app.set_value(80, "hi")`) instead of raw JSON tokens
- Transparent `suspected_noop` -> foreground auto-escalation for Electron/NTQQ apps
- Persistent index->token cache across calls in `/tmp/cua_py_state.json`
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any

STATE_CACHE_FILE = Path("/tmp/cua_py_state.json")

APP_ALIASES = {
    "wechat": ["微信", "wechat"],
    "微信": ["微信", "wechat"],
    "qq": ["qq"],
    "lark": ["飞书", "lark", "feishu"],
    "feishu": ["飞书", "lark", "feishu"],
    "飞书": ["飞书", "lark", "feishu"],
    "finder": ["访达", "finder"],
    "访达": ["访达", "finder"],
    "calculator": ["计算器", "calculator"],
    "计算器": ["计算器", "calculator"],
    "chrome": ["google chrome", "chrome"],
    "notes": ["备忘录", "notes"],
    "备忘录": ["备忘录", "notes"],
}

BUNDLE_IDS = {
    "wechat": "com.tencent.xinWeChat",
    "微信": "com.tencent.xinWeChat",
    "qq": "com.tencent.qq",
    "calculator": "com.apple.calculator",
    "计算器": "com.apple.calculator",
    "chrome": "com.google.Chrome",
    "lark": "com.electron.lark",
    "飞书": "com.electron.lark",
}


SESSION_TOOLS = {
    "get_window_state",
    "click",
    "set_value",
    "hotkey",
    "press_key",
    "bring_to_front",
    "type_text",
    "scroll",
    "drag",
    "run_steps",
}


def _driver(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    payload = dict(args)
    if tool in SESSION_TOOLS and "session" not in payload:
        payload["session"] = "cua_py"
    out = subprocess.check_output(["cua-driver", "call", tool, json.dumps(payload)], text=True, timeout=15)
    return json.loads(out)


def _load_cache() -> dict[str, Any]:
    if STATE_CACHE_FILE.exists():
        try:
            return json.loads(STATE_CACHE_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def _save_cache(cache: dict[str, Any]) -> None:
    STATE_CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")


class AppTarget:
    def __init__(self, name: str, pid: int, window_id: int, window_title: str = ""):
        self.name = name
        self.pid = pid
        self.window_id = window_id
        self.window_title = window_title
        self._cache_key = f"{pid}"
        cache = _load_cache().get(self._cache_key, {})
        self._tokens: dict[int, str] = {int(k): v for k, v in cache.get("tokens", {}).items()}
        if cache.get("window_id"):
            self.window_id = int(cache["window_id"])

    def _persist(self) -> None:
        cache = _load_cache()
        cache[self._cache_key] = {
            "window_id": self.window_id,
            "window_title": self.window_title,
            "tokens": {str(k): v for k, v in self._tokens.items()},
        }
        _save_cache(cache)

    def refresh_active_window(self, title_hint: str | None = None) -> int:
        """Auto-track the frontmost / newest active window of this app (like Codex getApp)."""
        wins = _driver("list_windows", {"pid": self.pid}).get("windows") or []
        if not wins:
            return self.window_id
        if title_hint:
            for w in wins:
                if title_hint.lower() in (w.get("title") or "").lower():
                    self.window_id = w["window_id"]
                    self.window_title = w.get("title") or ""
                    return self.window_id
        # Prefer on-screen normal layer=0 window with smallest z_index (frontmost)
        normal = [w for w in wins if w.get("layer", 0) == 0 and w.get("is_on_screen", True)]
        pool = normal or wins
        pool.sort(key=lambda w: (w.get("z_index") if w.get("z_index") is not None else 999, -w.get("window_id", 0)))
        top = pool[0]
        self.window_id = top["window_id"]
        self.window_title = top.get("title") or ""
        return self.window_id

    def windows(self) -> list[dict[str, Any]]:
        wins = _driver("list_windows", {"pid": self.pid}).get("windows") or []
        return [{"id": w["window_id"], "title": w.get("title", ""), "z": w.get("z_index", 0)} for w in wins]

    def focus(self, title_hint: str | None = None) -> None:
        self.refresh_active_window(title_hint=title_hint)
        _driver("bring_to_front", {"pid": self.pid, "window_id": self.window_id})
        time.sleep(0.15)

    def state(
        self,
        filter_regex: str | None = None,
        query: str | None = None,
        max_elements: int = 250,
        title_hint: str | None = None,
        window_id: int | None = None,
        emit: bool = True,
    ) -> str:
        """Fetch compact Codex-style numbered AX tree for the app's active window."""
        if window_id is not None:
            self.window_id = int(window_id)
        else:
            self.refresh_active_window(title_hint=title_hint)
        args: dict[str, Any] = {
            "pid": self.pid,
            "window_id": self.window_id,
            "include_screenshot": False,
            "tree_format": "elements",
            "max_elements": max_elements,
        }
        if query:
            args["query"] = query
        st = _driver("get_window_state", args)
        els = st.get("elements") or []
        self._tokens = {}
        lines = [f'Window: "{self.window_title}", id={self.window_id}, App: {self.name} (elements={len(els)})']

        rx = re.compile(filter_regex, re.IGNORECASE) if filter_regex else None
        for el in els:
            idx = el.get("element_index")
            tok = el.get("element_token")
            if idx is None or not tok:
                continue
            self._tokens[int(idx)] = tok
            role = (el.get("role") or "").replace("AX", "")
            lbl = (el.get("label") or el.get("title") or "").strip()
            val = str(el.get("value") or "").strip()
            if len(val) > 60:
                val = val[:60] + "…"
            # Skip purely empty anonymous containers to keep tree super tight
            if not lbl and not val and role in ("Group", "Generic", "Unknown", "ScrollArea"):
                continue
            parts = [f"{idx} {role}"]
            if lbl:
                parts.append(lbl)
            if val and val != lbl:
                parts.append(f"Value={val!r}")
            line = " ".join(parts)
            if rx is None or rx.search(line):
                lines.append(line)

        self._persist()
        out = "\n".join(lines[:120])
        if emit:
            print(out)
        return out

    def _tok(self, idx: int) -> str:
        if idx not in self._tokens:
            raise ValueError(f"Element index {idx} not in current snapshot; call app.state() first.")
        return self._tokens[idx]

    def click(self, target: int | tuple[int, int], foreground: bool = False) -> dict[str, Any]:
        if isinstance(target, (tuple, list)) and len(target) == 2:
            snap = _driver(
                "get_window_state",
                {
                    "pid": self.pid,
                    "window_id": self.window_id,
                    "include_accessibility_tree": False,
                    "screenshot_out_file": "/tmp/cua_py_click.png",
                },
            )
            res = _driver(
                "click",
                {
                    "pid": self.pid,
                    "window_id": self.window_id,
                    "x": int(target[0]),
                    "y": int(target[1]),
                    "capture_id": snap.get("capture_id"),
                    "delivery_mode": "foreground" if foreground else "background",
                },
            )
            time.sleep(0.35)
            return res

        tok = self._tok(int(target))
        args: dict[str, Any] = {
            "pid": self.pid,
            "window_id": self.window_id,
            "element_token": tok,
            "delivery_mode": "foreground" if foreground else "background",
        }
        res = _driver("click", args)
        time.sleep(0.3)
        return res

    def set_value(self, idx: int, text: str) -> dict[str, Any]:
        tok = self._tok(int(idx))
        res = _driver("set_value", {"pid": self.pid, "window_id": self.window_id, "element_token": tok, "value": text})
        time.sleep(0.2)
        return res

    def paste(self, text: str, idx: int | None = None, replace: bool = False, foreground: bool = False) -> None:
        """Background-first text input: tries AX set_value first (no focus steal), falls back to clipboard paste."""
        if idx is not None and not foreground:
            try:
                res = self.set_value(idx, text)
                if not res.get("refusal") and res.get("effect") != "suspected_noop":
                    return
            except Exception:
                pass
        prev_clip = subprocess.run(["pbpaste"], capture_output=True).stdout
        try:
            mode = "foreground" if foreground else "background"
            if idx is not None:
                self.click(idx, foreground=foreground)
            elif foreground:
                self.focus()
            subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True)
            if replace:
                _driver("hotkey", {"pid": self.pid, "window_id": self.window_id, "keys": ["cmd", "a"], "delivery_mode": mode})
                time.sleep(0.1)
            _driver("hotkey", {"pid": self.pid, "window_id": self.window_id, "keys": ["cmd", "v"], "delivery_mode": mode})
            time.sleep(0.25)
        finally:
            subprocess.run(["pbcopy"], input=prev_clip)

    def hotkey(self, *keys: str, foreground: bool = False) -> dict[str, Any]:
        mode = "foreground" if foreground else "background"
        res = _driver("hotkey", {"pid": self.pid, "window_id": self.window_id, "keys": list(keys), "delivery_mode": mode})
        time.sleep(0.25)
        return res

    def press_key(self, key: str, foreground: bool = False) -> dict[str, Any]:
        mode = "foreground" if foreground else "background"
        res = _driver("press_key", {"pid": self.pid, "window_id": self.window_id, "key": key, "delivery_mode": mode})
        time.sleep(0.25)
        return res


class BrowserTarget:
    """Codex-style Browser Tab / DOM API backed by `cua-driver` CDP (`semantic_v2`)."""

    def __init__(self, pid: int, window_id: int, session: str = "cua_browser"):
        self.pid = pid
        self.window_id = window_id
        self.session = session
        self.target_id: str | None = None
        self.tab_id: str | None = None
        self._tabs: list[dict[str, Any]] = []
        self._bind()

    def _bind(self) -> None:
        res = _driver(
            "get_browser_state",
            {"pid": self.pid, "window_id": self.window_id, "session": self.session},
        )
        refusal = res.get("refusal") or {}
        if refusal.get("code") in ("browser_consent_required", "browser_requires_setup"):
            # Perform explicit one-time existing-profile CDP attach
            prep = _driver(
                "browser_prepare",
                {
                    "pid": self.pid,
                    "window_id": self.window_id,
                    "session": self.session,
                    "strategy": {"kind": "existing_profile"},
                    "delivery_mode": "foreground",
                },
            )
            if prep.get("refusal"):
                raise RuntimeError(f"browser_prepare refused: {prep['refusal']}")
            res = _driver(
                "get_browser_state",
                {"pid": self.pid, "window_id": self.window_id, "session": self.session},
            )
        if res.get("refusal"):
            raise RuntimeError(f"get_browser_state bind failed: {res['refusal']}")
        self.target_id = res.get("target_id")
        self._tabs = res.get("tabs") or []
        # Pick active tab if marked, else first tab
        active = [t for t in self._tabs if t.get("active")]
        chosen = active[0] if active else (self._tabs[0] if self._tabs else {})
        self.tab_id = chosen.get("tab_id")

    def tabs(self) -> list[dict[str, Any]]:
        return [
            {
                "i": i,
                "tab_id": t.get("tab_id"),
                "title": (t.get("title") or "")[:60],
                "url": (t.get("url") or "")[:90],
                "active": bool(t.get("active")),
            }
            for i, t in enumerate(self._tabs)
        ]

    def switch(self, target: int | str) -> str:
        if isinstance(target, int):
            self.tab_id = self._tabs[target]["tab_id"]
            return self._tabs[target].get("title") or ""
        low = str(target).lower()
        for t in self._tabs:
            if low in (t.get("url") or "").lower() or low in (t.get("title") or "").lower() or target == t.get("tab_id"):
                self.tab_id = t["tab_id"]
                return t.get("title") or ""
        raise ValueError(f"Tab not found matching: {target}")

    def goto(self, url: str) -> dict[str, Any]:
        res = _driver(
            "browser_navigate",
            {"session": self.session, "target_id": self.target_id, "tab_id": self.tab_id, "url": url},
        )
        time.sleep(0.6)
        return res

    def dom(self, query: str | None = None, max_lines: int = 100) -> str:
        """Read semantic_v2 DOM outline + action refs (`p<snap>:<idx>`)."""
        args: dict[str, Any] = {
            "session": self.session,
            "target_id": self.target_id,
            "tab_id": self.tab_id,
            "snapshot_format": "semantic_v2",
            "include_screenshot": False,
        }
        if query:
            args["query"] = query
        st = _driver("get_browser_state", args)
        if st.get("refusal"):
            return f"DOM refusal: {st['refusal']}"
        title = st.get("title") or ""
        url = st.get("url") or ""
        lines = [f'Tab: "{title}" | {url}']
        # Render semantic_v2 outline / action_refs / content_refs compactly
        outline = st.get("outline") or st.get("semantic_outline") or ""
        if isinstance(outline, str) and outline.strip():
            lines.extend(outline.strip().splitlines()[:max_lines])
        for key in ("action_refs", "refs", "elements", "content_refs"):
            items = st.get(key)
            if isinstance(items, list) and items:
                for it in items[:max_lines]:
                    ref = it.get("ref") or it.get("id") or ""
                    role = it.get("role") or it.get("tag") or ""
                    name = (it.get("name") or it.get("label") or it.get("text") or "").strip()[:80]
                    val = str(it.get("value") or "").strip()[:40]
                    extra = f" Value={val!r}" if val and val != name else ""
                    lines.append(f"{ref} {role} {name}{extra}".strip())
                break
        return "\n".join(lines[:max_lines])

    def click(self, ref: str, foreground: bool = False) -> dict[str, Any]:
        """Background-first DOM click (no cursor hijack, no window fronting)."""
        if foreground:
            args: dict[str, Any] = {
                "session": self.session,
                "target_id": self.target_id,
                "tab_id": self.tab_id,
                "ref": ref,
                "delivery_mode": "foreground",
            }
            res = _driver("browser_click", args)
        else:
            args = {
                "session": self.session,
                "target_id": self.target_id,
                "tab_id": self.tab_id,
                "ref": ref,
                "input_route": "dom_event",
                "delivery_mode": "background",
            }
            res = _driver("browser_click", args)
        time.sleep(0.3)
        return res

    def type(self, ref: str, text: str, replace: bool = True) -> dict[str, Any]:
        res = _driver(
            "browser_type",
            {
                "session": self.session,
                "target_id": self.target_id,
                "tab_id": self.tab_id,
                "ref": ref,
                "text": text,
                "replace": replace,
            },
        )
        time.sleep(0.25)
        return res

    def select(self, ref: str, label: str) -> dict[str, Any]:
        res = _driver(
            "browser_select",
            {
                "session": self.session,
                "target_id": self.target_id,
                "tab_id": self.tab_id,
                "ref": ref,
                "label": label,
            },
        )
        time.sleep(0.25)
        return res


class CuaAPI:
    def list_apps(self) -> list[dict[str, Any]]:
        wins = _driver("list_windows", {}).get("windows") or []
        seen: dict[int, dict[str, Any]] = {}
        for w in wins:
            pid = w["pid"]
            if pid not in seen:
                seen[pid] = {"app": w.get("app_name"), "pid": pid, "windows": []}
            seen[pid]["windows"].append({"id": w["window_id"], "title": w.get("title", "")})
        return list(seen.values())

    def get_app(self, name: str, title_hint: str | None = None) -> AppTarget:
        low = name.strip().lower()
        aliases = APP_ALIASES.get(low, [low])
        wins = _driver("list_windows", {}).get("windows") or []
        matched = [w for w in wins if any(a in (w.get("app_name") or "").lower() for a in aliases)]

        if not matched:
            bid = BUNDLE_IDS.get(low)
            launch_args = {"bundle_id": bid} if bid else {"name": name}
            launched = _driver("launch_app", launch_args)
            time.sleep(0.6)
            pid = launched["pid"]
            wins = _driver("list_windows", {"pid": pid}).get("windows") or []
            matched = wins

        if not matched:
            raise RuntimeError(f"App not found or has no window: {name}")

        pid = matched[0]["pid"]
        app_name = matched[0].get("app_name") or name
        target = AppTarget(app_name, pid, matched[0]["window_id"], matched[0].get("title") or "")
        target.refresh_active_window(title_hint=title_hint)
        return target

    def get_browser(self, browser: str = "chrome", session: str = "cua_browser") -> BrowserTarget:
        """Bind to the user's running Chrome/Edge/Brave via cua-driver CDP DOM channel."""
        wins = _driver("list_windows", {}).get("windows") or []
        low = browser.lower()
        matched = [
            w for w in wins
            if low in (w.get("app_name") or "").lower()
            and w.get("layer", 0) == 0
            and (w.get("title") or "").strip() != ""
        ]
        if not matched:
            matched = [w for w in wins if low in (w.get("app_name") or "").lower()]
        if not matched:
            launched = _driver("launch_app", {"bundle_id": "com.google.Chrome"})
            time.sleep(0.8)
            matched = _driver("list_windows", {"pid": launched["pid"]}).get("windows") or []
        if not matched:
            raise RuntimeError(f"No browser window found for: {browser}")
        matched.sort(key=lambda w: (w.get("z_index") if w.get("z_index") is not None else 999, -w.get("window_id", 0)))
        top = matched[0]
        return BrowserTarget(top["pid"], top["window_id"], session=session)


cua = CuaAPI()
