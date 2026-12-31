"""The signing key, provisioning profiles and signatures.

On the PC the key and profiles live in ~/.config/bazelik/signing, readable by the build user alone. On a Mac they
are the login keychain's and Xcode's.
"""

import datetime
import getpass
import glob
import hashlib
import os
import plistlib
import re
import shutil
import struct
import subprocess
import tempfile

import unwind
from common import CONFIG, HERE, HOME, LOCAL, stop

STORE = os.path.expanduser("~/.config/bazelik/signing")
APPLE_CERTIFICATES = ["https://www.apple.com/certificateauthority/AppleWWDRCAG3.cer",
                      "https://www.apple.com/appleca/AppleIncRootCertificate.cer"]


def openssl(*arguments, data=None, environment=None):
    return subprocess.run(["openssl", *arguments], input=data, capture_output=True, env=environment)


def write_private(path, data):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    with os.fdopen(os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
        f.write(data)
    os.replace(path + ".new", path)


# ---- entitlements


def embedded_entitlements(executable):
    """The entitlements in a Mach-O file's signature, {} if it has none."""
    with open(executable, "rb") as f:
        data = f.read()
    at = data.rfind(b"\xfa\xde\x71\x71")
    if at < 0:
        return {}
    size, = struct.unpack_from(">I", data, at + 4)
    try:
        return plistlib.loads(data[at + 8:at + size])
    except Exception:
        return {}


def merge_entitlements(requested, profile, bundle_id):
    """What the app asks for, as far as the profile allows it, under the profile's team."""
    allowed, team = profile["Entitlements"], profile["TeamIdentifier"][0]
    merged = {"application-identifier": team + "." + bundle_id, "com.apple.developer.team-identifier": team,
              "get-task-allow": allowed.get("get-task-allow", False)}
    groups = [team + "." + g.partition(".")[2] for g in requested.get("keychain-access-groups", [])]
    merged["keychain-access-groups"] = groups or [team + "." + bundle_id]
    for name, value in requested.items():
        if name in merged or name not in allowed:
            continue
        limit = allowed[name]
        if isinstance(value, list) and isinstance(limit, list) and "*" not in limit:
            value = [v for v in value if v in limit]
        elif limit != "*" and not isinstance(limit, list):
            value = limit
        if value != []:
            merged[name] = value
    return merged


# ---- the key


def fingerprint():
    """SHA-1 of the stored certificate, as codesign and profiles name it, or None."""
    path = os.path.join(STORE, "identity.pem")
    if not os.path.exists(path):
        return None
    return hashlib.sha1(openssl("x509", "-in", path, "-outform", "DER").stdout).hexdigest().upper()


def store_identity(p12, password):
    environment = dict(os.environ, P12=password)

    def extract(*options):
        # Keychain Access writes the older encryption, which OpenSSL 3 reads only with -legacy.
        for legacy in ([], ["-legacy"]):
            result = openssl("pkcs12", "-in", p12, "-passin", "env:P12", *legacy, *options, environment=environment)
            if result.returncode == 0:
                return result.stdout
        stop("cannot open the .p12: wrong password or not a .p12")
    key = openssl("pkey", data=extract("-nocerts", "-nodes")).stdout
    leaf = openssl("x509", data=extract("-clcerts", "-nokeys")).stdout
    if not key or not leaf or (openssl("pkey", "-pubout", data=key).stdout !=
                               openssl("x509", "-noout", "-pubkey", data=leaf).stdout):
        stop("the .p12 must hold one certificate and its key")
    chain = b""
    if b"Apple Worldwide Developer Relations" in openssl("x509", "-noout", "-issuer", data=leaf).stdout:
        for url in APPLE_CERTIFICATES:
            chain += openssl("x509", "-inform", "DER", data=subprocess.check_output(["curl", "-fsSL", url])).stdout
    write_private(os.path.join(STORE, "identity.key"), key)
    write_private(os.path.join(STORE, "identity.pem"), leaf + chain)
    print(openssl("x509", "-noout", "-subject", "-enddate", data=leaf).stdout.decode().strip())


def identity(arguments):
    if not LOCAL:
        stop("this Mac signs with its own keychain; run this on the PC")
    store_identity(arguments.p12, getpass.getpass("Password of the .p12: "))


# ---- profiles


def read_profile(path):
    """The contents of a provisioning profile, or None if it is not one."""
    decoded = (openssl("smime", "-verify", "-noverify", "-inform", "DER", "-in", path) if LOCAL
               else subprocess.run(["security", "cms", "-D", "-i", path], capture_output=True))
    try:
        return plistlib.loads(decoded.stdout)
    except Exception:
        return None


def certificates_of(contents):
    return [hashlib.sha1(c).hexdigest().upper() for c in contents["DeveloperCertificates"]]


def store_profile(path):
    contents = read_profile(path)
    if contents is None:
        stop("not a provisioning profile: " + path)
    if fingerprint() not in certificates_of(contents):
        stop("the profile is for another certificate than the stored key's")
    identifier = contents["Entitlements"]["application-identifier"]
    # One file per app: a renewed profile takes the place of the old one.
    with open(path, "rb") as f:
        write_private(os.path.join(STORE, identifier.replace("*", "wildcard") + ".mobileprovision"), f.read())
    print("{} valid until {}".format(identifier, contents["ExpirationDate"]))


def profile(arguments):
    if not LOCAL:
        stop("this Mac takes the profiles from Xcode; run this on the PC")
    store_profile(arguments.profile)


def matches(identifier, bundle_id):
    pattern = identifier.partition(".")[2]
    return pattern == bundle_id or (pattern.endswith("*") and bundle_id.startswith(pattern[:-1]))


def profile_for(bundle_id, identities):
    """The best unexpired profile for this bundle id and one of these certificates: (path, contents, certificate)."""
    found = []
    for directory in ([STORE] if LOCAL else [os.path.expanduser(d) for d in (
            "~/Library/Developer/Xcode/UserData/Provisioning Profiles",
            "~/Library/MobileDevice/Provisioning Profiles")]):
        for name in os.listdir(directory) if os.path.isdir(directory) else []:
            path = os.path.join(directory, name)
            contents = read_profile(path) if name.endswith("provision") else None
            if not contents or contents["ExpirationDate"] <= datetime.datetime.utcnow():
                continue
            identifier = contents["Entitlements"].get("application-identifier", "")
            usable = [c for c in certificates_of(contents) if c in identities]
            if usable and matches(identifier, bundle_id):
                found.append((not identifier.endswith("*"), contents["ExpirationDate"], path, contents, usable[0]))
    if not found:
        stop("no unexpired profile here for {} and the keys of this computer (run: renew, or profile <file>)".format(
            bundle_id))
    return max(found, key=lambda f: f[:3])[2:]


# ---- bundles


def info(bundle):
    with open(os.path.join(bundle, "Info.plist"), "rb") as f:
        return plistlib.load(f)


def unpack(ipa, directory):
    subprocess.check_call(["unzip", "-q", ipa, "-d", directory])
    (app,) = glob.glob(os.path.join(directory, "Payload", "*.app"))
    return app


def programs(app):
    """The app and its extensions, innermost first: each has a bundle id and a profile of its own."""
    if os.path.isdir(os.path.join(app, "Watch")):
        stop("an app with an embedded watch app cannot be signed yet")
    return sorted(glob.glob(os.path.join(app, "PlugIns", "*.appex")) +
                  glob.glob(os.path.join(app, "Extensions", "*.appex"))) + [app]


def requested(bundle):
    return embedded_entitlements(os.path.join(bundle, info(bundle)["CFBundleExecutable"]))


def latest_ipa():
    """The .ipa of the last build on the PC."""
    marker = HOME + "/out/.built"
    if not LOCAL or not os.path.exists(marker):
        stop("which .ipa?")
    with open(marker) as f:
        return f.read().strip()


def mark(name, path):
    """Remembers the file for `sign`, and tells the Windows launcher to fetch it."""
    if LOCAL and os.path.dirname(path) == HOME + "/out":
        for marker in (name, "new-" + name):
            with open("{}/out/.{}".format(HOME, marker), "w") as f:
                f.write(path)


# ---- renew


def renew(arguments):
    """Fetches fresh profiles for an app and its extensions from Apple."""
    if not LOCAL:
        stop("on a Mac, Xcode renews the profiles; run this on the PC")
    with tempfile.TemporaryDirectory() as work:
        wanted, app_groups = [], "com.apple.security.application-groups"
        if arguments.bundle_id:
            wanted = [(arguments.bundle_id, arguments.group or [])]
        else:
            for bundle in programs(unpack(arguments.ipa or latest_ipa(), work)):
                wanted.append((info(bundle)["CFBundleIdentifier"], requested(bundle).get(app_groups, [])))
        signer = build_signer()
        apple = os.path.join(os.path.dirname(STORE), "apple")
        os.makedirs(apple, mode=0o700, exist_ok=True)
        os.chmod(apple, 0o700)  # after --new-p12 it holds a key
        profiles = os.path.join(work, "profiles")
        command = [signer, "--state", apple, "--out", profiles]
        for bundle_id, groups in wanted:
            command += ["--app", ",".join([bundle_id] + groups)]
        if arguments.team:
            command += ["--team", arguments.team]
        if arguments.udid:
            command += ["--udid", arguments.udid]
        p12 = os.path.join(work, "new.p12")
        if fingerprint() and not arguments.new_certificate:
            serial = openssl("x509", "-noout", "-serial", "-in", os.path.join(STORE, "identity.pem")).stdout
            command += ["--serial", serial.decode().strip().partition("=")[2]]
        else:
            print("Apple will be asked for a new signing certificate. This may need an older one to be revoked; "
                  "nothing is revoked without asking.")
            command += ["--new-p12", p12]
        if subprocess.run(command).returncode != 0:
            stop("no profile was fetched")
        if os.path.exists(p12):
            store_identity(p12, "bazelik")
        for name in sorted(os.listdir(profiles)):
            store_profile(os.path.join(profiles, name))


def build_signer():
    """The program that talks to Apple, compiled here on its first use and after a change."""
    source = os.path.join(HERE, "signer")
    cargo = HOME + "/.cargo/bin/cargo"
    if not os.path.exists(cargo):
        stop("Rust is not installed (run: packages)")
    result = subprocess.run([cargo, "build", "--release", "--locked", "--quiet"], cwd=source, capture_output=True,
                            text=True, env=dict(os.environ, CARGO_TARGET_DIR=HOME + "/.cache/bazelik-signer"))
    if result.returncode != 0:
        stop("compiling the signer failed:\n" + result.stderr[-3000:])
    return HOME + "/.cache/bazelik-signer/release/bazelik-signer"


# ---- sign


def codesign_command():
    """(command, environment, SHA-1 of every certificate it can sign with)"""
    if not LOCAL:
        listed = subprocess.check_output(["security", "find-identity", "-v", "-p", "codesigning"], text=True)
        return ["codesign"], None, re.findall(r"\b[0-9A-F]{40}\b", listed)
    certificate = fingerprint()
    if not certificate:
        stop("no signing key on this PC (run: renew, or identity <file.p12>)")
    tools = glob.glob(HOME + "/.cache/bazel/_bazel_*/*/external/rules_applecross++apple_cross_toolchain+"
                      "apple_cross_toolchain/Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain/"
                      "usr/bin/codesign")
    if not tools:
        stop("build once before signing: codesign comes with the toolchain")
    return [max(tools, key=os.path.getmtime)], dict(
        os.environ, RULES_APPLECROSS_CODESIGN_KEY=os.path.join(STORE, "identity.key"),
        RULES_APPLECROSS_CODESIGN_CERTIFICATES=os.path.join(STORE, "identity.pem")), [certificate]


def pack(work, output):
    if os.path.exists(output):
        os.unlink(output)
    subprocess.check_call(["zip", "-qry", "-1", output, "Payload"], cwd=work)


def sign(arguments):
    ipa = os.path.abspath(arguments.ipa or latest_ipa())
    suffix = "-sideload.ipa" if arguments.for_sideloading else "-signed.ipa"
    output = os.path.abspath(arguments.output or ipa[:-len(".ipa")] + suffix)
    with tempfile.TemporaryDirectory() as work:
        app = unpack(ipa, work)
        bundles = [(b, info(b)["CFBundleIdentifier"], requested(b)) for b in programs(app)]
        for directory, _, names in os.walk(app):
            for name in names:
                path = os.path.join(directory, name)
                if not os.path.islink(path):
                    unwind.repair_file(path)
        if arguments.for_sideloading:
            # The old signature no longer matches, but it still tells the program that replaces it the entitlements.
            pack(work, output)
            print("{}: {}, for a sideloading program to sign".format(output, bundles[-1][1]))
            mark("signed", output)
            return
        command, environment, identities = codesign_command()

        def codesign(*options):
            result = subprocess.run(command + list(options), env=environment, capture_output=True, text=True)
            if result.returncode != 0:
                stop("codesign failed: " + result.stderr.strip())
        for bundle, bundle_id, wanted in bundles:
            path, contents, certificate = profile_for(bundle_id, identities)
            shutil.copyfile(path, os.path.join(bundle, "embedded.mobileprovision"))
            entitlements = os.path.join(work, "entitlements.plist")
            with open(entitlements, "wb") as f:
                plistlib.dump(merge_entitlements(wanted, contents, bundle_id), f)
            options = ["--force", "--timestamp=none", "--sign", certificate]
            for library in sorted(glob.glob(os.path.join(bundle, "Frameworks", "*.framework")) +
                                  glob.glob(os.path.join(bundle, "Frameworks", "*.dylib"))):
                codesign(*options, library)
            codesign(*options, "--generate-entitlement-der", "--entitlements", entitlements, bundle)
        codesign("--verify", "--deep", "--strict", app)
        pack(work, output)
    print("{}: {}, profile valid until {}".format(output, bundle_id, contents["ExpirationDate"].date()))
    mark("signed", output)
