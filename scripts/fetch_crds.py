#!/usr/bin/env python3
"""Prepare a hash-verified schema cache. The controller never downloads CRDs."""

import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--offline", action="store_true")
args = parser.parse_args()
dest = root / "bin" / "upstream"
dest.mkdir(parents=True, exist_ok=True)
pins = json.loads((root / "config/upstream.lock.json").read_text())
expected = {item["name"] + ".yaml" for item in pins}
unknown = {entry.name for entry in dest.iterdir()} - expected
if unknown:
    raise SystemExit(f"unexpected entries in schema cache {sorted(unknown)}")
for pin in pins:
    path = dest / (pin["name"] + ".yaml")
    if path.is_symlink():
        raise SystemExit(f"symlink refused {path.name}")
    if path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == pin["sha256"]:
        continue
    if args.offline:
        raise SystemExit(f"missing or incorrect pinned schema {path.name}")
    if not pin["url"].startswith("https://raw.githubusercontent.com/"):
        raise SystemExit("unsupported schema URL")
    with tempfile.TemporaryDirectory(dir=dest.parent) as folder:
        tmp = Path(folder) / path.name
        subprocess.run(
            [
                "curl",
                "-q",
                "--proto",
                "=https",
                "-fsS",
                "--retry",
                "3",
                "--max-time",
                "60",
                "-o",
                str(tmp),
                pin["url"],
            ],
            check=True,
        )
        if hashlib.sha256(tmp.read_bytes()).hexdigest() != pin["sha256"]:
            raise SystemExit(f"checksum mismatch {path.name}")
        tmp.replace(path)
print(f"{len(pins)} pinned schemas verified")
