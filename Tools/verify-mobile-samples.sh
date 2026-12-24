#!/usr/bin/env bash
# Serial smoke/asset verification for the bundled Mobile Services sample scenes.
# Unity owns a project-wide lock, so this script deliberately runs one editor at a time.
set -euo pipefail

cd "$(dirname "$0")/.."
PACKAGE="Packages/com.gamelovers.mobileservices"
OUT=".test-all/mobile-samples"
MODE="${1:-quick}"
case "$MODE" in
  quick|compile) [ "$#" -le 1 ] || { echo "ERROR: $MODE accepts no arguments" >&2; exit 2; } ;;
  prepare-behavior) [ "$#" -eq 2 ] || { echo "ERROR: prepare-behavior requires a Unity version" >&2; exit 2; } ;;
  *) echo "Usage: Tools/verify-mobile-samples.sh [quick|compile|prepare-behavior <Unity version>]" >&2; exit 2 ;;
esac

SAMPLE_COUNT=$(jq '.samples | length' "$PACKAGE/package.json")
SAMPLE_DISPLAY_NAME=$(jq -r '.samples | if length == 1 then .[0].displayName else empty end' "$PACKAGE/package.json")
SAMPLE_RELATIVE_PATH=$(jq -r '.samples | if length == 1 then .[0].path else empty end' "$PACKAGE/package.json")
if [[ "$SAMPLE_COUNT" != "1" || -z "$SAMPLE_DISPLAY_NAME" || -z "$SAMPLE_RELATIVE_PATH" || "$SAMPLE_RELATIVE_PATH" == "null" ]]; then
  echo "ERROR: package.json must expose exactly one sample entry" >&2
  exit 1
fi
SAMPLE_ROOT="$PACKAGE/$SAMPLE_RELATIVE_PATH"
PROJECT_UNITY_VERSION=$(sed -n 's/^m_EditorVersion: //p' ProjectSettings/ProjectVersion.txt)
read -r -a EDITORS <<< "${MOBILE_SAMPLES_EDITORS:-$PROJECT_UNITY_VERSION}"
blocked=0
verified=0

static_check() {
  local failures=0 scene_path sample_dir scene_name sample_uss sample_ui theme
  [[ -f "$SAMPLE_ROOT/GameLovers.MobileServices.Samples.asmdef" ]] || {
    echo "ERROR: missing bundled runtime asmdef" >&2
    failures=1
  }
  [[ -f "$SAMPLE_ROOT/Editor/GameLovers.MobileServices.Samples.Editor.asmdef" ]] || {
    echo "ERROR: missing bundled editor asmdef" >&2
    failures=1
  }
  [[ -f "$SAMPLE_ROOT/Editor/Build/MobileServicesSampleBuildCatalog.cs" ]] || {
    echo "ERROR: missing bundled sample catalog" >&2
    failures=1
  }
  [[ -f "$SAMPLE_ROOT/Editor/Build/MobileServicesSampleBuildCatalogAsset.cs" &&
     -f "$SAMPLE_ROOT/Editor/Build/MobileServicesSampleBuildCatalog.asset" ]] || {
    echo "ERROR: missing serialized SceneAsset catalog asset/type" >&2
    failures=1
  }
  [[ -f "$SAMPLE_ROOT/Editor/Build/MobileServicesSampleBuildCatalogVerification.cs" ]] || {
    echo "ERROR: missing catalog identity verification entry point" >&2
    failures=1
  }
  [[ -f "$SAMPLE_ROOT/Editor/Build/MobileServicesSampleBuildCommands.cs" ]] || {
    echo "ERROR: missing Build All / Restore All commands" >&2
    failures=1
  }
  [[ -f "$SAMPLE_ROOT/Shared/MobileServicesSampleNavigation.cs" ]] || {
    echo "ERROR: missing shared sample navigation" >&2
    failures=1
  }

  python3 Tools/mobile-sample-catalog.py "$SAMPLE_ROOT" || failures=1
  if [[ -z $(find "$SAMPLE_ROOT" -maxdepth 2 -name '* Panel Settings.asset' -print -quit) ]]; then
    echo "ERROR: missing shared PanelSettings asset" >&2
    failures=1
  fi
  theme=$(find "$SAMPLE_ROOT" -maxdepth 3 -name 'UnityDefaultRuntimeTheme.tss' -print -quit)
  [[ -n "$theme" && -f "$theme.meta" ]] || {
    echo "ERROR: missing runtime theme for the sample bundle" >&2
    failures=1
  }
  while IFS= read -r scene_path; do
    sample_dir=$(dirname "$scene_path")
    scene_name=$(basename "$scene_path" .unity)
    sample_uss="$sample_dir/$scene_name.uss"
    sample_ui="$sample_dir/${scene_name}UI.cs"
    for selector in '.sample-button:hover' '.sample-button:active' '.sample-button:focus' '.sample-button:disabled' \
      '.sample-primary-action:hover' '.sample-primary-action:active' '.sample-primary-action:focus' '.sample-primary-action:disabled'; do
      rg -F -q "$selector" "$sample_uss" || {
        echo "ERROR: $scene_name is missing button feedback selector $selector" >&2
        failures=1
      }
    done
    rg -F -q 'RegisterCallback<ClickEvent>' "$sample_ui" || { echo "ERROR: $scene_name does not bind committed click haptics" >&2; failures=1; }
    rg -F -q 'HapticPreset.Selection' "$sample_ui" || { echo "ERROR: $scene_name click feedback does not use the Selection preset" >&2; failures=1; }
    rg -F -q 'SampleStatusFormatter.Format' "$sample_ui" || { echo "ERROR: $scene_name does not use the shared Field: Value status formatter" >&2; failures=1; }
  done < <(find "$SAMPLE_ROOT" -type f -name '*.unity' -print | sort)

  if rg -n '<ui:Toggle[^>]+name="enabled"' "$SAMPLE_ROOT/HapticsPalette" --glob '*.uxml'; then
    echo "ERROR: HapticsPalette must keep click haptics enabled without a toggle" >&2
    failures=1
  fi
  if rg -n ' • ' "$SAMPLE_ROOT" --glob '*UI.cs'; then
    echo "ERROR: sample status text must not use dot separators" >&2
    failures=1
  fi
  if rg -n 'UnityEngine\.(UI(\.|;)|EventSystems(\.|;))|InputSystemUIInputModule|StandaloneInputModule' \
    "$SAMPLE_ROOT" --glob '*.cs' --glob '!*/Editor/*'; then
    echo "ERROR: sample runtime references uGUI" >&2
    failures=1
  fi
  if rg -F -q '"com.unity.ugui"' "$PACKAGE/package.json"; then
    echo "ERROR: Mobile Services package must not depend on com.unity.ugui" >&2
    failures=1
  fi
  if rg -n "EditorPrefs" "$SAMPLE_ROOT" --glob '*.cs'; then
    echo "ERROR: sample build controls must not use EditorPrefs" >&2
    failures=1
  fi
  if rg -n '"[0-9a-fA-F]{32}"' "$SAMPLE_ROOT/Editor" --glob '*.cs'; then
    echo "ERROR: sample editor C# contains a hand-authored 32-character GUID literal" >&2
    failures=1
  fi
  if rg -n '"[^"]*\.unity"' "$SAMPLE_ROOT/Editor" --glob '*.cs'; then
    echo "ERROR: sample editor C# contains a hand-authored .unity path literal" >&2
    failures=1
  fi
  if rg -n "Type\\.GetType|System\\.Reflection|BindingFlags" "$SAMPLE_ROOT/Editor/Build" --glob '*.cs'; then
    echo "ERROR: sample build tooling must not use reflection" >&2
    failures=1
  fi
  if [[ -d "$PACKAGE/Editor/Build" ]]; then
    echo "ERROR: package-wide Editor/Build folder must not own sample tooling" >&2
    failures=1
  fi
  rg -F -q 'config.AndroidManifest.Vibrate = true' "$SAMPLE_ROOT/Editor/Build/MobileServicesSampleBuildCatalog.cs" || {
    echo "ERROR: bundled sample catalog does not enable Android vibration" >&2
    failures=1
  }
  rg -F -q 'Tools/Mobile Samples Examples/Build All' "$SAMPLE_ROOT/Editor/Build/MobileServicesSampleBuildCommands.cs" || {
    echo "ERROR: bundled sample tooling is missing Build All" >&2
    failures=1
  }
  rg -F -q 'Tools/Mobile Samples Examples/Restore All' "$SAMPLE_ROOT/Editor/Build/MobileServicesSampleBuildCommands.cs" || {
    echo "ERROR: bundled sample tooling is missing Restore All" >&2
    failures=1
  }
  rg -F -q 'SessionState' "$SAMPLE_ROOT/Editor/Build/MobileServicesSampleBuildCommands.cs" || {
    echo "ERROR: sample restoration state is not session-scoped" >&2
    failures=1
  }
  if rg -n 'Open Build Setup|Build Sample\.\.\.' "$SAMPLE_ROOT" --glob '*.cs' --glob '*.uxml' --glob '*.uss'; then
    echo "ERROR: obsolete sample build window remains in the bundled sample tooling" >&2
    failures=1
  fi
  if [[ ! -f "$PACKAGE/Editor/Simulation/MobileNotificationSimulation.cs" ]]; then
    echo "ERROR: missing editor notification simulation broker" >&2
    failures=1
  fi
  rg -F -q 'MobileNotificationSimulation.Tick()' "$PACKAGE/Editor/Explorer/DeviceSimulatorPanel/MobileServicesDeviceSimulatorPlugin.cs" || {
    echo "ERROR: Device Simulator plugin does not tick the notification simulation bridge" >&2
    failures=1
  }
  rg -F -q 'Deliver next pending' "$PACKAGE/Editor/Explorer/DeviceSimulatorPanel/MobileServicesDeviceSimulatorPlugin.cs" || {
    echo "ERROR: Device Simulator plugin is missing explicit pending-notification delivery" >&2
    failures=1
  }
  rg -F -q 'MobileNotificationSimulation.Register' "$SAMPLE_ROOT/Editor/Simulation" --glob '*.cs' || {
    echo "ERROR: NotificationsScheduler sample does not register its simulation adapter" >&2
    failures=1
  }
  rg -F -q '"GameLovers.MobileServices.Samples"' "$SAMPLE_ROOT/Editor/GameLovers.MobileServices.Samples.Editor.asmdef" || {
    echo "ERROR: bundled editor asmdef must directly reference the bundled runtime assembly" >&2
    failures=1
  }
  rg -F -q 'editor-only' "$PACKAGE/docs/notifications.md" || {
    echo "ERROR: notification documentation does not describe the editor-only simulation bridge" >&2
    failures=1
  }
  if (( failures == 0 )); then
    echo "static sample identity: display=$SAMPLE_DISPLAY_NAME path=$SAMPLE_RELATIVE_PATH root=$SAMPLE_ROOT ugui-references=absent"
  fi

  return "$failures"
}

static_check

if [[ "$MODE" == "quick" ]]; then
  echo "static sample checks passed (quick mode; no Unity process started)"
  exit 0
fi

prepare_host() {
  local host=$1 version=$2
  mkdir -p "$host/Assets/Samples" "$host/Packages" "$host/ProjectSettings"
  python3 - "$host" "$PACKAGE" <<'PYTHON'
import json
from pathlib import Path
import sys

host, package = map(Path, sys.argv[1:])
dependencies = {
    "com.gamelovers.mobileservices": f"file:{package.resolve()}",
    "com.unity.modules.uielements": "1.0.0",
}
manifest = json.dumps({"dependencies": dependencies}, indent=2)
(host / "Packages/manifest.json").write_text(manifest + "\n", encoding="utf-8")
PYTHON
  printf 'm_EditorVersion: %s\n' "$version" > "$host/ProjectSettings/ProjectVersion.txt"
  cp -R "$SAMPLE_ROOT" "$host/Assets/Samples/$(basename "$SAMPLE_RELATIVE_PATH")"
}

mkdir -p "$OUT"
if [[ "$MODE" == "prepare-behavior" ]]; then
  version="$2"
  unity="/Applications/Unity/Hub/Editor/$version/Unity.app/Contents/MacOS/Unity"
  [[ -x "$unity" ]] || { echo "ERROR: no editor at $unity" >&2; exit 1; }
  run=$(mktemp -d "$OUT/behavior-$version.XXXXXX")
  host="$run/host"
  behavior_output="$run/output"
  prepare_host "$host" "$version"
  mkdir -p "$host/Assets/Editor" "$behavior_output"
  cp ProjectSettings/ProjectSettings.asset "$host/ProjectSettings/"
  cp Tools/Unity/MobileSamplesInputForUiVerifier.cs "$host/Assets/Editor/"
  echo "behavior-host=$PWD/$host"
  echo "behavior-output=$PWD/$behavior_output"
  exit 0
fi

temporary_host=""
remove_temporary_host() {
  if [ -n "$temporary_host" ]; then
    rm -rf "$temporary_host"
    temporary_host=""
  fi
}
trap remove_temporary_host EXIT
for version in "${EDITORS[@]}"; do
  unity="/Applications/Unity/Hub/Editor/$version/Unity.app/Contents/MacOS/Unity"
  if [[ ! -x "$unity" ]]; then
    echo "SKIP $version: editor not installed" >&2
    blocked=$((blocked + 1))
    continue
  fi
  run=$(mktemp -d "$OUT/compile-$version.XXXXXX")
  artifact="$run/unity.log"
  lock_artifact="$run/packages-lock.json"
  catalog_artifact="$run/catalog.txt"
  temporary_host=$(mktemp -d "${TMPDIR:-/tmp}/mobile-services-$version.XXXXXX")
  host="$temporary_host"
  prepare_host "$host" "$version"
  imported_sample="$host/Assets/Samples/$(basename "$SAMPLE_RELATIVE_PATH")"
  python3 Tools/mobile-sample-catalog.py "$imported_sample" > "$run/source-catalog.txt"
  started=$(date +%s)
  echo "==> importing and compiling samples with Unity $version"
  run_rc=0
  MOBILE_SAMPLES_CATALOG_ARTIFACT="$PWD/$catalog_artifact" \
    "$unity" -batchmode -nographics -quit -projectPath "$host" \
    -logFile "$PWD/$artifact" \
    -executeMethod GameLovers.MobileServices.Samples.Editor.Build.MobileServicesSampleBuildCatalogVerification.WriteArtifact || run_rc=$?
  lock_rc=0
  if [[ ! -s "$host/Packages/packages-lock.json" ]]; then
    echo "BLOCKED $version: Unity did not create a resolved package lock" >&2
    lock_rc=1
  else
    cp "$host/Packages/packages-lock.json" "$lock_artifact"
    if rg -F -q '"com.unity.ugui"' "$lock_artifact"; then
      echo "BLOCKED $version: clean host resolved com.unity.ugui" >&2
      lock_rc=1
    fi
  fi
  catalog_rc=0
  if [[ -s "$catalog_artifact" ]]; then
    python3 Tools/mobile-sample-catalog.py "$imported_sample" --artifact "$catalog_artifact" || catalog_rc=$?
    if ! python3 Tools/mobile-sample-catalog.py "$imported_sample" > "$run/source-catalog-after.txt" ||
       ! cmp -s "$run/source-catalog.txt" "$run/source-catalog-after.txt"; then
      echo "BLOCKED $version: staged catalog changed during import" >&2
      catalog_rc=1
    fi
  fi
  remove_temporary_host
  if [[ ! -s "$artifact" ]]; then
    echo "BLOCKED $version: Unity did not create an import/compile log (exit=$run_rc); inspect $artifact" >&2
    blocked=$((blocked + 1))
    continue
  fi
  modified=$(stat -f %m "$artifact")
  if (( modified < started )); then
    echo "BLOCKED $version: import/compile log predates this run: $artifact" >&2
    blocked=$((blocked + 1))
    continue
  fi
  if rg -n 'error CS[0-9]+|Scripts have compiler errors|Script Compilation Error|Assembly.*compile error' "$artifact"; then
    echo "BLOCKED $version: the imported sample bundle did not compile; inspect $artifact" >&2
    blocked=$((blocked + 1))
    continue
  fi
  if (( run_rc != 0 )); then
    echo "BLOCKED $version: Unity exited $run_rc without a recognised compiler error; inspect $artifact" >&2
    blocked=$((blocked + 1))
    continue
  fi
  if (( lock_rc != 0 )); then
    blocked=$((blocked + 1))
    continue
  fi
  if [[ ! -s "$catalog_artifact" ]]; then
    echo "BLOCKED $version: Unity did not create the non-empty catalog identity artifact" >&2
    blocked=$((blocked + 1))
    continue
  fi
  catalog_modified=$(stat -f %m "$catalog_artifact")
  if (( catalog_modified < started )); then
    echo "BLOCKED $version: catalog identity artifact predates this run: $catalog_artifact" >&2
    blocked=$((blocked + 1))
    continue
  fi
  if (( catalog_rc != 0 )); then
    echo "BLOCKED $version: imported catalog disagrees with source: $catalog_artifact" >&2
    blocked=$((blocked + 1))
    continue
  fi
  lock_modified=$(stat -f %m "$lock_artifact")
  if (( lock_modified < started )); then
    echo "BLOCKED $version: resolved package lock predates this run: $lock_artifact" >&2
    blocked=$((blocked + 1))
    continue
  fi
  echo "$version: imported-sample=compiled catalog=verified ugui=absent log=$artifact lock=$lock_artifact catalog-artifact=$catalog_artifact"
  verified=$((verified + 1))
done

if (( blocked > 0 )); then
  echo "verification summary: passed-editors=$verified blocked-editors=$blocked" >&2
  exit 1
fi

if (( verified == 0 )); then
  echo "verification summary: no supported Unity editor was available" >&2
  exit 1
fi

echo "verification summary: imported-sample-compiles=$verified"
