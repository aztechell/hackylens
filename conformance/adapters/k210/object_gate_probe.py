"""Observe the Object Gate migration pair on an identified, full K210 configuration."""

from __future__ import annotations

import argparse
from contextlib import redirect_stdout
import hashlib
import json
from pathlib import Path
import secrets
import zlib

from conformance.adapters.k210 import kpu_userfs_source
from conformance.adapters.k210.camera_correspondence import STORAGE
from conformance.adapters.k210.diagnostic import binary_digest, build_diagnostic, patch_text
from conformance.adapters.k210.launcher_probe import ACTIVE, BOARDS, files, restore, session, write_json
from conformance.runner.run import ROOT, digest, read_json

from tools import object_gate_bench as bench, object_gate_ram, object_gate_replay, uart_logger_fixture
from sky_glide_bench import command


FIXTURE = ROOT / "conformance/fixtures/object_gate_migration.json"
RGB = ROOT / "tests/fixtures/object_gate_person.rgb"
PROBE = Path(__file__).with_suffix(".c")
NATIVE = "firmware/src/apps/object_gate/object_gate_app.c"
DETECTOR = "firmware/src/services/object_detect_detector.c"
REGISTRY = "firmware/generated/app_registry/registry.c"
DEBUG = "firmware/src/controllers/debug_controller.c"
SOURCES = (NATIVE, DETECTOR, REGISTRY, "firmware/src/services/camera_ai_input.c", DEBUG)
SUFFIX = "-q03-object-gate"
USERFS_SUFFIX = "-q03-object-gate-userfs"
PROBE_IMAGE = "object-gate-probe.bin"
BUILD_RECORD = "object-gate-build.json"
USERFS_IMAGE = "object-gate-userfs-probe.bin"
USERFS_BUILD = "object-gate-userfs-build.json"


def instrument(stage: Path) -> None:
    object_gate_replay.install_replay(stage, RGB)
    patch_text(stage / REGISTRY, '"HKOGBENCH/HKOGINFO"',
               '"HKOGBENCH/HKOGINFO/HKOGTRACE/HKOGMODEL/HKOGCLOSED"')
    detector = stage / DETECTOR
    marker = "    object_gate_replay_inference(g_runtime.last_inference_us);"
    patch_text(detector, marker, marker + "\n    q03_gate_crc = g_runtime.model_crc32;")
    marker = "static ai_model_package_t g_package;"
    patch_text(detector, marker, marker + "\nstatic uint32_t q03_gate_crc;\n"
               "uint32_t q03_gate_model_crc(void) { return q03_gate_crc; }")

    native = stage / NATIVE
    marker = "enum { WARMUP = 4, BENCH_FRAMES = 28 };"
    patch_text(native, marker, marker + "\n\n" + PROBE.read_text(encoding="utf-8"))
    marker = "    const hk_result_t result = hk_app_camera_present(ctx, app->frame.lease, &view.box, view.color);"
    patch_text(native, marker, marker + "\n    if(app->benchmark && app->processed < BENCH_FRAMES)\n"
               "        q03_gate_observe(app->processed, app->frame.sequence, snapshot, view, &app->gate, result);")
    marker = "    if(result == HK_OK)\n        result = finish_frame(ctx, app, measured, measured ? now_us(app) : 0);"
    patch_text(native, marker, "    const uint32_t before = app->processed;\n" + marker)
    marker = "    const hk_result_t release = hk_app_camera_release(ctx, app->frame.lease);"
    patch_text(native, marker, marker + "\n    if(app->benchmark && before < BENCH_FRAMES && app->processed != before)\n"
               "        q03_gate_frames[before].released = release == HK_OK;")
    marker = "    s_active = NULL;\n    return hk_app_camera_close(ctx);"
    patch_text(native, marker, "    s_active = NULL;\n    const hk_result_t result = hk_app_camera_close(ctx);\n"
               "    q03_gate_closed = result == HK_OK;\n    return result;")
    marker = '    else if(strcmp(command, "HKOGINFO") == 0)'
    patch_text(native, marker, '''    else if(strcmp(command, "HKOGTRACE") == 0)
        q03_gate_trace(s_active ? s_active->processed : 0U);
    else if(strcmp(command, "HKOGMODEL") == 0)
        printf("Q03OG MODEL %08" PRIx32 "\\r\\n", q03_gate_model_crc());
    else if(strcmp(command, "HKOGCLOSED") == 0)
        printf("Q03OG CLOSED %d\\r\\n", q03_gate_closed);
''' + marker)
    patch_text(native, "        s_benchmark_next = 1U;", "        s_benchmark_next = 1U;\n        q03_gate_closed = 0;")


def python_probe(fixture: dict) -> bytes:
    script = bench.SCRIPT.read_text(encoding="utf-8")
    frames = "BENCH_FRAMES = 0"
    release = "                hl.camera_release(lease)\n            if bench:"
    summary = "    if bench:\n        print(\"OG RESULT\""
    if any(script.count(marker) != 1 for marker in (frames, release, summary)):
        raise ValueError("unexpected MicroPython Object Gate source")
    script = script.replace(frames, f'BENCH_FRAMES = {fixture["total_frames"]}')
    script = script.replace(release, '''                hl.camera_release(lease)
            header = (processed, sequence, result["frame_id"], width, height, color,
                      gate.entries, int(gate.occupied), 1, 1) + box + (len(result["items"]),)
            items = tuple(value for item in result["items"] for value in item)
            print("Q03OG FRAME " + " ".join(map(str, header + items)))
            if bench:''')
    script = script.replace(summary, "    print(\"Q03OG CLOSED 1\")\n" + summary)
    return script.encode("utf-8")


def userfs_model(board: str, fixture: dict) -> tuple[dict[str, bytes], dict]:
    if board != "sipeed-maix-cube":
        raise ValueError("the USERFS model fixture is for Maix Cube")
    inputs, package = kpu_userfs_source.inputs()
    model = b"".join(data for name, data in inputs.items() if name.endswith(".part"))
    if f"{zlib.crc32(model):08x}" != fixture["model_crc32"]:
        raise ValueError("the USERFS package does not contain the declared Object Gate model")
    return inputs, {"name": fixture["model"], "model_crc32": fixture["model_crc32"], **package,
                    "storage_probe_sha256": digest(kpu_userfs_source.PROBE),
                    "storage_producer_sha256": digest(Path(kpu_userfs_source.__file__))}


def instrument_with_userfs(stage: Path, inputs: dict[str, bytes], model_bytes: int) -> None:
    instrument(stage)
    kpu_userfs_source.instrument_storage(stage, inputs, model_bytes)
    marker = "static uint8_t q03_model_stream_open("
    patch_text(stage / STORAGE, marker, "static unsigned q03_gate_model_reads;\n"
               "unsigned q03_gate_model_reads_total(void) { return q03_gate_model_reads; }\n\n" + marker)
    marker = '    printf("Q03MODELUSERFS %lu\\r\\n", (unsigned long)entry->size);'
    patch_text(stage / STORAGE, marker, "    q03_gate_model_reads++;\n" + marker)
    marker = "void debug_uart_handle_command(const char *cmd)\n{"
    patch_text(stage / DEBUG, marker, "#include <stdio.h>\n\nextern unsigned q03_gate_model_reads_total(void);\n\n" + marker + r'''
    if(strcmp(cmd, "Q03OGMODELIO") == 0)
    {
        printf("Q03OG MODELIO %u\r\n", q03_gate_model_reads_total());
        return;
    }
''')


def build(records: Path, *, from_userfs: bool = False) -> None:
    fixture = read_json(FIXTURE)
    if binary_digest(RGB) != fixture["fixture_rgb_sha256"]:
        raise ValueError("Object Gate replay tensor differs from the declared fixture")
    metadata = {"fixture_sha256": digest(FIXTURE), "rgb_sha256": binary_digest(RGB),
                "native_probe_sha256": digest(PROBE), "native_source_sha256": digest(ROOT / NATIVE),
                "script_source_sha256": digest(bench.SCRIPT),
                "script_probe_sha256": hashlib.sha256(python_probe(fixture)).hexdigest(),
                "changes": ["fixed KPU inputs", "frame and model observations", "diagnostic version and startup"]}
    if from_userfs:
        inputs, package = userfs_model(read_json(records / "image.json")["board"], fixture)
        provenance = build_diagnostic(records, USERFS_IMAGE, (*SOURCES, STORAGE),
                                      lambda stage: instrument_with_userfs(stage, inputs, package["model_bytes"]),
                                      USERFS_SUFFIX)
        metadata["model_userfs"] = package
        metadata["changes"].append("supply the test model package from temporary USERFS files")
        record = USERFS_BUILD
    else:
        provenance = build_diagnostic(records, PROBE_IMAGE, SOURCES, instrument, SUFFIX)
        record = BUILD_RECORD
    write_json(records / record, {**provenance, **metadata})


def collect_runs(port: str, board: str, name: str, source: bytes, trace, *, from_userfs: bool = False) -> None:
    with bench.hkflash.open_runtime_serial(bench.hkflash.require_serial(), port, 115200) as link:
        bench.menu(link)
        uploaded = False
        for pair, order in enumerate((("native", "prototype"), ("prototype", "native")), 1):
            for route in order:
                command(link, "HKOGREPLAY ON", r"HKOGREPLAY ON")
                if route == "native":
                    result = bench.run_c(link)
                    lines = command(link, "HKOGTRACE", r"Q03OG END \d+")
                else:
                    lines = bench.run_python(link, name, source, uploaded, board)
                    uploaded = True
                    result = next(line for line in lines if line.startswith("OG RESULT "))
                model = command(link, "HKOGMODEL", r"Q03OG MODEL [0-9a-f]{8}")[-1].split()[-1]
                count, duration = map(int, command(link, "HKOGKPU", r"HKOGKPU \d+ \d+")[-1].split()[1:])
                bench.menu(link)
                if route == "native":
                    lines.extend(command(link, "HKOGCLOSED", r"Q03OG CLOSED \d+"))
                event = {"event": "object_gate_run", "route": route, "pair": pair, "model_crc32": model,
                         "kpu_count": count, "kpu_us": duration, "result": result, "lines": lines}
                if from_userfs:
                    event["model_userfs_reads"] = int(command(link, "Q03OGMODELIO", r"Q03OG MODELIO \d+")[-1].split()[-1])
                trace.write(json.dumps(event) + "\n")
                trace.flush()
                print(f"{board} pair {pair} {route}: {count} inferences", flush=True)


def collect(records: Path, bundle: Path, port: str, *, from_userfs: bool = False) -> None:
    fixture = read_json(FIXTURE)
    identity = read_json(records / "image.json")
    provenance = read_json(records / (USERFS_BUILD if from_userfs else BUILD_RECORD))
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    target = manifest["target"]
    board = identity["board"]
    image = Path(identity["image"])
    diagnostic = records / (USERFS_IMAGE if from_userfs else PROBE_IMAGE)
    flash = (records / "flash.log").read_text(encoding="utf-8-sig")
    source = python_probe(fixture)
    if (board not in BOARDS or target["board"] != board or manifest["implementation_revision"] != identity["revision"]
            or identity["firmware_source_diff_sha256"] != target["firmware_source_diff_sha256"]
            or binary_digest(image) != target["image_sha256"] or target["image_sha256"] != provenance["image_sha256"]
            or binary_digest(diagnostic) != provenance["diagnostic_sha256"] or digest(FIXTURE) != provenance["fixture_sha256"]
            or hashlib.sha256(source).hexdigest() != provenance["script_probe_sha256"]
            or image.name not in flash or "[OK] flash complete" not in flash):
        raise ValueError("the Object Gate build, fixture and installed configuration must have matching provenance")
    version = read_json(image.with_suffix(".json"))["firmware_version"]
    inputs = {}
    if from_userfs:
        inputs, package = userfs_model(board, fixture)
        if package != provenance["model_userfs"]:
            raise ValueError("the USERFS model package differs from the one declared by the probe build")
    with session(port, board, version) as (client, _):
        original = files(client)
        state = client.status()
        if state.runtime_state in ACTIVE and (state.run_id != 1 or state.deadline_us):
            raise RuntimeError("an unrelated script is active")
    name = "q03og_" + secrets.token_hex(5) + ".py"
    temporary = {name, *inputs}
    if original.keys() & temporary:
        raise ValueError("a temporary Object Gate fixture name is already in use")

    trace_path = bundle / "traces" / f"{fixture['id']}.jsonl"
    if trace_path.exists():
        raise FileExistsError(trace_path)
    capture = records / ("object-gate-userfs-hardware.jsonl" if from_userfs else "object-gate-hardware.jsonl")
    with capture.open("w", encoding="utf-8", newline="\n") as trace:
        try:
            with (records / "object-gate-ram.log").open("w", encoding="utf-8") as log, redirect_stdout(log):
                if board == "huskylens-sen0305":
                    object_gate_ram.load_sen(port, diagnostic, 460800)
                else:
                    uart_logger_fixture.load_cube(port, diagnostic)
            with session(port, board, version + (USERFS_SUFFIX if from_userfs else SUFFIX)) as (client, hello):
                for part, data in inputs.items():
                    client.upload(part, data)
                    if client.stat(part).size != len(data):
                        raise RuntimeError(f"incomplete Object Gate model fixture upload for {part}")
                context = {"event": "object_gate_context", "board": board, "hello": hello, **provenance}
                trace.write(json.dumps(context) + "\n")
            collect_runs(port, board, name, source, trace, from_userfs=from_userfs)
        finally:
            restore(port, board)
            with session(port, board, version) as (client, hello):
                for entry in client.list_files():
                    if entry.name in temporary:
                        client.delete(entry.name)
                final = files(client)
            trace.write(json.dumps({"event": "object_gate_restoration", "hello": hello,
                                    "preserved": final == original}) + "\n")
            if final != original:
                raise RuntimeError("the restored image did not retain the original USERFS contents")

    with trace_path.open("x", encoding="utf-8", newline="\n") as trace:
        trace.write(capture.read_text(encoding="utf-8"))
    target["object_gate"] = provenance
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
    manifest["traces_sha256"][fixture["id"]] = digest(trace_path)
    write_json(manifest_path, manifest)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--port")
    parser.add_argument("--userfs-model", action="store_true", help="use the same model package from temporary USERFS files on Cube")
    args = parser.parse_args()
    if args.bundle is None and args.port is None:
        build(args.records, from_userfs=args.userfs_model)
    elif args.bundle is not None and args.port:
        collect(args.records, args.bundle, args.port, from_userfs=args.userfs_model)
    else:
        parser.error("supply both --bundle and --port to collect")


if __name__ == "__main__":
    main()
