"""Compare the same Object Gate sources and workload observations on the two K210 boards."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from conformance.adapters.k210.diagnostic import binary_digest
from conformance.adapters.k210.launcher_probe import write_json
from conformance.runner.run import ROOT, digest, read_json
from tools import build_firmware


FIXTURE = ROOT / "conformance/fixtures/k210_portability.json"
OBJECT_GATE = ROOT / "conformance/fixtures/object_gate_migration.json"


def observe(records: Path, bundle: Path, board: str, fixture: dict) -> dict:
    manifest = read_json(bundle / "progressive-manifest.json")
    target = manifest["target"]
    image = read_json(records / "image.json")
    elf = Path(image["elf"])
    raw = Path(image["image"])
    attestation = read_json(raw.with_suffix(".attestation.json"))
    registry = read_json(records / "registry-elf.json")
    if ((target["board"], image["board"], registry["board"], attestation["board_id"]) != (board,) * 4
            or binary_digest(raw) != image["image_sha256"] or image["image_sha256"] != target["image_sha256"]
            or binary_digest(elf) != registry["elf_sha256"] or registry["firmware_image_sha256"] != image["image_sha256"]
            or manifest["implementation_revision"] != image["revision"]
            or target["firmware_source_diff_sha256"] != image["firmware_source_diff_sha256"]):
        raise ValueError(f"{board}: installed image, native registry or paired evidence revision differs")
    stage = build_firmware.find_sdk() / "src" / elf.name
    native = {path: digest(stage / path) for path in fixture["native_sources"]}
    if any(digest(ROOT / path) != sha for path, sha in native.items()):
        raise ValueError(f"{board}: staged Object Gate source differs from the checkout")
    case = read_json(OBJECT_GATE)
    trace = bundle / "traces" / f"{case['id']}.jsonl"
    original_trace = trace.read_text(encoding="utf-8")
    if manifest["traces_sha256"].get(case["id"]) != digest(trace):
        raise ValueError(f"{board}: recorded Object Gate trace changed")
    app = build_firmware.app_composition.app_map(build_firmware.app_composition.load_model())[fixture["workload"]]
    paired_target = {key: target[key] for key in ("board", "image_sha256", "environment", "firmware_source_diff_sha256", "object_gate")}
    return {"event": "portability_target", "target": paired_target, "platform": attestation["platform_id"],
            "revision": manifest["implementation_revision"], "native_sources": native,
            "prototype_sha256": digest(ROOT / fixture["prototype_source"]), "native_registry_ids": [
                item["id"] for item in registry["entries"]], "requires": app["requires"],
            "trace_sha256": digest(trace), "trace_jsonl": original_trace}


def collect(base: Path, bundles: tuple[Path, Path]) -> None:
    fixture = read_json(FIXTURE)
    case_id = fixture["id"]
    traces = [observe(base / board, bundle, board, fixture)
              for board, bundle in zip(fixture["boards"], bundles, strict=True)]
    events = [{"event": "portability_claim", "fixture_sha256": digest(FIXTURE), "claims": fixture["claims"]}, *traces]
    for bundle in bundles:
        manifest_path = bundle / "progressive-manifest.json"
        manifest = read_json(manifest_path)
        trace = bundle / "traces" / f"{case_id}.jsonl"
        trace.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8", newline="\n")
        manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
        manifest["traces_sha256"][case_id] = digest(trace)
        write_json(manifest_path, manifest)
    print("Matched Object Gate source and execution evidence for both K210 boards", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records_base", type=Path)
    parser.add_argument("sen_bundle", type=Path)
    parser.add_argument("cube_bundle", type=Path)
    args = parser.parse_args()
    collect(args.records_base, (args.sen_bundle, args.cube_bundle))


if __name__ == "__main__":
    main()
