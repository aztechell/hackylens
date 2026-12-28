"""Observe build admission and persisted settings across two physical K210 configurations."""

from __future__ import annotations

import argparse
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time

from conformance.adapters.k210.diagnostic import binary_digest, build_diagnostic, load_ram, patch_text
from conformance.adapters.k210.launcher_probe import BOARDS, files, open_device, restore, session, write_json
from conformance.adapters.k210.native_only import SOURCE_PATHS
from conformance.adapters.k210.registry_elf import inspect
from conformance.runner.run import ROOT, digest, read_json
from tools import build_firmware

import hkflash
from sky_glide_bench import command


FIXTURE = ROOT / "conformance/fixtures/configuration_admission.json"
CONTROLLER = "firmware/src/controllers/debug_controller.c"
TAG_CONTROLLER = "firmware/src/apps/apriltag/apriltag_controller.c"
TAG_SETTINGS = "firmware/src/apps/apriltag/apriltag_settings.c"
PROBE_SOURCES = (CONTROLLER, TAG_CONTROLLER, TAG_SETTINGS)
PROBE = Path(__file__).with_suffix(".c")
OPTICAL = Path(__file__).with_name("configuration_optical.c")
FIELD = Path(__file__).with_name("configuration_frame.c")
RUNTIME = "firmware/src/controllers/camera_runtime_controller.c"
SUFFIX = "-q03-composition"
REDUCED_SUFFIX = "-q03-reduced"


def observe_rejection(board: str, fixture: dict) -> dict:
    args = ["full", "--board", board, "--require-app", fixture["required_app"],
            "--disable-capability", "hackylens.cap." + fixture["required_service"]]
    changes = []
    watching = True

    def audit(event, values) -> None:
        if not watching:
            return
        file_write = event == "open" and values[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC)
        if file_write or event in {"subprocess.Popen", "os.mkdir", "os.remove", "os.rename", "os.rmdir"}:
            changes.append(event)
            raise PermissionError("admission attempted dependent work")

    sys.addaudithook(audit)
    try:
        result = build_firmware.main(args)
    except (RuntimeError, PermissionError) as error:
        return {"event": "configuration_required", "arguments": args, "result": str(error), "effects": changes}
    finally:
        watching = False
    return {"event": "configuration_required", "arguments": args, "result": f"build returned {result}", "effects": changes}


def instrument(stage: Path) -> None:
    marker = "void debug_uart_handle_command(const char *cmd)\n{"
    patch_text(stage / CONTROLLER, marker, PROBE.read_text(encoding="utf-8") + "\n" + marker
               + "\n    if(q03_config_probe(cmd))\n        return;")
    marker = "static void draw_measurement(camera_view_present_t *present, uint64_t now_us)"
    patch_text(stage / TAG_CONTROLLER, marker, OPTICAL.read_text(encoding="utf-8") + "\n" + marker)
    marker = "uint8_t apriltag_settings_selected(uint16_t id)"
    patch_text(stage / TAG_SETTINGS, marker, '''uint8_t q03_config_select_zero(uint8_t selected)
{
    apriltag_settings_load();
    const uint8_t previous = g_selected[0] & 1U;
    g_selected[0] = (g_selected[0] & (uint8_t)~1U) | (selected != 0U);
    return previous;
}

''' + marker)


def build_reduced(records: Path, full: dict, fixture: dict) -> dict:
    board = build_firmware.load_board(full["board"])
    board = replace(board, data={**board.data, "releaseable": False})
    toolchain = build_firmware.find_toolchain_bin()
    sdk = build_firmware.find_sdk()
    full_elf = Path(full["elf"])
    project = full_elf.name + "_comp"
    name = full_elf.parent.name + "-reduced-config"
    output = Path(full["image"]).stem + "-reduced-config.bin"
    build_firmware.TARGETS["full"].update(project=project, build_dir=name, output=output)
    board_dir = ROOT / "build" / board.id
    selection = build_firmware.select_services(board, {fixture["disabled_app"]},
                                               {fixture["retained_app"], "micropython"}, {fixture["optional_service"]})
    originals = {board_dir / name: (board_dir / name).read_bytes() for name in ("composition.json", "capabilities.json")}
    try:
        build_firmware.service_bindings.write_artifacts(selection, board_dir)
        raw = build_firmware.build_target("full", board, sdk, toolchain, set(selection.disabled_apps),
                                          list(selection.exclusions), selection)
        capabilities = read_json(board_dir / "capabilities.json")
    finally:
        for path, data in originals.items():
            path.write_bytes(data)
    elf = board_dir / name / project
    objdump = next(toolchain.glob("riscv64-unknown-elf-objdump*"))
    registry = inspect(elf, raw.with_suffix(".attestation.json"), str(objdump))
    reduced = {**full, "image": str(raw), "elf": str(elf), "image_sha256": binary_digest(raw)}
    if registry["firmware_image_sha256"] != reduced["image_sha256"]:
        raise ValueError("reduced registry and image do not match")
    write_json(records / "image.json", reduced)
    return {"registry": registry, "capabilities": capabilities, "fallbacks": list(selection.optional_fallbacks)}


def instrument_field(stage: Path) -> None:
    instrument(stage)
    marker = "static uint8_t camera_runtime_present_preview("
    patch_text(stage / RUNTIME, marker, FIELD.read_text(encoding="utf-8") + "\n" + marker)
    marker = '    else if(strcmp(command, "Q03COPT") == 0)'
    patch_text(stage / CONTROLLER, marker, '''    else if(strcmp(command, "Q03CFIELD") == 0)
    {
        extern void q03_report_field(void);
        q03_report_field();
    }
''' + marker)


def reduced_diagnostic(records: Path, field: bool) -> dict:
    if not field:
        return build_diagnostic(records, "composition-probe.bin", PROBE_SOURCES, instrument, REDUCED_SUFFIX)
    result = build_diagnostic(records, "composition-probe.bin", (*PROBE_SOURCES, RUNTIME),
                              instrument_field, REDUCED_SUFFIX)
    return {**result, "preview_input": "synthetic-rgb565", "field_sha256": digest(FIELD),
            "instrument_sha256": digest(Path(__file__))}


def build(records: Path, *, field: bool = False) -> None:
    fixture = read_json(FIXTURE)
    full = read_json(records / "image.json")
    rev = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    diff = subprocess.check_output(["git", "diff", "--binary", "HEAD", "--", *SOURCE_PATHS], cwd=ROOT)
    if rev != full["revision"] or hashlib.sha256(diff).hexdigest() != full["firmware_source_diff_sha256"]:
        raise ValueError("current configuration sources do not match the installed image record")
    required = observe_rejection(full["board"], fixture)
    full_diag = build_diagnostic(records, "composition-probe.bin", PROBE_SOURCES, instrument, SUFFIX)
    reduced_dir = records / "reduced-config"
    reduced_dir.mkdir(exist_ok=True)
    reduced = build_reduced(reduced_dir, full, fixture)
    reduced_diag = reduced_diagnostic(reduced_dir, field)
    write_json(records / "configuration-build.json", {"full": full_diag, "reduced": {**reduced, **reduced_diag},
               "required": required, "probe_sha256": digest(PROBE), "optical_sha256": digest(OPTICAL),
               "fixture_sha256": digest(FIXTURE), "revision": rev})


def menu(link) -> list[list]:
    lines = command(link, "Q03CMENU", r"Q03CMENU \d+")
    entries = [[int(kind), identity] for _, kind, identity in
               (line.split(maxsplit=2) for line in lines if line.startswith("Q03CITEM "))]
    if len(entries) != int(lines[-1].split()[1]):
        raise RuntimeError("incomplete menu inventory")
    return entries


def observe_loaded(link, name: str, phase: str) -> dict:
    lines = command(link, f"Q03CLOAD {name}", r"Q03CLOAD \d+")
    count, = [int(line.split()[1]) for line in lines if line.startswith("Q03CPAYLOAD ")]
    _, identity, persistable, resolved, peer = command(link, "Q03CSTATE", r"Q03CSTATE \d+ \d+ \S+ \S+")[-1].split()
    return {"event": "configuration_loaded", "phase": phase, "payload_bytes": count,
            "load": int(lines[-1].split()[1]), "menu": menu(link), "autostart_id": int(identity),
            "persistable": int(persistable), "resolved": resolved, "peer": peer}


def optical(link, app: str) -> dict:
    launch = command(link, f"HKAPP {app}", r"HKAPP (OK|ERROR)")[-1]
    until = time.monotonic() + 7
    while time.monotonic() < until:
        response = command(link, "Q03COPT", r"Q03COPT (?:UNAVAILABLE|(?:\d+ ?){5})")[-1]
        if not response.endswith("UNAVAILABLE"):
            sensor, tag, distance, horizontal, previews = map(int, response.split()[1:])
            return {"launch": launch, "sensor": sensor, "tag": tag, "range_mm": distance,
                    "horizontal_mm": horizontal, "previews": previews}
        time.sleep(0.15)
    raise TimeoutError("calibrated AprilTag observation did not produce a result")


def collect(records: Path, bundle: Path, port: str) -> None:
    fixture = read_json(FIXTURE)
    full = read_json(records / "image.json")
    built = read_json(records / "configuration-build.json")
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    target = manifest["target"]
    board = full["board"]
    image = Path(full["image"])
    full_probe = records / "composition-probe.bin"
    reduced_probe = records / "reduced-config/composition-probe.bin"
    if (board not in BOARDS or board != target["board"] or full["revision"] != built["revision"]
            or full["revision"] != manifest["implementation_revision"]
            or full["firmware_source_diff_sha256"] != target["firmware_source_diff_sha256"]
            or binary_digest(image) != target["image_sha256"] or built["full"]["image_sha256"] != target["image_sha256"]
            or built["full"]["diagnostic_sha256"] != binary_digest(full_probe)
            or built["reduced"]["diagnostic_sha256"] != binary_digest(reduced_probe)
            or built["fixture_sha256"] != digest(FIXTURE)):
        raise ValueError("composition builds and installed target identity differ")
    trace = bundle / "traces" / f"{fixture['id']}.jsonl"
    if trace.exists():
        raise FileExistsError(trace)
    version = read_json(image.with_suffix(".json"))["firmware_version"]
    name = "q03cfg_" + secrets.token_hex(4) + ".bin"
    with session(port, board, version) as (client, hello):
        original = files(client)
    if name in original:
        raise ValueError("temporary configuration name is already in use")
    context = {"event": "configuration_context", "board": board, "hello": hello, "profile": name,
               "full_image_sha256": binary_digest(image), "full_probe_sha256": binary_digest(full_probe),
               "reduced_probe_sha256": binary_digest(reduced_probe)}
    events = [context, built["required"]]
    try:
        load_ram(port, board, full_probe, records / "composition-full-ram.log")
        with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.07) as link:
            context["original_menu"] = menu(link)
            context["save"] = command(link, f"Q03CSAVE {name}", r"Q03CSAVE \d+")[-1]
            client, context["diagnostic_hello"] = open_device(link, board, version + SUFFIX)
            try:
                saved = client.read_file(name)
                context["payload_sha256"] = hashlib.sha256(saved).hexdigest()
                (records / "configuration-fixture.bin").write_bytes(saved)
            finally:
                client.close()
            events.append(observe_loaded(link, name, "full"))

        # Re-enter the installed firmware before switching RAM images. The
        # saved fixture must survive the intervening reset unchanged.
        restore(port, board)
        with session(port, board, version) as (client, context["intermediate_hello"]):
            if hashlib.sha256(client.read_file(name)).hexdigest() != context["payload_sha256"]:
                raise ValueError("saved configuration changed at the intermediate reset")
        load_ram(port, board, reduced_probe, records / "composition-reduced-ram.log")
        with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.07) as link:
            client, reduced_hello = open_device(link, board, version + REDUCED_SUFFIX)
            try:
                observed = client.read_file(name)
            finally:
                client.close()
            reduced = observe_loaded(link, name, "reduced")
            events.append(reduced)
            reduced.update(hello=reduced_hello, payload_sha256=hashlib.sha256(observed).hexdigest())
            reduced["disabled_launch"] = command(link, f"HKAPP {fixture['disabled_app']}", r"HKAPP (OK|ERROR)")[-1]
            observation = optical(link, fixture["retained_app"])
            if "preview_input" in built["reduced"]:
                reply = command(link, "Q03CFIELD", r"Q03CFIELD(?: \d+){5}")[-1]
                observation.update(preview_input=built["reduced"]["preview_input"], field=reply)
            events.append({"event": "configuration_optical", **observation})
    finally:
        try:
            restore(port, board)
            with session(port, board, version) as (client, restored_hello):
                if any(entry.name == name for entry in client.list_files()):
                    client.delete(name)
                events.append({"event": "configuration_restored", "hello": restored_hello,
                               "userfs_restored": files(client) == original})
        finally:
            write_json(records / "configuration-observations.json", {"events": events})
    with trace.open("x", encoding="utf-8", newline="\n") as output:
        output.writelines(json.dumps(event) + "\n" for event in events)
    target["configuration_admission"] = built
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
    manifest["traces_sha256"][fixture["id"]] = digest(trace)
    write_json(manifest_path, manifest)
    print(f"{board}: configuration observations written", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--port")
    parser.add_argument("--calibration-field", action="store_true",
                        help="supply a deterministic RGB565 field in the reduced RAM probe only")
    args = parser.parse_args()
    if args.bundle is None and args.port is None:
        build(args.records, field=args.calibration_field)
    elif args.bundle is not None and args.port:
        collect(args.records, args.bundle, args.port)
    else:
        parser.error("supply both --bundle and --port to collect")


if __name__ == "__main__":
    main()
