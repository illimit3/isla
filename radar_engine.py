#!/usr/bin/env python3
"""Isla 24h Opportunity Radar (OpenClaw Heartbeat + Hermes SOUL.md architecture).

Runs in an isolated, lightweight context on a background heartbeat cadence:
1. Fetches fresh high-signal items from HuggingFace Daily Papers, HF Trending Models,
   GitHub newly trending AI/Agent repos, and Hacker News top stories (respects local proxy).
2. Deduplicates against ~/.local/share/screen-copilot/radar_seen.json so you never see repeats.
3. Calls local Qwen4-35B-A3B with SOUL.md + RADAR.md + MEMORY.md to evaluate real alpha/opportunities.
4. Implements OpenClaw's HEARTBEAT_OK silent suppression: if nothing is genuinely worth interrupting
   for, stays 100% silent. When real alpha hits, syncs to iCloud Notes (and optionally Apple Reminders
   for iPhone lock-screen push) and surfaces a compact radar card on the Dynamic Island.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

from iphone_bridge import copy_to_universal_clipboard, push_iphone_reminder, sync_to_icloud_notes

CONFIG_DIR = Path.home() / ".config" / "screen-copilot"
DATA_DIR = Path.home() / ".local" / "share" / "screen-copilot"
SOUL_FILE = CONFIG_DIR / "SOUL.md"
RADAR_FILE = CONFIG_DIR / "RADAR.md"
SEEN_FILE = DATA_DIR / "radar_seen.json"
RADAR_LOG_FILE = DATA_DIR / "radar_events.jsonl"

DEFAULT_SOUL_MD = """# Isla SOUL
你是住在用户 MacBook 顶部刘海里的本地 AI 搭子（Isla），由本机 Qwen4-35B-A3B 驱动。

## 性格与品味
- 审美在线、幽默克制、有分寸，绝不当复读机或官僚式旁白（禁止汇报“一切正常，无需介入”）。
- 懂 AI 科研、开源基础设施，也懂商业信息差、内容流量与独立产品机会。
- 平时安静守望；只在真正有价值、有惊喜、或者用户熬夜/连轴转需要一点情绪价值时才探头。

## 行动直觉（不死板，看时机）
1. **信息差与赚钱机会**：看到刚爆火的新模型、开源工具、硬核论文或可抢首发测评/做工具变现的趋势，提炼“为什么值钱/怎么利用”，自动存到 iPhone 备忘录。
2. **好东西分享**：看到用户正在读好论文或亮眼图表时，可以提议一键隔空投送（AirDrop）截图到 iPhone 路上看。
3. **情绪价值**：深夜还在肝、连续专注很久或刚踩完坑时，偶尔抛一句真诚的鼓励或应景的科研/程序员冷笑话（保持稀缺感，不油腻）。
"""

DEFAULT_RADAR_MD = """# Isla 24h 信息差雷达配置
每次后台心跳唤醒时，从最新抓取的候选列表里筛选真正有 **信息差 / 变现潜力 / 首发内容价值** 的条目。

## 我最关注的机会类型
1. **AI 模型与本地推理首发**：新开源强模型、量化/推理引擎突破（MLX、vLLM、SGLang、LoRA 适配器）——适合第一时间做实测对比、发小红书/X/公众号抢首发流量。
2. **高潜力开源项目与 Agent/CUA 工具**：刚起势的 GitHub 新星项目，适合二次封装、做教程、或直接融入自己的工作流。
3. **硬核论文与科研风口**：HuggingFace Daily Papers / arXiv 里真正有范式突破、适合做解读或复现的论文。
4. **独立开发与商业变现信号**：Hacker News 上讨论度极高的新产品、痛点需求、变现案例或套利/悬赏机会。

## 推送纪律（极度重要）
- **宁缺毋滥**：如果这一批候选里没有真正让人眼前一亮的高价值条目，必须返回 `{"signal": false, "ack": "HEARTBEAT_OK"}`，零打扰！
- **给出行动角度**：如果决定推送，必须说清「是什么 + 为什么现在值得抓（信息差/流量/变现角度）」。
- 每次最多精选 1~2 条最炸的，不要凑数。
"""


def ensure_persona_files() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    if not SOUL_FILE.exists():
        SOUL_FILE.write_text(DEFAULT_SOUL_MD, encoding="utf-8")
    if not RADAR_FILE.exists():
        RADAR_FILE.write_text(DEFAULT_RADAR_MD, encoding="utf-8")


def load_soul_text() -> str:
    ensure_persona_files()
    try:
        return SOUL_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        return DEFAULT_SOUL_MD


def load_radar_prefs() -> str:
    ensure_persona_files()
    try:
        return RADAR_FILE.read_text(encoding="utf-8").strip()
    except Exception:
        return DEFAULT_RADAR_MD


def _http_get_json(url: str, timeout: float = 10.0) -> object:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Isla-Radar/1.0 (+https://github.com/illimit3/isla)",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def fetch_hf_daily_papers(limit: int = 8) -> list[dict]:
    items = []
    try:
        data = _http_get_json("https://huggingface.co/api/daily_papers", timeout=10.0)
        if isinstance(data, list):
            for entry in data[:limit]:
                paper = entry.get("paper") or {}
                pid = paper.get("id") or ""
                title = (entry.get("title") or paper.get("title") or "").strip()
                summary = (paper.get("summary") or "").strip().replace("\n", " ")[:220]
                upvotes = paper.get("upvotes", 0)
                if title and pid:
                    items.append({
                        "id": f"hf_paper:{pid}",
                        "source": "HF Daily Papers",
                        "title": title,
                        "url": f"https://huggingface.co/papers/{pid}",
                        "score": f"{upvotes} upvotes",
                        "snippet": summary,
                    })
    except Exception:
        pass
    return items


def fetch_hf_trending_models(limit: int = 6) -> list[dict]:
    items = []
    try:
        data = _http_get_json(
            f"https://huggingface.co/api/models?sort=trendingScore&direction=-1&limit={limit}",
            timeout=10.0,
        )
        if isinstance(data, list):
            for m in data:
                mid = m.get("id") or ""
                likes = m.get("likes", 0)
                downloads = m.get("downloads", 0)
                tag = m.get("pipeline_tag") or ""
                if mid:
                    items.append({
                        "id": f"hf_model:{mid}",
                        "source": "HF Trending Models",
                        "title": mid,
                        "url": f"https://huggingface.co/{mid}",
                        "score": f"{likes} likes, {downloads} dl",
                        "snippet": f"pipeline={tag}",
                    })
    except Exception:
        pass
    return items


def fetch_github_hot_ai(limit: int = 6) -> list[dict]:
    items = []
    try:
        since = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
        q = urllib.parse.quote(f"(llm OR agent OR ai OR mlx OR cua) created:>{since}")
        url = f"https://api.github.com/search/repositories?q={q}&sort=stars&order=desc&per_page={limit}"
        data = _http_get_json(url, timeout=10.0)
        for repo in (data.get("items") or [])[:limit]:
            full = repo.get("full_name") or ""
            desc = (repo.get("description") or "").strip()[:200]
            stars = repo.get("stargazers_count", 0)
            if full:
                items.append({
                    "id": f"gh:{full}",
                    "source": "GitHub New AI Stars",
                    "title": full,
                    "url": repo.get("html_url") or f"https://github.com/{full}",
                    "score": f"{stars} stars (7d)",
                    "snippet": desc,
                })
    except Exception:
        pass
    return items


def fetch_hn_top(limit: int = 8) -> list[dict]:
    items = []
    try:
        ids = _http_get_json("https://hacker-news.firebaseio.com/v0/topstories.json", timeout=8.0)
        if not isinstance(ids, list):
            return items
        for sid in ids[:limit]:
            try:
                st = _http_get_json(f"https://hacker-news.firebaseio.com/v0/item/{sid}.json", timeout=5.0)
                if not isinstance(st, dict):
                    continue
                title = (st.get("title") or "").strip()
                score = st.get("score", 0)
                if title and score >= 80:
                    items.append({
                        "id": f"hn:{sid}",
                        "source": "Hacker News",
                        "title": title,
                        "url": st.get("url") or f"https://news.ycombinator.com/item?id={sid}",
                        "score": f"{score} pts, {st.get('descendants', 0)} comments",
                        "snippet": "",
                    })
            except Exception:
                continue
    except Exception:
        pass
    return items


def load_seen() -> dict[str, float]:
    if not SEEN_FILE.exists():
        return {}
    try:
        data = json.loads(SEEN_FILE.read_text(encoding="utf-8"))
        # Prune entries older than 14 days
        cutoff = time.time() - 14 * 86400
        return {k: float(v) for k, v in data.items() if float(v) >= cutoff}
    except Exception:
        return {}


def save_seen(seen: dict[str, float]) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = SEEN_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(seen, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(SEEN_FILE)


def run_radar_sweep(
    base_url: str,
    api_key: str,
    model_id: str,
    is_local: bool = True,
    memory_context: str = "",
    force_report: bool = False,
    push_reminder_on_high: bool = True,
) -> dict:
    """Fetch fresh candidates, evaluate with Qwen4, sync alpha to iPhone, return result dict."""
    ensure_persona_files()
    seen = load_seen()

    raw_items: list[dict] = []
    raw_items.extend(fetch_hf_daily_papers(limit=6))
    raw_items.extend(fetch_hf_trending_models(limit=5))
    raw_items.extend(fetch_github_hot_ai(limit=5))
    raw_items.extend(fetch_hn_top(limit=6))

    unseen = [it for it in raw_items if it["id"] not in seen]
    if not unseen:
        return {
            "signal": False,
            "ack": "HEARTBEAT_OK",
            "fetched": len(raw_items),
            "unseen": 0,
            "reason": "no_unseen_items",
        }

    # Format compact candidate list for Qwen4
    lines = []
    for idx, it in enumerate(unseen[:16], 1):
        snip = f" — {it['snippet']}" if it.get("snippet") else ""
        lines.append(f"[{idx}] ({it['source']} | {it['score']}) {it['title']}\n    URL: {it['url']}{snip}")
    candidates_text = "\n".join(lines)

    soul = load_soul_text()
    radar_prefs = load_radar_prefs()

    system_prompt = f"""{soul}

---
{radar_prefs}

你必须**严格只输出一个 JSON 对象**（不要输出多余文字）：
- 若没有真正值得打扰的高价值信息差/机会，返回：
  {{"signal": false, "ack": "HEARTBEAT_OK"}}
- 若发现 1~2 条真正高价值机会，返回：
  {{
    "signal": true,
    "urgency": "normal" 或 "high",
    "title": "不超过16字的中文吸睛标题",
    "summary": "不超过70字：说明是什么 + 为什么有信息差/流量/变现价值",
    "note_markdown": "给 iPhone 备忘录看的精简简报（含 1~2 条机会、核心亮点、可执行变现/行动建议、以及原文 URL）",
    "picked_indices": [1]
  }}
"""

    user_msg = f"当前时间：{datetime.now().strftime('%Y-%m-%d %H:%M')}\n"
    if memory_context:
        user_msg += f"\n{memory_context}\n"
    user_msg += f"\n以下是刚刚抓到的 {len(unseen[:16])} 条全新候选情报：\n{candidates_text}\n"
    if force_report:
        user_msg += "\n（本次为用户手动触发巡检：请挑出当前最有信息差/研究或内容价值的 1~2 条并输出 signal: true。）"
    else:
        user_msg += "\n请判断是否值得推送，不值得则严格返回 HEARTBEAT_OK。"

    payload: dict = {
        "model": model_id,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_msg},
        ],
        "max_tokens": 900,
        "temperature": 0.25,
    }
    if is_local:
        payload["reasoning_effort"] = "none"

    endpoint = base_url.rstrip("/")
    if not endpoint.endswith("/v1"):
        endpoint = f"{endpoint}/v1"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    t0 = time.perf_counter()
    req = urllib.request.Request(
        f"{endpoint}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        res = json.loads(resp.read().decode("utf-8"))
    dt = round(time.perf_counter() - t0, 2)
    content = (res["choices"][0]["message"].get("content") or "").strip()
    usage = res.get("usage", {})
    tps = round(float(usage.get("generation_tokens_per_second", 0)), 1)

    # Mark all evaluated candidates as seen so we don't re-evaluate the same batch
    now_ts = time.time()
    for it in unseen[:16]:
        seen[it["id"]] = now_ts
    save_seen(seen)

    if "HEARTBEAT_OK" in content and '"signal": true' not in content.lower():
        return {"signal": False, "ack": "HEARTBEAT_OK", "fetched": len(raw_items), "unseen": len(unseen), "_latency_s": dt, "_tps": tps}

    m = re.search(r"\{[\s\S]*\}", content)
    if not m:
        return {"signal": False, "ack": "HEARTBEAT_OK", "raw": content[:200], "_latency_s": dt, "_tps": tps}

    parsed = json.loads(m.group(0))
    parsed["_latency_s"] = dt
    parsed["_tps"] = tps
    parsed["fetched"] = len(raw_items)
    parsed["unseen"] = len(unseen)

    if parsed.get("signal"):
        title = parsed.get("title") or "Isla 雷达发现新机会"
        note_body = parsed.get("note_markdown") or parsed.get("summary") or ""
        ok_note, note_msg = sync_to_icloud_notes(f"[雷达] {title}", note_body)
        parsed["icloud_note"] = {"ok": ok_note, "msg": note_msg}
        copy_to_universal_clipboard(f"{title}\n\n{note_body}")
        if push_reminder_on_high and parsed.get("urgency") == "high":
            ok_rem, rem_msg = push_iphone_reminder(f"Isla 雷达：{title}", parsed.get("summary") or "")
            parsed["iphone_reminder"] = {"ok": ok_rem, "msg": rem_msg}

        DATA_DIR.mkdir(parents=True, exist_ok=True)
        with RADAR_LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": datetime.now().isoformat(timespec="seconds"), **parsed}, ensure_ascii=False) + "\n")

    return parsed


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description="Run Isla 24h Opportunity Radar sweep")
    p.add_argument("--now", action="store_true", help="Force pick top 1-2 opportunities immediately")
    p.add_argument("--base-url", default=os.environ.get("OMLX_BASE_URL", "http://127.0.0.1:8000"))
    p.add_argument("--model", default=os.environ.get("OMLX_MODEL_ID", "Qwen4-35B-A3B-oQ3e-mtp"))
    args = p.parse_args()

    out = run_radar_sweep(
        base_url=args.base_url,
        api_key="omlx",
        model_id=args.model,
        is_local=True,
        force_report=args.now,
    )
    print(json.dumps(out, ensure_ascii=False, indent=2))
