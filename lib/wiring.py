#!/usr/bin/env python3
"""Connects a Bazel project to the Linux toolchain for Apple platforms, in the copy that is built.

    wiring.py <tree> <rules_applecross checkout> <swift version>

It adds the folder bazelik, a line to MODULE.bazel that includes bazelik/bazelik.MODULE.bazel and one to .bazelrc
that imports bazelik/bazelrc. The rules_apple version and its patches come from the toolchain's own
MODULE.bazel, so the two always match.
"""

import os
import re
import shutil
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODULES = ("rules_apple", "rules_swift", "apple_support", "rules_applecross")
DEVELOPER = ("external/rules_applecross++apple_cross_toolchain+apple_cross_toolchain/Xcode.app/Contents/Developer")

BAZELRC = """\
# Written by bazelik: builds for Apple platforms on Linux.
startup --host_jvm_args=-DBAZEL_TRACK_SOURCE_DIRECTORIES=1
common --repo_env=BAZEL_DO_NOT_DETECT_CPP_TOOLCHAIN=1
common --repo_env=BAZEL_NO_APPLE_CPP_TOOLCHAIN=1
common --repo_env=BAZEL_DO_NOT_DETECT_SWIFT_TOOLCHAIN=1
common --incompatible_repo_env_ignores_action_env
common --features=swift.use_global_module_cache
build --xcode_version_config=@apple_cross_toolchain//:host_xcodes
build --@@rules_apple+//apple:sdk_tool_files=@apple_cross_toolchain//:sdk_tool_files
build --@@rules_apple+//apple/build_settings:signing_certificate_name=-
build --action_env=DEVELOPER_DIR={developer}
build --action_env=PATH={developer}/Toolchains/XcodeDefault.xctoolchain/usr/bin:/bin:/usr/bin:/usr/local/bin
# Where the open tools may differ from Xcode's bytes (rules_applecross, "Byte-identical output"). Anything else they
# cannot compile exactly still fails the build.
build --@rules_applecross//toolchain:relax_metal
build --action_env=RULES_APPLECROSS_RELAX_METAL=1
build --action_env=RULES_APPLECROSS_RELAX_ACTOOL_ICON_COMPOSER=1
build --action_env=RULES_APPLECROSS_RELAX_ACTOOL_VECTOR=1
build --action_env=RULES_APPLECROSS_RELAX_XCODE_VERSION=1
build --action_env=RULES_APPLECROSS_RELAX_APPLE_CLANG_FLAGS=1
"""


def without_comments(text):
    return re.sub(r"(?m)^\s*#.*$", "", text)


def conflicts(module):
    """The rules this project overrides itself: two overrides of one module are an error."""
    calls = re.findall(r"(?s)\b(\w+_override)\((.*?)\n?\)", without_comments(module))
    named = {m for _, body in calls for m in re.findall(r'module_name\s*=\s*"([^"]+)"', body)}
    return sorted(named & set(MODULES))


def declared(module, name):
    return re.search(r'bazel_dep\(\s*name\s*=\s*"{}"'.format(re.escape(name)), without_comments(module)) is not None


def pinned(toolchain_module, name):
    return re.search(r'bazel_dep\(name = "{}", version = "([^"]+)"'.format(name), toolchain_module).group(1)


def segment(module, toolchain, toolchain_module, versions, swift_version, patches):
    """The text of bazelik/bazelik.MODULE.bazel."""
    release = versions[versions.index('"{}": {{'.format(swift_version), versions.index("SWIFT_ARCHIVES")):]
    sha256 = re.search(r'"ubuntu24\.04": "([0-9a-f]{64})"', release).group(1)
    lines = ["# Written by bazelik: builds for Apple platforms on Linux."]
    for name in ("rules_apple", "rules_swift", "apple_support"):
        version = pinned(toolchain_module, name)
        if not declared(module, name):
            lines.append('bazel_dep(name = "{}", version = "{}", repo_name = None)'.format(name, version))
        lines += ["single_version_override(", '    module_name = "{}",'.format(name)]
        if name == "rules_apple":
            lines += ["    patch_strip = 1,", "    patches = ["]
            lines += ['        "//bazelik/patches:{}",'.format(p) for p in patches] + ["    ],"]
        lines += ['    version = "{}",'.format(version), ")"]
    return "\n".join(lines) + '''

bazel_dep(name = "rules_applecross", version = "0.0.3")
local_path_override(
    module_name = "rules_applecross",
    path = "{toolchain}",
)

apple_cross_toolchain = use_extension("@rules_applecross//toolchain:extensions.bzl", "apple_cross_toolchain")
apple_cross_toolchain.swift(
    name = "applecross_swift",
    platform_sha256 = {{"ubuntu24.04": "{sha256}"}},
    swift_version = "{swift}",
)
apple_cross_toolchain.configure(
    name = "apple_cross_toolchain",
    local_xcode = True,
    swift_tools = {{"x86_64": "@applecross_swift_ubuntu24.04//:tools"}},
)
use_repo(apple_cross_toolchain, "apple_cross_toolchain")

register_toolchains(
    "@apple_cross_toolchain//:all",
    "@rules_applecross//toolchain:apple_bundling_on_linux",
    "@apple_cross_toolchain//linux:cc_toolchain",
)
'''.format(toolchain=toolchain, sha256=sha256, swift=swift_version)


def append(path, line):
    text = ""
    if os.path.exists(path):
        with open(path) as f:
            text = f.read()
    if line not in text.splitlines():
        with open(path, "w") as f:
            f.write(text + ("" if not text or text.endswith("\n") else "\n") + line + "\n")


def read(*parts):
    with open(os.path.join(*parts)) as f:
        return f.read()


def wire(tree, toolchain, swift_version):
    if not os.path.exists(os.path.join(tree, "MODULE.bazel")):
        raise SystemExit("bazelik: no MODULE.bazel: only projects that use Bazel modules (bzlmod) can be built")
    module = read(tree, "MODULE.bazel")
    taken = conflicts(module)
    if taken:
        raise SystemExit("bazelik: MODULE.bazel overrides {} itself. Take the override out in overlay.patch, or set "
                         '"wiring": false and connect the toolchain there (README, "Overlays").'.format(", ".join(taken)))
    toolchain_module = read(toolchain, "MODULE.bazel")
    override = re.search(r'single_version_override\(\s*module_name = "rules_apple".*?\n\)', toolchain_module, re.S)
    patches = re.findall(r'"//patches:([^"]+)"', override.group(0))
    target = os.path.join(tree, "bazelik", "patches")
    os.makedirs(target, exist_ok=True)
    for patch in patches:
        shutil.copyfile(os.path.join(toolchain, "patches", patch), os.path.join(target, patch))
    for patch in sorted(p for p in os.listdir(os.path.join(HERE, "patches")) if p.endswith(".patch")):
        shutil.copyfile(os.path.join(HERE, "patches", patch), os.path.join(target, patch))
        patches.append(patch)
    folder = os.path.dirname(target)
    for directory, text in ((target, 'exports_files(glob(["*.patch"]))\n'), (folder, "")):
        with open(os.path.join(directory, "BUILD.bazel"), "w") as f:
            f.write(text)
    with open(os.path.join(folder, "bazelik.MODULE.bazel"), "w") as f:
        f.write(segment(module, toolchain, toolchain_module, read(toolchain, "toolchain", "xcode_versions.bzl"),
                        swift_version, patches))
    with open(os.path.join(folder, "bazelrc"), "w") as f:
        f.write(BAZELRC.format(developer=DEVELOPER))
    append(os.path.join(tree, "MODULE.bazel"), 'include("//bazelik:bazelik.MODULE.bazel")')
    append(os.path.join(tree, ".bazelrc"), "import %workspace%/bazelik/bazelrc")


if __name__ == "__main__":
    wire(*sys.argv[1:])
