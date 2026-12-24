#!/usr/bin/env python3
"""Exercise the MobileServices catalog CLI against copies of the shipped scenes."""

from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


TOOLS = Path(__file__).resolve().parent
SAMPLE = TOOLS.parent / "Packages/com.gamelovers.mobileservices/Samples~/MobileServicesSamples"
CATALOG = "Editor/Build/MobileServicesSampleBuildCatalog.asset"
SCENES = (
    ("Overview", "MobileServicesPlayground", "55555555555555555555555555555551"),
    ("Haptics", "HapticsPalette", "55555555555555555555555555555521"),
    ("Notifications", "NotificationsScheduler", "55555555555555555555555555555531"),
    ("Links", "DeepLinkRouter", "55555555555555555555555555555541"),
)
ARTIFACT_HEADER = "mobile-services-sample-catalog-v1"


class MobileSampleCatalogTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / SAMPLE.name
        self.catalog = self.root / CATALOG
        self.catalog.parent.mkdir(parents=True)
        shutil.copyfile(SAMPLE / CATALOG, self.catalog)
        self.artifact = self.root.parent / "imported-catalog.txt"
        self.catalog_rows = []
        for page, scene, guid in SCENES:
            relative = Path(scene) / f"{scene}.unity"
            target = self.root / relative
            target.parent.mkdir()
            for suffix in ("", ".meta"):
                shutil.copyfile(SAMPLE / f"{relative}{suffix}", Path(f"{target}{suffix}"))
            self.catalog_rows.append(f"{page}\tAssets/Samples/{SAMPLE.name}/{relative.as_posix()}\t{guid}")

    def run_catalog(self, use_artifact=False):
        command = [sys.executable, "-B", str(TOOLS / "mobile-sample-catalog.py"), str(self.root)]
        if use_artifact:
            command.extend(("--artifact", str(self.artifact)))
        return subprocess.run(command, capture_output=True, text=True, check=False)

    def verify_rejection(self, detail, use_artifact=False):
        result = self.run_catalog(use_artifact)
        self.assertEqual(1, result.returncode, result.stdout + result.stderr)
        self.assertIn(detail, result.stderr)
        self.assertNotIn("rows agree", result.stdout)

    def replace_in_catalog(self, previous, replacement):
        contents = self.catalog.read_text(encoding="utf-8")
        self.assertEqual(1, contents.count(previous))
        self.catalog.write_text(contents.replace(previous, replacement, 1), encoding="utf-8")

    def record_artifact(self, rows, header=ARTIFACT_HEADER):
        self.artifact.write_text("\n".join((header, *rows)) + "\n", encoding="utf-8")

    def test_source_rows_match_all_four_shipped_scenes(self):
        result = self.run_catalog()
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        heading, *rows = result.stdout.splitlines()
        self.assertIn("4 scenes", heading)
        self.assertEqual(self.catalog_rows, rows)

    def test_missing_scene_is_rejected(self):
        (self.root / "HapticsPalette/HapticsPalette.unity").unlink()
        self.verify_rejection("expected 4 scene assets, found 3")

    def test_missing_catalog_entry_is_rejected(self):
        self.replace_in_catalog(
            f"  - _page: 3\n    _scene: {{fileID: 102900000, guid: {SCENES[3][2]}, type: 3}}\n",
            "",
        )
        self.verify_rejection("expected 4 scene entries")

    def test_duplicate_catalog_reference_is_rejected(self):
        self.replace_in_catalog(SCENES[1][2], SCENES[0][2])
        self.verify_rejection("duplicate SceneAsset GUID")

    def test_reordered_entries_are_rejected(self):
        contents = self.catalog.read_text(encoding="utf-8").splitlines(keepends=True)
        marker = contents.index("  _entries:\n")
        first = marker + 1
        contents[first:first + 4] = contents[first + 2:first + 4] + contents[first:first + 2]
        self.catalog.write_text("".join(contents), encoding="utf-8")
        self.verify_rejection("expected Overview at entry 1")

    def test_catalog_reference_requires_matching_scene_metadata(self):
        self.replace_in_catalog(SCENES[1][2], "a" * 32)
        self.verify_rejection("does not match")

    def test_imported_artifact_matches_source_paths_order_and_guids(self):
        self.record_artifact(self.catalog_rows)
        result = self.run_catalog(use_artifact=True)
        self.assertEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("4 rows agree", result.stdout)

    def test_missing_or_unrecognized_imported_artifact_is_rejected(self):
        self.verify_rejection("imported-catalog.txt", use_artifact=True)
        self.record_artifact(self.catalog_rows, header="mobile-services-sample-player-scene-v1")
        self.verify_rejection(f"expected format {ARTIFACT_HEADER}", use_artifact=True)

    def test_imported_artifact_requires_all_four_rows(self):
        self.record_artifact(self.catalog_rows[:3])
        self.verify_rejection("expected 4 imported scene rows, found 3", use_artifact=True)

    def test_imported_artifact_rejects_order_path_or_guid_drift(self):
        heading, path, guid = self.catalog_rows[1].split("\t")
        changed_rows = (
            ("order", [self.catalog_rows[1], self.catalog_rows[0], *self.catalog_rows[2:]]),
            ("path", [self.catalog_rows[0], f"{heading}\t{path}.other\t{guid}", *self.catalog_rows[2:]]),
            ("guid", [self.catalog_rows[0], f"{heading}\t{path}\t{SCENES[0][2]}", *self.catalog_rows[2:]]),
        )
        for field, rows in changed_rows:
            with self.subTest(field=field):
                self.record_artifact(rows)
                self.verify_rejection("expected", use_artifact=True)


if __name__ == "__main__":
    unittest.main()
