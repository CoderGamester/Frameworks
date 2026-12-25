---
name: package-docs-audit
description: Check GameLovers package documentation against the actual consumer experience. Scope small edits to changed claims. Use unity-package-release for release notes.
---

# Package documentation

Respect the request. Report findings for reviews. For authorized edits, fix supported defects and verify the result. Inspect the package guide, affected consumers and implementation before trusting prose.

## Choose evidence by claim

- **Wording and links.** Read changed passages and their targets. For README-only PRs run `Tools/check-package-pr.sh <package-root> <base>` against the committed candidate. Avoid unrelated rewrites and installs.
- **Code and lifecycle.** Trace signatures, ownership, initialization, disposal, limitations and failure behavior. Compile affected executable snippets in their stated assembly context. Check renamed and removed symbols across docs, samples and migration notes, preserving historical changelogs.
- **Installation and compatibility.** Confirm the canonical remote, release branch, tags and dependency pins. Build the exact README manifest in a clean consumer. Compare the resolved lock to the host for masked direct or Git dependencies. Distinguish declared minimum, effective dependency floor, reference streams, development editor and tested patches. Verify source and published installs separately. Never infer support from the host.
- **Samples.** Match `package.json` entries to imported roots, each with a canonical README. Use anchors for multiple views. Check paths, stable metadata, setup, platform requirements, scripting defines and observable first success. Follow `unity-package-sample-builder` when behavior changes.
- **Full audit or release.** Cover all applicable checks above across the package README, metadata, docs, sample entries, changelog, contributor guides and host manifest/lock. Reuse matching fresh evidence. Record any untested installations, platforms or behavior.

## Keep the right owner

Keep the README focused on purpose, fit, compatibility, dependencies, installation, first success, lifecycle, samples and troubleshooting. Link support, release tags and deeper API topics. Avoid hardcoded current versions, duplicating dependency advice or marketing claims in package metadata. Use the existing release branch for the package's own install example and preserve dependency pins.

Follow the [host guide](../../../AGENTS.md#documentation-style) for documentation boundaries, deep references and wrappers. Keep contributor constraints in the nearest guide. Link the tests guide where applicable. Never duplicate service or file inventories there.

## Verify

Run `python3 .agents/skills/package-docs-audit/scripts/check_docs.py --self-test` before relying on its results. For a full audit run the same script with `--base <published-base> Packages/<package>` for metadata, samples, links, anchors and added asset metadata. Run the host guide linter after guide edits.

Distinguish critical errors, stale claims and omissions. Report static checks separately from observed clean installs, Unity and device results with their source and Editor identities.
