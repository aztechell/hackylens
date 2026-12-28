"""Collect a retry and a forced retirement in one isolated RAM boot, then verify recovery."""
from pathlib import Path

from conformance.adapters.k210 import safe_reuse_build as build
from conformance.adapters.k210.admission_collect import inventory
from conformance.adapters.k210.diagnostic import binary_digest, load_ram
from conformance.adapters.k210.external_link_authority import serial_info
from conformance.adapters.k210.launcher_probe import ACTIVE, restore, session, write_json
from conformance.runner.run import digest, read_json
import hkflash
from sky_glide_bench import command


def collect(records: Path, port: str, mode: str, attempt: str) -> None:
    if mode not in ("uart", "target") or not attempt.isalnum():
        raise ValueError("invalid protocol or attempt")
    path = records / f"safe-reuse-{mode}-{attempt}.json"
    if path.exists():
        raise FileExistsError(path)
    identity = read_json(records / "image.json")
    board = identity["board"]
    proof = read_json(records / build.BUILD)
    image = Path(identity["image"])
    attestation = read_json(image.with_suffix(".attestation.json"))
    version = attestation["firmware_version"]
    if (board != proof["board"] or attestation["board_id"] != board
            or not proof["image_sha256"] == identity["image_sha256"] == binary_digest(image) == attestation["image"]["sha256"]
            or proof["release_elf_sha256"] != binary_digest(Path(identity["elf"]))
            or proof["source_diff_sha256"] != identity["firmware_source_diff_sha256"]
            or proof["diagnostic_sha256"] != binary_digest(records / build.IMAGE)
            or proof["fixture_sha256"] != digest(build.FIXTURE)
            or proof["inputs"] != {f: digest(build.HERE / f) for f in build.INPUTS}):
        raise ValueError("unexpected release or diagnostic")
    event = {"mode": mode, "build": proof, "collector_sha256": digest(Path(__file__))}
    with session(port, board, version) as (client, event["before"]):
        if client.status().runtime_state in ACTIVE:
            raise RuntimeError("device occupied")
        event["original"] = inventory(client)
    if event["original"] != read_json(records / "after.json")["files"]:
        raise RuntimeError("USERFS differs from preceding qualification")
    event["link_before"] = serial_info(port)
    print(board, mode, "inventory", event["original"], event["link_before"], flush=True)
    try:
        load_ram(port, board, records / build.IMAGE, path.with_suffix(".log"))
        with session(port, board, version + build.SUFFIX) as (_, event["diagnostic"]):
            pass
        with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.07) as link:
            for phase, suffix in (("retry", "R"), ("forced", "F")):
                verb = ("Q11U" if mode == "uart" else "Q11I") + suffix
                lines = command(link, verb, verb + r"(?: \d+){3}")
                event[phase] = [line for line in lines if line.startswith("Q11")]
                print(board, mode, phase, event[phase], flush=True)
    finally:
        try:
            restore(port, board)
            with session(port, board, version) as (client, event["after"]):
                event["final"] = inventory(client)
                event["idle"] = client.status().runtime_state
            event["link_after"] = serial_info(port)
        finally:
            write_json(path, event)
    if event["final"] != event["original"] or event["idle"] != 0 or event["link_before"] != event["link_after"]:
        raise RuntimeError("startup, connector mode or USERFS changed")
    print(board, mode, "restored", event["final"], event["link_after"], flush=True)
