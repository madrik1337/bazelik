# bazelik

Build iOS apps with Bazel on a Windows PC. No Mac needed.

[xtool](https://github.com/xtool-org/xtool) does this for SwiftPM packages; bazelik does it for projects that build
with Bazel and [rules_apple](https://github.com/bazelbuild/rules_apple). It sets up WSL2, connects a Linux toolchain for
Apple platforms to your project, builds an `.ipa` for real devices, signs it and installs it over USB.

```bat
bazelik.cmd clone https://github.com/you/your-app.git
bazelik.cmd init your-app --target //app:App
bazelik.cmd build your-app
bazelik.cmd renew
bazelik.cmd sign
bazelik.cmd install
```

Your repository needs no changes: the toolchain is connected in a copy of it.

## What works

- Swift, SwiftUI and its macros, Objective-C, C++, Metal shaders, asset catalogs (PDF and SVG images and Icon Composer
  icons included), string catalogs, frameworks and app extensions.
- Device builds (`arm64`). Simulator builds and watch apps are not supported.
- Not supported in Metal: `[[stitchable]]` and `[[visible]]` functions, which SwiftUI's `colorEffect`, `distortionEffect`
  and `layerEffect` need. The build stops with an error at such a shader.
- Tested with the [example](examples/HelloWorld) and with one large app: 10,000 build actions with 800 Swift modules,
  Rust, C++ and FFmpeg, 40 minutes from scratch on a 6-core PC and about a minute after a one-file change.

Installing from Windows, `renew`, and `sdk` with a real Xcode archive are new and have had little testing. Please report
what breaks.

## Requirements

- 64-bit Windows 11 with virtualization on. Windows 10 version 2004 (build 19041) or newer should work too, but is
  untested.
- 16 GB of memory for a small app, more for a large one, and 30 GB of disk plus what your project's build takes.
- An Xcode archive from Apple, for the iOS SDK. A free Apple ID is enough to download it.
- A project that uses Bazel modules (`MODULE.bazel`). `WORKSPACE`-only projects are not supported.

## Set up the PC

1. Copy this folder to the PC. In a terminal opened with **Run as administrator**, run:

   ```bat
   bazelik.cmd setup
   ```

   The first run turns WSL2 on and asks for a restart; run it again after that. It creates a separate WSL distribution
   named `bazelik` that cannot see your Windows drives, and installs Swift and the toolchain in it.

2. Download Xcode 27.1, the tested version, or 27.3 (`.xip` or `.aea`) in a browser from
   [developer.apple.com/download/all](https://developer.apple.com/download/all/?q=Xcode) and take the SDK out of it:

   ```bat
   bazelik.cmd sdk C:\Users\me\Downloads\Xcode_27.3.xip
   ```

   Apple's signature on the archive is checked first.

3. `bazelik.cmd doctor` shows what is installed and what is missing.

## Build

```bat
bazelik.cmd clone https://github.com/you/your-app.git
bazelik.cmd init your-app --target //app:App
bazelik.cmd build your-app
```

`init` takes the label of your `ios_application` and writes `.bazelik/build.json` into the project. The finished
`.ipa` lands in the `out` folder beside `bazelik.cmd`. No provisioning profile is needed to build.

Only files that git tracks are built. Projects live inside the distribution; open them in a Windows editor at
`\\wsl.localhost\bazelik\home\builder\src`. `bazelik.cmd shell your-app` opens a terminal there, for `git pull` and
the like. For private GitHub repositories, run `gh auth login` and `gh auth setup-git` in that terminal once.

To try the example, open `bazelik.cmd shell` and run:

```bash
cp -r /opt/bazelik/app/examples/HelloWorld . && cd HelloWorld && git init && git add -A
```

Then run `bazelik.cmd build HelloWorld`.

### Project settings

`.bazelik/build.json`:

| Key | Meaning |
|---|---|
| `target` | the `ios_application` to build |
| `flags` | Bazel flags for every build |
| `bazel` | Bazel version; by default the one in `.bazelversion` if it is 8.8 or newer, else 9.2.0 |
| `artifact` | path of the `.ipa`, if it is not the target's default output |
| `keep` | paths in the build tree that syncing leaves alone, such as generated configuration |
| `wiring` | `false` if your overlay connects the toolchain itself |

Add flags to a single build with `--flag=--define=key=value`. `--keep-going` collects every error and `--analyze` stops
before compiling.

### Overlays

Many projects build as they are. Others assume a Mac somewhere: a script that calls `xcode-select`, a prebuilt macOS
tool, a header included with the wrong case. Put the fixes into these files instead of your sources:

- **`.bazelik/overlay.patch`** is applied to the copy before every build, with `git apply`. The build stops if it no
  longer fits.
- **`.bazelik/configure.sh`** runs in the build tree when you call `bazelik.cmd configure`. Use it to generate
  files that are not in git, and list them in `keep`.

bazelik pins `rules_apple`, `rules_swift` and `apple_support` to the versions the toolchain needs. If your
`MODULE.bazel` already overrides one of them, take that override out in `overlay.patch`.

To keep the settings out of the project, put the same files into `projects\<name>` in this folder, which git ignores.

## Sign and install

### Get a certificate and profiles

**With an Apple ID**, free or paid:

```bat
bazelik.cmd renew
```

It signs in to Apple, creates a certificate the first time, registers the bundle ids and app groups of the last build and
stores the profiles. If an iPhone is connected, it registers that too. A free account's profiles last 7 days: run
`renew`, `sign` and `install` again to extend them. The app and its data stay.

Before you use it, know that:

- Your password is asked every time and never stored.
- Apple offers no public way to do this without Xcode. `renew` uses the private one through
  [isideload](https://github.com/nab138/isideload), which can break at any time. Some users of similar tools have
  reported locked accounts, so consider a separate Apple ID.
- The login needs a made-up machine identity, which comes from a third-party server, `ani.iloader.app`. It receives
  neither your Apple ID nor your password.
- Apple limits the number of certificates. If the limit is reached, you choose which one to revoke. Apps signed with it
  stop working, on every computer.

**With files you already have**, for example a paid account's from developer.apple.com:

```bat
bazelik.cmd identity C:\keys\development.p12
bazelik.cmd profile C:\keys\App.mobileprovision
```

The key is stored inside the distribution, readable only by its build user.

### Install

```bat
bazelik.cmd sign
bazelik.cmd install
```

Windows needs Apple's USB driver: install iTunes from [apple.com](https://www.apple.com/itunes/download/win64), not from
the Microsoft Store. `bazelik.cmd phone` shows whether the iPhone is found. Turn on Developer Mode on the iPhone under
Settings → Privacy & Security.

If you prefer another sideloading program, `bazelik.cmd sign --for-sideloading` prepares an `.ipa` for it.

## Commands

| Command | What it does |
|---|---|
| `setup` | prepare the PC; safe to run again |
| `doctor` | show what is installed and what is missing |
| `sdk <archive>` | take the iOS SDK from an Xcode archive |
| `clone <url>` | clone a repository into the distribution |
| `init <project> --target <label>` | write the project's settings |
| `build [project]` | build the `.ipa` |
| `status [project]` | progress and errors of the last build |
| `configure [project]` | run the project's `configure.sh` |
| `renew` | certificate and profiles with an Apple ID |
| `identity <p12>`, `profile <file>` | store a key or a profile you have |
| `sign`, `install`, `phone` | sign, install, show the connected iPhone |
| `shell [project]` | open a terminal in the distribution |
| `isolate`, `packages`, `swift`, `toolchain` | the steps of `setup` one by one |
| `sync`, `exec`, `pull` | copy sources, run a command, copy a file out |

`[project]` may be left out when there is only one.

## How it works

- The compiler is swift.org's Swift for Linux, with LLVM's clang and linker. Apple's resource tools (`actool`, `ibtool`,
  `metal`, `codesign` and others) are replaced by the open ones of
  [rules_applecross](https://github.com/apple-cross-toolchain/rules_applecross), pinned to one commit.
- `toolchain/` holds our patches to it: device-only SDKs, alternate Icon Composer icons, and more of the Metal language.
- `lib/wiring.py` adds the toolchain to the build copy's `MODULE.bazel` and `.bazelrc`.
- `lib/unwind.py` repairs an LLVM linker defect that would make some C++ exceptions crash the app.
- `signer/` is the program behind `renew`.

Code compiled this way behaves like Xcode's but is not identical to it, and some vector images differ slightly at the
edges. Test on a device before you ship.

Run the tests with `python3 -m unittest discover tests`.

## License

bazelik is under the [MIT License](LICENSE). The patches in `toolchain/` and `patches/` change
[rules_applecross](https://github.com/apple-cross-toolchain/rules_applecross) and
[rules_apple](https://github.com/bazelbuild/rules_apple), so they are under those projects' Apache License 2.0; a copy is
in each folder.

The iOS SDK belongs to Apple. Its license governs your use of it; do not publish copies. bazelik contains no Apple
files and is not affiliated with Apple.
