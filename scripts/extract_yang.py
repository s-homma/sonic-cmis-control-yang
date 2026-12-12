#!/usr/bin/env python3
"""Extract the two licensed CMIS YANG code components from revision 04."""
import argparse
import hashlib
import json
import re
import textwrap
from pathlib import Path
from urllib.request import urlopen

URL = "https://www.ietf.org/archive/id/draft-hi-ccamp-cmis-control-yang-04.txt"
REVISION = "2026-07-12"
MODULES = ("ietf-cmis-control", "ietf-cmis-control-rpc")


def extract(source):
    source = re.sub(r"(?m)^.*\[Page \d+\][ \t]*$|^Internet-Draft +YANG-CMIS-Access-Control.*$", "", source)
    source = source.replace("\f", "\n")
    for module in MODULES:
        filename = f"{module}@{REVISION}.yang"
        blocks = re.findall(
            rf'<CODE BEGINS> file "{re.escape(filename)}"\s*\n(.*?)<CODE ENDS>',
            source, re.S,
        )
        if len(blocks) != 1:
            raise ValueError(f"Expected one code block for {filename}")
        body = textwrap.dedent(blocks[0].strip("\n")).rstrip() + "\n"
        markers = (f"module {module} {{", f'revision "{REVISION}"',
                   f'urn:ietf:params:xml:ns:yang:{module}"', "Copyright", "BSD License")
        if not all(marker in body for marker in markers):
            raise ValueError(f"Unexpected content for {filename}")
        yield filename, body


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--draft", type=Path)
    parser.add_argument("--sha256", help="Reject input unless it matches this SHA-256")
    parser.add_argument("--output", type=Path, default=Path("yang"))
    args = parser.parse_args()
    if args.draft:
        source = args.draft.read_bytes()
    else:
        with urlopen(URL, timeout=20) as response:
            source = response.read()
    digest = hashlib.sha256(source).hexdigest()
    if args.sha256 and args.sha256.lower() != digest:
        parser.error("draft SHA-256 mismatch")
    modules = dict(extract(source.decode("utf-8")))
    args.output.mkdir(parents=True, exist_ok=True)
    for name, body in modules.items():
        (args.output / name).write_text(body, encoding="utf-8")
    (args.output / "cmis-source.json").write_text(json.dumps(
        {"url": URL, "draft_sha256": digest,
         "modules": {name: hashlib.sha256(body.encode()).hexdigest() for name, body in modules.items()}},
        indent=2,
    ) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
