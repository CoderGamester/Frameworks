#!/usr/bin/env python3
"""Exercise the package boundary check against standalone package fixtures."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


CHECKER = Path(__file__).with_name("verify-package-boundaries.py")
IMPORTER = Path("Packages/com.gamelovers.spreadsheetimporter")
RUNTIME = "GameLovers.Statechart"
EDITOR = f"{RUNTIME}.Editor"
SAMPLE = f"{RUNTIME}.Samples.Example"


class PackageBoundaryTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.workspace = Path(scratch.name)
        self.package = self.workspace / "com.gamelovers.statechart"
        self.package.mkdir()
        self.manifest = self.package / "package.json"
        self.write_json(self.manifest, {
            "name": self.package.name,
            "displayName": "Statechart Fixture",
            "version": "1.0.0",
            "unity": "6000.0",
            "dependencies": {},
            "samples": [{"displayName": "Example", "path": "Samples~/Example"}],
        })
        self.runtime = self.asmdef(self.package, "Runtime", RUNTIME)
        self.editor = self.asmdef(self.package, "Editor", EDITOR, includePlatforms=["Editor"], references=[RUNTIME])
        self.sample = self.asmdef(self.package, "Samples~/Example", SAMPLE, references=[RUNTIME])
        self.asmdef(self.package, "Samples~/Example/Editor", f"{SAMPLE}.Editor",
                    includePlatforms=["Editor"], references=[RUNTIME, SAMPLE])
        self.test_assembly = self.asmdef(self.package, "Tests/Editor", f"{RUNTIME}.Tests",
                                         includePlatforms=["Editor"], references=[RUNTIME, EDITOR],
                                         defineConstraints=["UNITY_INCLUDE_TESTS"],
                                         overrideReferences=True, precompiledReferences=["nunit.framework.dll"])

    def write_json(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")

    def change_json(self, path, **changes):
        value = json.loads(path.read_text(encoding="utf-8"))
        self.write_json(path, {**value, **changes})

    def add_metadata(self, path):
        guid = hashlib.sha256(path.relative_to(self.workspace).as_posix().encode()).hexdigest()[:32]
        Path(f"{path}.meta").write_text(f"fileFormatVersion: 2\nguid: {guid}\n", encoding="utf-8")
        return guid

    def asmdef(self, package, area, name, **settings):
        path = package / area / f"{name}.asmdef"
        self.write_json(path, {"name": name, "references": [], "includePlatforms": [],
                               "excludePlatforms": [], "defineConstraints": [], **settings})
        self.add_metadata(path)
        return path

    def run_check(self, *roots, base=None, errors=()):
        args = [sys.executable, "-B", str(CHECKER.resolve())]
        if base:
            args.extend(("--base", base))
        args.extend(map(str, roots or (self.package,)))
        result = subprocess.run(args, text=True, capture_output=True, check=False)
        details = result.stdout + result.stderr
        self.assertEqual(1 if errors else 0, result.returncode, details)
        for expected in errors:
            self.assertIn(expected.casefold(), details.casefold())
        return details

    def run_git(self, *args):
        env = {**os.environ,
               "GIT_AUTHOR_NAME": "Boundary fixture", "GIT_AUTHOR_EMAIL": "boundary-fixture@example.invalid",
               "GIT_COMMITTER_NAME": "Boundary fixture", "GIT_COMMITTER_EMAIL": "boundary-fixture@example.invalid"}
        return subprocess.check_output(["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false",
                                        "-C", str(self.package), *args], env=env, text=True).strip()

    def create_fixture_baseline(self):
        self.run_git("init", "--quiet")
        self.run_git("add", "package.json", "Runtime", "Editor", "Tests", "Samples~")
        self.run_git("commit", "--quiet", "-m", "Record package fixture")
        return self.run_git("rev-parse", "HEAD")

    def test_existing_spreadsheet_importer_checkout_passes_standalone(self):
        checkout = Path(os.environ.get("FRAMEWORKS_SPREADSHEET_IMPORTER", str(IMPORTER))).resolve()
        self.assertTrue((checkout / "package.json").is_file(), checkout)
        self.run_check(checkout)

    def test_scoped_editor_sample_and_test_references_pass(self):
        self.run_check()

    def test_runtime_cannot_depend_on_editor_only_assembly_by_name(self):
        self.change_json(self.runtime, references=[EDITOR])
        self.run_check(errors=("runtime assembly may not reference Editor-only assembly", EDITOR))

    def test_runtime_cannot_depend_on_another_packages_editor_by_guid(self):
        dependency = self.workspace / "com.gamelovers.gamedata"
        self.write_json(dependency / "package.json", {
            "name": dependency.name,
            "displayName": "GameData Fixture",
            "version": "1.0.0",
            "unity": "6000.0",
            "dependencies": {},
        })
        self.change_json(self.manifest, dependencies={dependency.name: "1.0.0"})
        editor = self.asmdef(dependency, "Editor", "GameLovers.GameData.Editor", includePlatforms=["Editor"])
        guid = Path(f"{editor}.meta").read_text(encoding="utf-8").split("guid: ")[1].strip()
        self.change_json(self.runtime, references=[f"GUID:{guid}"])

        self.run_check(self.package, dependency,
                       errors=("runtime assembly may not reference Editor-only assembly", "GameLovers.GameData.Editor"))

    def test_production_editor_cannot_depend_on_importable_sample(self):
        self.change_json(self.editor, references=[RUNTIME, SAMPLE])
        self.run_check(errors=("production assembly may not reference", SAMPLE))

    def test_neutral_manifest_cannot_depend_on_urp(self):
        dependency = "com.unity.render-pipelines.universal"
        self.change_json(self.manifest, dependencies={dependency: "17.0.0"})
        self.run_check(errors=("render-pipeline", dependency))

    def test_neutral_asmdef_cannot_depend_on_pipeline_by_name(self):
        reference = "Unity.RenderPipelines.Universal.Runtime"
        self.change_json(self.runtime, references=[reference])
        self.run_check(errors=("render-pipeline", reference))

    def test_nunit_assembly_requires_test_define_constraint(self):
        self.change_json(self.test_assembly, defineConstraints=[])
        self.run_check(errors=("UNITY_INCLUDE_TESTS", self.test_assembly.name))

    def test_declared_sample_directory_must_exist(self):
        path = "Samples~/Unshipped"
        self.change_json(self.manifest, samples=[{"displayName": "Unshipped", "path": path}])
        self.run_check(errors=(path, "sample"))

    def test_existing_path_outside_package_cannot_be_declared_as_sample(self):
        (self.workspace / "Outside").mkdir()
        path = "../Outside"
        self.change_json(self.manifest, samples=[{"displayName": "Outside", "path": path}])
        self.run_check(errors=(path, "sample"))

    def test_sample_editor_script_must_use_editor_only_assembly(self):
        path = self.package / "Samples~/Example/Editor" / f"{SAMPLE}.Editor.asmdef"
        self.change_json(path, includePlatforms=[])
        source = path.with_name("SampleEditor.cs")
        source.write_text("internal class SampleEditor { }\n", encoding="utf-8")
        self.add_metadata(source)

        self.run_check(errors=("Editor-only", source.name))

    def test_new_runtime_source_requires_a_sidecar(self):
        base = self.create_fixture_baseline()
        source = self.package / "Runtime/MissingMetadata.cs"
        source.write_text("internal class MissingMetadata { }\n", encoding="utf-8")

        self.run_check(base=base, errors=("missing .meta", source.name))
        self.add_metadata(source)
        self.run_check(base=base)

    def test_duplicate_guid_rejects_new_asset_even_with_a_sidecar(self):
        base = self.create_fixture_baseline()
        source = self.package / "Runtime/Duplicate.cs"
        source.write_text("internal class Duplicate { }\n", encoding="utf-8")
        shutil.copyfile(Path(f"{self.runtime}.meta"), Path(f"{source}.meta"))

        self.run_check(base=base, errors=("duplicate asset GUID", source.name))

    def test_rename_requires_preserving_asset_guid(self):
        old = self.package / "Runtime/Old.cs"
        old.write_text("internal class Moved { }\n", encoding="utf-8")
        self.add_metadata(old)
        base = self.create_fixture_baseline()
        new = self.package / "Runtime/New.cs"
        old.rename(new)
        old_meta = Path(f"{old}.meta")
        new_meta = Path(f"{new}.meta")
        old_meta.rename(new_meta)
        self.run_git("add", "--all", "Runtime")

        self.run_check(base=base)
        self.add_metadata(new)
        self.run_git("add", "Runtime/New.cs.meta")
        self.run_check(base=base, errors=("moved asset changed its GUID", new.name))



if __name__ == "__main__":
    unittest.main()
