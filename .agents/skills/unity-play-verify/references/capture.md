# Command and capture troubleshooting

For the Assistant bridge’s `Unity_RunCommand`:

- The class **must** be `internal class CommandScript : IRunCommand`. Other names fail at runtime.
- Your code is wrapped in `namespace Unity.AI.Assistant.Agent.Dynamic.Extension.Editor`, so
  unqualified type names can resolve to that namespace instead of yours. `CompilationPipeline`
  becomes `Unity.CompilationPipeline` and fails — write
  `UnityEditor.Compilation.CompilationPipeline`.
- **`System.Reflection` is blocked.** Read state off the scene (a status label, a component field)
  rather than reflecting into internals.
- It **cannot reference package assemblies**. `using GameLovers.UiService.Rendering;` fails with
  `CS0234`. Assert against what is observable in the scene instead.
- `Execute` is synchronous — it cannot wait frames. Split "act" and "capture/observe" across separate
  calls so frames elapse in between.


## Missing output

Check camera stacking and enabled state, canvas parenting, opaque overlays and fixed layout heights. Compare the same scene and camera with the feature disabled. Check for absent input actions when buttons render but do not respond.
