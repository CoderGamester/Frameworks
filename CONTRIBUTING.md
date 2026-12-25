# Contributing to GameLovers

Send package code, documentation and sample changes to the [package repository](README.md#choose-a-package). Send project settings, shared tools, CI and host documentation changes to Frameworks.

## Open the host

Follow the [clone instructions](README.md#develop-in-frameworks). For an existing clone, run `git submodule update --init --recursive` before opening the project. Use the exact Editor in [ProjectVersion.txt](ProjectSettings/ProjectVersion.txt). The package minimum can be older.

The host uses URP. Keep packages other than UI Service independent of the render pipeline. Use C# 9, explicit namespaces and editor-only assemblies for Editor tooling. Keep player builds free of UnityEditor references.

## Check your change

| Change | Check |
| --- | --- |
| README or package metadata | Run `python3 -B Tools/verify-host-docs.py` with submodules initialized. |
| Host or package structure | [Frameworks guardrails](.github/workflows/frameworks-guardrails.yml) checks assembly boundaries, changed text and relevant guides. Naming and documentation preferences produce warnings. |
| Package PR | Run `bash Tools/check-package-pr.sh <package-root> <base-sha>` against the package’s PR base. |
| Agent guide or skill | Run `python3 -B Tools/lint-agent-guides.py`. If you change the linter, also run `python3 -B Tools/lint-agent-guides.py --self-test`. |
| Unity behavior | Close the Editor and run `Tools/test-all.sh batch` for EditMode and PlayMode. Inspect the XML reports under `.test-all/runs/`. |
| Rendering, Addressables or samples | Run the interactive Editor check below and inspect the Game view. Reimport changed samples before testing. |
| Installation or dependencies | Use the [compatibility runner](Tools/verify-unity-compatibility.sh) to test source and published installs in clean projects. |

Roslyn-enabled editors can use the host [`.editorconfig`](.editorconfig) to flag unnecessary assignments during editing. For state and Unity member ownership, follow the [code standards audit](.agents/skills/code-standards-audit/SKILL.md).

### Compare Editor and batch PlayMode results

The scripts assume macOS and Unity Hub. Use one fresh run ID in the same shell and run the two halves serially.

With the project closed, run the following. Unity launches a non-batch Editor, exports PlayMode results and exits before batch testing.

```bash
export FRAMEWORKS_TEST_RUN_ID="local-$(date -u +%Y%m%dT%H%M%SZ)"
Tools/test-all.sh editor && Tools/test-all.sh batch && Tools/test-all.sh compare
```

For manual export in an open Editor, use `Tools/test-all.sh editor-manual` instead of `editor`. Run all PlayMode tests in Test Runner, export fresh XML and run `Tools/test-all.sh editor-save /path/to/report.xml`. Close your Editor before running `batch` and `compare` with the same ID and unchanged inputs. If Unity rewrites settings, inspect the diff and repeat both halves with a fresh ID once inputs stabilize.

To check one package on an installed Editor, run the following with a fresh ID. The runner records source and published evidence separately under `.test-all/compatibility/`.

```bash
Tools/verify-unity-compatibility.sh --run-id "local-$(date -u +%Y%m%dT%H%M%SZ)" \
  --package com.gamelovers.statechart --editor "$(awk '/^m_EditorVersion:/ {print $2}' ProjectSettings/ProjectVersion.txt)"
```

## Submit a pull request

Explain the motivation, changes and checks you ran. Include screenshots for visible changes. Update the package README, samples and changelog for user-facing changes. Keep contributor guidance aligned with workflow changes.

See the [code of conduct](CODE_OF_CONDUCT.md) and [host license](LICENSE). Package licenses apply to their respective contents.
