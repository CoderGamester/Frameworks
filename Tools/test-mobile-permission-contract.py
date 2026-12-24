#!/usr/bin/env python3
"""Exercise the explicit enum contract on both sides of the iOS bridge."""

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TOOL = Path(__file__).with_name("verify-mobile-permissions.py")


class PermissionContractTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.package = Path(scratch.name)
        self.managed_file = self.package / "Runtime/Device/Permissions/IPermissionsService.cs"
        self.native_file = self.package / "Plugins/iOS/Permissions.m"
        self.managed_file.parent.mkdir(parents=True)
        self.native_file.parent.mkdir(parents=True)
        self.managed = "enum AppPermission { Camera = 0, Microphone = 1 }\nenum PermissionStatus { Limited = 4, }\n"
        self.native = """typedef NS_ENUM(NSInteger, GLAppPermission) {
 GLAppPermissionCamera = 0, GLAppPermissionMicrophone = 1 };
 typedef NS_ENUM(NSInteger, GLPermissionStatus) { GLPermissionStatusLimited = 4 };
 """

    def check(self, managed, native):
        self.managed_file.write_text(managed, encoding="utf-8")
        self.native_file.write_text(native, encoding="utf-8")
        return subprocess.run([sys.executable, "-B", str(TOOL), str(self.package)], capture_output=True, text=True)

    def test_explicit_values_agree(self):
        result = self.check(self.managed, self.native)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("AppPermission: 2 matching members", result.stdout)
        self.assertIn("PermissionStatus: 1 matching members", result.stdout)

    def test_differing_number_is_rejected(self):
        result = self.check(self.managed, self.native.replace("Limited = 4", "Limited = 5"))
        self.assertEqual(1, result.returncode)
        self.assertIn("Limited: C#=4 iOS=5", result.stderr)

    def test_differing_name_is_rejected(self):
        result = self.check(self.managed, self.native.replace("Microphone", "MicrophonePermission"))
        self.assertEqual(1, result.returncode)
        self.assertIn("Microphone: C#=1 iOS=None", result.stderr)

    def test_implicit_values_are_rejected(self):
        result = self.check(self.managed.replace("Camera = 0", "Camera"), self.native)
        self.assertEqual(1, result.returncode)
        self.assertIn("explicit integer value", result.stderr)


if __name__ == "__main__":
    unittest.main()
