#!/usr/bin/env python3
"""Find and quit automation Chrome instances: Chrome for Testing, Chromium, or Google Chrome
started with its own --user-data-dir (Playwright, chrome-devtools-mcp, scripts). The user's own
Chrome, the one using the default profile folder, is never listed or touched.

    browsers.py list                 every automation browser, orphans first
    browsers.py quit PID [PID ...]   quit these browsers
    browsers.py quit --orphans       quit every browser whose launcher has exited

An orphan is a browser whose launching process has exited (its parent is now launchd) and whose
command line shows a tool drove it (remote debugging, --enable-automation, a Playwright or temp
profile). A browser with no owner and no such flags may be one the user opened, and like every
browser with a live owner it is quit only by PID.

quit re-checks each PID is still the same browser, sends SIGTERM (Chrome shuts down cleanly
on it) and waits. It never force-kills: a browser that does not exit is reported and left
running. Each quit is appended to runs/actions.log. Both commands take --dry-run.
"""

import argparse
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import tt

BROWSER_BINARIES = ("/Contents/MacOS/Google Chrome for Testing", "/Contents/MacOS/Chromium",
                    "/Contents/MacOS/Google Chrome")


def processes():
    """{pid: {"ppid", "started", "command"}} for every process."""
    out = subprocess.run(["ps", "-axww", "-o", "pid=,ppid=,lstart=,command="],
                         capture_output=True, text=True, check=True,
                         env={**os.environ, "LC_ALL": "C"}).stdout
    procs = {}
    for line in out.splitlines():
        parts = line.split(None, 7)
        if len(parts) < 8:
            continue
        pid, ppid = int(parts[0]), int(parts[1])
        started = datetime.strptime(" ".join(parts[2:7]), "%a %b %d %H:%M:%S %Y")
        procs[pid] = {"ppid": ppid, "started": started, "command": parts[7]}
    return procs


def _arg(command, flag):
    """A flag's value from a ps command line. ps doesn't quote arguments, so a value with a
    space runs until the next flag or URL."""
    i = command.find(" " + flag + "=")
    if i == -1:
        return None
    rest = command[i + len(flag) + 2:]
    ends = [j for j in (rest.find(" --"), rest.find(" http://"), rest.find(" https://")) if j != -1]
    return rest[:min(ends)] if ends else rest


def _binary(command):
    for b in BROWSER_BINARIES:
        i = command.find(b)
        if i != -1 and (len(command) == i + len(b) or command[i + len(b)] == " "):
            return b
    return None


def is_automation_browser(command):
    if "--type=" in command:
        return False  # helper process, not the browser itself
    b = _binary(command)
    if not b:
        return False
    if b == "/Contents/MacOS/Google Chrome":
        udd = _arg(command, "--user-data-dir")
        if not udd or not Path(udd).expanduser().is_dir():
            return False  # unparseable: treat it as the user's own Chrome
        return Path(udd).expanduser().resolve() != tt.CHROME_DIR.resolve()
    return True


AUTOMATION_FLAGS = ("--remote-debugging-pipe", "--remote-debugging-port", "--enable-automation", "--headless")
AUTOMATION_DIRS = ("ms-playwright", "chrome-devtools-mcp", "puppeteer", "/tmp/", "/private/var/folders/")


def automation_signs(command, udd):
    """True when the command line shows a tool drove this browser. A Chromium or second-profile
    Chrome the user opened from the Dock also has launchd as its parent, so a parent of 1 alone
    does not make a browser an orphan."""
    if any(f in command for f in AUTOMATION_FLAGS):
        return True
    return bool(udd) and any(d in udd for d in AUTOMATION_DIRS)


def _cwd(pid):
    out = subprocess.run(["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
                         capture_output=True, text=True).stdout
    return next((ln[1:] for ln in out.splitlines() if ln.startswith("n")), None)


def _name(command):
    return os.path.basename(command.split()[0])


def _launcher(command):
    """A short readable name for the process that started the browser."""
    for word in ("playwright-mcp", "chrome-devtools-mcp", "@playwright/mcp", "puppeteer"):
        if word in command:
            return word
    words = command.split()
    script = next((w for w in words[1:] if w.endswith((".py", ".js", ".mjs", ".sh"))), None)
    return os.path.basename(script) if script else _name(command)


def last_page_load(udd):
    """When the browser last loaded a page: Chrome writes History on every navigation.
    Caches and Preferences are rewritten constantly, so they say nothing about use."""
    times = []
    for f in ("Default/History", "Default/History-journal"):
        p = Path(udd).expanduser() / f
        if p.exists():
            times.append(p.stat().st_mtime)
    return datetime.fromtimestamp(max(times)) if times else None


def _is_claude(command):
    words = command.split()
    return (os.path.basename(words[0]) == "claude"
            or (len(words) > 1 and os.path.basename(words[1]) == "claude")
            or "@anthropic-ai/claude-code" in command)


def _claude_ancestor(procs, pid):
    """The nearest Claude Code process at or above pid, or None."""
    while pid in procs and pid > 1:
        if _is_claude(procs[pid]["command"]):
            return pid
        pid = procs[pid]["ppid"]
    return None


def own_claude_pid(procs):
    return _claude_ancestor(procs, os.getpid())


def browsers(procs=None):
    procs = procs or processes()
    me = own_claude_pid(procs)
    found = []
    for pid, p in procs.items():
        if not is_automation_browser(p["command"]):
            continue
        udd = _arg(p["command"], "--user-data-dir")
        unowned = p["ppid"] == 1
        b = {"pid": pid, "started": p["started"], "user_data_dir": udd,
             "app": _binary(p["command"]).rsplit("/", 1)[1],
             "orphan": unowned and automation_signs(p["command"], udd), "unowned": unowned,
             "launcher": None, "owner_pid": None, "owner": None, "owner_cwd": None, "this_session": False}
        b["url"] = next((w for w in p["command"].split()[1:] if w.startswith(("http://", "https://"))), None)
        if not unowned:
            b["launcher"] = _launcher(procs[p["ppid"]]["command"]) if p["ppid"] in procs else None
            session = _claude_ancestor(procs, p["ppid"])
            owner = session or p["ppid"]
            b["owner_pid"] = owner
            b["owner"] = "Claude Code session" if session else b["launcher"]
            b["owner_cwd"] = _cwd(owner)
            b["this_session"] = owner == me
        b["last_page_load"] = last_page_load(b["user_data_dir"]) if b["user_data_dir"] else None
        found.append(b)
    found.sort(key=lambda b: (not b["orphan"], not b["unowned"], b["started"]))
    return found


def _fmt(dt):
    return dt.strftime("%Y-%m-%d %H:%M") if dt else "unknown"


def cmd_list(args):
    found = browsers()
    if not found:
        print("No automation browsers running.")
        return
    orphans = [b for b in found if b["orphan"]]
    loose = [b for b in found if b["unowned"] and not b["orphan"]]
    owned = [b for b in found if not b["unowned"]]
    for label, group in (("orphans (automation launcher has exited)", orphans),
                         ("no running owner and no automation flags (may be one the user opened)", loose)):
        _print_unowned(label, group)
    print(f"owned by a running process: {len(owned)}")
    for b in owned:
        mark = "  (this session)" if b["this_session"] else ""
        print(f'  PID {b["pid"]}  {b["app"]}  started {_fmt(b["started"])}  last page load {_fmt(b["last_page_load"])}{mark}')
        print(f'    owner: {b["owner"]} (PID {b["owner_pid"]}) in {b["owner_cwd"] or "unknown folder"}, via {b["launcher"]}')
        print(f'    profile: {b["user_data_dir"] or "(temporary)"}')


def _print_unowned(label, group):
    print(f"{label}: {len(group)}")
    for b in group:
        print(f'  PID {b["pid"]}  {b["app"]}  started {_fmt(b["started"])}  last page load {_fmt(b["last_page_load"])}')
        print(f'    profile: {b["user_data_dir"] or "(temporary)"}')
        if b["url"]:
            print(f'    opened on: {b["url"][:120]}')


def log(b, extra):
    tt.RUNS.mkdir(exist_ok=True)
    with (tt.RUNS / "actions.log").open("a") as fh:
        fh.write(f'{datetime.now():%Y-%m-%d %H:%M:%S}\tquit-browser\t{b["app"]}\t'
                 f'{b["user_data_dir"] or ""}\t{extra}\n')


def _alive(pid):
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError):
        return False  # gone, or the PID now belongs to someone else's process
    # An exited browser stays a zombie until its owner reaps it.
    stat = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout
    return bool(stat.strip()) and not stat.strip().startswith("Z")


def cmd_quit(args):
    found = {b["pid"]: b for b in browsers()}
    if args.orphans:
        targets = [b for b in found.values() if b["orphan"]]
    else:
        missing = [p for p in args.pids if p not in found]
        for p in missing:
            print(f"  skipped PID {p}: not a running automation browser (already gone, or not one)")
        targets = [found[p] for p in args.pids if p in found]
    if not targets:
        print("Nothing to quit.")
        return
    word = "dry run, would quit" if args.dry_run else "quit"
    done, stuck = [], []
    for b in targets:
        if args.dry_run:
            done.append(b)
            continue
        try:
            os.kill(b["pid"], signal.SIGTERM)
        except ProcessLookupError:
            pass  # exited on its own since the listing
        except PermissionError:
            print(f'  skipped PID {b["pid"]}: it now belongs to another user\'s process')
            continue
        for _ in range(30):
            time.sleep(0.5)
            if not _alive(b["pid"]):
                break
        if _alive(b["pid"]):
            stuck.append(b)
        else:
            log(b, "orphan" if b["orphan"] else "no owner" if b["unowned"]
                else f'owner {b["owner_cwd"] or b["owner_pid"]}')
            done.append(b)
    print(f"{word}: {len(done)}")
    for b in done:
        print(f'  PID {b["pid"]}  {b["app"]}  {b["user_data_dir"] or ""}')
    for b in stuck:
        print(f'  did not exit within 15 seconds, left running: PID {b["pid"]}  {b["user_data_dir"] or ""}')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["list", "quit"])
    ap.add_argument("pids", nargs="*", type=int)
    ap.add_argument("--orphans", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if args.command == "quit" and not args.pids and not args.orphans:
        raise SystemExit("Give PIDs or --orphans")
    if args.command == "quit" and args.pids and args.orphans:
        raise SystemExit("Give PIDs or --orphans, not both")
    {"list": cmd_list, "quit": cmd_quit}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
