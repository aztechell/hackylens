"""Capture real K210 native wakeup-slot capacity and restart boundaries."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import time

from conformance.adapters.k210.diagnostic import binary_digest, build_diagnostic, load_ram, patch_text
from conformance.adapters.k210.launcher_probe import ACTIVE, files, restore, session, write_json
from conformance.runner.run import ROOT, digest, read_json

import hkflash
from sky_glide_bench import command


FIXTURE = ROOT / "conformance/fixtures/native_wakeups.json"
PROBE = Path(__file__).with_name("native_wakeup_probe.c")
APP = "firmware/src/apps/buttons/buttons_app.c"
DEBUG = "firmware/src/controllers/debug_controller.c"
IMAGE = "native-wakeups-probe.bin"
SUFFIX = "-q03-wakeups"


def instrument(stage: Path) -> None:
    marker = "static hk_result_t buttons_event(\n"
    patch_text(stage / APP, marker, PROBE.read_text(encoding="utf-8") + "\n" + marker)
    marker = "    if(!event)\n        return HK_ERR_INVALID_ARGUMENT;\n"
    patch_text(stage / APP, marker, marker + "    q03_wake_event(ctx, event);\n")
    marker = "void debug_uart_handle_command(const char *cmd)\n{"
    patch_text(stage / DEBUG, marker, "extern uint8_t q03_wake_command(const char *cmd);\n\n"
               + marker + "\n    if(q03_wake_command(cmd))\n        return;")


def build(records: Path) -> None:
    provenance = build_diagnostic(records, IMAGE, (APP, DEBUG), instrument, SUFFIX)
    write_json(records / "native-wakeups-build.json", {**provenance, "probe_source_sha256": digest(PROBE)})


def observe_callback(link, name: str, number: int) -> list[str]:
    command(link, f"Q03WAKE {name}", f"Q03WAKE QUEUED {number}")
    end = time.monotonic() + 3
    while time.monotonic() < end:
        lines = command(link, "Q03WAKE OBS", r"Q03WAKE READY \d+")
        if lines[-1] == f"Q03WAKE READY {number}":
            return lines
        time.sleep(0.03)
    raise TimeoutError(f"the native timer callback did not service {name}")


def launch(link, app: str) -> None:
    if command(link, f"HKAPP {app}", r"HKAPP (?:OK|ERROR)")[-1] != "HKAPP OK":
        raise RuntimeError("the native probe application did not launch")


def exercise(link, app: str, phases: dict) -> None:
    completion = r"Q03WAKE COMPLETE \w+ -?\d+ \d+"
    command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
    launch(link, app)
    phases["fill"] = observe_callback(link, "FILL", 1)
    phases["complete"] = command(link, "Q03WAKE SEND2", completion)
    phases["duplicate"] = command(link, "Q03WAKE SEND2", completion)
    phases["refill"] = observe_callback(link, "REFILL", 2)
    phases["cancel"] = observe_callback(link, "CANCEL", 3)
    phases["cancelled"] = command(link, "Q03WAKE SEND0", completion)
    phases["reused"] = command(link, "Q03WAKE SENDNEW", completion)
    phases["saved"] = command(link, "Q03WAKE SAVE3", r"Q03WAKE OLD \d+ -?\d+(?: \d+){4}")
    command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
    launch(link, app)
    phases["reopened"] = observe_callback(link, "FILL", 1)
    phases["old"] = command(link, "Q03WAKE SENDOLD", completion)
    phases["current"] = command(link, "Q03WAKE SEND3", completion)


def collect(records: Path, bundle: Path, port: str) -> None:
    fixture = read_json(FIXTURE)
    identity = read_json(records / "image.json")
    provenance = read_json(records / "native-wakeups-build.json")
    board, image = identity["board"], Path(identity["image"])
    version = read_json(image.with_suffix(".attestation.json"))["firmware_version"]
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    target = manifest["target"]
    fields = ("board", "image_sha256", "firmware_source_diff_sha256")
    if (any(identity[field] != target[field] for field in fields)
            or binary_digest(image) != provenance["image_sha256"] or provenance["image_sha256"] != identity["image_sha256"]
            or binary_digest(records / IMAGE) != provenance["diagnostic_sha256"]):
        raise ValueError("the native wakeup diagnostic differs from the declared target")
    trace = bundle / "traces" / f"{fixture['id']}.jsonl"
    if trace.exists():
        raise FileExistsError(trace)
    with session(port, board, version) as (client, _):
        original = files(client)
        runtime = client.status()
        if runtime.runtime_state in ACTIVE and (runtime.run_id != 1 or runtime.deadline_us):
            raise RuntimeError("a manually started program is active")
    survey = {"event": "native_wakeup_slots", **{field: identity[field] for field in fields}, **provenance,
              "fixture_sha256": digest(FIXTURE), "app": fixture["app"], "phases": {}}
    try:
        load_ram(port, board, records / IMAGE, records / "native-wakeups-ram.log")
        with session(port, board, version + SUFFIX) as (_, hello):
            survey["hello"] = hello
        with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.07) as link:
            exercise(link, fixture["app"], survey["phases"])
    finally:
        try:
            restore(port, board)
            with session(port, board, version) as (client, _):
                survey["userfs_restored"] = files(client) == original
        finally:
            write_json(records / "native-wakeups-observations.json", survey)
    with trace.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(json.dumps(survey) + "\n")
    target["native_wakeups"] = provenance
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
    manifest["traces_sha256"][fixture["id"]] = digest(trace)
    write_json(manifest_path, manifest)
    print(f"{board}: recorded physical wakeup capacity and restart observations", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--port")
    args = parser.parse_args()
    if args.bundle is None and args.port is None:
        build(args.records)
    elif args.bundle is not None and args.port:
        collect(args.records, args.bundle, args.port)
    else:
        parser.error("supply both --bundle and --port to collect")


if __name__ == "__main__":
    main()
