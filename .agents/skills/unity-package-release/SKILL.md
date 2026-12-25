---
name: unity-package-release
description: Prepare or validate a GameLovers UPM changelog, release PR, package publication, host pin or artifact audit. Excludes unrelated host edits.
---

# Package releases

Use `python3 .agents/skills/unity-package-release/scripts/release.py` from the host. Commands below omit the path. Use the driver for every gate. Follow [host PR rules](../../../AGENTS.md#pull-requests). Get explicit scope for each package, action, publication and host update together. A merge alone grants no authority.

## Identify and prepare

- Use `release.py workspace` for a local handoff. It separates changed paths (including untracked files), staged pins and checkouts differing from host HEAD. Ahead and behind use cached upstreams only. A different checkout alone needs no pin update.
- Start and resume with `release.py status <package> --json`. Check the package’s canonical remote, attached branch and upstream. Use the CoderGamester public identity and authenticated account for writes. Never force-push, move or delete tags, or merge the release PR yourself.
- Compare the complete published-to-candidate diff against consumer documentation and pending notes. Include public behavior, API, removals, breaking changes, dependencies, platforms, samples and migration steps. Cover each subsystem for initial, major and consolidation releases. Omit internal mechanics. Preserve published bytes and formatting.
- For an authorized version cut use `release.py prepare <package> <version> [YYYY-MM-DD] [--body-file <path>]`. Fold unreleased work into the pending version. The changelog records the UTC preparation date. Reruns keep that date. Local checks and CI reject future dates. GitHub records publication separately. Validate with `scripts/changelog.py validate-pending` against the published changelog from origin/master. Inspect the diff. Stage only package.json and CHANGELOG.md for the release preparation commit.
- Land scoped changes through the package’s protected develop PR process. Confirm local, remote and expected candidate identities before packing. Use [sample verification](../unity-package-sample-builder/SKILL.md) for sample and native changes and [documentation checks](../package-docs-audit/SKILL.md) for changed docs, dependencies and compatibility. Exercise first-use and affected device flows before publication. Keep workspace and published-install evidence separate.

## Verify and submit

1. Run `release.py preflight <package>` and `release.py pack <package>`. Never ship dirty, untracked or unpushed inputs. Exclude `.github/` from the tarball. Verify real LFS contents, metadata, exact filename case, package identity, source revision, removals, organization and digest. Require explicit acceptance for removals. Report actual packing tier and warnings. Tier 1 is attested, tier 2 uses the Unity packer, tier 3 is degraded npm output. Pin `--tier` when fallback would be unacceptable. Use `release.py verify-tarball <tarball> <id> <version>` for diagnostics.
2. Use only `release.py open-pr <package>` for develop → master. The driver generates the title and notes. Reuse an existing PR. To compare or restore its body, use `release.py notes-status` or `release.py sync-pr-body` with synchronized heads. Re-read the result.
3. Give the maintainer one list of ready PRs. Each requires a **merge commit**. Continue other authorized work without waiting for the whole batch. A closed unmerged PR requires a decision.

## Resume after merge

For an authorized release, start `release.py complete <package> --wait-for-merge <approved-develop-sha>` while the PR is open. It waits up to an hour for that exact maintainer merge. Resume with the same command. When scope is narrower, use the specific commands below.

- Repack missing artifacts from the merge’s develop-side parent with `pack --ref`, respecting checkout permissions. Require two parents, preserved tree, correct version and matching provenance. `release.py tag` pushes and re-reads an annotated bare SemVer tag with an empty message on the merge. Stop on mismatched tags.
- `release.py publish` creates a draft, verifies the single uploaded archive’s SHA-256, publishes and verifies again. Never publish unverified bytes. Verify the exact published Git install against the declared matrix.
- Use `release.py bump-host <package>...` once for verified packages. Record only packaged source gitlinks and their architecture log entry. Serialize host writes and access to a shared packer. Isolate failures. The driver opens or reuses a host PR. A pending host pin returns 2 from complete. Follow the host review tier and rerun complete after landing. Only the remote pin counts.

## Maintenance

- When shared package checks change, use a full checkout of current Frameworks `develop` with the package submodules initialized. Use the existing CoderGamester Git and GitHub CLI login.
- Run `python3 .agents/skills/unity-package-release/scripts/rollout_package_checks.py` for a read-only preview. Add `--apply --pilot-only` to open the GameData PR alone or `--apply` to run the full rollout. The other five PRs wait for `preflight` and `Package guardrails` to pass on the same attempt for the current GameData PR head. If the wait times out, rerun `--apply` after the checks finish. Merges stay manual.
- The updater changes only the SHA. Use `release.py install-preflight` for template edits. Keep `TOOLING_PATHS` aligned with the files the action runs.
- Use a separate Frameworks PR to advance host gitlinks for CI-only maintenance. Verify that each new pin descends from the packaged source and that its net diff is nonempty and limited to regular files under `.github/workflows/`. Keep the existing package versions for these updates.
- `release.py preflight-pr` checks the package release candidate in CI. Before `release.py install-preflight`, prove one real pilot including packaging exclusions and LFS. G18 requires a successful preflight job on the same tooling ref and exact workflow attempt before multi-package installation. Each workflow PR to develop tests both package checks and preflight with one pinned Frameworks action. Use `--no-push` only for an authorized local commit.
- `release.py audit` checks published assets. Dry-run `release.py reattest <package> <tag>` and show the full diff. Repacking changes the digest. Require specific approval for each replacement before `--yes`. Never bypass missing-file checks.
- Follow the [host validation requirements](../../../AGENTS.md#guide-maintenance) after changes to release tooling.
