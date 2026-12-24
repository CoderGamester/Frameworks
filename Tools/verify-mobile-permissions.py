#!/usr/bin/env python3
"""Check that the managed and Objective-C permission enums share one integer ABI."""

import argparse
import hashlib
import re
import sys
from pathlib import Path


MANAGED = Path("Runtime/Device/Permissions/IPermissionsService.cs")
NATIVE = Path("Plugins/iOS/Permissions.m")
ENUMS = ("AppPermission", "PermissionStatus")


def ReadEnum(text, declaration, prefix):
    code = re.sub(r"/\*.*?\*/|//[^\n]*", " ", text, flags=re.DOTALL)
    bodies = re.findall(declaration + r"\s*\{([^{}]*)\}", code)
    if len(bodies) != 1:
        raise ValueError(f"expected exactly one declaration matching {declaration}")
    values = {}
    for member in bodies[0].strip().rstrip(",").split(","):
        match = re.fullmatch(rf"\s*{prefix}([A-Za-z_]\w*)\s*=\s*(-?\d+)\s*", member)
        if not match:
            raise ValueError(f"expected an explicit integer value for {member.strip()!r}")
        name, number = match.groups()
        value = int(number)
        if name in values or value in values.values():
            raise ValueError(f"duplicate name or integer value for {prefix}{name} = {value}")
        values[name] = value
    return values


def Verify(root):
    contents = []
    for relative in (MANAGED, NATIVE):
        path = root / relative
        data = path.read_bytes()
        print(f"{path}: {len(data)} bytes, SHA-256 {hashlib.sha256(data).hexdigest()}")
        contents.append(data.decode("utf-8-sig"))
    managed, native = contents
    for name in ENUMS:
        managed_values = ReadEnum(managed, rf"\benum\s+{name}\b", "")
        native_values = ReadEnum(native, rf"\bNS_ENUM\(\s*NSInteger\s*,\s*GL{name}\s*\)", f"GL{name}")
        mismatch = [f"{member}: C#={managed_values.get(member)} iOS={native_values.get(member)}"
                    for member in sorted(managed_values.keys() | native_values.keys())
                    if managed_values.get(member) != native_values.get(member)]
        if mismatch:
            raise ValueError(f"{name} values differ: {', '.join(mismatch)}")
        print(f"{name}: {len(managed_values)} matching members")


def Main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package_root", type=Path)
    args = parser.parse_args()
    try:
        Verify(args.package_root.resolve())
    except (OSError, ValueError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(Main())
