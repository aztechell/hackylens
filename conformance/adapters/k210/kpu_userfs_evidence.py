"""Attach the Maix Cube DMA5 capture with its substituted test model input."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from conformance.adapters.k210 import kpu_retirement as kpu, kpu_userfs_source as source
from conformance.adapters.k210.launcher_probe import write_json
from conformance.runner.run import ROOT, digest, read_json


FIXTURE = ROOT / "conformance/fixtures/kpu_retirement_userfs.json"


def attach(records: Path, bundle: Path) -> None:
    records = records / "kpu-userfs-source"
    identity, attestation, provenance = kpu.verified_build(records, Path(source.__file__))
    hardware = read_json(records / kpu.HARDWARE)
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    target = manifest["target"]
    case = read_json(FIXTURE)
    fields = ("board", "image_sha256", "firmware_source_diff_sha256")
    version = attestation["firmware_version"] + source.SUFFIX
    _, package = source.inputs()
    if (any(identity[field] != target[field] or identity[field] != hardware[field] for field in fields)
            or identity["revision"] != manifest["implementation_revision"]
            or any(hardware[key] != value for key, value in provenance.items())
            or any(provenance[key] != value for key, value in {**source.fingerprints(), **package}.items())
            or any(provenance[key] != case[key] for key in ("model_bytes", "model_sha256"))
            or hardware["hello"]["firmware_version"] != version):
        raise ValueError("KPU USERFS trial differs from the build, package or qualification target")
    trace = bundle / "traces" / f"{case['id']}.jsonl"
    trace.write_text(json.dumps({"event": "kpu_retirement", **hardware, "fixture_sha256": digest(FIXTURE),
                                 "retirement_fixture_sha256": digest(kpu.FIXTURE)}) + "\n",
                     encoding="utf-8", newline="\n")
    target["kpu_retirement_userfs"] = {**provenance, "firmware_version": version}
    manifest["fixtures_sha256"].update({fixture.stem: digest(fixture) for fixture in (FIXTURE, kpu.FIXTURE)})
    manifest["traces_sha256"][case["id"]] = digest(trace)
    write_json(manifest_path, manifest)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    attach(args.records, args.bundle)


if __name__ == "__main__":
    main()
