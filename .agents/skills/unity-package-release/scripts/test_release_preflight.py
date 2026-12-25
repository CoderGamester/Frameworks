#!/usr/bin/env python3
"""Verify release preflight against real local Git state and Actions job fixtures."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import release


DRIVER = Path(__file__).with_name("release.py")
BASE_VERSION = "1.0.0"
RELEASE_VERSION = "1.0.1"
BASE_NOTES = "**New**:\n- Added the fixture package."
RELEASE_NOTES = "**Fixed**:\n- Reject incomplete release evidence."
PIN_A = "a" * 40
PIN_B = "b" * 40
HEAD_A = "1" * 40
HEAD_B = "2" * 40


class ReleasePullRequestTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.workspace = Path(scratch.name)
        self.package = self.workspace / "com.gamelovers.fixture"
        self.package.mkdir()
        self.manifest = self.package / "package.json"
        self.changelog = self.package / "CHANGELOG.md"
        self.event = self.workspace / "pull_request.json"
        self.git("init", "--quiet")
        self.write_release(BASE_VERSION, BASE_NOTES)
        self.base = self.commit("Record the base release", "package.json", "CHANGELOG.md")
        self.git("branch", "release-base", self.base)

    def git(self, *args):
        env = {**os.environ,
               "GIT_AUTHOR_NAME": "Release fixture", "GIT_AUTHOR_EMAIL": "release-fixture@example.invalid",
               "GIT_COMMITTER_NAME": "Release fixture", "GIT_COMMITTER_EMAIL": "release-fixture@example.invalid"}
        return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false",
                                        "-C", str(self.package), *args], env=env, text=True).strip()

    def commit(self, message, *paths):
        self.git("add", "--", *paths)
        self.git("commit", "--quiet", "-m", message)
        return self.git("rev-parse", "HEAD")

    def write_release(self, version, notes):
        manifest = {"name": self.package.name, "version": version, "unity": "6000.0"}
        self.manifest.write_text(json.dumps(manifest) + "\n", encoding="utf-8")
        existing = self.changelog.read_text(encoding="utf-8") if self.changelog.exists() else "# Changelog\n\n"
        self.changelog.write_text(existing.replace("# Changelog\n\n", f"# Changelog\n\n"
                                                    f"## [{version}] - 2025-12-24\n\n{notes}\n\n", 1),
                                  encoding="utf-8")

    def release_head(self):
        self.write_release(RELEASE_VERSION, RELEASE_NOTES)
        return self.commit("Cut the candidate release", "package.json", "CHANGELOG.md")

    def non_release_head(self):
        (self.package / "README.md").write_text("# Fixture\n", encoding="utf-8")
        return self.commit("Add package documentation", "README.md")

    def write_event(self, head, *, base=None, title=f"Release {RELEASE_VERSION}", body=RELEASE_NOTES):
        payload = {"action": "edited", "pull_request": {
            "base": {"sha": base or self.base, "ref": "master"},
            "head": {"sha": head, "ref": "develop"},
            "title": title,
            "body": body,
        }}
        self.event.write_text(json.dumps(payload), encoding="utf-8")

    def run_preflight(self, *, have_event=True, base="release-base", rejects=()):
        args = [sys.executable, "-B", str(DRIVER.resolve()), "preflight-pr", "--path", str(self.package), "--base", base]
        if have_event:
            args.extend(("--event", str(self.event)))
        result = subprocess.run(args, text=True, capture_output=True, check=False)
        details = result.stdout + result.stderr
        if rejects:
            self.assertNotEqual(0, result.returncode, details)
            self.assertNotIn("preflight-pr PASSED", details)
            for diagnostic in rejects:
                self.assertIn(diagnostic, details)
        else:
            self.assertEqual(0, result.returncode, details)
            self.assertIn("preflight-pr PASSED", details)
        return details

    def test_docs_pull_request_passes_at_the_exact_event_revisions(self):
        head = self.non_release_head()
        self.write_event(head, title="Update the README", body=None)
        details = self.run_preflight()
        self.assertIn(f"base {self.base}, head {head}", details)
        self.assertIn("non-release PR", details)

    def test_release_pull_request_passes_at_the_exact_event_revisions(self):
        head = self.release_head()
        self.write_event(head)
        details = self.run_preflight()
        self.assertIn(f"base {self.base}, head {head}", details)
        self.assertIn("G15 diff touches package.json and CHANGELOG.md", details)

    def test_version_change_without_event_fails(self):
        self.release_head()
        self.run_preflight(have_event=False, rejects=("G17", "--event"))

    def test_version_change_does_not_depend_on_pr_title_or_body(self):
        head = self.release_head()
        for title, body in (
            ("Ship the fix", RELEASE_NOTES),
            (f"Release {RELEASE_VERSION}", f"{RELEASE_NOTES}\n- Extra item."),
        ):
            with self.subTest(title=title, body=body):
                self.write_event(head, title=title, body=body)
                self.run_preflight()

    def test_missing_event_base_commit_fails_with_no_success_verdict(self):
        self.write_event(self.non_release_head())
        self.run_preflight(base="missing-base-ref", rejects=("missing-base-ref", "command failed"))

    def test_base_without_manifest_fails_with_no_success_verdict(self):
        head = self.non_release_head()
        self.git("checkout", "--orphan", "pre-manifest")
        self.git("rm", "--cached", "--", "package.json")
        self.manifest.unlink()
        self.git("commit", "--quiet", "-m", "Record a base without its manifest")
        base = self.git("rev-parse", "HEAD")
        self.git("checkout", "--detach", head)
        self.write_event(head, base=base)
        self.run_preflight(base=base, rejects=("package.json", base))

    def test_wrong_event_head_or_base_fails_even_for_docs_pull_request(self):
        head = self.non_release_head()
        for wrong_head, wrong_base in ((HEAD_A, self.base), (head, HEAD_B)):
            with self.subTest(head=wrong_head, base=wrong_base):
                self.write_event(wrong_head, base=wrong_base)
                self.run_preflight(rejects=("G17", "event requires", wrong_head, wrong_base))

    def test_edited_checkout_notes_cannot_masquerade_as_pull_request_head(self):
        head = self.release_head()
        self.write_event(head)
        with self.changelog.open("a", encoding="utf-8") as stream:
            stream.write("- Local notes after checkout.\n")

        self.run_preflight(rejects=("G15", "working-tree", "CHANGELOG.md", head))

    def test_changelog_modification_with_unchanged_version_fails(self):
        with self.changelog.open("a", encoding="utf-8") as stream:
            stream.write("- Changed the published notes.\n")
        head = self.commit("Modify a published section", "CHANGELOG.md")
        self.write_event(head)
        self.run_preflight(rejects=("G15", "does not bump the version"))

    def test_unrelated_base_and_head_fail_when_git_cannot_compute_the_diff(self):
        self.git("checkout", "--orphan", "unrelated")
        head = self.commit("Create an independent package history", "package.json", "CHANGELOG.md")
        self.write_event(head)
        self.run_preflight(rejects=("git", "diff", "no merge base"))


class ReleaseFanOutProofTests(unittest.TestCase):
    @staticmethod
    def workflow_at(head):
        pin = {HEAD_A: PIN_A, HEAD_B: PIN_B}.get(head)
        if not pin:
            return ""
        return (
            "jobs:\n  preflight:\n    steps:\n"
            f"      - uses: &checks CoderGamester/Frameworks/.github/actions/package-check@{pin}\n"
        )

    def test_successful_job_uses_the_workflow_head_of_that_exact_attempt(self):
        runs = {"workflow_runs": [
            {"id": 14, "run_attempt": 2, "head_sha": HEAD_A, "conclusion": "success"},
            {"id": 15, "run_attempt": 1, "head_sha": HEAD_B, "conclusion": "failure"},
        ]}
        calls = []

        def jobs_at(run_id, attempt):
            calls.append((run_id, attempt))
            return {"jobs": [{"name": "preflight", "conclusion": "success"}]}

        self.assertEqual({PIN_A}, release.proven_tooling_refs(runs, self.workflow_at, jobs_at))
        self.assertEqual([(14, 2)], calls)

    def test_unrelated_pin_cannot_prove_preflight_tooling(self):
        runs = {"workflow_runs": [{"id": 14, "run_attempt": 2, "head_sha": HEAD_A, "conclusion": "success"}]}
        workflows = (
            self.workflow_at(HEAD_A).replace("/package-check@", "/other-action@"),
            f"jobs:\n  preflight:\n    steps:\n      - uses: actions/checkout@v7\n        with:\n          ref: {PIN_A}\n",
        )
        for workflow in workflows:
            with self.subTest(workflow=workflow):
                jobs = {"jobs": [{"name": "preflight", "conclusion": "success"}]}
                self.assertEqual(set(), release.proven_tooling_refs(runs, lambda _: workflow, lambda *_: jobs))

    def test_successful_workflow_cannot_prove_a_skipped_or_absent_preflight(self):
        runs = {"workflow_runs": [{"id": 14, "run_attempt": 2, "head_sha": HEAD_A, "conclusion": "success"}]}
        for jobs in (
            [],
            [{"name": "notify-release", "conclusion": "success"}],
            [{"name": "preflight", "conclusion": "skipped"}, {"name": "notify-release", "conclusion": "success"}],
            [{"name": "preflight", "conclusion": "failure"}],
        ):
            with self.subTest(jobs=jobs):
                self.assertEqual(set(), release.proven_tooling_refs(runs, self.workflow_at, lambda *_: {"jobs": jobs}))

    def test_missing_run_id_or_attempt_cannot_prove_tooling(self):
        complete = {"id": 14, "run_attempt": 2, "head_sha": HEAD_A, "conclusion": "success"}
        for removed in ("id", "run_attempt"):
            with self.subTest(removed=removed):
                runs = {"workflow_runs": [{key: value for key, value in complete.items() if key != removed}]}
                def jobs_at(*_):
                    self.fail("An incomplete run identity must never be treated as a job lookup")
                self.assertEqual(set(), release.proven_tooling_refs(runs, self.workflow_at, jobs_at))


if __name__ == "__main__":
    unittest.main()
