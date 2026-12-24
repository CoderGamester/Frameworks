#!/usr/bin/env bash
# Run the shared static package checks against the exact PR base.
set -euo pipefail

tools=$(cd "$(dirname "$0")" && pwd)
package=$(cd "${1:?package root is required}" && pwd)
base=${2:?exact PR base is required}

python3 -B "$tools/verify-package-boundaries.py" "$package" --base "$base"
python3 -B "$tools/verify-changed-text.py" --root "$package" --base "$base" --head HEAD
python3 -B "$tools/style-audit.py" --root "$package" --base "$base"
python3 -B "$tools/rcr-anchor-check.py" --package "$package"

case $(python3 -B -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8-sig"))["name"])' "$package/package.json") in
  com.gamelovers.mobileservices)
    python3 -B "$tools/verify-mobile-permissions.py" "$package"
    ;;
esac
