"""Observe edited MicroPython and native Camera in the same installed K210 image."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re
import secrets
import time

from conformance.adapters.k210.diagnostic import binary_digest
from conformance.adapters.k210.launcher_probe import ACTIVE, BOARDS, files, open_device, restore, session, write_json
from conformance.adapters.k210.native_only import observe_camera
from conformance.runner.run import ROOT, digest, read_json
from tools import build_firmware, check_firmware_symbols

import hkflash
from hmpy_protocol import MessageType
from sky_glide_bench import command


FIXTURE = ROOT / "conformance/fixtures/dual_execution.json"


def linked_identity(records: Path, fixture: dict, full: dict) -> dict:
    image = Path(full["image"])
    native = read_json(records / "native-only.json")
    registry = read_json(records / "registry-elf.json")
    elf = Path(full["elf"])
    if (binary_digest(elf) != registry["elf_sha256"] or registry["firmware_image_sha256"] != full["image_sha256"]
            or binary_digest(image.with_suffix(".attestation.json")) != registry["attestation_sha256"]
            or native["full_image_sha256"] != full["image_sha256"] or native["revision"] != full["revision"]
            or native["firmware_source_diff_sha256"] != full["firmware_source_diff_sha256"]
            or binary_digest(Path(native["image"])) != native["image_sha256"]
            or binary_digest(Path(native["elf"])) != native["registry"]["elf_sha256"]):
        raise ValueError("the ELF inspections and native-only control do not match the identified images")
    symbols = check_firmware_symbols.read_symbols(elf)
    required = set(fixture["native_symbols"]) | set(fixture["script_symbols"])
    sdk_header = build_firmware.find_sdk() / "src" / elf.name / "sdk/include/hackylens/app.h"
    defines = dict(re.findall(r"^#define HK_APP_SDK_VERSION_(MAJOR|MINOR|PATCH) (\d+)U", sdk_header.read_text(), re.M))
    return {"image_sha256": full["image_sha256"], "elf_sha256": registry["elf_sha256"],
            "app_sdk_version": [int(defines[part]) for part in ("MAJOR", "MINOR", "PATCH")],
            "symbols": sorted(symbols & required), "native_registry_ids": [entry["id"] for entry in registry["entries"]],
            "native_only_sha256": native["image_sha256"], "native_only_symbols": native["interpreter_symbols"]}


def build_identity(records: Path, fixture: dict, full: dict) -> dict:
    identity = linked_identity(records, fixture, full)
    native_camera = read_json(records / "native-only-camera.json")
    if native_camera["native_image_sha256"] != identity["native_only_sha256"]:
        raise ValueError("the native Camera control does not match the identified image")
    return {**identity, "native_only_camera": native_camera}


def run_edit(client, name: str, source: bytes, side: int, *, service: str = "camera") -> dict:
    client.upload(name, source)
    device_hash = hashlib.sha256(client.read_file(name)).hexdigest()
    run_id = client.run(name, time_limit_ms=6000)
    until = time.monotonic() + 7
    while time.monotonic() < until:
        client.poll(0.1)
        status = client.status()
        stdout = b"".join(item.data for item in client.events
                          if item.run_id == run_id and item.type == MessageType.STDOUT).decode("ascii", errors="replace")
        if status.run_id == run_id and status.runtime_state not in ACTIVE:
            if f"PPA {service.upper()} " in stdout or status.exit_reason != 1:
                return {"event": f"{service}_script_run", "script": name, "roi_side": side, "source_sha256": device_hash,
                        "run_id": run_id, "status": asdict(status), "stdout": stdout}
    raise TimeoutError("missing output or completion for the edited program")


def collect(records: Path, bundle: Path, port: str) -> None:
    fixture = read_json(FIXTURE)
    full = read_json(records / "image.json")
    board = full["board"]
    image = Path(full["image"])
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    target = manifest["target"]
    flash = (records / "flash.log").read_text(encoding="utf-8-sig")
    if (board not in BOARDS or board != target["board"] or full["revision"] != manifest["implementation_revision"]
            or full["firmware_source_diff_sha256"] != target["firmware_source_diff_sha256"]
            or binary_digest(image) != full["image_sha256"] or full["image_sha256"] != target["image_sha256"]
            or image.name not in flash or "[OK] flash complete" not in flash):
        raise ValueError("installed Camera image and target manifest provenance differ")
    trace = bundle / "traces" / f"{fixture['id']}.jsonl"
    if trace.exists():
        raise FileExistsError(trace)
    identity = build_identity(records, fixture, full)
    version = read_json(image.with_suffix(".json"))["firmware_version"]
    name = f"q03dual_{secrets.token_hex(4)}.py"
    with session(port, board, version) as (client, hello):
        original = files(client)
        baseline = asdict(client.status())
    if name in original:
        raise ValueError("temporary program name already exists")
    if baseline["runtime_state"] in ACTIVE and (baseline["run_id"] != 1 or baseline["deadline_us"]):
        raise RuntimeError("a manually started job is already running on the full image")
    events = [{"event": "dual_execution_context", "board": board, "hello": hello, **identity,
               "fixture_sha256": digest(FIXTURE), "status": baseline}]
    try:
        with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.08) as link:
            client, _ = open_device(link, board, version)
            try:
                if baseline["runtime_state"] in ACTIVE:
                    client.stop()
                    until = time.monotonic() + 3
                    while client.status().runtime_state in ACTIVE:
                        if time.monotonic() >= until:
                            raise TimeoutError("original autostart program did not stop")
                for side in fixture["roi_sides"]:
                    source = fixture["source_template"].replace("@SIDE@", str(side)).encode("ascii")
                    events.append(run_edit(client, name, source, side))
                client.delete(name)
            finally:
                client.close()
            events.append({"event": "camera_native_run", "app": fixture["native_app"], **observe_camera(link)})
    finally:
        try:
            restore(port, board)
            with session(port, board, version) as (client, hello):
                if any(entry.name == name for entry in client.list_files()):
                    client.delete(name)
                events.append({"event": "dual_execution_restored", "hello": hello, "status": asdict(client.status()),
                               "userfs_restored": files(client) == original})
        finally:
            write_json(records / "dual-execution-observations.json", {"events": events})

    with trace.open("x", encoding="utf-8", newline="\n") as output:
        output.writelines(json.dumps(event) + "\n" for event in events)
    target["dual_execution"] = identity
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
    manifest["traces_sha256"][fixture["id"]] = digest(trace)
    write_json(manifest_path, manifest)
    print(f"{board}: edited MicroPython and native Camera traces recorded", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--port", required=True)
    args = parser.parse_args()
    collect(args.records, args.bundle, args.port)


if __name__ == "__main__":
    main()
