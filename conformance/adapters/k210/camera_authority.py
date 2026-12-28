"""Observe cross-route camera ownership and frame integrity on a RAM image."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import secrets
import struct
import time
import zlib

from conformance.adapters.k210.diagnostic import binary_digest, build_diagnostic, load_ram, patch_text
from conformance.adapters.k210.launcher_probe import ACTIVE, files, open_device, restore, session, write_json
from conformance.runner.run import ROOT, digest, read_json
import hkflash
from hmpy_client import HmpyRemoteError, open_serial_transport
from hmpy_protocol import ErrorCode, MessageType
from sky_glide_bench import command


NATIVE = "firmware/src/apps/object_gate/object_gate_app.c"
REGISTRY = "firmware/generated/app_registry/registry.c"
DEBUG = "firmware/src/controllers/debug_controller.c"
CLIENT = "firmware/src/services/camera_client.c"
SUFFIX = "-q03-camera-claim"
IMAGE = "camera-claim.bin"
BUILD = "camera-claim-build.json"
FIXTURE = ROOT / "conformance/fixtures/camera_authority.json"
OWNER = r"Q03OWNER (\d+) (\d+) (\d+) (\d+) (\d+) ([0-9a-fA-F]{8}) (\d+)"
TRY = b'''import hackylens as hl

try:
    hl.camera_open()
except RuntimeError as error:
    print("Q03TRY rejected", str(error))
else:
    try:
        for _ in range(300):
            frame = hl.camera_frame()
            if frame is not None:
                print("Q03TRY frame", *frame)
                hl.camera_release(frame[0])
                break
            hl.sleep_ms(5)
        else:
            raise RuntimeError("camera frame missing")
    finally:
        hl.camera_close()
'''
HOLD = b'''import hackylens as hl

hl.camera_open()
try:
    for _ in range(300):
        frame = hl.camera_frame()
        if frame is not None:
            break
        hl.sleep_ms(5)
    else:
        raise RuntimeError("camera frame missing")
    print("Q03HOLD frame", *frame)
    hl.sleep_ms(8500)
    print("Q03HOLD read", hl.camera_find_color(frame[0], (0, 31, 0, 63, 0, 31), (0, 0, 1, 1), 1))
    hl.camera_release(frame[0])
    print("Q03HOLD claim-only")
    hl.sleep_ms(8000)
finally:
    hl.camera_close()
print("Q03HOLD complete")
'''


def instrument(stage: Path) -> None:
    app = stage / NATIVE
    marker = "static uint8_t s_benchmark_next;"
    patch_text(app, marker, marker + "\nstatic uint8_t q03_claim_probe;\nstatic uint8_t q03_fail_start;")
    marker = "        s_active = app;"
    patch_text(app, marker, marker + r'''
        if(q03_fail_start)
        {
            puts("Q03PARTIAL camera acquired");
            return HK_ERR_IO;
        }''')
    marker = "static hk_result_t gate_tick(const hk_app_context_t *ctx, gate_app_t *app)\n{"
    patch_text(app, marker, marker + r'''
    if(q03_claim_probe)
    {
        if(app->frame.lease)
            return HK_OK;
        const hk_result_t result = hk_app_camera_acquire(ctx, &app->frame);
        return result == HK_PENDING ? HK_OK : result;
    }
''')
    marker = '    s_active = NULL;\n    return hk_app_camera_close(ctx);'
    patch_text(app, marker, r'''    q03_claim_probe = 0U;
    if(q03_fail_start)
    {
        q03_fail_start = 0U;
        s_active = NULL;
        puts("Q03PARTIAL stop leaving camera for runtime cleanup");
        return HK_ERR_CANCELLED;
    }
''' + marker)
    marker = '    if(strcmp(command, "HKOGBENCH") == 0)'
    patch_text(app, marker, r'''    if(strcmp(command, "Q03ARM") == 0)
    {
        q03_claim_probe = 1U;
        puts("Q03ARM OK");
    }
    else if(strcmp(command, "Q03PARTIAL") == 0)
    {
        q03_fail_start = 1U;
        puts("Q03PARTIAL OK");
    }
    else''' + marker[3:])
    patch_text(stage / REGISTRY, '"HKOGBENCH/HKOGINFO"', '"HKOGBENCH/HKOGINFO/Q03ARM/Q03PARTIAL"')

    source = stage / CLIENT
    source.write_text(source.read_text(encoding="utf-8") + r'''

#include <stdio.h>
#include "../core/hk_binary.h"

void q03_claim_observe(void)
{
    const uint32_t bytes = (uint32_t)s_frame.width * s_frame.height * 2U;
    const uint32_t crc = s_frame.lease_id ? crc32_update(0U, (const uint8_t *)s_frame.pixels, bytes) : 0U;
    printf("Q03OWNER %u %u %u %u %u %08x %u\r\n", (unsigned)(s_owner != NULL),
           (unsigned)s_frame.lease_id, (unsigned)s_frame.sequence, (unsigned)s_frame.width,
           (unsigned)s_frame.height, (unsigned)crc, (unsigned)camera_service_control_available());
}
''', encoding="utf-8")
    marker = "void debug_uart_handle_command(const char *cmd)\n{"
    patch_text(stage / DEBUG, marker, "extern void q03_claim_observe(void);\n\n" + marker + r'''
    if(strcmp(cmd, "Q03OWNER") == 0)
    {
        q03_claim_observe();
        return;
    }
''')


def build(records: Path) -> None:
    report = build_diagnostic(records, IMAGE, (CLIENT, NATIVE, REGISTRY, DEBUG), instrument, SUFFIX)
    report["probe_sha256"] = digest(Path(__file__))
    write_json(records / BUILD, report)


def observe(link, report, phase, predicate=lambda value: True, *, timeout=4):
    until = time.monotonic() + timeout
    line = "no camera status returned"
    while time.monotonic() < until:
        line = command(link, "Q03OWNER", OWNER)[-1]
        data = re.fullmatch(OWNER, line).groups()
        value = tuple(int(x, 16 if i == 5 else 10) for i, x in enumerate(data))
        if predicate(value):
            report["observations"].append({"phase": phase, "line": line})
            return value
        time.sleep(0.04)
    raise RuntimeError(f"{phase} yielded {line}")


def stdout(client, run_id, target, *, timeout=6):
    until = time.monotonic() + timeout
    lines = []
    while time.monotonic() < until:
        client.poll(0.1)
        lines = b"".join(event.data for event in client.events if
                         event.run_id == run_id and event.type == MessageType.STDOUT).decode("utf-8", "replace").splitlines()
        if any(re.fullmatch(target, line) for line in lines):
            return lines
    raise RuntimeError(f"MicroPython run {run_id} did not emit {target!r}: {lines!r} ({client.status()})")


def preview(client, board):
    for _ in range(12):
        try:
            frames = client.request(MessageType.CAMERA, b"\x00", timeout=4)
        except HmpyRemoteError as exc:
            if exc.code != ErrorCode.BUSY:
                raise
            time.sleep(0.05)
            continue
        break
    else:
        raise RuntimeError("no compatible preview frame")
    dimensions = (96, 72) if board == "huskylens-sen0305" else (72, 96)
    data = bytearray()
    for frame in frames:
        width, height, offset = struct.unpack_from("<HHI", frame.payload)
        if (width, height) != dimensions or offset != len(data):
            raise RuntimeError("invalid preview layout")
        data.extend(frame.payload[8:])
    if len(data) != dimensions[0] * dimensions[1]:
        raise RuntimeError("truncated preview")
    return {"dimensions": dimensions, "pixels": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def diagnostics(link, report, phase):
    probes = {"HKCAMBAR": r"\[CAMDBG\] colorbar(?: ERR (?:BUSY|-?\d+)|=\d+)",
              "HKCAMPROBE": r"HKCAMPROBE .* (?:ERR .*|ok=\d+)",
              "HKCAMREGS": r"HKCAMREGS (?:ERR BUSY|BEGIN)",
              "HKFRAME": r"HKFRAME (?:ERR .*|BEGIN .*)"}
    for verb, pattern in probes.items():
        lines = command(link, verb, pattern)
        report["observations"].append({"phase": phase, "command": verb, "lines": lines})
        if not lines[-1].endswith("ERR BUSY"):
            raise RuntimeError(f"{phase} {verb} did not reject a conflicting request: {lines[-1]}")


def exercise(link, board, version, report, names):
    try_name, hold_name = names
    command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
    line = command(link, "HKCAMINFO", r"HKCAMINFO .*")[-1]
    if "colorbar=0 " in line:
        command(link, "HKCAMBAR", r"\[CAMDBG\] colorbar=1")
    report["colorbar"] = command(link, "HKCAMINFO", r"HKCAMINFO .* colorbar=1 .*")[-1]
    client, hello = open_device(link, board, version)
    report["hello"] = hello
    try:
        for name, source in zip(names, (TRY, HOLD), strict=True):
            if name in files(client):
                raise RuntimeError(f"already uploaded {name}")
            client.upload(name, source)
    finally:
        client.close()

    command(link, "Q03ARM", "Q03ARM OK")
    command(link, "HKAPP object-gate", "HKAPP OK")
    first = observe(link, report, "native held before", lambda value: bool(value[1]))
    if first[5] == zlib.crc32(bytes(first[3] * first[4] * 2)):
        raise RuntimeError("native colorbar frame was all zero")
    diagnostics(link, report, "native held")
    client, _ = open_device(link, board, version)
    try:
        run_id = client.run(try_name, time_limit_ms=5000)
        report["native_conflict_script"] = stdout(client, run_id, r"Q03TRY rejected binding busy")
        report["native_compatible_preview"] = preview(client, board)
    finally:
        client.close()
    if observe(link, report, "native held after") != first:
        raise RuntimeError("native lease or pixel CRC changed")
    command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
    observe(link, report, "native released", lambda value: bool(value[6]))

    client, _ = open_device(link, board, version)
    try:
        run_id = client.run(try_name, time_limit_ms=5000)
        report["script_retry"] = stdout(client, run_id, r"Q03TRY frame \d+ \d+ \d+ \d+")
        until = time.monotonic() + 4
        while client.status().runtime_state in ACTIVE and time.monotonic() < until:
            client.poll(0.08)
    finally:
        client.close()
    observe(link, report, "script retry released", lambda value: bool(value[6]))

    client, _ = open_device(link, board, version)
    try:
        run_id = client.run(hold_name, time_limit_ms=26000)
        report["script_held"] = stdout(client, run_id, r"Q03HOLD frame \d+ \d+ \d+ \d+")
    finally:
        client.close()
    second = observe(link, report, "script held before", lambda value: bool(value[1]))
    if second[5] == zlib.crc32(bytes(second[3] * second[4] * 2)):
        raise RuntimeError("script colorbar frame was all zero")
    client, _ = open_device(link, board, version)
    try:
        report["script_compatible_preview"] = preview(client, board)
    finally:
        client.close()
    if observe(link, report, "script held after preview") != second:
        raise RuntimeError("script lease or pixel CRC changed after preview")
    launch = command(link, "HKAPP object-gate", r"HKAPP (?:OK|ERROR)")
    report["script_conflict_native"] = launch
    if launch[-1] != "HKAPP ERROR" or not any(line.endswith("result=-6") for line in launch):
        raise RuntimeError("native route did not report camera contention")
    diagnostics(link, report, "script held")
    report["compatible_open"] = command(link, "HKAPP files", "HKAPP OK")
    command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
    if observe(link, report, "script held after") != second:
        raise RuntimeError("script lease or pixel CRC changed")

    observe(link, report, "script claim only", lambda value: value[0] and not value[1], timeout=11)
    diagnostics(link, report, "script claim only")
    client, _ = open_device(link, board, version)
    try:
        report["script_after_conflict"] = stdout(client, run_id, "Q03HOLD complete", timeout=13)
    finally:
        client.close()
    observe(link, report, "script released", lambda value: bool(value[6]))
    report["diagnostic_after_release"] = command(link, "HKCAMPROBE", r"HKCAMPROBE .* ok=1")
    command(link, "Q03PARTIAL", "Q03PARTIAL OK")
    report["partial_start"] = command(link, "HKAPP object-gate", r"HKAPP (?:OK|ERROR)")
    observe(link, report, "failed startup released", lambda value: bool(value[6]))
    command(link, "Q03ARM", "Q03ARM OK")
    command(link, "HKAPP object-gate", "HKAPP OK")
    last = observe(link, report, "native retry", lambda value: bool(value[1]))
    if last[1] in (first[1], second[1]):
        raise RuntimeError("native retry reused an old lease")
    command(link, "HKMENU", r"\[SHELL\] screen MENU .*")


def collect(records: Path, bundle: Path, port: str) -> None:
    identity = read_json(records / "image.json")
    board, image = identity["board"], Path(identity["image"])
    attestation = read_json(image.with_suffix(".attestation.json"))
    version = attestation["firmware_version"]
    provenance = read_json(records / BUILD)
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    target = manifest["target"]
    fields = ("board", "image_sha256", "firmware_source_diff_sha256")
    if (any(identity[field] != target[field] for field in fields)
            or identity["revision"] != manifest["implementation_revision"]
            or attestation["board_id"] != board or attestation["image"]["sha256"] != identity["image_sha256"]
            or binary_digest(image) != provenance["image_sha256"]
            or binary_digest(Path(identity["elf"])) != provenance["release_elf_sha256"]
            or binary_digest(records / IMAGE) != provenance["diagnostic_sha256"]
            or digest(Path(__file__)) != provenance["probe_sha256"]):
        raise ValueError("Camera authority probe does not match the exact target")
    report = {"event": "camera_authority", **provenance, **{field: identity[field] for field in fields},
              "fixture_sha256": digest(FIXTURE), "observations": []}
    names = tuple(f"q03_{secrets.token_hex(3)}.py" for _ in range(2))
    with session(port, board, version) as (client, _):
        original = files(client)
        state = client.status()
        if state.runtime_state in ACTIVE and (state.run_id != 1 or state.deadline_us):
            raise RuntimeError("manual script is active")
    if any(name in original for name in names):
        raise RuntimeError("temporary filename collision")
    try:
        load_ram(port, board, records / IMAGE, records / "camera-claim-ram.log")
        with open_serial_transport(hkflash.require_serial(), port, 115200, timeout=0.07, write_timeout=5) as link:
            exercise(link, board, version + SUFFIX, report, names)
    except (OSError, RuntimeError, ValueError) as error:
        report["collector_error"] = str(error)
    finally:
        try:
            restore(port, board)
            with session(port, board, version) as (client, _):
                installed = {entry.name for entry in client.list_files()}
                for name in names:
                    if name in installed:
                        client.delete(name)
                report["userfs_restored"] = files(client) == original
        finally:
            write_json(records / "camera-claim-hardware.json", report)
    if "hello" not in report:
        raise RuntimeError(report.get("collector_error", "the Camera authority probe did not connect"))
    case = read_json(FIXTURE)
    trace = bundle / "traces" / f"{case['id']}.jsonl"
    trace.write_text(json.dumps(report) + "\n", encoding="utf-8", newline="\n")
    target["camera_authority"] = {**provenance, "firmware_version": version + SUFFIX}
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
    manifest["traces_sha256"][case["id"]] = digest(trace)
    write_json(manifest_path, manifest)
    print(f"{board}: recorded Camera authority and failed startup cleanup", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("--port")
    parser.add_argument("--bundle", type=Path)
    args = parser.parse_args()
    if args.port and args.bundle:
        collect(args.records, args.bundle, args.port)
    elif not args.port and not args.bundle:
        build(args.records)
    else:
        parser.error("supply both --bundle and --port to collect")


if __name__ == "__main__":
    main()
