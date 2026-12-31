# Guide for AI assistants

bazelik builds iOS apps with Bazel on a Windows PC, without a Mac. The user-facing manual is [README.md](README.md); this
file tells you how to use the tool well and how to change it safely.

In PowerShell write `.\bazelik.cmd` instead of `bazelik.cmd`.

- **Building someone's app with bazelik:** read "The model", "Rules", "Build a project" and "When a build fails".
- **Changing bazelik itself:** read "The model", "Rules" and "Work on bazelik".

## The model

```
Windows   bazelik.cmd -> windows/bazelik.ps1       copies this folder into WSL, then starts the driver
WSL       bazelik.py (the driver) -> Bazel         distribution "bazelik", user "builder", no access to Windows drives
```

Places inside the distribution:

| Path | What it is |
|---|---|
| `~/src/<project>` | the git checkout. The only place to edit an app's sources |
| `~/work/<project>/source` | copy of the files git tracks, refreshed by every build |
| `~/work/<project>/tree` | what Bazel builds: `source` + `overlay.patch` + the toolchain wiring |
| `~/work/<project>/build.log` | complete log of the last build |
| `~/out` | finished `.ipa` files; also fetched into `out\` on Windows |
| `/opt/bazelik/app` | copy of this folder, replaced by nearly every command |
| `/opt/bazelik/rules_applecross`, `Xcode.app`, `swift` | the installed toolchain and SDK |

Never edit `source`, `tree` or `/opt/bazelik/app`. Changes to `tree` and `app` are overwritten. A change to `source` is worse:
it goes unnoticed and stays in every build until `sync --full`. A new file in a checkout is invisible to the build until
`git add`.

From Windows, the distribution's files are at `\\wsl.localhost\bazelik\home\builder\...`.

## Rules

1. **Leave Apple logins and secrets to the user.** `renew` asks for an Apple ID, its password and a code; `identity` asks
   for the `.p12` password. Tell the user which command to run in their own terminal. Never ask for these values in chat,
   type them or pass them on a command line. Before the first `renew`, point the user to the warnings in the README.
2. **Revoking a certificate is the user's decision.** It stops apps signed with it on every computer.
3. **Ask before** `setup` (changes Windows features and may need a restart), `install` (replaces the app on the phone) and
   anything that deletes `~/src`. Name the exact `.ipa` when you ask about `install`.
4. **Builds are long.** A first build of a large app can take most of an hour and use every core. Do not start one for a
   change that needs none, such as documentation.
5. **Never commit** `*.local.json`, `*.local.md`, `projects/`, keys or profiles. `.gitignore` covers them; do not force-add.
6. **A finished build is not a working app.** Check the contents (below), and say plainly what was not tested on a device.

## Build a project

Run the commands in a Windows terminal, in this folder:

```bat
bazelik.cmd doctor
bazelik.cmd clone https://github.com/you/your-app.git
bazelik.cmd init your-app --target //app:App
bazelik.cmd build your-app --analyze
bazelik.cmd build your-app --keep-going
```

- `doctor` exits with 0 when everything is installed; otherwise each `MISSING` line names the command that fixes it.
- `init` needs the label of the `ios_application`. Find it by searching the project's `BUILD` files.
- `--analyze` catches module, override and visibility errors in a minute or so, before anything compiles.
- `--keep-going` collects every error in one run. Prefer it while adapting a project.
- `build` prints only a summary when it ends. Run it in the background and use `bazelik.cmd status your-app` for progress.
  If your terminal times out, Bazel may still be running: check `status` before anything else.
- Never start two builds of one project. Nothing prevents it, and the second overwrites the first one's tree and log.
- On success it exits with 0 and prints the path of the `.ipa`.
- Put flags that contain a label (`//a:b`) into `build.json`. PowerShell may split an argument such as `--x=//a:b` at the
  colon. `--target //app:App`, with a space, is safe.

Settings live in the project's `.bazelik/build.json`; the README lists the keys. Use `projects\<name>\` in this folder
instead when the project itself must not change.

### Check the result

Unzip the `.ipa` and look for what is missing rather than trusting the exit code:

- `Assets.car` exists if the app has asset catalogs, and app icons are in it;
- no `.metallib` is empty or 96 bytes (an empty library), unless its source defines no functions;
- the launch screen (`*.nib`, or `UILaunchScreen` in `Info.plist`) is there; without it the app runs letterboxed;
- every extension is in `PlugIns` and every framework in `Frameworks`.

If a build made on a Mac is available, compare the two file lists.

## When a build fails

First see where it stopped. Errors before Bazel starts, such as a patch that no longer applies or a conflicting override,
appear only in the output of `build`; the log and `status` still describe the previous build then.

For everything else read the log, not the summary. `status` lists the failed actions; the reason follows each `ERROR:` line:

```bat
bazelik.cmd exec "grep -n -A 40 '^ERROR:' ~/work/your-app/build.log | cut -c1-300 | head -200"
```

`exec` with one quoted argument runs it as a bash line, with `~`, pipes and `&&`. Use single quotes inside it and avoid `%`.
It needs no terminal, so prefer it to `bazelik.cmd shell`, which opens an interactive one.

Fix the first real cause. Fix it in the app's sources if it is a genuine bug there, and in `.bazelik/overlay.patch` if it
is only an assumption about macOS.

| Symptom | Cause and fix |
|---|---|
| `MODULE.bazel overrides rules_apple itself` | bazelik pins `rules_apple`, `rules_swift` and `apple_support`. Remove the project's override in the overlay |
| `xcode-select: command not found` in a genrule | add the environment below to the genrule |
| `ld: unrecognised emulation mode: llvm` | clang found GNU `ld`: the same environment sets lld |
| a genrule cannot find the SDK after `cd` | `DEVELOPER_DIR` is relative to Bazel's working directory: the same environment makes it absolute |
| `sysctl: not found`, or `make` starting endless jobs | use `getconf _NPROCESSORS_ONLN` |
| `sed: can't read ...` after `sed -i ''` | GNU sed takes `sed -i` without the empty argument |
| a syntax error in a script run with `sh` | `sh` is dash here: run the script with `bash` |
| `Exec format error` | a prebuilt macOS tool: use its Linux x86_64 build |
| `'endian.h' file not found` or similar | the file system is case-sensitive: write the name as the SDK does (`Endian.h`) |
| `incompatible pointer types` and other new errors in Objective-C | LLVM's clang is newer than Apple's: add `-Wno-error=<flag>` to that target only |
| a Swift tool that runs during the build lacks a module | it is compiled for Linux: `Darwin`, `zlib` and Apple frameworks are not there |
| `this SDK is not supported by the compiler` | the SDK needs another Swift: see "Versions" |
| `[[stitchable]] and [[visible]] functions are not supported` | a limit of the Metal port. There is no workaround short of removing the shader |
| `... is not supported by this actool` (or `ibtool`) | the message names the file and the reason. Simplify that asset, or extend the tool |
| `overlay.patch no longer applies` | the project changed: rebuild the patch |

Do not silence a tool that refuses its input. rules_applecross has `RULES_APPLECROSS_RELAX_*` switches, and some of them
turn an error into a missing file: `RULES_APPLECROSS_RELAX_IBTOOL` skips a launch screen without failing the build. The
five that `lib/wiring.py` sets are deliberate; do not add others to get past an error.

### Environment for genrules that call Xcode's tools

Put this into the overlay as `bazel/apple_genrule.bzl`, with an empty `bazel/BUILD.bazel` if that package does not exist.
Then `load("//bazel:apple_genrule.bzl", "APPLE_GENRULE_ENV")` and write `cmd_bash = APPLE_GENRULE_ENV + """..."""`:

```starlark
APPLE_GENRULE_ENV = """
if [ "$$(uname -s)" = "Linux" ] && [ -n "$${DEVELOPER_DIR:-}" ]; then
    export DEVELOPER_DIR="$$(cd "$$DEVELOPER_DIR" && pwd)"
    export PATH="/usr/local/bin:/usr/bin:/bin:$$DEVELOPER_DIR/Toolchains/XcodeDefault.xctoolchain/usr/bin"
    xcode-select() { echo "$$DEVELOPER_DIR"; }
    export -f xcode-select
    export CCC_OVERRIDE_OPTIONS="#+-fuse-ld=lld +-Wno-unused-command-line-argument"
fi
"""
```

The `xcode-select` function reaches only scripts run with `bash`. Compile for the device explicitly in them, with `--target=arm64-apple-ios<minimum version>` beside `-arch arm64`.

### Make or update an overlay

After the project has been synced once, inside the distribution:

```bash
cd ~/work/your-app && rm -rf edit && cp -r source edit && cd edit
git init -q && git add -A -f && git write-tree > .git/base   # remembers the untouched sources
git apply ~/src/your-app/.bazelik/overlay.patch              # only if there is one already
```

If `git apply` fails, stop: go on only after `git apply --reject`, merging what the `.rej` files hold and deleting them.
Otherwise the old fixes are lost. Edit the files in `edit`, then:

```bash
cd ~/work/your-app/edit && git add -A -f && git diff --cached --binary $(cat .git/base) > ../new.patch
mkdir -p ~/src/your-app/.bazelik && mv ../new.patch ~/src/your-app/.bazelik/overlay.patch
cd .. && rm -rf edit
```

A Windows editor can open these files through `\\wsl.localhost`; save them with LF line endings.
Keep `bazelik/`, `MODULE.bazel` includes and `.bazelrc` imports out of the patch: the wiring adds them after it.

## Sign and install

After a build the user runs `renew`, or `identity` and `profile`; see Rules. `renew` takes the bundle ids from the last build,
and is needed again when the profiles expire. Then you can run `bazelik.cmd sign`, and `bazelik.cmd install` once the user
agrees. `sign` takes the last build of any project and `install` the newest signed `.ipa` in `out\`, so check that it is the
right one. `phone` and `install` download pymobiledevice3 on first use. `sign` keeps only the entitlements the profile allows, so a capability missing from the app usually
means a profile without it. Free accounts' profiles expire after 7 days.

## Work on bazelik

| File | Role |
|---|---|
| `bazelik.cmd`, `windows/bazelik.ps1` | launcher: installs WSL, moves files in and out, talks to the iPhone |
| `bazelik.py` | the driver: set-up steps, syncing, build trees, running Bazel |
| `lib/wiring.py` | connects the toolchain to a project's `MODULE.bazel` and `.bazelrc` |
| `lib/signing.py` | keys, profiles, entitlements, `renew`, `sign` |
| `lib/unwind.py` | repairs exception tables that `ld64.lld` breaks |
| `lib/xcode_sdk.py` | checks an Xcode archive's signature and unpacks the SDK |
| `lib/common.py` | settings: `bazelik.json`, then `bazelik.local.json` over it |
| `signer/` | Rust program that talks to Apple for `renew` |
| `toolchain/*.patch` | our changes to rules_applecross, applied by the `toolchain` command |
| `patches/*.patch` | our changes to rules_apple, applied inside every wired project |
| `examples/HelloWorld` | small app with Objective-C++, assets and a widget |

Check every change with the tests, which need neither Windows nor a network:

```bash
python3 -m unittest discover tests
```

`cargo test` in `signer/` tests the renewal program on Linux. Build the example only when a change touches the wiring, the toolchain
or the build itself. Add a test for logic that can run offline.

### Things that break easily

- **The driver runs in two places.** `LOCAL` is true inside the distribution, and on any other Linux machine. On a Mac,
  `python3 bazelik.py build <checkout> --output <file>` reaches the PC remotely; `clone`, `identity`, `profile` and `renew`
  refuse there, and `sdk` and `sign` use the Mac's own Xcode and keychain. Send every shell script through `wsl()`, which
  handles both places and the quoting. From a Mac a script must stay under about 5,800 bytes, a limit of `cmd.exe`.
- **New shell templates use `@NAME@`** and `fill()`. Replacing bare words, as `swift` and `sdk` still do, once broke a longer
  word. Quote paths with `shlex.quote`.
- **The launcher targets Windows PowerShell 5.1.** No `&&`, `??` or ternaries. It re-encodes piped data, so binary files go
  through `Start-Process` with redirected handles. Keep the file ASCII.
- **Isolation is deliberate.** The toolchain runs third-party binaries, so the distribution must not see Windows drives or
  start Windows programs. Files cross only through the launcher.
- **Line endings.** `.gitattributes` keeps LF everywhere but `.cmd` and `.ps1`. CRLF breaks the patches.
- **Patches that touch several files need `diff --git` headers.** Bazel's patch parser merges the files otherwise.
- **An installed toolchain does not follow `toolchain/`.** After changing a patch there, run `bazelik.cmd toolchain`. It
  compiles for a few minutes, runs no tests, and changes the toolchain of every project.
- **Fail loudly.** A tool that cannot handle its input must stop the build. Silent omissions reach the user's phone.
- **Secrets.** Passwords are read from the terminal and never stored, logged or passed as arguments. Files under
  `~/.config/bazelik` are readable by their owner only.

### Change a tool of the toolchain

`toolchain/02` and `03` patch the Rust sources of `actool` and `metal` in rules_applecross. To change one, clone
rules_applecross at `applecross_commit` into a new folder, apply the patches before it and commit them, apply the patch itself,
edit the crate under `tools/apple_tools/crates` and add a test there. Run the crate's tests, then write the patch again with
`git diff --binary`. Compare the output with Xcode's when a Mac is at hand.

### Versions

These are tied together in `bazelik.json`:

- `applecross_commit` pins rules_applecross. The versions of `rules_apple`, `rules_swift` and `apple_support` and the
  `rules_apple` patches are read from its `MODULE.bazel`. To move the pin, set the full 40-character hash, check that
  `toolchain/*.patch` and `patches/*.patch` still apply, run `bazelik.cmd toolchain`, then build the example. `doctor` checks
  that a toolchain is there, not which one.
- `swift_version` must be listed in rules_applecross's `toolchain/xcode_versions.bzl` and suit the SDK. Swift 6.4.4 works
  with the iOS 27.1 SDK. `xcode_sdk.py` prints the Swift version that built an SDK.
- `bazel_version` is used when a project names no Bazel version or one older than 8.8. `bazel` in `build.json` overrides both.

### Style

Match the code around you: Python's standard library only, no new dependencies, lines of about 120 characters, comments that
say why. Messages and documentation are in plain English. Update the README when a command, a requirement or a limit
changes, and state only what has been tested.

### Known limits

Device builds for `arm64` only. No simulator, no watch apps, no `WORKSPACE`-only projects. Installing from Windows, `renew`
against Apple's servers and `sdk` with a real Xcode archive have had little or no testing: treat their first use as a test
and report exactly what happened.
