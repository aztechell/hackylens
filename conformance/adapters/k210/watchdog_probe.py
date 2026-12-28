"""Exercise WDT1 and boot suppression from RAM, preserving the installed image."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import secrets
import time

from conformance.adapters.k210.diagnostic import CONFIG, binary_digest, build_diagnostic, load_ram, patch_text
from conformance.adapters.k210.launcher_probe import ACTIVE, BOARDS, files, open_device, restore, session, write_json
from conformance.runner.run import ROOT, digest, read_json

import hkflash
from hmpy_protocol import MessageType
from sky_glide_bench import command


RUNTIME = "firmware/src/services/micropython_runtime.c"
CONTROLLER = "firmware/src/controllers/debug_controller.c"
SUFFIX = "-q03-watchdog"
IMAGE = "watchdog-probe.bin"
PROBE = Path(__file__).with_suffix(".c")
FIXTURE = ROOT / "conformance/fixtures/watchdog_recovery.json"


def instrument(stage: Path) -> None:
    patch_text(stage / CONFIG, "#define HK_MICROPYTHON_WDT_FAULT_INJECTION 0",
               "#define HK_MICROPYTHON_WDT_FAULT_INJECTION 1")
    marker = "void debug_uart_handle_command(const char *cmd)\n{"
    patch_text(stage / CONTROLLER, marker, PROBE.read_text(encoding="utf-8") + "\n" + marker
               + "\n    if(q03_watchdog_probe(cmd))\n        return;")

    runtime = stage / RUNTIME
    patch_text(runtime, "#include <stddef.h>", "#include <stddef.h>\n#include <stdio.h>")
    marker = "    if(micropython_state_active(shared->state))\n        hal_watchdog_force_reset(MICROPYTHON_WATCHDOG_TIMEOUT_MS);"
    patch_text(runtime, marker, '''    if(micropython_state_active(shared->state))
    {
        const uint8_t stopped = shared->stop_requested_us &&
            now > shared->stop_requested_us + MICROPYTHON_WATCHDOG_STOP_GRACE_US;
        const uint64_t trigger = stopped ? shared->stop_requested_us : shared->deadline_us;
        printf("Q03WARM %s %lu %llu %llu\\r\\n", stopped ? "STOP" : "DEADLINE", (unsigned long)shared->run_id,
               (unsigned long long)(now - trigger),
               (unsigned long long)MICROPYTHON_WATCHDOG_TIMEOUT_MS);
        hal_watchdog_force_reset(MICROPYTHON_WATCHDOG_TIMEOUT_MS);
    }''')


def build(records: Path) -> None:
    provenance = build_diagnostic(records, IMAGE, (RUNTIME, CONTROLLER), instrument, SUFFIX)
    write_json(records / "watchdog-build.json", {**provenance, "probe_sha256": digest(PROBE),
               "changes": ["test-only VM non-cooperation on STOP or timeout", "watchdog arm observation",
                           "test boot shortcut selection", "diagnostic version and startup"]})


def selection(link) -> dict:
    response = command(link, "Q03WGET", r"Q03WGET \d+ -?\d+ \d+")[-1]
    count, index, autostart = map(int, response.split()[1:])
    return {"pin_count": count, "boot_pin": index, "autostart_id": autostart}


def select(link, index: int, autostart_id: int) -> None:
    command(link, f"Q03WSEL {index}", r"Q03WSEL 0")
    command(link, f"HKWDTSTART {autostart_id}", rf"HKWDTSTART {autostart_id}")


def trigger(link, board: str, version: str, name: str, fixture: dict, mode: str, output: Path, event: dict) -> None:
    client, hello = open_device(link, board, version + SUFFIX)
    initially = asdict(client.status())
    if hello["boot_flags"] or initially["runtime_state"] in ACTIVE or link.dtr or link.rts:
        raise RuntimeError("WDT trigger needs a fresh diagnostic boot with DTR and RTS deasserted")
    event.update(diagnostic_hello=hello, initial_status=initially, modem_lines={"dtr": link.dtr, "rts": link.rts})
    limit = fixture["run_limit_ms" if mode == "stop" else "deadline_run_limit_ms"]
    started = time.monotonic_ns()
    run_id = client.run(name, time_limit_ms=limit)
    event["run_limit_ms"] = limit
    event["run_id"] = run_id
    ready = fixture["ready"].encode("ascii")
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        client.poll(0.12)
        stdout = b"".join(item.data for item in client.events
                          if item.run_id == run_id and item.type == MessageType.STDOUT)
        if ready in stdout.splitlines():
            event["stdout"] = stdout.decode("ascii", errors="replace")
            break
    else:
        raise TimeoutError("the test script did not report readiness")
    event["running_status"] = asdict(client.status())
    if mode == "stop":
        started = time.monotonic_ns()
        client.stop()
        event["stop_acknowledged_us"] = (time.monotonic_ns() - started) // 1000
    # Close the protocol session so diagnostics reach the same passive UART.
    client.close()
    event["console_unframed_us"] = (time.monotonic_ns() - started) // 1000
    banner = f"[BOOT] HackyLens {version} full".encode("ascii")
    raw = bytearray()
    boot_us = None
    with (output / "reboot-uart.bin").open("xb") as uart:
        while time.monotonic_ns() < started + fixture["recovery_observation_us"] * 1000:
            block = link.read(256)
            uart.write(block)
            raw.extend(block)
            elapsed_us = (time.monotonic_ns() - started) // 1000
            if boot_us is None and banner in raw:
                boot_us = elapsed_us
            if boot_us is not None and fixture["suppression_line"].encode("ascii") in raw:
                break
    event.update(boot_elapsed_us=boot_us, uart=raw.decode("latin-1"),
                 uart_sha256=hashlib.sha256(raw).hexdigest())
    if boot_us is None:
        raise TimeoutError("the installed firmware did not boot on the continuously observed UART")


def recovery(port: str, board: str, version: str, fixture: dict, event: dict) -> None:
    with session(port, board, version) as (client, hello):
        event["hello"] = hello
        started = time.monotonic_ns()
        samples = []
        while True:
            status = client.status()
            elapsed_us = (time.monotonic_ns() - started) // 1000
            samples.append({"elapsed_us": elapsed_us, "state": status.runtime_state,
                            "run_id": status.run_id, "exit_reason": status.exit_reason})
            if elapsed_us >= fixture["idle_observation_us"]:
                break
            time.sleep(0.35)
        event.update(status_samples=samples, files=files(client))


def restore_selection(port: str, board: str, version: str, image: Path, name: str, initial: dict,
                      output: Path, event: dict) -> None:
    load_ram(port, board, image, output / "cleanup-ram.log")
    with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.08) as link:
        event["persisted_test_selection"] = selection(link)
        select(link, initial["boot_pin"], initial["autostart_id"])
        client, _ = open_device(link, board, version + SUFFIX)
        try:
            if any(entry.name == name for entry in client.list_files()):
                client.delete(name)
        finally:
            client.close()
        event["restored_selection"] = selection(link)


def collect(records: Path, bundle: Path, port: str, mode: str) -> None:
    fixture = read_json(FIXTURE)
    identity = read_json(records / "image.json")
    provenance = read_json(records / "watchdog-build.json")
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    target = manifest["target"]
    board = identity["board"]
    image = Path(identity["image"])
    diagnostic = records / IMAGE
    flash = (records / "flash.log").read_text(encoding="utf-8-sig")
    if (board not in BOARDS or board != target["board"] or "Recovery" not in target["extensions"]
            or identity["revision"] != manifest["implementation_revision"]
            or identity["firmware_source_diff_sha256"] != target["firmware_source_diff_sha256"]
            or binary_digest(image) != identity["image_sha256"] or target["image_sha256"] != identity["image_sha256"]
            or provenance["image_sha256"] != identity["image_sha256"]
            or binary_digest(diagnostic) != provenance["diagnostic_sha256"]
            or digest(PROBE) != provenance["probe_sha256"] or image.name not in flash or "[OK] flash complete" not in flash):
        raise ValueError("WDT diagnostic, installed image and target manifest provenance differ")
    version = read_json(image.with_suffix(".json"))["firmware_version"]
    case_id = fixture["id" if mode == "stop" else "deadline_id"]
    trace = bundle / "traces" / f"{case_id}.jsonl"
    if trace.exists():
        raise FileExistsError(trace)
    name = f"q03wdt_{secrets.token_hex(4)}.py"
    source = fixture["source"].encode("ascii")
    output = records / f"watchdog-{name.removesuffix('.py')}"
    output.mkdir()
    with session(port, board, version) as (client, hello):
        original = files(client)
        baseline = asdict(client.status())
    if name in original:
        raise ValueError("temporary script name already exists")
    context = {"event": "watchdog_context", "board": board, "fixture_sha256": digest(FIXTURE), "script": name,
               "source_sha256": hashlib.sha256(source).hexdigest(), "hello": hello, "status": baseline,
               "files": original, **provenance}
    armed = {"event": "watchdog_trigger", "mode": mode}
    recovered = {"event": "watchdog_recovered"}
    cleanup = {"event": "watchdog_restored"}
    events = [context, armed, recovered, cleanup]
    initial = None
    uploaded = False
    write_json(output / "before.json", context)
    try:
        load_ram(port, board, diagnostic, output / "test-ram.log")
        with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.06) as link:
            initial = selection(link)
            context["selection"] = initial
            write_json(output / "before.json", context)
            if initial["pin_count"] >= target["launcher"]["pin_capacity"]:
                raise RuntimeError("the trial needs one free launcher pin")
            client, _ = open_device(link, board, version + SUFFIX)
            try:
                uploaded = True
                client.upload(name, source)
                if client.read_file(name) != source:
                    raise RuntimeError("temporary script does not match the fixed source")
            finally:
                client.close()
            command(link, f"Q03WPIN {name}", r"Q03WPIN 0")
            select(link, initial["pin_count"], fixture["boot_autostart_id"])
            armed["selection"] = selection(link)
            trigger(link, board, version, name, fixture, mode, output, armed)
        recovery(port, board, version, fixture, recovered)
    finally:
        try:
            if uploaded:
                restore_selection(port, board, version, diagnostic, name, initial, output, cleanup)
        finally:
            try:
                restore(port, board)
                with session(port, board, version) as (client, hello):
                    final = files(client)
                    cleanup.update(hello=hello, status=asdict(client.status()), files=final)
            finally:
                write_json(output / "observations.json", {"events": events})

    with trace.open("x", encoding="utf-8", newline="\n") as stream:
        stream.writelines(json.dumps(event) + "\n" for event in events)
    target["watchdog"] = provenance
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
    manifest["traces_sha256"][case_id] = digest(trace)
    write_json(manifest_path, manifest)
    print(f"{board}: observations written to {trace}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--port")
    parser.add_argument("--trigger", choices=("stop", "deadline"), default="stop")
    args = parser.parse_args()
    if args.bundle is None and args.port is None:
        build(args.records)
    elif args.bundle is not None and args.port:
        collect(args.records, args.bundle, args.port, args.trigger)
    else:
        parser.error("supply both --bundle and --port to collect")


if __name__ == "__main__":
    main()
