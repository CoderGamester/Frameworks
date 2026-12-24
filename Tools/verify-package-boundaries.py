#!/usr/bin/env python3
"""Check package manifests, assembly boundaries and metadata for newly added Unity assets."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys


RUNTIME_ROOTS = {"Runtime", "Editor", "Tests", "Samples~", "Plugins"}
PIPELINE_PACKAGE = "com.unity.render-pipelines."
PIPELINE_ASSEMBLY = "Unity.RenderPipelines."
MOBILE = "com.gamelovers.mobileservices"
SERVICES = "com.gamelovers.services"
UI_SERVICE = "com.gamelovers.uiservice"
SPREADSHEET = "com.gamelovers.spreadsheetimporter"
SPREADSHEET_ASSEMBLY = "GameLovers.SpreadsheetImporter"
GUID_PATTERN = r"[0-9a-f]{32}"
META_GUID = re.compile(rf"^guid:[ \t]*({GUID_PATTERN})[ \t]*$", re.MULTILINE)


def ReadObject(path):
    value = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(value, dict):
        raise ValueError(f"{path}: expected a JSON object")
    return value


def StringList(data, key, path):
    value = data.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise ValueError(f"{path}: {key} must be a list of non-empty strings")
    return value


def ReadGuid(text, path):
    matches = META_GUID.findall(text)
    if len(matches) != 1:
        raise ValueError(f"{path}: expected exactly one valid asset GUID")
    return matches[0]


def UnityPath(path):
    parts = path.parts
    return bool(parts) and parts[0] in RUNTIME_ROOTS and all(
        not part.startswith(".") and not part.endswith("~") for part in parts[1:]
    )


@dataclass
class Package:
    root: Path
    name: str
    version: str
    dependencies: dict
    samples: list

    @classmethod
    def Read(cls, root, findings):
        manifest = root / "package.json"
        data = ReadObject(manifest)
        name = data.get("name")
        version = data.get("version")
        dependencies = data.get("dependencies", {})
        samples = data.get("samples", [])
        if not isinstance(name, str) or not name or not isinstance(version, str) or not version:
            raise ValueError(f"{manifest}: expected non-empty name and version")
        if not isinstance(dependencies, dict) or not all(
            isinstance(dep, str) and dep and isinstance(value, str) and value
            for dep, value in dependencies.items()
        ):
            raise ValueError(f"{manifest}: expected dependency names and versions as strings")
        if not isinstance(samples, list):
            raise ValueError(f"{manifest}: samples must be an array")

        valid_samples = []
        for sample in samples:
            value = sample.get("path") if isinstance(sample, dict) else None
            if not isinstance(value, str) or not value:
                findings.append(f"{manifest}: each sample must declare a path")
                continue
            path = PurePosixPath(value)
            if path.is_absolute() or ".." in path.parts or path.as_posix() != value or not path.parts or path.parts[0] != "Samples~":
                findings.append(f"{manifest}: sample path must be relative to Samples~: {value!r}")
            elif value in valid_samples:
                findings.append(f"{manifest}: duplicate sample path {value!r}")
            elif not (root / value).is_dir() or not (root / value).resolve().is_relative_to(root):
                findings.append(f"{manifest}: sample path does not exist inside the package: {value!r}")
            else:
                valid_samples.append(value)

        for dependency in dependencies:
            if name != UI_SERVICE and (dependency.startswith(PIPELINE_PACKAGE) or dependency == UI_SERVICE):
                findings.append(f"{manifest}: render-pipeline dependency {dependency!r} belongs to UiService")
            if name == MOBILE and dependency == SERVICES:
                findings.append(f"{manifest}: MobileServices may not depend on Services")
        return cls(root, name, version, dependencies, valid_samples)


@dataclass
class Assembly:
    package: Package
    path: Path
    name: str
    references: list
    platforms: list
    exclusions: list
    conditions: list
    precompiled: list
    guid: str | None

    @property
    def Area(self):
        return self.path.relative_to(self.package.root).parts[0]

    @property
    def EditorOnly(self):
        return self.platforms == ["Editor"] and not self.exclusions

    @property
    def InEditorFolder(self):
        return "Editor" in self.path.relative_to(self.package.root).parts[:-1]

    @classmethod
    def Read(cls, package, path):
        data = ReadObject(path)
        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"{path}: asmdef must declare a non-empty name")
        meta = path.with_suffix(".asmdef.meta")
        guid = ReadGuid(meta.read_text(encoding="utf-8-sig"), meta) if meta.is_file() else None
        return cls(
            package, path, name, StringList(data, "references", path),
            StringList(data, "includePlatforms", path), StringList(data, "excludePlatforms", path),
            StringList(data, "defineConstraints", path), StringList(data, "precompiledReferences", path), guid,
        )


def IndexAssemblies(assemblies, findings):
    index = {}
    for assembly in assemblies:
        keys = [assembly.name]
        if assembly.guid is not None:
            keys.append(f"GUID:{assembly.guid}")
        for key in keys:
            if key in index:
                findings.append(f"{assembly.path}: duplicate assembly identity {key!r} also in {index[key].path}")
                continue
            index[key] = assembly
    return index


def CheckAssemblies(assemblies, index, findings):
    counts = {"local": 0, "external": 0}
    for assembly in assemblies:
        package, path = assembly.package, assembly.path
        if assembly.InEditorFolder and not assembly.EditorOnly:
            findings.append(f"{path}: an assembly in Editor must target Editor only")
        if assembly.Area == "Tests" and "UNITY_INCLUDE_TESTS" not in assembly.conditions:
            findings.append(f"{path}: test assembly must require UNITY_INCLUDE_TESTS")
        if package.name != UI_SERVICE:
            for reference in assembly.references + assembly.precompiled:
                if reference.startswith(PIPELINE_ASSEMBLY) or reference == "GameLovers.UiService" or reference.startswith("GameLovers.UiService."):
                    findings.append(f"{path}: render-pipeline assembly reference {reference!r} belongs to UiService")
        if package.name == MOBILE:
            for reference in assembly.references + assembly.precompiled:
                if reference == "GameLovers.Services" or reference.startswith("GameLovers.Services."):
                    findings.append(f"{path}: MobileServices may not reference Services assembly {reference!r}")

        for reference in assembly.references:
            if reference.startswith("GUID:") and not re.fullmatch(rf"GUID:{GUID_PATTERN}", reference):
                findings.append(f"{path}: malformed asmdef GUID reference {reference!r}")
                continue
            if reference in {"Assembly-CSharp", "Assembly-CSharp-Editor", "Assembly-CSharp-firstpass", "Assembly-CSharp-Editor-firstpass"}:
                findings.append(f"{path}: an asmdef cannot reference predefined assembly {reference!r}")
                continue
            target = index.get(reference)
            if target is None:
                counts["external"] += 1
                continue
            counts["local"] += 1
            if assembly.Area not in {"Tests", "Samples~"} and target.Area in {"Tests", "Samples~"}:
                findings.append(f"{path}: production assembly may not reference {target.Area} assembly {target.name!r}")
            if not assembly.EditorOnly and target.EditorOnly:
                findings.append(f"{path}: runtime assembly may not reference Editor-only assembly {target.name!r}")
            if package.name != target.package.name and target.package.name not in package.dependencies:
                findings.append(f"{path}: declare package dependency {target.package.name!r} for assembly {target.name!r}")
    return counts


def CheckSpreadsheet(package, assemblies, index, findings):
    if package.name != SPREADSHEET:
        return
    runtime = [assembly for assembly in assemblies if assembly.Area == "Runtime"]
    if len(runtime) != 1 or runtime[0].name != SPREADSHEET_ASSEMBLY:
        findings.append(f"{package.root}: SpreadsheetImporter must ship one attributes-only runtime asmdef named {SPREADSHEET_ASSEMBLY}")
    else:
        definition = runtime[0]
        if definition.references or definition.precompiled or definition.EditorOnly or definition.InEditorFolder:
            findings.append(f"{definition.path}: SpreadsheetImporter runtime must have no explicit or precompiled references and remain player-compatible")

    editors = [assembly for assembly in assemblies if assembly.name == f"{SPREADSHEET_ASSEMBLY}.Editor"]
    if len(editors) != 1 or editors[0].Area != "Editor" or not editors[0].EditorOnly:
        findings.append(f"{package.root}: SpreadsheetImporter editor asmdef must be under Editor and Editor-only")
        return
    editor = editors[0]
    references = {index[ref].name if ref in index else ref for ref in editor.references}
    if not {SPREADSHEET_ASSEMBLY, "GameLovers.GameData"}.issubset(references):
        findings.append(f"{editor.path}: SpreadsheetImporter editor must directly reference its runtime and GameLovers.GameData")
    if "com.gamelovers.gamedata" not in package.dependencies:
        findings.append(f"{package.root / 'package.json'}: SpreadsheetImporter editor requires a direct GameData package dependency")


def CheckSampleEditors(package, assemblies, findings):
    owners = {assembly.path.parent: assembly for assembly in assemblies}
    for sample in package.samples:
        sample_dir = package.root / sample
        for path in sorted(sample_dir.rglob("*.cs")):
            if "Editor" not in path.relative_to(sample_dir).parts[:-1]:
                continue
            for directory in path.parents:
                if directory in owners:
                    owner = owners[directory]
                    if owner.EditorOnly:
                        break
                if directory == sample_dir or directory in owners:
                    findings.append(f"{path}: sample Editor script must belong to an Editor-only asmdef in its sample")
                    break


def Git(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    if result.returncode:
        raise ValueError(f"{root}: git {args[0]} failed: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def ChangedAssets(package, base):
    root = package.root
    git_root = Path(Git(root, "rev-parse", "--show-toplevel").decode().strip()).resolve()
    if root != git_root:
        raise ValueError(f"{root}: --base requires a standalone package Git root")
    revision = Git(root, "rev-parse", "--verify", "--end-of-options", base + "^{commit}").decode().strip()
    changes = Git(root, "diff", "--name-status", "-z", "--find-renames", "--diff-filter=AR", revision, "--")
    fields = iter(changes.decode("utf-8", errors="surrogateescape").rstrip("\0").split("\0")) if changes else ()
    candidates = {}
    for field in fields:
        path = PurePosixPath(next(fields))
        if field.startswith("R"):
            destination = PurePosixPath(next(fields))
            candidates[destination] = path
        else:
            candidates[path] = None
    untracked = Git(root, "ls-files", "-z", "--others", "--exclude-standard")
    for path in untracked.decode("utf-8", errors="surrogateescape").rstrip("\0").split("\0"):
        candidates.setdefault(PurePosixPath(path), None)
    return revision, {
        path: old for path, old in candidates.items() if UnityPath(path) and not path.name.endswith(".meta")
    }


def CheckAssetMetadata(package, base, findings):
    revision, assets = ChangedAssets(package, base)
    owners = {}
    duplicates = set()
    for path in sorted(package.root.rglob("*.meta")):
        try:
            guid = ReadGuid(path.read_text(encoding="utf-8-sig"), path)
        except (OSError, ValueError):
            # Report an invalid sidecar when it belongs to a candidate below.
            continue
        if guid in owners:
            duplicates.add(guid)
        else:
            owners[guid] = path

    for relative, old in sorted(assets.items()):
        asset = package.root / relative
        meta = asset.with_name(asset.name + ".meta")
        if not meta.is_file():
            findings.append(f"{asset}: missing .meta for a new or moved Unity asset")
            continue
        try:
            guid = ReadGuid(meta.read_text(encoding="utf-8-sig"), meta)
        except (OSError, ValueError) as error:
            findings.append(str(error))
            continue
        if guid in duplicates:
            findings.append(f"{meta}: duplicate asset GUID {guid} (also found in the package metadata inventory)")
        if old is not None:
            old_meta = f"{revision}:{old.as_posix()}.meta"
            exists = subprocess.run(["git", "-C", str(package.root), "cat-file", "-e", old_meta], capture_output=True)
            if exists.returncode == 0:
                prior = ReadGuid(Git(package.root, "show", old_meta).decode("utf-8-sig"), old_meta)
                if guid != prior:
                    findings.append(f"{meta}: moved asset changed its GUID from {prior} to {guid}")
    print(f"{package.name}: checked {len(assets)} added/moved Unity assets against {revision}")


def Main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packages", nargs="+", type=Path, metavar="PACKAGE_ROOT")
    parser.add_argument("--base", help="Compare new and moved assets in one package with this Git base")
    args = parser.parse_args()
    if args.base and len(args.packages) != 1:
        parser.error("--base requires exactly one package root")

    packages, assemblies, findings = [], [], []
    for root in args.packages:
        try:
            package = Package.Read(root.resolve(), findings)
            if any(previous.name == package.name for previous in packages):
                findings.append(f"{root}: duplicate package identity {package.name}")
                continue
            packages.append(package)
            local = [
                Assembly.Read(package, path)
                for path in sorted(package.root.rglob("*.asmdef"))
                if not any(
                    part.startswith(".") or (part.endswith("~") and part != "Samples~")
                    for part in path.relative_to(package.root).parts
                )
            ]
            if not local:
                findings.append(f"{package.root}: no assembly definitions were found")
            assemblies.extend(local)
            print(f"{package.name}@{package.version}: {len(local)} asmdefs, {len(package.samples)} samples, {len(package.dependencies)} manifest dependencies ({package.root})")
        except (OSError, ValueError) as error:
            findings.append(str(error))

    index = IndexAssemblies(assemblies, findings)
    counts = CheckAssemblies(assemblies, index, findings)
    for package in packages:
        local = [assembly for assembly in assemblies if assembly.package == package]
        CheckSpreadsheet(package, local, index, findings)
        CheckSampleEditors(package, local, findings)
        if args.base:
            try:
                CheckAssetMetadata(package, args.base, findings)
            except (OSError, ValueError) as error:
                findings.append(str(error))

    for finding in findings:
        print(f"ERROR: {finding}", file=sys.stderr)
    print(f"Package boundaries: {len(packages)} package(s), {len(assemblies)} asmdefs, "
          f"{counts['local']} resolved edges, {counts['external']} references outside supplied roots, {len(findings)} issue(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(Main())
