#!/usr/bin/env python3
"""Replay every shell command the guard blocked in this Mac's Claude Code chats.

Reads ~/.claude/projects/**/*.jsonl, finds Bash calls a SimLease guard denied
("SimLease blocked ..."), and runs each command through two guards: the one
installed now (~/.claude/hooks/simlease_guard_claude.py) and this checkout's.
Prints how many each still blocks. Nothing leaves this Mac and nothing is
written; the chats stay out of the repository.

  scripts/guard-replay.py                     counts
  scripts/guard-replay.py --list still        commands this checkout still blocks
  scripts/guard-replay.py --list freed        commands this checkout now lets through
  scripts/guard-replay.py --since 2026-11-01  only blocks from that day on
  scripts/guard-replay.py --all --list new    every Bash command in the chats (not only
                                              blocked ones) that this checkout blocks and
                                              the installed guard lets through
"""
from __future__ import annotations

import argparse
import concurrent.futures
import glob
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NEW_WRAPPER = ROOT / "plugins" / "simlease" / "hooks" / "claude_guard.py"
NEW_GUARD = ROOT / "plugins" / "simlease" / "hooks" / "simlease_guard.py"
OLD_WRAPPER = Path.home() / ".claude" / "hooks" / "simlease_guard_claude.py"
OLD_GUARD = Path.home() / ".local" / "share" / "simlease" / "hooks" / "simlease_guard.py"
DENIED = "PreToolUse:Bash hook error: SimLease blocked"


def blocked_commands(projects: Path, since: str) -> dict[str, str]:
    """Each blocked command once, with the time it was first blocked."""
    found: dict[str, str] = {}
    for path in glob.glob(str(projects / "**" / "*.jsonl"), recursive=True):
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if DENIED not in text:
            continue
        uses: dict[str, tuple[str, str]] = {}
        denials: list[str] = []
        for line in text.splitlines():
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            content = (message.get("message") or {}).get("content")
            if not isinstance(content, list):
                continue
            for item in content:
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "tool_use" and item.get("name") == "Bash":
                    command = (item.get("input") or {}).get("command")
                    if isinstance(command, str):
                        uses[item.get("id")] = (command, message.get("timestamp") or "")
                elif item.get("type") == "tool_result":
                    result = item.get("content")
                    if isinstance(result, list):
                        result = " ".join(part.get("text", "") for part in result if isinstance(part, dict))
                    if str(result).startswith(DENIED):
                        denials.append(item.get("tool_use_id"))
        for tool_use_id in denials:
            if tool_use_id in uses:
                command, when = uses[tool_use_id]
                if when >= since and (command not in found or when < found[command]):
                    found[command] = when
    return found


# The guards only look at commands with one of these words.
LOOKS_LIKE_DEVICE = re.compile(
    r"simctl|xcodebuild|serve-sim|Simulator|flutter|simslim|\badb\b|emulator|qemu|killall|pkill",
    re.IGNORECASE,
)


def all_commands(projects: Path, since: str) -> dict[str, str]:
    """Every Bash command in the chats that could touch a device, once, with its first time."""
    found: dict[str, str] = {}
    for path in glob.glob(str(projects / "**" / "*.jsonl"), recursive=True):
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            if '"Bash"' not in line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue
            content = (message.get("message") or {}).get("content")
            if not isinstance(content, list):
                continue
            when = message.get("timestamp") or ""
            for item in content:
                if isinstance(item, dict) and item.get("type") == "tool_use" and item.get("name") == "Bash":
                    command = (item.get("input") or {}).get("command")
                    if (isinstance(command, str) and when >= since and LOOKS_LIKE_DEVICE.search(command)
                            and (command not in found or when < found[command])):
                        found[command] = when
    return found


def blocks(wrapper: Path, guard: Path, command: str, state: str) -> bool:
    event = {"hook_event_name": "PreToolUse", "cwd": state, "tool_name": "Bash", "tool_input": {"command": command}}
    environment = os.environ | {"SIMLEASE_GUARD_PATH": str(guard), "SIMLEASE_DIR": state}
    result = subprocess.run([sys.executable, str(wrapper)], input=json.dumps(event), text=True,
                            capture_output=True, env=environment, timeout=30)
    return '"deny"' in result.stdout


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--projects", default=str(Path.home() / ".claude" / "projects"))
    parser.add_argument("--since", default="", help="first day to include, YYYY-MM-DD")
    parser.add_argument("--list", choices=["still", "freed", "new"], help="print those commands")
    parser.add_argument("--all", action="store_true", help="every device-looking Bash command, not only blocked ones")
    parser.add_argument("--old-wrapper", default=str(OLD_WRAPPER))
    parser.add_argument("--old-guard", default=str(OLD_GUARD))
    options = parser.parse_args()

    commands = (all_commands if options.all else blocked_commands)(Path(options.projects), options.since)
    state = "/nonexistent-simlease-replay"  # no leases: the guard judges every command as unleased
    old_blocks = new_blocks = 0
    listed = []
    ordered = sorted(commands, key=commands.get)

    def judge(command: str) -> tuple[bool, bool]:
        return (blocks(Path(options.old_wrapper), Path(options.old_guard), command, state),
                blocks(NEW_WRAPPER, NEW_GUARD, command, state))

    # Each check starts two Python processes; run them side by side.
    with concurrent.futures.ThreadPoolExecutor(max_workers=os.cpu_count() or 4) as pool:
        verdicts = list(pool.map(judge, ordered))
    for command, (old, new) in zip(ordered, verdicts):
        old_blocks += old
        new_blocks += new
        if old and options.list == ("still" if new else "freed"):
            listed.append((commands[command], command))
        if new and not old and options.list == "new":
            listed.append((commands[command], command))
    what = "device-looking commands ran or were tried" if options.all else "commands were blocked"
    print(f"{len(commands)} distinct {what} in chats{' since ' + options.since if options.since else ''}.")
    print(f"The installed guard blocks {old_blocks} of them today; this checkout blocks {new_blocks}.")
    for when, command in listed:
        print(f"--- {when[:16]}\n{command[:600]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
