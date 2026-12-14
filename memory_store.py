#!/usr/bin/env python3
"""Layered Agentic Memory for Local Screen Copilot.

Design inspired by Letta/MemGPT (tiered working/short-term/long-term),
Mem0 (selective ADD/UPDATE/INVALIDATE extraction), and Zep (temporal validity).
Zero external DB or extra embedding model required — pure local JSON + lexical/salience/recency retrieval.
"""

from __future__ import annotations

import json
import math
import re
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

SHORT_TERM_MAX_ITEMS = 16
SHORT_TERM_TTL_SECONDS = 2 * 3600  # 2 hours active working window
LONG_TERM_MAX_ACTIVE = 120
VALID_CATEGORIES = ("preference", "entity", "project", "todo", "workflow", "fact")

CONSOLIDATION_SYSTEM_PROMPT = """你是一个高精度 Agentic Memory 记忆整理器（参考 Mem0 / Letta 机制）。
你的任务是从用户最近的活跃窗口活动与对话交互中，**严格甄别并提炼**真正有长期复利价值的信息。

【严禁入库的噪音（哪怕出现多次也不要记录！）】：
- 显而易见的泛事实（如“用户使用微信/QQ/飞书/Chrome/Mac/ChatGPT”、“用户名是 XXX”、“用 Finder 传文件”）
- 一次性路过的普通新闻、普通聊天、普通浏览状态
- 密码、密钥、隐私聊天全文

【只值得进入长期记忆的 6 类高价值信息（重要度 salience 须 >= 0.65）】：
- `preference`: 用户明确表达的个人偏好、输出风格、工作禁忌
- `entity`: 具体人物及其与用户的关系/常用沟通渠道/背景（如“张三是实验室同学，微信联系”）
- `project`: 具体正在推进的项目/论文/仓库及其核心目标、技术栈或关键指标
- `todo`: 明确未完成的待办、截止时间或承诺
- `workflow`: 经过验证的高效工作流、固定服务器/环境路径或避坑经验
- `fact`: 其他具体且长期稳定的个人/科研关键事实

你将看到【现有长期记忆（带 id）】和【最新交互/屏幕记录】。
请严格输出一个 JSON 对象，包含 `operations` 数组（没有高价值新信息就直接输出 `{"operations": []}`）：
{
  "operations": [
    {"op": "ADD", "category": "project", "content": "具体简洁的一句话事实", "salience": 0.8},
    {"op": "UPDATE", "id": "m_xxx", "content": "融合新进展后的完整事实", "salience": 0.85},
    {"op": "INVALIDATE", "id": "m_xxx", "reason": "已完成或已过时"}
  ]
}
规则：
1. 宁缺毋滥：90% 的普通屏幕观察应返回空数组 `[]`。
2. 禁止重复 ADD：如果现有记忆已涵盖同一主题/实体，必须用 `UPDATE` 合并升级原 `id`（系统会自动累加其提及频次）。
"""

CHAT_APPS = {"wechat", "微信", "qq", "feishu", "飞书", "lark", "mail", "邮件", "slack", "discord"}
DEV_APPS = {"antigravity", "code", "visual studio code", "cursor", "terminal", "终端", "iterm2", "xcode", "powerpoint", "microsoft powerpoint", "preview", "预览", "pdfgear", "chrome", "google chrome"}


def _tokenize(text: str) -> set[str]:
    """Mixed Chinese character-bigram + English/alphanumeric word tokenizer for lightweight local retrieval."""
    text = (text or "").lower()
    words = set(re.findall(r"[a-z0-9_.\-]{2,}", text))
    # Extract CJK sequences and add both individual chars (for short names) and bigrams
    for seq in re.findall(r"[\u4e00-\u9fff]+", text):
        if len(seq) == 1:
            words.add(seq)
        else:
            for i in range(len(seq) - 1):
                words.add(seq[i : i + 2])
            if len(seq) <= 4:
                words.add(seq)
    return words


class AgenticMemoryStore:
    def __init__(self, data_dir: Path, omlx_base: str, model_id: str):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.omlx_base = omlx_base
        self.model_id = model_id

        self.short_file = self.data_dir / "short_term_memory.json"
        self.long_file = self.data_dir / "long_term_memory.json"
        self.md_file = self.data_dir / "MEMORY.md"

        self._lock = threading.Lock()
        self._consolidating = False
        self._unsaved_obs_count = 0

        self.short_term: list[dict[str, Any]] = self._load_json(self.short_file, [])
        self.long_term: list[dict[str, Any]] = self._load_json(self.long_file, [])
        self._prune_short_term()
        self._export_markdown()

    @staticmethod
    def _load_json(path: Path, default: Any) -> Any:
        if not path.exists():
            return default
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return default

    def _save_json_atomic(self, path: Path, data: Any) -> None:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)

    def _prune_short_term(self) -> None:
        cutoff = time.time() - SHORT_TERM_TTL_SECONDS
        self.short_term = [x for x in self.short_term if x.get("epoch", 0) >= cutoff][-SHORT_TERM_MAX_ITEMS:]

    def add_short_term(
        self,
        kind: str,  # "user_prompt" | "assistant" | "action" | "screen_obs"
        app: str,
        window: str,
        text: str,
        trigger_consolidation: bool = False,
    ) -> None:
        text = (text or "").strip()
        if not text:
            return
        with self._lock:
            self.short_term.append(
                {
                    "ts": datetime.now().strftime("%H:%M:%S"),
                    "epoch": time.time(),
                    "kind": kind,
                    "app": app,
                    "window": window[:60] if window else "",
                    "text": text[:300],
                }
            )
            self._prune_short_term()
            self._save_json_atomic(self.short_file, self.short_term)
            self._unsaved_obs_count += 1
            should_consolidate = trigger_consolidation or (self._unsaved_obs_count >= 8)

        if should_consolidate:
            self.consolidate_async()

    def active_long_term(self) -> list[dict[str, Any]]:
        return [m for m in self.long_term if m.get("valid_until") is None]

    def retrieve_context(self, query: str, app: str = "", window: str = "", top_k: int = 6) -> str:
        """Build a compact, attention-friendly memory block (Short-Term + Relevant Long-Term)."""
        with self._lock:
            self._prune_short_term()
            st_items = list(self.short_term[-8:])
            lt_active = self.active_long_term()

        lines: list[str] = []

        # 1. Relevant Long-Term Memories (lexical + salience + mentions + recency + app-domain scoping)
        if lt_active:
            q_tokens = _tokenize(f"{query} {app} {window}")
            app_low = (app or "").strip().lower()
            is_chat = any(a in app_low for a in CHAT_APPS)
            is_dev = any(a in app_low for a in DEV_APPS)
            now = time.time()
            scored: list[tuple[float, dict[str, Any]]] = []
            for mem in lt_active:
                cat = mem.get("category", "fact")
                m_tokens = _tokenize(f"{cat} {mem.get('content', '')}")
                overlap = len(q_tokens & m_tokens) / max(1.0, math.sqrt(len(m_tokens) + 1.0)) if q_tokens else 0.0
                salience = float(mem.get("salience", 0.7))
                mentions = int(mem.get("mentions", 1))
                mention_boost = 0.18 * math.log1p(mentions)
                age_days = max(0.0, (now - float(mem.get("updated_epoch", now))) / 86400.0)
                recency = 1.0 / (1.0 + 0.15 * age_days)

                # Domain-scoped relevance boost (prevents cross-domain context bleed)
                domain_boost = 0.0
                if is_chat and cat in ("entity", "todo"):
                    domain_boost = 0.35 if cat == "entity" else 0.25
                elif is_dev and cat in ("project", "workflow", "preference"):
                    domain_boost = 0.35 if cat == "project" else 0.22
                elif cat == "preference" and salience >= 0.75:
                    domain_boost = 0.20

                score = 2.0 * overlap + 0.5 * salience + mention_boost + 0.25 * recency + domain_boost
                scored.append((score, mem))
            scored.sort(key=lambda x: x[0], reverse=True)
            chosen = [m for s, m in scored[:top_k] if s > 0.55]
            if chosen:
                lines.append("【长期记忆（按当前场景精选的最相关记忆）】")
                for m in chosen:
                    cnt = int(m.get("mentions", 1))
                    tag = f"×{cnt}" if cnt > 1 else ""
                    lines.append(f"- [{m.get('category')}{tag}] {m.get('content')}")

        # 2. Recent Short-Term Working Context (most recent turns & actions)
        if st_items:
            lines.append("【短期上下文（最近交互与屏幕轨迹，按时间顺序）】")
            kind_map = {
                "user_prompt": "用户指令",
                "assistant": "助手回复",
                "action": "执行结果",
                "screen_obs": "屏幕观察",
            }
            for item in st_items:
                label = kind_map.get(item.get("kind", ""), item.get("kind", ""))
                app_tag = f"({item.get('app')})" if item.get("app") else ""
                lines.append(f"- [{item.get('ts')}] {label}{app_tag}: {item.get('text')}")

        return "\n".join(lines)

    def consolidate_async(self) -> None:
        with self._lock:
            if self._consolidating:
                return
            self._consolidating = True
            self._unsaved_obs_count = 0
        t = threading.Thread(target=self._run_consolidation, daemon=True)
        t.start()

    def _run_consolidation(self) -> None:
        try:
            with self._lock:
                recent = list(self.short_term[-10:])
                active_lt = self.active_long_term()
            if not recent:
                return

            lt_summary = [
                {"id": m["id"], "category": m["category"], "content": m["content"], "salience": m.get("salience", 0.7)}
                for m in active_lt[-40:]
            ]
            user_content = (
                "【现有长期记忆】:\n"
                + json.dumps(lt_summary, ensure_ascii=False)
                + "\n\n【最新短期交互与屏幕记录】:\n"
                + json.dumps(recent, ensure_ascii=False)
                + "\n\n请只提炼真正长期有用的信息，输出 JSON operations："
            )

            payload = {
                "model": self.model_id,
                "messages": [
                    {"role": "system", "content": CONSOLIDATION_SYSTEM_PROMPT},
                    {"role": "user", "content": user_content},
                ],
                "reasoning_effort": "none",
                "max_tokens": 512,
                "temperature": 0.1,
            }
            req = urllib.request.Request(
                f"{self.omlx_base}/v1/chat/completions",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", "Authorization": "Bearer omlx"},
            )
            with urllib.request.urlopen(req, timeout=45) as resp:
                res = json.loads(resp.read().decode("utf-8"))
            content = (res["choices"][0]["message"].get("content") or "").strip()
            m = re.search(r"\{[\s\S]*\}", content)
            if not m:
                return
            ops = json.loads(m.group(0)).get("operations") or []
            if ops:
                self._apply_operations(ops)
        except Exception as e:
            print(f"[memory] consolidation skipped: {e}", flush=True)
        finally:
            with self._lock:
                self._consolidating = False

    def _apply_operations(self, ops: list[dict[str, Any]]) -> None:
        now_iso = datetime.now().isoformat(timespec="seconds")
        now_ep = time.time()
        changed = False

        with self._lock:
            by_id = {m["id"]: m for m in self.long_term}
            active_contents = {m["content"].strip().lower() for m in self.active_long_term()}

            for op_obj in ops[:8]:
                op = str(op_obj.get("op", "")).upper()
                if op == "ADD":
                    content = (op_obj.get("content") or "").strip()
                    cat = str(op_obj.get("category") or "fact").lower()
                    if cat not in VALID_CATEGORIES:
                        cat = "fact"
                    if not content or len(content) < 4 or content.lower() in active_contents:
                        continue
                    salience = min(1.0, max(0.1, float(op_obj.get("salience", 0.7))))
                    if salience < 0.65:
                        continue
                    mid = f"m_{int(now_ep * 1000) % 10000000}_{len(self.long_term)}"
                    self.long_term.append(
                        {
                            "id": mid,
                            "category": cat,
                            "content": content[:220],
                            "salience": round(salience, 2),
                            "mentions": 1,
                            "valid_from": now_iso,
                            "valid_until": None,
                            "updated_epoch": now_ep,
                        }
                    )
                    active_contents.add(content.lower())
                    changed = True
                elif op == "UPDATE":
                    mid = op_obj.get("id")
                    content = (op_obj.get("content") or "").strip()
                    if mid in by_id and content and by_id[mid].get("valid_until") is None:
                        by_id[mid]["content"] = content[:220]
                        by_id[mid]["mentions"] = int(by_id[mid].get("mentions", 1)) + 1
                        if "salience" in op_obj:
                            by_id[mid]["salience"] = round(min(1.0, max(0.1, float(op_obj["salience"]))), 2)
                        by_id[mid]["updated_epoch"] = now_ep
                        changed = True
                elif op == "INVALIDATE":
                    mid = op_obj.get("id")
                    if mid in by_id and by_id[mid].get("valid_until") is None:
                        by_id[mid]["valid_until"] = now_iso
                        by_id[mid]["invalidate_reason"] = (op_obj.get("reason") or "superseded")[:80]
                        changed = True

            # Cap unbounded active long-term growth by expiring lowest-salience oldest facts
            active = self.active_long_term()
            if len(active) > LONG_TERM_MAX_ACTIVE:
                active.sort(key=lambda x: (x.get("salience", 0.5), x.get("updated_epoch", 0)))
                for victim in active[: len(active) - LONG_TERM_MAX_ACTIVE]:
                    victim["valid_until"] = now_iso
                    victim["invalidate_reason"] = "capacity_pruned"
                    changed = True

            if changed:
                self._save_json_atomic(self.long_file, self.long_term)
                self._export_markdown()
                print(f"[memory] consolidated {len(ops)} ops (active long-term={len(self.active_long_term())})", flush=True)

    def _export_markdown(self) -> None:
        active = self.active_long_term()
        lines = [
            "# Qwen4 桌面助手 — 长期记忆 (MEMORY.md)",
            "",
            f"_最后更新：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | 有效记忆：{len(active)} 条_",
            "",
        ]
        by_cat: dict[str, list[dict[str, Any]]] = {}
        for m in active:
            by_cat.setdefault(m.get("category", "fact"), []).append(m)
        cat_titles = {
            "preference": "偏好与习惯 (Preferences)",
            "project": "进行中的项目 (Projects)",
            "entity": "重要人物与实体 (Entities)",
            "todo": "待办事项 (Todos)",
            "workflow": "工作流与经验 (Workflows)",
            "fact": "其他事实 (Facts)",
        }
        for cat in VALID_CATEGORIES:
            items = by_cat.get(cat)
            if not items:
                continue
            lines.append(f"## {cat_titles.get(cat, cat)}")
            for m in sorted(items, key=lambda x: (x.get("mentions", 1), x.get("updated_epoch", 0)), reverse=True):
                cnt = int(m.get("mentions", 1))
                lines.append(f"- `{m['id']}` (s={m.get('salience', 0.7)}, ×{cnt}) {m['content']}  _(since {m.get('valid_from', '')[:10]})_")
            lines.append("")
        self.md_file.write_text("\n".join(lines), encoding="utf-8")
