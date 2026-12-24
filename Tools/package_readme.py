#!/usr/bin/env python3
"""Validate README links and the install manifest used by consumer projects."""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote, urlsplit


LINK = re.compile(r"(?<!!)\[[^\]]*\]\(([^)]+)\)")
HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$", re.MULTILINE)
INSTALL_SECTION = re.compile(r"^## Install\b[^\n]*\n(.*?)(?=^## |\Z)", re.M | re.S)
JSON_BLOCK = re.compile(r"^```json[^\S\n]*\n(.*?)^```[^\S\n]*$", re.M | re.S)
GIT_REVISION = re.compile(r"(?:https://|ssh://|git@)[^\s#]+#[^\s#]+")


def anchors(markdown):
    counts = {}
    result = set()
    for heading in HEADING.findall(markdown):
        plain = re.sub(r"[^\w\- ]", "", heading.strip().lower())
        base = re.sub(r"[ ]+", "-", plain)
        index = counts.get(base, 0)
        counts[base] = index + 1
        result.add(base if index == 0 else f"{base}-{index}")
    return result


def link_target(raw):
    raw = raw.strip()
    if raw.startswith("<") and ">" in raw:
        return raw[1:raw.index(">")]
    return raw.split(maxsplit=1)[0] if raw else ""


def check_links(markdown_files):
    issues = []
    heading_index = {}
    for path in markdown_files:
        if path.is_symlink():
            issues.append(f"{path}: README must be a regular file")
            continue
        text = path.read_text(encoding="utf-8-sig")
        heading_index[path.resolve()] = anchors(text)
        for raw in LINK.findall(text):
            target = unquote(link_target(raw))
            if not target or target.startswith("mailto:"):
                continue
            if target.startswith(("http://", "https://")):
                if not urlsplit(target).hostname:
                    issues.append(f"{path}: malformed web link {target!r}")
                continue
            if any(marker in target for marker in ("<", ">", "{", "}")):
                continue
            relative, _, fragment = target.partition("#")
            destination = (path.parent / relative).resolve() if relative else path.resolve()
            if relative and not destination.exists():
                issues.append(f"{path}: broken link {target!r}")
                continue
            if fragment and destination.suffix.lower() == ".md" and destination.is_file():
                if destination not in heading_index:
                    heading_index[destination] = anchors(destination.read_text(encoding="utf-8-sig"))
                if fragment.lower() not in heading_index[destination]:
                    issues.append(f"{path}: missing heading anchor {target!r}")
    return issues


def install_manifest(readme, package):
    section = INSTALL_SECTION.search(readme)
    manifests = []
    if section:
        for block in JSON_BLOCK.findall(section[1]):
            manifest = json.loads(block)
            if not isinstance(manifest, dict):
                raise ValueError(f"{package}: install example must be a JSON object")
            dependencies = manifest.get("dependencies", {})
            if not isinstance(dependencies, dict):
                raise ValueError(f"{package}: install example dependencies must be a JSON object")
            if package in dependencies:
                manifests.append(manifest)
    if len(manifests) != 1:
        raise ValueError(f"{package}: expected one package manifest in the README install section, found {len(manifests)}")
    manifest = manifests[0]
    for name, value in manifest["dependencies"].items():
        if not name or not isinstance(value, str) or not value or any(char.isspace() for char in value):
            raise ValueError(f"{package}: invalid install dependency {name!r}")
    return manifest


def check_git_revision(value, package):
    if not GIT_REVISION.fullmatch(value):
        raise ValueError(f"{package}: expected a Git URL with an explicit revision in the install example")


def git_repository(value):
    if value.startswith("git@"):
        value = "ssh://" + value.replace(":", "/", 1)
    url = urlsplit(value)
    return url.hostname, url.path.rstrip("/").removesuffix(".git").casefold()


def changed_files(package, base):
    diff = subprocess.check_output([
        "git", "-C", str(package), "diff", "--name-status", "--no-renames", "--ignore-submodules=none",
        "-z", base, "HEAD", "--",
    ])
    fields = diff.split(b"\0")[:-1]
    return [(status.decode(), Path(name.decode())) for status, name in zip(fields[::2], fields[1::2])]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    parser.add_argument("base")
    args = parser.parse_args()
    changes = changed_files(args.package, args.base)
    readmes = [path for status, path in changes if path.name == "README.md" and status != "D"]
    readme_only = bool(changes) and all(status == "M" and path.name == "README.md" for status, path in changes)

    try:
        if ("D", Path("README.md")) in changes:
            raise ValueError("Package README.md was removed")
        issues = check_links(args.package / path for path in readmes)
        if Path("README.md") in readmes:
            package_id = json.loads((args.package / "package.json").read_text(encoding="utf-8-sig"))["name"]
            text = (args.package / "README.md").read_text(encoding="utf-8-sig")
            manifest = install_manifest(text, package_id)
            git_url = manifest["dependencies"][package_id]
            check_git_revision(git_url, package_id)
            origin = subprocess.run(["git", "-C", str(args.package), "config", "--get", "remote.origin.url"],
                                    capture_output=True, text=True).stdout.strip()
            origin_id = git_repository(origin)
            if origin_id[0] and git_repository(git_url) != origin_id:
                raise ValueError(f"{package_id}: install example URL points outside the package repository")
            print(f"Checked install example for {package_id} ({len(manifest['dependencies'])} dependencies)", file=sys.stderr)
        if issues:
            raise ValueError("\n".join(issues))
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"README guardrails failed: {error}\n")

    if readmes:
        print(f"README links checked: {', '.join(path.as_posix() for path in readmes)}", file=sys.stderr)
    print("readme-only" if readme_only else "package")


if __name__ == "__main__":
    main()
