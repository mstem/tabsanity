#!/usr/bin/env python3
"""List open tabs by memory, read from Chrome's own Task Manager.

    memory.py [--min-mb 100] [--run PATH]

Chrome has no scripting call for per-tab memory, so this opens Window > Task Manager,
filters it to "Tabs & extensions", makes the window as tall as the screen allows, reads
the rows it shows through the macOS accessibility API, then closes the Task Manager
window. Task Manager sorts by memory and only exposes the rows on screen, so the list
covers the biggest tabs, not every tab.
It needs the same Accessibility permission as any System Events menu click, and it
brings Chrome to the front for a few seconds.

Rows are matched to snapshot tabs by title. Tabs that share one Chrome process share
its memory figure, so the list marks them "shared with N". Subframes, extensions and
tools are not tabs and are left out. Pinned tabs and each window's active tab are
listed but never given an id to close. Nothing is closed here: pass the ids the user
picks to `act.py close ID ...`.
"""

import argparse
import re
import subprocess
import sys

import tt

READ = r'''
on cellText(c)
  try
    set v to name of c
    if v is missing value then return ""
    return v as text
  on error
    return ""
  end try
end cellText

tell application "Google Chrome" to activate
delay 0.4
tell application "System Events" to tell process "Google Chrome"
  if not (exists window "Task Manager") then
    click menu item "Task Manager" of menu "Window" of menu bar 1
    delay 2.5
  end if
  tell window "Task Manager"
    set root to group 1 of group 1 of group 1 of group 1 of group 1 of group "Task Manager"
    click radio button "Tabs & extensions" of tab group 1 of group 2 of root
    set position to {0, 25}
    set size to {900, 4000}
    delay 2
    set t to table 1 of group 1 of scroll area 1 of group 1 of group 1 of group 1 of group 1 of group "Task Manager"
    set out to ""
    repeat with r in (UI elements of t)
      set cells to UI elements of r
      set line_ to ""
      repeat with c in cells
        set line_ to line_ & my cellText(c) & tab
      end repeat
      set out to out & line_ & linefeed
    end repeat
    try
      click (first button whose subrole is "AXCloseButton")
    end try
    return out
  end tell
end tell
'''

UNITS = {"KB": 1 / 1024, "K": 1 / 1024, "MB": 1, "M": 1, "GB": 1024, "G": 1024}


def mb(text):
    m = re.match(r"([\d.,]+)\s*([KMG]B?)", text or "")
    return float(m.group(1).replace(",", "")) * UNITS[m.group(2)] if m else None


def read_task_manager():
    """[(task name, MB or None, pid or None)] in Task Manager order."""
    out = subprocess.run(["osascript", "-e", READ], capture_output=True, text=True, timeout=120)
    if out.returncode:
        raise SystemExit(f"Could not read Chrome's Task Manager: {out.stderr.strip()}")
    rows = []
    for line in out.stdout.splitlines():
        cells = line.split("\t")
        name = cells[0].strip() if cells else ""
        if not name or name.startswith("Column Task"):
            continue
        mem = mb(cells[1]) if len(cells) > 1 else None
        pid = cells[4].strip() if len(cells) > 4 and cells[4].strip().isdigit() else None
        rows.append((name, mem, pid))
    return rows


def group_rows(rows):
    """A row with no memory figure belongs to the process of the row above it."""
    groups, cur = [], None
    for name, mem, pid in rows:
        if mem is not None or cur is None:
            cur = {"mb": mem or 0, "pid": pid, "tasks": []}
            groups.append(cur)
        cur["tasks"].append(name)
    return groups


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-mb", type=float, default=100)
    ap.add_argument("--run")
    args = ap.parse_args()

    _, run = tt.load(args.run)
    by_title = {}
    for t in run["tabs"]:
        by_title.setdefault((t.get("title") or "").strip(), []).append(t)

    found, unmatched = [], []
    for g in group_rows(read_task_manager()):
        tabs = [n for n in g["tasks"] if n.startswith(("Tab: ", "App: "))]
        for name in tabs:
            title = name.split(": ", 1)[1].strip()
            matches = by_title.get(title)
            if not matches:
                unmatched.append((g["mb"], title))
                continue
            for t in matches:
                found.append((g["mb"], len(tabs) - 1, t))

    found.sort(key=lambda x: -x[0])
    big = [f for f in found if f[0] >= args.min_mb]
    print(f"{len(big)} tabs at {args.min_mb:g} MB or more (of {len(found)} matched to the snapshot):")
    for mem, shared, t in big:
        guard = " [pinned or active: not offered]" if t.get("pinned") or t.get("active") else ""
        tid = "-" * 10 if guard else t["tab"]
        note = f"  shared with {shared} other tab(s) in one process" if shared else ""
        print(f'  {tid}  {mem:7.0f} MB  {t["profile"]}  {(t.get("title") or "")[:70]}{guard}{note}')
        print(f'      {t["url"][:120]}')
    if unmatched:
        print(f"\n{len(unmatched)} Task Manager tabs not in the snapshot (opened or retitled since); "
              "re-run snapshot.py to include them:")
        for mem, title in sorted(unmatched, reverse=True)[:10]:
            print(f"  {mem:7.0f} MB  {title[:80]}")


if __name__ == "__main__":
    sys.exit(main())
