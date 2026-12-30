#!/usr/bin/env python3
"""bazelik: build Bazel iOS projects on a Windows PC, inside WSL2.

Everything runs in one dedicated WSL distribution, which sees neither the Windows
drives nor Windows programs. This file is the driver in both places: on the PC,
where bazelik.cmd starts it inside the distribution, and on another computer,
where it reaches the PC over SSH (bazelik.local.json: host, user, key).

A project is a git checkout: a path or, on the PC, the name of a folder in ~/src.
"""

import argparse
import base64
import json
import os
import platform
import re
import shlex
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "lib"))
import signing
from common import CONFIG, HERE, HOME, LOCAL, ROOT, stop

WSL = r'"C:\Program Files\WSL\wsl.exe"'
APP = ROOT + "/app"


# ---- reaching the distribution


def ssh(remote_command, **kwargs):
    if not CONFIG.get("host"):
        stop("no PC to connect to: set host, user and key in bazelik.local.json")
    key = ["-i", os.path.expanduser(CONFIG["key"]), "-o", "IdentitiesOnly=yes"] if CONFIG.get("key") else []
    return subprocess.run(
        ["ssh", *key, "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "ServerAliveInterval=30",
         "{}@{}".format(CONFIG["user"], CONFIG["host"]), remote_command], **kwargs)


def wsl(script, user=None, stdin=None, **kwargs):
    """Runs a bash script in the distribution.

    From another computer cmd.exe, wsl.exe and bash each have quoting rules of their own, so the script travels as
    base64 in an argument with no character any of them treats specially inside double quotes. That also leaves
    stdin free for data.
    """
    stdin = stdin if stdin is not None else subprocess.DEVNULL
    if LOCAL:
        command, name = ["bash", "-c", script], user or CONFIG["wsl_user"]
        if os.getuid() == 0 and name != "root":
            command = ["runuser", "-u", name, "--"] + command
        elif os.getuid() != 0 and name == "root":
            stop("this command needs root: start it with bazelik.cmd on Windows")
        return subprocess.run(command, stdin=stdin, **kwargs)
    encoded = base64.b64encode(script.encode()).decode()
    command = ("{} -d {} -u {} --cd / --exec python3 -c \"import base64,os;"
               "os.execvp('bash',['bash','-c',base64.b64decode('{}').decode()])\"").format(
        WSL, CONFIG["distro"], user or CONFIG["wsl_user"], encoded)
    if len(command) > 8000:
        stop("script too long for cmd.exe: {} characters".format(len(command)))
    return ssh(command, stdin=stdin, **kwargs)


def check(result, what):
    if result.returncode != 0:
        stop("{} failed (exit {})".format(what, result.returncode))
    return result


def fill(script, **values):
    for name, value in values.items():
        script = script.replace("@{}@".format(name), str(value))
    return script


def send_file(local, remote):
    with open(local, "rb") as f:
        check(wsl("mkdir -p {0} && cat > {1}".format(
            shlex.quote(os.path.dirname(remote)), shlex.quote(remote)), stdin=f), "sending " + local)


def send_tar(directory, names, remote_script):
    """Pipes a gzipped tar of `names` (relative to `directory`) into a remote script."""
    with tempfile.NamedTemporaryFile() as listing:
        listing.write(b"".join(os.fsencode(n) + b"\0" for n in names))
        listing.flush()
        tar = subprocess.Popen(
            ["tar", "--no-xattrs"] + ([] if LOCAL else ["--no-mac-metadata", "--no-fflags"]) +
            ["--null", "-T", listing.name, "-czf", "-"],
            cwd=directory, stdout=subprocess.PIPE, env=dict(os.environ, COPYFILE_DISABLE="1"))
        result = wsl(remote_script, stdin=tar.stdout)
        tar.stdout.close()
        if tar.wait() != 0:
            stop("tar failed")
    check(result, "receiving files")


def send_app():
    """Brings the distribution's copy of bazelik up to date; on the PC the launcher has done it."""
    if LOCAL:
        return
    names = [n for n in ("bazelik.json", "bazelik.py", "lib", "patches", "toolchain", "signer", "projects")
             if os.path.exists(os.path.join(HERE, n))]
    send_tar(HERE, names, fill("set -e; rm -rf @APP@.new; mkdir -p @APP@.new; tar xzf - -C @APP@.new; "
                               "rm -rf @APP@; mv @APP@.new @APP@", APP=APP))


# ---- setting the distribution up


def doctor(_):
    return wsl(fill(r'''
cd @ROOT@ 2>/dev/null || { echo "missing   @ROOT@"; exit 1; }
echo "distro    $(. /etc/os-release; echo $PRETTY_NAME), $(nproc) threads, $(free -g | awk 'NR==2{print $2}') GB"
echo "free      $(df -h --output=avail / | tail -1 | tr -d ' ')"
bad=0
if mount | grep -qE ' type (9p|drvfs) .*[A-Z]:'; then echo "isolation MISSING: Windows drives are mounted (run: isolate)"; bad=1; else echo "isolation ok"; fi
if v=$(swift/usr/bin/swiftc --version 2>&1 | head -1); then echo "swift     $v"; else echo "swift     MISSING (run: swift)"; bad=1; fi
s=Xcode.app/Contents/Developer/Platforms/iPhoneOS.platform/Developer/SDKs/iPhoneOS.sdk/SDKSettings.json
if test -f $s; then echo "ios sdk   $(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["Version"])' $s)"; else echo "ios sdk   MISSING (run: sdk)"; bad=1; fi
if test -x rules_applecross/ported-overrides/metal; then echo "toolchain ok"; else echo "toolchain MISSING (run: toolchain)"; bad=1; fi
for t in cmake ninja meson perl gperf nasm patch zip unzip openssl gh; do command -v $t >/dev/null || { echo "package   MISSING $t (run: packages)"; bad=1; }; done
test -x ~/.cargo/bin/cargo || { echo "rust      MISSING (run: packages)"; bad=1; }
exit $bad
''', ROOT=ROOT)).returncode


def isolate(_):
    check(wsl(fill(r'''cat > /etc/wsl.conf <<X
[boot]
systemd=true
[user]
default=@USER@
[automount]
enabled=false
mountFsTab=false
[interop]
enabled=false
appendWindowsPath=false
X
''', USER=CONFIG["wsl_user"]), user="root"), "writing wsl.conf")
    if not LOCAL:  # On the PC the launcher restarts it, once this process is gone.
        check(ssh(WSL + " --terminate " + CONFIG["distro"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL),
              "restarting the distribution")
    print("isolated")


PACKAGES = """git gh curl zip unzip python3 build-essential binutils libncurses-dev libcurl4-openssl-dev
libedit2 libsqlite3-0 libxml2-dev libz3-dev pkg-config tzdata zlib1g-dev libstdc++-13-dev
libpython3-dev rsync zstd xz-utils nasm yasm gperf perl patch meson ninja-build cmake autoconf
automake libtool jq file openssl gnupg""".split()


def packages(_):
    check(wsl("set -e; export DEBIAN_FRONTEND=noninteractive; apt-get update -qq; "
              "apt-get install -y -qq {} >/dev/null".format(" ".join(PACKAGES)), user="root"), "installing packages")
    # For `renew`, whose program is compiled here.
    check(wsl("test -x ~/.cargo/bin/cargo || { set -e; s=$(mktemp); curl -fsSL https://sh.rustup.rs -o $s; "
              "sh $s -y --profile minimal --no-modify-path >/dev/null 2>&1; rm $s; }"), "installing Rust")
    print("installed")


def swift(_):
    script = r'''set -e
mkdir -p ROOT/dl; cd ROOT/dl
if ../swift/usr/bin/swiftc --version 2>/dev/null | grep -q "Swift version VERSION "; then echo "Swift VERSION is already installed"; exit 0; fi
u=https://download.swift.org/swift-VERSION-release/ubuntu2404/swift-VERSION-RELEASE/swift-VERSION-RELEASE-ubuntu24.04.tar.gz
curl -fsSL -o swift.tgz $u
curl -fsSL -o swift.tgz.sig $u.sig
curl -fsSL --compressed -o keys.asc https://www.swift.org/keys/all-keys.asc
export GNUPGHOME=$(mktemp -d); trap 'rm -rf "$GNUPGHOME" ROOT/dl' EXIT
gpg --batch -q --import keys.asc
gpg --batch --status-fd 1 --verify swift.tgz.sig swift.tgz 2>/dev/null | grep -q "^\[GNUPG:\] VALIDSIG FINGERPRINT" || { echo "BAD SIGNATURE, not installed"; exit 1; }
rm -rf swift.new; mkdir swift.new; tar xzf swift.tgz -C swift.new --strip-components=1
rm -rf ../swift; mv swift.new ../swift; rm swift.tgz
../swift/usr/bin/swiftc --version
'''.replace("ROOT", ROOT).replace("VERSION", CONFIG["swift_version"]).replace(
        "FINGERPRINT", CONFIG["swift_key_fingerprint"])
    check(wsl(script), "installing Swift")


SDK_PARTS = [
    "Info.plist",
    "version.plist",
    "Developer/Platforms/iPhoneOS.platform/Info.plist",
    "Developer/Platforms/iPhoneOS.platform/version.plist",
    "Developer/Platforms/iPhoneOS.platform/Developer/SDKs",
    "Developer/Platforms/iPhoneOS.platform/Developer/usr/lib",
    "Developer/Toolchains/XcodeDefault.xctoolchain/ToolchainInfo.plist",
    "Developer/Toolchains/XcodeDefault.xctoolchain/usr/include",
    "Developer/Toolchains/XcodeDefault.xctoolchain/usr/lib/clang",
    "Developer/Toolchains/XcodeDefault.xctoolchain/usr/lib/swift/apinotes",
    "Developer/Toolchains/XcodeDefault.xctoolchain/usr/lib/swift/clang",
    "Developer/Toolchains/XcodeDefault.xctoolchain/usr/lib/swift/iphoneos",
    "Developer/Toolchains/XcodeDefault.xctoolchain/usr/lib/swift-5.0/iphoneos",
    "Developer/Toolchains/XcodeDefault.xctoolchain/usr/lib/swift-5.5/iphoneos",
    "Developer/Toolchains/XcodeDefault.xctoolchain/usr/lib/swift-6.2/iphoneos",
]


def sdk(arguments):
    if LOCAL or arguments.archive:
        if not LOCAL:
            stop("an Xcode archive is unpacked on the PC; a Mac copies its own Xcode")
        if not arguments.archive:
            stop("which Xcode archive? (.xip or .aea from developer.apple.com/download/all)")
        check(subprocess.run([sys.executable, os.path.join(HERE, "lib", "xcode_sdk.py"), arguments.archive,
                              ROOT + "/Xcode.app"]), "unpacking the SDK")
        return
    developer = subprocess.check_output(["xcode-select", "-p"], text=True).strip()
    contents = os.path.dirname(developer)
    names = [p for p in SDK_PARTS if os.path.lexists(os.path.join(contents, p))]
    # Unpacked beside the old copy and swapped in, so a broken transfer leaves a working SDK.
    send_tar(contents, names, r'''set -e
cd ROOT; rm -rf Xcode.new; mkdir -p Xcode.new/Contents
tar xzf - -C Xcode.new/Contents
test -f Xcode.new/Contents/Developer/Platforms/iPhoneOS.platform/Developer/SDKs/iPhoneOS.sdk/SDKSettings.json
rm -rf Xcode.app; mv Xcode.new Xcode.app; du -sh Xcode.app
'''.replace("ROOT", ROOT))


def toolchain(_):
    send_app()
    check(wsl(fill(r'''set -e
cd @ROOT@; test -x bazelisk || { curl -fsSL -o bazelisk.new https://github.com/bazelbuild/bazelisk/releases/latest/download/bazelisk-linux-amd64; chmod +x bazelisk.new; mv bazelisk.new bazelisk; }
rm -rf rules_applecross.new; git init -q rules_applecross.new; cd rules_applecross.new
git fetch -q --depth 1 https://github.com/apple-cross-toolchain/rules_applecross.git @COMMIT@; git checkout -q FETCH_HEAD
test "$(git rev-parse HEAD)" = @COMMIT@
for p in @APP@/toolchain/*.patch; do git apply "$p"; echo "applied $(basename $p)"; done
# The tools whose sources our patches change are built here and replace the released binaries.
cd tools/apple_tools; mkdir -p ../../ported-overrides; log=$(mktemp)
USE_BAZEL_VERSION=$(cat ../../.bazelversion) @ROOT@/bazelisk --output_base=@HOME@/.cache/bazelik-tools build -c opt --color=no --curses=no @TOOLS@ > $log 2>&1 || { grep -E "^ERROR|error" $log | head -20; exit 1; }
for t in @TOOLS@; do f=${t##*[:/]}; install -m 755 $(find -L bazel-bin/crates -maxdepth 2 -type f -name "$f" | head -1) ../../ported-overrides/$f; echo "built $f"; done
USE_BAZEL_VERSION=$(cat ../../.bazelversion) @ROOT@/bazelisk --output_base=@HOME@/.cache/bazelik-tools clean --expunge >/dev/null 2>&1; rm -f $log bazel-*
cd @ROOT@; rm -rf rules_applecross.old; test ! -d rules_applecross || mv rules_applecross rules_applecross.old
mv rules_applecross.new rules_applecross; rm -rf rules_applecross.old; echo "rules_applecross @COMMIT@"
''', ROOT=ROOT, HOME=HOME, APP=APP, COMMIT=CONFIG["applecross_commit"], TOOLS=" ".join(CONFIG["patched_tools"]))),
          "installing the toolchain")


# ---- projects


def project_path(arguments):
    name = arguments.project or CONFIG.get("project")
    if LOCAL and not name:
        found = os.listdir(HOME + "/src") if os.path.isdir(HOME + "/src") else []
        if len(found) != 1:
            stop("which project? In ~/src: " + (", ".join(sorted(found)) or "nothing yet (run: clone <url>)"))
        name = found[0]
    if not name:
        stop("which project?")
    path = os.path.join(HOME, "src", name) if LOCAL and "/" not in name else os.path.realpath(os.path.expanduser(name))
    if not os.path.isdir(path):
        stop("no such project: " + path)
    return path


class Project:
    """A checkout, the settings it is built with and its places in the distribution."""

    def __init__(self, arguments):
        self.path = project_path(arguments)
        self.name = os.path.basename(self.path)
        self.copy = "{}/work/{}/source".format(HOME, self.name)
        self.tree = "{}/work/{}/tree".format(HOME, self.name)
        self.log = "{}/work/{}/build.log".format(HOME, self.name)
        for self.settings in (os.path.join(self.path, ".bazelik"), os.path.join(HERE, "projects", self.name)):
            if os.path.exists(os.path.join(self.settings, "build.json")):
                break
        else:
            stop("{0} has no settings yet (run: init {0} --target //path/to:App)".format(self.name))
        with open(os.path.join(self.settings, "build.json")) as f:
            self.build = json.load(f)
        if "target" not in self.build:
            stop("build.json names no target")

    def artifact(self):
        package, _, name = self.build["target"].partition("//")[2].partition(":")
        name = name or os.path.basename(package)
        return self.build.get("artifact") or "/".join(p for p in ("bazel-bin", package, name + ".ipa") if p)


def clone(arguments):
    if not LOCAL:
        stop("clone runs on the PC; from here, give build a checkout of yours")
    os.makedirs(HOME + "/src", exist_ok=True)
    return subprocess.run(["git", "clone", "--recurse-submodules", arguments.url], cwd=HOME + "/src").returncode


def init(arguments):
    settings = os.path.join(project_path(arguments), ".bazelik")
    path = os.path.join(settings, "build.json")
    if os.path.exists(path):
        stop(path + " exists already")
    if not arguments.target.startswith("//"):
        stop("the target must be a label such as //app:App")
    os.makedirs(settings, exist_ok=True)
    with open(path, "w") as f:
        f.write(json.dumps({"target": arguments.target, "flags": ["-c", "dbg", "--ios_multi_cpus=arm64"]}, indent=2) + "\n")
    print("wrote " + path)


def tracked_files(project):
    out = subprocess.check_output(["git", "ls-files", "-z", "--recurse-submodules"], cwd=project)
    return [os.fsdecode(n) for n in out.split(b"\0") if n and os.path.lexists(os.path.join(project, os.fsdecode(n)))]


def fingerprint(path):
    st = os.lstat(path)
    return "{}:{}:{}".format(st.st_mode, st.st_size, st.st_mtime_ns)


def plan_sync(old, new):
    """(names to send, names to delete) that turn manifest `old` into `new`."""
    return (sorted(n for n, f in new.items() if old.get(n) != f), sorted(set(old) - set(new)))


def sync(arguments):
    settings = Project(arguments)
    project, remote = settings.path, settings.copy
    state = os.path.dirname(remote) + "/manifest.json"
    # The manifest lives beside the copy it describes: a Mac and the PC itself may take turns writing it.
    source = "{}:{}".format(platform.node(), project)
    manifest = {n: fingerprint(os.path.join(project, n)) for n in tracked_files(project)}
    old = {}
    if not getattr(arguments, "full", False):
        known = wsl("test -d {0} && cat {1} 2>/dev/null".format(shlex.quote(remote), shlex.quote(state)),
                    stdout=subprocess.PIPE)
        known = json.loads(known.stdout or b"{}") if known.returncode == 0 else {}
        old = known.get("files", {}) if known.get("source") == source else {}
    send, delete = plan_sync(old, manifest)
    if not old:
        # Another source wrote this copy, or nobody did: start over beside it, so that no stray file stays.
        check(wsl("rm -rf {0}.new && mkdir -p {0}.new".format(shlex.quote(remote))), "preparing the copy")
        send_tar(project, send, "set -e; tar xzf - -C {0}.new; rm -rf {0}; mv {0}.new {0}".format(shlex.quote(remote)))
        delete = []
    elif send or delete:
        check(wsl("rm -f " + shlex.quote(state)), "opening the copy")
        if send:
            send_tar(project, send, "set -e; tar xzf - -C {} --unlink-first".format(shlex.quote(remote)))
        for start in range(0, len(delete), 40):
            check(wsl("cd {} && rm -f -- {}".format(
                shlex.quote(remote), " ".join(shlex.quote(n) for n in delete[start:start + 40]))), "deleting files")
    if send or delete or not old:
        with tempfile.NamedTemporaryFile("w+b") as f:
            f.write(json.dumps({"source": source, "files": manifest}).encode())
            f.flush()
            send_file(f.name, state)
    print("{}: {} files, {} sent, {} deleted".format(remote, len(manifest), len(send), len(delete)))


def bazel_version(project):
    """The settings' version, or .bazelversion's where the toolchain supports it."""
    if project.build.get("bazel"):
        return project.build["bazel"]
    path = os.path.join(project.path, ".bazelversion")
    if os.path.exists(path):
        with open(path) as f:
            wanted = f.read().strip()
        numbers = re.match(r"(\d+)\.(\d+)", wanted)
        if numbers and (int(numbers.group(1)), int(numbers.group(2))) >= (8, 8):
            return wanted
        print("the project asks for Bazel {}, which the toolchain does not support: using {}".format(
            wanted, CONFIG["bazel_version"]))
    return CONFIG["bazel_version"]


def prepare(project):
    """Makes the build tree equal to the synced sources plus the project's changes, touching only what differs."""
    send_app()
    overlay = os.path.join(project.settings, "overlay.patch")
    patch = "{}/work/{}/overlay.patch".format(HOME, project.name)
    if os.path.exists(overlay):
        send_file(overlay, patch)
    else:
        check(wsl("rm -f " + shlex.quote(patch)), "clearing the old overlay")
    keep = ["/bazel-*", "/MODULE.bazel.lock"] + project.build.get("keep", [])
    check(wsl(fill(r'''set -e
stage=@TREE@.stage; rm -rf "$stage"; mkdir -p "$stage" @TREE@; rsync -a --delete @COPY@/ "$stage"/; cd "$stage"
test ! -f @PATCH@ || git apply --whitespace=nowarn @PATCH@ || { echo "overlay.patch no longer applies to the project: update it"; exit 1; }
@WIRE@
rsync -rlpt --checksum --delete @KEEP@ "$stage"/ @TREE@/; rm -rf "$stage"
''', TREE=shlex.quote(project.tree), COPY=shlex.quote(project.copy), PATCH=shlex.quote(patch),
        KEEP=" ".join("--exclude=" + shlex.quote(k) for k in keep),
        WIRE="" if project.build.get("wiring") is False else "python3 -B {}/lib/wiring.py . {}/rules_applecross {}".format(
            APP, ROOT, CONFIG["swift_version"]))), "preparing the build tree")


def configure(arguments):
    project = Project(arguments)
    script = os.path.join(project.settings, "configure.sh")
    if not os.path.exists(script):
        stop("{} has no configure.sh: nothing to configure".format(project.name))
    sync(arguments)
    prepare(project)
    with open(script) as f:
        check(wsl("set -e; umask 077; cd {}\n{}".format(shlex.quote(project.tree), f.read())), "configuring")


def build(arguments):
    project = Project(arguments)
    if not arguments.no_sync:
        sync(arguments)
    prepare(project)
    flags = project.build.get("flags", []) + arguments.flag + [
        "--disk_cache={}/.cache/bazelik".format(HOME), "--experimental_disk_cache_gc_max_size=30G", "--color=no", "--curses=no", "--show_progress_rate_limit=20",
        "--verbose_failures"]
    flags += ["--nobuild"] * arguments.analyze + ["--keep_going"] * arguments.keep_going
    version = bazel_version(project)
    code = wsl(fill(r'''cd @TREE@; export USE_BAZEL_VERSION=@VERSION@
setsid -w @ROOT@/bazelisk build --repo_env=DEVELOPER_DIR=@ROOT@/Xcode.app/Contents/Developer --repo_env=RULES_APPLECROSS_LOCAL_XCODE=1 @FLAGS@ @TARGET@ > @LOG@ 2>&1
code=$?; grep -E "^(ERROR: .*failed|ERROR: [A-Z]|INFO: Elapsed|INFO: Build|ERROR: Build|Error in )" @LOG@ | cut -c1-300 | sort -u | tail -20; exit $code
''', TREE=shlex.quote(project.tree), ROOT=ROOT, LOG=shlex.quote(project.log),
        VERSION=shlex.quote(version),
        FLAGS=" ".join(shlex.quote(f) for f in flags),
        TARGET=shlex.quote(arguments.target or project.build["target"]))).returncode
    if code != 0:
        print("the whole log: " + project.log)
        return code
    if arguments.analyze or arguments.target:
        return 0
    output = arguments.output
    if LOCAL and not output:
        os.makedirs(HOME + "/out", exist_ok=True)
        output = "{}/out/{}".format(HOME, os.path.basename(project.artifact()))
    if output:
        fetch("{}/{}".format(project.tree, project.artifact()), output)
        signing.mark("built", output)
    return 0


def status(arguments):
    return wsl(fill(r'''l=@LOG@; test -f $l || { echo "not built yet"; exit 1; }
grep -E "^ERROR: .*failed" $l | cut -c1-200 | sort -u | tail -20
grep -E "^\[[0-9,]+ / |^INFO: (Elapsed|Build)|^ERROR: Build" $l | tail -2 | cut -c1-200''',
                    LOG=shlex.quote(Project(arguments).log))).returncode


def execute(arguments):
    command = arguments.command[1:] if arguments.command[:1] == ["--"] else arguments.command
    if not command:
        stop("no command given")
    return wsl("cd ~ && " + (command[0] if len(command) == 1 else shlex.join(command))).returncode


def fetch(remote, local):
    partial = local + ".partial"
    with open(partial, "wb") as f:
        result = wsl("cat -- " + shlex.quote(remote), stdout=f)
    if result.returncode != 0:
        os.unlink(partial)
    check(result, "fetching " + remote)
    os.replace(partial, local)
    print("{} ({} bytes)".format(local, os.path.getsize(local)))


def pull(arguments):
    fetch(arguments.remote, arguments.local)


def main():
    parser = argparse.ArgumentParser(prog="bazelik", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(metavar="command", required=True)

    def command(name, function, text, project=False):
        p = commands.add_parser(name, help=text, description=text)
        p.set_defaults(function=function)
        if project:
            p.add_argument("project", nargs="?", help="a checkout; on the PC, a folder in ~/src")
        return p
    command("doctor", doctor, "show what is installed and what is missing")
    command("isolate", isolate, "cut the distribution off from Windows drives and programs")
    command("packages", packages, "install the Ubuntu packages and Rust")
    command("swift", swift, "install swift.org's Swift, after checking its signature")
    command("toolchain", toolchain, "install the pinned rules_applecross with the patches in toolchain/")
    p = command("sdk", sdk, "take the iOS SDK from Apple's Xcode archive, or from the Xcode of the Mac this runs on")
    p.add_argument("archive", nargs="?", help="Xcode_27.x.xip or .aea")
    p = command("clone", clone, "clone a git repository into ~/src")
    p.add_argument("url")
    p = command("init", init, "write .bazelik/build.json into a project", project=True)
    p.add_argument("--target", required=True, help="the ios_application, such as //app:App")
    p = command("configure", configure, "run the project's configure.sh in its build tree", project=True)
    p = command("build", build, "sync the project, connect the toolchain and build", project=True)
    p.add_argument("--flag", action="append", default=[], help="one more Bazel flag, as --flag=--define=x=y")
    p.add_argument("--target", help="another label than the settings'")
    p.add_argument("--output", help="where to put the .ipa")
    p.add_argument("--no-sync", action="store_true", help="build the copy as it is")
    p.add_argument("--analyze", action="store_true", help="only load and analyse")
    p.add_argument("--keep-going", action="store_true", help="collect every error")
    command("status", status, "progress and errors of the last build", project=True)
    p = command("sync", sync, "copy the files git tracks (only those that changed)", project=True)
    p.add_argument("--full", action="store_true", help="send every file")
    p = command("renew", signing.renew, "get a signing certificate and fresh profiles with an Apple ID")
    p.add_argument("ipa", nargs="?", help="by default the last one built")
    p.add_argument("--bundle-id", help="for one bundle id instead of an .ipa's")
    p.add_argument("--group", action="append", help="with --bundle-id: an app group")
    p.add_argument("--team", help="team id, if the Apple ID has several")
    p.add_argument("--udid", help="also register this device")
    p.add_argument("--new-certificate", action="store_true", help="replace the stored certificate")
    p = command("identity", signing.identity, "store a signing key and certificate from a .p12")
    p.add_argument("p12")
    p = command("profile", signing.profile, "store a provisioning profile")
    p.add_argument("profile")
    p = command("sign", signing.sign, "sign an .ipa with this computer's key and profiles")
    p.add_argument("ipa", nargs="?", help="by default the last one built")
    p.add_argument("output", nargs="?")
    p.add_argument("--for-sideloading", action="store_true",
                   help="only repair the binaries, for a program that signs with an Apple ID itself")
    p = command("exec", execute, "run a command in the distribution")
    p.add_argument("command", nargs=argparse.REMAINDER)
    p = command("pull", pull, "copy a file out of the distribution")
    p.add_argument("remote")
    p.add_argument("local")
    arguments = parser.parse_args()
    sys.stdout.reconfigure(line_buffering=True)  # in order with what the programs it runs print
    sys.exit(arguments.function(arguments) or 0)


if __name__ == "__main__":
    main()
