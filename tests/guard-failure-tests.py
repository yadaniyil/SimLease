#!/usr/bin/env python3
"""A guard that fails or runs out of time blocks device commands and lets the rest through."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOOKS = ROOT / "plugins" / "simlease" / "hooks"
GUARD = HOOKS / "simlease_guard.py"
WRAPPER = HOOKS / "claude_guard.py"
SIM = "11111111-2222-3333-4444-555555555555"
DEVICE_COMMAND = "xcrun simctl list devices; adb devices"  # passes when the guard works
PLAIN_COMMAND = "git status"

# Runs the Codex guard with read_command replaced by a broken or slow one.
PATCHED_GUARD = """
import importlib.util, sys, time
spec = importlib.util.spec_from_file_location("simlease_guard", sys.argv[1])
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)
def broken(command):
    raise RuntimeError("broken on purpose")
def slow(command):
    time.sleep(5)
guard.read_command = broken if sys.argv[2] == "broken" else slow
sys.exit(guard.main())
"""
# An older guard (no read_command): the wrapper runs it as a process.
OLD_GUARD = """
import json, sys
def main():
    event = json.load(sys.stdin)
    if " boot " in event["tool_input"].get("command", ""):
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": "old guard said no"}}))
if __name__ == "__main__":
    main()
"""


def event(command: str, tool_name: str = "Bash") -> str:
    tool_input = {"command": command} if tool_name == "Bash" else {"udid": SIM}
    return json.dumps({"hook_event_name": "PreToolUse", "cwd": "/tmp", "tool_name": tool_name, "tool_input": tool_input})


def reason(arguments: list[str], payload: str, environment: dict) -> str:
    result = subprocess.run([sys.executable, *arguments], input=payload, text=True, capture_output=True,
                            check=True, env=environment, timeout=30)
    if not result.stdout.strip():
        return ""
    return json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"]


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="simlease-guard-failure.") as home:
        base = os.environ | {"HOME": home, "SIMLEASE_DIR": home}
        patched = Path(home) / "patched.py"
        patched.write_text(PATCHED_GUARD)

        # The Codex guard: a failure blocks a device command; other commands pass.
        broken = ["-c", PATCHED_GUARD, str(GUARD), "broken"]
        assert "failed (RuntimeError: broken on purpose)" in reason(broken, event(DEVICE_COMMAND), base)
        assert reason(broken, event(PLAIN_COMMAND), base) == ""
        slow = ["-c", PATCHED_GUARD, str(GUARD), "slow"]
        quick = base | {"SIMLEASE_GUARD_DEADLINE": "0.3"}
        assert "took too long" in reason(slow, event(DEVICE_COMMAND), quick)

        # The Claude Code wrapper with a guard that can't load.
        bad = Path(home) / "bad_guard.py"
        bad.write_text("raise RuntimeError('cannot load')\n")
        environment = base | {"SIMLEASE_GUARD_PATH": str(bad)}
        assert "failed (RuntimeError: cannot load)" in reason([str(WRAPPER)], event(DEVICE_COMMAND), environment)
        assert "failed" in reason([str(WRAPPER)], event("", "mcp__ios-simulator__tap"), environment)
        assert reason([str(WRAPPER)], event(PLAIN_COMMAND), environment) == ""
        assert reason([str(WRAPPER)], json.dumps({"tool_name": "TaskStop", "tool_input": {}}), environment) == ""

        # ... with a guard that hangs.
        hang = Path(home) / "hang_guard.py"
        hang.write_text("import time\ntime.sleep(5)\n")
        environment = base | {"SIMLEASE_GUARD_PATH": str(hang), "SIMLEASE_GUARD_DEADLINE": "0.3"}
        assert "took too long" in reason([str(WRAPPER)], event(DEVICE_COMMAND), environment)

        # ... with no guard installed at all.
        environment = base | {"SIMLEASE_GUARD_PATH": str(Path(home) / "missing.py")}
        assert "not found" in reason([str(WRAPPER)], event(DEVICE_COMMAND), environment)
        assert reason([str(WRAPPER)], event(PLAIN_COMMAND), environment) == ""

        # ... with an older guard that only runs as a process.
        old = Path(home) / "old_guard.py"
        old.write_text(OLD_GUARD)
        environment = base | {"SIMLEASE_GUARD_PATH": str(old)}
        assert reason([str(WRAPPER)], event(f"xcrun simctl boot {SIM}"), environment) == "old guard said no"
        assert reason([str(WRAPPER)], event("xcrun simctl list devices"), environment) == ""
        assert "flutter command" in reason([str(WRAPPER)], event(f"flutter run -d {SIM}"), environment)

        # The working guard answers fast enough to stay far inside Claude Code's 5 s.
        environment = base | {"SIMLEASE_GUARD_PATH": str(GUARD)}
        heredoc = "cat > a.sh <<'EOF'\n" + "xcrun simctl io \"$U\" screenshot a.png\n" * 2000 + "EOF"
        assert reason([str(WRAPPER)], event(heredoc), environment) == ""
    print("Guard failure tests passed")


if __name__ == "__main__":
    main()
