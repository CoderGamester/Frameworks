"""Verify workspace reports against isolated local Git repositories."""

from contextlib import ExitStack, redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import release


class WorkspaceTests(unittest.TestCase):
    pin = "Packages/com.gamelovers.services"

    def setUp(self):
        fixtures = ExitStack()
        self.addCleanup(fixtures.close)
        scratch = Path(fixtures.enter_context(tempfile.TemporaryDirectory()))
        self.root = scratch / "host"
        self.source = scratch / "source"
        self.package = self.root / self.pin
        fixtures.enter_context(patch.dict(os.environ, {
            "FRAMEWORKS_ROOT": str(self.root),
            "GIT_ALLOW_PROTOCOL": "file",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }))
        self.git("init", "-q", "-b", "develop", str(self.root), at=scratch)
        self.git("init", "-q", "-b", "develop", str(self.source))
        (self.source / "package.json").write_text(
            '{"name":"com.gamelovers.services","version":"1.0.0"}\n', encoding="utf-8",
        )
        self.git("add", "package.json", at=self.source)
        self.git("commit", "-qm", "Initial package", at=self.source)
        self.git("submodule", "add", "-q", "-b", "develop", str(self.source), self.pin)
        self.note = self.root / "notes.txt"
        self.note.write_text("Committed\n", encoding="utf-8")
        self.git("add", "notes.txt")
        self.git("commit", "-qm", "Initial host")

    def git(self, *args, at=None):
        return subprocess.check_output(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
             "-c", "core.hooksPath=/dev/null", "-C", str(at or self.root), *args],
            text=True,
        ).strip()

    def workspace_rows(self, *packages):
        output = io.StringIO()
        with patch.object(release, "ALL_PACKAGES", list(packages)), redirect_stdout(output):
            self.assertEqual(release.main(["release.py", "workspace"]), 0, output.getvalue())
        rows = [line.split() for line in output.getvalue().splitlines() if line.strip()]
        return {row[0]: row[1:] for row in rows}

    def git_state(self, path):
        index = path / self.git("rev-parse", "--git-path", "index", at=path)
        return (self.git("symbolic-ref", "HEAD", at=path),
                self.git("show-ref", at=path), index.read_bytes())

    def test_staged_pin_and_package_edits_are_reported_independently(self):
        self.git("commit", "-qm", "Local package commit", "--allow-empty", at=self.package)
        self.git("add", self.pin)
        self.note.write_text("Staged\n", encoding="utf-8")
        self.git("add", "notes.txt")
        self.note.write_text("Unstaged\n", encoding="utf-8")
        (self.root / "untracked.txt").write_text("Host file\n", encoding="utf-8")
        (self.package / "untracked.txt").write_text("Package file\n", encoding="utf-8")
        before = (self.git_state(self.root), self.git_state(self.package))

        rows = self.workspace_rows("services")

        self.assertEqual(rows["Frameworks"], ["develop", "2", "-", "-", "unknown", "?", "?"])
        self.assertEqual(rows["services"], ["develop", "1", "yes", "different", "origin/develop", "1", "0"])
        self.assertEqual((self.git_state(self.root), self.git_state(self.package)), before)
        self.assertEqual(self.note.read_text(encoding="utf-8"), "Unstaged\n")
        self.assertEqual((self.package / "untracked.txt").read_text(encoding="utf-8"), "Package file\n")

    def test_clean_pin_difference_and_cached_divergence(self):
        self.git("commit", "-qm", "Local package commit", "--allow-empty", at=self.package)
        self.git("commit", "-qm", "First upstream commit", "--allow-empty", at=self.source)
        self.git("commit", "-qm", "Second upstream commit", "--allow-empty", at=self.source)
        self.git("fetch", "-q", "origin", at=self.package)

        rows = self.workspace_rows("services")

        self.assertEqual(rows["Frameworks"], ["develop", "0", "-", "-", "unknown", "?", "?"])
        self.assertEqual(rows["services"], ["develop", "0", "no", "different", "origin/develop", "1", "2"])

    def test_absent_package_does_not_hide_available_repositories(self):
        (self.root / "Packages/com.gamelovers.statechart").mkdir()

        rows = self.workspace_rows("services", "statechart")

        self.assertEqual(rows["Frameworks"], ["develop", "0", "-", "-", "unknown", "?", "?"])
        self.assertEqual(rows["services"], ["develop", "0", "no", "same", "origin/develop", "0", "0"])
        self.assertEqual(len(rows["statechart"]), 7)
        self.assertEqual(rows["statechart"][-3:], ["unknown", "?", "?"])
