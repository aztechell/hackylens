"""Measure Display command and text pool boundaries on a physical K210 target."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import secrets

from conformance.adapters.k210 import display_correspondence as display
from conformance.adapters.k210.diagnostic import binary_digest, build_diagnostic, load_ram, patch_text
from conformance.adapters.k210.launcher_probe import ACTIVE, files, open_device, restore, session, write_json
from conformance.adapters.k210.micropython_pressure import observe, output
from conformance.runner.run import ROOT, digest, read_json

import hkflash
from sky_glide_bench import command


FIXTURE = ROOT / "conformance/fixtures/display_limits.json"
NATIVE = Path(__file__).with_name("display_limits_native.c")
SCRIPT = Path(__file__).with_name("display_limits_script.py")
IMAGE = "display-limits.bin"
BUILD = "display-limits-build.json"
SUFFIX = "-q03-display-limits"
STAGES = ("commands-ready", "commands-rejected", "commands-full", "commands-presented",
          "text-ready", "text-rejected", "text-presented")
STAGED = {"commands-ready", "commands-rejected", "commands-full", "text-ready", "text-rejected"}


def script_source(fixture: dict) -> bytes:
    constants = ("commands", "text_bytes", "text_chunk", "hold_ms", "background", "text_background",
                 "first_rect", "last_rect", "forbidden_rects")
    header = "\n".join(f"{key.upper()} = {fixture[key]!r}" for key in constants)
    return (header + "\n\n" + SCRIPT.read_text(encoding="utf-8")).encode("utf-8")


def instrument(stage: Path, fixture: dict) -> None:
    display.instrument(stage, read_json(display.FIXTURE))
    constants = (f"enum {{ Q03_LIMIT_BG = {fixture['background']}, "
                 f"Q03_LIMIT_TEXT_BG = {fixture['text_background']}, "
                 f"Q03_LIMIT_COMMANDS = {fixture['commands']}, Q03_LIMIT_TEXT_BYTES = {fixture['text_bytes']} }};\n")
    for name, rect in (("first", fixture["first_rect"]), ("last", fixture["last_rect"]),
                       ("forbidden", fixture["forbidden_rects"][0])):
        constants += f"static const uint16_t q03_limit_{name}_rect[5] = {{" + ", ".join(map(str, rect)) + "};\n"
    marker = "static hk_result_t buttons_render("
    patch_text(stage / display.APP, marker, constants + "\n" + NATIVE.read_text(encoding="utf-8") + "\n" + marker)
    marker = "    if(q03_display_scene)\n        return q03_display_render(surface);"
    patch_text(stage / display.APP, marker,
               "    if(q03_display_scene >= 3U)\n        return q03_display_limits_render(surface);\n" + marker)
    marker = "static hk_result_t transfer_rect("
    patch_text(stage / display.DISPLAY, marker, '''void q03_display_stage_usage(void)
{
    printf("Q03DSPUSAGE %u %u\\r\\n", (unsigned)s_display.stage.command_count,
           (unsigned)s_display.stage.text_bytes);
}

''' + marker)
    marker = '    if(strcmp(cmd, "Q03DSPSNAP") == 0)'
    patch_text(stage / display.DEBUG, marker, '''    extern void q03_display_stage_usage(void);
    if(strcmp(cmd, "Q03DSPUSAGE") == 0)
    {
        q03_display_stage_usage();
        return;
    }
    if(strcmp(cmd, "Q03DSPCOMMANDS") == 0)
    {
        q03_display_arm(3);
        puts("Q03DSPCOMMANDS OK");
        return;
    }
    if(strcmp(cmd, "Q03DSPTEXT") == 0)
    {
        q03_display_arm(4);
        puts("Q03DSPTEXT OK");
        return;
    }
''' + marker)


def fingerprints() -> dict:
    return {"adapter_sha256": digest(Path(__file__)), "native_sha256": digest(NATIVE),
            "script_template_sha256": digest(SCRIPT), "fixture_sha256": digest(FIXTURE),
            "panel_adapter_sha256": digest(Path(display.__file__)), "panel_probe_sha256": digest(display.PROBE),
            "panel_transfer_sha256": digest(display.TRANSFER), "panel_fixture_sha256": digest(display.FIXTURE)}


def build(records: Path) -> None:
    fixture = read_json(FIXTURE)
    provenance = build_diagnostic(records, IMAGE, (display.APP, display.DEBUG, display.DISPLAY),
                                  lambda stage: instrument(stage, fixture), SUFFIX)
    write_json(records / BUILD, {**provenance, **fingerprints()})


def script_trial(link, capture: dict, board: str, version: str, name: str, source: bytes, hold_ms: int) -> None:
    timeout = hold_ms / 1000 + 5
    client, _ = open_device(link, board, version)
    try:
        client.upload(name, source)
        capture["source_sha256"] = hashlib.sha256(client.read_file(name)).hexdigest()
        run_id = client.run(name, time_limit_ms=hold_ms * len(STAGES) + 20000)
        capture["run_id"] = run_id
    finally:
        client.close()
    for stage in STAGES:
        client, _ = open_device(link, board, version)
        try:
            display.wait_stage(client, run_id, stage, timeout)
        finally:
            client.close()
        capture[stage] = {"frame": display.snapshot(link)}
        if stage in STAGED:
            capture[stage]["usage"] = command(link, "Q03DSPUSAGE", r"Q03DSPUSAGE \d+ \d+")[-1]
    client, _ = open_device(link, board, version)
    try:
        capture["terminal"] = asdict(observe(client, lambda status: status.runtime_state not in ACTIVE, timeout))
        client.poll(0.12)
        capture["output"] = output(client, run_id).splitlines()
        client.delete(name)
    finally:
        client.close()
    capture["retired"] = display.snapshot(link)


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
        raise ValueError("Display limit diagnostic inputs do not match the exact target")
    board, version = identity["board"], attestation["firmware_version"]
    diagnostic_version = version + SUFFIX
    name = f"q03dsplimit_{secrets.token_hex(4)}.py"
    fixture = read_json(FIXTURE)
    source = script_source(fixture)
    with session(port, board, version) as (client, _):
        original = files(client)
        state = client.status()
        if name in original or (state.runtime_state in ACTIVE and (state.run_id != 1 or state.deadline_us)):
            raise RuntimeError("Display limit probe would interrupt an unrelated script or reuse a filename")
    event = {"event": "display_limits", **provenance, **{field: identity[field] for field in fields},
             "native": {}, "script": {}, "script_sha256": hashlib.sha256(source).hexdigest()}
    try:
        load_ram(port, board, records / IMAGE, records / "display-limits-ram.log")
        with session(port, board, diagnostic_version) as (_, event["hello"]):
            pass
        with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.07) as link:
            for scene, mode in (("commands", 3), ("text", 4), ("base", 1)):
                display.native_scene(link, event, scene, mode)
            script_trial(link, event["script"], board, diagnostic_version, name, source, fixture["hold_ms"])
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
            write_json(records / "display-limits-hardware.json", event)
    if "hello" not in event:
        raise RuntimeError(event.get("collector_error", "the Display limit diagnostic did not connect"))
    trace = bundle / "traces" / f"{fixture['id']}.jsonl"
    trace.write_text(json.dumps(event) + "\n", encoding="utf-8", newline="\n")
    target["display_limits"] = {**provenance, "firmware_version": diagnostic_version,
                                 "script_sha256": event["script_sha256"]}
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
    manifest["traces_sha256"][fixture["id"]] = digest(trace)
    write_json(manifest_path, manifest)
    print(f"{board}: recorded Display command and text limits", flush=True)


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
