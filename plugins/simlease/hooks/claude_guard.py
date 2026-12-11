#!/usr/bin/env python3
"""Claude Code PreToolUse guard: Simulator and emulator work must hold a SimLease lease.

Installed by `scripts/install.sh --with-claude-hook` to
~/.claude/hooks/simlease_guard_claude.py. It loads the SimLease guard
(simlease_guard.py, the Codex hook, same hook JSON format) in this process and
lets it decide Bash commands and Simulator tools. It adds:
- `flutter run|drive|test|install|attach|logs|screenshot` aimed at an iOS
  Simulator UDID (8-4-4-4-12 hex) must run through `simlease exec`.
  Physical iPhone UDIDs pass.
- Tools other than Bash and Simulator tools (TaskStop reaches this hook) pass.
- A guard that fails, or runs out of time, blocks a command that could touch a
  device instead of letting it through. Every other command passes.
"""

from __future__ import annotations

import glob
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
from typing import Any

UPSTREAM_CANDIDATES = [
    *([os.environ["SIMLEASE_GUARD_PATH"]] if os.environ.get("SIMLEASE_GUARD_PATH") else []),
    os.path.expanduser("~/.local/share/simlease/hooks/simlease_guard.py"),
    *sorted(
        glob.glob(os.path.expanduser("~/.codex/plugins/cache/simlease/simlease/*/hooks/simlease_guard.py")),
        reverse=True,
    ),
]

SIM_UDID = r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}"
FLUTTER_ON_SIMULATOR = re.compile(
    r"\bflutter\s+(?:run|drive|test|install|attach|logs|screenshot)\b[^\n;&|]*?"
    r"(?:-d|--device-id)(?:\s+|=)[\"']?" + SIM_UDID
)
SIMLEASE_EXEC = re.compile(r"(?:^|[\s/'\"(])(?:simlease|scripts/simlease)\s+exec\s+--token\b")
READ_ONLY_SIMCTL = re.compile(r"\bxcrun\s+simctl\s+(?:list|help)\b")
# A backslash at the end of a line continues the command on the next line.
LINE_CONTINUATION = re.compile(r"(?<!\\)((?:\\\\)*)\\\n")
# Cheap first look: only commands that could touch a device go to the guard.
LOOKS_LIKE_DEVICE = re.compile(
    r"simctl|xcodebuild|serve-sim|Simulator|flutter|simslim|\badb\b|emulator|qemu|killall|pkill",
    re.IGNORECASE,
)
# The MCP half of the settings.json matcher. Only these tools need a lease.
SIMULATOR_TOOL = re.compile(r"[Xx]code|[Ss]imulator|serve[_-]sim")
# Claude Code gives the hook 5 s by default and lets the command through when
# the hook runs out, so the guard answers (or blocks) well before that.
DEADLINE_SECONDS = float(os.environ.get("SIMLEASE_GUARD_DEADLINE", "3"))

FLUTTER_REASON = (
    "SimLease blocked a flutter command aimed at an iOS Simulator. Lease one first: "
    "`simlease acquire --owner <task-id> --wait 600 --boot-if-needed --token-file <file>`, then run "
    "`simlease exec --token-file <file> -- sh -c 'flutter ... -d \"$SIMULATOR_UDID\"'`, and "
    "`simlease release --token-file <file>` when done."
)
NOT_FOUND_REASON = (
    "SimLease guard not found (simlease_guard.py), so it blocked this device command. "
    "Install it: `~/dev/pet/simlease/scripts/install.sh --with-claude-hook`."
)


class GuardTimeout(Exception):
    pass


def emit(decision: str, reason: str) -> None:
    out = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                  "permissionDecisionReason": reason}}
    if decision == "deny":
        out["systemMessage"] = reason
    print(json.dumps(out))


def load_upstream() -> Any:
    path = next((p for p in UPSTREAM_CANDIDATES if os.path.isfile(p)), None)
    if path is None:
        return None
    spec = importlib.util.spec_from_file_location("simlease_guard_upstream", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.guard_path = path
    return module


def upstream_by_process(path: str, event: dict) -> str | None:
    """An older guard (SimLease 0.3.1 and before) runs as its own process."""
    result = subprocess.run([sys.executable, path], input=json.dumps(event), text=True,
                            capture_output=True, timeout=max(DEADLINE_SECONDS - 0.5, 1))
    if not result.stdout.strip():
        return None
    decision = json.loads(result.stdout).get("hookSpecificOutput", {})
    if decision.get("permissionDecision") == "deny":
        return str(decision.get("permissionDecisionReason") or "SimLease blocked this command.")
    return None


def bash_reason(command: str, event: dict) -> str | None:
    upstream = load_upstream()
    if upstream is None:
        return NOT_FOUND_REASON
    if hasattr(upstream, "read_command"):
        view = upstream.read_command(command)
        # A kill pattern (`pkill -f "flutter run -d <UDID>"`) names a command, it doesn't run one.
        # Each command needs its own lease: one `simlease exec` in the call doesn't cover the rest.
        runs = "\n".join(line.text for line in view.lines
                         if line.tool not in ("pkill", "killall", "kill") and not getattr(line, "leased", False))
        if not (view.raw and view.uses_lease) and FLUTTER_ON_SIMULATOR.search(runs):
            return FLUTTER_REASON
        return upstream.bash_reason(command)
    # An older guard reads the raw text.
    joined = LINE_CONTINUATION.sub(r"\1", command)
    if not SIMLEASE_EXEC.search(joined) and FLUTTER_ON_SIMULATOR.search(joined):
        return FLUTTER_REASON
    stripped = READ_ONLY_SIMCTL.sub("simctl-read-only", joined)
    tool_input = event.get("tool_input") if isinstance(event.get("tool_input"), dict) else {}
    return upstream_by_process(upstream.guard_path, {**event, "tool_input": {**tool_input, "command": stripped}})


def tool_reason(event: dict) -> str | None:
    tool_input = event.get("tool_input")
    if isinstance(tool_input, dict):
        # Claude's own iOS Simulator tool names the device as `device`/`udid`;
        # the guard looks for `udid`-style keys.
        device = tool_input.get("device")
        if isinstance(device, str) and re.fullmatch(SIM_UDID, device) and "udid" not in tool_input:
            event = {**event, "tool_input": {**tool_input, "udid": device}}
    upstream = load_upstream()
    if upstream is None:
        return NOT_FOUND_REASON
    if hasattr(upstream, "evaluate"):
        return upstream.evaluate(event)
    return upstream_by_process(upstream.guard_path, event)


def command_of(event: dict) -> str:
    tool_input = event.get("tool_input")
    if isinstance(tool_input, dict) and isinstance(tool_input.get("command"), str):
        return tool_input["command"]
    return ""


def needs_a_look(event: dict) -> bool:
    """Whether the guard must judge this call; everything else passes untouched."""
    tool_name = str(event.get("tool_name", ""))
    if tool_name == "Bash":
        return bool(LOOKS_LIKE_DEVICE.search(command_of(event)))
    # Anything else that reaches this hook (TaskStop does) names no simulator.
    return bool(SIMULATOR_TOOL.search(tool_name))


def decide(event: dict) -> str | None:
    if str(event.get("tool_name", "")) == "Bash":
        return bash_reason(command_of(event), event)
    return tool_reason(event)


def start_deadline() -> None:
    if DEADLINE_SECONDS > 0 and hasattr(signal, "SIGALRM"):
        def on_deadline(_signum: int, _frame: Any) -> None:
            raise GuardTimeout()
        signal.signal(signal.SIGALRM, on_deadline)
        signal.setitimer(signal.ITIMER_REAL, DEADLINE_SECONDS)


def main() -> int:
    try:
        event = json.loads(sys.stdin.read())
    except json.JSONDecodeError:
        return 0
    if not isinstance(event, dict) or not needs_a_look(event):
        return 0
    try:
        start_deadline()
        reason = decide(event)
    except BaseException as error:  # noqa: BLE001 - a guard that fails must block, not allow
        if isinstance(error, KeyboardInterrupt):
            return 0
        what = "took too long" if isinstance(error, (GuardTimeout, subprocess.TimeoutExpired)) else (
            f"failed ({type(error).__name__}: {error})")
        reason = (f"SimLease guard {what}, so it blocked this device command to be safe. "
                  "Run it again; if this repeats, report it with the command.")
    finally:
        if hasattr(signal, "SIGALRM"):
            signal.setitimer(signal.ITIMER_REAL, 0)
    if reason:
        emit("deny", reason)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
