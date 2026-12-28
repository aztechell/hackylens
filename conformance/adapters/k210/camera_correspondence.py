"""Compare public Camera results in native callbacks and MicroPython on K210."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from hashlib import sha256
import secrets
import time
from pathlib import Path

from conformance.adapters.k210.diagnostic import binary_digest, build_diagnostic, load_ram, patch_text
from conformance.adapters.k210.launcher_probe import ACTIVE, files, restore, run_result, session, write_json
from conformance.runner.run import ROOT, digest, read_json

import hkflash
from hmpy_protocol import MessageType
from sky_glide_bench import command, lines_until


FIXTURE = ROOT / "conformance/fixtures/camera_correspondence.json"
NATIVE = "firmware/src/apps/object_gate/object_gate_app.c"
REGISTRY = "firmware/generated/app_registry/registry.c"
STORAGE = "firmware/src/storage/ai_model_storage.c"
KPU = "platforms/k210/hal/hal_kpu.c"
PROBE = Path(__file__).with_name("camera_correspondence_probe.c")
SCRIPT = Path(__file__).with_name("camera_correspondence_script.py")
IMAGE = "camera-correspondence-faults.bin"
BUILD = "camera-correspondence-faults-build.json"
SUFFIX = "-q03-camera-faults"
FAULT_TRACE = r"Q03CAMFAULTS(?: \d+){6,7}"
NATIVE_TERMINAL = r"(?:Q03CAM PENDING \d+|\[APP\] poll failed result=-?\d+)"
NATIVE_OBSERVATION_SECONDS = 75
SCRIPT_LIMIT_MS = 90000


def instrument_camera(stage: Path) -> None:
    native = stage / NATIVE
    marker = "enum { WARMUP = 4, BENCH_FRAMES = 28 };"
    patch_text(native, marker, marker + "\n\n" + PROBE.read_text(encoding="utf-8"))
    patch_text(native, "    if(result == HK_OK)\n        result = hk_app_camera_open(ctx);",
               "    if(result == HK_OK && q03_camera_probe)\n"
               "        q03_camera_result(\"closed_before\", hk_app_camera_acquire(ctx, &app->frame));\n"
               "    if(result == HK_OK)\n        result = hk_app_camera_open(ctx);\n"
               "    if(q03_camera_probe)\n        q03_camera_result(\"open\", result);")
    marker = "    if(!app->loaded)"
    patch_text(native, marker, "    if(q03_camera_probe)\n    {\n"
               "        if(!q03_first_lease && !q03_pending)\n"
               "            q03_camera_result(\"open_again\", hk_app_camera_open(ctx));\n"
               "        return q03_camera_tick(ctx);\n    }\n" + marker)
    patch_text(native, "    s_active = NULL;\n    return hk_app_camera_close(ctx);",
               "    s_active = NULL;\n    q03_camera_probe = 0U;\n    return hk_app_camera_close(ctx);")
    marker = '    if(strcmp(command, "HKOGBENCH") == 0)'
    patch_text(native, marker, '    if(strcmp(command, "Q03CAMERA") == 0)\n'
               '    {\n        q03_camera_probe = 1U;\n        q03_first_lease = 0U;\n'
               '        q03_pending = 0U;\n        q03_model_frame = (hk_app_camera_frame_t){0};\n'
               '        q03_model_pending = 0U;\n        q03_inference_pending = 0U;\n'
               '        q03_model_phase = Q03_MODEL_BAD_MANIFEST;\n        puts("Q03CAMERA OK");\n    }\n'
               '    else if(strcmp(command, "Q03CAMARM") == 0)\n'
               '    {\n        q03_camera_arm_faults();\n        puts("Q03CAMARM OK");\n    }\n'
               '    else if(strcmp(command, "Q03CAMFAULTS") == 0)\n        q03_camera_report_faults();\n'
               + marker.replace("    if", "    else if"))
    patch_text(stage / REGISTRY, '"HKOGBENCH/HKOGINFO"',
               '"HKOGBENCH/HKOGINFO/Q03CAMERA/Q03CAMARM/Q03CAMFAULTS"')

    storage = stage / STORAGE
    marker = '#include "ai_model_storage.h"'
    patch_text(storage, marker, marker + '\n\nextern void q03_camera_fault_manifest(const char *path, uint8_t *raw);')
    marker = '    if(memcmp(raw, "HKAI", 4U)'
    patch_text(storage, marker, '    q03_camera_fault_manifest(manifest_path, raw);\n' + marker)


def instrument(stage: Path) -> None:
    instrument_camera(stage)
    marker = "#ifndef Q03_CAMERA_COMPARE"
    patch_text(stage / NATIVE, marker, "#define Q03_CAMERA_COMPARE 1\n" + marker)
    kpu = stage / KPU
    marker = '#include "hal_kpu.h"'
    patch_text(kpu, marker, marker + '\n\nextern uint8_t q03_camera_drop_kpu_completion(uint8_t running_slot);\n'
               'extern void q03_camera_kpu_reset_attempt(uint8_t slot);\n'
               'extern void q03_camera_kpu_clock_stopped(uint8_t slot);\n'
               'extern void q03_camera_kpu_reset(uint8_t slot);\n'
               'extern void q03_camera_kpu_unloaded(uint8_t slot);')
    marker = '    (void)userdata;\n    if(g_quarantined)'
    patch_text(kpu, marker, '    (void)userdata;\n    if(q03_camera_drop_kpu_completion(g_running_slot))\n'
               '        return;\n    if(g_quarantined)')
    # Only read SYSCTL on the quarantine path. Touching the KPU can stall the bus.
    gate = '            sysctl_clock_disable(SYSCTL_CLOCK_AI);\n            __sync_synchronize();'
    hold = '            sysctl->peri_reset.ai_reset = 1U;\n            __sync_synchronize();'
    source = kpu.read_text(encoding="utf-8")
    if gate in source:
        patch_text(kpu, gate, gate + '\n            if(!sysctl->clk_en_peri.ai_clk_en)\n'
                   '                q03_camera_kpu_clock_stopped(slot);')
    elif hold in source:
        patch_text(kpu, hold, hold + '\n            if(sysctl->peri_reset.ai_reset)\n'
                   '                q03_camera_kpu_reset_attempt(slot);')
    else:
        marker = '            if(hal_kpu_reset_ready())\n            {'
        patch_text(kpu, marker, '            q03_camera_kpu_reset_attempt(slot);\n' + marker
                   + '\n                q03_camera_kpu_reset(slot);')
    marker = '        g_loaded_slots &= (uint8_t)~(1U << slot);'
    patch_text(kpu, marker, marker + '\n        q03_camera_kpu_unloaded(slot);')


def fingerprints() -> dict:
    return {"fixture_sha256": digest(FIXTURE), "native_probe_sha256": digest(PROBE),
            "script_sha256": digest(SCRIPT), "collector_sha256": digest(Path(__file__))}


def build(records: Path) -> None:
    provenance = build_diagnostic(records, IMAGE, (NATIVE, REGISTRY, STORAGE, KPU), instrument, SUFFIX)
    write_json(records / BUILD, {**provenance, **fingerprints(), "changes": [
        "native probe runs through the App SDK from Object Gate callbacks",
        "one manifest version altered in RAM after a real SD read",
        "one real KPU completion notification withheld at HAL entry and retirement observed",
        "diagnostic version and startup",
    ]})


def assess(fixture: dict, board: str, native: list[str], script: list[str], fault_traces: dict) -> dict:
    width, height = fixture["dimensions"][board]
    pending = {}
    observed = {}
    inference = {}
    faults = {}
    retirement = {}
    for index, (route, lines) in enumerate((("native", native), ("script", script))):
        observed_faults = list(map(int, fault_traces[route].split()[1:]))
        branch = next((name for name, case in fixture["retirement"].items()
                       if list(case["fault_observations"].values()) == observed_faults), None)
        if branch is None:
            raise ValueError(f"{route}: retirement counters show neither safe outcome: {observed_faults!r}")
        case = fixture["retirement"][branch]
        retirement[route] = branch
        faults[route] = case["fault_observations"]
        rows = [line.split(maxsplit=2)[1:] for line in lines if line.startswith("Q03CAM ")]
        if any(len(row) != 2 for row in rows):
            raise ValueError(f"{route}: malformed Camera trace")
        statuses = [(key, value) for key, value in rows if key.islower()]
        results = {**fixture["results"], **case["results"], **fixture["closing_results"]}
        expected = [(key, str(values[index])) for key, values in results.items()
                    if values[index] is not None]
        if statuses != expected:
            raise ValueError(f"{route}: Camera return values differ from the declared contract: {statuses!r}")
        frames = [list(map(int, value.split())) for key, value in rows if key == "FRAME"]
        if (len(frames) != 2 or any(len(frame) != 4 or frame[:2] != [width, height] or not frame[3] for frame in frames)
                or frames[0][3] == frames[1][3] or not 0 < (frames[1][2] - frames[0][2]) % 2**32 < 2**31):
            raise ValueError(f"{route}: expected a new frame and lease after release: {frames!r}")
        if [value for key, value in rows if key == "BLOB"] != [f"{width - 1} {height - 1} 1 1 1"]:
            raise ValueError(f"{route}: expected one pixel at the last logical coordinate")
        snapshots = [(key, list(map(int, value.split()))) for key, value in rows
                     if key in ("SNAPSHOT", "SNAPSHOT_RETRY")]
        expected_snapshots = ["SNAPSHOT", "SNAPSHOT_RETRY"] if branch == "recovered" else ["SNAPSHOT"]
        if ([key for key, _ in snapshots] != expected_snapshots or any(
                len(sample) != 5 or sample[:4] != [frames[1][2], fixture["detector_source"], width, height]
                or not 0 <= sample[4] <= fixture["detector_max_items"] for _, sample in snapshots)):
            raise ValueError(f"{route}: inference did not return a bounded snapshot for its leased frame")
        inference[route] = dict(snapshots)
        counts = [value for key, value in rows if key == "PENDING"]
        if len(counts) != 1 or not counts[0].isdigit():
            raise ValueError(f"{route}: frame polling observation is missing or invalid")
        pending[route] = int(counts[0])
        observed[route] = dict(statuses)
        if route == "native":
            for stage in ("MODEL_PENDING", "INFERENCE_PENDING"):
                counts = [value for key, value in rows if key == stage]
                if len(counts) != 1 or not counts[0].isdigit():
                    raise ValueError(f"{route}: {stage} observation is missing or invalid")
                pending[stage.lower()] = int(counts[0])
    return {"results": observed, "pending": pending, "dimensions": [width, height], "inference": inference,
            "faults": faults, "retirement": retirement}


def collect(records: Path, port: str) -> None:
    identity = read_json(records / "image.json")
    provenance = read_json(records / BUILD)
    release = Path(identity["image"])
    image = records / IMAGE
    source = SCRIPT.read_bytes()
    release_sha = binary_digest(release)
    if (release_sha != identity["image_sha256"] or release_sha != provenance["image_sha256"]
            or binary_digest(image) != provenance["diagnostic_sha256"]
            or sha256(source).hexdigest() != provenance["script_sha256"]
            or any(provenance.get(key) != value for key, value in fingerprints().items())):
        raise ValueError("Camera diagnostic inputs and binary fingerprints differ")

    board = identity["board"]
    version = read_json(release.with_suffix(".attestation.json"))["firmware_version"]
    name = f"q03camera_{secrets.token_hex(4)}.py"
    fixture = read_json(FIXTURE)
    with session(port, board, version) as (client, _):
        original = files(client)
        status = client.status()
        if name in original or (status.runtime_state in ACTIVE and (status.run_id != 1 or status.deadline_us)):
            raise RuntimeError("Camera probe would interrupt an unrelated script or reuse a filename")

    report = {"fixture": fixture["id"], "board": board, **provenance,
              "firmware_source_diff_sha256": identity["firmware_source_diff_sha256"],
              "native_observation_seconds": NATIVE_OBSERVATION_SECONDS, "script_limit_ms": SCRIPT_LIMIT_MS}
    try:
        load_ram(port, board, image, records / "camera-correspondence-ram.log")
        with session(port, board, version + SUFFIX) as (_, report["hello"]):
            pass
        with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.08) as link:
            command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
            command(link, "Q03CAMERA", r"Q03CAMERA OK")
            command(link, "Q03CAMARM", r"Q03CAMARM OK")
            report["native"] = command(link, "HKAPP object-gate", r"HKAPP OK")
            started = time.monotonic()
            try:
                terminal = lines_until(link, NATIVE_TERMINAL, NATIVE_OBSERVATION_SECONDS,
                                       capture=report["native"])[-1]
            finally:
                report["native_elapsed_seconds"] = time.monotonic() - started
            report["native"].extend(command(link, "HKOGINFO", r"HKOGINFO active=0"))
            report["fault_traces"] = {"native": command(link, "Q03CAMFAULTS", FAULT_TRACE)[-1]}
            if not terminal.startswith("Q03CAM PENDING "):
                raise ValueError(f"native Camera probe stopped: {terminal}")
        # Both routes start from a fresh accelerator, including when native quarantined it.
        load_ram(port, board, image, records / "camera-correspondence-script-ram.log")
        with session(port, board, version + SUFFIX):
            pass
        with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.08) as link:
            command(link, "Q03CAMARM", r"Q03CAMARM OK")
        with session(port, board, version + SUFFIX) as (client, _):
            try:
                previous = client.status().run_id
                client.upload(name, source)
                if client.read_file(name) != source:
                    raise ValueError("the uploaded Camera probe differs from its source")
                started = time.monotonic()
                client.run(name, time_limit_ms=SCRIPT_LIMIT_MS)
                terminal, output = run_result(client, previous, "Q03CAM PENDING", timeout=SCRIPT_LIMIT_MS / 1000 + 3)
                report["script_elapsed_seconds"] = time.monotonic() - started
                report["script"] = output.splitlines()
                status = client.status()
                report["script_status"] = asdict(status)
                diagnostics = (event.data for event in client.events
                               if event.type == MessageType.STDERR and event.run_id == status.run_id)
                report["script_diagnostics"] = b"".join(diagnostics).decode("utf-8", "replace").splitlines()
                if terminal != "complete":
                    raise ValueError(f"Camera script terminated with {terminal!r}")
            finally:
                if any(entry.name == name for entry in client.list_files()):
                    client.delete(name)
        with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.08) as link:
            report["fault_traces"]["script"] = command(link, "Q03CAMFAULTS", FAULT_TRACE)[-1]
        report["observations"] = assess(fixture, board, report["native"], report["script"], report["fault_traces"])
    except (OSError, ValueError, RuntimeError) as error:
        report["observation_error"] = str(error)
        raise
    finally:
        try:
            restore(port, board)
            with session(port, board, version) as (client, _):
                if any(entry.name == name for entry in client.list_files()):
                    client.delete(name)
                report["userfs_restored"] = files(client) == original
                if not report["userfs_restored"]:
                    raise RuntimeError("the Camera probe did not preserve USERFS")
        finally:
            write_json(records / "camera-correspondence-faults-hardware.json", report)
    print(f"{board}: {len(fixture['results'])} Camera outcomes passed across both routes", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("--port")
    args = parser.parse_args()
    if args.port:
        collect(args.records, args.port)
    else:
        build(args.records)


if __name__ == "__main__":
    main()
