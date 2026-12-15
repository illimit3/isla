#!/usr/bin/env python3
"""IslaTab — OS-Level Cursor Tab powered by Experience Compression Spectrum (ECS) + Next-Click Prediction.

Implements the "Missing Diagonal" from Experience Compression Spectrum (Memory <-> Skills <-> Rules)
using the user's real desktop click stream as a free, dense, self-supervised feedback signal:
  - Tier 1 (Episodic, 5-20x):   Raw click trajectory (app, window, AX role/label, coordinates)
  - Tier 2 (Procedural, 50-500x): Auto-promoted click-to-click Personal Skills (0ms, 0 GPU!)
  - Tier 3 (Declarative, 1000x+): Personal preferences & MEMORY.md context for local Qwen4 fallback

When Next-Click confidence >= threshold, GhostTabHUD draws a glowing dashed Ghost Box over the
predicted target button:
  - Press [Tab]  -> executes the predicted click (or multi-step skill chain) + positive reward
  - Press [Esc] / click elsewhere / type -> silently dismisses + updates prediction error (Surprisal)
"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parent
HUD_BIN = REPO_DIR / "GhostTabHUD"
DATA_DIR = Path.home() / ".local" / "share" / "screen-copilot"
ECS_STORE_FILE = DATA_DIR / "ecs_store.json"


STABLE_CONTROL_ROLES = {
    "AXButton", "AXMenuItem", "AXMenuBarItem", "AXRadioButton",
    "AXCheckBox", "AXPopUpButton", "AXTabGroup", "AXLink",
}


def _elem_signature(ev: dict) -> str:
    app = (ev.get("app") or "Unknown").strip()
    role = (ev.get("role") or "").strip()
    label = (ev.get("label") or "").strip()
    # Use stable control labels for buttons/menus; ignore volatile chat/document text
    if role in STABLE_CONTROL_ROLES and label and len(label) <= 24:
        return f"{app}|{role}|{label}"
    # Coarse 120px functional-region bucket so repeated clicks in the same UI zone generalize!
    gx = int(ev.get("x", 0)) // 120
    gy = int(ev.get("y", 0)) // 120
    return f"{app}|{role or 'zone'}|{gx},{gy}"


def _display_label(ev: dict) -> str:
    lbl = (ev.get("label") or "").strip()
    if lbl:
        return lbl[:20]
    role = (ev.get("role") or "").replace("AX", "")
    app = ev.get("app") or ""
    return f"{app} {role}".strip()[:20] or "下一步"


class ECSStore:
    """3-Tier Experience Compression Spectrum with Surprisal-driven Promotion & Demotion."""

    def __init__(self, path: Path = ECS_STORE_FILE):
        self.path = path
        self.data = {
            "episodes": [],       # Tier 1: rolling last 200 raw clicks
            "transitions": {},    # Transitional counts before promotion
            "skills": {},         # Tier 2: promoted Procedural Skills
            "metrics": {
                "clicks_observed": 0,
                "shadow_preds": 0,
                "shadow_hits": 0,
                "ghosts_shown": 0,
                "tab_accepts": 0,
                "ghost_dismissals": 0,
                "promotions": 0,
                "demotions": 0,
            },
        }
        self._load()

    def _load(self):
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                for k in self.data:
                    if k in raw:
                        self.data[k] = raw[k]
            except Exception:
                pass

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    @staticmethod
    def skill_confidence(sk: dict) -> float:
        pos = sk.get("hits", 0) + 2.0 * sk.get("accepts", 0)
        neg = sk.get("misses", 0) + sk.get("dismissals", 0)
        # Laplace-smoothed Bayesian confidence
        return (pos + 1.0) / (pos + neg + 2.0)

    def record_click(self, ev: dict) -> str | None:
        """Record Episodic click and dynamically promote recurring transitions -> Procedural Skill."""
        m = self.data["metrics"]
        m["clicks_observed"] += 1

        sig = _elem_signature(ev)
        ep = {
            "ts": ev.get("ts", int(time.time() * 1000)),
            "app": ev.get("app", "Unknown"),
            "window": (ev.get("window") or "")[:40],
            "role": ev.get("role", ""),
            "label": (ev.get("label") or "")[:36],
            "x": int(ev.get("x", 0)),
            "y": int(ev.get("y", 0)),
            "box": ev.get("box"),
            "sig": sig,
        }

        promoted_msg = None
        episodes = self.data["episodes"]
        if episodes:
            prev = episodes[-1]
            dt_s = (ep["ts"] - prev["ts"]) / 1000.0
            # Only link transitions within a 15-second temporal window and distinct targets
            if 0.15 <= dt_s <= 15.0 and prev["sig"] != sig:
                tkey = prev["sig"]
                trans = self.data["transitions"].setdefault(tkey, {})
                entry = trans.get(sig) or {"count": 0}
                entry["count"] += 1
                entry["app"] = ep["app"]
                entry["label"] = _display_label(ep)
                entry["role"] = ep["role"]
                entry["x"] = ep["x"]
                entry["y"] = ep["y"]
                entry["box"] = ep["box"]
                entry["last_ts"] = ep["ts"]
                trans[sig] = entry

                # ECS Promotion (Missing Diagonal ↑): >= 2 consistent occurrences -> Procedural Skill
                if entry["count"] >= 2:
                    existing = self.data["skills"].get(tkey)
                    if not existing or existing.get("target_sig") != sig:
                        if not existing or entry["count"] > existing.get("hits", 0):
                            self.data["skills"][tkey] = {
                                "source_sig": tkey,
                                "target_sig": sig,
                                "app": ep["app"],
                                "label": entry["label"],
                                "x": ep["x"],
                                "y": ep["y"],
                                "box": ep["box"],
                                "hits": entry["count"],
                                "misses": 0,
                                "accepts": 0,
                                "dismissals": 0,
                                "promoted_at": datetime.now().isoformat(timespec="seconds"),
                            }
                            m["promotions"] += 1
                            promoted_msg = f"⬆️ ECS 晋升 Skill: {prev.get('label') or prev['app']} → {entry['label']}"
                    else:
                        # Update coordinates softly to stay fresh
                        existing["x"] = ep["x"]
                        existing["y"] = ep["y"]
                        if ep["box"]:
                            existing["box"] = ep["box"]

        episodes.append(ep)
        if len(episodes) > 200:
            self.data["episodes"] = episodes[-200:]
        self.save()
        return promoted_msg

    def evaluate_prediction(self, pred: dict, actual_ev: dict) -> tuple[bool, str | None]:
        """Self-supervised evaluation of previous shadow prediction against user's real click."""
        m = self.data["metrics"]
        m["shadow_preds"] += 1
        actual_sig = _elem_signature(actual_ev)
        dist = math.hypot(actual_ev.get("x", 0) - pred["x"], actual_ev.get("y", 0) - pred["y"])
        hit = (actual_sig == pred.get("target_sig")) or (dist <= 48.0 and actual_ev.get("app") == pred.get("app"))

        demoted_msg = None
        src = pred.get("source_sig")
        sk = self.data["skills"].get(src) if src else None
        if hit:
            m["shadow_hits"] += 1
            if sk:
                sk["hits"] = sk.get("hits", 0) + 1
        else:
            if sk:
                sk["misses"] = sk.get("misses", 0) + 1
                conf = self.skill_confidence(sk)
                # ECS Demotion / Pruning (Missing Diagonal ↓)
                if (sk.get("misses", 0) + sk.get("dismissals", 0)) >= 3 and conf < 0.45:
                    del self.data["skills"][src]
                    m["demotions"] += 1
                    demoted_msg = f"⬇️ ECS 淘汰过期 Skill: {sk.get('label')} (conf={conf:.2f})"
        self.save()
        return hit, demoted_msg

    def record_tab_accept(self, pred: dict):
        m = self.data["metrics"]
        m["tab_accepts"] += 1
        src = pred.get("source_sig")
        if src and src in self.data["skills"]:
            self.data["skills"][src]["accepts"] = self.data["skills"][src].get("accepts", 0) + 1
        self.save()

    def record_dismissal(self, pred: dict):
        m = self.data["metrics"]
        m["ghost_dismissals"] += 1
        src = pred.get("source_sig")
        if src and src in self.data["skills"]:
            sk = self.data["skills"][src]
            sk["dismissals"] = sk.get("dismissals", 0) + 1
            if (sk.get("misses", 0) + sk.get("dismissals", 0)) >= 3 and self.skill_confidence(sk) < 0.45:
                del self.data["skills"][src]
                m["demotions"] += 1
        self.save()

    def predict_next(self, current_ev: dict) -> dict | None:
        """Stage 0: Instant (<1ms, 0 GPU) Procedural Skill lookup with multi-step chain lookahead."""
        sig = _elem_signature(current_ev)
        sk = self.data["skills"].get(sig)
        if not sk:
            return None
        conf = self.skill_confidence(sk)

        # Look ahead for a 2-3 step chained skill (speculative multi-step!)
        chain = [sk]
        cur_target = sk["target_sig"]
        for _ in range(2):
            nxt = self.data["skills"].get(cur_target)
            if nxt and nxt["target_sig"] != sig and self.skill_confidence(nxt) >= 0.75:
                chain.append(nxt)
                cur_target = nxt["target_sig"]
            else:
                break

        box = sk.get("box")
        bw = box[2] if box and len(box) == 4 else 92
        bh = box[3] if box and len(box) == 4 else 32
        return {
            "id": f"pred_{int(time.time() * 1000)}",
            "source_sig": sig,
            "target_sig": sk["target_sig"],
            "app": sk["app"],
            "label": sk["label"],
            "x": sk["x"],
            "y": sk["y"],
            "w": bw,
            "h": bh,
            "confidence": conf,
            "tier": "skill",
            "chain": chain,
        }


def execute_click_desktop(x: int, y: int) -> bool:
    try:
        subprocess.run(
            ["cua-driver", "call", "click", json.dumps({"scope": "desktop", "x": int(x), "y": int(y), "post_action_wait": "none"})],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
        return True
    except Exception:
        return False


def send_hud(proc: subprocess.Popen, payload: dict):
    if proc.stdin:
        try:
            proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            proc.stdin.flush()
        except Exception:
            pass


def print_stats(store: ECSStore):
    m = store.data["metrics"]
    acc = (m["shadow_hits"] / m["shadow_preds"] * 100.0) if m["shadow_preds"] else 0.0
    tab_rate = (m["tab_accepts"] / m["ghosts_shown"] * 100.0) if m["ghosts_shown"] else 0.0
    print("=" * 64)
    print("  🧠 IslaTab · Experience Compression Spectrum (ECS) 统计")
    print("=" * 64)
    print(f"  Tier 1 (Episodic 原始点击轨迹): {len(store.data['episodes'])} 条 (累计观察 {m['clicks_observed']} 次)")
    print(f"  Tier 2 (Procedural 晋升技能):  {len(store.data['skills'])} 条 (晋升 {m['promotions']} / 淘汰 {m['demotions']})")
    print(f"  Shadow Next-Click 准确率:      {acc:.1f}% ({m['shadow_hits']}/{m['shadow_preds']})")
    print(f"  Ghost Tab 弹出 / 接受率:       {m['ghosts_shown']} 次 / {tab_rate:.1f}% ({m['tab_accepts']} 次按 Tab 接管)")
    if store.data["skills"]:
        print("\n  已习得的个人习惯 Skills:")
        for sk in list(store.data["skills"].values())[:10]:
            c = store.skill_confidence(sk)
            print(f"    • {sk['source_sig']}  →  {sk['label']} ({sk['x']},{sk['y']})  conf={c:.0%}")
    print("=" * 64)


def run_demo():
    proc = subprocess.Popen(
        [str(HUD_BIN)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, bufsize=1,
    )
    try:
        ready = json.loads(proc.stdout.readline())
        dw, dh = ready.get("display_w", 1512), ready.get("display_h", 982)
        cx, cy = ready.get("center_x", dw // 2), ready.get("center_y", dh // 2)
        print(f"[IslaTab Demo] HUD ready ({ready.get('screens', 1)} screens, tap={ready.get('tap_enabled')}).", flush=True)
        send_hud(proc, {"type": "status", "label": "IslaTab Demo · 按 Tab 接受 / Esc 忽略"})
        send_hud(proc, {
            "type": "ghost", "id": "demo_1", "x": cx, "y": cy, "w": 160, "h": 42,
            "label": "演示幽灵点击", "confidence": 0.94, "steps": 1, "tier": "skill",
        })
        print(f"[IslaTab Demo] 已在屏幕中央 ({cx},{cy}) 弹出幽灵框！请按 Tab 体验接管（或按 Esc / 等 8 秒自动退出）...", flush=True)
        t0 = time.time()
        while time.time() - t0 < 8.5:
            line = proc.stdout.readline()
            if not line:
                break
            ev = json.loads(line)
            etype = ev.get("event")
            if etype == "tab_accept":
                send_hud(proc, {"type": "accepted", "x": cx, "y": cy})
                send_hud(proc, {"type": "status", "label": "✓ Tab 接管成功！"})
                print("  🎉 收到 Tab 接管信号！已触发薄荷绿脉冲确认。", flush=True)
                time.sleep(0.9)
                break
            elif etype == "ghost_dismiss":
                print(f"  已静默忽略 ({ev.get('reason')})", flush=True)
                break
    finally:
        send_hud(proc, {"type": "quit"})
        proc.wait(timeout=2)


def run_live(threshold: float = 0.70, shadow_only: bool = False):
    store = ECSStore()
    proc = subprocess.Popen(
        [str(HUD_BIN)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        text=True, bufsize=1,
    )
    active_pred: dict | None = None
    last_shadow_pred: dict | None = None

    try:
        ready = json.loads(proc.stdout.readline())
        mode_tag = "Shadow 静默学习" if shadow_only else f"Tab 接管已开启 (≥{int(threshold*100)}%)"
        print(
            f"[{datetime.now().strftime('%H:%M:%S')}] IslaTab 启动 | {mode_tag} | "
            f"tap={ready.get('tap_enabled')} | 已有 Skills={len(store.data['skills'])}",
            flush=True,
        )
        send_hud(proc, {"type": "status", "label": f"IslaTab · {mode_tag}"})

        for line in proc.stdout:
            try:
                ev = json.loads(line.strip())
            except Exception:
                continue
            etype = ev.get("event")

            if etype == "tab_accept" and active_pred and ev.get("id") == active_pred["id"]:
                pred = active_pred
                active_pred = None
                last_shadow_pred = None
                chain = pred.get("chain") or [pred]
                print(f"  ⚡ [Tab 接管] 执行 {len(chain)} 步: {[c['label'] for c in chain]}", flush=True)
                for idx, step in enumerate(chain):
                    send_hud(proc, {"type": "accepted", "x": step["x"], "y": step["y"]})
                    execute_click_desktop(step["x"], step["y"])
                    if idx + 1 < len(chain):
                        time.sleep(0.22)
                store.record_tab_accept(pred)
                m = store.data["metrics"]
                send_hud(proc, {"type": "status", "label": f"✓ Tab 接管 ({m['tab_accepts']}次)"})

            elif etype == "ghost_dismiss" and active_pred and ev.get("id") == active_pred["id"]:
                store.record_dismissal(active_pred)
                active_pred = None

            elif etype == "user_click":
                # 1. Self-supervised evaluation of previous shadow prediction
                if last_shadow_pred:
                    hit, demoted = store.evaluate_prediction(last_shadow_pred, ev)
                    tag = "🎯 HIT" if hit else "· miss"
                    m = store.data["metrics"]
                    acc = m["shadow_hits"] / max(1, m["shadow_preds"]) * 100.0
                    print(f"  [{tag}] 预测={last_shadow_pred['label']} | 实际={_display_label(ev)} | 累计命中率={acc:.1f}%", flush=True)
                    if demoted:
                        print(f"  {demoted}", flush=True)
                    last_shadow_pred = None

                # 2. Record Episodic click & check ECS Promotion (Episodic -> Procedural Skill)
                active_pred = None
                promoted = store.record_click(ev)
                if promoted:
                    print(f"  {promoted}", flush=True)

                # 3. Instant Stage-0 Next-Click Prediction (<1ms, 0 GPU)
                pred = store.predict_next(ev)
                if pred:
                    last_shadow_pred = pred
                    if not shadow_only and pred["confidence"] >= threshold:
                        active_pred = pred
                        store.data["metrics"]["ghosts_shown"] += 1
                        store.save()
                        send_hud(proc, {
                            "type": "ghost",
                            "id": pred["id"],
                            "x": pred["x"],
                            "y": pred["y"],
                            "w": pred["w"],
                            "h": pred["h"],
                            "label": pred["label"],
                            "confidence": pred["confidence"],
                            "steps": len(pred.get("chain") or [pred]),
                            "tier": pred["tier"],
                        })
                        print(
                            f"  👻 [Ghost Tab] {pred['label']} ({pred['x']},{pred['y']}) "
                            f"conf={pred['confidence']:.0%} steps={len(pred.get('chain') or [pred])}",
                            flush=True,
                        )
    except KeyboardInterrupt:
        print("\n[IslaTab] 已停止。")
        print_stats(store)
    finally:
        send_hud(proc, {"type": "quit"})
        try:
            proc.wait(timeout=2)
        except Exception:
            proc.kill()


def main():
    p = argparse.ArgumentParser(description="IslaTab — OS-Level Cursor Tab (ECS + Next-Click Prediction)")
    p.add_argument("--threshold", type=float, default=0.70, help="Confidence threshold to pop Ghost Tab Box (default: 0.70)")
    p.add_argument("--shadow", action="store_true", help="Pure silent shadow-learning mode (never show ghost boxes)")
    p.add_argument("--demo", action="store_true", help="Pop an instant Ghost Tab Box demo on screen")
    p.add_argument("--stats", action="store_true", help="Show ECS compression & Next-Click accuracy stats")
    args = p.parse_args()

    if args.stats:
        print_stats(ECSStore())
    elif args.demo:
        run_demo()
    else:
        run_live(threshold=args.threshold, shadow_only=args.shadow)


if __name__ == "__main__":
    main()
