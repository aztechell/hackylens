"""Attach the physical Audio retirement observation to the exact Cube bundle."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from conformance.adapters.k210 import audio_retirement as audio
from conformance.adapters.k210.diagnostic import binary_digest
from conformance.adapters.k210.launcher_probe import write_json
from conformance.runner.run import ROOT, digest, read_json


FIXTURE = ROOT / "conformance/fixtures/audio_retirement.json"


def attach(records: Path, bundle: Path) -> None:
    identity = read_json(records / "image.json")
    build = read_json(records / audio.BUILD)
    hardware = read_json(records / "audio-retirement-hardware.json")
    installed = read_json(records / "install-after.json")
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    target = manifest["target"]
    case = read_json(FIXTURE)
    fields = ("board", "image_sha256", "firmware_source_diff_sha256")
    firmware_version = installed["hello"]["firmware_version"] + audio.SUFFIX
    if (any(identity[key] != target[key] or identity[key] != hardware[key] for key in fields)
            or identity["revision"] != manifest["implementation_revision"] or identity["board"] != case["board"]
            or identity["image_sha256"] != installed["image_sha256"]
            or any(hardware[key] != value for key, value in build.items())
            or any(build[key] != value for key, value in audio.fingerprints().items())
            or binary_digest(Path(identity["image"])) != build["image_sha256"]
            or binary_digest(Path(identity["elf"])) != build["release_elf_sha256"]
            or binary_digest(records / audio.IMAGE) != build["diagnostic_sha256"]
            or hardware["hello"]["firmware_version"] != firmware_version):
        raise ValueError("Audio retirement evidence does not identify the installed Cube image and diagnostic")
    trace = bundle / "traces" / f"{case['id']}.jsonl"
    trace.write_text(json.dumps({"event": "audio_retirement", **hardware, "fixture_sha256": digest(FIXTURE)}) + "\n",
                     encoding="utf-8", newline="\n")
    target["audio_retirement"] = {**build, "firmware_version": firmware_version}
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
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
