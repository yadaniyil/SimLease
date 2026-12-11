<div align="center">
  <img src="plugins/simlease/assets/simlease-icon.png" alt="SimLease icon" width="160">

  <h1><strong>SimLease</strong></h1>

  <p>
    <strong>Conflict-free iOS Simulators and Android emulators for concurrent coding agents.</strong>
    <br>
    Kernel-backed leases, slim Simulators, isolated Derived Data, and zero server infrastructure.
  </p>
</div>

<br>

Run several coding agents on one Mac: Claude Code, Codex, or anything that can run a shell command. Each agent leases its own iOS Simulator or Android emulator, so builds, tests and app runs never land on another agent's device.

SimLease is one Bash CLI plus an optional guard hook. It uses macOS `lockf` kernel locks as the source of truth, keeps human-readable JSON lease metadata, and needs no database, daemon or MCP server.

- **iOS Simulators.** Every lease gets one Simulator to itself, with its own Derived Data path, on the project's own disk when the project is on an external one. Old Derived Data is deleted automatically. Busy pool? SimLease boots another Simulator when memory allows.
- **Slim Simulators.** With [simslim](https://github.com/mobai-app/simslim) installed, every leased Simulator is trimmed to the services apps need: about 0.9 GB instead of 4 GB, so twice as many fit.
- **Android emulators.** Every lease boots its own instance of an AVD on a free port. Instances run read-only by default, so many agents can share one AVD without changing it.
- **Guard hooks.** Claude Code and Codex hooks block device commands that don't hold a lease, and commands that would hit every agent's devices at once.

## Contents

- [Install](#install)
- [Quick start](#quick-start)
- [Commands](#commands)
- [Derived Data](#derived-data)
- [Test clones](#test-clones)
- [Wallpaper caches](#wallpaper-caches)
- [Slim Simulators](#slim-simulators)
- [Android emulators](#android-emulators)
- [Guard hooks](#guard-hooks)
- [Instructions for your agents](#instructions-for-your-agents)
- [How coordination works](#how-coordination-works)
- [Configuration](#configuration)
- [Requirements](#requirements)
- [Limitations](#limitations)
- [Development and releases](#development-and-releases)

## Install

### CLI (every agent)

```bash
git clone https://github.com/yadaniyil/SimLease.git
cd SimLease
./scripts/install.sh
```

The installer runs a dependency preflight and installs `~/.local/bin/simlease` and the guard at `~/.local/share/simlease/hooks/`. It also creates `~/.config/simlease/simslim-profile.json` and `~/.config/simlease/pinned` if they don't exist; it never overwrites them. Choose another prefix with `--prefix /usr/local`.

Optional: `brew install mobai-app/tap/simslim` to slim every leased Simulator. SimLease needs simslim 0.6.1 or newer; 0.11 is recommended (much faster slimming).

### Claude Code

Run the install, an update and a rollback **in your own terminal**, not through an agent: a broken hook blocks every Bash call, including the one an agent would use to fix it.

```bash
# Keep the installed copies, so a rollback is one step (the first install has none).
for f in ~/.local/bin/simlease ~/.local/share/simlease/hooks/simlease_guard.py ~/.claude/hooks/simlease_guard_claude.py; do
  [ -f "$f" ] && cp -p "$f" "$f.bak"
done
./scripts/install.sh --with-claude-hook
# Check the hook: the first prints nothing, the second a "deny".
echo '{"tool_name":"Bash","tool_input":{"command":"git status"}}' | /usr/bin/python3 ~/.claude/hooks/simlease_guard_claude.py
echo '{"tool_name":"Bash","tool_input":{"command":"adb shell input tap 1 2"}}' | /usr/bin/python3 ~/.claude/hooks/simlease_guard_claude.py
```

Roll back (also in your own terminal):

```bash
for f in ~/.local/bin/simlease ~/.local/share/simlease/hooks/simlease_guard.py ~/.claude/hooks/simlease_guard_claude.py; do
  [ -f "$f.bak" ] && mv "$f.bak" "$f"
done
```

If the hook blocks everything and there is no backup, delete the SimLease entry from `~/.claude/settings.json` in an editor; Claude Code then runs without the guard until you install it again. Leases that are running keep working through an update: each one runs the copy of the CLI it started with.

This also installs the guard as `~/.claude/hooks/simlease_guard_claude.py`. Register it once in `~/.claude/settings.json`. Use `/usr/bin/python3` (it ships with macOS): a bare `python3` is whatever comes first on the PATH, and a broken or missing Homebrew, pyenv or venv Python would make the hook fail on every call.

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash|mcp__.*([Xx]code|[Ss]imulator|serve[_-]sim).*",
        "onFailure": "block",
        "hooks": [
          {
            "type": "command",
            "command": "/usr/bin/python3 \"$HOME/.claude/hooks/simlease_guard_claude.py\"",
            "timeout": 10,
            "statusMessage": "Checking device lease"
          }
        ]
      }
    ]
  }
}
```

`"onFailure": "block"` (Claude Code 2.1.295 or newer) blocks the call when the hook itself crashes or runs out of time, instead of letting it through. The guard answers in well under a second and gives up after 3 s (`SIMLEASE_GUARD_DEADLINE`), so this only matters on a badly overloaded Mac.

Then add the [agent instructions](#instructions-for-your-agents) to `~/.claude/CLAUDE.md`, so every project knows the flow.

### Codex

The easiest option is [Open SimLease in Codex](https://yadaniyil.github.io/SimLease/install/). Press Send when Codex opens, then follow the one-time hook trust instruction. Or install the marketplace plugin yourself:

```bash
codex plugin marketplace add yadaniyil/SimLease --ref main
codex plugin add simlease@simlease
```

Start a new Codex task so the `simlease` skill loads, then open `/hooks` once and trust the SimLease hook. Codex asks again whenever the hook changes. The plugin bundles its own copy of the CLI. If you also installed the standalone CLI, tell Codex to prefer it in `~/.codex/AGENTS.md`, so every agent uses the same version.

For local development, install from this checkout: `codex plugin marketplace add "$(pwd)"`.

### Other agents

Install the CLI, and put the [agent instructions](#instructions-for-your-agents) wherever your agent reads its rules. Agents without hooks follow the rules on trust.

## Quick start

iOS:

```bash
simlease acquire --owner agent-one --purpose "Test the settings screen" \
  --boot-if-needed --wait 900 --token-file /tmp/agent-one.sim --json

simlease exec --token-file /tmp/agent-one.sim -- sh -c '
  xcodebuild -project Example.xcodeproj -scheme Example \
    -destination "id=$SIMULATOR_UDID" -derivedDataPath "$DERIVED_DATA_PATH" test
'

simlease release --token-file /tmp/agent-one.sim
```

Running one test or a few with `-only-testing:`? Add `-parallel-testing-enabled NO` ([Test clones](#test-clones)).

Android:

```bash
simlease acquire --avd Pixel_8 --owner agent-two --wait 900 --token-file /tmp/agent-two.emu --json
simlease exec --token-file /tmp/agent-two.emu -- sh -c 'flutter run -d "$ANDROID_SERIAL"'
simlease exec --token-file /tmp/agent-two.emu -- adb shell getprop ro.build.version.sdk
simlease release --token-file /tmp/agent-two.emu
```

Put commands that use the lease's variables inside single-quoted `sh -c '…'`. Written straight after `--`, your own shell expands `$SIMULATOR_UDID` to nothing before the lease sets it. `adb` needs no variable: it reads `ANDROID_SERIAL` itself.

A Flutter app, in one command:

```bash
simlease run --token-file /tmp/agent-one.sim --owner agent-one --boot-if-needed --wait 900 \
  --project ~/dev/my_app -- --dart-define-from-file=defines.json
# Running on iPhone 3 (…), up in 51 s
# VM service:  ws://127.0.0.1:63360/cJDyQh-aY0Y=/ws
# DTD:         ws://127.0.0.1:63359/BFJWfugL-ZI=
# Log:         …/simlease/runs/<id>/flutter.log
simlease run --token-file /tmp/agent-one.sim --reload        # hot reload (--hot-restart, --restart, --status)
simlease stop --token-file /tmp/agent-one.sim                # ends this run only, releases the lease
```

See [Run a Flutter app](#run-a-flutter-app).

## Commands

```text
simlease acquire --owner NAME [options]                         iOS Simulator
simlease acquire --avd NAME --owner NAME [options]              Android emulator
simlease status [--json]
simlease renew   (--token TOKEN | --token-file PATH) [--ttl SECONDS] [--json]
simlease release (--token TOKEN | --token-file PATH) [--json]
simlease exec    (--token TOKEN | --token-file PATH) -- COMMAND [ARG ...]
simlease run     --token-file PATH [--owner NAME acquire options] [--project DIR] [-- FLUTTER RUN ARGS]
simlease run     --token-file PATH (--restart | --reload | --hot-restart | --status) [--json]
simlease stop    --token-file PATH [--keep-lease]
simlease prune   [--older-than DUR] [--max-total SIZE] [--dry-run] [--dir FOLDER]   old Derived Data
simlease sweep-clones [--older-than DUR] [--dry-run]                              leftover test clones
simlease clean-posters [--token TOKEN | --token-file PATH] [--min-size SIZE] [--dry-run]   wallpaper caches
```

Options for both platforms:

| Option | Meaning |
| --- | --- |
| `--owner NAME` | Required task or agent name, shown in `status`. |
| `--purpose TEXT` | Short description, shown in `status`. |
| `--ttl SECONDS` | Lease lifetime, default 3600. `exec` renews while its command runs. |
| `--wait SECONDS` | How long to wait for a device, default 0. |
| `--token-file PATH` | Also write the token to a private (0600) file. Refuses a file that still holds a live lease's token, so the only copy is never overwritten. |
| `--json` | Machine-readable output. |

Simulator options:

| Option | Meaning |
| --- | --- |
| `--device UUID` | Lease only this Simulator. The only way to lease a [pinned](#configuration) one. |
| `--boot-if-needed` | Boot one more Simulator when every booted one is leased and memory allows. |
| `--keep-services LIST` | simslim categories this lease also needs running, on top of the shared profile, e.g. `widgets,siri`. |

Emulator options:

| Option | Meaning |
| --- | --- |
| `--avd NAME` | The AVD to boot (implies `--android`). |
| `--writable` | Boot the AVD writable, to change the AVD itself. Waits until no other instance of it runs. |
| `--window` | Show the emulator window. The default is headless. |
| `--emulator-args "…"` | Extra emulator flags, e.g. `"-camera-back emulated -gpu swiftshader_indirect"`. |

`exec` renews the lease, exports the device variables and replaces itself with the command:

- Simulator: `SIMULATOR_UDID`, `SIMULATOR_NAME`, `DERIVED_DATA_PATH`.
- Emulator: `ANDROID_SERIAL`, `ANDROID_AVD_NAME`, `ANDROID_EMULATOR_PORT`, `ANDROID_EMULATOR_GRPC_PORT`.
- Both: `SIMLEASE_TOKEN`.

While the command runs, a background renewer extends the lease at a third of its TTL, so a long `flutter run` or test run keeps its device. The renewer stops when the command exits. Anything run outside `exec` keeps the device only until the TTL passes.

`release` stops the device when SimLease booted it: always for emulators, and for Simulators that SimLease started. `status` lists every lease, its owner and expiry, and how much room is left.

## Derived Data

Every Simulator lease has its own `DERIVED_DATA_PATH`, so two agents never build into the same folder. Pass it to `xcodebuild -derivedDataPath`.

| The project is on | `DERIVED_DATA_PATH` |
| --- | --- |
| The boot volume | `${TMPDIR}/simlease/derived-data/<key>/<UDID>` |
| Another volume, such as an external disk | `<volume>/simlease-derived-data/<key>/<UDID>` |

`<key>` is the first 12 characters of the SHA-256 of the folder `acquire` ran in, so every project, worktree and subfolder has its own. The path is fixed when the lease is acquired.

A project on an external disk keeps its Derived Data on that disk, off the internal one. SimLease works the volume out from the project folder, by device number, so any volume name works. If the folder on the volume can't be created or written (a read-only disk, for example), the lease still succeeds: it prints a warning and uses the default location.

`SIMLEASE_DERIVED_DATA_DIR=/absolute/folder` puts every project's Derived Data under that folder instead, as `<key>/<UDID>`. It moves nothing else: locks and leases stay in `SIMLEASE_DIR`, so leasing keeps working while an external disk is unplugged.

Each `<key>` folder on a volume, or under `SIMLEASE_DERIVED_DATA_DIR`, holds a `simlease-project.json` that names its project.

### Pruning

One build fills its folder with 3-10 GB, and agents build in many projects and worktrees. SimLease deletes old folders itself, one `<key>/<UDID>` folder at a time:

1. Never a folder an active lease points into, or one used in the last 2 hours.
2. A folder not used for 24 hours goes.
3. So does one whose project folder is gone (on a volume or under `SIMLEASE_DERIVED_DATA_DIR`, where folders name their project).
4. Then, while a place holds more than 40 GB, the oldest of the rest go.
5. Empty `<key>` folders go too.

- **Last use.** The newest change of anything inside the folder, not only the folder's own date. `exec` and `release` also mark the folder as used.
- **When.** `acquire` and `release` start a sweep in the background, at most once every 10 minutes. It never slows down or fails the command. It runs in its own process group, so it finishes after an agent's tool call ends. It logs what it deletes in `${TMPDIR}/simlease/derived-data-prune.log`.
- **Where.** The default folder in `${TMPDIR}`, `SIMLEASE_DERIVED_DATA_DIR`, the current project's volume, and every volume a lease used before, when it's plugged in. The 40 GB cap applies to each place on its own. On a volume or under `SIMLEASE_DERIVED_DATA_DIR`, a `<key>` folder without its own `simlease-project.json` is never touched.
- **Many agents at once.** One sweep runs at a time, under a `lockf` lock. Right before a folder goes, the sweep checks the leases and the folder's last use again, moves the folder aside in one rename, and checks the leases once more. If a lease took the folder in that moment, it moves back. A build never sees a folder half deleted.

By hand:

```bash
simlease prune --dry-run                           # list what would go; delete nothing
simlease prune                                     # the same rules, now
simlease prune --older-than 7d --max-total 100G    # other limits for this run
simlease prune --dir /Volumes/Work/simlease-derived-data
```

`prune` prints one line per folder: what happened (`deleted`, `would-delete`, `kept`, `failed`), why (`old`, `over-cap`, `project-gone`, `empty`, `leased`, `recent`, `fits`, or `busy`: it couldn't be read in full, because a build is changing it or access is denied), the size, how long ago it was last used, and the path. `--older-than` takes `90m`, `24h` or `7d`; `--max-total` takes `500M`, `40G` or `1T`; both take `off`. `status` shows each place's size from the last sweep.

Change the defaults with `SIMLEASE_DERIVED_DATA_MAX_AGE`, `SIMLEASE_DERIVED_DATA_MAX_TOTAL`, `SIMLEASE_DERIVED_DATA_KEEP_RECENT` and `SIMLEASE_AUTO_PRUNE_INTERVAL` ([Configuration](#configuration)). `SIMLEASE_AUTO_PRUNE=0` turns the background sweep off.

Only builds that are given `DERIVED_DATA_PATH` use it. `flutter run`, Xcode and MCP build tools pick their own build folders unless you pass them the path.

## Run a Flutter app

`simlease run` replaces the hand-written "lease, `flutter run` in the background, wait, find the address" script:

1. It leases a device with the acquire options you give (`--owner`, `--boot-if-needed`, `--avd NAME`, `--device UUID`, `--wait`, …), or reuses the active lease in `--token-file`.
2. It starts `flutter run -d <leased device> --print-dtd` inside the lease, in `--project DIR` (default: the current folder), with everything after `--` passed on. A `.fvmrc` makes it `fvm flutter`; `SIMLEASE_FLUTTER` picks another one.
3. It waits until flutter prints the VM service (up to `--ready-timeout`, default 900 s, with a progress line every 30 s) and prints the `ws://…/ws` address tools connect to (Flutter prints `http://…/TOKEN=/`), the Dart Tooling Daemon address for the Dart MCP server, the log and the token file. `--json` gives the same as JSON. App log lines with "Error" in them don't count as a failure; flutter exiting does, and shows the log's last lines. When the app never comes up (a build error, `--ready-timeout`), a lease `run` took for this run goes back to the pool at once; a lease you took yourself stays yours.
4. A supervisor owns the run: `--reload` and `--hot-restart` signal flutter, `--restart` stops and starts only this run, and `simlease stop --token-file …` ends only this run (its whole process group, also when the supervisor itself died) and releases the lease (`--keep-lease` keeps it). It also ends the run and releases the lease when the Claude Code or Codex session that started it ends (`--session-pid PID|none`), or after `--max-time` (default 4h, or `off`).

A busy pool gives acquire's message ("all matching simulators are currently leased") after `--wait`, not a hang. One run per lease; a second `run` on the same token file refuses.

## Test clones

With parallel testing on, `xcodebuild test` runs each test worker on a copy of the leased Simulator ("Clone 1 of iPhone 1", "Clone 2 of …") in Xcode's testing device set, `~/Library/Developer/XCTestDevices` (`simctl --set testing`). It deletes them when the run ends. But a short `-only-testing` run can exit while it is still making another clone (seen with Xcode 26.5 and 27.1). That clone never boots and stays for good. Each is a copy-on-write copy of the whole Simulator: `du` shows it at full size, though most of its blocks are shared.

To make the clones, xcodebuild first shuts the leased Simulator down, and it never boots it again. The next `simctl` call in the lease then fails with `Unable to lookup in current state: Shutdown`, as if someone had shut the device down under the lease. `simlease exec` puts it back: when its command ends, and CoreSimulator's log (`~/Library/Logs/CoreSimulator/CoreSimulator.log`) shows xcodebuild asked for that shutdown, it boots the Simulator again (a few seconds). Only the `exec` whose own xcodebuild shut it down does that, once its command ends: a second `exec` in the same lease never boots it while the first one's tests are still cloning it. The next `exec`, and `release`, wait for that boot, so a release never overlaps it and the next lease never meets it. A shutdown you make yourself after xcodebuild's stays. Reboots are logged in `${TMPDIR}/simlease/reboot-after-clones.log`; `SIMLEASE_REBOOT_AFTER_CLONES=0` turns this off.

- **Prevent it.** Give a run of one test or a few `-parallel-testing-enabled NO`. It makes no clones and tests on the leased Simulator itself. Keep the full suite parallel.
- **Clean up.** `acquire`, `release` and `exec` start a clone sweep in the background, at most once every 10 minutes. A clone goes only when all of these hold:
  1. its name is `Clone N of …`;
  2. it is shut down (never `Booted`, `Booting`, `Creating` or `Shutting Down`);
  3. its `device.plist` and folder haven't changed for 30 minutes;
  4. no `xcodebuild` that started before the clone was made still runs (the clone may be that run's).

  Right before deleting, the sweep reads the `device.plist` again. Each clone goes with `xcrun simctl --set testing delete <UDID>`, one at a time, never `delete all`. A UDID folder there with no `device.plist` and no files goes after a day. Deletions are logged in `${TMPDIR}/simlease/test-clone-sweep.log`; a sweep with nothing to delete writes nothing.

By hand:

```bash
simlease sweep-clones --dry-run          # list what would go; delete nothing
simlease sweep-clones                    # the same rules, now
simlease sweep-clones --older-than 2h    # wait longer (at least 10m)
```

It prints one line per clone: what happened (`deleted`, `would-delete`, `kept`, `failed`), why (`old`, `empty`, `recent`, `xcodebuild-running`, `changed`, or the state, such as `booted`), the age, the UDID and the name. `SIMLEASE_CLONE_SWEEP=0` turns the background sweep off.

## Wallpaper caches

iOS (PosterBoard) keeps preview pictures of every wallpaper in `scratch/SnapshotCache.cachedb` folders under `data/Library/Application Support/PRBPosterExtensionDataStore/<n>/Extensions/`. With the widgets services on (`--keep-services widgets`), every boot draws a whole new set, 150-600 MB, and iOS never deletes the old ones. One iPad reached 22 GB after 38 boots.

simlease deletes these caches, and the `PRPosterRole*-index.json` files that point into them. iOS draws the previews again when it needs them. The chosen wallpaper stays: its settings and its lock and home screen pictures (`RuntimeSnapshot-*.atx`) are not caches.

- **Only shut down.** PosterBoard writes the caches while the Simulator runs. A Simulator counts as shut down when its `device.plist` says so and no `launchd_sim` runs for it.
- **Automatic, above 100 MB.** A Simulator simlease shut down at release; one it is about to boot at acquire; and, in a background sweep after `acquire` and `release` (at most once every 10 minutes), every idle one. The sweep takes each Simulator's lock, so no lease can boot it meanwhile, and skips leased and pinned ones. A pinned Simulator is cleaned only when someone leases it.
- **All or nothing.** The index files and caches move into a trash folder first, then the trash goes. Removals are logged in `${TMPDIR}/simlease/poster-cache.log`; a clean with nothing to do writes nothing.

By hand:

```bash
# The leased Simulator. Shut it down inside the lease first.
simlease exec --token-file "$SCRATCH/sim.token" -- sh -c 'xcrun simctl shutdown "$SIMULATOR_UDID"'
simlease clean-posters --token-file "$SCRATCH/sim.token" [--dry-run]
# Every shut-down Simulator no lease holds (pinned ones skipped).
simlease clean-posters --dry-run
```

It prints one line per Simulator: what happened (`cleaned`, `would-clean`, `kept`, `failed`), why (`wallpaper-cache`, `small`, `booted`, `leased`, `pinned`), the size, the UDID, the name and how many caches and index files. `--min-size SIZE` (default 0) leaves a Simulator with less alone. `SIMLEASE_POSTER_CLEAN=0` turns the automatic cleaning off.

## Slim Simulators

When `simslim` is on `PATH`, every iOS acquire makes the leased Simulator match one shared profile, `~/.config/simlease/simslim-profile.json`:

```json
{"name": "shared", "except": ["photos", "store", "icloud", "web"], "keep": []}
```

`except` lists the [simslim categories](https://github.com/mobai-app/simslim) that stay running; `keep` lists single daemons that stay running. The default keeps what most apps need: the photo library, StoreKit and push, Apple sign-in and keychain, and universal links and web sign-in.

- **Timing.** A Simulator that already matches costs a one-second check. Any other is reconfigured and rebooted slim once, in 10-25 s with simslim 0.11 or newer. Older versions take longer.
- **Why one profile.** Slimming persists on the device. A Simulator slimmed for one project must still run the next project's app, so every project shares the same profile.
- **Extra services.** A lease that needs more, such as widgets or speech, asks for them with `--keep-services widgets,siri`. The device is re-slimmed for that lease and back to the shared profile for the next lease that doesn't ask. An unknown category fails the acquire before it takes a device; `simslim profiles` lists the categories.
- **Result.** `acquire` reports `slim`: `verified` (already matched), `applied`, `failed`, `unsupported` (simslim older than 0.6.1), or `off`. After `failed` the lease still holds, the Simulator keeps its previous profile, and SimLease boots it again if simslim left it shut down.
- **Pool size.** Slim Simulators raise the pool cap: 2 booted Simulators below 16 GB of RAM, 3 below 32 GB, 4 below 64 GB, and 6 at 64 GB (without simslim: 1, 2 and 3).
- **Off switch.** `SIMLEASE_SLIM=0` turns slimming off.

Agents never run simslim commands that change a device: `on`, `off`, `watch`, `clone`, `repair-clone`, `erase`, `delete`, `disk-clean`, `boot`, `shutdown` and `rename`. The guard blocks them. Read-only ones are fine: `list`, `profiles`, `status`, `verify`, `doctor`, `measure`, `size`, `top --json` and `disk-plan`. To check that a leased Simulator still has the features an app needs, run `simslim doctor` inside the lease:

```bash
simlease exec --token-file /tmp/agent-one.sim -- sh -c 'simslim doctor "$SIMULATOR_UDID" --requires push,storekit'
```

`simslim doctor --list` lists the features.

## Android emulators

`simlease acquire --avd NAME` boots a new instance of the AVD for this lease.

- **Ports.** Each lease gets a free even console port from 5560. The emulator also uses the port above it for adb and port+3000 for gRPC. Ports in use by emulators that SimLease didn't start are skipped.
- **Read-only by default.** Many leases can run the same AVD at once, and none of them changes it. `--writable` is for changing the AVD itself, for example signing in an account; it waits until no other instance of that AVD runs. Two names for one AVD folder (two `.ini` files with the same `path=`) count as one AVD.
- **Headless.** No window unless `--window`.
- **Boots.** A boot waits for `sys.boot_completed` (up to 7 minutes, `SIMLEASE_ANDROID_BOOT_TIMEOUT_SECONDS`). A failed boot fails the acquire at once, with the last lines of the emulator log.
- **Separate pool lock.** Emulator boots are serialized under their own pool lock, so a slow boot never delays a Simulator lease. The cap is `SIMLEASE_MAX_EMULATORS` (4 at 64 GB of RAM).
- **Stopping.** Release or expiry stops the emulator.

SimLease finds the SDK through `ANDROID_SDK_ROOT`, `ANDROID_HOME` or `~/Library/Android/sdk`. Physical Android devices aren't leased: address them with `adb -s <serial>`.

## Guard hooks

The guard is a `PreToolUse` hook shared by Claude Code and Codex. It reads each Bash command and each Simulator MCP tool call.

It reads a command the way the shell does, so a device word that only appears in text never blocks it. It splits the command into the simple commands the shell runs and checks only those:
- comments, heredoc bodies (`cat > run.sh <<'EOF' … EOF`), commit messages, `echo` text and redirect targets are text, not commands;
- the arguments of commands that only read or write text and files (`echo`, `cat`, `grep`, `rg`, `sed`, `git`, `gh`, `python3`, `ls`, `tail`, `pgrep`, …) are text too;
- `sh -c '…'`, `eval`, `ssh host '…'`, `xargs`, `find -exec`, `env`, `sudo`, `timeout`, `nohup`, `if`/`while`/`(…)`/`{ …; }`, function bodies (`f() { …; }`, `function f { …; }`), and `$(…)`, backticks and `<(…)` anywhere (also inside quotes, `${A:-$(…)}` and unquoted heredocs) are looked inside, because the shell runs them;
- a heredoc, here-string or `echo` piped into a shell (`bash <<EOF`, `cat <<EOF | sh`) is read as commands;
- a script the same command line writes and then runs (`cat > r.sh <<'EOF' … EOF` then `bash r.sh`, `./r.sh` or `. r.sh`) is read as commands;
- inline code (`python3 -c`, a heredoc fed to `python3 -`, `node -e`, `ruby -e`, `perl -e`, `php -r`, an `awk` program, `osascript -e`) is matched as raw text, but only when it can start a program (`subprocess`, `os.system`, `child_process`, `system(…)`, backticks, `do shell script`): code that only edits a file or prints a device command passes;
- variables set earlier in the same command line are filled in (`DEST='platform=iOS Simulator,…'; xcodebuild -destination "$DEST"`);
- `(( x << 2 ))` and `$(( … << … ))` are arithmetic, not heredocs;
- a `pkill`/`killall` pattern names a command, it doesn't run one: only the "every device" rules below judge it;
- a command split over lines with a trailing `\` is one line. A command with an open quote is read as raw text, as before.

A lease covers only the command that runs through `simlease exec`: in `simlease exec … -- true; xcrun simctl boot X` the second command is still blocked. A lease through a variable (`E="simlease exec --token-file t --"; $E adb …`) or a function of the same command line (`X() { simlease exec --token-file t -- "$@"; }; X adb …`, or `sh -c "$1"` in its body) counts.

If the guard fails or runs out of time (3 s), it blocks a command that could touch a device and lets every other command through.

**Needs a lease.** These are blocked unless they run through `simlease exec`:
- `xcrun simctl` (also `xcrun --sdk iphonesimulator simctl`)
- `xcodebuild` aimed at a Simulator: `platform=iOS Simulator`, or `-destination id=` with a Simulator UDID or a shell variable, or a test run with `-sdk iphonesimulator`. A physical device's UDID passes, and so do builds that need no Simulator (`generic/platform=iOS Simulator`, `-sdk iphonesimulator build`) and `-showBuildSettings`, `-showsdks`, `-list`, `-version`.
- `serve-sim`
- `flutter run|drive|test|install|attach|logs|screenshot -d` aimed at a Simulator UDID, an emulator, or a shell variable (`-d "$SIMULATOR_UDID"` outside the lease); inside a lease use `-d "$SIMULATOR_UDID"` or `-d "$ANDROID_SERIAL"`
- emulator boots
- `adb` or `flutter` aimed at an emulator
- `adb -s "$VAR"` (a serial the guard can't read)
- `adb` device commands with no target
- Simulator MCP calls that don't name a leased UDID

**Always blocked, even inside a lease.** These hit every agent's devices:
- `simctl … all` and `simctl … booted`, also after global options such as `--set testing` (`simctl --set testing delete all` deletes every agent's running test clones)
- simslim commands that change a device: `on`, `off`, `watch`, `clone`, `repair-clone`, `erase`, `delete`, `disk-clean`, `boot`, `shutdown`, `rename`. Global options before the command, a full path, quotes and `$(which simslim)` don't get past it. `watch` slims every Simulator as it boots, other agents' too; `repair-clone` can keep another agent's Simulator shut down.
- `killall` of Simulators or emulators
- a `pkill` of Simulators, emulators or flutter (`pkill -f flutter`, `pkill -f qemu`), and `kill $(pgrep -f …)` or `pgrep -f … | xargs kill` of the same, unless the pattern names a port, serial, UDID (its first 8 hex digits are enough) or path (your worktree, a `--pid-file`; not the emulator's or Flutter's own path). `kill -USR1`/`-USR2` (flutter's reload and restart) pass
- `flutter … -d all` and `-d "<device name>"`: several agents' Simulators share names
- `adb kill-server`

**Always allowed:**
- read-only calls such as `xcrun simctl list` (also `xcrun simctl --set testing list`), `simctl runtime list`, `simctl help`, `simctl io` with no arguments, `adb devices` and `emulator -list-avds`
- `simctl listapps`, `appinfo`, `getenv` and `get_app_container` aimed at a named UDID (not `booted`)
- `--help` of any device tool
- read-only simslim commands: `list`, `profiles`, `status`, `verify`, `doctor`, `measure`, `size`, `top`, `disk-plan`, `disk-categories`, `version`, `profile`
- device words in text: searches, notes, messages, heredocs that write files, file names. A device command elsewhere in the same command line is still checked.
- a `pkill -f` that names your own run (`pkill -f "flutter run -d emulator-5560"`)
- physical devices addressed with `adb -s <serial>`

Known gaps: the guard doesn't read script files it didn't see written in the same command line, Python modules (`python3 -m`), or code that builds a device command from pieces (`["adb", "-s", serial, …]` with the serial in a variable). Tool wrappers that drive devices themselves pass unchecked: `fastlane`, `expo run:ios`, `npx react-native run-ios`, `maestro`, `./gradlew connectedAndroidTest`. Run them through `simlease exec`. A script given device commands as its arguments (`./sim.sh "xcrun simctl io …"`) is still blocked: run it through `simlease exec`.

`scripts/guard-replay.py` replays every command the guard blocked in this Mac's Claude Code chats against the installed guard and this checkout's, and lists what changed. The chats stay on the Mac.

## Instructions for your agents

Hooks catch mistakes; instructions prevent them. Paste this into `~/.claude/CLAUDE.md`, `~/.codex/AGENTS.md`, or your project's `AGENTS.md`:

```markdown
## iOS Simulators and Android emulators

Many agents share this Mac's devices. `simlease` leases every Simulator and emulator.
- iOS: `simlease acquire --owner <task> --boot-if-needed --wait 900 --token-file <scratch>/sim.token --json`.
  Run everything inside the lease, in single quotes:
  `simlease exec --token-file <scratch>/sim.token -- sh -c 'flutter run -d "$SIMULATOR_UDID"'`.
  Never use `booted` or a hard-coded UDID. Need more services? Add `--keep-services widgets,siri`.
  simlease slims every leased Simulator. Never run simslim commands that change a device (`on`, `off`,
  `watch`, `clone`, `repair-clone`, `erase`, `delete`, `disk-clean`, `boot`, `shutdown`, `rename`).
  Read-only ones are fine (`list`, `profiles`, `status`, `verify`, `doctor`, `measure`, `size`,
  `top --json`, `disk-plan`). To check features, run `simslim doctor "$SIMULATOR_UDID" --requires <features>`
  inside `simlease exec`.
  One test or a few (`xcodebuild … -only-testing:…`): add `-parallel-testing-enabled NO`, or a short run can
  leave a "Clone 2 of …" Simulator behind. simlease deletes leftover test clones, and wallpaper caches
  (with `--keep-services widgets`, every boot adds 150-600 MB).
- Android: `simlease acquire --avd <AVD> --owner <task> --wait 900 --token-file <scratch>/emu.token --json`
  boots your own read-only instance. Then `simlease exec --token-file … -- adb …` or
  `-- sh -c 'flutter run -d "$ANDROID_SERIAL"'`.
- A Flutter app to drive: `simlease run --token-file <scratch>/sim.token --owner <task> --boot-if-needed
  --wait 900 --project <app> [-- flutter run args]` (Android: `--avd <AVD>`) leases, starts it and prints
  the VM service and DTD addresses. `simlease stop --token-file …` ends it and releases the lease.
- `simlease release --token-file …` when done. Never pipe `acquire` through `tail` or `head`:
  a lost token blocks a device until the lease expires.
- Devices keep other agents' apps and data. Install your own build; never wipe data you didn't create.
- `simlease status` shows who holds what.
```

[docs/agent-policy.md](docs/agent-policy.md) has the longer version, with the reasons behind each rule.

## How coordination works

1. SimLease discovers booted Simulators with `simctl`. Emulator leases are named after their console port.
2. Each device has its own `lockf` lock file.
3. Acquisition submits a one-shot guard job to the user's `launchd` domain, outside the acquiring command's process tree, so the lease outlives the shell that took it.
4. The guard holds the lock for the lease lifetime. JSON metadata records the owner, purpose, expiry, workspace and launchd label.
5. A second process cannot take the same kernel lock.
6. When every running Simulator is busy, `--boot-if-needed` checks macOS memory pressure and the pool cap before starting one more.
7. Release signals the guard. Expiry, or a crashed guard, frees the device the same way.
8. Cleanup shuts down a device only if SimLease started it for that lease. Simulators that were already running are never shut down.

A new device needs at least 4 GB and 15% of memory free. Runtime state lives in `${TMPDIR}/simlease`, and versioned copies of the guard live in `${TMPDIR}/simlease-runtime`, so `launchd` can run leases acquired from TCC-protected project folders.

A previously started `serve-sim` helper doesn't reserve its Simulator. `status` reports it as `serveSimActive: true`. When the kernel lock is free, acquisition reuses that booted device and returns `serveSimAlreadyRunning: true`, so the agent knows to leave the helper running during cleanup.

## Configuration

| File or variable | Default | Meaning |
| --- | --- | --- |
| `~/.config/simlease/simslim-profile.json` | photos, store, icloud, web | The shared simslim profile. |
| `~/.config/simlease/pinned` | empty | Simulator UDIDs that automatic picks skip, one per line, `#` comments allowed. Use it for devices with state worth keeping: a signed-in account, seeded photos. |
| `SIMLEASE_SLIM` | `1` | `0` turns slimming off. |
| `SIMLEASE_MAX_BOOTED_SIMULATORS` | from RAM | The Simulator pool cap. |
| `SIMLEASE_MAX_EMULATORS` | from RAM | The emulator cap. |
| `SIMLEASE_MIN_FREE_MEMORY_MB` / `_PERCENT` | 4096 / 15 | Free memory needed to boot another device. |
| `SIMLEASE_TTL_SECONDS` | 3600 | Default lease lifetime. |
| `SIMLEASE_ANDROID_AVD` | none | AVD used when `--android` has no `--avd`. |
| `SIMLEASE_ANDROID_FIRST_PORT` / `_LAST_PORT` | 5560 / 5680 | Emulator console port range. |
| `SIMLEASE_DIR` | `${TMPDIR}/simlease` | Shared state. Every cooperating process must use the same one. |
| `SIMLEASE_DERIVED_DATA_DIR` | unset | An absolute folder for every project's [Derived Data](#derived-data). Moves nothing else. |
| `SIMLEASE_DERIVED_DATA_MAX_AGE` | `24h` | [Prune](#pruning) Derived Data folders not used for this long. `off` turns this rule off. |
| `SIMLEASE_DERIVED_DATA_MAX_TOTAL` | `40G` | Then prune the oldest until each place holds no more than this. `off` for no cap. |
| `SIMLEASE_DERIVED_DATA_KEEP_RECENT` | `2h` | Never prune a folder used this recently. |
| `SIMLEASE_AUTO_PRUNE` | `1` | `0` turns off the background prune after `acquire` and `release`. |
| `SIMLEASE_AUTO_PRUNE_INTERVAL` | `10m` | At most one background prune per interval. |
| `SIMLEASE_CLONE_SWEEP` | `1` | `0` turns off the background [test clone](#test-clones) sweep after `acquire`, `release` and `exec`. |
| `SIMLEASE_CLONE_SWEEP_INTERVAL` | `10m` | At most one background clone sweep per interval. |
| `SIMLEASE_TEST_CLONE_MIN_AGE` | `30m` | A clone must be unchanged this long before it goes. At least `10m`. |
| `SIMLEASE_TEST_DEVICE_SET_DIR` | `~/Library/Developer/XCTestDevices` | Where the sweep looks for empty leftover folders. |
| `SIMLEASE_POSTER_CLEAN` | `1` | `0` turns off the automatic [wallpaper cache](#wallpaper-caches) cleaning. |
| `SIMLEASE_POSTER_CACHE_MIN` | `100M` | Automatic cleaning leaves a Simulator with less cache than this alone. |
| `SIMLEASE_POSTER_SWEEP_INTERVAL` | `10m` | At most one background wallpaper cache sweep per interval. |
| `SIMLEASE_CONFIG_DIR` | `~/.config/simlease` | Where the profile and pinned list live. |

## Requirements

- macOS with Xcode command-line tools
- Bash, `jq`, `python3` (for the hooks)
- `install`, `launchctl`, `lockf`, `shasum` and `uuidgen`, which ship with macOS
- For Android: the Android SDK emulator and platform tools, and at least one AVD
- Optional: [simslim](https://github.com/mobai-app/simslim) 0.6.1 or newer for slim Simulators; 0.11 recommended (much faster slimming)

Check a machine without taking a lease:

```bash
./plugins/simlease/skills/simlease/scripts/preflight
```

The preflight also prints the simslim version. It warns below 0.11, and below 0.6.1 it says SimLease won't slim Simulators. Leasing works either way.

## Limitations

SimLease coordinates cooperating agents. The hooks cover normal tool calls in Claude Code and Codex. They can't police Xcode, a Terminal window, another agent product, a disabled hook, or a command hidden inside a script. Those must follow the same instructions and use the leased device.

Devices are shared over time. A leased Simulator or AVD may hold another project's apps and data from earlier leases. Emulators run read-only by default, so a normal lease leaves no trace on the AVD.

## Development and releases

Run every check CI runs:

```bash
bash -n bin/simlease scripts/install.sh plugins/simlease/skills/simlease/scripts/* tests/simlease-tests.sh
shellcheck bin/simlease scripts/install.sh plugins/simlease/skills/simlease/scripts/* tests/simlease-tests.sh
./tests/plugin-tests.py
./tests/hook-tests.py
./tests/claude-hook-tests.py
./tests/guard-reading-tests.py
./tests/guard-failure-tests.py
./tests/simlease-tests.sh
```

The lease tests use fake Simulators, fake emulators and a fake simslim in a temporary lease directory. They never touch real devices. GitHub Actions runs the same checks on macOS. A tag matching the manifest version, such as `v0.4.0`, publishes a GitHub release with the plugin archive, the standalone CLI and SHA-256 checksums.

See [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).

## License

MIT © 2026 Danny Yako
