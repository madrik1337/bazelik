"""python3 -m unittest discover tests   (offline: nothing here reaches the PC)"""
import os
import struct
import sys
import unittest

sys.dont_write_bytecode = True
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "lib")]
import bazelik
import signing
import unwind
import wiring


def macho(section):
    """A thin arm64 Mach-O that holds nothing but a __unwind_info section."""
    offset = 32 + 72 + 80
    command = struct.pack("<II16s4Q4I", 0x19, 152, b"__TEXT", 0, 0, 0, 0, 0, 0, 1, 0)
    command += struct.pack("<16s16sQQ8I", b"__unwind_info", b"__TEXT", 0, len(section), offset, 0, 0, 0, 0, 0, 0, 0)
    return bytearray(struct.pack("<8I", 0xFEEDFACF, 0x0100000C, 0, 2, 1, len(command), 0, 0) + command + section)


def compressed(rows, commons=(0x04000000, 0)):
    header = 28
    index = header + 4 * len(commons)
    page = index + 24
    out = struct.pack("<7I", 1, header, len(commons), 0, 0, index, 2) + struct.pack("<%dI" % len(commons), *commons)
    out += struct.pack("<3I", 0x1000, page, 0) + struct.pack("<3I", 0x9000, 0, 0)
    out += struct.pack("<IHHHH", 3, 12, len(rows), 12 + 4 * len(rows), 0)
    return out + b"".join(struct.pack("<I", (f - 0x1000) | i << 24) for f, i in rows)


def regular(rows):
    out = struct.pack("<7I", 1, 28, 0, 28, 0, 28, 1) + struct.pack("<3I", 0x1000, 40, 0)
    return out + struct.pack("<IHH", 2, 8, len(rows)) + b"".join(struct.pack("<II", *r) for r in rows)


def table(data):
    return [(f, e) for f, e, _ in unwind.entries(data, unwind.unwind_section(data)[0])]


class Unwind(unittest.TestCase):
    def test_compressed_page(self):
        data = macho(compressed([(0x1000, 0), (0x1010, 0), (0x1010, 1), (0x1020, 0)]))
        self.assertEqual(unwind.repair(data), (1, 0))
        self.assertEqual(table(data)[2], (0x1010, 0x04000000))
        self.assertEqual(unwind.repair(data), (0, 0))

    def test_regular_page(self):
        data = macho(regular([(0x1000, 0x54000001), (0x1000, 0)]))
        self.assertEqual(unwind.repair(data), (1, 0))
        self.assertEqual(table(data), [(0x1000, 0x54000001)] * 2)

    def test_leaves_the_rest_alone(self):
        for rows in ([(0x1000, 1), (0x1010, 0)], [(0x1010, 1), (0x1010, 0)]):
            data = macho(compressed(rows))
            before = bytes(data)
            self.assertEqual(unwind.repair(data), (0, 0))
            self.assertEqual(bytes(data), before)

    def test_not_a_macho(self):
        self.assertEqual(unwind.repair(bytearray(b"#!/bin/sh\n" * 10)), (0, 0))


class Sync(unittest.TestCase):
    def test_plan(self):
        self.assertEqual(bazelik.plan_sync({"a": 1, "b": 1, "c": 1}, {"a": 1, "b": 2, "d": 1}), (["b", "d"], ["c"]))


class Entitlements(unittest.TestCase):
    PROFILE = {"TeamIdentifier": ["TEAM"], "Entitlements": {
        "application-identifier": "TEAM.com.example.App", "get-task-allow": True,
        "keychain-access-groups": ["TEAM.*"], "com.apple.security.application-groups": ["group.a", "group.b"],
        "com.apple.developer.associated-domains": "*", "aps-environment": "development"}}

    def merge(self, **requested):
        names = {"groups": "com.apple.security.application-groups", "keychain": "keychain-access-groups",
                 "domains": "com.apple.developer.associated-domains", "siri": "com.apple.developer.siri",
                 "aps": "aps-environment"}
        return signing.merge_entitlements({names[k]: v for k, v in requested.items()}, self.PROFILE, "com.example.App")

    def test_identifiers_are_the_teams(self):
        merged = self.merge(keychain=["OLD.com.example.App", "OLD.shared"])
        self.assertEqual(merged["application-identifier"], "TEAM.com.example.App")
        self.assertEqual(merged["keychain-access-groups"], ["TEAM.com.example.App", "TEAM.shared"])
        self.assertEqual(self.merge()["keychain-access-groups"], ["TEAM.com.example.App"])
        self.assertIs(merged["get-task-allow"], True)

    def test_only_what_the_profile_allows(self):
        merged = self.merge(groups=["group.a", "group.c"], siri=True, aps="production", domains=["applinks:a.com"])
        self.assertEqual(merged["com.apple.security.application-groups"], ["group.a"])
        self.assertNotIn("com.apple.developer.siri", merged)
        self.assertEqual(merged["aps-environment"], "development")
        self.assertEqual(merged["com.apple.developer.associated-domains"], ["applinks:a.com"])
        self.assertNotIn("com.apple.security.application-groups", self.merge(groups=["group.c"]))

    def test_only_what_the_app_asks_for(self):
        self.assertNotIn("aps-environment", self.merge())

    def test_profile_matching(self):
        for identifier, bundle_id, expected in (("T.a.b", "a.b", True), ("T.a.b", "a.b.c", False),
                                                ("T.a.*", "a.b", True), ("T.*", "a.b", True), ("T.a.*", "ab.c", False)):
            self.assertEqual(signing.matches(identifier, bundle_id), expected, identifier)


class Wiring(unittest.TestCase):
    TOOLCHAIN = """bazel_dep(name = "apple_support", version = "2.13.0")
bazel_dep(name = "rules_apple", version = "5.3.1", repo_name = "build_bazel_rules_apple")
bazel_dep(name = "rules_swift", version = "4.2.2")
"""
    VERSIONS = 'XCODE = {"6.4.4": 1}\nSWIFT_ARCHIVES = {\n    "6.4.4": {\n        "ubuntu24.04": "%s",\n    },\n}' % ("a" * 64)

    def test_conflicts(self):
        self.assertEqual(wiring.conflicts('git_override(\n    module_name = "rules_swift",\n    commit = "1",\n)'),
                         ["rules_swift"])
        self.assertEqual(wiring.conflicts('# git_override(module_name = "rules_swift")\n'
                                          'git_override(\n    module_name = "other",\n)'), [])

    def test_segment_declares_only_what_is_missing(self):
        text = wiring.segment('bazel_dep(\n    name = "rules_apple",\n    version = "4.0.0",\n)', "/t", self.TOOLCHAIN,
                              self.VERSIONS, "6.4.4", ["one.patch"])
        self.assertNotIn('bazel_dep(name = "rules_apple"', text)
        self.assertIn('bazel_dep(name = "rules_swift", version = "4.2.2", repo_name = None)', text)
        self.assertIn('"//bazelik/patches:one.patch"', text)
        self.assertIn("a" * 64, text)


class Settings(unittest.TestCase):
    def artifact(self, **build):
        project = object.__new__(bazelik.Project)
        project.build = build
        return project.artifact()

    def test_artifact(self):
        self.assertEqual(self.artifact(target="//app/ios:App"), "bazel-bin/app/ios/App.ipa")
        self.assertEqual(self.artifact(target="//app/ios"), "bazel-bin/app/ios/ios.ipa")
        self.assertEqual(self.artifact(target="//:App"), "bazel-bin/App.ipa")
        self.assertEqual(self.artifact(target="//:App", artifact="bazel-bin/x.ipa"), "bazel-bin/x.ipa")


if __name__ == "__main__":
    unittest.main()
