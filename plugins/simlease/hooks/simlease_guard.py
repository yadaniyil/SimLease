#!/usr/bin/env python3
"""Codex PreToolUse guard for Simulator operations."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path
from typing import Any


# A Simulator UDID is 8-4-4-4-12 hex. A physical device's is 8-16 hex or 40 hex,
# so `xcodebuild -destination id=<physical UDID>` needs no lease. An id the guard
# can't read (`id=$UDID`, `id=$(...)`) still counts as a Simulator.
SIMULATOR_UDID = r"[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}\b"
SHELL_SIMULATOR_PATTERN = re.compile(
    r"(?:\bxcrun\s+simctl\b|\bxcodebuild\b[^\n]*(?:iphonesimulator|platform\s*=\s*iOS\s+Simulator|"
    r"-destination\s+[^\n]*\bid\s*=\s*[\"'\\]*(?:" + SIMULATOR_UDID + r"|[$`]))"
    r"|\bserve-sim\b|\bopen\s+(?:-[^\s]+\s+)*-a\s+Simulator\b)",
    re.IGNORECASE,
)
# A backslash at the end of a line continues the command on the next line, so
# the guard reads both as one line. An escaped backslash (`\\`) ends the line.
LINE_CONTINUATION = re.compile(r"(?<!\\)((?:\\\\)*)\\\n")
# simctl's global options come before the subcommand: `simctl --set testing list`,
# `simctl --set "my set" delete all`, `simctl --profiles=<path> ...`. Each takes a value.
SIMCTL_OPTION_VALUE = r"(?:\"[^\"]*\"|'[^']*'|\\.|[^\s;&|()\"'\\])+"
SIMCTL_GLOBAL_OPTIONS = (
    r"(?:\s+--(?:set|profiles)(?:=" + SIMCTL_OPTION_VALUE + r"|\s+" + SIMCTL_OPTION_VALUE + r"))*"
)
# simctl calls that only read state need no lease: list, help, runtime list,
# `io` alone (its help), and, aimed at a named UDID (not `booted`), listapps,
# appinfo, getenv and get_app_container.
READ_ONLY_SIMCTL_PATTERN = re.compile(
    r"\bxcrun\s+simctl" + SIMCTL_GLOBAL_OPTIONS
    + r"\s+(?:list|help|runtime\s+(?:match\s+)?list|io(?:\s+help)?\s*$"
    r"|(?:listapps|appinfo|getenv|get_app_container)\b(?![^\n]*\bbooted\b))(?![\w-])",
    re.IGNORECASE | re.MULTILINE,
)
# xcodebuild that only prints information, or builds for the Simulator SDK
# without a Simulator (`generic/platform=iOS Simulator`, or `-sdk
# iphonesimulator` and no destination, for anything but tests), needs no lease.
XCODEBUILD_INFO = re.compile(
    r"(?:^|\s)-(?:showBuildSettings|showsdks|list|version|showdestinations|showTestPlans|help|usage|license)\b"
)
GENERIC_SIMULATOR_DESTINATION = re.compile(r"generic/platform\s*=\s*iOS\s+Simulator", re.IGNORECASE)
SIMULATOR_SDK = re.compile(r"iphonesimulator", re.IGNORECASE)
XCODEBUILD_TEST_ACTION = re.compile(r"(?:^|\s)(?:test|test-without-building)(?=\s|$)")
# A command run with only --help prints help and touches nothing.
HELP_OPTION = re.compile(r"(?:^|\s)(?:--help|-help)(?=\s|$)")
SIMLEASE_EXEC_PATTERN = re.compile(r"(?:^|[\s/'\"(])(?:simlease|scripts/simlease)\s+exec\s+--token\b")
# Read-only text searches may name device commands in their arguments, as in
# `grep -rn "xcrun simctl" .`. The command reader below drops their arguments,
# unless an option makes the search run another program: rg --pre and
# --hostname-bin, ag --pager, git grep -O/--open-files-in-pager.
SEARCH_RUNS_A_PROGRAM = re.compile(
    r"(?:^|\s)(?:--pre\b|--hostname-bin\b|--pager\b|--open-files-in-pager\b|-[A-Za-z]*O)"
)
# simslim commands that change a device. The read-only ones pass: list,
# profiles, status, verify, doctor, measure, size, top, disk-plan,
# disk-categories, version, and profile (it only writes a local JSON file).
SIMSLIM_CHANGES = (
    "on", "off", "watch", "clone", "repair-clone", "erase", "delete", "disk-clean", "boot", "shutdown", "rename",
)
SIMSLIM_CHANGE_PATTERN = re.compile(
    # simslim by name or path, quoted, or from $(which simslim) or `which simslim`
    r"\bsimslim[\"'`)}]*"
    # global options before the command (--set testing, --boot-timeout=15m)
    r"(?:\s+-{1,2}\w[\w-]*(?:=[^\s;&|()]*|\s+(?:\"[^\"]*\"|'[^']*'|[^\s;&|()\"'-][^\s;&|()]*))?)*"
    r"\s+[\"']?(" + "|".join(SIMSLIM_CHANGES) + r")(?![\w-])",
    re.IGNORECASE,
)
SIMSLIM_PROFILE_REASON = (
    "slimming persists on the device, and SimLease keeps every leased Simulator on one shared "
    "profile. Need more services? `simlease acquire --keep-services <categories> ...`."
)
SIMSLIM_REASONS = {
    "on": SIMSLIM_PROFILE_REASON,
    "off": SIMSLIM_PROFILE_REASON,
    "watch": "it slims every Simulator as it boots, including pinned ones and other agents' leased "
    "ones, and runs until Ctrl-C.",
    "repair-clone": "it can keep another agent's source Simulator shut down.",
}
SIMSLIM_OTHER_REASON = (
    "it changes, boots or stops a Simulator another agent may hold. SimLease boots, slims and "
    "shuts down leased Simulators itself."
)
SIMSLIM_READ_ONLY_HINT = (
    "Read-only simslim commands are fine: list, profiles, status, verify, doctor, measure, size, "
    "top --json, disk-plan. To check features, run "
    "`simslim doctor \"$SIMULATOR_UDID\" --requires <features>` inside `simlease exec`."
)
# Android: booting an emulator, adb aimed at an emulator, and adb device
# commands with no target (they hit whichever device answers, often another
# agent's). Physical devices named with `adb -s <serial>` pass.
ANDROID_DEVICE_PATTERN = re.compile(
    r"(?:(?:^|[\s;&|(/'\"])emulator\s+(?:-avd\b|@)"
    r"|\badb(?![\w.-])[^\n;&|]*?(?:-s\s+['\"]?emulator-\d+|\s-e\b)"
    r"|\bflutter\s+(?:run|drive|install|test|attach)\b[^\n;&|]*?-d\s+['\"]?emulator-\d+"
    r"|\badb\s+(?:shell|install|install-multiple|uninstall|push|pull|logcat|emu|reboot|root|unroot"
    r"|exec-out|exec-in|forward|reverse|wait-for-device|bugreport|remount)\b)"
)
# Commands that break devices other agents hold, even from inside a lease.
SHARED_DEVICE_HAZARDS = (
    (
        re.compile(
            r"\bsimctl" + SIMCTL_GLOBAL_OPTIONS + r"\s+[\"']?(?:shutdown|erase|delete)[\"']?\s+[\"']?all\b"
        ),
        "SimLease blocked `simctl ... all`: it hits every agent's Simulator (with `--set testing`, every "
        "agent's running test clones). Name your leased UDID. `simlease sweep-clones` deletes leftover "
        "test clones safely.",
    ),
    (
        re.compile(
            r"\bsimctl" + SIMCTL_GLOBAL_OPTIONS
            + r"\s+(?!list\b|help\b|--(?:set|profiles)\b)[\w-]+\b[^\n;&|]*\bbooted\b"
        ),
        "SimLease blocked `simctl ... booted`: with several Simulators booted it picks any of them. "
        "Use the leased UDID (`$SIMULATOR_UDID` inside `simlease exec`).",
    ),
    (
        SIMSLIM_CHANGE_PATTERN,
        lambda match: simslim_reason(match.group(1).lower()),
    ),
    (
        re.compile(r"\bkillall\b[^\n;&|]*\b(?:Simulator|qemu[\w-]*|emulator)\b"),
        "SimLease blocked `killall`: it stops every agent's Simulators or emulators. "
        "Release your lease instead (`simlease release`).",
    ),
    (
        re.compile(r"\bpkill\b(?![^\n;&|]*(?:-port\s+\d+|emulator-\d+|[0-9A-F]{8}-[0-9A-F]{4}))"
                   r"[^\n;&|]*\b(?:Simulator|CoreSimulator|qemu[\w-]*|emulator)\b"),
        "SimLease blocked a `pkill` that matches every Simulator or emulator. Name your own "
        "port or serial, or release your lease instead.",
    ),
    (
        re.compile(r"\badb\b[^\n;&|]*\bkill-server\b"),
        "SimLease blocked `adb kill-server`: it cuts every agent's device connection.",
    ),
)
READ_ONLY_MCP_PATTERN = re.compile(r"(?:list|status|available|devices|doctor|diagnostic)", re.IGNORECASE)
SIMULATOR_ID_KEYS = {"simulatorid", "simulator_id", "udid", "deviceid", "device_id"}


# Cheap first look: a command with none of these words can't touch a device.
LOOKS_LIKE_DEVICE = re.compile(
    r"simctl|xcodebuild|serve-sim|Simulator|flutter|simslim|\badb\b|emulator|qemu|killall|pkill",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Reading a shell command the way the shell does.
#
# Matching the patterns against the raw text blocked many commands that only
# mentioned a device: a note after `#`, a commit message, a heredoc that writes
# a file, a file name, a `|` inside quotes. The guard now splits the command
# into the simple commands the shell would run, and keeps for matching only
# those that could touch a device:
# - comments, heredoc bodies and redirection targets (file names) are dropped;
# - the arguments of commands that only read or write text or files (echo, cat,
#   git, grep, sed, python3, ...) are dropped;
# - `sh -c '...'`, `eval`, `ssh host '...'`, `xargs`, `find -exec`, `env`,
#   `sudo`, `timeout` and the like are looked inside, and so are `$(...)`,
#   backticks and <(...) wherever they appear, since the shell runs them;
# - a heredoc or here-string fed to a shell is read as commands;
# - `simlease exec ... -- COMMAND` marks COMMAND as running inside a lease.
# A command the reader can't read (an open quote) is matched raw, as before.
# Scripts (a script file, python3 -c, a python heredoc) stay out of view.


class Unreadable(Exception):
    """The command has an open quote or parenthesis."""


SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish"}
SEARCH_COMMANDS = {"grep", "egrep", "fgrep", "rg", "ag", "ack"}
# Commands whose arguments are text, patterns or file names, never a command
# that runs. Interpreters are here too: their code is a script the guard can't
# read, like a script file.
TEXT_COMMANDS = {
    "echo", "printf", "cat", "tac", "tee", "head", "tail", "less", "more", "bat", "wc", "sort", "uniq",
    "cut", "tr", "sed", "gsed", "awk", "gawk", "nawk", "jq", "yq", "column", "paste", "join", "fold",
    "nl", "rev", "fmt", "iconv", "ls", "tree", "stat", "file", "du", "df", "mkdir", "rmdir", "touch",
    "cp", "mv", "rm", "ln", "chmod", "chown", "chgrp", "rsync", "scp", "ditto", "diff", "cmp", "comm",
    "patch", "basename", "dirname", "realpath", "readlink", "pwd", "cd", "pushd", "popd", "dirs", "test",
    "[", "[[", "true", "false", ":", "export", "local", "declare", "typeset", "readonly", "read", "set",
    "unset", "shift", "return", "exit", "break", "continue", "trap", "wait", "sleep", "alias", "unalias",
    "type", "hash", "history", "which", "whereis", "whence", "date", "cal", "printenv", "id", "whoami",
    "hostname", "uname", "sw_vers", "sysctl", "vm_stat", "uptime", "ps", "pgrep", "lsof", "top", "log",
    "git", "gh", "glab", "curl", "wget", "python", "python3", "node", "ruby", "perl", "php", "plutil",
    "defaults", "plistbuddy", "md5", "shasum", "sha256sum", "base64", "xxd", "hexdump", "od", "strings",
    "zip", "unzip", "tar", "gzip", "gunzip", "xz", "pbcopy", "pbpaste", "say", "mdfind", "mdls", "xattr",
    "sqlite3", "mktemp", "seq", "nproc", "launchctl", "wait-for", "remind", "transcribe", "man",
    "code", "cursor", "source", ".", "for", "select", "case", "function",
}
# Words that start or end a compound command; the command after them is read.
KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "}", "fi", "done", "esac", "coproc"}
# Commands that run the rest of their arguments as a command, with the options
# of each that take a value.
WRAPPERS: dict[str, set[str]] = {
    "env": {"-u", "--unset", "-C", "--chdir", "-P", "-S", "--split-string"},
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-U", "-T", "--user", "--group", "--host",
             "--prompt", "--chdir", "--close-from", "--role", "--type", "--other-user", "--command-timeout"},
    "doas": {"-u", "-C"},
    "nohup": set(), "time": set(), "builtin": set(), "noglob": set(), "unbuffer": set(), "chronic": set(),
    "command": set(), "exec": {"-a"}, "nice": {"-n"}, "caffeinate": {"-t", "-w"},
    "timeout": {"-s", "--signal", "-k", "--kill-after"}, "gtimeout": {"-s", "--signal", "-k", "--kill-after"},
    "xargs": {"-I", "-J", "-L", "-n", "-P", "-s", "-d", "-E", "-R", "-S", "-a", "--max-args", "--max-procs",
              "--delimiter", "--arg-file", "--replace", "--max-lines", "--eof"},
    "stdbuf": {"-i", "-o", "-e"}, "arch": {"-arch"}, "watch": {"-n", "--interval"},
    "taskpolicy": {"-c", "-d", "-g", "-t", "-l"}, "sandbox-exec": {"-f", "-n", "-p", "-D"},
    "script": {"-F", "-t"},
}
SSH_VALUE_OPTIONS = set("bcDEeFIiJLlmOopQRSWwB")
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\[[^\]]*\])?\+?=")
OPERATORS = ("&&", "||", ";;&", ";;", ";&", "|&", "&>>", "&>", "<<<", "<<-", "<<", ">>", ">|", "<>", "<&",
             ">&", ";", "&", "|", "(", ")", "<", ">")
REDIRECTIONS = {"&>>", "&>", "<<<", "<<-", "<<", ">>", ">|", "<>", "<&", ">&", "<", ">"}
WORD_END = set(" \t\n;&|()<>")
HEREDOC_START = re.compile(r"<<(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|\\?([^\s;&|()<>'\"]+))")
MAX_DEPTH = 8


def _skip_double_quoted(source: str, index: int) -> int:
    """Index just past the `"` that closes the string starting at index."""
    while index < len(source):
        char = source[index]
        if char == "\\":
            index += 2
        elif char == '"':
            return index + 1
        elif source.startswith("$(", index):
            index = _closing_paren(source, index + 2)[1]
        elif char == "`":
            index = _closing_backtick(source, index + 1)[1]
        else:
            index += 1
    raise Unreadable


def _closing_backtick(source: str, index: int) -> tuple[str, int]:
    end = index
    while end < len(source):
        if source[end] == "\\":
            end += 2
        elif source[end] == "`":
            return source[index:end].replace("\\`", "`"), end + 1
        else:
            end += 1
    raise Unreadable


def _skip_heredoc_bodies(source: str, index: int, pending: list[tuple[str, bool]]) -> int:
    for delimiter, strip_tabs in pending:
        while index < len(source):
            newline = source.find("\n", index)
            line = source[index:] if newline < 0 else source[index:newline]
            index = len(source) if newline < 0 else newline + 1
            if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                break
    return index


def _closing_paren(source: str, index: int) -> tuple[str, int]:
    """The text of `$(...)` or `<(...)` that starts at index, and the index past its `)`."""
    depth = 1
    position = index
    pending: list[tuple[str, bool]] = []
    while position < len(source):
        char = source[position]
        if char == "\\":
            position += 2
        elif char == "'":
            end = source.find("'", position + 1)
            if end < 0:
                raise Unreadable
            position = end + 1
        elif char == '"':
            position = _skip_double_quoted(source, position + 1)
        elif char == "`":
            position = _closing_backtick(source, position + 1)[1]
        elif char == "#" and (position == index or source[position - 1] in " \t\n;&|("):
            newline = source.find("\n", position)
            position = len(source) if newline < 0 else newline
        elif source.startswith("<<", position) and not source.startswith("<<<", position):
            match = HEREDOC_START.match(source, position)
            if match:
                delimiter = next(group for group in match.groups()[1:] if group is not None)
                pending.append((delimiter, match.group(1) == "-"))
                position = match.end()
            else:
                position += 2
        elif char == "\n" and pending:
            position = _skip_heredoc_bodies(source, position + 1, pending)
            pending = []
        elif char == "(":
            depth += 1
            position += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return source[index:position], position + 1
            position += 1
        else:
            position += 1
    raise Unreadable


def _closing_brace(source: str, index: int) -> int:
    depth = 1
    while index < len(source):
        char = source[index]
        if char == "\\":
            index += 2
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    raise Unreadable


def substitutions_in_text(text: str) -> list[str]:
    """`$(...)` and backtick commands in text the shell expands, such as an unquoted heredoc."""
    found = []
    index = 0
    try:
        while index < len(text):
            if text[index] == "\\":
                index += 2
            elif text.startswith("$(", index):
                inner, index = _closing_paren(text, index + 2)
                found.append(inner)
            elif text[index] == "`":
                inner, index = _closing_backtick(text, index + 1)
                found.append(inner)
            else:
                index += 1
    except Unreadable:
        pass  # The shell refuses such a heredoc, so nothing in it runs.
    return found


class _Word:
    __slots__ = ("parts", "quoted", "subs")

    def __init__(self) -> None:
        self.parts: list[str] = []
        self.quoted = False
        self.subs: list[str] = []

    @property
    def text(self) -> str:
        return "".join(self.parts)


class _Lexer:
    def __init__(self, source: str) -> None:
        self.source = source
        self.index = 0
        self.pending: list[dict] = []  # heredocs whose body starts after the next newline

    def next(self) -> tuple[str, Any] | None:
        source = self.source
        while self.index < len(source):
            char = source[self.index]
            if char in " \t":
                self.index += 1
            elif source.startswith("\\\n", self.index):
                self.index += 2
            elif char == "#":
                newline = source.find("\n", self.index)
                self.index = len(source) if newline < 0 else newline
            elif char == "\n":
                self.index += 1
                self._read_heredocs()
                return ("newline", "\n")
            else:
                break
        else:
            self._read_heredocs()
            return None
        if source.startswith(("<(", ">("), self.index):
            return ("word", self._word())
        for operator in OPERATORS:
            if source.startswith(operator, self.index):
                self.index += len(operator)
                return ("op", operator)
        word = self._word()
        # `2>&1`, `2>/dev/null`: the number is the redirected descriptor.
        if not word.quoted and word.text.isdigit() and source.startswith(("<", ">"), self.index):
            return self.next()
        return ("word", word)

    def _read_heredocs(self) -> None:
        source = self.source
        for heredoc in self.pending:
            lines = []
            while self.index < len(source):
                newline = source.find("\n", self.index)
                line = source[self.index:] if newline < 0 else source[self.index:newline]
                self.index = len(source) if newline < 0 else newline + 1
                if (line.lstrip("\t") if heredoc["strip"] else line) == heredoc["delimiter"]:
                    break
                lines.append(line)
            heredoc["body"] = "\n".join(lines)
        self.pending = []

    def _word(self) -> _Word:
        source = self.source
        word = _Word()
        while self.index < len(source):
            char = source[self.index]
            if char in "<>" and source.startswith("(", self.index + 1) and not word.parts:
                inner, end = _closing_paren(source, self.index + 2)
                word.subs.append(inner)
                word.parts.append(source[self.index:end])
                self.index = end
            elif char in WORD_END:
                break
            elif char == "\\":
                if source.startswith("\\\n", self.index):
                    self.index += 2
                    continue
                word.parts.append(source[self.index + 1:self.index + 2])
                word.quoted = True
                self.index += 2
            elif char == "'":
                end = source.find("'", self.index + 1)
                if end < 0:
                    raise Unreadable
                word.parts.append(source[self.index + 1:end])
                word.quoted = True
                self.index = end + 1
            elif char == '"':
                self.index = self._double_quoted(word, self.index + 1)
                word.quoted = True
            elif source.startswith("$'", self.index):
                end = self.index + 2
                while end < len(source) and source[end] != "'":
                    end += 2 if source[end] == "\\" else 1
                if end >= len(source):
                    raise Unreadable
                word.parts.append(source[self.index + 2:end])
                word.quoted = True
                self.index = end + 1
            elif source.startswith('$"', self.index):
                self.index += 1
            elif source.startswith("$(", self.index):
                inner, end = _closing_paren(source, self.index + 2)
                word.subs.append(inner)
                word.parts.append(source[self.index:end])
                self.index = end
            elif source.startswith("${", self.index):
                end = _closing_brace(source, self.index + 2)
                word.parts.append(source[self.index:end])
                self.index = end
            elif char == "`":
                inner, end = _closing_backtick(source, self.index + 1)
                word.subs.append(inner)
                word.parts.append(source[self.index:end])
                self.index = end
            else:
                word.parts.append(char)
                self.index += 1
        return word

    def _double_quoted(self, word: _Word, index: int) -> int:
        source = self.source
        while index < len(source):
            char = source[index]
            if char == '"':
                return index + 1
            if char == "\\" and index + 1 < len(source):
                following = source[index + 1]
                if following in '"\\$`':
                    word.parts.append(following)
                elif following != "\n":
                    word.parts.append(source[index:index + 2])
                index += 2
            elif source.startswith("$(", index):
                inner, end = _closing_paren(source, index + 2)
                word.subs.append(inner)
                word.parts.append(source[index:end])
                index = end
            elif source.startswith("${", index):
                end = _closing_brace(source, index + 2)
                word.parts.append(source[index:end])
                index = end
            elif char == "`":
                inner, end = _closing_backtick(source, index + 1)
                word.subs.append(inner)
                word.parts.append(source[index:end])
                index = end
            else:
                word.parts.append(char)
                index += 1
        raise Unreadable


class _Simple:
    """One simple command: its words, the files it redirects to and the text it reads from stdin."""

    def __init__(self, pipeline: int) -> None:
        self.pipeline = pipeline
        self.words: list[_Word] = []
        self.targets: list[_Word] = []
        self.heredocs: list[dict] = []
        self.herestrings: list[_Word] = []

    def __bool__(self) -> bool:
        return bool(self.words or self.targets or self.heredocs or self.herestrings)


def _simple_commands(source: str) -> list[_Simple]:
    lexer = _Lexer(source)
    commands: list[_Simple] = []
    pipeline = 0
    current = _Simple(pipeline)
    expect = ""
    strip_tabs = False
    while True:
        token = lexer.next()
        if token is None:
            break
        kind, value = token
        if kind == "word":
            if expect == "target":
                current.targets.append(value)
            elif expect == "heredoc":
                heredoc = {"delimiter": value.text, "strip": strip_tabs, "quoted": value.quoted, "body": ""}
                current.heredocs.append(heredoc)
                lexer.pending.append(heredoc)
            elif expect == "herestring":
                current.herestrings.append(value)
            else:
                current.words.append(value)
            expect = ""
        elif kind == "newline" or value not in REDIRECTIONS:
            expect = ""
            if current:
                commands.append(current)
            if value not in ("|", "|&"):
                pipeline += 1
            current = _Simple(pipeline)
        elif value in ("<<", "<<-"):
            expect, strip_tabs = "heredoc", value == "<<-"
        elif value == "<<<":
            expect = "herestring"
        else:
            expect = "target"
    if current:
        commands.append(current)
    return commands


def _name(word: str) -> str:
    return word.rsplit("/", 1)[-1].lower()


def _unwrap(argv: list[str]) -> list[str]:
    """argv without leading assignments, keywords and wrappers such as env, sudo or timeout."""
    index = 0
    while index < len(argv):
        word = argv[index]
        if word in KEYWORDS or ASSIGNMENT.match(word):
            index += 1
            continue
        name = _name(word)
        if name not in WRAPPERS:
            break
        if name == "command" and any(option in ("-v", "-V") for option in argv[index + 1:index + 3]):
            return []
        valued = WRAPPERS[name]
        index += 1
        while index < len(argv):
            option = argv[index]
            if option == "--":
                index += 1
                break
            if name == "env" and ASSIGNMENT.match(option):
                index += 1
                continue
            if not option.startswith("-") or option == "-":
                break
            index += 2 if option in valued else 1
        if name in ("timeout", "gtimeout", "script"):
            index += 1  # the duration, or script's log file
    return argv[index:]


def _shell_script(args: list[str]) -> tuple[str, str, list[str]]:
    """What sh/bash/zsh run: ("c", script) for -c, ("file", ...) for a script file, else ("stdin", ...)."""
    index = 0
    has_c = reads_stdin = False
    while index < len(args):
        option = args[index]
        if option == "--":
            index += 1
            break
        if option in ("-o", "+o", "-O", "+O", "--rcfile", "--init-file"):
            index += 2
        elif option.startswith("--"):
            index += 1
        elif len(option) > 1 and option[0] in "-+":
            has_c = has_c or (option[0] == "-" and "c" in option[1:])
            reads_stdin = reads_stdin or (option[0] == "-" and "s" in option[1:])
            index += 1
        else:
            break
    rest = args[index:]
    if has_c:
        return ("c", rest[0] if rest else "", rest)
    if rest and not reads_stdin:
        return ("file", "", rest)
    return ("stdin", "", rest)


def _ssh_command(args: list[str]) -> str | None:
    index = 0
    while index < len(args) and args[index].startswith("-"):
        option = args[index]
        index += 2 if len(option) == 2 and option[1] in SSH_VALUE_OPTIONS else 1
    rest = args[index + 1:]  # after the host
    return " ".join(rest) if rest else None


def _git_runs_a_program(args: list[str]) -> bool:
    index = 0
    while index < len(args) and args[index].startswith("-"):
        index += 2 if args[index] in ("-C", "-c") else 1
    return index < len(args) and args[index] == "grep" and bool(SEARCH_RUNS_A_PROGRAM.search(" ".join(args)))


def _line(argv: list[str]) -> str:
    """One command as a line of text for the patterns: quotes only around words with spaces."""
    words = []
    for word in argv:
        word = re.sub(r"[\n;&|]", " ", word)
        if not word:
            words.append('""')
        elif re.search(r"\s", word):
            words.append('"' + word.replace('"', "'") + '"')
        else:
            words.append(word)
    return " ".join(words)


def _tool(argv: list[str]) -> str:
    """The program a command runs: `xcrun xcodebuild` and `xcrun --sdk X simctl` name the tool after xcrun."""
    name = _name(argv[0])
    if name == "xcrun":
        index = 1
        while index < len(argv) and argv[index].startswith("-"):
            index += 2 if argv[index] in ("--sdk", "-sdk", "--toolchain", "-toolchain") else 1
        if index < len(argv):
            return _name(argv[index])
    return name


class Line:
    __slots__ = ("text", "leased", "tool")

    def __init__(self, text: str, leased: bool, tool: str) -> None:
        self.text = text
        self.leased = leased
        self.tool = tool


class CommandView:
    """The simple commands of a shell command that could touch a device, one per line."""

    def __init__(self) -> None:
        self.lines: list[Line] = []
        self.uses_lease = False  # some part runs through `simlease exec`
        self.raw = False  # unreadable: the whole command is one line

    def add(self, argv: list[str], leased: bool) -> None:
        self.lines.append(Line(_line(argv), leased, _tool(argv)))

    def text(self, leased: bool | None = None) -> str:
        return "\n".join(line.text for line in self.lines if leased is None or line.leased == leased)


def _reads_script_from_stdin(argv: list[str]) -> bool:
    argv = _unwrap(argv)
    if len(argv) > 1 and _name(argv[0]) == "simlease" and argv[1] == "exec" and "--" in argv:
        argv = _unwrap(argv[argv.index("--") + 1:])
    return bool(argv) and _name(argv[0]) in SHELLS and _shell_script(argv[1:])[0] == "stdin"



def _read(source: str, view: CommandView, leased: bool, depth: int) -> None:
    if depth > MAX_DEPTH:
        raise Unreadable
    commands = _simple_commands(source)
    argvs = [[word.text for word in command.words] for command in commands]
    # Text piped into a shell (`cat <<EOF | bash`, `echo "..." | sh`) is a script.
    feeds_a_shell: set[int] = set()
    for position, command in enumerate(commands):
        if _reads_script_from_stdin(argvs[position]):
            feeds_a_shell.update(
                earlier for earlier in range(position) if commands[earlier].pipeline == command.pipeline
            )
    for position, command in enumerate(commands):
        for word in (*command.words, *command.targets, *command.herestrings):
            for inner in word.subs:
                _read(inner, view, leased, depth + 1)
        for heredoc in command.heredocs:
            if not heredoc["quoted"]:
                for inner in substitutions_in_text(heredoc["body"]):
                    _read(inner, view, leased, depth + 1)
        stdin_scripts = [heredoc["body"] for heredoc in command.heredocs]
        stdin_scripts += [word.text for word in command.herestrings]
        if position in feeds_a_shell:
            for script in stdin_scripts:
                _read(script, view, leased, depth + 1)
            argv = _unwrap(argvs[position])
            if argv and _name(argv[0]) in ("echo", "printf"):
                _read(" ".join(argv[1:]), view, leased, depth + 1)
        _read_argv(argvs[position], view, leased, depth, stdin_scripts)


def _read_argv(argv: list[str], view: CommandView, leased: bool, depth: int, stdin_scripts: list[str]) -> None:
    argv = _unwrap(argv)
    if not argv:
        return
    name, args = _name(argv[0]), argv[1:]
    if name == "simlease":
        if args[:1] == ["exec"]:
            view.uses_lease = True
            rest = args[1:]
            if "--" in rest:
                rest = rest[rest.index("--") + 1:]
            else:
                while rest and rest[0].startswith("--"):
                    rest = rest[2:] if rest[0] in ("--token", "--token-file") else rest[1:]
            _read_argv(rest, view, True, depth + 1, stdin_scripts)
        return
    if name in SHELLS:
        kind, script, rest = _shell_script(args)
        if kind == "c":
            _read(script, view, leased, depth + 1)
        elif kind == "file":
            # `zsh run.sh ARGS` passes ARGS on just like `./run.sh ARGS`.
            view.add(rest, leased)
        else:
            for text in stdin_scripts:
                _read(text, view, leased, depth + 1)
        return
    if name == "eval":
        _read(" ".join(args), view, leased, depth + 1)
        return
    if name == "ssh":
        remote = _ssh_command(args)
        for text in [remote] if remote is not None else stdin_scripts:
            _read(text, view, leased, depth + 1)
        return
    if name == "find":
        index = 0
        while index < len(args):
            if args[index] in ("-exec", "-execdir", "-ok", "-okdir"):
                end = index + 1
                while end < len(args) and args[end] not in (";", "+"):
                    end += 1
                _read_argv(args[index + 1:end], view, leased, depth + 1, [])
                index = end
            index += 1
        return
    if name in SEARCH_COMMANDS:
        if SEARCH_RUNS_A_PROGRAM.search(" ".join(args)):
            view.add(argv, leased)
        return
    if name == "git" and _git_runs_a_program(args):
        view.add(argv, leased)
        return
    if name in TEXT_COMMANDS or name.startswith("python"):
        return
    view.add(argv, leased)


def read_command(command: str) -> CommandView:
    view = CommandView()
    try:
        _read(command, view, False, 0)
    except (Unreadable, RecursionError, IndexError):
        view = CommandView()
        view.raw = True
        view.lines = [Line(LINE_CONTINUATION.sub(r"\1", command), False, "")]
        view.uses_lease = bool(SIMLEASE_EXEC_PATTERN.search(command))
    return view


KILL_TOOLS = ("pkill", "killall", "kill")


def needs_a_simulator(line: Line) -> bool:
    """Whether this command uses a Simulator (and so needs a lease)."""
    text = READ_ONLY_SIMCTL_PATTERN.sub("simctl-read-only", line.text)
    if line.tool in KILL_TOOLS or HELP_OPTION.search(text):
        # A kill pattern names a command, it doesn't run one: the hazards judge kills.
        return False
    if line.tool != "xcodebuild":
        return bool(SHELL_SIMULATOR_PATTERN.search(text))
    if XCODEBUILD_INFO.search(text):
        return False
    text = GENERIC_SIMULATOR_DESTINATION.sub("generic", text)
    if not SHELL_SIMULATOR_PATTERN.search(text):
        return False
    # A build (not a test) for the Simulator SDK with no Simulator destination uses no Simulator.
    return bool(XCODEBUILD_TEST_ACTION.search(text) or SHELL_SIMULATOR_PATTERN.search(SIMULATOR_SDK.sub("sdk", text)))


def needs_an_emulator(line: Line) -> bool:
    if line.tool in KILL_TOOLS or HELP_OPTION.search(line.text):
        return False
    return bool(ANDROID_DEVICE_PATTERN.search(line.text))


def simslim_reason(command: str) -> str:
    reason = SIMSLIM_REASONS.get(command, SIMSLIM_OTHER_REASON)
    return f"SimLease blocked `simslim {command}`: {reason} {SIMSLIM_READ_ONLY_HINT}"


def deny(reason: str) -> None:
    print(
        json.dumps(
            {
                "systemMessage": reason,
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": reason,
                },
            }
        )
    )


def shell_command(tool_input: Any) -> str:
    if isinstance(tool_input, str):
        return tool_input
    if not isinstance(tool_input, dict):
        return ""
    for key in ("command", "cmd"):
        value = tool_input.get(key)
        if isinstance(value, str):
            return value
    return ""


def simulator_ids(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        for key, child in value.items():
            if key.lower() in SIMULATOR_ID_KEYS and isinstance(child, str) and child:
                found.add(child)
            found.update(simulator_ids(child))
    elif isinstance(value, list):
        for child in value:
            found.update(simulator_ids(child))
    return found


def workspace_contains(workspace: str, cwd: str) -> bool:
    try:
        Path(cwd).resolve().relative_to(Path(workspace).resolve())
        return True
    except (OSError, ValueError):
        return False


def has_workspace_lease(udid: str, cwd: str) -> bool:
    lease_root = Path(os.environ.get("SIMLEASE_DIR", Path(os.environ.get("TMPDIR", "/tmp")) / "simlease"))
    metadata = lease_root / "leases" / f"{udid}.json"
    try:
        lease = json.loads(metadata.read_text())
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return False
    guard_label = lease.get("guardLabel")
    if isinstance(guard_label, str) and guard_label:
        try:
            job = subprocess.run(
                ["launchctl", "list", guard_label],
                text=True,
                capture_output=True,
                check=False,
            )
        except OSError:
            return False
        if job.returncode != 0 or not re.search(r'"PID"\s*=\s*\d+;', job.stdout):
            return False
    else:
        try:
            guard_pid = int(lease.get("guardPid", 0))
            os.kill(guard_pid, 0)
        except (OSError, ValueError, TypeError):
            return False
    workspace = lease.get("workspace")
    return isinstance(workspace, str) and workspace_contains(workspace, cwd)


SIMULATOR_REASON = (
    "SimLease blocked a direct Simulator command. Acquire a lease, then run the command "
    "through `simlease exec --token <token> -- ...`."
)
ANDROID_REASON = (
    "SimLease blocked a direct Android emulator command. Lease an emulator: "
    "`simlease acquire --avd <AVD> --owner <task> --wait 600 --token-file <file>`, then "
    "`simlease exec --token-file <file> -- adb ...` (ANDROID_SERIAL is set). "
    "A physical device: `adb -s <its serial>`."
)
# The guard answers within this many seconds or blocks: Claude Code gives a
# hook 5 s by default and lets the command through when the hook runs out.
DEADLINE_SECONDS = float(os.environ.get("SIMLEASE_GUARD_DEADLINE", "3"))


class GuardTimeout(Exception):
    pass


def bash_reason(command: str) -> str | None:
    """Why this shell command is blocked, or None when it may run."""
    view = read_command(command)
    text = READ_ONLY_SIMCTL_PATTERN.sub("simctl-read-only", view.text())
    for pattern, reason in SHARED_DEVICE_HAZARDS:
        match = pattern.search(text)
        if match:
            return reason(match) if callable(reason) else reason
    if view.uses_lease:
        return None
    if any(needs_a_simulator(line) for line in view.lines):
        return SIMULATOR_REASON
    if any(needs_an_emulator(line) for line in view.lines):
        return ANDROID_REASON
    return None


def tool_reason(tool_name: str, tool_input: Any, cwd: str) -> str | None:
    """Why this Simulator tool call is blocked, or None when it may run."""
    if READ_ONLY_MCP_PATTERN.search(tool_name):
        return None
    ids = simulator_ids(tool_input)
    if not ids:
        return (
            "SimLease blocked this Simulator tool call because it does not name a leased "
            "simulatorId. Acquire a lease and pass its exact UDID."
        )
    if not any(has_workspace_lease(udid, cwd) for udid in ids):
        return (
            "SimLease blocked this Simulator tool call because its simulatorId is not actively "
            "leased by this workspace. Acquire a lease and use the returned UDID."
        )
    return None


def evaluate(event: dict) -> str | None:
    """The reason to block this tool call, or None."""
    tool_name = str(event.get("tool_name", ""))
    tool_input = event.get("tool_input")
    if tool_name == "Bash":
        return bash_reason(shell_command(tool_input))
    return tool_reason(tool_name, tool_input, str(event.get("cwd", os.getcwd())))


def may_touch_a_device(event: Any) -> bool:
    """Whether a call the guard failed to judge could touch a device (then it is blocked)."""
    if not isinstance(event, dict):
        return False
    if str(event.get("tool_name", "")) == "Bash":
        return bool(LOOKS_LIKE_DEVICE.search(shell_command(event.get("tool_input"))))
    return True


def failure_reason(error: BaseException) -> str:
    what = "took too long" if isinstance(error, GuardTimeout) else f"failed ({type(error).__name__}: {error})"
    return (
        f"SimLease guard {what}, so it blocked this device command to be safe. Run it again; "
        "if this repeats, report it with the command."
    )


def start_deadline() -> None:
    if DEADLINE_SECONDS > 0 and hasattr(signal, "SIGALRM"):
        def on_deadline(_signum: int, _frame: Any) -> None:
            raise GuardTimeout()
        signal.signal(signal.SIGALRM, on_deadline)
        signal.setitimer(signal.ITIMER_REAL, DEADLINE_SECONDS)


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0
    try:
        start_deadline()
        reason = evaluate(event)
    except BaseException as error:  # noqa: BLE001 - a guard that fails must block, not allow
        if isinstance(error, KeyboardInterrupt) or not may_touch_a_device(event):
            return 0
        reason = failure_reason(error)
    finally:
        if hasattr(signal, "SIGALRM"):
            signal.setitimer(signal.ITIMER_REAL, 0)
    if reason:
        deny(reason)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
