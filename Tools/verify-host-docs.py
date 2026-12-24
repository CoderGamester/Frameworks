#!/usr/bin/env python3
"""Check the host documentation against the checked-out project and package manifests."""

import configparser
import json
from pathlib import Path
import re
import sys
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
if (ROOT / "Tools/package_readme.py").is_file():
    from package_readme import anchors, link_target, LINK
else:
    sys.path.insert(0, str(ROOT / ".agents/skills/package-docs-audit/scripts"))
    from check_docs import anchors, link_target, LINK


def read(path):
    return path.read_text(encoding="utf-8-sig")


def check_links(root, name, text, repositories):
    errors = []
    # Include images as well as ordinary links. Badge destinations are checked in the table.
    links = LINK.findall(text.replace("![", "["))
    links.extend(re.findall(r"""<img\b[^>]*\bsrc=["']([^"']+)["']""", text))
    for raw in set(links):
        target = urlsplit(link_target(raw))
        if target.hostname == "img.shields.io" and target.scheme == "https":
            continue
        if target.netloc:
            repo, _, path = target.path.lstrip("/").partition("/tree/master/")
            repo = repo.removesuffix("/tags")
            if "/blob/master/" in repo:
                repo, path = repo.split("/blob/master/", 1)
            if target.hostname != "github.com" or not repo.startswith("CoderGamester/"):
                continue
            if repo not in repositories:
                errors.append(f"{name}: unknown package link {raw}")
                continue
            destination = repositories[repo] / unquote(path or "README.md")
        else:
            destination = root / unquote(target.path or name)
        if not destination.exists() or (destination.is_file() and not destination.stat().st_size):
            errors.append(f"{name}: missing or empty target {raw}")
        elif target.fragment and (not destination.is_file() or target.fragment not in anchors(read(destination))):
            errors.append(f"{name}: unknown heading {raw}")
    return errors


def check(root, readme, contributing):
    errors = []
    modules = configparser.ConfigParser(interpolation=None)
    modules.read(root / ".gitmodules")
    repositories = {urlsplit(m["url"]).path.lstrip("/").removesuffix(".git"): root / m["path"]
                    for m in modules.values() if m.get("path", "").startswith("Packages/")}
    if not repositories:
        raise ValueError("No package submodules found")
    packages = {repo: json.loads(read(folder / "package.json")) for repo, folder in repositories.items()}
    names = {data["name"]: read(repositories[repo] / "README.md").splitlines()[0].removeprefix("# GameLovers ")
             for repo, data in packages.items()}
    names["com.cysharp.unitask"] = "UniTask"
    rows = [line for line in readme.splitlines() if line.startswith("| [") and "#install" in line]
    if len(rows) != len(packages):
        errors.append(f"Expected {len(packages)} package rows, found {len(rows)}")
    count = 0
    for repo, data in packages.items():
        name = names[data["name"]]
        base = f"https://github.com/{repo}"
        matches = [row for row in rows if row.startswith(f"| [{name}]({base}#install")]
        if len(matches) != 1:
            errors.append(f"{repo}: expected one installation row")
            continue
        row = matches[0].strip("| ")
        details, _, git = row.partition(" · Requires ")
        deps = data.get("dependencies", {})
        expected = {names[key] for key in deps if key in names}
        if {s.strip() for s in git.split(",") if s.strip()} != expected:
            errors.append(f"{repo}: extra Git packages should be {sorted(expected)}")
        if ("URP only" in details) != ("com.unity.render-pipelines.universal" in deps):
            errors.append(f"{repo}: URP requirement differs from manifest")
        if f"](https://img.shields.io/github/v/tag/{repo}?" not in details or f"]({base}/tags)" not in details:
            errors.append(f"{repo}: incorrect tag badge or link")
        choices = set()
        for item in data.get("samples", []):
            path = item["path"]
            if not (repositories[repo] / path / "README.md").is_file():
                errors.append(f"{repo}: missing sample guide for {path}")
            choices.add(f"[{item['displayName']}]({base}/tree/master/{path})")
            count += 1
        if not any(choice in unquote(details) for choice in choices):
            errors.append(f"{repo}: featured sample differs from manifest")
    if re.findall(r"\b(\d+) examples\b", readme) != [str(count)]:
        errors.append(f"Expected {count} examples")
    floors = {data["unity"] for data in packages.values()}
    if len(floors) != 1 or re.findall(r"\*\*Unity ([\d.]+)\*\*", readme) != sorted(floors):
        errors.append(f"Check minimum Unity versions {sorted(floors)}")
    runner = read(root / "Tools/verify-unity-compatibility.sh")
    targets = re.search(r"^editors=\(([^)]+)\)", runner, re.M)[1].split()
    matrix = re.findall(r"^\|[^|\n]*\]\(Tools/verify-unity-compatibility\.sh\)[^|\n]*\|([^|\n]+)\|$", readme, re.M)
    if len(matrix) != 1 or [item.strip(" `") for item in matrix[0].split("·")] != targets:
        errors.append(f"Expected compatibility targets {targets}")
    version = read(root / "ProjectSettings/ProjectVersion.txt").splitlines()[0].split()[1]
    for name, text in [("README.md", readme), ("CONTRIBUTING.md", contributing)]:
        if "](ProjectSettings/ProjectVersion.txt)" not in text:
            errors.append(f"{name}: link the host Editor to ProjectVersion.txt")
        if name == "README.md" and matrix:
            text = text.replace(matrix[0], "", 1)
        for patch in re.findall(r"\b\d+\.\d+\.\d+[abfp]\d+\b", text):
            if patch != version:
                errors.append(f"{name}: stale Editor {patch}, host is {version}")
        errors.extend(check_links(root, name, text, repositories))
    return errors, f"{len(packages)} packages, {count} samples, host {version}, targets {targets}"


if __name__ == "__main__":
    failures, identity = check(ROOT, read(ROOT / "README.md"), read(ROOT / "CONTRIBUTING.md"))
    for failure in failures:
        print(failure)
    print(f"{'FAILED' if failures else 'PASSED'}: {identity}")
    sys.exit(bool(failures))
