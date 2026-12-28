"""Exercise both installed routes on Display and Time and a separate native-only control."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import base64
import json
from pathlib import Path
import secrets
import time
import zlib

from conformance.adapters.k210.diagnostic import binary_digest, load_ram
from conformance.adapters.k210.dual_execution import linked_identity, run_edit
from conformance.adapters.k210.launcher_probe import ACTIVE, BOARDS, files, restore, session, write_json
from conformance.runner.run import ROOT, digest, read_json
from tools import check_firmware_symbols

import hkflash
from sky_glide_bench import command, send


FIXTURE = ROOT / "conformance/fixtures/display_dual_execution.json"


def identify(records: Path, manifest: dict, full: dict, native: dict, fixture: dict) -> dict:
    target = manifest["target"]
    image = Path(full["image"])
    flash = (records / "flash.log").read_text(encoding="utf-8-sig")
    if (full["board"] not in BOARDS or native["board"] != full["board"]
            or any(full[key] != target[key] for key in ("board", "image_sha256", "firmware_source_diff_sha256"))
            or full["revision"] != manifest["implementation_revision"]
            or binary_digest(image) != full["image_sha256"] or image.name not in flash or "[OK] flash complete" not in flash
            or native["registry"]["firmware_image_sha256"] != native["image_sha256"]):
        raise ValueError("Display execution and the installed image do not share a target")
    build = linked_identity(records, fixture, full)
    symbols = check_firmware_symbols.read_symbols(Path(native["elf"]))
    required = set(fixture["native_symbols"] + fixture["script_symbols"])
    if set(build["symbols"]) != required or required & symbols != set(fixture["native_symbols"]):
        raise ValueError("missing Display/Time entry points or interpreter bindings in the native-only control")
    return {**build, "workload": fixture["native_app"], "native_only_elf_sha256": native["registry"]["elf_sha256"],
            "native_only_entries": sorted(required & symbols),
            "native_only_registry_ids": [app["id"] for app in native["registry"]["entries"]]}


def line(link, prefix: bytes) -> str:
    until = time.monotonic() + 6
    while time.monotonic() < until:
        try:
            data = hkflash.read_serial_line(link, timeout=1)
        except TimeoutError:
            continue
        if data.startswith(prefix):
            return data.decode("ascii")
    raise TimeoutError(f"missing {prefix!r} response")


def observe(port: str, app: str) -> dict:
    menu = r"\[SHELL\] screen MENU .*"
    with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.08) as link:
        command(link, "HKMENU", menu)
        try:
            launch = command(link, "HKAPP " + app, "HKAPP OK")[-1]
            time.sleep(0.5)
            send(link, "HKSHOT")
            header = line(link, b"HKSHOT BEGIN ")
            size = int(header.split()[5])
            if not 54 < size <= 320 * 240 * 3 + 54:
                raise ValueError("invalid screen buffer size")
            data = hkflash.read_exact(link, size, timeout=45, label="Sky Glide BMP", progress_prefix="[SHOT]")
            footer = line(link, b"HKSHOT END ")
        finally:
            stopped = command(link, "HKMENU", menu)[-1]
    return {"app": app, "launch": launch, "header": header, "footer": footer, "stopped": stopped,
            "bmp_zlib": base64.b64encode(zlib.compress(data)).decode("ascii")}


def collect(records: Path, bundle: Path, port: str) -> None:
    fixture = read_json(FIXTURE)
    full = read_json(records / "image.json")
    native = read_json(records / "native-only.json")
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    trace = bundle / "traces" / f"{fixture['id']}.jsonl"
    if trace.exists() or "dual_execution" in manifest["target"]:
        raise FileExistsError("a dual execution route has already been recorded")
    identity = identify(records, manifest, full, native, fixture)
    version = read_json(Path(full["image"]).with_suffix(".json"))["firmware_version"]
    board, app = full["board"], fixture["native_app"]
    name = f"q28dual_{secrets.token_hex(4)}.py"
    with session(port, board, version) as (client, hello):
        original = files(client)
        baseline = asdict(client.status())
    if name in original or baseline["runtime_state"] in ACTIVE:
        raise RuntimeError("the device is occupied")
    events = [{"event": "dual_execution_context", "board": board, "hello": hello, **identity,
               "fixture_sha256": digest(FIXTURE), "status": baseline}]
    try:
        with session(port, board, version) as (client, _):
            for side in fixture["sides"]:
                source = fixture["source_template"].replace("@SIDE@", str(side)).encode("ascii")
                events.append(run_edit(client, name, source, side, service="display"))
            client.delete(name)
        events.append({"event": "installed_display", "image_sha256": full["image_sha256"], **observe(port, app)})
        load_ram(port, board, Path(native["image"]), records / "native-display-ram.log")
        events.append({"event": "native_only_display", "image_sha256": native["image_sha256"], **observe(port, app)})
    finally:
        try:
            restore(port, board)
            with session(port, board, version) as (client, hello):
                if any(entry.name == name for entry in client.list_files()):
                    client.delete(name)
                events.append({"event": "dual_execution_restored", "hello": hello, "status": asdict(client.status()),
                               "userfs_restored": files(client) == original})
        finally:
            write_json(records / f"{name[:-3]}-observations.json", {"events": events})
    with trace.open("x", encoding="utf-8", newline="\n") as output:
        output.writelines(json.dumps(event) + "\n" for event in events)
    manifest["target"]["dual_execution"] = identity
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
    manifest["traces_sha256"][fixture["id"]] = digest(trace)
    write_json(manifest_path, manifest)
    if not events[-1]["userfs_restored"]:
        raise RuntimeError("the user file inventory changed")
    print(f"{board}: captured edited Display programs and two native LCD shadow frames", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("bundle", type=Path)
    parser.add_argument("--port", required=True)
    args = parser.parse_args()
    collect(args.records, args.bundle, args.port)
