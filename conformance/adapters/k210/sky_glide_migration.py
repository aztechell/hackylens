"""Collect a paired Sky Glide replay at the K210 LCD transfer boundary."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import secrets

from conformance.adapters.k210.diagnostic import binary_digest, build_diagnostic, load_ram, patch_text
from conformance.adapters.k210.launcher_probe import ACTIVE, files, open_device, restore, session, write_json
from conformance.adapters.k210.run_output import terminal_output
from conformance.runner.run import ROOT, digest, read_json
from tools import build_firmware

import hkflash
from sky_glide_bench import command, lines_until, source_for


FIXTURE = ROOT / "conformance/fixtures/sky_glide_migration.json"
TRANSFER = Path(__file__).with_name("sky_glide_transfer.c")
APP = "firmware/src/apps/sky_glide/sky_glide_app.c"
DEBUG = "firmware/src/controllers/debug_controller.c"
BRIDGE = "firmware/src/adapters/micropython/micropython_capability_bridge.c"
DISPLAY = "platforms/k210/capabilities/display_adapter.c"
IMAGE = "sky-glide-migration.bin"
BUILD = "sky-glide-migration-build.json"
SUFFIX = "-q03-sky"
END = r"Q03SKY END \d+ \d+ \d+ \d+ \d+"


def instrument(stage: Path) -> None:
    # Enable only the existing app-local benchmark. The game and renderer are unchanged.
    marker = '#include "sky_glide_game.h"'
    patch_text(stage / APP, marker, marker + "\n#define HK_SKY_GLIDE_BENCH 1\nextern void q03_sky_request(unsigned);")
    marker = "    size_t count = sky_game_scene(&app->game, app->width, rects);"
    patch_text(stage / APP, marker, marker + "\n    if(app->bench.mode == BENCH_BURST)\n        q03_sky_request(1U);")
    marker = "    case MICROPYTHON_BINDING_OP_DISPLAY_FRAME:\n    {"
    patch_text(stage / BRIDGE, marker, marker + "\n        extern void q03_sky_request(unsigned);\n        q03_sky_request(2U);")
    marker = "static hk_result_t transfer_rect("
    patch_text(stage / DISPLAY, marker, TRANSFER.read_text(encoding="utf-8") + "\n" + marker)
    marker = "    result = lcd_st7789_transport_begin(rect, deadline);\n    if(result != HK_OK)\n        return result;"
    patch_text(stage / DISPLAY, marker, marker + """
    const uint8_t q03_full = !rect->x && !rect->y && rect->width == LCD_W && rect->height == LCD_H;""")
    marker = "            *progress = 1U;\n        }\n    }\n    result = lcd_st7789_transport_end(deadline, cancel);"
    patch_text(stage / DISPLAY, marker, """            *progress = 1U;
        }
        if(q03_full)
            q03_sky_row(y, source);
    }
    result = lcd_st7789_transport_end(deadline, cancel);
    q03_sky_end(q03_full && result == HK_OK);""")
    marker = "void debug_uart_handle_command(const char *cmd)\n{"
    patch_text(stage / DEBUG, marker, '#include <stdlib.h>\nextern void q03_sky_dump(int);\n' + marker + """
    if(strncmp(cmd, "Q03SKY ", 7U) == 0)
    {
        q03_sky_dump(atoi(cmd + 7U));
        return;
    }""")


def fingerprints(case: dict) -> dict:
    return {"fixture_sha256": digest(FIXTURE), "adapter_sha256": digest(Path(__file__)),
            "transfer_sha256": digest(TRANSFER), "prototype_sha256": digest(ROOT / case["prototype"]),
            "native_sources": {p: digest(ROOT / p) for p in case["native"]},
            "uploaded_sha256": hashlib.sha256(source_for(case["mode"], case["presentation"])).hexdigest()}


def build(records: Path) -> None:
    case = read_json(FIXTURE)
    identity = read_json(records / "image.json")
    stage = build_firmware.find_sdk() / "src" / Path(identity["elf"]).name
    inputs = fingerprints(case)
    if any(digest(stage / path) != sha for path, sha in inputs["native_sources"].items()):
        raise ValueError("staged Sky Glide sources differ from the recorded checkout")
    proof = build_diagnostic(records, IMAGE, (APP, DEBUG, DISPLAY, BRIDGE), instrument, SUFFIX)
    write_json(records / BUILD, {**inputs, **proof, "changes": [
        "Menu startup and diagnostic version", "Enable Sky Glide's existing burst replay",
        "Observe native renders, script DISPLAY_FRAME requests and completed LCD bytes",
        "Read the samples over debug UART"]})


def capture(link, run: dict, case: dict) -> None:
    rows = run["frames"] = []
    for start in range(0, case["frames"], 16):
        page = command(link, f"Q03SKY {start}", END)
        if start and page[-1] != run["end"]:
            raise RuntimeError("LCD trace changed during readback")
        run["end"] = page[-1]
        rows.extend(row for row in page if row.startswith("Q03F "))


def exercise(link, event: dict, case: dict, name: str, source: bytes) -> None:
    board, version = event["board"], event["hello"]["firmware_version"]
    client, _ = open_device(link, board, version)
    try:
        client.upload(name, source)
        readback = b"".join(client.read_file(name, off, min(512, len(source) - off))
                            for off in range(0, len(source), 512))
        event["readback_sha256"] = hashlib.sha256(readback).hexdigest()
        if readback != source:
            raise RuntimeError("the uploaded prototype differs from the selected replay")
    finally:
        client.close()
    for route in case["routes"]:
        run = {"route": route}
        event["runs"].append(run)
        command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
        command(link, "Q03SKY -1", "Q03SKY RESET")
        if route == "native":
            run["launch"] = command(link, "HKAPP sky-glide", "HKAPP OK")[-1]
            run["armed"] = command(link, "HKSGBURST", "SG ARMED")[-1]
            run["result"] = lines_until(link, r"SG BURST \d+ \d+ \d+", 80)[-1]
        else:
            client, _ = open_device(link, board, version)
            try:
                run_id = run["run_id"] = client.run(name, time_limit_ms=90000)
                status, text = terminal_output(client, run_id, 95)
                run["terminal"] = asdict(status)
                run["result"] = text.strip()
            finally:
                client.close()
        capture(link, run, case)
        print(route, run["end"], flush=True)
    command(link, "HKMENU", r"\[SHELL\] screen MENU .*")


def collect(records: Path, bundle: Path, port: str) -> None:
    case = read_json(FIXTURE)
    identity = read_json(records / "image.json")
    proof = read_json(records / BUILD)
    path = bundle / "progressive-manifest.json"
    manifest = read_json(path)
    target = manifest["target"]
    board, image = identity["board"], Path(identity["image"])
    attestation = read_json(image.with_suffix(".attestation.json"))
    version = attestation["firmware_version"]
    fields = ("board", "image_sha256", "firmware_source_diff_sha256")
    if (any(identity[k] != target[k] for k in fields)
            or identity["revision"] != manifest["implementation_revision"]
            or attestation["board_id"] != board or attestation["image"]["sha256"] != identity["image_sha256"]
            or not {"sky-glide", "micropython"} <= set(attestation["composition"]["enabled_apps"])
            or binary_digest(image) != proof["image_sha256"] or proof["image_sha256"] != identity["image_sha256"]
            or binary_digest(Path(identity["elf"])) != proof["release_elf_sha256"]
            or binary_digest(records / IMAGE) != proof["diagnostic_sha256"]
            or any(proof[k] != v for k, v in fingerprints(case).items())):
        raise ValueError("Sky Glide diagnostic does not match the target build or replay sources")
    name = f"q03sky_{secrets.token_hex(4)}.py"
    source = source_for(case["mode"], case["presentation"])
    with session(port, board, version) as (client, hello):
        original, state = files(client), client.status()
        if name in original or (state.runtime_state in ACTIVE and (state.run_id != 1 or state.deadline_us)):
            raise RuntimeError("probe would replace a file or interrupt an unrelated script")
    event = {"event": "sky_glide_replay", "proof": proof, "installed": hello, "runs": [],
             "board": board, "firmware_source_diff_sha256": identity["firmware_source_diff_sha256"]}
    try:
        load_ram(port, board, records / IMAGE, records / "sky-glide-ram.log")
        with session(port, board, version + SUFFIX) as (_, event["hello"]):
            pass
        with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.07) as link:
            exercise(link, event, case, name, source)
    finally:
        try:
            restore(port, board)
            with session(port, board, version) as (client, restored):
                if any(entry.name == name for entry in client.list_files()):
                    client.delete(name)
                event["userfs_restored"] = files(client) == original
                event["restored"] = restored
        finally:
            write_json(records / "sky-glide-hardware.json", event)
    trace = bundle / "traces" / f"{case['id']}.jsonl"
    trace.write_text(json.dumps(event) + "\n", encoding="utf-8", newline="\n")
    target["sky_glide"] = proof
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
    manifest["traces_sha256"][case["id"]] = digest(trace)
    write_json(path, manifest)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("--port")
    parser.add_argument("--bundle", type=Path)
    args = parser.parse_args()
    if args.bundle and args.port:
        collect(args.records, args.bundle, args.port)
    elif not args.bundle and not args.port:
        build(args.records)
    else:
        parser.error("supply both --port and --bundle for collection")


if __name__ == "__main__":
    main()
