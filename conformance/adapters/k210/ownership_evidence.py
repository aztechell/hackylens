"""Bind physical ownership trials to a flash readback and the release ELF."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from conformance.adapters.k210 import ownership_build, plane_claims
from conformance.oracle import resource_ownership as oracle
from conformance.runner.run import ROOT, digest, read_json


FIXTURE = ROOT / "conformance/fixtures/resource_ownership.json"


def attach(records: Path, installation: Path, bundle: Path) -> None:
    path = bundle / "progressive-manifest.json"
    manifest = read_json(path)
    target = manifest["target"]
    case = read_json(FIXTURE)
    board = target["board"]
    traces = bundle / "traces"
    meta = read_json(records / "image.json")
    event = read_json(records / "ownership-installed.json")
    preflight = read_json(records / "ownership-ram.json")
    build = read_json(records / ownership_build.BUILD)
    flash = read_json(installation / "installation.json")
    receipt = installation / flash["readback_record"]
    check = read_json(receipt)
    readback = receipt.with_suffix(".bin").read_bytes()
    image, elf = Path(meta["image"]), Path(meta["elf"])
    diagnostic = (records / ownership_build.IMAGE).read_bytes()
    if (not build == preflight["build"] == event["build"] or board != meta["board"] or board != flash["board"]
            or not meta["revision"] == manifest["implementation_revision"]
            or not sha256(elf.read_bytes()).hexdigest() == build["release_elf_sha256"]
            or not sha256(image.read_bytes()).hexdigest() == build["image_sha256"] == flash["installed_sha256"]
            or sha256(diagnostic).hexdigest() != build["diagnostic_sha256"]
            or not check["matches"] or not check["outside_unchanged"] or not flash["outside_unchanged"]
            or flash["readback_sha256"] != sha256(receipt.read_bytes()).hexdigest()
            or check["boot_region_sha256"] != sha256(readback).hexdigest()
            or readback[5:5 + image.stat().st_size] != image.read_bytes()
            or not preflight["original"] == event["original"] == flash["files_before"] == flash["files_after"]
            == check["files_after"] == read_json(records / "after.json")["files"]):
        raise ValueError("device, instrument, installation or final inventory differs from the declared release")
    symbols, sites = plane_claims.linked_sites(elf, oracle.routes(board, include_addresses=True))
    event.update(revision=meta["revision"], image_sha256=meta["image_sha256"], symbols=symbols, sites=sites,
                 adapter_sha256=digest(Path(__file__)), routes_sha256=digest(oracle.ROUTES),
                 paired={name: digest(traces / f"{name}.jsonl") for name in oracle.paired_traces(case, board)},
                 boot={key: check[key] for key in ("board", "image_sha256", "payload_sha256", "restored_state",
                                                   "files_after", "outside_unchanged")})
    event["boot"]["io_mode"] = readback[0]
    if any(manifest["traces_sha256"].get(name) != value for name, value in event["paired"].items()):
        raise ValueError("previous observations changed")
    trace = traces / (case["id"] + ".jsonl")
    raw = traces / "k210-ownership.bin"
    if "resource_ownership" in target or trace.exists() or raw.exists():
        raise FileExistsError("ownership evidence already present")
    target["resource_ownership"] = oracle.domain(case, board)
    for fixture in (FIXTURE, oracle.ROUTES):
        manifest["fixtures_sha256"][fixture.stem] = digest(fixture)
    raw.write_bytes(diagnostic)
    trace.write_text(json.dumps(event) + "\n", encoding="utf-8", newline="\n")
    manifest["traces_sha256"][case["id"]] = digest(trace)
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("installation", type=Path)
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    attach(args.records, args.installation, args.bundle)
