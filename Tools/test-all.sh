#!/usr/bin/env bash
# Run the Unity suites serially. Use the same FRAMEWORKS_TEST_RUN_ID for the
# Editor and batch halves when comparing their PlayMode reports.
#
# Usage: Tools/test-all.sh {batch|editor-open|editor|editor-manual|editor-save [report.xml]|compare}
# Choose the run ID before preparing both halves. A standalone batch or editor
# invocation can also allocate an ID and print it for later commands.
set -euo pipefail

cd "$(dirname "$0")/.."
PROJECT_UNITY_VERSION=$(sed -n 's/^m_EditorVersion: //p' ProjectSettings/ProjectVersion.txt)
UNITY="${UNITY_BIN:-/Applications/Unity/Hub/Editor/$PROJECT_UNITY_VERSION/Unity.app/Contents/MacOS/Unity}"
editor_pid() {
  [ -f "$PWD/Temp/UnityLockfile" ] || return 0
  lsof -t "$PWD/Temp/UnityLockfile" 2>/dev/null | sort -u | awk 'NR==1{print $1}' || true
}

verify_editor_version() {
  local pid=$1 expected=$2 command
  command=$(ps -ww -p "$pid" -o command=)
  case "$command" in
    *" -"[bB][aA][tT][cC][hH][mM][oO][dD][eE]*) echo "Frameworks is running in batchmode (PID $pid)" >&2; return 1 ;;
  esac
  case "$command" in
    "$expected"|"$expected "*) ;;
    *) echo "Frameworks project lock is held by PID $pid, expected $expected" >&2; return 1 ;;
  esac
}

# Wait for the selected project to finish its initial import before using the bridge.
open_editor() {
  local ver app pid
  ver="$PROJECT_UNITY_VERSION"
  app="$UNITY"
  pid=$(editor_pid)
  if [ -n "$pid" ]; then
    verify_editor_version "$pid" "$app"
    echo "Frameworks Editor already running (pid $pid)"
    return 0
  fi
  [ -x "$app" ] || { echo "ERROR: no editor at $app (project wants $ver)" >&2; exit 1; }
  echo "==> launching Unity $ver"
  nohup "$app" -projectPath "$PWD" >/dev/null 2>&1 &
  for _ in $(seq 1 90); do
    [ -n "$(editor_pid)" ] && [ -f Temp/UnityLockfile ] && break
    sleep 2
  done
  pid=$(editor_pid)
  [ -n "$pid" ] || { echo "ERROR: Frameworks Editor did not acquire the project lock" >&2; exit 1; }
  verify_editor_version "$pid" "$app"
  local prev="" stable=0 cur
  for _ in $(seq 1 150); do
    cur="$(ls Library/ScriptAssemblies/*.dll 2>/dev/null | wc -l)$(stat -f %m Temp/UnityLockfile 2>/dev/null)"
    if [ "$cur" = "$prev" ]; then stable=$((stable+1)); else stable=0; fi
    prev="$cur"
    [ $stable -ge 6 ] && { echo "editor quiescent (pid $(editor_pid))"; return 0; }
    sleep 3
  done
  echo "WARNING: editor still churning after ~7min; try Unity_RunCommand anyway" >&2
}

wait_for_unity() {
  # A finishing batchmode run lingers after its results file is written; launching into
  # that window aborts with a misleading "another Unity instance is running". Waits on
  # editor_pid, not a raw pgrep, so a stale AssetImportWorker does not read as an Editor
  # and block the batch half for the full timeout.
  for _ in $(seq 1 60); do
    [ -z "$(editor_pid)" ] && return 0
    sleep 2
  done
  echo "ERROR: an interactive Unity Editor is still running (pid $(editor_pid))." >&2
  echo "Close it for the batch half — the two halves share the project lock." >&2
  exit 1
}

action=${1:-batch}
evidence() {
  python3 -B Tools/test-result-evidence.py "$@"
}

if [ "$action" = editor-open ]; then
  open_editor
  exit
fi

run_id=${FRAMEWORKS_TEST_RUN_ID:-}
case "$run_id" in
  *[!A-Za-z0-9_-]*) echo "Invalid FRAMEWORKS_TEST_RUN_ID" >&2; exit 2 ;;
esac
case "$action" in
  editor|editor-manual|batch)
    if [ -z "$run_id" ]; then
      mkdir -p .test-all/runs
      run_dir=$(mktemp -d ".test-all/runs/$(date -u +%Y%m%dT%H%M%SZ)-XXXXXX")
      run_id=${run_dir##*/}
    fi
    ;;
  editor-save|compare)
    [ -n "$run_id" ] || { echo "Set FRAMEWORKS_TEST_RUN_ID to the ID printed when you started the run" >&2; exit 2; }
    ;;
  *) echo "usage: $0 {batch|editor-open|editor|editor-manual|editor-save [report.xml]|compare}" >&2; exit 2 ;;
esac

out=".test-all/runs/$run_id"
batch_dir="Library/GameLovers/TestResults/$run_id"
editor_results="$HOME/Library/Application Support/Game Lovers/Frameworks/TestResults.xml"
echo "FRAMEWORKS_TEST_RUN_ID=$run_id evidence=$out"

case "$action" in
batch)
  wait_for_unity
  mkdir -p "$out" "$batch_dir"
  if [ -e "$out/batch-EditMode.inputs.json" ] || [ -e "$out/batch-PlayMode.inputs.json" ]; then
    echo "This run ID already has a batch attempt. Allocate a fresh ID." >&2
    exit 1
  fi
  echo "==> agent roster"
  python3 Tools/agent-roster.py roster 2>/dev/null || true
  status=0
  for mode in EditMode PlayMode; do
    phase="batch-$mode"
    result="$batch_dir/$phase.xml"
    log="$out/$phase.log"
    if [ -e "$result" ] || [ -e "$log" ] || [ -e "$out/$phase.xml" ]; then
      echo "Output already exists for $phase. Allocate a fresh run ID." >&2
      exit 1
    fi
    wait_for_unity
    evidence start "$PWD" "$out" "$phase"
    "$UNITY" -batchmode -runTests -projectPath "$PWD" -testPlatform "$mode" \
      -testResults "$PWD/$result" -logFile "$PWD/$log" &
    unity_pid=$!
    unity_status=0
    wait "$unity_pid" || unity_status=$?
    if [ -s "$result" ]; then
      cp -p "$result" "$out/$phase.xml"
    fi
    if [ "$unity_status" -ne 0 ]; then
      echo "$phase: Unity exited $unity_status. See $log." >&2
      status=1
    else
      evidence finish "$PWD" "$out" "$phase" --pid "$unity_pid" || status=1
    fi
  done
  exit "$status"
  ;;
editor)
  if [ -n "$(editor_pid)" ]; then
    echo "Project already open. Use an isolated copy or editor-manual with the existing Editor." >&2
    exit 1
  fi
  mkdir -p "$out" "$batch_dir"
  phase=editor-PlayMode
  result="$batch_dir/$phase.xml"
  log="$out/$phase.log"
  for file in "$result" "$log" "$out/$phase.xml" "$out/$phase.inputs.json" "$out/$phase.receipt.json"; do
    [ ! -e "$file" ] || { echo "Editor attempt already exists. Allocate a fresh run ID." >&2; exit 1; }
  done
  # Capture inputs before launch. exec keeps the recorded PID through Unity startup and domain reloads.
  bash -ec '
    python3 -B Tools/test-result-evidence.py start "$PWD" "$1" editor-PlayMode --pid "$$"
    shift
    exec "$@"
  ' editor "$out" "$UNITY" -runTests -projectPath "$PWD" -testPlatform PlayMode \
    -testResults "$PWD/$result" -logFile "$PWD/$log" &
  unity_pid=$!
  for _ in $(seq 1 180); do
    [ "$(editor_pid)" = "$unity_pid" ] && break
    kill -0 "$unity_pid" 2>/dev/null || break
    sleep 1
  done
  if [ "$(editor_pid)" != "$unity_pid" ] || ! verify_editor_version "$unity_pid" "$UNITY"; then
    echo "Could not verify the Editor and its project lock. See $log." >&2
    exit 1
  fi
  unity_status=0
  wait "$unity_pid" || unity_status=$?
  if [ -s "$result" ]; then
    cp -p "$result" "$out/$phase.xml"
  fi
  if [ "$unity_status" -ne 0 ]; then
    echo "$phase: Unity exited $unity_status. See $log." >&2
    exit 1
  fi
  evidence finish "$PWD" "$out" "$phase"
  ;;
editor-manual)
  open_editor
  mkdir -p "$out"
  editor_process=$(editor_pid)
  verify_editor_version "$editor_process" "$UNITY"
  evidence start "$PWD" "$out" editor-PlayMode --pid "$editor_process"
  echo "Run all PlayMode tests in Unity's interactive Test Runner."
  echo "Export Test Results to a fresh XML file, then run:"
  echo "  FRAMEWORKS_TEST_RUN_ID=$run_id Tools/test-all.sh editor-save /path/to/report.xml"
  ;;
editor-save)
  [ -f "$out/editor-PlayMode.inputs.json" ] || { echo "Prepare manual export with Tools/test-all.sh editor-manual first" >&2; exit 1; }
  [ ! -e "$out/editor-PlayMode.receipt.json" ] || { echo "This Editor report was already validated" >&2; exit 1; }
  report="${2:-$editor_results}"
  saved="$out/editor-PlayMode.xml"
  if [ -e "$saved" ]; then
    cmp -s "$report" "$saved" || { echo "This run ID already records a different Editor report" >&2; exit 1; }
  else
    cp -p "$report" "$saved"
  fi
  evidence finish "$PWD" "$out" editor-PlayMode
  ;;
compare)
  evidence compare "$out"
  ;;
esac
