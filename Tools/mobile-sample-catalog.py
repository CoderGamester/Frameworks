#!/usr/bin/env python3
"""Verify the bundled scene catalog and its identity after Unity imports it."""

import argparse
from pathlib import Path
import re
import sys


PAGES = (
    ("Overview", "MobileServicesPlayground"),
    ("Haptics", "HapticsPalette"),
    ("Notifications", "NotificationsScheduler"),
    ("Links", "DeepLinkRouter"),
)
CATALOG = "Editor/Build/MobileServicesSampleBuildCatalog.asset"
ARTIFACT_HEADER = "mobile-services-sample-catalog-v1"
GUID = r"[0-9a-f]{32}"
SCENE_REFERENCE = re.compile(rf"    _scene: \{{fileID: 102900000, guid: ({GUID}), type: 3\}}")


def source_rows(sample_root):
    catalog = sample_root / CATALOG
    lines = catalog.read_text(encoding="utf-8-sig").splitlines()
    markers = [index for index, line in enumerate(lines) if line.rstrip() == "  _entries:"]
    if len(markers) != 1:
        raise ValueError(f"{catalog}: no serialized scene entries")
    entry_lines = []
    for line in lines[markers[0] + 1:]:
        if not line.startswith(("  - ", "    ")):
            break
        entry_lines.append(line)
    if len(entry_lines) != 2 * len(PAGES):
        raise ValueError(f"{catalog}: expected {len(PAGES)} scene entries")

    scene_paths = {path.relative_to(sample_root) for path in sample_root.rglob("*.unity")}
    if len(scene_paths) != len(PAGES):
        raise ValueError(f"{sample_root}: expected {len(PAGES)} scene assets, found {len(scene_paths)}")
    rows = []
    seen = set()
    for index, (page, scene_name) in enumerate(PAGES):
        if entry_lines[2 * index] != f"  - _page: {index}":
            raise ValueError(f"{catalog}: expected {page} at entry {index + 1}; check page order and uniqueness")
        reference = SCENE_REFERENCE.fullmatch(entry_lines[2 * index + 1])
        if reference is None or reference[1] == "0" * 32:
            raise ValueError(f"{catalog}: {page} must reference a SceneAsset GUID")
        guid = reference[1]
        if guid in seen:
            raise ValueError(f"{catalog}: duplicate SceneAsset GUID {guid} at {page}")
        seen.add(guid)
        matches = [relative for relative in scene_paths if relative.stem == scene_name]
        if len(matches) != 1:
            raise ValueError(f"{sample_root}: expected one {scene_name}.unity scene, found {len(matches)}")
        relative = matches[0]
        metadata = sample_root / (relative.as_posix() + ".meta")
        meta_guid = re.search(rf"^guid: ({GUID})$", metadata.read_text(encoding="utf-8-sig"), re.MULTILINE)
        if meta_guid is None or meta_guid[1] != guid:
            raise ValueError(f"{catalog}: {page} GUID {guid} does not match {metadata}")
        rows.append((page, (Path("Assets/Samples") / sample_root.name / relative).as_posix(), guid))
    return rows


def compare_artifact(artifact, rows):
    recorded = artifact.read_text(encoding="utf-8-sig").splitlines()
    if not recorded or recorded[0] != ARTIFACT_HEADER:
        raise ValueError(f"{artifact}: expected format {ARTIFACT_HEADER}")
    if len(recorded) != len(rows) + 1:
        raise ValueError(f"{artifact}: expected {len(rows)} imported scene rows, found {len(recorded) - 1}")
    for index, (page, path, guid) in enumerate(rows, start=1):
        expected = f"{page}\t{path}\t{guid}"
        if recorded[index] != expected:
            raise ValueError(f"{artifact}: row {index} expected {expected!r}, found {recorded[index]!r}")
    print(f"Imported catalog {artifact}: {len(rows)} rows agree with the source scene paths, order and GUIDs")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample_root", type=Path)
    parser.add_argument("--artifact", type=Path)
    args = parser.parse_args()
    try:
        rows = source_rows(args.sample_root)
        print(f"Source catalog {args.sample_root / CATALOG}: {len(rows)} scenes")
        for row in rows:
            print("\t".join(row))
        if args.artifact is not None:
            compare_artifact(args.artifact, rows)
    except (OSError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
