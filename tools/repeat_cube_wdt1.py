"""Capture the WDT1 fault-injection experiment and restore the installed Cube image."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
import time

from board_contract import load_board
from firmware_attestation import read_and_validate
from firmware_sidecar import read_and_validate as validate_sidecar
import hkflash
from hmpy_client import HmpyClient, open_serial_transport
from hmpy_protocol import MessageType


ROOT = Path(__file__).resolve().parents[1]
BOARD = "sipeed-maix-cube"
FIXTURE = "hka-wdt-fi.py"
SOURCE = b'print("WDT_READY")\nwhile True:\n    pass\n'
MICROPYTHON_AUTOSTART = 10
BOOTS = b"[BOOT] HackyLens "
SUPPRESSED = b"[BOOT] MicroPython autostart suppressed after WDT1 reset"


def write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8", newline="\n")


@contextmanager
def session(port: str):
    serial = hkflash.require_serial()
    with open_serial_transport(serial, port, 115200, timeout=0.06, write_timeout=5) as link:
        client = HmpyClient(link)
        client.open(timeout=8)
        try:
            yield client
        finally:
            client.close()


def contents(client: HmpyClient, name: str, size: int) -> bytes:
    return b"".join(client.read_file(name, offset, min(192, size - offset))
                    for offset in range(0, size, 192))


def snapshot(client: HmpyClient, expected_version: str) -> dict:
    hello = client.hello()
    if hello.board != BOARD or hello.firmware_version != expected_version:
        raise RuntimeError(f"unexpected device {hello.board} {hello.firmware_version}")
    files = {}
    for entry in client.list_files():
        info = client.stat(entry.name)
        data = contents(client, entry.name, info.size)
        if len(data) != info.size or info.size != entry.size:
            raise RuntimeError(f"inconsistent file size for {entry.name}")
        files[entry.name] = {"bytes": len(data), "sha256": sha256(data).hexdigest(), "startup": info.startup}
    return {"hello": asdict(hello), "status": asdict(client.status()), "files": files}


def autostart(port: str, value: int | None = None) -> int:
    command = "HKWDTSTART" if value is None else f"HKWDTSTART {value}"
    serial = hkflash.require_serial()
    with hkflash.open_runtime_serial(serial, port, 115200, timeout=0.1) as link:
        request = f"\n{command}\n".encode("ascii")
        response = bytearray()
        retry_at = 0.0
        end = time.monotonic() + 7
        while time.monotonic() < end:
            if time.monotonic() >= retry_at:
                link.write(request)
                link.flush()
                retry_at = time.monotonic() + 0.75
            response.extend(link.read(256))
            if match := re.search(rb"HKWDTSTART (\d+)\r?\n", response):
                answer = int(match[1])
                if value is not None and value != answer:
                    raise RuntimeError(f"{command} returned {answer}")
                return answer
            if b"HKWDTSTART ERROR" in response or b"HKWDTSTART SAVE ERROR" in response:
                raise RuntimeError(response.decode("ascii", "replace"))
    raise TimeoutError(f"{command} did not return the persisted autostart ID: {bytes(response[-240:])!r}")


def trigger(port: str, version: str, output: Path) -> dict:
    serial = hkflash.require_serial()
    with open_serial_transport(serial, port, 115200, timeout=0.04, write_timeout=5) as link, \
            (output / "wdt-reboot.log").open("x", encoding="utf-8", buffering=1) as log:
        started = time.monotonic()
        stdout = {}

        def note(text):
            log.write(f"+{time.monotonic() - started:.6f}s {text}\n")

        def on_event(event):
            if event.type == MessageType.STDOUT:
                stdout.setdefault(event.run_id, bytearray()).extend(event.data)
                note(f"STDOUT run={event.run_id} {event.data!r}")
            if event.type == MessageType.STATE:
                note(f"STATE run={event.run_id} state={event.state} exit={event.exit_reason}")

        client = HmpyClient(link, event_handler=on_event)
        client.open(timeout=8)
        hello = client.hello()
        if hello.board != BOARD or hello.firmware_version != version or hello.boot_flags:
            raise RuntimeError("the trigger requires a normal boot of the diagnostic image")
        note(f"HELLO {hello.board} {hello.firmware_version} boot_flags=0 DTR/RTS deasserted")
        run_id = client.run(FIXTURE, 30000)
        note(f"RUN acknowledged run={run_id}")
        ready_deadline = time.monotonic() + 6
        while b"WDT_READY" not in stdout.get(run_id, b""):
            if time.monotonic() >= ready_deadline:
                raise TimeoutError("WDT_READY was missing before STOP")
            client.poll(0.15)
        stop_start = time.monotonic()
        client.stop()
        note("STOP acknowledged; passively observing the same UART connection")
        captured = bytearray()
        boot_us = None
        with (output / "reboot-uart.bin").open("xb") as raw:
            while time.monotonic() < stop_start + 16:
                block = link.read(256)
                raw.write(block)
                captured.extend(block)
                if block:
                    note(f"RX {block!r}")
                elapsed_us = round((time.monotonic() - stop_start) * 1_000_000)
                if boot_us is None and BOOTS in captured:
                    boot_us = elapsed_us
                if boot_us is not None and SUPPRESSED in captured:
                    return {"run_id": run_id, "stop_acknowledged": True, "ready_observed": True,
                            "boot_after_stop_us": boot_us, "suppression_after_stop_us": elapsed_us}
    raise TimeoutError("missing boot or autostart suppression on the continuous UART trace")


def run(tool: str, args: list[str], log: Path) -> None:
    with log.open("xb") as stream:
        subprocess.run([sys.executable, str(ROOT / "tools" / tool), *args], cwd=ROOT,
                       stdout=stream, stderr=subprocess.STDOUT, timeout=240, check=True)


def flash(port: str, image: Path, log: Path, diagnostic: bool = False) -> None:
    args = ["flash-monitor", str(image), "--board", BOARD, "--port", port,
            "--flash-baud", "921600", "--duration", "9"]
    if diagnostic:
        args.append("--allow-missing-sidecar")
    run("hkflash.py", args, log)


def check_hmpy(port: str, version: str, output: Path, *, recovery=False) -> dict:
    phase = "after" if recovery else "before"
    report = output / f"wdt-{phase}.json"
    args = ["--port", port, "--expected-board", BOARD, "--expected-version", version, "--report", str(report)]
    if recovery:
        args.extend(["--verify-wdt-recovery", "--wdt-baseline", str(output / "wdt-before.json")])
    run("hmpy_acceptance.py", args, output / f"wdt-{phase}.log")
    data = json.loads(report.read_text(encoding="utf-8"))
    if data["result"] != "PASS":
        raise RuntimeError(f"unexpected {phase} HMPY report: {data['result']}")
    return data


def restore_state(port: str, version: str, original: dict, original_autostart: int, output: Path) -> None:
    startup = next((name for name, item in original["files"].items() if item["startup"]), None)
    with session(port) as client:
        current = snapshot(client, version)
        if FIXTURE in current["files"]:
            if current["files"][FIXTURE]["sha256"] != sha256(SOURCE).hexdigest():
                raise RuntimeError("the WDT fixture contents changed during the experiment")
            client.set_startup(startup)
            client.delete(FIXTURE)
        restored = snapshot(client, version)
        if restored["files"] != original["files"]:
            raise RuntimeError("original files or startup metadata differ after cleanup")
    restored["autostart_id"] = autostart(port, original_autostart)
    write_json(output / "restored-settings.json", restored)


def reset_normal(port: str) -> None:
    serial = hkflash.require_serial()
    with hkflash.open_runtime_serial(serial, port, 115200) as link:
        hkflash.reset_to_boot_sipeed_goe(link)
    time.sleep(7)


def repeat(args) -> None:
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip() + "-wdtfi"
    diagnostic = args.diagnostic.resolve()
    restore_image = args.restore_image.resolve()
    board = load_board(BOARD)
    attestation = read_and_validate(diagnostic.with_suffix(".attestation.json"), diagnostic, board,
                                    expected_target="full", require_release_qualified=False)
    if not attestation["wdt_fault_injection"] or attestation["release_qualified"]:
        raise ValueError("expected a dedicated WDT fault-injection image")
    restore_meta = validate_sidecar(restore_image.with_suffix(".json"), restore_image, board)
    output = args.output.resolve()
    output.mkdir(parents=True)
    with session(args.port) as client:
        original = snapshot(client, args.restore_version)
    if (FIXTURE in original["files"] or original["hello"]["boot_flags"]
            or original["status"]["runtime_state"] in {1, 2, 3}):
        raise RuntimeError("expected idle original firmware with a fresh WDT fixture name")
    write_json(output / "original.json", original)
    write_json(output / "diagnostic-attestation.json", attestation)
    old_autostart = None
    settings_may_have_changed = False
    try:
        flash(args.port, diagnostic, output / "flash-diagnostic.log", diagnostic=True)
        old_autostart = autostart(args.port)
        write_json(output / "original-autostart.json", {"autostart_id": old_autostart})
        with session(args.port) as client:
            inventory = snapshot(client, version)
            if inventory["hello"]["boot_flags"] or inventory["status"]["runtime_state"] in {1, 2, 3}:
                raise RuntimeError("expected a normal idle boot of the diagnostic image")
            if inventory["files"] != original["files"]:
                raise RuntimeError("diagnostic boot changed the original file inventory")
            settings_may_have_changed = True
            client.upload(FIXTURE, SOURCE, chunk_size=192)
            client.set_startup(FIXTURE)
            before = snapshot(client, version)
        if not before["files"][FIXTURE]["startup"]:
            raise RuntimeError("the WDT fixture was not selected for startup")
        if autostart(args.port, MICROPYTHON_AUTOSTART) != MICROPYTHON_AUTOSTART:
            raise RuntimeError("MicroPython was not saved as the autostart app")
        write_json(output / "file-digests-before.json", before["files"])
        check_hmpy(args.port, version, output)
        observation = trigger(args.port, version, output)
        check_hmpy(args.port, version, output, recovery=True)
        if autostart(args.port) != MICROPYTHON_AUTOSTART:
            raise RuntimeError("autostart selection was not preserved through watchdog recovery")
        with session(args.port) as client:
            after = snapshot(client, version)
        if after["files"] != before["files"]:
            raise RuntimeError("file digests or startup selection changed through watchdog recovery")
        write_json(output / "file-digests-after.json", after["files"])
    finally:
        try:
            if settings_may_have_changed:
                try:
                    restore_state(args.port, version, original, old_autostart, output)
                except (RuntimeError, ValueError, TimeoutError) as error:
                    (output / "restore-state-retry.log").write_text(str(error) + "\n", encoding="utf-8")
                    reset_normal(args.port)
                    restore_state(args.port, version, original, old_autostart, output)
        finally:
            flash(args.port, restore_image, output / "flash-restore.log")
            with session(args.port) as client:
                restored = snapshot(client, args.restore_version)
            write_json(output / "production.json", restored)
            if restored["hello"]["boot_flags"] or restored["files"] != original["files"]:
                raise RuntimeError("original firmware boot and its user files did not verify after restoration")

    write_json(output / "summary.json", {
        "board": BOARD, "diagnostic_version": version, "diagnostic_image_sha256": attestation["image"]["sha256"],
        "restored_version": args.restore_version, "restored_image_sha256": restore_meta["sha256"],
        **observation, "recovery_boot_flags": after["hello"]["boot_flags"],
        "fixture_and_user_file_digests_match": True, "original_user_files_restored": len(original["files"]),
        "autostart_restored": old_autostart, "acceptance_before_and_after": "PASS",
    })
    print(f"WDT1 recovery observed at {observation['boot_after_stop_us'] / 1e6:.3f} s after STOP")
    print(f"Restored Cube firmware {args.restore_version} and {len(original['files'])} original user files")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True)
    parser.add_argument("--diagnostic", required=True, type=Path)
    parser.add_argument("--restore-image", required=True, type=Path)
    parser.add_argument("--restore-version", required=True)
    parser.add_argument("--output", required=True, type=Path)
    repeat(parser.parse_args())


if __name__ == "__main__":
    main()
