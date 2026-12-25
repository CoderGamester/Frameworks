"""Verify release status against real package Git history and an observed host pin."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import release


class HostPinTests(unittest.TestCase):
    workflow = ".github/workflows/release-preflight.yml"
    package_id = "com.gamelovers.gamedata"
    version = "1.0.0"

    def setUp(self):
        fixtures = ExitStack()
        self.addCleanup(fixtures.close)
        self.path = Path(fixtures.enter_context(tempfile.TemporaryDirectory()))
        fixtures.enter_context(patch.dict(os.environ, {
            "GIT_ALLOW_PROTOCOL": "file",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "RELEASE_APPROVED_HEAD": "",
        }))
        self.git("init", "-qb", "develop")
        self.git("remote", "add", "origin", str(self.path))
        self.write("package.json", json.dumps({"name": self.package_id, "version": self.version}))
        self.write("CHANGELOG.md", f"## [{self.version}] - 2026-01-01\n\n- Release.")
        self.write("Runtime.cs", "Initial runtime")
        self.write("Runtime.cs.meta", "Initial metadata")
        self.write(self.workflow, "name: Original workflow")
        self.base = self.commit("Before release")
        self.write("Runtime.cs", "Released runtime")
        self.source = self.commit("Packaged source")
        self.merge = self.git("commit-tree", f"{self.source}^{{tree}}",
                              "-p", self.base, "-p", self.source, "-m", "Release merge")
        self.git("update-ref", "refs/remotes/origin/master", self.merge)
        self.git("update-ref", "refs/remotes/origin/develop", self.source)
        self.git("tag", "-a", self.version, "-m", "", self.merge)
        self.pkg = SimpleNamespace(
            path=self.path, host=self.path, folder=self.package_id, id=self.package_id,
            version=self.version, repo="CoderGamester/Unity-GameData",
            origin_slug="CoderGamester/Unity-GameData", changelog=self.path / "CHANGELOG.md",
            tarball=self.path / f"{self.package_id}-{self.version}.tgz",
            remote_tags=lambda: [self.version],
        )
        self.published = json.dumps({
            "isDraft": False,
            "assets": [{"name": self.pkg.tarball.name, "state": "uploaded"}],
        })
        fixtures.enter_context(patch.object(release, "check_origin"))
        fixtures.enter_context(patch.object(release, "fetch"))

    def git(self, *args):
        return release.git(self.path, "-c", "user.name=Fixture",
                           "-c", "user.email=fixture@example.invalid",
                           "-c", "core.hooksPath=/dev/null", *args)

    def write(self, name, content):
        path = self.path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content + "\n", encoding="utf-8")

    def commit(self, message):
        self.git("add", "--all")
        self.git("commit", "-qm", message)
        return self.git("rev-parse", "HEAD")

    def assert_pin(self, pointer, *, current, released=True, source=None):
        with (patch.object(release, "host_pointer", return_value=pointer),
              patch.object(release, "gh", side_effect=["[]", self.published])):
            facts = release.facts(self.pkg)
        self.assertEqual((source or self.source) if released else None, facts["release_source"])
        self.assertEqual(pointer, facts["pointer"])
        self.assertEqual(current, facts["pointer_current"])
        phase, _ = release.resolve_phase(self.pkg, facts)
        self.assertEqual("P7_DONE" if current else "P6_HOST_BUMP", phase)

    def test_exact_release_source_is_current(self):
        self.assert_pin(self.source, current=True)

    def test_workflow_only_descendant_finishes_original_release(self):
        self.write(self.workflow, "name: Updated workflow")
        self.assert_pin(self.commit("Update release workflow"), current=True)

    def test_workflow_pin_after_untagged_same_version_merge_is_stale(self):
        self.write("Runtime.cs", "Unreleased runtime")
        later_source = self.commit("Same-version runtime work")
        later_merge = self.git("commit-tree", f"{later_source}^{{tree}}",
                               "-p", self.merge, "-p", later_source, "-m", "Later merge")
        self.git("update-ref", "refs/remotes/origin/master", later_merge)
        self.write(self.workflow, "name: Updated workflow")
        self.assert_pin(self.commit("Update release workflow"), current=False, source=later_source)

    def test_tagged_merge_with_different_tree_from_source_cannot_validate_workflow_pin(self):
        different_merge = self.git("commit-tree", f"{self.base}^{{tree}}",
                                   "-p", self.base, "-p", self.source, "-m", "Merge changes runtime")
        self.git("update-ref", "refs/remotes/origin/master", different_merge)
        self.git("tag", "-fa", self.version, "-m", "", different_merge)
        self.write(self.workflow, "name: Updated workflow")
        self.assert_pin(self.commit("Update release workflow"), current=False)

    def test_net_workflow_changes_still_count_after_a_runtime_revert(self):
        self.write("Runtime.cs", "Temporary runtime")
        self.commit("Change runtime")
        self.write("Runtime.cs", "Released runtime")
        self.write(self.workflow, "name: Updated workflow")
        self.assert_pin(self.commit("Revert runtime and update workflow"), current=True)

    def test_mixed_workflow_and_other_changes_keep_host_pin_stale(self):
        for outside in ("Runtime.cs", "Runtime.cs.meta", ".github/actions/package-check/action.yml",
                        ".github/workflows-backup/preflight.yml"):
            with self.subTest(path=outside):
                self.git("checkout", "-q", "--detach", self.source)
                self.write(self.workflow, "name: Updated workflow")
                self.write(outside, "Changed outside workflow directory")
                self.assert_pin(self.commit("Mixed changes"), current=False)

    def test_mode_only_change_outside_workflows_keeps_host_pin_stale(self):
        self.write(self.workflow, "name: Updated workflow")
        self.git("add", "--", self.workflow)
        self.git("update-index", "--chmod=+x", "Runtime.cs")
        self.git("commit", "-qm", "Update workflow and runtime mode")
        self.assert_pin(self.git("rev-parse", "HEAD"), current=False)

    def test_moves_across_workflow_boundary_keep_host_pin_stale(self):
        for before, after in ((self.workflow, ".github/release-preflight.yml"),
                              ("Runtime.cs", ".github/workflows/runtime.yml")):
            with self.subTest(before=before, after=after):
                self.git("checkout", "-q", "--detach", self.source)
                self.git("mv", before, after)
                self.assert_pin(self.commit("Move across workflow boundary"), current=False)

    def test_symlink_and_gitlink_under_workflows_keep_host_pin_stale(self):
        link = ".github/workflows/shared"
        (self.path / link).symlink_to("../../Runtime.cs")
        self.assert_pin(self.commit("Add workflow symlink"), current=False)
        self.git("checkout", "-q", "--detach", self.source)
        self.git("update-index", "--add", "--cacheinfo", f"160000,{self.source},{link}")
        self.git("commit", "-qm", "Add workflow gitlink")
        self.assert_pin(self.git("rev-parse", "HEAD"), current=False)

    def test_matching_workflow_tree_on_divergent_history_keeps_host_pin_stale(self):
        self.write(self.workflow, "name: Updated workflow")
        equivalent = self.commit("Update release workflow")
        divergent = self.git("commit-tree", f"{equivalent}^{{tree}}",
                             "-p", self.base, "-m", "Parallel history")
        self.assert_pin(divergent, current=False)

    def test_empty_net_diff_keeps_host_pin_stale(self):
        self.write(self.workflow, "name: Updated workflow")
        self.commit("Update release workflow")
        self.write(self.workflow, "name: Original workflow")
        self.assert_pin(self.commit("Revert workflow"), current=False)

    def test_unknown_pointer_or_missing_release_source_keeps_host_pin_stale(self):
        self.assert_pin("f" * 40, current=False)
        self.git("update-ref", "refs/remotes/origin/master", self.source)
        self.assert_pin(self.source, current=False, released=False)
