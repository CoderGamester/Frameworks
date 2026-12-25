---
name: unity-package-merge
description: Consolidate one UPM package into another under Packages/. Use only for package absorption, never ordinary Git PR merges or releases.
---

# Consolidating packages

## Decide once

Read both packages’ metadata, guides, dependencies, assembly definitions and public APIs. Check remotes, host gitlinks, manifest and lock. Reuse the approved survivor, dependency, namespace and history choices. Resolve only material gaps before moving files.

Prefer one target assembly unless it forces heavy optional dependencies on consumers. Isolate optional integrations behind version defines or keep packages separate. Explain migration cost, lost blame and optional dependencies. Preserve history only when requested. Avoid resetting shared branches, importing tags or deleting local Git data. Require explicit permission for destructive changes and verify backups of unique work.

## Migrate and prove

1. Group files by domain. Keep one public type per file where appropriate. Preserve GUIDs, move metadata with assets and check serialized references. Update emitted code, namespaces, imports, generic constraints, assembly names, runtime, Editor and test GUID references, friends, version defines, editor boundaries and package dependencies. Preserve compatible public names where practical.
2. Update the README, affected contributor constraints and pending changelog. Document every breaking change and before/after imports in `MIGRATION.md`. Leave version changes to release preparation.
3. Move tests and fixtures with the behavior. Follow each test guide. Verify pure logic independently and exercise actual Unity dependencies in the intended environment. Ensure the source package cannot mask missing references.
4. Generate missing metadata with the intended Unity Editor before committing. Check unique GUIDs, clean import, compilation, affected suites, samples and consumer migrations. Verify the target works without the source. Never hand off routine imports or push an incomplete tree.

## Deliver

Follow the [host PR rules](../../../AGENTS.md#pull-requests). Verify identities and use separate scoped PRs for the target and host when authorized. Preserve both repositories’ unrelated edits. After the target lands, point the host at the verified landed commit, update the manifest, lock and submodule registration, then repeat validation. Remove the old registration only when authorized and recoverable.

Report migration risks and remaining maintainer actions. Do not tag, promote to master, delete source history or archive a repository as part of consolidation.
