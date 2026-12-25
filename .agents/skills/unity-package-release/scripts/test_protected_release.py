"""Verify protected-branch proposals against local Git and simulated PRs."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import release


class ProtectedRelease(unittest.TestCase):
    repo = "CoderGamester/Frameworks"
    branch = "release/example-pin"
    folder = "com.gamelovers.fixture"
    pin = f"Packages/{folder}"
    log = ".architecture-log.md"
    url = f"https://github.com/{repo}/pull/42"

    def setUp(self):
        fixtures = ExitStack()
        self.addCleanup(fixtures.close)
        scratch = Path(fixtures.enter_context(tempfile.TemporaryDirectory()))
        fixtures.enter_context(patch.dict(os.environ, {
            "GIT_ALLOW_PROTOCOL": "file", "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }))
        self.root, self.remote = scratch / "host", scratch / "remote.git"
        self.git("init", "-q", "-b", "develop", str(self.root), at=scratch)
        self.git("init", "-q", "--bare", "-b", "develop", str(self.remote), at=scratch)
        (self.root / self.log).write_text("base\n", encoding="utf-8")
        self.git("add", self.log)
        self.git("update-index", "--add", "--cacheinfo", f"160000,{'a' * 40},{self.pin}")
        self.git("commit", "-qm", "Base")
        self.base = self.git("rev-parse", "HEAD")
        self.git("remote", "add", "origin", str(self.remote))
        self.git("push", "-q", "origin", "develop")
        self.blob = self.git("hash-object", "-w", "--stdin", input="Proposed log\n")
        self.changes = {self.log: ("100644", self.blob), self.pin: ("160000", "b" * 40)}
        self.prs = []
        fixtures.enter_context(patch.object(release, "gh", side_effect=self.fake_gh))
        fixtures.enter_context(patch.object(release, "assert_identity"))
        fixtures.enter_context(patch.object(release, "check_origin", create=True))

    def git(self, *args, at=None, input=None):
        return subprocess.run(
            ["git", "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
             "-c", "core.hooksPath=/dev/null", "-C", str(at or self.root), *args],
            check=True, capture_output=True, text=True, input=input,
        ).stdout.strip()

    def remote_tip(self, branch):
        return self.git("rev-parse", f"refs/heads/{branch}", at=self.remote)

    def fake_gh(self, args, check=True):
        if args[:2] == ["pr", "list"]:
            self.assertEqual(args[args.index("--state") + 1], "all")
            return json.dumps(self.prs)
        self.assertEqual(args[:2], ["pr", "create"])
        self.assertFalse(self.prs, "A retry must never open another PR")
        self.assertEqual(args[args.index("--base") + 1], "develop")
        self.assertEqual(args[args.index("--head") + 1], self.branch)
        self.prs.append({"url": self.url, "state": "OPEN", "baseRefName": "develop",
                         "headRepositoryOwner": {"login": "CoderGamester"},
                         "isCrossRepository": False, "headRefOid": self.remote_tip(self.branch)})
        return self.url

    def propose(self):
        return release.propose_change(self.root, self.repo, self.base, self.branch,
                                      "Pin the fixture package", self.changes)

    def local_state(self):
        return (self.git("symbolic-ref", "HEAD"), self.git("rev-parse", "HEAD"),
                self.git("ls-files", "--stage"), self.git("status", "--porcelain"),
                (self.root / self.log).read_bytes())

    def test_exact_remote_proposal_leaves_dirty_checkout_and_reuses_pr(self):
        log = self.root / self.log
        log.write_text("staged\n", encoding="utf-8")
        self.git("add", self.log)
        log.write_text("unstaged\n", encoding="utf-8")
        before = self.local_state()

        self.assertEqual(self.propose(), self.url)
        head = self.remote_tip(self.branch)
        self.assertEqual(self.git("rev-parse", f"{head}^", at=self.remote), self.base)
        self.assertEqual(self.remote_tip("develop"), self.base)
        self.assertEqual(self.git("diff", "--name-only", self.base, head, at=self.remote).splitlines(),
                         [self.log, self.pin])
        for path, (mode, sha) in self.changes.items():
            entry = self.git("ls-tree", head, "--", path, at=self.remote).split()
            self.assertEqual((entry[0], entry[2]), (mode, sha))
        self.assertEqual(self.local_state(), before)

        self.assertEqual(self.propose(), self.url)
        self.assertEqual(self.remote_tip(self.branch), head)
        self.assertEqual(self.local_state(), before)

    def test_changed_tree_and_closed_pr_are_refused(self):
        self.propose()
        head = self.remote_tip(self.branch)
        with self.subTest("different requested tree"):
            old_entry = self.changes[self.pin]
            self.changes[self.pin] = ("160000", "c" * 40)
            with self.assertRaises(release.Fail):
                self.propose()
            self.changes[self.pin] = old_entry
            self.assertEqual(self.remote_tip(self.branch), head)
        with self.subTest("closed PR"):
            self.prs[0]["state"] = "CLOSED"
            with self.assertRaises(release.Fail):
                self.propose()
            self.assertEqual(self.remote_tip(self.branch), head)

    def test_host_pointer_refreshes_stale_remote_tracking_ref(self):
        other = self.root.with_name("other")
        self.git("clone", "-q", str(self.remote), str(other))
        self.git("update-index", "--cacheinfo", f"160000,{'b' * 40},{self.pin}", at=other)
        self.git("commit", "-qm", "Merge pin", at=other)
        self.git("push", "-q", "origin", "develop", at=other)
        self.assertEqual(self.git("rev-parse", "HEAD", "origin/develop").splitlines(), [self.base] * 2)
        self.assertEqual(release.host_pointer(self.root, self.folder), "b" * 40)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.base)

    def test_install_preflight_no_push_reuses_local_commit(self):
        package_root = self.root.with_name("package")
        self.git("clone", "-q", str(self.remote), str(package_root))
        package = SimpleNamespace(folder=self.folder, path=package_root, repo=self.repo)
        args = SimpleNamespace(packages=[self.folder], no_push=True)
        remote_refs = self.git("show-ref", at=self.remote)

        with patch.object(release, "Package", return_value=package), \
             patch.object(release, "host_root", return_value=self.root):
            self.assertEqual(release.cmd_install_preflight(args), 0)
            installed = self.git("rev-parse", "HEAD", at=package_root)
            self.assertEqual(self.git("rev-parse", "HEAD^", at=package_root), self.base)
            self.assertEqual(self.git("show-ref", at=self.remote), remote_refs)

            self.assertEqual(release.cmd_install_preflight(args), 0)
            self.assertEqual(self.git("rev-parse", "HEAD", at=package_root), installed)
            self.assertEqual(self.git("show-ref", at=self.remote), remote_refs)


class Completion(unittest.TestCase):
    def test_waiting_host_pin_returns_after_one_proposal(self):
        package = SimpleNamespace(folder="fixture", id="com.gamelovers.fixture", version="1.0.0")
        args = SimpleNamespace(package=package.folder, allow_removals=False, tier=None)
        with patch.object(release, "Package", return_value=package), \
             patch.object(release, "facts", return_value={"tarball_present": False}), \
             patch.object(release, "resolve_phase", return_value=("P6_HOST_BUMP", "pin pending")), \
             patch.object(release, "run_driver", side_effect=[None, AssertionError("Retried bump-host")]) as driver:
            self.assertNotEqual(release.cmd_complete(args), 0)
        self.assertEqual(driver.call_count, 1)
        self.assertEqual(driver.call_args.args[0], ["bump-host", package.folder])


class WaitForMerge(unittest.TestCase):
    expected, different, merge = "a" * 40, "b" * 40, "c" * 40
    package = SimpleNamespace(folder="fixture", id="com.gamelovers.fixture", version="1.0.0")

    def setUp(self):
        fixtures = ExitStack()
        self.addCleanup(fixtures.close)
        self.facts = fixtures.enter_context(patch.object(release, "facts"))
        self.phase = fixtures.enter_context(patch.object(release, "resolve_phase"))
        self.find_merge = fixtures.enter_context(patch.object(release, "find_merge_commit", return_value=self.merge))
        self.sleep = fixtures.enter_context(patch("time.sleep"))
        self.pr = {"number": 42, "url": ProtectedRelease.url, "headRefOid": self.expected,
                   "isCrossRepository": False}
        self.pending = {"open_pr": self.pr, "pr_notes_current": True, "develop_tip": self.expected,
                        "release_source": None, "merged_prs": [], "closed_unmerged": []}
        self.merged = {**self.pending, "open_pr": None, "pr_notes_current": False,
                       "release_source": self.expected, "merged_prs": [
                           {**self.pr, "mergeCommit": {"oid": self.merge}}]}

    def test_waits_until_the_exact_pr_merge_is_verified(self):
        self.facts.side_effect = [self.pending, self.merged]
        self.phase.side_effect = [("P2_AWAIT_MERGE", "open"), ("P3_TAG", "merged")]
        self.assertIsNone(release.wait_for_merge(self.package, self.expected))
        self.assertEqual(self.facts.call_count, 2)
        self.sleep.assert_called_once()
        self.find_merge.assert_called_once_with(self.package, self.merged)

    def test_refuses_drift_or_closed_pr(self):
        for changes, phase in (
            ({"develop_tip": self.different}, "P2_AWAIT_MERGE"),
            ({"open_pr": {**self.pr, "headRefOid": self.different}}, "P2_AWAIT_MERGE"),
            ({"open_pr": {**self.pr, "isCrossRepository": True}}, "P2_AWAIT_MERGE"),
            ({"pr_notes_current": False}, "P2_SYNC_NOTES"),
            ({"open_pr": None, "closed_unmerged": [self.pr]}, "P2x_PR_CLOSED"),
        ):
            with self.subTest(changes=changes):
                self.phase.return_value = (phase, "invalid PR")
                self.facts.side_effect = [{**self.pending, **changes}]
                with self.assertRaises(release.Fail):
                    release.wait_for_merge(self.package, self.expected)
        self.sleep.assert_not_called()

    def test_refuses_an_unrelated_merge_commit(self):
        self.phase.return_value = ("P3_TAG", "merged")
        self.facts.side_effect = [self.merged]
        self.find_merge.return_value = self.different
        with self.assertRaises(release.Fail):
            release.wait_for_merge(self.package, self.expected)
