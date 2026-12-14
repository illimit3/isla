#!/usr/bin/env python3
"""Native Apple Ecosystem bridge for Isla -> iPhone Continuity.

Zero third-party servers. Uses macOS native channels that sync automatically to iPhone:
1. iCloud Notes ("Isla 雷达" folder) — full briefs, links, and opportunity notes
2. Apple Reminders ("Isla 雷达" list) — native iPhone lock-screen push alerts
3. Universal Clipboard (pbcopy) — instant paste on iPhone
"""

from __future__ import annotations

import html
import subprocess
from datetime import datetime


def _as_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "")


def copy_to_universal_clipboard(text: str) -> bool:
    try:
        subprocess.run(["pbcopy"], input=text.encode("utf-8"), check=True, timeout=5)
        return True
    except Exception:
        return False


def sync_to_icloud_notes(
    title: str,
    body_lines: list[str] | str,
    folder_name: str = "Isla 雷达",
) -> tuple[bool, str]:
    """Create a clean HTML note in Apple Notes (syncs to iPhone via iCloud)."""
    if isinstance(body_lines, str):
        lines = [ln for ln in body_lines.splitlines()]
    else:
        lines = list(body_lines)

    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    html_parts = [f"<h1>{html.escape(title)}</h1>", f"<p><i>Isla · {ts}</i></p>"]
    for ln in lines:
        s = ln.strip()
        if not s:
            html_parts.append("<br>")
        elif s.startswith("http://") or s.startswith("https://"):
            esc = html.escape(s)
            html_parts.append(f'<p><a href="{esc}">{esc}</a></p>')
        else:
            html_parts.append(f"<p>{html.escape(s)}</p>")
    note_html = "".join(html_parts)

    script = f'''
    tell application "Notes"
        set targetFolder to missing value
        try
            set targetFolder to folder "{_as_escape(folder_name)}"
        on error
            try
                set targetFolder to make new folder with properties {{name:"{_as_escape(folder_name)}"}}
            end try
        end try
        if targetFolder is not missing value then
            make new note at targetFolder with properties {{body:"{_as_escape(note_html)}"}}
        else
            make new note with properties {{body:"{_as_escape(note_html)}"}}
        end if
    end tell
    '''
    try:
        subprocess.run(["osascript", "-e", script], check=True, capture_output=True, text=True, timeout=12)
        return True, f"已同步到 iCloud 备忘录「{folder_name}」"
    except Exception as e:
        return False, f"Notes 同步失败: {str(e)[:120]}"


def push_iphone_reminder(
    title: str,
    body: str = "",
    list_name: str = "Isla 雷达",
    remind_in_seconds: int = 15,
) -> tuple[bool, str]:
    """Create a near-immediate Apple Reminder so iPhone shows a native lock-screen alert."""
    script = f'''
    tell application "Reminders"
        set targetList to missing value
        try
            set targetList to list "{_as_escape(list_name)}"
        on error
            try
                set targetList to make new list with properties {{name:"{_as_escape(list_name)}"}}
            end try
        end try
        set dueDate to (current date) + {int(max(5, remind_in_seconds))}
        if targetList is not missing value then
            make new reminder at end of targetList with properties {{name:"{_as_escape(title)}", body:"{_as_escape(body)}", remind me date:dueDate}}
        else
            make new reminder with properties {{name:"{_as_escape(title)}", body:"{_as_escape(body)}", remind me date:dueDate}}
        end if
    end tell
    '''
    try:
        subprocess.run(["osascript", "-e", script], check=True, capture_output=True, text=True, timeout=12)
        return True, f"已推送至 iPhone 提醒事项「{list_name}」"
    except Exception as e:
        return False, f"Reminders 推送失败: {str(e)[:120]}"


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description="Isla -> iPhone native Apple bridge")
    p.add_argument("--note", nargs=2, metavar=("TITLE", "BODY"), help="Save to iCloud Notes")
    p.add_argument("--remind", nargs=2, metavar=("TITLE", "BODY"), help="Push to Apple Reminders (iPhone lock screen)")
    p.add_argument("--clip", help="Copy text to Universal Clipboard")
    args = p.parse_args()

    if args.clip:
        ok = copy_to_universal_clipboard(args.clip)
        print("clipboard:", ok)
    if args.note:
        print(sync_to_icloud_notes(args.note[0], args.note[1]))
    if args.remind:
        print(push_iphone_reminder(args.remind[0], args.remind[1]))
