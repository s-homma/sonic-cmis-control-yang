"""Validate proposed Revision 05 constraints in copies of the Revision 04 modules."""

import argparse
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

SCHEMAS = Path(__file__).resolve().parents[1] / "yang"


def edit_one(source, pattern, replacement):
    updated, matches = re.subn(pattern, replacement, source, flags=re.MULTILINE)
    if matches != 1:
        raise ValueError(f"Expected one matching schema node, got {matches}")
    return updated


def control_experiment(source):
    index = source.index("    list remote-write-allowed-pages {")
    changed = edit_one(
        source[index:],
        r"(      leaf page-num \{\n)        type uint8;",
        r'\1        type uint8 { range "0..158 | 176..255"; }',
    )
    return source[:index] + changed


def rpc_experiment(source):
    index = source.index("  rpc cmis-write {")
    read = edit_one(source[:index], r"(      leaf size \{\n)        type uint8;",
                    r'\1        type uint8 { range "1..128"; }')
    read = edit_one(
        read,
        r"        description \"Number of bytes to read.\";",
        """        must "(../offset < 128 and ../offset + . <= 128) or "
           + "(../offset >= 128 and ../offset + . <= 256)";
        description "Number of bytes to read.";""",
    )
    write = edit_one(source[index:], r"(      leaf offset \{\n)        type uint8;",
                     r'\1        type uint8 { range "128..255"; }')
    write = edit_one(write, r"(      leaf data \{\n)        type binary;",
                     r'\1        type binary { length "1..128"; }')
    return read + write


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--deps", type=Path, required=True)
    cli.add_argument("--pyang", default="pyang")
    args = cli.parse_args()
    imports = sorted(args.deps.glob("*.yang"))
    if not imports:
        cli.error("Supply the pinned ietf-interfaces module and its dependencies")
    with TemporaryDirectory(prefix="cmis-schema-experiment-") as temporary:
        directory = Path(temporary)
        modules = []
        for name, transform in (("ietf-cmis-control", control_experiment),
                                ("ietf-cmis-control-rpc", rpc_experiment)):
            original = SCHEMAS / f"{name}@2026-07-12.yang"
            output = directory / original.name
            output.write_text(transform(original.read_text(encoding="utf-8")), encoding="utf-8")
            modules.append(output)
        subprocess.run([args.pyang, "-p", f"{args.deps}:{directory}", *map(str, imports + modules)],
                       check=True)
    print("pyang accepted isolated CDB, read boundary and size, and write offset and length constraints")


if __name__ == "__main__":
    main()
