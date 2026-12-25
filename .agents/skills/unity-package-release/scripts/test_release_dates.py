"""Exercise release dates with Helsinki and UTC on different calendar days."""

from contextlib import ExitStack, contextmanager, nullcontext, redirect_stderr, redirect_stdout
import datetime as dt
import io
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import changelog
import release


VERSION = "1.0.2"
NOTES = "**Fixed**:\n- Reject incomplete statechart regions."
BEFORE_MIDNIGHT = "2026-12-24T23:59:59+00:00"
AT_MIDNIGHT = "2026-12-25T00:00:00+00:00"
NEXT_DAY = "2026-12-26T08:00:00+00:00"


@contextmanager
def helsinki_clock(instant):
    utc = dt.datetime.fromisoformat(instant)
    local = utc.astimezone(dt.timezone(dt.timedelta(hours=2)))

    class FixedDate(dt.date):
        @classmethod
        def today(cls):
            return local.date()

    class FixedDateTime(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return utc.astimezone(tz) if tz is not None else local.replace(tzinfo=None)

    with patch.object(dt, "date", FixedDate), patch.object(dt, "datetime", FixedDateTime):
        yield


class ReleaseDateTests(unittest.TestCase):
    def setUp(self):
        fixtures = ExitStack()
        self.addCleanup(fixtures.close)
        root = Path(fixtures.enter_context(tempfile.TemporaryDirectory()))
        self.path = root / "package"
        self.path.mkdir()
        self.manifest = self.path / "package.json"
        self.changelog = self.path / "CHANGELOG.md"
        self.event = root / "event.json"
        self.package = SimpleNamespace(
            path=self.path,
            changelog=self.changelog,
            folder="com.gamelovers.fixture",
            version=VERSION,
            pack_dir=root / "pack",
            repo="CoderGamester/Fixture",
            remote_tags=lambda: [],
        )
        self.git("init", "--quiet", "-b", "develop")
        manifest = {"name": self.package.folder, "version": "1.0.1"}
        self.manifest.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        self.history = b"# Changelog\n\n## [1.0.1] - 2026-12-20\n\n**Fixed**:\n- Keep published history.\n"
        self.changelog.write_bytes(self.history)
        self.base = self.commit("Published package")
        self.git("update-ref", "refs/remotes/origin/master", self.base)
        self.changelog.write_bytes(self.history.replace(b"## [1.0.1]", f"## [Unreleased]\n\n{NOTES}\n\n## [1.0.1]".encode()))
        self.commit("Pending fix")
        fixtures.enter_context(patch.object(release, "Package", return_value=self.package))
        fixtures.enter_context(patch.object(release, "fetch"))
        fixtures.enter_context(patch.object(release, "Lock", return_value=nullcontext()))
        fixtures.enter_context(patch.object(release, "assert_identity"))
        self.gh = fixtures.enter_context(patch.object(release, "gh"))

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Release fixture", "-c", "user.email=release@example.invalid",
             "-c", "commit.gpgSign=false", "-c", "core.hooksPath=/dev/null", "-C", str(self.path), *args],
            text=True,
        ).strip()

    def commit(self, title):
        self.git("add", "--", "package.json", "CHANGELOG.md")
        self.git("commit", "--quiet", "-m", title)
        return self.git("rev-parse", "HEAD")

    def driver(self, *args):
        output = io.StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            try:
                status = release.main(["release.py", *args])
            except SystemExit as error:
                status = error.code
        return status, output.getvalue()

    def prepare(self, *date):
        return self.driver("prepare", self.package.folder, VERSION, *date)

    def cut_candidate(self, date):
        manifest = self.manifest.read_text(encoding="utf-8")
        self.manifest.write_text(manifest.replace("1.0.1", VERSION), encoding="utf-8")
        notes = self.changelog.read_text(encoding="utf-8")
        self.changelog.write_text(notes.replace("[Unreleased]", f"[{VERSION}] - {date}"), encoding="utf-8")
        head = self.commit("Release candidate")
        self.event.write_text(json.dumps({"pull_request": {
            "base": {"sha": self.base, "ref": "master"},
            "head": {"sha": head, "ref": "develop"},
            "title": f"Release {VERSION}",
            "body": NOTES,
        }}), encoding="utf-8")

    def ci_preflight(self):
        return self.driver("preflight-pr", "--path", str(self.path), "--base", self.base, "--event", str(self.event))

    def test_prepare_defaults_to_utc_and_retains_date_on_later_retries(self):
        with helsinki_clock(BEFORE_MIDNIGHT):
            status, details = self.prepare()
        self.assertEqual(0, status, details)
        self.assertEqual(VERSION, json.loads(self.manifest.read_bytes())["version"])
        prepared_notes = self.changelog.read_bytes()
        self.assertIn(b"## [1.0.2] - 2026-12-24\n", prepared_notes)
        self.commit("Prepare release")
        with helsinki_clock(NEXT_DAY):
            status, details = self.prepare()
        self.assertEqual(0, status, details)
        self.assertEqual(prepared_notes, self.changelog.read_bytes())
        self.assertEqual("", self.git("status", "--porcelain"))

    def test_prepare_accepts_an_explicit_earlier_date(self):
        with helsinki_clock(BEFORE_MIDNIGHT):
            status, details = self.prepare("2026-12-23")
        self.assertEqual(0, status, details)
        self.assertIn(b"## [1.0.2] - 2026-12-23\n", self.changelog.read_bytes())

    def test_prepare_rejects_invalid_and_future_dates_without_editing_package(self):
        with helsinki_clock(BEFORE_MIDNIGHT):
            for date in ("2026-02-30", "2026-12-25"):
                with self.subTest(date=date):
                    status, details = self.prepare(date)
                    self.assertNotEqual(0, status, details)
                    self.assertIn(date, details)
                    self.assertEqual("", self.git("status", "--porcelain"))

    def test_local_and_ci_gate_agree_at_utc_midnight_and_later(self):
        self.cut_candidate("2026-12-25")
        with helsinki_clock(BEFORE_MIDNIGHT):
            with self.subTest(gate="local"):
                with self.assertRaisesRegex(changelog.ChangelogError, "future"):
                    changelog.validate_pending(self.changelog, VERSION, baseline_bytes=self.history)
            with self.subTest(gate="ci"):
                status, details = self.ci_preflight()
                self.assertNotEqual(0, status, details)
                self.assertIn("G10", details)
                self.assertIn("2026-12-25", details)
        for instant in (AT_MIDNIGHT, NEXT_DAY):
            with self.subTest(instant=instant), helsinki_clock(instant):
                section = changelog.validate_pending(self.changelog, VERSION, baseline_bytes=self.history)
                self.assertEqual("2026-12-25", section["date"])
                status, details = self.ci_preflight()
                self.assertEqual(0, status, details)
                self.assertIn("preflight-pr PASSED", details)

    def test_open_pr_on_later_day_preserves_original_candidate_and_notes(self):
        self.cut_candidate("2026-12-25")
        self.gh.side_effect = ("https://github.com/CoderGamester/Fixture/pull/42", "CoderGamester")
        with helsinki_clock(NEXT_DAY), redirect_stdout(io.StringIO()):
            url = release.open_pr(self.package, {})
        self.assertTrue(url.endswith("/pull/42"))
        self.assertEqual(NOTES + "\n", (self.package.pack_dir / "pr-body.md").read_text(encoding="utf-8"))
        self.assertEqual("", self.git("status", "--porcelain"))
