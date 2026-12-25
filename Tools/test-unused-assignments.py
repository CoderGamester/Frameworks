#!/usr/bin/env python3
"""Verify the IDE0059 gate against isolated Git history and the SDK analyzer."""

from collections import Counter
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest


CHECKER = Path(__file__).with_name("check-unused-assignments.py").resolve()
REGRESSION_CASES = CHECKER.parent / "UnusedAssignments" / "regression-cases.json"
SOURCE_PATH = "Runtime/Sample State.cs"
BASELINE = """internal sealed class Calculator
{
    public int Calculate()
    {
        int oldValue = 40;
        oldValue = 41;
        return oldValue;
    }
}
"""


class UnusedAssignmentGateTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.workspace = Path(scratch.name)
        self.repo = self.workspace / "package"
        self.repo.mkdir()
        self.env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "IDE0059 fixture",
            "GIT_AUTHOR_EMAIL": "ide0059-fixture@example.invalid",
            "GIT_COMMITTER_NAME": "IDE0059 fixture",
            "GIT_COMMITTER_EMAIL": "ide0059-fixture@example.invalid",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }
        self.git("init", "--quiet")
        self.write("package.json", '{"name":"com.gamelovers.fixture","version":"1.0.0"}\n')
        self.empty_base = self.record("Package metadata", "package.json")

    def git(self, *args, root=None):
        return subprocess.check_output(
            ["git", "-C", str(root or self.repo), "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false", *args],
            env=self.env, text=True,
        ).strip()

    def write(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def record(self, message, *paths):
        if paths:
            self.git("add", "--", *paths)
        self.git("commit", "--quiet", "-m", message)
        return self.git("rev-parse", "HEAD")

    def baseline(self):
        self.write(SOURCE_PATH, BASELINE)
        return self.record("Existing unnecessary assignment", SOURCE_PATH)

    def check(self, base, expected=0, head=None, host=None):
        args = [sys.executable, "-B", str(CHECKER), "--root", str(host or self.repo), "--base", base]
        if head:
            args.extend(("--head", head))
        if host:
            args.append("--host")
        result = subprocess.run(args, env=self.env, text=True, capture_output=True, timeout=90)
        details = result.stdout + result.stderr
        self.assertEqual(expected, result.returncode, details)
        return details

    def test_existing_assignment_survives_line_shift_and_an_unrelated_edit(self):
        base = self.baseline()
        self.write(SOURCE_PATH, "\n\n" + BASELINE.replace("oldValue = 41", "oldValue = 42"))
        self.record("Shift source and edit the live assignment", SOURCE_PATH)

        self.check(base)

    def test_member_identity_regressions(self):
        cases = json.loads(REGRESSION_CASES.read_text(encoding="utf-8"))
        paths = [f"Runtime/{case['name']}.cs" for case in cases]
        for path, case in zip(paths, cases):
            self.write(path, case["before"])
        base = self.record("Record assignment regression baselines", *paths)

        for path, case in zip(paths, cases):
            self.write(path, case["after"])
        self.record("Apply assignment regression candidates", *paths)

        details = self.check(base, expected=1)
        reported = Counter(re.findall(r"^(.+):[0-9]+: IDE0059:", details, re.MULTILINE))
        expected = {path: case["new"] for path, case in zip(paths, cases) if case["new"]}
        with self.subTest("new findings by path"):
            self.assertEqual(expected, reported, details)
        with self.subTest("comparison totals"):
            existing = sum(case["existing"] for case in cases)
            self.assertIn(
                f"IDE0059: {sum(expected.values())} new, {existing} existing across {len(paths)} changed C# files.",
                details,
            )

    def test_new_assignment_fails_without_reporting_the_shifted_base_violation(self):
        base = self.baseline()
        candidate = BASELINE.replace(
            "return oldValue;",
            "int newValue = 0;\n        newValue = oldValue * 2;\n        return newValue;",
        )
        self.write(SOURCE_PATH, "\n\n" + candidate)
        head = self.record("Add another unnecessary assignment", SOURCE_PATH)
        self.write(SOURCE_PATH, BASELINE)

        details = self.check(base, expected=1, head=head)
        self.assertIn("IDE0059", details)
        self.assertIn(SOURCE_PATH, details)
        self.assertIn("newValue", details)
        self.assertNotIn("oldValue", details)

    def test_assignment_in_an_added_source_file_fails(self):
        self.baseline()

        details = self.check(self.empty_base, expected=1)
        self.assertIn("IDE0059", details)
        self.assertIn(SOURCE_PATH, details)
        self.assertIn("oldValue", details)

    def test_rename_retains_existing_assignment(self):
        base = self.baseline()
        renamed = "Runtime/Renamed State.cs"
        self.git("mv", "--", SOURCE_PATH, renamed)
        self.record("Rename existing source")

        self.check(base)

    def test_renaming_text_to_csharp_checks_the_new_source(self):
        text_path = "Runtime/Sample State.txt"
        self.write(text_path, BASELINE)
        base = self.record("Record example as text", text_path)
        self.git("mv", "--", text_path, SOURCE_PATH)
        self.record("Publish example as C# source")

        details = self.check(base, expected=1)
        self.assertIn("IDE0059", details)
        self.assertIn(SOURCE_PATH, details)
        self.assertIn("oldValue", details)

    def test_other_code_style_findings_do_not_fail(self):
        self.write(SOURCE_PATH, """internal sealed class AdvisoryRules
{
    private int _readonlyCandidate = 1;
    private int _unread;
    private static void UnusedCallback() {}
    public int Read() => _readonlyCandidate;
    public void Write(int value) => _unread = value;
}
""")
        self.record("Add members covered only by advisory checks", SOURCE_PATH)

        self.check(self.empty_base)

    def test_invalid_base_fails_as_a_tool_error(self):
        self.baseline()

        self.check("no-such-base", expected=2)

    def test_target_fix_after_fork_does_not_make_old_pr_warning_new(self):
        fork = self.baseline()
        fixed = BASELINE.replace("int oldValue = 40;\n        oldValue = 41;", "int oldValue = 41;")
        self.write(SOURCE_PATH, fixed)
        target = self.record("Target branch fixes the baseline assignment", SOURCE_PATH)

        self.git("switch", "--quiet", "--detach", fork)
        self.write(SOURCE_PATH, "\n\n" + BASELINE.replace("oldValue = 41", "oldValue = 42"))
        pr_head = self.record("PR changes the live value independently", SOURCE_PATH)

        self.check(target, head=pr_head)

    def test_host_compares_package_pins_and_reports_the_full_path(self):
        package_base = self.baseline()
        self.write(SOURCE_PATH, "\n\n" + BASELINE.replace("oldValue = 41", "oldValue = 42"))
        package_shifted = self.record("Shift source without a new warning", SOURCE_PATH)
        new_path = "Runtime/New State.cs"
        self.write(new_path, BASELINE.replace("Calculator", "NewCalculator").replace("oldValue", "newValue"))
        package_new = self.record("Add source with a new warning", new_path)

        host = self.workspace / "Frameworks"
        package_path = Path("Packages/com.gamelovers.fixture")
        (host / package_path.parent).mkdir(parents=True)
        self.repo.rename(host / package_path)
        self.git("init", "--quiet", root=host)

        def pin(revision):
            self.git("update-index", "--add", "--cacheinfo", f"160000,{revision},{package_path.as_posix()}", root=host)
            self.git("commit", "--quiet", "-m", f"Pin {revision}", root=host)
            return self.git("rev-parse", "HEAD", root=host)

        host_base = pin(package_base)
        pin(package_shifted)
        self.check(host_base, host=host)

        pin(package_new)
        details = self.check(host_base, expected=1, host=host)
        self.assertIn(f"{package_path.as_posix()}/{new_path}", details)
        self.assertIn("newValue", details)
        self.assertNotIn("oldValue", details)


if __name__ == "__main__":
    unittest.main()
