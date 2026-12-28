"""Attach the measured diagnostic and controlled host faults to an admission trial."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

from conformance.oracle.admission_stop import SUPPORT
from conformance.runner.run import digest, read_json


def attach(records: Path, bundle: Path) -> None:
    path = bundle / "progressive-manifest.json"
    manifest = read_json(path)
    target = manifest["target"]
    trace = bundle / "traces/k210-admission-stop.jsonl"
    if (digest(trace) != manifest["traces_sha256"][trace.stem]
            or read_json(trace)["board"] != target["board"]
            or digest(bundle / "manifest.json") != manifest["legacy_manifest_sha256"]):
        raise ValueError("the recorded admission trace or underlying manifest changed")
    diagnostic = (records / "admission-stop.bin").read_bytes()
    if hashlib.sha256(diagnostic).hexdigest() != target["admission_stop"]["diagnostic_sha256"]:
        raise ValueError("different RAM image")
    for group in SUPPORT.values():
        for name in group:
            value = digest(bundle / "traces" / (name + ".jsonl"))
            if manifest["traces_sha256"].setdefault(name, value) != value:
                raise ValueError("changed fault record: " + name)
    dst = trace.with_suffix(".bin")
    if dst.exists():
        if dst.read_bytes() != diagnostic:
            raise ValueError("refusing to replace a different diagnostic")
    else:
        with dst.open("xb") as file:
            file.write(diagnostic)
    if manifest != read_json(path):
        path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    attach(args.records, args.bundle)
