"""Observe physical DVP retirement and buffer reuse on an identified K210 build."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from conformance.adapters.k210.diagnostic import binary_digest, build_diagnostic, load_ram, patch_text
from conformance.adapters.k210.launcher_probe import ACTIVE, files, restore, session, write_json
from conformance.runner.run import ROOT, digest, read_json

import hkflash
from sky_glide_bench import command, lines_until, send


FIXTURE = ROOT / "conformance/fixtures/dvp_retirement.json"
PROBE = Path(__file__).with_name("dvp_retirement_probe.c")
STREAM = "firmware/src/drivers/camera_stream.c"
DEBUG = "firmware/src/controllers/debug_controller.c"
IMAGE = "dvp-retirement.bin"
BUILD_REPORT = "dvp-retirement-build.json"
SUFFIX = "-q03-dvp-retirement"


def instrument(stage: Path) -> None:
    with (stage / STREAM).open("a", encoding="utf-8", newline="\n") as source:
        source.write(PROBE.read_text(encoding="utf-8"))
    marker = "void debug_uart_handle_command(const char *cmd)\n{"
    patch_text(stage / DEBUG, marker, "extern void q03_dvp_run(void);\nextern void q03_planar_run(void);\n\n" + marker +
               '\n    if(strcmp(cmd, "Q03DVP") == 0)\n    {\n        q03_dvp_run();\n        return;\n    }'
               '\n    if(strcmp(cmd, "Q03PLANAR") == 0)\n    {\n        q03_planar_run();\n        return;\n    }')


def build(records: Path) -> None:
    provenance = build_diagnostic(records, IMAGE, (STREAM, DEBUG), instrument, SUFFIX)
    write_json(records / BUILD_REPORT, {**provenance, "probe_sha256": digest(PROBE),
                                        "collector_sha256": digest(Path(__file__))})


def collect(records: Path, bundle: Path, port: str) -> None:
    identity = read_json(records / "image.json")
    image = Path(identity["image"])
    attestation = read_json(image.with_suffix(".attestation.json"))
    provenance = read_json(records / BUILD_REPORT)
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    target = manifest["target"]
    fields = ("board", "image_sha256", "firmware_source_diff_sha256")
    if (any(identity[field] != target[field] for field in fields)
            or identity["revision"] != manifest["implementation_revision"]
            or attestation["board_id"] != identity["board"]
            or attestation["image"]["sha256"] != identity["image_sha256"]
            or binary_digest(image) != provenance["image_sha256"]
            or provenance["image_sha256"] != identity["image_sha256"]
            or binary_digest(Path(identity["elf"])) != provenance["release_elf_sha256"]
            or binary_digest(records / IMAGE) != provenance["diagnostic_sha256"]
            or digest(PROBE) != provenance["probe_sha256"]
            or digest(Path(__file__)) != provenance["collector_sha256"]):
        raise ValueError("the physical DVP probe does not match the identified image and inputs")
    board = identity["board"]
    version = attestation["firmware_version"]
    fixture = read_json(FIXTURE)
    event = {"event": "dvp_retirement", **{field: identity[field] for field in fields}, **provenance,
             "fixture_sha256": digest(FIXTURE), "lines": []}
    with session(port, board, version) as (client, _):
        original = files(client)
        state = client.status()
        if state.runtime_state in ACTIVE and (state.run_id != 1 or state.deadline_us):
            raise RuntimeError("a manually started program is active")
    try:
        load_ram(port, board, records / IMAGE, records / "dvp-retirement-ram.log")
        with session(port, board, version + SUFFIX) as (_, event["hello"]):
            pass
        with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.1) as link:
            command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
            if board in fixture["planar_boards"]:
                send(link, "Q03PLANAR")
                lines_until(link, r"Q03PLANAR terminal=\d+", timeout=15, capture=event["lines"])
            send(link, "Q03DVP")
            lines_until(link, r"Q03DVP result=\d+", timeout=15, capture=event["lines"])
    finally:
        try:
            restore(port, board)
            with session(port, board, version) as (client, _):
                event["userfs_restored"] = files(client) == original
        finally:
            write_json(records / "dvp-retirement-hardware.json", event)
    trace = bundle / "traces" / f"{fixture['id']}.jsonl"
    trace.write_text(json.dumps(event) + "\n", encoding="utf-8", newline="\n")
    target["dvp_retirement"] = provenance
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
    manifest["traces_sha256"][fixture["id"]] = digest(trace)
    write_json(manifest_path, manifest)
    print(f"{board}: recorded physical DVP retirement and successor buffer observations", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--port")
    args = parser.parse_args()
    if args.bundle is None and args.port is None:
        build(args.records)
    elif args.bundle is not None and args.port:
        collect(args.records, args.bundle, args.port)
    else:
        parser.error("supply both --bundle and --port to collect")


if __name__ == "__main__":
    main()
