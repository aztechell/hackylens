"""Build and run the physical launcher persistence fixture on K210."""

from __future__ import annotations

import argparse
from contextlib import contextmanager, suppress
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import re
import secrets
import sys
import time

from conformance.adapters.k210.diagnostic import binary_digest, build_diagnostic, load_ram, patch_text
from conformance.runner.run import ROOT, digest, read_json

sys.path.insert(0, str(ROOT / "tools"))
import app_composition
import hkflash
from hmpy_client import HmpyClient, HmpyClientError, open_serial_transport
from hmpy_protocol import MessageType, ProtocolDecodeError
from sky_glide_bench import command


PROBE = Path(__file__).with_name("launcher_probe.c")
LAUNCHER = ROOT / "conformance/fixtures/launcher_persistence.json"
BOARDS = ("huskylens-sen0305", "sipeed-maix-cube")
DIAGNOSTIC_SUFFIX = "-q03-launcher"
TERMINAL = {0, 4, 5}
ACTIVE = {1, 2, 3}
# A single READ spans multiple 512-byte responses. Bound its duration and
# memory use even when the file reaches the HMPY maximum of 256 KiB.
INVENTORY_READ_SIZE = 16 * 1024


def write_json(path: Path, record: dict) -> None:
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")


def build(records: Path) -> None:
    source = "firmware/src/controllers/debug_controller.c"

    def instrument(stage: Path) -> None:
        marker = "void debug_uart_handle_command(const char *cmd)\n{"
        patch_text(stage / source, marker, PROBE.read_text(encoding="utf-8") + "\n" + marker
                   + "\n    if(launcher_probe(cmd))\n        return;")

    provenance = build_diagnostic(records, "launcher-probe.bin", (source,), instrument, DIAGNOSTIC_SUFFIX)
    write_json(records / "launcher-build.json", {**provenance, "probe_source_sha256": digest(PROBE),
               "changes": ["launcher observations through debug UART", "diagnostic version and startup"]})


def open_device(link, board: str, version: str):
    client = HmpyClient(link, timeout=5, connect_timeout=12)
    client.open()
    try:
        actual = client.hello()
        if (actual.board, actual.firmware_version, actual.filesystem_state) != (board, version, 5):
            raise ValueError(f"unexpected target or filesystem: {actual}")
        return client, asdict(actual)
    except BaseException:
        client.close()
        raise


@contextmanager
def session(port: str, board: str, version: str):
    with open_serial_transport(hkflash.require_serial(), port, 115200, timeout=0.07, write_timeout=5) as link:
        client, hello = open_device(link, board, version)
        try:
            yield client, hello
        except BaseException:
            with suppress(HmpyClientError, ProtocolDecodeError):
                client.close()
            raise
        else:
            client.close()


def files(client: HmpyClient) -> dict:
    result = {}
    for entry in client.list_files():
        stat = client.stat(entry.name)
        if stat.size != entry.size:
            raise ValueError(f"USERFS file length changed during inventory: {entry.name}")
        fingerprint = hashlib.sha256()
        for offset in range(0, entry.size, INVENTORY_READ_SIZE):
            length = min(INVENTORY_READ_SIZE, entry.size - offset)
            chunk = client.read_file(entry.name, offset=offset, length=length)
            if len(chunk) != length:
                raise ValueError(f"USERFS read ended during inventory: {entry.name}")
            fingerprint.update(chunk)
        result[entry.name] = {"bytes": entry.size, "startup": stat.startup, "sha256": fingerprint.hexdigest()}
    return result


def inventory(link, phase: str) -> dict:
    lines = command(link, "Q03MENU", r"Q03MENU END \d+ \d+ \d+")
    total, pins, presentation = map(int, lines[-1].split()[2:])
    return {"event": "launcher_inventory", "phase": phase, "total": total,
            "pin_capacity": pins, "presentation_capacity": presentation,
            "stored": [line[10:] for line in lines if line.startswith("Q03STORED ")],
            "native": [line[7:] for line in lines if line.startswith("Q03APP ")],
            "visible": [line[11:] for line in lines if line.startswith("Q03VISIBLE ")]}


def run_result(client: HmpyClient, previous_run: int, marker: str, *, timeout: float = 5) -> tuple[str, str]:
    deadline = time.monotonic() + timeout
    output = ""
    while time.monotonic() < deadline:
        client.poll(0.1)
        status = client.status()
        if status.run_id == previous_run:
            continue
        output = b"".join(event.data for event in client.events if
                          event.run_id == status.run_id and event.type == MessageType.STDOUT).decode(
                              "utf-8", errors="replace")
        if status.runtime_state in TERMINAL and (marker in output or status.exit_reason != 1):
            return "complete" if status.exit_reason == 1 else str(status.exit_reason), output
    return "unobserved", output


def snapshot_pins(port: str, board: str, version: str, fixture: dict,
                  events: list[dict], temporary_files: set[str]) -> None:
    nonce = "q03_" + secrets.token_hex(3)
    with open_serial_transport(hkflash.require_serial(), port, 115200, timeout=0.07, write_timeout=5) as link:
        command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
        initial = inventory(link, "initial")
        events.append(initial)
        count = initial["pin_capacity"] - len(initial["stored"]) + 1
        if count < 2:
            raise RuntimeError("at least one unused launcher pin is required for a test script")
        names = [f"{nonce}_{index}.py" for index in range(count)]
        expected = {name: fixture["launch_marker_prefix"] + name for name in names}
        client = HmpyClient(link, timeout=5)
        try:
            client.open()
            hello = client.hello()
            if (hello.board, hello.firmware_version) != (board, version):
                raise ValueError("diagnostic board or version changed")
            existing = {entry.name for entry in client.list_files()}
            for name in names:
                if name in existing:
                    raise RuntimeError(f"temporary launcher filename already exists: {name}")
                client.upload(name, f'print("{expected[name]}")\n'.encode("ascii"))
                temporary_files.add(name)
        finally:
            client.close()
        for name in names:
            line = command(link, f"Q03PIN {name}", rf"Q03PIN {re.escape(name)} \d+")[-1]
            result = int(line.split()[-1])
            events.append({"event": "launcher_pin", "name": name,
                           "result": {0: "ok", 9: "capacity"}.get(result, str(result))})
        events.append(inventory(link, "full"))
        line = command(link, "Q03RELOAD", r"Q03RELOAD \d+ \d+")[-1]
        unmount, mount = map(int, line.split()[1:])
        events.append({"event": "launcher_reload", "unmount": unmount, "mount": mount})
        events.append(inventory(link, "reloaded"))

        for name in names[:-1]:
            command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
            client = HmpyClient(link, timeout=5)
            client.open()
            previous = client.status().run_id
            client.close()
            line = command(link, f"Q03OPEN {name}", rf"Q03OPEN {re.escape(name)} \d+")[-1]
            opened = int(line.split()[-1])
            exit_reason, stdout = "not-opened", ""
            if opened:
                client.open()
                try:
                    exit_reason, stdout = run_result(client, previous, expected[name])
                finally:
                    client.close()
            events.append({"event": "launcher_run", "name": name, "opened": opened,
                           "exit_reason": exit_reason, "stdout": stdout})

        command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
        client = HmpyClient(link, timeout=5)
        client.open()
        try:
            for entry in client.list_files():
                if entry.name in temporary_files:
                    client.delete(entry.name)
        finally:
            client.close()
        events.append(inventory(link, "cleaned"))


def restore(port: str, board: str) -> None:
    with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200) as link:
        if board == BOARDS[0]:
            hkflash.reset_to_boot_uploader(link, pulse=0.1)
        else:
            hkflash.reset_to_boot_sipeed_goe(link)
        time.sleep(4)


def dimensions(records: Path) -> dict:
    composition = read_json(records / "composition.json")
    apps = app_composition.load_model()["apps"]
    disabled = set(composition["disabled_apps"])
    return {"builtin_ids": sorted(app["id"] for app in apps if app["menu"]["visible"]
                                   and app["id"] not in disabled),
            "pin_capacity": 8, "presentation_capacity": 28}


def collect(records: Path, bundle: Path, port: str) -> None:
    identity = read_json(records / "image.json")
    board = identity["board"]
    if board not in BOARDS:
        raise ValueError("invalid board for the K210 launcher fixture")
    image = Path(identity["image"])
    diagnostic = records / "launcher-probe.bin"
    diagnostic_info = read_json(records / "launcher-build.json")
    image_sha = binary_digest(image)
    probe_sha = binary_digest(diagnostic)
    if (image_sha != identity["image_sha256"] or image_sha != diagnostic_info["image_sha256"]
            or probe_sha != diagnostic_info["diagnostic_sha256"]):
        raise ValueError("diagnostic and installed artifacts have different provenance")
    flash = (records / "flash.log").read_text(encoding="utf-8-sig")
    if image.name not in flash or "[OK] flash complete" not in flash:
        raise ValueError("installation log must name the target artifact and show a successful flash")
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    if manifest["implementation_revision"] != identity["revision"]:
        raise ValueError("the host and target artifact source revisions differ")
    target_identity = {"board": board, "image_sha256": image_sha, "environment": "physical-device",
                       "firmware_source_diff_sha256": identity["firmware_source_diff_sha256"]}
    target = manifest.get("target")
    if target is not None and (any(target.get(key) != value for key, value in target_identity.items())
                               or "Launcher pinning" not in target["extensions"]):
        raise ValueError("the launcher evidence must extend the same declared target")
    fixture = read_json(LAUNCHER)
    version = read_json(image.with_suffix(".json"))["firmware_version"]
    temporary_files: set[str] = set()
    events = [{"event": "launcher_context", "board": board, "image_sha256": image_sha,
               "diagnostic_sha256": probe_sha}]
    with session(port, board, version) as (client, hello):
        original = files(client)
    write_json(records / "launcher-before.json", {"hello": hello, "files": original})
    try:
        load_ram(port, board, diagnostic, records / "launcher-ram-load.log")
        snapshot_pins(port, board, version + DIAGNOSTIC_SUFFIX, fixture, events, temporary_files)
    finally:
        restore(port, board)
        with session(port, board, version) as (client, hello):
            for entry in client.list_files():
                if entry.name in temporary_files:
                    client.delete(entry.name)
            final = files(client)
        write_json(records / "launcher-after.json", {"hello": hello, "files": final})
        if final != original:
            raise RuntimeError("installed firmware did not retain the same USERFS files and selection")
    trace = bundle / "traces" / f"{fixture['id']}.jsonl"
    trace.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8", newline="\n")
    if target is None:
        target = {**target_identity, "extensions": ["Recovery", "Launcher pinning"]}
        manifest["target"] = target
        manifest["configuration"] = f"{board} {version} full release configuration"
    target["launcher"] = {**dimensions(records), "diagnostic_sha256": probe_sha}
    manifest["fixtures_sha256"][LAUNCHER.stem] = digest(LAUNCHER)
    manifest["traces_sha256"][fixture["id"]] = digest(trace)
    write_json(manifest_path, manifest)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path, help="directory with the full build identity")
    parser.add_argument("--bundle", type=Path, help="existing host conformance bundle to extend")
    parser.add_argument("--port", help="runtime UART for collection")
    args = parser.parse_args()
    if args.bundle is None and args.port is None:
        build(args.records)
    elif args.bundle is not None and args.port:
        collect(args.records, args.bundle, args.port)
    else:
        parser.error("supply both --bundle and --port to collect")


if __name__ == "__main__":
    main()
