---
name: unity-play-verify
description: Verify visible or interactive Unity behavior in a running Game view or on a device. Use the test suites for pure logic.
---

# Play Mode verification

1. Identify the exact project, Editor executable and project lock. Never interrupt another session. Use an isolated host when needed. Wait for import and compilation after edits, confirm idle and inspect compile diagnostics. Refresh imported samples and load the intended scene before entering Play Mode.
2. Record the baseline, resolution, device, pipeline and affected states. Drive the real interaction in the foreground through supported Unity tooling or an authorized UI fallback. Record the input path. Follow the [interaction matrix](references/ui-interaction.md) and [InputForUI checks](references/inputforui.md) where applicable. Verify uGUI actions or UI Toolkit provider, pointer delivery and capture lifecycle. Direct invocation proves only a handler.
3. Capture the displayed result after frames settle. For renderer features use `ScreenCapture.CaptureScreenshot`, wait for the end of frame, then read the fresh image. A camera RenderTexture can omit passes. If overlays are missing, capture the actual Game view or device. A visual tree alone cannot prove pixels.
4. Compare matched frames for expected landmarks, contrast, legibility, clipping, safe areas and state transitions. Exercise each affected control, open/close and repeat cycles, plus a negative case. Check console errors, warnings and exceptions separately. Fix in-scope failures and repeat. Distinguish real input, visual observations and unverified behavior.
5. Restore the original state. Keep interactive results separate from batch tests. Batch capture needs graphics enabled and rendered frames. Ask only for unresolved subjective choices.

For command or capture issues see [troubleshooting](references/capture.md).
