#!/usr/bin/env bash
# Record clean-consumer compatibility attempts for current source and published installation manifests.
# This runner cannot close visual, native-platform, fixture-output, or Editor-only gates by itself.

set -euo pipefail

repo_root=$(cd "$(dirname "$0")/.." && pwd)
run_id=""
requested_package=""
requested_editor=""
requested_mode="both"

while [ "$#" -gt 0 ]; do
  case "$1" in
    --run-id) run_id=${2:?missing run id}; shift 2 ;;
    --package) requested_package=${2:?missing package name}; shift 2 ;;
    --editor) requested_editor=${2:?missing editor version}; shift 2 ;;
    --mode) requested_mode=${2:?missing mode}; shift 2 ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

case "$run_id" in
  ""|.|..|*[!A-Za-z0-9._-]*) echo "--run-id must be a name containing letters, digits, dots, underscores or hyphens" >&2; exit 2 ;;
esac
case "$requested_mode" in source|published|both) ;; *) echo "--mode must be source, published, or both" >&2; exit 2 ;; esac

editors=(6000.0.87f1 6000.3.31f1 6000.7.1f1)
packages=(
  com.gamelovers.gamedata
  com.gamelovers.spreadsheetimporter
  com.gamelovers.mobileservices
  com.gamelovers.services
  com.gamelovers.statechart
  com.gamelovers.uiservice
)
modes=(source published)

[ -z "$requested_editor" ] || editors=("$requested_editor")
[ -z "$requested_package" ] || packages=("$requested_package")
[ "$requested_mode" = both ] || modes=("$requested_mode")

for package in "${packages[@]}"; do
  [ -f "$repo_root/Packages/$package/package.json" ] || { echo "Unknown package: $package" >&2; exit 2; }
done
for editor in "${editors[@]}"; do
  [ -x "/Applications/Unity/Hub/Editor/$editor/Unity.app/Contents/MacOS/Unity" ] || {
    echo "Editor not installed: $editor" >&2
    exit 2
  }
done

evidence_root="$repo_root/.test-all/compatibility/$run_id"
mkdir -p "$(dirname "$evidence_root")"
mkdir "$evidence_root" || exit 2

manifest_for() {
  local package=$1 output=$2 mode=$3
  python3 - "$package" "$output" "$mode" "$repo_root" <<'PY'
import json, pathlib, re, subprocess, sys
package, output, mode, root = sys.argv[1:]
package_root = pathlib.Path(root) / "Packages" / package
if mode == "source":
    readme = (package_root / "README.md").read_text(encoding="utf-8-sig")
else:
    gitlink = subprocess.check_output(["git", "-C", root, "rev-parse", f"HEAD:Packages/{package}"], text=True).strip()
    readme = subprocess.check_output(["git", "-C", str(package_root), "show", f"{gitlink}:README.md"]).decode("utf-8-sig")
    print(f"Install README from {package}@{gitlink}")
section = re.search(r"^## Install\b[^\n]*\n(.*?)(?=^## |\Z)", readme, re.M | re.S)
manifests = []
if section:
    for block in re.findall(r"^```json\s*\n(.*?)^```\s*$", section[1], re.M | re.S):
        manifest = json.loads(block)
        if package in manifest.get("dependencies", {}):
            manifests.append(manifest)
if len(manifests) != 1:
    sys.exit(f"{package}: expected one package manifest in the README install section, found {len(manifests)}")
manifest = manifests[0]
if mode == "source":
    manifest["dependencies"][package] = f"file:{package_root.as_posix()}"
elif not re.fullmatch(r"(?:https://|ssh://|git@)[^\s#]+#[^\s#]+", manifest["dependencies"][package]):
    sys.exit(f"{package}: expected a Git URL with an explicit revision in the published manifest")
with open(output, "w", encoding="utf-8") as handle:
    json.dump(manifest, handle, indent=2)
    handle.write("\n")
PY
}

package_code_id() {
  local package=$1
  (
    cd "$repo_root/Packages/$package"
    find . -path './.git' -prune -o -type f -print0 | sort -z | xargs -0 shasum | shasum | cut -c1-12
  )
}

resolve_installation() {
  local host=$1 package=$2 mode=$3 receipt=$4
  python3 - "$host" "$package" "$mode" "$receipt" <<'PY'
import json, pathlib, re, sys

host, package, mode, receipt = sys.argv[1:]
host = pathlib.Path(host)
manifest = json.loads((host / "Packages/manifest.json").read_text(encoding="utf-8-sig"))
lock = json.loads((host / "Packages/packages-lock.json").read_text(encoding="utf-8-sig"))
requested = manifest["dependencies"][package]
installed = lock["dependencies"][package]
source = "local" if mode == "source" else "git"
if installed.get("version") != requested or installed.get("source") != source or installed.get("depth") != 0:
    sys.exit(f"{package}: lock entry does not match the direct {source} dependency {requested}")
revision = None
if mode == "source":
    base = pathlib.Path(requested.removeprefix("file:"))
else:
    revision = installed.get("hash", "")
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        sys.exit(f"{package}: missing resolved Git SHA in Unity lock")
    base = host / "Library" / "PackageCache" / f"{package}@{revision[:12]}"
installed_manifest = json.loads((base / "package.json").read_text(encoding="utf-8-sig"))
if installed_manifest.get("name") != package or not installed_manifest.get("version"):
    sys.exit(f"{package}: invalid installed package manifest at {base}")
record = dict(name=package, version=installed_manifest["version"], source=source,
              requested=requested, revision=revision, package_root=str(base))
with open(receipt, "x", encoding="utf-8") as handle:
    json.dump(record, handle, indent=2)
    handle.write("\n")
print(base)
PY
}

copy_declared_samples() {
  local base=$1 host=$2 package=$3
  python3 - "$base" "$host" "$package" <<'PY'
import json, pathlib, shutil, sys

package_root, consumer, package = sys.argv[1:]
base = pathlib.Path(package_root).resolve()
destination = pathlib.Path(consumer) / "Assets/CompatibilitySamples" / package
manifest = json.loads((base / "package.json").read_text(encoding="utf-8-sig"))
samples = manifest.get("samples", [])
if not isinstance(samples, list):
    sys.exit(f"{package}: expected samples to be a list")
try:
    for sample in samples:
        relative = pathlib.Path(sample["path"])
        source = (base / relative).resolve()
        if relative.is_absolute() or not relative.parts or not source.is_relative_to(base) or not source.is_dir():
            sys.exit(f"{package}: invalid or missing declared sample path: {relative}")
        target = destination / relative.name
        if target.exists():
            sys.exit(f"{package}: samples share a destination: {relative.name}")
        shutil.copytree(source, target)
        print(f"sample import: {relative} -> {target}")
except OSError as error:
    print(f"{package}: sample copy did not complete: {error}", file=sys.stderr)
    sys.exit(125)
print(f"sample import count={len(samples)}")
PY
}

run_unity() {
  local unity=$1 host=$2 log=$3 graphics=$4
  shift 4
  if [ "$graphics" = headless ]; then
    set -- -nographics "$@"
  fi
  local status=0
  "$unity" -batchmode -projectPath "$host" "$@" -logFile "$log" &
  last_unity_pid=$!
  wait "$last_unity_pid" || status=$?
  [ -s "$log" ] || return 125
  return "$status"
}

run_tests() {
  local unity=$1 host=$2 mode=$3 results=$4 log=$5 expected=$6 graphics=$7
  local run_results="$host/TestResults-$mode.xml" status=0 started
  [ ! -e "$run_results" ] || return 125
  started=$(date -u +%s) || return 125
  # Unity can reject result destinations under hidden directories.
  run_unity "$unity" "$host" "$log" "$graphics" -runTests -testPlatform "$mode" -testResults "$run_results" || status=$?
  if [ -s "$log" ] && rg -q 'Scripts have compiler errors|error CS[0-9]+' "$log"; then
    printf 'Test compilation failed. See %s\n' "$log"
    return 1
  fi
  [ -s "$run_results" ] || return 125
  cp -p "$run_results" "$results" || return 125
  local verify_status=0
  python3 -B - "$repo_root/Tools/test-result-evidence.py" "$results" "$expected" "$last_unity_pid" "$mode" "$started" <<'PY' || verify_status=$?
from pathlib import Path
import runpy, sys
import xml.etree.ElementTree as ET

tool, report, expected, pid, mode, started = sys.argv[1:]
evidence = runpy.run_path(tool)
try:
    report = Path(report)
    if report.stat().st_mtime < int(started):
        raise evidence["EvidenceError"]("Unity result predates this attempt")
    root = ET.parse(report).getroot()
    if evidence["read_timestamp"](root.get("start-time")).timestamp() < int(started):
        raise evidence["EvidenceError"]("NUnit start-time predates this attempt")
    expected_names = set(Path(expected).read_text().splitlines()) - {""}
    # Attribute failures to the same process and mode before the shared reader classifies them.
    suites = [suite for suite in root.iter("test-suite") if suite.get("type") == "Assembly"]
    for name in sorted(expected_names):
        matches = [suite for suite in suites if suite.get("name", "").removesuffix(".dll") == name]
        if len(matches) != 1:
            raise evidence["EvidenceError"](f"Expected one NUnit assembly result for {name}, found {len(matches)}")
        properties = {entry.get("name"): entry.get("value") for entry in matches[0].findall("properties/property")}
        if properties.get("_PID") != pid or properties.get("platform") != mode:
            raise evidence["EvidenceError"](f"{name} reported PID/platform {properties.get('_PID')}/{properties.get('platform')}, expected {pid}/{mode}")
    _, digest = evidence["inspect_report"](report, expected_names)
    print(f"Report SHA-256: {digest}")
except evidence["TestFailure"] as error:
    print(f"ERROR: {error}", file=sys.stderr)
    sys.exit(1)
except (evidence["EvidenceError"], OSError, ValueError, KeyError, TypeError, ET.ParseError) as error:
    print(f"ERROR: {error}", file=sys.stderr)
    sys.exit(125)
PY
  if [ "$verify_status" -eq 1 ]; then return 1; fi
  if [ "$verify_status" -ne 0 ] || [ "$status" -ne 0 ]; then return 125; fi
}

test_status() {
  case "$1" in
    0) echo PASSED ;;
    1) echo FAILED ;;
    *) echo NOT_VALIDATED ;;
  esac
}

configure_urp() {
  local unity=$1 host=$2
  python3 - "$(dirname "$unity")/../Resources/PackageManager/ProjectTemplates" "$host" <<'PY'
import hashlib, pathlib, sys, tarfile
templates, host = map(pathlib.Path, sys.argv[1:])
archives = sorted(templates.glob("com.unity.template.urp-blank-*.tgz"))
if not archives:
    archives = sorted(templates.glob("com.unity.template.3d-cross-platform-*.tgz"))
if len(archives) != 1:
    sys.exit(f"Expected one installed URP project template in {templates}, found {len(archives)}")
files = {}
prefix = "package/ProjectData~/"
settings = {"Assets/Settings.meta", "ProjectSettings/GraphicsSettings.asset", "ProjectSettings/QualitySettings.asset"}
with tarfile.open(archives[0], "r:gz") as template:
    for member in template.getmembers():
        if not member.isfile() or not member.name.startswith(prefix):
            continue
        path = member.name[len(prefix):]
        if ".." in pathlib.PurePosixPath(path).parts:
            sys.exit(f"Unexpected URP template path: {path}")
        if path in settings or path.startswith("Assets/Settings/"):
            files[path] = template.extractfile(member).read()
if not settings.issubset(files) or not any(name.endswith("_Renderer.asset") for name in files):
    sys.exit(f"URP template {archives[0].name} lacks renderer or project settings")
for path, content in files.items():
    destination = host / path
    destination.parent.mkdir(exist_ok=True, parents=True)
    destination.write_bytes(content)
    print(f"{path} {len(content)} bytes {hashlib.sha256(content).hexdigest()}")
print(f"template={archives[0].name}")
PY
}

configure_samples() {
  local host=$1 package=$2
  python3 - "$host/Packages/manifest.json" "$package" <<'PY'
import json, pathlib, sys
path = pathlib.Path(sys.argv[1])
manifest = json.loads(path.read_text(encoding="utf-8"))
deps = manifest["dependencies"]
if sys.argv[2] == "com.gamelovers.gamedata":
    deps.setdefault("com.unity.modules.uielements", "1.0.0")
if sys.argv[2] in {"com.gamelovers.services", "com.gamelovers.uiservice"}:
    deps.setdefault("com.unity.inputsystem", "1.11.0")
if sys.argv[2] == "com.gamelovers.services":
    deps.setdefault("com.unity.modules.physics", "1.0.0")
if sys.argv[2] == "com.gamelovers.uiservice":
    deps.setdefault("com.unity.modules.audio", "1.0.0")
path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
PY
}

configure_tests() {
  local host=$1 package=$2 base=$3 cell=$4
  python3 - "$host" "$package" "$base" "$cell" <<'PY'
import json, pathlib, sys
host, package, base, cell = sys.argv[1:]
base = pathlib.Path(base)
path = pathlib.Path(host) / "Packages" / "manifest.json"
manifest = json.loads(path.read_text(encoding="utf-8"))
deps = manifest["dependencies"]
deps.setdefault("com.unity.test-framework", "1.7.0")
asmdefs = [json.loads(p.read_text(encoding="utf-8-sig")) for p in (base / "Tests").rglob("*.asmdef")]
expected = {"editmode": [], "playmode": []}
for asm in asmdefs:
    if "nunit.framework.dll" in asm.get("precompiledReferences", []) or "TestAssemblies" in asm.get("optionalUnityReferences", []):
        test_mode = "editmode" if asm.get("includePlatforms") == ["Editor"] else "playmode"
        expected[test_mode].append(asm["name"])
if not any(expected.values()):
    sys.exit(f"{package}: no test assemblies found")
for test_mode, names in expected.items():
    (pathlib.Path(cell) / f"{test_mode}-assemblies.txt").write_text(
        "".join(f"{name}\n" for name in sorted(names)), encoding="utf-8"
    )
if any("NSubstitute.dll" in asm.get("precompiledReferences", []) for asm in asmdefs):
    if not any(base.rglob("NSubstitute.dll")):
        deps["net.tnrd.nsubstitute"] = (
            "https://github.com/Thundernerd/Unity3D-NSubstitute.git#eec6769f8e3f904c00755e1aa1f491088bd76d9f"
        )
manifest["testables"] = [package]
path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
PY
}

record_bytes() {
  local cell=$1
  find "$cell" -type f ! -name artifact-bytes.txt -exec wc -c {} \; > "$cell/artifact-bytes.txt"
}

for package in "${packages[@]}"; do
  for editor in "${editors[@]}"; do
    for mode in "${modes[@]}"; do
      unity="/Applications/Unity/Hub/Editor/$editor/Unity.app/Contents/MacOS/Unity"
      cell="$evidence_root/$package/$editor/$mode"
      mkdir -p "$cell"
      host=$(mktemp -d "${TMPDIR:-/tmp}/gamelovers-compat.${package##*.}.${editor}.${mode}.XXXXXX")
      installed="file:$repo_root/Packages/$package"
      code_id=NOT_APPLICABLE
      if [ "$mode" = published ]; then
        installed="pinned README Git URL in manifest.json"
      else
        code_id=$(package_code_id "$package")
      fi
      printf 'package=%s\neditor=%s\nmode=%s\ninstalled_source=%s\nworkspace_code_id=%s\nstarted_utc=%s\noverall_status=NOT_VALIDATED\n' \
        "$package" "$editor" "$mode" "$installed" "$code_id" "$(date -u +%Y-%m-%dT%H:%M:%SZ)" > "$cell/metadata.txt"

      mkdir -p "$host/Assets" "$host/Packages" "$host/ProjectSettings"
      printf 'm_EditorVersion: %s\n' "$editor" > "$host/ProjectSettings/ProjectVersion.txt"
      graphics=headless
      if [ "$package" = com.gamelovers.uiservice ]; then
        if ! configure_urp "$unity" "$host" > "$cell/urp-fixture.log" 2>&1; then
          echo "urp_fixture=NOT_VALIDATED" >> "$cell/metadata.txt"
          record_bytes "$cell"
          continue
        fi
        graphics=enabled
      fi
      printf 'graphics=%s\n' "$graphics" >> "$cell/metadata.txt"
      if ! manifest_for "$package" "$host/Packages/manifest.json" "$mode" > "$cell/fixture.log" 2>&1; then
        echo "manifest=NOT_VALIDATED" >> "$cell/metadata.txt"
        record_bytes "$cell"
        continue
      fi
      cp "$host/Packages/manifest.json" "$cell/manifest.json"

      compile_log="$cell/compile.log"
      if ! run_unity "$unity" "$host" "$compile_log" "$graphics" -quit; then
        if rg -q 'Scripts have compiler errors|error CS[0-9]+' "$compile_log"; then
          echo "compile=FAILED" >> "$cell/metadata.txt"
          sed -i '' 's/overall_status=NOT_VALIDATED/overall_status=FAILED/' "$cell/metadata.txt"
        else
          echo "compile=NOT_VALIDATED" >> "$cell/metadata.txt"
        fi
        [ ! -f "$host/Packages/packages-lock.json" ] || cp "$host/Packages/packages-lock.json" "$cell/packages-lock.json"
        record_bytes "$cell"
        continue
      fi
      if rg -q 'Scripts have compiler errors|error CS[0-9]+' "$compile_log"; then
        echo "compile=FAILED" >> "$cell/metadata.txt"
        sed -i '' 's/overall_status=NOT_VALIDATED/overall_status=FAILED/' "$cell/metadata.txt"
        [ ! -f "$host/Packages/packages-lock.json" ] || cp "$host/Packages/packages-lock.json" "$cell/packages-lock.json"
        record_bytes "$cell"
        continue
      fi
      if [ ! -s "$host/Packages/packages-lock.json" ]; then
        echo "compile=NOT_VALIDATED" >> "$cell/metadata.txt"
        record_bytes "$cell"
        continue
      fi
      cp "$host/Packages/packages-lock.json" "$cell/packages-lock.json"
      actual_editor=$(sed -n 's/^Unity Editor version:[[:space:]]*//p' "$compile_log" | head -n 1)
      printf 'actual_editor=%s\n' "$actual_editor" >> "$cell/metadata.txt"
      if [ "${actual_editor%% *}" != "$editor" ] ||
        ! installed_base=$(resolve_installation "$host" "$package" "$mode" "$cell/resolved-package.json" 2> "$cell/installation.log"); then
        echo "compile=NOT_VALIDATED" >> "$cell/metadata.txt"
        record_bytes "$cell"
        continue
      fi
      echo "compile=PASSED" >> "$cell/metadata.txt"

      sample_log="$cell/samples.log"
      if ! configure_samples "$host" "$package" > "$cell/sample-fixture.log" 2>&1; then
        echo "samples=NOT_VALIDATED" >> "$cell/metadata.txt"
        record_bytes "$cell"
        continue
      fi
      cp "$host/Packages/manifest.json" "$cell/sample-manifest.json"
      sample_result=0
      copy_declared_samples "$installed_base" "$host" "$package" > "$sample_log" 2>&1 || sample_result=$?
      if [ "$sample_result" -ne 0 ]; then
        echo "samples=$(test_status "$sample_result")" >> "$cell/metadata.txt"
        if [ "$sample_result" -eq 1 ]; then
          sed -i '' 's/overall_status=NOT_VALIDATED/overall_status=FAILED/' "$cell/metadata.txt"
        fi
        record_bytes "$cell"
        continue
      fi
      sample_args=(-quit)
      if [ "$package" = com.gamelovers.uiservice ]; then
        tmp_resources="$(dirname "$unity")/../Resources/PackageManager/BuiltInPackages/com.unity.ugui/Package Resources/TMP Essential Resources.unitypackage"
        if [ ! -s "$tmp_resources" ]; then
          echo "samples=NOT_VALIDATED" >> "$cell/metadata.txt"
          echo "TMP Essential Resources missing: $tmp_resources" >> "$sample_log"
          record_bytes "$cell"
          continue
        fi
        shasum "$tmp_resources" >> "$sample_log"
        sample_args=(-importPackage "$tmp_resources" -quit)
      fi
      if ! run_unity "$unity" "$host" "$cell/sample-compile.log" "$graphics" "${sample_args[@]}"; then
        if rg -q 'Scripts have compiler errors|error CS[0-9]+' "$cell/sample-compile.log"; then
          echo "samples=FAILED" >> "$cell/metadata.txt"
          sed -i '' 's/overall_status=NOT_VALIDATED/overall_status=FAILED/' "$cell/metadata.txt"
        else
          echo "samples=NOT_VALIDATED" >> "$cell/metadata.txt"
        fi
        record_bytes "$cell"
        continue
      fi
      if rg -q 'Scripts have compiler errors|error CS[0-9]+' "$cell/sample-compile.log"; then
        echo "samples=FAILED" >> "$cell/metadata.txt"
        sed -i '' 's/overall_status=NOT_VALIDATED/overall_status=FAILED/' "$cell/metadata.txt"
        record_bytes "$cell"
        continue
      fi
      echo "samples=PASSED" >> "$cell/metadata.txt"

      if ! configure_tests "$host" "$package" "$installed_base" "$cell" > "$cell/test-fixture.log" 2>&1; then
        echo "test_manifest=NOT_VALIDATED" >> "$cell/metadata.txt"
        record_bytes "$cell"
        continue
      fi
      cp "$host/Packages/manifest.json" "$cell/test-manifest.json"

      edit_status=NO_SUITE
      if [ -s "$cell/editmode-assemblies.txt" ]; then
        edit_result=0
        run_tests "$unity" "$host" EditMode "$cell/editmode.xml" "$cell/editmode.log" "$cell/editmode-assemblies.txt" "$graphics" > "$cell/editmode-summary.txt" 2>&1 ||
          edit_result=$?
        edit_status=$(test_status "$edit_result")
      fi
      play_status=NO_SUITE
      if [ -s "$cell/playmode-assemblies.txt" ]; then
        play_result=0
        run_tests "$unity" "$host" PlayMode "$cell/playmode.xml" "$cell/playmode.log" "$cell/playmode-assemblies.txt" "$graphics" > "$cell/playmode-summary.txt" 2>&1 ||
          play_result=$?
        play_status=$(test_status "$play_result")
      fi
      echo "editmode=$edit_status" >> "$cell/metadata.txt"
      echo "playmode=$play_status" >> "$cell/metadata.txt"
      [ ! -s "$host/Packages/packages-lock.json" ] ||
        cp "$host/Packages/packages-lock.json" "$cell/test-packages-lock.json"
      if ! resolve_installation "$host" "$package" "$mode" "$cell/test-resolved-package.json" > "$cell/test-installation.log" 2>&1 ||
        ! cmp -s "$cell/resolved-package.json" "$cell/test-resolved-package.json" ||
        { [ "$mode" = source ] && [ "$(package_code_id "$package")" != "$code_id" ]; }; then
        echo "test_inputs=NOT_VALIDATED" >> "$cell/metadata.txt"
      elif [ "$edit_status" = FAILED ] || [ "$play_status" = FAILED ]; then
        sed -i '' 's/overall_status=NOT_VALIDATED/overall_status=FAILED/' "$cell/metadata.txt"
      elif { [ "$edit_status" = PASSED ] || [ "$edit_status" = NO_SUITE ]; } &&
        { [ "$play_status" = PASSED ] || [ "$play_status" = NO_SUITE ]; }; then
        echo "batch_gates=PASSED" >> "$cell/metadata.txt"
      fi
      printf 'completed_utc=%s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" >> "$cell/metadata.txt"
      record_bytes "$cell"
    done
  done
done

cat <<EOF
Compatibility attempts written to: $evidence_root
Source mode uses the workspace package. Published mode uses the Git install in the recorded package README.
Passing batch gates leave the package-specific visual, native, fixture, snippet, and Editor-only gates to verify.
EOF

python3 - "$evidence_root" "$((${#packages[@]} * ${#editors[@]} * ${#modes[@]}))" <<'PY'
from pathlib import Path
import sys

root, expected = Path(sys.argv[1]), int(sys.argv[2])
counts = {"PASSED": 0, "FAILED": 0, "NOT_VALIDATED": 0}
for path in root.glob("*/*/*/metadata.txt"):
    metadata = dict(line.split("=", 1) for line in path.read_text().splitlines() if "=" in line)
    status = "PASSED" if metadata.get("batch_gates") == "PASSED" else metadata["overall_status"]
    counts[status] += 1
if sum(counts.values()) != expected:
    sys.exit(f"Expected {expected} compatibility records, found {sum(counts.values())}")
print(f"Batch gates across {expected} cells: " + ", ".join(f"{count} {status}" for status, count in counts.items()))
sys.exit(1 if counts["FAILED"] else 125 if counts["NOT_VALIDATED"] else 0)
PY
