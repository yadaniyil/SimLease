#!/usr/bin/env python3
"""The guard reads a command the way the shell does.

The cases come from commands the guard blocked in real agent chats (2026-09 to
2026-12), rewritten with made-up names. PASS cases only mentioned a device (in a
heredoc, a quoted message, a comment, a file name, a kill pattern, help text)
or used no device at all. BLOCK cases really touch a device without a lease.
Each case runs through the Codex guard and the Claude Code wrapper.
`scripts/guard-replay.py` replays the real chats on this Mac.
"""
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
OTHER_SIM = "66666666-7777-8888-9999-AAAAAAAAAAAA"

# Commands that touch no device: both guards let them through.
PASS = [
    # Heredocs that write a script or notes: the body is text, not commands.
    "cat > $S/run.sh <<'EOF'\n#!/bin/sh\nxcrun simctl install \"$SIMULATOR_UDID\" \"$APP\" || exit 1\n"
    "xcrun simctl launch \"$SIMULATOR_UDID\" com.example.app\nEOF\nchmod +x $S/run.sh",
    "cat > $S/conn.sh <<'SH'\nadb logcat -G 16M; adb logcat -c\nadb logcat -d > $3.logcat\nSH",
    "cat > notes.md <<EOF\nRun adb shell input tap 1 2 inside the lease, from $PWD.\nEOF",
    "cat > a.sh <<-EOF\n\txcrun simctl boot " + SIM + "\n\tEOF\necho done",
    "date -u; cat > $S/build.sh <<'EOF'\nxcodebuild -scheme App -destination \"id=$SIMULATOR_UDID\" build\nEOF",
    "cat >> ~/notes/sim.md <<'EOF'\nNever `killall Simulator`; `pkill -f emulator` hits every agent.\nEOF",
    # Interpreter heredocs and -c code edit files; the guard doesn't read scripts.
    "python3 - <<'EOF'\np='run.sh'; s=open(p).read()\ns=s.replace('xcrun simctl launch \"$U\" app', 'xcrun simctl launch \"$U\" app -x')\n"
    "open(p,'w').write(s)\nEOF",
    "python3 -c \"print('adb shell input tap 1 2')\"",
    "node -e \"console.log('xcrun simctl boot " + SIM + "')\"",
    # Commit messages and other quoted text.
    "git commit -m \"$(cat <<'EOF'\nGuard: don't block 'xcrun simctl boot' (it's only a note)\n\nadb shell (in a message)\nEOF\n)\"",
    "echo \"guard test: xcrun simctl boot NOT-A-REAL-DEVICE\"",
    "printf '%s\\n' 'adb shell input tap 290 790' > taps.txt",
    "remind add \"Run xcrun simctl boot later\" --list Work",
    "gh pr comment 7 --body 'Tested with adb -s emulator-5560 shell getprop and simslim on.'",
    "curl -s -o /dev/null -w \"serve-sim http %{http_code}\\n\" --max-time 5 http://127.0.0.1:3100",
    # Comments.
    "ls  # next: xcrun simctl boot " + SIM,
    "# boot it with xcrun simctl boot later\nls -la",
    # Searches, also with `|` inside quotes, in loops, through xargs and find.
    "grep -E \"simctl|adb shell|emulator -avd\" notes.md | head -5",
    "ps aux | grep -E \"qemu|emulator -avd\" | grep -v grep",
    "pgrep -fl \"flutter run --debug -d emulator-5564\"",
    "for f in a.md b.md; do grep -n \"xcrun simctl boot\" \"$f\"; done",
    "git ls-files -z | xargs -0 grep -l -I -E '(adb|xcrun simctl|emulator)'",
    "find . -name '*.sh' -exec grep -l \"simctl boot\" {} +",
    "sed -i '' 's|xcrun simctl launch \"$U\" app|xcrun simctl launch \"$U\" app -x|' run.sh",
    # Kill patterns that name one run (the agent's own), not every device.
    "pkill -f \"flutter run -d emulator-5560\"",
    "pkill -f \"flutter_tools.snapshot run -d " + SIM + "\"",
    "pkill -f \"flutter run -d " + SIM + "\"",
    "pkill -f \"adb logcat -v time flutter:V\"",
    "pkill -f \"xcodebuild test -scheme App -destination id=$UDID\"",
    # File names and logs.
    "tail -n 50 ~/Library/Logs/CoreSimulator/CoreSimulator.log",
    "ls ~/.npm/_npx/*/node_modules/.bin/serve-sim",
    "which serve-sim simslim axe",
    # Builds and information that need no Simulator.
    "xcodebuild build-for-testing -scheme App -destination \"generic/platform=iOS Simulator\" -derivedDataPath dd",
    "xcodebuild -project App.xcodeproj -scheme App -destination 'generic/platform=iOS Simulator' build",
    "xcodebuild -scheme App -sdk iphonesimulator build",
    "xcodebuild -project App.xcodeproj -showBuildSettings -sdk iphonesimulator",
    "xcrun xcodebuild -alltargets -sdk iphonesimulator -project Pods.xcodeproj -showBuildSettings",
    "xcodebuild -showsdks",
    "xcodebuild -version; xcrun --sdk iphonesimulator --show-sdk-path",
    "flutter pub get && flutter analyze",
    "flutter build ios --config-only --release",
    # Read-only simctl.
    "xcrun simctl runtime list",
    "xcrun simctl runtime list -v",
    "xcrun simctl list devices -j | jq '.devices'",
    "xcrun simctl listapps " + SIM + " | grep -i example",
    "xcrun simctl getenv " + SIM + " HOME",
    "xcrun simctl io",
    "xcrun simctl io help",
    # Help.
    "serve-sim --help",
    "npx serve-sim --help",
    # The lease tool itself, and work inside a lease.
    "simlease acquire --avd pixel_test --owner t-1 --wait 900 --token-file t --json",
    "simlease status",
    "simlease exec --token-file t -- sh -c 'xcrun simctl io \"$SIMULATOR_UDID\" screenshot a.png'",
    "simlease exec --token-file t -- bash <<'EOF'\nxcrun simctl boot \"$SIMULATOR_UDID\"\nEOF",
    "UDID=$(simlease exec --token-file t -- sh -c 'echo $SIMULATOR_UDID')",
]

# Review round 2026-12-11: commands that must still pass after the new rules.
PASS_2 = [
    # A script written and run in the same call, inside the lease, or harmless.
    "cat > /tmp/r.sh <<'EOF'\nxcrun simctl boot \"$SIMULATOR_UDID\"\nEOF\nsimlease exec --token-file t -- bash /tmp/r.sh",
    "cat > /tmp/r.sh <<'EOF'\necho hi\nEOF\nbash /tmp/r.sh",
    "cat > r.sh <<'EOF'\nxcrun simctl boot " + SIM + "\nEOF\nbash other.sh",
    # Inline code that starts no program, or no device program, or runs inside the lease.
    "python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['git', 'status'])\nEOF",
    "python3 -c \"import subprocess; subprocess.run(['xcrun', 'simctl', 'list', 'devices'])\"",
    "awk '{print $1}' notes.md",
    "awk '/xcrun simctl boot/ {n++} END {print n}' run.log",
    "node -e \"console.log(require('fs').readFileSync('a').toString().includes('adb shell'))\"",
    "ruby -e 'puts \"xcrun simctl boot later\"'",
    "simlease exec --token-file t -- python3 -c \"import subprocess; subprocess.run(['adb', 'shell', 'input', 'tap', '1', '2'])\"",
    # ${...}, functions and arithmetic with nothing device-related.
    "echo ${A:-$(date)}",
    "echo \"${HOME}/x ${A:-default}\"",
    "function f { echo hi; }; f",
    "f() { git status; }; f",
    "(( x = 1 << 2 ))\necho \"$x\"",
    "echo $(( 1 << 2 ))",
    # Each command has its lease, or needs none.
    "simlease exec --token-file t -- xcrun simctl boot \"$SIMULATOR_UDID\"; xcrun simctl list devices",
    "simlease exec --token-file t -- adb shell getprop; git status",
    # xcrun options, flutter targets that are not another agent's device.
    "xcrun --sdk iphonesimulator simctl list devices",
    "flutter run -d macos",
    "flutter run -d chrome --web-port 8080",
    "fvm flutter run -d macos",
    "flutter run -d R58M12ABCDE",
    "flutter test test/widget_test.dart",
    "simlease exec --token-file t -- sh -c 'flutter run -d \"$SIMULATOR_UDID\"'",
    "simlease exec --token-file t -- sh -c 'flutter run -d \"$ANDROID_SERIAL\" --debug'",
    # adb aimed at the lease's serial inside it, or at a phone.
    "simlease exec --token-file t -- adb -s \"$ANDROID_SERIAL\" shell getprop",
    "PHONE=R58M12ABCDE; adb -s \"$PHONE\" install app.apk",
    # Destinations set in the same call that need no Simulator.
    "DEST='generic/platform=iOS Simulator'; xcodebuild -scheme App -destination \"$DEST\" build",
    "DEST=\"id=00008140-0004496C2288801C\"; xcodebuild -scheme App -destination \"$DEST\" test",
    # Kills aimed at one run: a path, a serial or a port in the pattern.
    "pkill -f \"flutter_tools.snapshot run.*--pid-file /tmp/simlease/runs/abc/flutter.pid\"",
    "pkill -f \"$PWD/build/ios.*flutter\"",
    "kill $(cat /tmp/run/flutter.pid)",
    "kill $(pgrep -f 'flutter run -d emulator-5560')",
    "kill $(pgrep -f \"qemu-system.* -port 5562\")",
    "pgrep -f qemu | wc -l",
    # From the 2026-11/12 chat replay: the lease through a variable or a function.
    "E=\"simlease exec --token-file /tmp/t/emu.token --\"; $E adb shell input tap 540 1123",
    "X() { timeout 60 simlease exec --token-file $S/emu.token -- \"$@\"; }; X adb shell input tap 540 1087",
    "ex() { simlease exec --token-file $S/emu2.token -- sh -c \"$1\"; }\nex \"adb shell wm density 480\"",
    "cat > $S/ad.sh <<'EOF'\n#!/bin/zsh\nX() { simlease exec --token-file $S/emu.token -- \"$@\"; }\n"
    "X adb exec-out screencap -p > \"$2\"\nEOF\nchmod +x $S/ad.sh; $S/ad.sh shot a.png",
    # Kills aimed at one run: a relative worktree path, a UDID's first digits, a reload signal.
    "pkill -f \"flutter.*t-565-onnx-vendor/build/t565-emptycache-sim\"",
    "pkill -f \"flutter_tools.snapshot run -d 542F1DE9\"",
    "pkill -f \"flamez-flutter-app-wt/intake/flamez-supabase/local\"",
    "pkill -f 'firebase emulators:start --only hosting --project demo-app'",
    "kill -USR1 \"$(pgrep -f 'flutter_tools.snapshot run' | head -1)\"",
    "pgrep -f \"t-586-fast-rips/flutter/app/.dart_tool\" | xargs -r kill",
    # A Python edit whose new text runs adb: the text is in triple quotes.
    "python3 - <<'EOF'\np='run.py'; s=open(p).read()\na=\"\"\"    await asyncio.sleep(2)\"\"\"\n"
    "b=\"\"\"    subprocess.run(['adb', 'shell', 'input', 'swipe', '540', '1400', '540', '900'])\"\"\"\n"
    "s=s.replace(a, b); open(p, 'w').write(s)\nEOF",
    "xcrun simctl --version >/dev/null 2>&1",
]

BLOCK_2 = [
    # A heredoc (or echo) writes a script and the same call runs it.
    "cat > /tmp/r.sh <<'EOF'\nxcrun simctl boot " + SIM + "\nEOF\nbash /tmp/r.sh",
    "cat > /tmp/r.sh <<'EOF'\nadb shell input tap 1 2\nEOF\nsh /tmp/r.sh",
    "cat > $S/r.sh <<'EOF'\nxcrun simctl boot " + SIM + "\nEOF\nchmod +x $S/r.sh && $S/r.sh",
    "cat <<'EOF' > r.sh\nxcrun simctl boot " + SIM + "\nEOF\n./r.sh",
    "tee r.sh <<'EOF' >/dev/null\nxcrun simctl boot " + SIM + "\nEOF\n. ./r.sh",
    "echo 'xcrun simctl boot " + SIM + "' > r.sh; sh r.sh",
    "cat > /tmp/r.py <<'EOF'\nimport subprocess\nsubprocess.run(['xcrun', 'simctl', 'boot', '" + SIM + "'])\nEOF\n"
    "python3 /tmp/r.py",
    # Inline code that runs a device command.
    "python3 - <<'EOF'\nimport subprocess\nsubprocess.run(['xcrun', 'simctl', 'boot', '" + SIM + "'])\nEOF",
    "python3 -c \"import os; os.system('adb shell input tap 1 2')\"",
    "node -e \"require('child_process').execSync('xcrun simctl boot " + SIM + "')\"",
    "ruby -e 'system(\"adb shell input tap 1 2\")'",
    "perl -e 'system(\"xcrun simctl boot " + SIM + "\")'",
    "awk 'BEGIN{system(\"xcrun simctl boot " + SIM + "\")}'",
    "echo \"import subprocess; subprocess.run('adb shell pm list packages', shell=True)\" | python3",
    "osascript -e 'do shell script \"xcrun simctl boot " + SIM + "\"'",
    # $(...) and backticks inside ${...}.
    "echo ${A:-$(xcrun simctl boot " + SIM + ")}",
    "echo \"${A:-`adb shell getprop`}\"",
    # Function bodies.
    "function f { xcrun simctl boot " + SIM + "; }",
    "f() { adb shell input tap 1 2; }; f",
    "function g() {\n  xcrun simctl boot " + SIM + "\n}\ng",
    # Arithmetic `<<` is no heredoc: the next line is still read.
    "(( x = 1 << 2 ))\nxcrun simctl boot " + SIM,
    "y=$(( 1 << 4 ))\nadb shell input tap 1 2",
    "echo \"$(( 1 << 2 ))\"; xcrun simctl boot " + SIM,
    # One command in the lease doesn't cover the next.
    "simlease exec --token-file t -- true; xcrun simctl boot " + SIM,
    "simlease exec --token-file t -- true && adb shell input tap 1 2",
    # Old gaps.
    "xcrun --sdk iphonesimulator simctl boot " + SIM,
    "xcrun -sdk iphonesimulator simctl install " + SIM + " app.app",
    "flutter run -d all",
    "flutter run -d \"iPhone 17 Pro\"",
    "flutter drive -d iPhone --target=test_driver/app.dart",
    "simlease exec --token-file t -- flutter run -d all",
    "simlease exec --token-file t -- flutter run -d 'iPhone 17'",
    "flutter run -d \"$SIMULATOR_UDID\"",
    "flutter run -d \"$DEVICE\"",
    "adb -s \"$SERIAL\" shell input tap 1 2",
    "adb -s $(adb devices | awk 'NR==2{print $1}') shell getprop",
    "DEST=\"platform=iOS Simulator,id=" + SIM + "\"; xcodebuild test -scheme App -destination \"$DEST\"",
    "DEST='platform=iOS Simulator,name=iPhone 17'\nxcodebuild -scheme App -destination \"$DEST\" test",
    "pkill -f flutter",
    "pkill -f 'flutter run'",
    "pkill -9 -f qemu",
    "kill $(pgrep -f qemu)",
    "kill -9 $(pgrep -f 'flutter run')",
    "kill `pgrep -f Simulator`",
    "pgrep -f qemu-system | xargs kill -9",
    # Companions of the replay cases: no lease in the function, a tool's own path, a real kill.
    "X() { echo \"$@\"; }; X adb shell input tap 1 2",
    "E=\"timeout 60\"; $E adb shell input tap 1 2",
    "pkill -f \"/Users/me/Library/Android/sdk/emulator/qemu/darwin-aarch64/qemu-system-aarch64\"",
    "kill -9 \"$(pgrep -f 'flutter_tools.snapshot run' | head -1)\"",
    "pgrep -f 'flutter run' | xargs kill",
    "flutter --verbose run -d all",
]

# Commands that touch a device without a lease: both guards block them.
BLOCK = [
    "xcrun simctl boot " + SIM,
    "xcrun simctl install $U build/Runner.app; xcrun simctl launch $U com.example.app",
    "xcrun simctl io " + SIM + " screenshot shot.png",
    "xcrun simctl create review com.apple.CoreSimulator.SimDeviceType.iPhone-17-Pro",
    "xcrun simctl delete " + SIM,
    "xcrun simctl spawn " + SIM + " launchctl list",
    "xcrun simctl ui $U appearance dark",
    "xcrun simctl listapps booted",
    "xcodebuild -scheme App -destination id=$UDID build",
    "xcodebuild -scheme App -sdk iphonesimulator test",
    "xcodebuild -scheme App -destination 'platform=iOS Simulator,name=iPhone 17' test",
    "open -a Simulator --args -CurrentDeviceUDID " + SIM,
    "npx --no-install serve-sim --kill",
    "adb -s emulator-5560 emu avd name",
    "adb -s emulator-5566 shell pidof com.example.app",
    "~/Library/Android/sdk/emulator/emulator -avd pixel -port 5562 -no-audio",
    "adb reverse --list",
    "adb kill-server; adb start-server",
    "simslim on $U",
    "pkill -f emulator",
    "killall Simulator",
    # A device command next to a note or a search is still seen.
    "grep -n simctl notes.md; xcrun simctl boot " + SIM,
    "echo 'booting'  # comment\nxcrun simctl boot " + SIM,
    "pkill -f \"adb logcat\"; adb shell input tap 1 2",
    # Text that a shell runs: heredocs, here-strings and pipes into a shell.
    "bash <<'EOF'\nxcrun simctl boot " + SIM + "\nEOF",
    "cat <<'EOF' | sh\nxcrun simctl boot " + SIM + "\nEOF",
    "echo \"xcrun simctl boot " + SIM + "\" | bash",
    "sh -s <<< \"adb shell input tap 1 2\"",
    "sh -c 'adb shell input tap 1 2'",
    "bash -lc \"xcrun simctl boot " + SIM + "\"",
    "eval \"xcrun simctl boot " + SIM + "\"",
    "ssh mac-mini 'xcrun simctl boot " + SIM + "'",
    # Commands the shell runs first: $(...), backticks, <(...), unquoted heredocs.
    "echo \"$(xcrun simctl boot " + SIM + ")\"",
    "echo `adb shell getprop ro.build.version.sdk`",
    "diff <(adb shell pm list packages) packages.txt",
    "cat > f.txt <<EOF\nsdk: $(adb shell getprop ro.build.version.sdk)\nEOF",
    "tools/emu.sh exec sh -c \"echo avd=$(adb emu avd name)\"",
    # Wrappers: env, sudo, timeout, nohup, xargs, find -exec, compound commands.
    "env A=1 xcrun simctl boot " + SIM,
    "sudo -u me xcrun simctl boot " + SIM,
    "timeout 60 xcrun simctl boot " + SIM,
    "nohup adb shell screenrecord /sdcard/a.mp4 &",
    "echo " + SIM + " | xargs -I{} xcrun simctl boot {}",
    "find . -name '*.app' -exec xcrun simctl install " + SIM + " {} \\;",
    "if xcrun simctl boot " + SIM + "; then echo ok; fi",
    "(cd ios && xcrun simctl boot " + SIM + ")",
    "{ xcrun simctl boot " + SIM + "; }",
    "\"xcrun\" simctl boot " + SIM,
    "x\\crun simctl boot " + SIM,
    # A script given device commands as arguments may run them: still blocked.
    "$S/sim.sh \"xcrun simctl io '$SIMULATOR_UDID' screenshot a.png\"",
    "zsh run.sh adb pull /sdcard/a.png",
    # An open quote: read raw, as before.
    "xcrun simctl boot " + SIM + " \"unterminated",
]

PASS += PASS_2
BLOCK += BLOCK_2

# Only the Claude Code wrapper has the flutter-on-a-Simulator rule.
CLAUDE_BLOCK = [
    "flutter run -d " + SIM,
    "flutter test integration_test/app_test.dart -d " + SIM,
    "cd app && flutter run --debug -d " + SIM + " --dart-define-from-file=defines.json",
]
CLAUDE_PASS = [
    "simlease exec --token-file t -- flutter run -d " + SIM,
    "flutter run -d 00008140-0004496C2288801C",
    "cat > run.sh <<'EOF'\nflutter run -d " + SIM + "\nEOF",
]


def run(script: Path, command: str, environment: dict) -> str:
    event = {"hook_event_name": "PreToolUse", "cwd": "/tmp", "tool_name": "Bash", "tool_input": {"command": command}}
    result = subprocess.run([sys.executable, str(script)], input=json.dumps(event), text=True,
                            capture_output=True, check=True, env=environment)
    if not result.stdout.strip():
        return ""
    return json.loads(result.stdout)["hookSpecificOutput"]["permissionDecisionReason"]


def main() -> None:
    failures = []
    with tempfile.TemporaryDirectory(prefix="simlease-guard-reading.") as home:
        environment = os.environ | {"SIMLEASE_GUARD_PATH": str(GUARD), "SIMLEASE_DIR": home, "HOME": home}
        for script in (GUARD, WRAPPER):
            for command in PASS:
                reason = run(script, command, environment)
                if reason:
                    failures.append(f"{script.name} blocked a PASS case: {command!r}: {reason}")
            for command in BLOCK:
                if not run(script, command, environment):
                    failures.append(f"{script.name} let a BLOCK case through: {command!r}")
        for command in CLAUDE_BLOCK:
            if "flutter command" not in run(WRAPPER, command, environment):
                failures.append(f"wrapper let a flutter case through: {command!r}")
        for command in CLAUDE_PASS:
            reason = run(WRAPPER, command, environment)
            if reason:
                failures.append(f"wrapper blocked {command!r}: {reason}")
    if failures:
        print("\n".join(failures))
        raise SystemExit(1)
    print(f"Guard reading tests passed ({len(PASS)} pass, {len(BLOCK)} block cases)")


if __name__ == "__main__":
    main()
