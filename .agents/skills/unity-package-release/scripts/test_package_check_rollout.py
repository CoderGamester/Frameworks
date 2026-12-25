"""Exercise the package-check pin and GameData rollout gates offline."""

from contextlib import ExitStack, redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import release
import rollout_package_checks as rollout


OLD_PIN = "a" * 40
NEW_PIN = "b" * 40
EQUIVALENT_ANCESTOR = "f" * 40
EQUIVALENT_DESCENDANT = "1" * 40
PR_HEAD = "c" * 40
STALE_HEAD = "d" * 40
DEVELOP_HEAD = "e" * 40
TEMPLATE = (Path(__file__).parent.parent / "workflows/release-preflight.yml").read_bytes()
PLACEHOLDER = b"__FRAMEWORKS_TOOLING_REF__"
OLD_WORKFLOW = TEMPLATE.replace(PLACEHOLDER, OLD_PIN.encode())
NEW_WORKFLOW = TEMPLATE.replace(PLACEHOLDER, NEW_PIN.encode())
PILOT_REPO = "CoderGamester/Unity-GameData"
FOLLOWERS = {
    "services": "CoderGamester/Unity-Services",
    "statechart": "CoderGamester/Statechart-HFSM",
    "uiservice": "CoderGamester/Unity-UiService",
    "spreadsheetimporter": "CoderGamester/Unity-Spreadsheet-Importer",
    "mobileservices": "CoderGamester/Unity-MobileServices",
}
REPOSITORIES = {"gamedata": PILOT_REPO, **FOLLOWERS}
TOPIC = f"release/preflight-{NEW_PIN[:12]}"
WORKFLOW_PATH = ".github/workflows/release-preflight.yml"


def run_record(run_id=101, run_number=12, attempt=1, **overrides):
    return {
        "id": run_id,
        "run_number": run_number,
        "run_attempt": attempt,
        "event": "pull_request",
        "head_sha": PR_HEAD,
        "head_branch": TOPIC,
        "head_repository": {"full_name": PILOT_REPO},
        "path": WORKFLOW_PATH,
        "pull_requests": [{"number": 42, "base": {"ref": "develop"}}],
        "status": "completed",
        "conclusion": "success",
        **overrides,
    }


def jobs(preflight="success", guardrails="success", *, run_id=101, attempt=1):
    return {"jobs": [
        {"name": "preflight", "status": "completed", "conclusion": preflight,
         "run_id": run_id, "run_attempt": attempt},
        {"name": "Package guardrails", "status": "completed", "conclusion": guardrails,
         "run_id": run_id, "run_attempt": attempt},
    ]}


class WorkflowPinTests(unittest.TestCase):
    def test_exact_template_updates_only_the_full_action_pin(self):
        self.assertEqual(rollout.pinned_workflow(OLD_WORKFLOW, TEMPLATE, NEW_PIN),
                         (OLD_PIN, NEW_WORKFLOW))
        self.assertEqual(rollout.pinned_workflow(NEW_WORKFLOW, TEMPLATE, NEW_PIN),
                         (NEW_PIN, NEW_WORKFLOW))

    def test_ref_and_workflow_drift_are_refused(self):
        for name, installed, desired in (
            ("local tag", OLD_WORKFLOW, "develop"),
            ("abbreviated desired SHA", OLD_WORKFLOW, NEW_PIN[:12]),
            ("abbreviated installed SHA", OLD_WORKFLOW.replace(OLD_PIN.encode(), b"aaaa"), NEW_PIN),
            ("package workflow changed", OLD_WORKFLOW.replace(b"ubuntu-latest", b"ubuntu-24.04"), NEW_PIN),
        ):
            with self.subTest(name=name):
                with self.assertRaises(release.Fail):
                    rollout.pinned_workflow(installed, TEMPLATE, desired)


class PilotChecksTests(unittest.TestCase):
    def test_both_jobs_on_the_latest_attempt_of_the_exact_head_pass(self):
        older = run_record()
        latest = run_record(102, 13, 2)
        jobs_at = Mock(return_value=jobs(run_id=102, attempt=2))
        self.assertTrue(rollout.pilot_checks_passed({"workflow_runs": [older, latest]}, PR_HEAD, jobs_at))
        jobs_at.assert_called_once_with(102, 2)

    def test_pending_or_failed_latest_run_blocks_previous_success(self):
        older = run_record()
        for status, conclusion in (("queued", None), ("completed", "failure"), ("completed", "cancelled")):
            with self.subTest(status=status, conclusion=conclusion):
                latest = run_record(102, 13, status=status, conclusion=conclusion)
                jobs_at = Mock(return_value=jobs())
                self.assertFalse(rollout.pilot_checks_passed({"workflow_runs": [older, latest]}, PR_HEAD, jobs_at))
                jobs_at.assert_not_called()

    def test_jobs_pass_only_together_on_the_current_attempt(self):
        rerun = run_record(attempt=2)
        for preflight, guardrails in (("skipped", "success"), ("success", "failure"),
                                      ("success", "cancelled"), ("success", None)):
            with self.subTest(preflight=preflight, guardrails=guardrails):
                attempts = {1: jobs(), 2: jobs(preflight, guardrails, attempt=2)}
                jobs_at = Mock(side_effect=lambda run_id, attempt: attempts[attempt])
                self.assertFalse(rollout.pilot_checks_passed({"workflow_runs": [rerun]}, PR_HEAD, jobs_at))
                jobs_at.assert_called_once_with(101, 2)

    def test_unrelated_or_incomplete_runs_supply_no_evidence(self):
        for entry in (run_record(head_sha=STALE_HEAD), run_record(event="push"),
                      run_record(run_attempt=None), run_record(id=None), run_record(run_number=None)):
            with self.subTest(entry=entry):
                jobs_at = Mock(return_value=jobs())
                self.assertFalse(rollout.pilot_checks_passed({"workflow_runs": [entry]}, PR_HEAD, jobs_at))
                jobs_at.assert_not_called()

    def test_missing_or_ambiguous_jobs_fail_closed(self):
        complete = jobs()["jobs"]
        for selected in ([], complete[:1], [*complete, complete[0]]):
            with self.subTest(selected=selected):
                jobs_at = Mock(return_value={"jobs": selected})
                self.assertFalse(rollout.pilot_checks_passed({"workflow_runs": [run_record()]}, PR_HEAD, jobs_at))


class ToolingImpactTests(unittest.TestCase):
    def test_tooling_changed_compares_only_check_inputs(self):
        root = Path(__file__).resolve().parents[4]
        for changed, expected in (
            ([], False),
            (["README.md", "Tools/coverage.sh", "Tools/test-unused-assignments.py"], False),
            ([".github/actions/package-check/action.yml"], True),
            (["Tools/UnusedAssignments/Program.cs"], True),
            ([".agents/skills/unity-package-release/scripts/changelog.py"], True),
            ([".agents/skills/unity-package-release/workflows/release-preflight.yml"], False),
        ):
            with self.subTest(changed=changed):
                def git(path, *args, **kwargs):
                    self.assertEqual(root, path)
                    if args[0] == "rev-parse":
                        return {f"{OLD_PIN}^{{commit}}": OLD_PIN, "HEAD^{commit}": NEW_PIN}[args[-1]]
                    self.assertEqual(args[0], "diff")
                    separator = args.index("--")
                    self.assertEqual(args[separator - 2:separator], (OLD_PIN, NEW_PIN))
                    return "\n".join(file for file in changed if any(
                        file == scope or file.startswith(f"{scope}/") for scope in args[separator + 1:]
                    ))

                with patch.object(release, "git", side_effect=git):
                    self.assertEqual(expected, rollout.tooling_changed(root, OLD_PIN, "HEAD"))


def pull_request(branch, *, repo=PILOT_REPO, head=PR_HEAD):
    return {
        "number": 42,
        "state": "open",
        "html_url": f"https://github.com/{repo}/pull/42",
        "head": {"ref": branch, "repo": {"full_name": repo}, "sha": head},
        "base": {"ref": "develop", "repo": {"full_name": repo}},
        "merged_at": None,
    }


class PilotPullRequestTests(unittest.TestCase):
    branch = TOPIC

    def proposal(self, pr, *, workflow=NEW_WORKFLOW, files=None):
        if files is None:
            files = [{"status": "modified", "filename": ".github/workflows/release-preflight.yml"}]
        github = Mock(side_effect=(json.dumps([pr]), json.dumps(files)))
        with (patch.object(release, "gh", github),
              patch.object(rollout, "workflow_at", return_value=workflow) as read_workflow):
            result = rollout.existing_proposal(PILOT_REPO, self.branch, NEW_WORKFLOW)
        read_workflow.assert_called_once_with(PILOT_REPO, PR_HEAD)
        return result

    def test_same_repository_open_or_merged_proposal_is_reusable(self):
        for state, merged_at in (("open", None), ("closed", "2026-12-24T11:00:00Z")):
            with self.subTest(state=state):
                pr = dict(pull_request(self.branch), state=state, merged_at=merged_at)
                self.assertEqual(pr, self.proposal(pr))

    def test_rejects_wrong_repository_branch_base_or_closed_unmerged_proposal(self):
        for edit in (
            {"head": {"ref": self.branch, "repo": {"full_name": "other/Unity-GameData"}, "sha": PR_HEAD}},
            {"head": pull_request("release/preflight-unrelated")["head"]},
            {"base": {"ref": "master", "repo": {"full_name": PILOT_REPO}}},
            {"state": "closed"},
        ):
            with self.subTest(edit=edit):
                pr = dict(pull_request(self.branch), **edit)
                with self.assertRaises(release.Fail):
                    self.proposal(pr)

    def test_rejects_multiple_targets_for_the_same_branch(self):
        develop = pull_request(self.branch)
        master = dict(develop, number=43, base={"ref": "master", "repo": {"full_name": PILOT_REPO}})
        with patch.object(release, "gh", return_value=json.dumps([develop, master])) as github:
            with self.assertRaises(release.Fail):
                rollout.existing_proposal(PILOT_REPO, self.branch, NEW_WORKFLOW)
        (args,), _ = github.call_args
        query = parse_qs(urlsplit(args[1]).query)
        self.assertEqual(query["head"], [f"CoderGamester:{self.branch}"])
        self.assertNotIn("base", query)

    def test_rejects_wrong_pin_and_extra_proposal_paths(self):
        pr = pull_request(self.branch)
        with self.assertRaises(release.Fail):
            self.proposal(pr, workflow=OLD_WORKFLOW)
        files = [{"filename": ".github/workflows/release-preflight.yml", "status": "modified"},
                 {"filename": "README.md", "status": "modified"}]
        with self.assertRaises(release.Fail):
            self.proposal(pr, files=files)


class RolloutTests(unittest.TestCase):
    def setUp(self):
        fixtures = ExitStack()
        self.addCleanup(fixtures.close)
        self.root = Path(fixtures.enter_context(tempfile.TemporaryDirectory()))
        self.develop_workflows = dict.fromkeys(REPOSITORIES.values(), OLD_WORKFLOW)
        self.proposals = {}
        self.events = []
        self.runs = {"workflow_runs": [run_record(attempt=2)]}
        self.current_jobs = jobs(attempt=2)
        self.identical_inputs = False
        fixtures.enter_context(patch.object(release, "host_root", return_value=self.root))
        fixtures.enter_context(patch.object(release, "check_origin"))
        fixtures.enter_context(patch.object(release, "git", side_effect=self.merge_base))
        fixtures.enter_context(patch.object(release, "git_bytes", return_value=TEMPLATE))
        fixtures.enter_context(patch.object(release, "gh", side_effect=AssertionError("Unexpected GitHub access")))
        fixtures.enter_context(patch.object(release, "preflight_job_results", side_effect=self.read_jobs))
        fixtures.enter_context(patch.object(rollout, "github_json", side_effect=self.read_runs))
        fixtures.enter_context(patch.object(rollout, "latest_tooling_commit", return_value=NEW_PIN))
        fixtures.enter_context(patch.object(rollout, "tooling_changed", side_effect=self.tooling_changed))
        fixtures.enter_context(patch.object(rollout, "develop_tip", return_value=DEVELOP_HEAD))
        fixtures.enter_context(patch.object(rollout, "workflow_at", side_effect=self.read_develop_workflow))
        fixtures.enter_context(patch.object(rollout, "existing_proposal", side_effect=self.reuse_proposal))
        fixtures.enter_context(patch.object(rollout, "publish_update", side_effect=self.publish))

    def cli(self, *args, success=True):
        with redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            status = rollout.main(list(args))
        result = stdout.getvalue() + stderr.getvalue()
        self.assertEqual(0 if success else 1, status, result)
        return result

    def merge_base(self, path, command, left, right):
        self.assertEqual((self.root, "merge-base"), (path, command))
        history = (EQUIVALENT_ANCESTOR, OLD_PIN, NEW_PIN, EQUIVALENT_DESCENDANT)
        return min((left, right), key=history.index)

    def tooling_changed(self, path, before, head):
        self.assertEqual(path, self.root)
        self.assertEqual(head, NEW_PIN)
        return before == OLD_PIN and not self.identical_inputs

    def partial_rollout(self, pilot_pin=EQUIVALENT_ANCESTOR):
        self.develop_workflows.update(dict.fromkeys(REPOSITORIES.values(), NEW_WORKFLOW))
        self.develop_workflows[PILOT_REPO] = TEMPLATE.replace(PLACEHOLDER, pilot_pin.encode())
        self.develop_workflows[FOLLOWERS["uiservice"]] = TEMPLATE.replace(
            PLACEHOLDER, EQUIVALENT_ANCESTOR.encode())
        self.develop_workflows[FOLLOWERS["services"]] = OLD_WORKFLOW

    def read_develop_workflow(self, repo, revision):
        self.assertEqual(revision, DEVELOP_HEAD)
        return self.develop_workflows[repo]

    def reuse_proposal(self, repo, branch, expected):
        self.assertIn(repo, REPOSITORIES.values())
        self.assertEqual((branch, expected), (TOPIC, NEW_WORKFLOW))
        return self.proposals.get(repo)

    def publish(self, root, update, branch, tooling_ref):
        self.assertEqual((root, branch, tooling_ref), (self.root, TOPIC, NEW_PIN))
        repo = REPOSITORIES[update.package]
        self.assertEqual((update.base, update.before, update.after),
                         (DEVELOP_HEAD, self.develop_workflows[repo], NEW_WORKFLOW))
        self.assertNotIn(repo, self.proposals)
        self.events.append(repo)
        self.proposals[repo] = pull_request(branch, repo=repo)

    def read_runs(self, endpoint):
        query = urlsplit(endpoint)
        self.assertEqual(query.path, f"repos/{PILOT_REPO}/actions/workflows/release-preflight.yml/runs")
        params = parse_qs(query.query)
        self.assertEqual(params["branch"], [TOPIC])
        self.assertEqual(params["event"], ["pull_request"])
        self.assertEqual(params["head_sha"], [PR_HEAD])
        self.events.append("pilot runs")
        return self.runs

    def read_jobs(self, repo, run_id, attempt):
        self.assertEqual((repo, run_id, attempt), (PILOT_REPO, 101, 2))
        self.events.append("pilot jobs")
        return self.current_jobs

    def test_default_is_read_only_and_identical_inputs_ignore_other_shas(self):
        self.assertIn("Read-only plan", self.cli())
        self.assertEqual(self.events, [])
        self.identical_inputs = True
        self.assertIn("up to date", self.cli("--apply"))
        self.assertEqual(self.events, [])

    def test_full_rollout_publishes_followers_after_pilot_evidence_and_reuses_all_on_retry(self):
        self.cli("--apply", "--wait-seconds", "0")
        self.assertEqual(self.events[:3], [PILOT_REPO, "pilot runs", "pilot jobs"])
        self.assertCountEqual(self.events[3:], FOLLOWERS.values())
        self.events.clear()
        self.cli("--apply", "--wait-seconds", "0")
        self.assertEqual(self.events, ["pilot runs", "pilot jobs"])

    def test_pilot_only_neither_waits_nor_publishes_followers(self):
        self.cli("--apply", "--pilot-only")
        self.assertEqual(self.events, [PILOT_REPO])
        self.events.clear()
        self.cli("--apply", "--pilot-only")
        self.assertEqual(self.events, [])

    def test_failed_or_pending_pilot_blocks_followers_and_retry_resumes(self):
        self.runs = {"workflow_runs": []}
        self.cli("--apply", "--wait-seconds", "0", success=False)
        self.assertEqual(self.events, [PILOT_REPO, "pilot runs"])

        self.events.clear()
        self.runs = {"workflow_runs": [run_record(attempt=2)]}
        self.current_jobs = jobs(preflight="skipped", attempt=2)
        self.cli("--apply", "--wait-seconds", "0", success=False)
        self.assertEqual(self.events, ["pilot runs", "pilot jobs"])

        self.events.clear()
        self.current_jobs = jobs(attempt=2)
        self.cli("--apply", "--wait-seconds", "0")
        self.assertEqual(self.events[:2], ["pilot runs", "pilot jobs"])
        self.assertCountEqual(self.events[2:], FOLLOWERS.values())

    def test_single_remaining_follower_requires_evidence_from_already_merged_pilot(self):
        self.develop_workflows.update(dict.fromkeys(REPOSITORIES.values(), NEW_WORKFLOW))
        remaining = FOLLOWERS["services"]
        self.develop_workflows[remaining] = OLD_WORKFLOW
        self.cli("--apply", "--wait-seconds", "0", success=False)
        self.assertEqual(self.events, [])

        self.proposals[PILOT_REPO] = dict(pull_request(TOPIC), state="closed", merged_at="2026-12-24T11:00:00Z")
        self.runs = {"workflow_runs": [run_record(attempt=2, pull_requests=[])]}
        self.cli("--apply", "--wait-seconds", "0")
        self.assertEqual(self.events, ["pilot runs", "pilot jobs", remaining])

    def test_preview_identifies_pilot_recovery_for_one_stale_follower(self):
        self.partial_rollout()
        plan = self.cli().lower()
        self.assertIn("read-only plan", plan)
        candidate = next((line for line in plan.splitlines() if NEW_PIN in line), "")
        self.assertIn("gamedata", candidate)
        self.assertIn("services", candidate)
        self.assertEqual(self.events, [])

    def test_recovery_reuses_pilot_and_proposes_only_stale_follower_after_both_jobs_pass(self):
        self.partial_rollout()
        self.runs = {"workflow_runs": [run_record(attempt=2, status="queued", conclusion=None)]}
        self.cli("--apply", "--wait-seconds", "0", success=False)
        self.assertEqual(self.events, [PILOT_REPO, "pilot runs"])

        self.events.clear()
        self.runs = {"workflow_runs": [run_record(), run_record(attempt=2)]}
        self.current_jobs = jobs(guardrails="skipped", attempt=2)
        self.cli("--apply", "--wait-seconds", "0", success=False)
        self.assertEqual(self.events, ["pilot runs", "pilot jobs"])

        self.events.clear()
        self.current_jobs = jobs(attempt=2)
        self.cli("--apply", "--wait-seconds", "0")
        self.assertEqual(self.events, ["pilot runs", "pilot jobs", FOLLOWERS["services"]])

    def test_pilot_only_can_open_recovery_pilot_without_waiting(self):
        self.partial_rollout()
        self.cli("--apply", "--pilot-only", "--wait-seconds", "0")
        self.assertEqual(self.events, [PILOT_REPO])

    def test_equivalent_descendant_stays_pinned_without_candidate_proof(self):
        self.partial_rollout(EQUIVALENT_DESCENDANT)
        self.cli("--apply", "--wait-seconds", "0", success=False)
        self.assertEqual(self.events, [])

    def test_equivalent_pilot_can_reuse_a_merged_exact_candidate(self):
        self.partial_rollout()
        self.proposals[PILOT_REPO] = dict(pull_request(TOPIC), state="closed", merged_at="2026-12-24T11:00:00Z")
        self.runs = {"workflow_runs": [run_record(attempt=2, pull_requests=[])]}
        self.cli("--apply", "--wait-seconds", "0")
        self.assertEqual(self.events, ["pilot runs", "pilot jobs", FOLLOWERS["services"]])

    def test_run_must_belong_to_the_game_data_pr_before_any_follower_proposal(self):
        self.proposals[PILOT_REPO] = pull_request(TOPIC)
        for evidence in (
            {"head_sha": STALE_HEAD},
            {"head_branch": "release/preflight-other"},
            {"path": ".github/workflows/other.yml"},
            {"head_repository": {"full_name": "other/Unity-GameData"}},
            {"pull_requests": [{"number": 41, "base": {"ref": "develop"}}]},
            {"pull_requests": [{"number": 42, "base": {"ref": "master"}}]},
            {"pull_requests": []},
        ):
            with self.subTest(evidence=evidence):
                self.events.clear()
                self.runs = {"workflow_runs": [run_record(attempt=2, **evidence)]}
                self.cli("--apply", "--wait-seconds", "0", success=False)
                self.assertEqual(self.events, ["pilot runs"])

    def test_pilot_head_moving_during_check_blocks_all_followers(self):
        self.proposals[PILOT_REPO] = pull_request(TOPIC)
        initial = self.proposals[PILOT_REPO]
        advanced = pull_request(TOPIC, head=STALE_HEAD)
        with patch.object(rollout, "existing_proposal", side_effect=(initial, initial, advanced)):
            self.cli("--apply", "--wait-seconds", "0", success=False)
        self.assertEqual(self.events, ["pilot runs", "pilot jobs"])

    def test_drift_in_one_follower_prevents_any_proposal(self):
        repo = FOLLOWERS["statechart"]
        for drift in (OLD_WORKFLOW + b"# local deviation\n", OLD_WORKFLOW.replace(OLD_PIN.encode(), b"develop")):
            with self.subTest(drift=drift):
                self.develop_workflows[repo] = drift
                self.assertIn(repo, self.cli("--apply", success=False))
                self.assertEqual(self.events, [])


class PublishUpdateTests(unittest.TestCase):
    def setUp(self):
        fixtures = ExitStack()
        self.addCleanup(fixtures.close)
        self.root = Path(fixtures.enter_context(tempfile.TemporaryDirectory()))
        self.package = self.root / "Packages/com.gamelovers.gamedata"
        self.package.mkdir(parents=True)
        self.update = rollout.PinUpdate("gamedata", DEVELOP_HEAD, OLD_WORKFLOW, NEW_WORKFLOW)
        self.latest = fixtures.enter_context(patch.object(rollout, "latest_tooling_commit", return_value=NEW_PIN))
        self.fetch = fixtures.enter_context(patch.object(release, "fetch_develop", return_value=DEVELOP_HEAD))
        self.git = fixtures.enter_context(patch.object(release, "git", side_effect=self.local_git))
        self.read = fixtures.enter_context(patch.object(release, "git_bytes", return_value=OLD_WORKFLOW))
        self.origin = fixtures.enter_context(patch.object(release, "check_origin"))
        self.proposal = fixtures.enter_context(patch.object(release, "propose_change", return_value="fixture PR"))
        fixtures.enter_context(redirect_stdout(io.StringIO()))

    def local_git(self, path, *args):
        self.assertEqual(self.package, path)
        if args == ("rev-parse", "--show-toplevel"):
            return str(path)
        if args == ("ls-tree", DEVELOP_HEAD, "--", WORKFLOW_PATH):
            return f"100644 blob {OLD_PIN}\t{WORKFLOW_PATH}"
        self.assertEqual(("hash-object", "-w"), args[:2])
        self.assertEqual(NEW_WORKFLOW, Path(args[2]).read_bytes())
        return PR_HEAD

    def test_proposes_one_exact_blob_in_the_approved_repo(self):
        rollout.publish_update(self.root, self.update, TOPIC, NEW_PIN)
        self.origin.assert_called_once_with(self.package, PILOT_REPO)
        self.proposal.assert_called_once_with(self.package, PILOT_REPO, DEVELOP_HEAD, TOPIC,
                                              "Update package checks", {WORKFLOW_PATH: ("100644", PR_HEAD)})

    def test_moving_host_or_package_or_changed_base_contents_stop_before_writing(self):
        for latest, base, content in ((STALE_HEAD, DEVELOP_HEAD, OLD_WORKFLOW),
                                      (NEW_PIN, STALE_HEAD, OLD_WORKFLOW),
                                      (NEW_PIN, DEVELOP_HEAD, NEW_WORKFLOW)):
            with self.subTest(latest=latest, base=base, content_changed=content != OLD_WORKFLOW):
                self.latest.return_value = latest
                self.fetch.side_effect = [DEVELOP_HEAD, base]
                self.read.return_value = content
                self.git.reset_mock()
                with self.assertRaises(release.Fail):
                    rollout.publish_update(self.root, self.update, TOPIC, NEW_PIN)
                self.assertFalse(any(call.args[1] == "hash-object" for call in self.git.call_args_list))
                self.proposal.assert_not_called()
