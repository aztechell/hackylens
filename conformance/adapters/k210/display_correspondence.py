"""Collect paired Display scenes and script exception cleanup from physical K210 boards."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import secrets

from conformance.adapters.k210.diagnostic import binary_digest, build_diagnostic, load_ram, patch_text
from conformance.adapters.k210.launcher_probe import ACTIVE, files, open_device, restore, session, write_json
from conformance.adapters.k210.micropython_pressure import observe, output
from conformance.adapters.k210.run_output import terminal_output
from conformance.runner.run import ROOT, digest, read_json

import hkflash
from sky_glide_bench import command, lines_until


FIXTURE = ROOT / "conformance/fixtures/display_correspondence.json"
PROBE = Path(__file__).with_name("display_correspondence_probe.c")
TRANSFER = Path(__file__).with_name("display_correspondence_transfer.c")
SCRIPT = Path(__file__).with_name("display_correspondence_script.py")
APP = "firmware/src/apps/buttons/buttons_app.c"
DEBUG = "firmware/src/controllers/debug_controller.c"
DISPLAY = "platforms/k210/capabilities/display_adapter.c"
IMAGE = "display-correspondence.bin"
BUILD = "display-correspondence-build.json"
SUFFIX = "-q03-display"
SNAPSHOT = r"Q03DSPCRC \d+ \d+ [a-fA-F\d]{8}(?: [a-fA-F\d]{4})+ transfers=\d+ pending=[01]"
STAGES = ("staged", "presented", "atomic", "rejected", "replayed")


def script_source(fixture: dict) -> bytes:
    shapes = [(shape["filled"], *shape["rect"], shape["color"]) for shape in fixture["shapes"]]
    return (f"BACKGROUND = {fixture['background']}\nHOLD_MS = {fixture['hold_ms']}\nSHAPES = {shapes!r}\n\n"
            + SCRIPT.read_text(encoding="utf-8")).encode("utf-8")


def instrument(stage: Path, fixture: dict) -> None:
    shapes = ["    {{" + ", ".join(map(str, shape["rect"])) + "}, "
              + f"{shape['color']}, {int(shape['filled'])}" + "}," for shape in fixture["shapes"]]
    scene = (f"enum {{ Q03_DISP_BASE = {fixture['base']}, Q03_DISP_BACKGROUND = {fixture['background']} }};\n"
             "static const struct { hk_display_rect_t rect; uint16_t color; uint8_t filled; } q03_display_shapes[] = {\n"
             + "\n".join(shapes) + "\n};\n\n")
    marker = "static hk_result_t buttons_render(\n    const hk_app_context_t *ctx, hk_app_surface_t surface)\n{"
    patch_text(stage / APP, marker, scene + PROBE.read_text(encoding="utf-8") + "\n" + marker
               + "\n    if(q03_display_scene)\n        return q03_display_render(surface);")
    points = "static const int q03_display_points[][2] = {" + ", ".join(
        "{" + ", ".join(map(str, point)) + "}" for point in fixture["sample_points"]
    ) + "};\n\n"
    marker = "static hk_result_t transfer_rect("
    patch_text(stage / DISPLAY, marker, points + TRANSFER.read_text(encoding="utf-8") + "\n" + marker)
    marker = "    result = lcd_st7789_transport_begin(rect, deadline);\n    if(result != HK_OK)\n        return result;"
    patch_text(stage / DISPLAY, marker, marker + "\n    const uint8_t q03_full = !rect->x && !rect->y &&"
               " rect->width == LCD_W && rect->height == LCD_H;\n    uint8_t q03_wrote = 0U;\n"
               "    if(q03_full)\n        q03_display_pending.crc = 0U;")
    marker = "            *progress = 1U;\n        }\n    }\n    result = lcd_st7789_transport_end(deadline, cancel);"
    patch_text(stage / DISPLAY, marker, """            *progress = 1U;
            if(!q03_wrote)
            {
                q03_wrote = 1U;
                q03_display_transfers++;
                q03_display_unrecorded = 1U;
            }
        }
        if(q03_full)
            q03_display_row(y, source);
    }
    result = lcd_st7789_transport_end(deadline, cancel);
    if(result == HK_OK && q03_full)
    {
        q03_display_completed = q03_display_pending;
        q03_display_unrecorded = 0U;
    }""")
    marker = "void debug_uart_handle_command(const char *cmd)\n{"
    patch_text(stage / DEBUG, marker, '#include <stdio.h>\n\nextern void q03_display_arm(unsigned scene);\n'
               'extern void q03_display_sample(void);\n\n' + marker + '''
    if(strcmp(cmd, "Q03DSPSNAP") == 0)
    {
        q03_display_sample();
        return;
    }
    if(strcmp(cmd, "Q03DSPBASE") == 0)
    {
        q03_display_arm(1);
        puts("Q03DSPBASE OK");
        return;
    }
    if(strcmp(cmd, "Q03DSPSCENE") == 0)
    {
        q03_display_arm(2);
        puts("Q03DSPSCENE OK");
        return;
    }''')


def fingerprints() -> dict:
    return {"adapter_sha256": digest(Path(__file__)), "probe_sha256": digest(PROBE),
            "transfer_sha256": digest(TRANSFER), "script_template_sha256": digest(SCRIPT),
            "fixture_sha256": digest(FIXTURE)}


def build(records: Path) -> None:
    fixture = read_json(FIXTURE)
    provenance = build_diagnostic(records, IMAGE, (APP, DEBUG, DISPLAY), lambda stage: instrument(stage, fixture), SUFFIX)
    write_json(records / BUILD, {**provenance, **fingerprints()})


def snapshot(link) -> str:
    return command(link, "Q03DSPSNAP", SNAPSHOT)[-1]


def native_scene(link, event: dict, scene: str, mode: int) -> None:
    command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
    command(link, "Q03DSP" + scene.upper(), "Q03DSP" + scene.upper() + " OK")
    logs = command(link, "HKAPP buttons", "HKAPP OK")
    pattern = rf"Q03DSPDRAW {mode} \d+ \d+ -?\d+"
    if not any(line.startswith(f"Q03DSPDRAW {mode} ") for line in logs):
        lines_until(link, pattern, timeout=5, capture=logs)
    event["native"][scene] = {"log": logs, "frame": snapshot(link)}


def wait_stage(client, run_id: int, stage: str, timeout: float) -> None:
    marker = f"Q03DSP {stage}"
    observe(client, lambda status: marker in output(client, run_id).splitlines()
            or status.runtime_state not in ACTIVE, timeout=timeout)
    if marker not in output(client, run_id).splitlines():
        raise RuntimeError(f"script stopped before {stage}: {output(client, run_id)}")


def script_trial(link, event: dict, board: str, version: str, name: str, source: bytes, fixture: dict) -> None:
    timeout = fixture["hold_ms"] / 1000 + 5
    capture = event["script"]
    client, _ = open_device(link, board, version)
    try:
        client.upload(name, source)
        capture["source_sha256"] = hashlib.sha256(client.read_file(name)).hexdigest()
        run_id = client.run(name, time_limit_ms=fixture["hold_ms"] * len(STAGES) + 15000)
        capture["run_id"] = run_id
        wait_stage(client, run_id, "staged", timeout)
    finally:
        client.close()
    capture["staged"] = snapshot(link)
    for stage in STAGES[1:]:
        client, _ = open_device(link, board, version)
        try:
            wait_stage(client, run_id, stage, timeout)
        finally:
            client.close()
        capture[stage] = snapshot(link)
    client, _ = open_device(link, board, version)
    try:
        status, text = terminal_output(client, run_id, timeout)
        capture["terminal"] = asdict(status)
        capture["stdout_bytes"] = len(text.encode("utf-8"))
        capture["output"] = text.splitlines()
        client.delete(name)
    finally:
        client.close()
    capture["retired"] = snapshot(link)


def collect(records: Path, bundle: Path, port: str) -> None:
    identity = read_json(records / "image.json")
    image = Path(identity["image"])
    attestation = read_json(image.with_suffix(".attestation.json"))
    provenance = read_json(records / BUILD)
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    target = manifest["target"]
    fields = ("board", "image_sha256", "firmware_source_diff_sha256")
    if (any(identity[field] != target[field] for field in fields)
            or identity["revision"] != manifest["implementation_revision"]
            or attestation["board_id"] != identity["board"]
            or attestation["image"]["sha256"] != identity["image_sha256"]
            or binary_digest(image) != provenance["image_sha256"]
            or binary_digest(Path(identity["elf"])) != provenance["release_elf_sha256"]
            or binary_digest(records / IMAGE) != provenance["diagnostic_sha256"]
            or any(provenance[key] != value for key, value in fingerprints().items())):
        raise ValueError("Display diagnostic inputs do not match the exact target")
    board, version = identity["board"], attestation["firmware_version"]
    diagnostic_version = version + SUFFIX
    name = f"q03display_{secrets.token_hex(4)}.py"
    fixture = read_json(FIXTURE)
    source = script_source(fixture)
    with session(port, board, version) as (client, _):
        original = files(client)
        state = client.status()
        if name in original or (state.runtime_state in ACTIVE and (state.run_id != 1 or state.deadline_us)):
            raise RuntimeError("Display probe would interrupt an unrelated script or reuse a filename")
    event = {"event": "display_correspondence", **provenance, **{field: identity[field] for field in fields},
             "native": {}, "script": {}, "script_sha256": hashlib.sha256(source).hexdigest()}
    try:
        load_ram(port, board, records / IMAGE, records / "display-correspondence-ram.log")
        with session(port, board, diagnostic_version) as (_, event["hello"]):
            pass
        with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.07) as link:
            native_scene(link, event, "scene", 2)
            native_scene(link, event, "base", 1)
            script_trial(link, event, board, diagnostic_version, name, source, fixture)
            command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
    except (OSError, RuntimeError, ValueError) as error:
        event["collector_error"] = str(error)
    finally:
        try:
            restore(port, board)
            with session(port, board, version) as (client, _):
                if any(entry.name == name for entry in client.list_files()):
                    client.delete(name)
                event["userfs_restored"] = files(client) == original
        finally:
            write_json(records / "display-correspondence-hardware.json", event)
    if "hello" not in event:
        raise RuntimeError(event.get("collector_error", "the Display diagnostic did not connect"))
    trace = bundle / "traces" / f"{fixture['id']}.jsonl"
    trace.write_text(json.dumps(event) + "\n", encoding="utf-8", newline="\n")
    target["display_correspondence"] = {**provenance, "firmware_version": diagnostic_version,
                                        "script_sha256": event["script_sha256"]}
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
    manifest["traces_sha256"][fixture["id"]] = digest(trace)
    write_json(manifest_path, manifest)
    print(f"{board}: recorded paired Display effects and exception cleanup", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--port")
    args = parser.parse_args()
    if args.bundle and args.port:
        collect(args.records, args.bundle, args.port)
    elif not args.bundle and not args.port:
        build(args.records)
    else:
        parser.error("supply both --bundle and --port to collect")


if __name__ == "__main__":
    main()
