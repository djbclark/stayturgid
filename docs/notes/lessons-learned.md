# Lessons learned

Session-learned gotchas and conventions for developing and operating
stayturgid — narrower and more anecdotal than
[docs/coding-rules.md](../coding-rules.md) (durable rules) or
[docs/rules/](../rules/) (always-on policies), but still worth reading before
you hit the same problem someone already hit. Imported 2026-07-23 from Claude
Code memory as part of moving cross-session AI memory into git — see
[docs/architecture/multi-site-topology.md](../architecture/multi-site-topology.md)
for the memory/site-documentation policy that governs where this kind of
content lives.

## Device fleet operational gotchas

### Shell assumptions — never assume the default shell

Code must never assume which shell a user runs by default. macOS defaults to
zsh, Termux users may switch to fish/zsh, and **zsh is NOT installed on
Termux by default**. A bare `ssh host '<commands>'` runs through the login
shell and breaks under fish (`$( )`, `[ ]` chains, `printf %q` output are
bash-isms).

**How to apply:** every script declares bash in its shebang; remote commands
go via `ssh host 'bash -s'` with a heredoc or stdin pipe; install zsh
(`pkg install zsh`) only if genuinely needed.

### Notification shade audit

Whenever working with one of the Android devices (in the course of other
work), check the active notifications: confirm the ones up are expected and
correct, and that expected ones (e.g. an active presence notification during
a session, a battery-tier alert when low) aren't missing.

**Why:** zombie/spam notifications (legacy Tasker, a blocked repair loop) went
unnoticed in the past; missing ones can mean a dead watchdog.

**How to apply:** read-only probe: `adb shell dumpsys notification
--noredact` filtered for stayturgid/termux/tasker records; compare
against what the current device state should show.

### GitHub-signed builds over Play Store / F-Droid (Obtainium part historical)

For the stayturgid Android devices, **prefer the GitHub-signed builds pinned
in the `bootstrap_apks` lock** (exact tag, version and checksum in
`ansible_collections/stayturgid/android_common/roles/bootstrap_apks/defaults/main.yml`)
over Google Play Store and F-Droid builds. A plain `just deploy` installs and
upgrades them. Do not install or re-add apps through Obtainium: it was dropped
as a fleet dependency on 2026-07-30 (#119, PR #143), and the earlier
"re-install via Obtainium every time, proactively" instruction is retired.

**Why (still true):** the Play Store Termux build lacks a working
`termux-api`, and mixing sources breaks the ecosystem — all `com.termux` apps
that share `sharedUserId="com.termux"` (api, boot, tasker, styling, widget,
window/float, gui — NOT x11, NOT third-party intent apps) MUST share one
signature or the install fails with `INSTALL_FAILED_SHARED_USER_INCOMPATIBLE`.
GitHub builds are consistently signed and match each other. Third-party Termux
apps (`io.github.*`, etc.) don't share the uid and can stay wherever they are.

**How to apply:** if a device has a Play/F-Droid build of a locked app, ask
before replacing it, then let `just deploy <host>` install the locked GitHub
build. Replacing Termux wipes `/data/data/com.termux` — back up `$HOME` first
(SSH keys, `.termux/boot`), reinstall pkgs, restore. ADB-over-Tailscale via
Shizuku survives the swap (safety net).

### AutoInput crash-loop root cause (resolved 2026-07-05, historical)

AutoInput crash-loop ("AutoInput keeps stopping", Pixel 7a Android 16).
**Confirmed root cause** from `dumpsys dropbox --print`:
`ForegroundServiceStartNotAllowedException` on
`com.joaomgcd.autoinput/.service.ServiceDismissKeyguard` — the "Auto Dismiss
Keyguard" standalone feature starts a foreground service on every screen-on,
which Android 12+/16 blocks for background apps.

**Fix that worked:** battery-optimization **Unrestricted/exempt** for
AutoInput/Tasker/Tasker Settings — battery-exempt apps may start the
background FGS. Kept "Accessibility In Foreground" ON rather than switching
to "Enable Just When Needed" (contradictory, and toggling the a11y service
risks the enabled-services list — see the append-not-replace rule in
[coding-rules.md](../coding-rules.md)). If it recurs: disable Auto Dismiss
Keyguard and/or update AutoInput.

**Watchdog implication:** don't dismiss keyguard from background via
AutoInput; prefer `adb -s localhost:5555 shell input ...` while 5555 is up,
reserve AutoInput for the catastrophic 5555-down case.

### Termux SSH aliases

SSH into the fleet devices via aliases in `~/.ssh/config` (e.g. `ssh s24`,
`ssh p7a`) over Tailscale, port 8022, no USB/port-forward needed.

**Critical:** a global `Host *` block that routes `IdentityAgent` through
1Password will pop an unlock dialog on every ssh to a phone. The device
blocks must sit ABOVE `Host *` (first-match wins) and set
`IdentityAgent none` + `IdentitiesOnly yes` + an explicit `IdentityFile`.
Never route the phones through the 1Password agent — other hosts (github,
etc.) can keep using it.

**The bare IP is not the alias (2026-10-17).** Ansible, rsync and
`bootstrap_ssh.py` connect to `ansible_host` (an IP) or `localhost` (the adb
forward), which match no `Host <alias>` block, so ssh fell through to
`Host *` and the 1Password agent offered every key in it. On the t2e deploy
that raised a Touch ID prompt for the vps-primary (Hetzner) key. Three
layers now prevent it: (1) the generated `~/.ssh/config.d/stayturgid` blocks
are `Host <alias> <ansible_host>` and name only `termux_key` (passphrase-less),
re-rendered alone with the `ssh-config` tag of `agents.yml`; (2)
`group_vars/stayturgid.yml` sets `ansible_ssh_common_args: -o IdentityAgent=none
-o IdentitiesOnly=yes` for every device; (3) every Python `SSH_OPTS` carries the
same two options. `tests/python/test_ssh_identity_pin.py` guards all three.
A step that truly needs a Touch ID key must stop and ask, never trigger it.

Termux sshd authenticates by key and ignores the login username. Device
`authorized_keys` needs the matching public key; if `run-as` is blocked
(non-debuggable Termux), deploy via `/sdcard` +
`android.permission.READ_EXTERNAL_STORAGE`.

### Termux sshd restart gotchas

Two gotchas hit on the fleet:

1. **Never `pkill; sshd` via `run-as com.termux`.** OpenSSH propagates
   sshd's own env PATH to non-interactive sessions. `run-as` gives sshd the
   Android-only PATH, so `ssh host 'bash -s'` then fails with
   `bash: command not found`. Always restart sshd with the full Termux env
   exported first: `export PATH=$PREFIX/bin:$PREFIX/sbin:$PATH
HOME=... PREFIX=... TMPDIR=$PREFIX/tmp
LD_LIBRARY_PATH=$PREFIX/lib; sshd`. Recovery is painful — competing boot
   loops resurrect a running bad sshd (repair only starts sshd when DOWN),
   and SELinux hides other-uid sockets from `run-as`'s `ss` (use shell-uid
   `netstat` / `/proc/net/tcp`, port 8022 = hex `1F5E`). Kill the bad sshd by
   explicit PID via `run-as`, confirm dead, then start with the full env — or
   just `adb reboot` (needs PIN re-unlock).
2. **OpenSSH 9.8+ `PerSourcePenalties` can lock the operator out.**
   Automation bursts / aborted connections penalize the source IP.
   stayturgid sets `PerSourcePenalties no` via Ansible (key-only,
   Tailscale/LAN-only sshds — the penalty protects nothing here). Device tier
   asserts it.

### Reinstalling Termux on a device that already had it (found 2026-10-17, t2e)

`bootstrap-apks` installs `com.termux`, but a fresh Termux is not deployable
by the repo's tools alone. Hit in order on t2e:

1. **Launch it once** (`am start -n com.termux/.app.TermuxActivity`): `usr/` and
   `home/` do not exist until the activity extracts its bootstrap.
2. **Host key changed.** sshd regenerates its key, so strict `known_hosts`
   rejects it. Compare the fingerprint with the phone's
   `run-as com.termux cat files/usr/etc/ssh/ssh_host_ed25519_key.pub` before
   dropping the old line. `ssh-keygen -R` refuses to rewrite a `known_hosts`
   with any malformed line; delete the single stale line with `gsed` instead.
   The malformed lines on the Mac (`[h]:8022 [h]:8022 ssh-ed25519 ...` for the
   s24/p7a/hd8 MagicDNS names, removed 2026-10-18) came from a one-off agent
   command on 2026-07-13, `echo "[$host]:8022 $line" >> ~/.ssh/known_hosts`
   with `$line` from `ssh-keyscan -p 8022`, which already starts with
   `[$host]:8022`. No repo code writes them. Append `ssh-keyscan` output as is.
3. **No Python on the device.** `deploy_termux.py` fails with "module
   interpreter ... not found"; nothing installs it. Pin the mirror, then
   `apt-get -y -o Dpkg::Options::=--force-confold install python rsync`
   (plain `pkg install` stops at an `openssl.cnf` conffile prompt).
4. **The first run failed at the `restart boot loop` handler** (otelcol tasks flush
   it before `start-adb.sh` is deployed). Fixed 2026-10-17: the handler skips
   until the script exists and the boot-script deploy notifies it again.
5. **`sv hup sshd` fails until runit is up.** Automated 2026-10-17
   (`termux_userland/tasks/runit_sshd.yml`): when `sv status sshd` fails the deploy
   runs `~/.termux/boot/00-start-services.sh` (one runsvdir), retires the bare
   `sshd` that `bootstrap_ssh.py` started (detached, only the listener whose parent
   is not runsv) and verifies runit owns port 8022; live-tested on t2e. A
   supervised device is untouched.
6. **A second `runsvdir` can appear** and spawn dead `runsv` children forever;
   kill the newer one by PID. Cause (t2e had 8): termux-services'
   `$PREFIX/etc/profile.d/start-services.sh` runs `service-daemon start` in every
   login shell, and that trusts only `$PREFIX/var/run/service-daemon.pid`, which our
   own runsvdir starters never write. Fixed 2026-10-17: `termux_userland` deploys
   `device/termux/profile.d/runsvdir-pidfile.sh`, which sorts first and points the
   pidfile at the running runsvdir (their file is package-owned, not a conffile, so
   a `pkg upgrade` would silently overwrite an edit). Second cause, same day: CFEngine's `check_sshd`
   guarded with `pgrep -x runsvdir`, which misses a runsvdir started by absolute
   path, so every brief sshd gap (a deploy's reload) started one more. It now uses
   `pgrep -f "[r]unsvdir $SVDIR"` like every other starter
   (`test_no_runsvdir_guard_uses_pgrep_x`).
7. **Termux's new adb key is `unauthorized`** until the human taps "Always allow"
   on the system "Allow USB debugging?" dialog (see the Fire OS note above).
   Until then `just health` reports `shell5555_down` for the host. Two fixes
   (2026-10-17): (a) the dialog is lost when Termux's first `adb connect` happens
   on a locked Samsung screen (`startConfirmation: isLockScreenMode`; s24 waited 2 h
   10 min for it), so `bootstrap-ssh` and `deploy-termux` wait for an awake, unlocked
   screen first (one `hermes-ping "stayturgid: unlock <host> for bootstrap-ssh"`,
   10 minute wait; `termux_run_as.wait_for_unlocked_screen`, the
   `termux_screen_ready` module); (b) Android never revokes an old key, so the
   authorised key is kept in the secret vault (`TERMUX_ADBKEY_<HOST>`,
   `control/bin/termux_adbkey.py`: `deploy-termux` captures it once adbd holds it,
   `bootstrap-ssh` restores it before Termux's first adb call when the phone has none)
   and a reinstall asks nobody. A phone with no stored key still needs the one tap.
8. **No shared-storage access on the new Termux** (found 2026-10-17, s24;
   `fleet_app_profiles.json` has no `com.termux` entry): `/sdcard` mkdir failed
   with "Permission denied". Automated 2026-10-17: the first play of
   `termux-userland.yml` runs `pm grant` READ/WRITE_EXTERNAL_STORAGE and
   `appops set com.termux MANAGE_EXTERNAL_STORAGE allow` over the control node's
   adb before SSH, checking the current state first (#320).
9. **`bootstrap-ssh` needs an unlocked, awake screen**: it types `sshd` into the
   Termux app, and on a keyguard-locked phone it used to fail with "sshd did not
   start from the Termux app". It now checks first (`dumpsys window`
   isKeyguardShowing, `dumpsys power` mWakefulness), pings once and waits up to 10
   minutes for a human to unlock (item 7). The first run after a fresh install also
   fails while `pkg` installs openssh; rerun with Termux in the foreground and the
   phone unlocked (a PIN-locked phone relocks within minutes).
10. **`deploy-apks` stops at the first downgrade.** After Termux and the agent are
    in, the pinned Tailscale (s24) or Shizuku (t2e) APK fails with
    `INSTALL_FAILED_VERSION_DOWNGRADE` because the device has a newer one. The
    run exits 2, but Termux and the agent are already installed; fix the pin.
11. **`deploy-termux` refuses a checkout with staged or modified files** (another
    agent's staged hunk counts). Never stash theirs; if the change cannot affect a
    device deploy, `STAYTURGID_SKIP_FRESHNESS_CHECK=1` bypasses it.

Tooling to fix: steps 3-6 belong in `bootstrap_ssh.py` / the `termux_userland`
role (steps 4 and 8 are done).

**Deploy transfers are slow over the Tailscale address (measured 2026-10-17, s24).**
`ansible_host` is the 100.x Tailscale IP: 20 MB of random data took 32.5 s there
(0.6 MB/s) and 0.73 s (27 MB/s) to the LAN IP, although `tailscale status` shows
the path as direct. Anything that moves bytes (the 97 MB otelcol archive: 105 s for
transfer plus unpack) is bound by that, so a deploy from the home network should
prefer `device_lan_ip` when it answers. Not done yet.

Why the packages vanished again: not found 2026-10-17. On s24 and t2e, `pm list
packages -u` showed no `com.termux` or `org.stayturgid.agent` (data gone too),
logcat on both held no removal record (t2e's buffer starts at its 12:23 boot),
no repo code removes `com.termux`, and the only uninstalls are the agent
variant swap in `rollout.py` / `remove_packages` and a `pm uninstall` of the
other agent build. Neither phone had a device owner (s24: Samsung Secure Folder,
t2e: Island profile owner in user 10).

## Repo / PR review notes

### CFEngine `processes:` promises need termux-exec on Android

CFEngine invokes `/bin/ps`. Without the termux-exec preload, that path
resolves to Android's toybox `ps`. CFEngine rejects its output with
`Last field of ps output '...' is not CMD/COMMAND`, so its process table is
empty. A `processes:` promise then finds no match and fires its
`restart_class` even for a running process.

The boot loop and the cf-runagent wrapper now set `LD_PRELOAD` to the
installed termux-exec library so that `/bin/ps` uses Termux's procps. They
prefer `libtermux-exec-ld-preload.so` and check `libtermux-exec.so` for
older installations.

On t2e this had `check_otelcol` stop and restart a healthy collector on every
boot-loop cycle — 627 spurious restarts against 50 honest "running" reports,
each paying Go startup plus a three-directory `file_storage` compaction, and
each dumping the ps error block into `repair-cfengine.log` (4.8 MB by
2026-10-02).

The existing liveness checks use classes from `returnszero("... pgrep
...", "useshell")`: `check_sshd`, `check_bootloop_repair` and
`check_otelcol` in
[`device/termux/cfengine/policy/stayturgid.cf`](../../device/termux/cfengine/policy/stayturgid.cf)
all use this approach. Bracket one character of the pattern (`otelcol[-]contrib`) so it
cannot match the shell that carries it, and prefer `-f` over `-x`: `pgrep -x
otelcol-contrib` does not match on Termux's procps-ng 4.0.7 even though
`/proc/<pid>/comm` is exactly `otelcol-contrib`.

### `sys.os_name_human` is "Unknown" on Termux until CFEngine 3.29

Every Termux `cf-agent`/`cf-promises` run warns "Operating System not properly
recognized, setting sys.os_name_human to "Unknown"" (52 of 208 lines in t2e's
`repair-cfengine.log`, 2026-10-17). The `termux` class and `sys.flavor=termux`
are set correctly; 3.28.0 just predates the fix: CFE-4427,
[cfengine/core#6225](https://github.com/cfengine/core/pull/6225) (master,
merged 2026-07-13, four days after the 3.28.0 tag) and
[#6233](https://github.com/cfengine/core/pull/6233) (3.27.x, in 3.27.2).

**How to apply:** nothing to fix locally. Policy cannot override a `sys.`
variable, Android has no writable `/etc/os-release` (CFEngine reads only
`/etc/os-release` and `/usr/lib/os-release`), and raising the log level would
hide every other warning. It goes away when Termux packages 3.29.0. Context and
the queued termux-packages request:
[djbclark/core#50](https://github.com/djbclark/core/issues/50).

### otelcol-contrib idle CPU is a battery item, not a rounding error

Measured on t2e 2026-10-02: with upstream defaults the collector burned ~5 CPU
seconds per 90 s wall — ~5.5% of a core around the clock, **more than
`system_server`**, and the largest single consumer on an otherwise idle phone.
Two defaults did it: `fileconsumer` polls every 200 ms (and
`filelog/watchdog` reads a path under `/sdcard`, so every poll is a FUSE round
trip — `com.google.android.providers.media.module` was the #2 consumer purely
from serving them), and `memory_limiter`'s `check_interval: 1s` ticks a
`ReadMemStats` every second.

**How to apply:** the edge collector's cadence knobs are
`stayturgid_otelcol_poll_interval`, `stayturgid_otelcol_memory_check_interval`,
`stayturgid_otelcol_storage_fsync` and `stayturgid_otelcol_gomaxprocs` in
`ansible_collections/stayturgid/termux/roles/termux_userland/defaults/main.yml`.
Both log files gain a line per repair cycle (~15 min), so a 30 s poll costs at
most 30 s of ingest latency; it took the collector to ~1s/90s and removed
MediaProvider from the top of the CPU list. Before adding any new receiver to a
device collector, check its poll/tick interval against how often the source
actually changes.

### Config the device reads but nothing converges

Two variants of the same gap, both found 2026-10-02, both silent for weeks:

1. **Read but never written.** `read_device_profile()` has been reading
   `{{ stayturgid_sd_root }}/state/device.json` since the K1 cutover, but
   the thing that wrote a profile was the retired flow, templating a
   _different, older_ path (`/sdcard/stayturgid_device.json`). s24 and p7a only
   had a file left over from then; t2e, onboarded after the retirement, never
   got one and reported `device_profile=MISSING` on every cycle.
2. **Written but never applied.** `~/.stayturgid/env` is read once, at
   `start_adb.py` import. The render task carried no `notify`, so a changed
   `STAYTURGID_INTERVAL_SEC` or `STAYTURGID_FIRERPA_ENABLED` sat correct on
   disk while the running loop kept the old value — p7a went on relaunching a
   FIRERPA it had just been told to stop for 20 minutes after the deploy.

**How to apply:** when a device-side script reads a path, grep that the
playbook actually renders _that_ path — a retired writer leaves working
devices behind and only new ones show the gap. And if the consumer reads the
file once at startup rather than per use, the render task needs `notify:
restart boot loop`, or convergence is a no-op until something unrelated
happens to restart the loop.

### CodeRabbit sometimes misapplies AGENTS.md conventions

CodeRabbit's review on stayturgid PRs has flagged Python/TypeScript library
functions for missing AGENTS.md conventions
("announce before device interaction", "requires `ScreenControlSession`")
against code they don't actually apply to — an Ansible `module_utils`
function invoked during a playbook run, and an on-device Rhino watchdog
script with no screen-control concept at all.

**Why:** both conventions are scoped elsewhere. "Announce before device
interaction" is a directive for the AI _agent_ to warn the operator in chat
before running something against live hardware during a session — not a
code-level logging requirement for library functions. `ScreenControlSession`
(`control/lib/screen_control.py`) is Mac-side tooling for multi-project
remote screen-control lease arbitration — it has nothing to do with
autonomous on-device scripts.

**How to apply:** when a reviewer cites an AGENTS.md convention against code
in `ansible_collections/` or similar autonomous/on-device
paths, don't implement it reflexively — `grep` the convention's real usage
sites first and check whether the flagged file's context (interactive AI
session vs. autonomous script vs. Mac-side tooling) actually matches. This
doesn't mean dismiss automated review by default — verify each finding
independently against the actual codebase.

### Generated-file verification scope

When reviewing/building tooling around committed generated files (e.g.
compiled `.js` alongside source `.ts`), the bar is **not** "a fresh rebuild
must be byte-for-byte identical to what's committed." Don't design CI/
pre-commit checks that recompile to a temp dir and diff against committed
output, or otherwise enforce exact toolchain reproducibility.

**How to apply:** for generated/compiled-and-committed file pairs, the right
verification bar is (1) every source file has a correspondingly-named
generated counterpart, (2) the generated file is _functionally_ correct (no
semantic drift — verify by reading/diffing logic, not literal bytes), (3) any
required markers (e.g. a `// @generated` header) are present. A cosmetic
formatting mismatch on regeneration is fine to note, not a blocking must-fix.

## Session wrap-up protocol

At the end of every substantial session, leave enough context/tokens to
complete these steps before running out:

1. Update `docs/STATUS.md` with current project status — what's done, what's
   next, any architecture changes. Session handoffs go to the operator's
   handoff tooling outside this repo, not to `docs/operations/sessions/`
   (frozen 2026-08-03).
2. Push all changes to GitHub.
3. If a device screen was used, change the Android keyboard back to an
   interactive human-use keyboard (default: GBoard —
   `com.google.android.inputmethod.latin/com.android.inputmethod.latin.LatinIME`).
   Check the current IME with
   `adb shell settings get secure default_input_method` before changing, and
   restore to whatever it was at session start if it wasn't already GBoard.

**Why:** sessions should always end in a clean, committed, handoff-ready
state regardless of how much work happened.

**How to apply:** budget for these steps proactively — if the conversation is
getting long, do the wrap-up before context fills up rather than after. A
resource-exhaustion symptom near the end of a long context window can look
like a tool failure even though prior Edit-tool writes already persisted to
disk — so **commit + push at every logical milestone**, not just at the end,
and record important decisions/TODOs before starting the work they describe,
so plans survive an unfinished task.

## Directory layout (${OPS_ROOT:-~/ops} convention)

The permanent base dir is `${OPS_ROOT:-~/ops}`, with three sibling checkouts:
`${OPS_ROOT:-~/ops}/stayturgid` (this repo, always public), `${OPS_ROOT:-~/ops}/site-<name>` (one
operator's private-or-public site overlay — inventory, credentials-adjacent
config, per-site process), and `${OPS_ROOT:-~/ops}/site-private` (always private,
statically named the same for every operator — anything not managed by
either of the other two). See
[multi-site-topology.md](../architecture/multi-site-topology.md) for the
full policy, including what goes where and how Claude Code's memory system
uses `site-private`.

Check `registry/ports.yml` (in the site overlay repo) before assigning any
new listen port.

## Observability stack decision (O-V-G-O over ONGAO)

stayturgid's fleet observability/control stack is **O-V-G-O** (OpenObserve +
VictoriaMetrics + Grafana + OliveTin) — not the earlier ONGAO plan
(OpenObserve + Netdata + Grafana + Aurora + OliveTin). Full rationale:
[docs/architecture/platform-architecture.md §6.2](../architecture/platform-architecture.md#62-why-o-v-g-o-not-ongao-not-elk).
`docs/archive/plans/ongao-rollout-plan.md` is superseded, historical only —
follow the O-V-G-O docs for any observability work.

## Agent peer-start: trigger via broadcast, and Fire-OS ADB auth is a human tap (#61, #114)

Gotchas from building and operating the external-ADB Shizuku peer-starter in the
`stayturgid-agent` APK (issue #61) and authorizing new peer keys on Fire OS
(issue #114):

- **Trigger a background action with a broadcast, never an activity.** The first
  manual-kick path launched `MainActivity` with an intent extra, which forced
  the agent GUI to the foreground on every trigger — operator-visible and
  disruptive. Use an exported `BroadcastReceiver` (`am broadcast -a … -n
<pkg>/<receiver>`) that forwards to the already-running FGS; it never
  foregrounds the UI. Steady-state peer-start is an in-process `HostService`
  loop (also headless). The agent should only come to the foreground when a
  human opens it.
- **Authorizing a _new_ ADB key on Fire OS is a manual "Always allow" tap.**
  `/data/misc/adb/adb_keys` is root-only; adbd writes it solely after the
  `UsbDebuggingActivity` dialog is confirmed **with the "Always allow" checkbox
  ticked**. `control/lib/adb_cli.dismiss_usb_debugging_dialog`'s
  TAB/SPACE/ENTER keyevent heuristic does _not_ reliably tick that checkbox on
  Fire OS 8 — it accepts allow-once, so the dialog reappears on the next
  connect and the key never persists. This is the deliberate one-time cost of
  the per-device key model (agent generates its own key, à la Shizuku's
  `AdbKey`, rather than sharing the fleet key): one physical tap per peer, then
  it survives reboots. Don't try to automate it; do the tap. The full ADB
  handshake up to that gate (CNXN → AUTH token → signature → RSAPUBLICKEY) is
  exercisable and was validated live s24→hd8.
- **If repeated peer-start retries never show an Always-allow dialog on the
  target, adbd's internal prompt-pending flag may be stuck** (observed on Fire
  OS 8 / hd8 when authorizing a second peer; see
  [#114](https://github.com/djbclark/stayturgid/issues/114)). Symptom: the peer
  keeps logging `AUTH_PENDING`, the target's guided-setup "Approve peer-start on
  this device" reminder is present, but no system dialog appears (not even a
  flash) across several 3-minute retries. On the target, `adbd` logcat shows
  stock AOSP `adbd_auth` messages:

  ```text
  adbd: prompting user to authorize key
  adbd: adbd_auth: sending prompt with id …
  adbd: adbd_auth: prompt currently pending, skipping
  ```

  **Why:** AOSP's `adbd_auth` library serializes prompts with a single
  `dispatched_prompt_` flag
  ([`frameworks/native/libs/adbd_auth/adbd_auth.cpp`](https://android.googlesource.com/platform/frameworks/native/+/refs/heads/main/libs/adbd_auth/adbd_auth.cpp)).
  Once set, every later prompt is skipped until the framework replies OK/NO or
  the framework socket is replaced. There is no client-visible timeout and no
  ADB-visible signal distinguishing "stuck pending" from "operator hasn't tapped
  yet" — so nothing in stayturgid can detect or clear it. **Fix:** on the
  **target** device, toggle **Settings → Developer options → USB debugging** off
  then back on. That restarts adbd's auth state without revoking already-trusted
  keys (lighter than "Revoke USB debugging authorizations"). Then re-trigger
  peer-start; a fresh dialog should appear. Full session trace:
  [handoff-2026-07-28-peer-start-green-path-p7a.md](../operations/sessions/handoff-2026-07-28-peer-start-green-path-p7a.md).

## Termux (app uid) can't read /proc/net on modern Android — route device reads through uid 2000 (#64)

On Android 10+ SELinux restricts `/proc/net/*` per-uid: the **Termux app uid
cannot read `/proc/net/dev`** (EACCES), while the **shell uid (2000)** can. A
device-state check that reads `/proc/net/*` directly in a Termux Python process
silently fails and reads the state as absent. This bit `stayturgid_repair.py`'s
`_tailscale_runtime_up()`: it read `/proc/net/dev` in-process to detect the
tunnel interface, always got EACCES, concluded the tunnel was down every cycle,
and (with the deferred foreground fallback) launched Tailscale's `MainActivity`
into the foreground ~every 15 min despite a healthy tunnel. The native agent
read the same file fine because it runs as uid 2000.

**How to apply:** any device/network state a Termux-side script needs from
`/proc/net/*` (tunnel ifaces, listening sockets, routes) must be read through
the device shell — `sh_adb(...)` / `adb -s localhost:5555 shell` (uid 2000) — not
Python's `open()` in the Termux process. The native agent (uid 2000 via Shizuku)
can read them directly. Same class of bug as the `ss`/`/proc/net/tcp` fallbacks
in the agent's `listeningOn()`.

## One agent per device: debug and release builds install side-by-side

The native agent's debug build uses `applicationIdSuffix ".debug"`, so
`org.stayturgid.agent` (release) and `org.stayturgid.agent.debug` (debug) are
**different package ids** and install concurrently — each runs its own
`HostService` foreground service, giving two non-dismissable "UserService
bound" notifications and two agents racing to bind Shizuku. `adb install -r`
only ever replaces the _same_ package, so it never clears the other build.

**How to apply:** installing the agent must enforce a single build per device —
force-stop + `pm uninstall` the other variant, and force-stop the keeper's old
processes, _before_ `adb install -r`. This lives in
`control/tools/native-agent/rollout.py:enforce_single_variant()` and the
`just agent-install` recipe; `just agent-dedupe [target]` audits/repairs a
device on demand. The fleet keeps the **debug** build (provisioning's `run-as`
needs a debuggable build). Found on hd8 and s24 (both had release 0.3.x left
over under the newer debug build).

## Silent-failure traps in device probes (found 2026-09-30)

Each of these made a check report the wrong thing for days or weeks with no
error anywhere.

1. **MediaStore renames instead of overwriting.** An app can only see its own
   rows in `MediaStore.Downloads`. After a reinstall, the old install's row
   still holds the name, so an insert lands as `name (N).txt`, and an
   exact-name lookup never finds that row again. At `(31)` MediaStore refuses
   the insert outright ("Failed to build unique file"). s24's heartbeat read 9
   days stale while the agent was healthy; p7a had no heartbeat for 61 days.
   **How to apply:** readers take the newest of the whole `name*.txt` family;
   the writer matches its own rows by `LIKE` prefix; stale family members are
   deleted from outside the app (Termux can).
2. **One NUL byte blinds GNU grep.** A log with a write torn by a crash or
   reboot is treated as binary: grep prints "binary file matches" and
   suppresses every later match. p7a's repair age froze at 2026-09-15.
   **How to apply:** `grep -a` on every device log read. Toybox grep (adb
   shell) is unaffected, which is why the two probe paths disagreed.
3. **`pgrep`/`pkill -f` match their own shell.** When the pattern appears in
   a `bash -c` string or a CFEngine `useshell` command, it is also in that
   shell's own command line: `pgrep` always "finds" it and `pkill` kills the
   shell running it. **How to apply:** write the pattern so it can't match
   its own text (`start_adb[.]py`), or match the process name with
   `pgrep -x`.
4. **CFEngine eats shell `$(...)` inside `returnszero()`** (already noted on
   `check_stayturgid_agent` in `stayturgid.cf`): the command silently never
   runs and the class is never set. **How to apply:** backticks, `expr`,
   `find -mmin` — no `$(`/`${`/`$((` in shell strings CFEngine will scan.

## Termux's adb server connects to the phone's own adbd twice

An adb server scans local odd ports 5555 to 5585 for emulators when it starts.
On a phone that finds its own adbd on 5555 and holds it as `emulator-5554`,
beside the `localhost:5555` the fleet connects. Each transport offers Termux's
key separately, so after "Revoke USB debugging authorisations" the operator
gets a dialog per transport (s24, 2026-10-04: `adb devices` in Termux listed
both rows for the same adbd).

**How to apply:** start Termux's adb server with
`ADB_LOCAL_TRANSPORT_MAX_PORT=5553` (android-tools 37.0.0 honours it; below 5555
it scans nothing). The variable only matters to the process that starts the
server, so it is pinned at every possible first caller: importing
`stayturgid_shell` sets it, and `~/.stayturgid/env` plus the shell profiles
carry it (`stayturgid_adb_local_transport_max_port`). A server already running
from before gets one `adb kill-server` per boot from `adb_connect()`. An
`emulator-5554` dialog stands down the localhost connect just as a
`localhost:5555` one does; the reset waits until no dialog is up, or until the
same retry window that re-raises a localhost dialog has passed.

## A revoke kills the uid-2000 watchdog loop along with Shizuku

The detached Shizuku watchdog loop runs under one of adbd's shell sessions, so
"Revoke USB debugging authorisations" kills it together with the server. The
repair pass that then finds Termux's key unauthorised can only stand down, and
nothing restarts Shizuku until the next pass (s24, 2026-10-04: down 15 minutes
after the operator had accepted Termux's dialog within one).

**How to apply:** the boot loop's sleep between passes watches the shared
`~/.stayturgid/state/adb-auth-wait` marker. While it exists, `adb devices` is
read every 10 s (never `adb connect`); when `localhost:5555` is `device` again
the gate clears the marker and one ordinary repair pass runs, stamped in
`~/.stayturgid/state/adb-reauth-repair` so the same wait never triggers twice.
Without a marker the sleep only stats the file once a minute.

## Control-node Jobber landing-health

Hourly `landing-health` pages Telegram on `--health-check` exit 1. That is **not** "any registered port is down".

**What went wrong:** serial SSH to offline phones (p7a/hd8) hung Jobber ~90s; every registered device port counted as `registered-down`; Jobber's notify snippet is stderr-only so the page was three `site directory` announce lines.

**How to apply:**

1. Read [docs/notes/landing-health.md](landing-health.md) before changing `control/landing/discover.py` or `~/.local/bin/landing-health`.
2. Probe concurrently. Treat `group: devices`/`android` and `must_be_up: false` as expected-offline.
3. Fail only on must-be-up Mac listeners that do not accept TCP, or down `dashboard: true` launchd jobs.
4. Keep the Jobber wrapper dropping `site directory` from stderr so the page is the Summary line.
5. Do not disable the Jobber job to silence a hang.

## A phone on USB with 5555 closed is healed from the Mac, not the phone

On 2026-10-06 s24 sat for 3 h with port 5555 closed, wireless debugging off and Shizuku down. The phone's own repair has no privileged shell in that state and can only log `CLOSED_NO_SHELL`; plugging USB into the Mac did nothing either, because nothing on the Mac acted on a USB-visible phone.

**How to apply:**

1. `control/bin/usb_shizuku_heal.py` runs from `adb_reconnect.py` (launchd, every 5 min per alias). It acts only when the phone's devices.conf serial is listed as `device` (authorised) and either nothing listens on 5555 (read from `/proc/net/tcp{,6}` over USB, so a Mac-side network problem never triggers an adbd restart) or HEADLESS_STATUS is not RUNNING.
2. Steps: `tcpip 5555` (only if not listening), HEADLESS_START (only if not RUNNING), `adb connect <tailscale>:5555`, verify. One attempt per phone per 10 min; log in `~/.config/stayturgid/logs/usb-shizuku-heal.log`; one Hermes notice per heal (failures once per streak).
3. It never touches `unauthorized` devices, dialogs, adb_keys, or hd8/Fire OS rows. `--dry-run [alias ...]` prints the decision; `STAYTURGID_SKIP_USB_HEAL=1` disables it.

## An openssh upgrade leaves the running sshd refusing every login

On 2026-10-08 the 04:15 nightly `apt-get full-upgrade` took openssh 10.5p1 to 10.6p1 on s24 and t2e. The still-running listener handed its host keys to the newly installed `sshd-session`, which logged `parse_hostkeys: parse pubkey: unexpected internal error` and closed every connection before the banner (`kex_exchange_identification: read: Connection reset by peer`). Port 8022 stayed open, so every "is sshd up" probe passed and fleet-watch showed the phones down for about 5 h.

**How to apply:**

1. Both upgrade paths (the nightly `termux-pkg-upgrade.yml` and the `termux_userland` upgrade task) now HUP sshd after an upgrade, so it re-execs the new binary.
2. Signal the listener with `sv hup $PREFIX/var/service/sshd`, never `pkill -HUP sshd`: once sshd has re-exec'd, its process name becomes its full path (truncated to `/data/data/com.`), so `pkill sshd` misses the listener, and it hits the `sshd-session` children instead.
3. To fix it by hand without ssh: `adb shell "run-as com.termux sh -c 'PATH=/data/data/com.termux/files/usr/bin sv restart /data/data/com.termux/files/usr/var/service/sshd'"` (the fleet's Termux is debuggable).

## A Termux sshd that stops accepting looks like a network timeout, not a refusal

On 2026-10-08 s24's `deploy-apks` ended "Termux SSH unavailable": port 8022 timed out from the Mac (Tailscale and LAN) while adb on 5555 worked. `/proc/net/tcp` on the phone showed the 8022 listener with 129 connections queued unaccepted, and `ps` showed `runsv` zombies appearing every few seconds. `sv restart sshd` only logged "got TERM" and changed nothing.

**How to apply:**

1. Look at the listener's queue before blaming the network: `adb shell "grep -i ':1F56 ' /proc/net/tcp /proc/net/tcp6"` (state `0A`, the fifth column is tx:rx queue; a non-zero rx queue means nobody is accepting).
2. `bootstrap_ssh.py` hangs on its `ssh localhost` probe in that state; stop it rather than wait.
3. What healed it: `adb shell am force-stop com.termux`, then `adb shell "run-as com.termux sh -c 'export HOME=/data/data/com.termux/files/home PATH=/data/data/com.termux/files/usr/bin; setsid sh \$HOME/.termux/boot/00-start-services.sh >/dev/null 2>&1 </dev/null &'"`. The root cause (the zombie `runsv` spawn loop) is not found.

## A LAN address in the inventory can belong to another phone

On 2026-11-21 `resolve_adb('hd8')` returned m11 and an install landed on the wrong tablet: hd8's inventory LAN IP (192.168.1.157) is stale, DHCP gave it to m11 (serial HA2PMV18), and the resolver tried the LAN endpoint before Tailscale and trusted whatever `adb connect` attached to.

**How to apply:**

1. Every wireless adb endpoint the Mac resolves from `devices.conf` (scope: item 9) is checked against the inventory USB serial (`ro.serialno`) before it is used; a mismatch or an unreadable serial skips the endpoint and logs it. The check lives in `adb_resolve.endpoint_identity_ok` (collection resolver) and `stayturgid_device.endpoint_identity_ok` (fleet-health, access-monitor, adb_reconnect). A device with no USB serial in the inventory cannot be checked, so none of its wireless endpoints is used (item 2).
2. With a known USB serial the last-resort guess is the Tailscale address (one address per device for good) or the bare alias, never an unconfirmed LAN address. A `devices.conf` row without a USB serial (`-`) is refused for wireless adb altogether: `endpoint_identity_ok` returns false, `resolve_adb` answers the bare alias without probing or connecting, `fire_help_monitor` has no target, and the `control_node` role and `devices_conf_sync.render_row` refuse to render such a row (none exists in the live inventory).
3. A new resolver or monitor that picks an adb endpoint must call the same check. mDNS endpoints are exempt because the service name carries the serial.

The same stale address also reached ssh: `ssh <dev>-lan` was `StrictHostKeyChecking accept-new`, so the first key a reassigned address presented was trusted and remembered under the device's `HostKeyAlias`.

4. Every `<dev>-lan` block now carries `HostKeyAlias <dev>` and `StrictHostKeyChecking yes`: an unknown or changed key fails. The alias entry in `~/.ssh/known_hosts` is copied from the `[tailscale-ip]:port` entry the deploy scanned over Tailscale, by the `control_node` role and by `lan_ips.pin_known_hosts` on every fleet-health run, so existing setups migrate without a manual step (the alias ends up with exactly the Tailscale-trusted keys: any other line under it, of any key type or hashed, is removed, and with no Tailscale entry to copy the alias lines are removed so the check fails closed). The CA host certificate (principal `<dev>`) also validates through the alias.
5. One address belongs to one device. `lan_ips.dedupe_state` drops the older claim when two state entries hold the same address; a device without a live address loses its `<dev>-lan` block and its `devices.conf` column (`-`) when another device's live entry holds that address, in the templates and in the rewrites alike.
6. The phone-side peer ssh (`stayturgid_peer_bootstrap._ssh_help`) and the phone's `mac-lan` block (`et_mac.render_device_ssh_config`, `ssh_config_control_et.j2`) are pinned the same way: `HostKeyAlias <peer name>` and `StrictHostKeyChecking yes`, never accept-new, on both the LAN and the Tailscale endpoint. OpenSSH looks a `HostKeyAlias` up bare (it never adds the port), so the phone's `known_hosts` needs a plain `<name>` line: the SSH mesh writes one per phone peer (`known_hosts_mesh.j2`), and the `termux_userland` control-ET tasks write `mac` from a Tailscale scan of the control node. A stayturgid-CA host certificate with the name as a principal validates as well. A phone needs one redeploy of the termux role, and one refresh of `peers`, before the new options find their keys; until then peer help fails closed.
7. A device with no usable LAN address gets a tombstone `Host <dev>-lan` block (`lan_ips.tombstone_lines`, the same text in `ssh_config_stayturgid.j2`): its HostName is under `.invalid` and says why, `ProxyCommand none` and `ProxyJump none` stop a later catch-all block from routing it, so `ssh <dev>-lan` fails with "Could not resolve hostname" instead of falling through. A live address replaces the tombstone with a real block.
8. The alias pin in the `control_node` role is one task running `lan_ips.py pin-known-hosts`: an atomic rewrite (temp file, rename) that changes nothing, and reports `ok`, when the alias already holds exactly the trusted keys. The earlier drop-then-add pair reported changed on every deploy and left the alias empty between the two.
9. Scope of the identity check: it covers the endpoints the Mac resolves from `devices.conf`. The Tailscale last-resort guess for a row with a serial stays unverified (a Tailscale address belongs to one device for good), as do operator-driven rollout tools. The peer-help adb target is identity-checked too (#328): the requester passes `peers.json` `self.usb_serial` as `--serial` through the ForceCommand, and `stayturgid_peer_help.py` / `fire_peer_help.py` read `ro.serialno` after `adb connect` before any verb runs, refusing on a mismatch, an unreadable serial or a missing/malformed `--serial` (and `adb disconnect`ing only a transport that request created, never one the helper's adb server already held), and only drive `IPv4:5555` targets (never loopback or a USB serial); a requester with no usable `usb_serial` asks no helper. The requester and both helpers must be deployed together (an old helper rejects `--serial`; a new helper rejects a request without it).

## `wm fixed-to-user-rotation enabled` kills Auto-rotate QS tiles, and ZUI hides `rotation` on substring match

On 2026-11-24 m11 (Lenovo Idea Tab 11 / TB336FU, ZUI 17.5, Android 16) lost its system Quick Settings rotation control after the 2026-11-20 onboarding changes:

1. **Why the system `rotation` ("Auto-rotate") tile vanished from the QS editor:** ZUI's `TileQueryHelper.queryTiles()` filters `quick_settings_tiles_stock` with raw `String.contains(tileSpec)` against `Settings.Secure.sysui_qs_tiles` instead of an exact token check. An uninstalled third-party tile tombstone (`custom(dev.caceresenzo.rotationcontrol/.tile.RotationTileService)`) kept in `sysui_qs_tiles` matched the substring `"rotation"` and suppressed the stock `rotation` tile from the editor. Clearing the tombstone or adding `rotation` directly to `sysui_qs_tiles` restores it (`QSTileListLog`: `Tile P(rotation) created`).
2. **Why `wm fixed-to-user-rotation enabled` breaks the tile even when shown:** in AOSP `DisplayRotation.java`, `FIXED_TO_USER_ROTATION_ENABLED` makes `isFixedToUserRotation()` unconditionally true, forcing `needSensorRunning()` to return `false` (`dev_orient` stays off) and `rotationForOrientation()` to return `mUserRotation` even when `accelerometer_rotation=1` (`wm user-rotation free`). Tapping the Auto-rotate tile flips the setting but never rotates the screen (and kills the floating rotate-suggestion button).
3. **How to apply:** `model_idea_tab_11.yml` keeps `wm fixed-to-user-rotation default` and `camera_autorotate=0`, and does not overwrite `accelerometer_rotation` or `user_rotation` on deploy so manual Quick Settings rotation choices survive fleet deploys while `Settings.System` persists the user's lock across reboots.
