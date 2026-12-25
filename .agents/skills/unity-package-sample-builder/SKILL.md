---
name: unity-package-sample-builder
description: Build, restructure or validate imported Unity Package Manager samples, including sample scenes, UI, first-import setup, player builds, native requirements and Unity compatibility. Use package-docs-audit for documentation-only changes.
---

# Unity Package Sample Builder

1. Read the host, package, and sample-local guides. Use [sample ownership and lifecycle](references/sample-lifecycle.md) to decide what survives when the imported sample is removed. Preserve asset identities and honor the assembly boundary between package runtime, package Editor, sample runtime, and sample Editor.
2. Load the references that match the change.

   | Change | Reference |
   | --- | --- |
   | UPM dependencies, asmdef dependencies, Unity support, or UI input backend | [Compatibility and dependencies](references/compatibility-and-dependencies.md) |
   | Authored uGUI/TMP or replacement of runtime-built UI | [Prefab UI](references/prefab-ui.md) |
   | Addressables, generated registries, or first-import setup | [Consumer automation](references/consumer-automation.md) |
   | Scene identity, catalogs, build preparation, or Android/iOS requirements | [Build and native ownership](references/build-and-native-ownership.md) |
   | Known Unity or sample failure | [Troubleshooting](references/pitfalls.md) |

3. Validate the [import and deletion lifecycle](references/sample-lifecycle.md#import-and-deletion-acceptance). Compile and play the actual imported sample. Use [Unity Play verification](../unity-play-verify/SKILL.md) for real input and visible behavior. For build preparation or native generation, collect the [build evidence](references/build-and-native-ownership.md#build-authoritative-verification). For dependency or Unity support changes, verify [both installation paths](references/compatibility-and-dependencies.md#verify-in-clean-hosts) for every reference editor.
4. Update the matching sample declaration, canonical sample README, package docs, guide, and unpublished changelog as required by package policy. A multi-view bundle has one canonical README with anchored sections unless its views are independently importable. Describe the setup and behavior you observed.

Report `PASSED`, `FAILED`, or `NOT VALIDATED` for each affected environment. Licensing, missing editors, network issues, and harness failures mean `NOT VALIDATED`. Keep visual, native, fixture-import, and Editor-only acceptance open until observed.
