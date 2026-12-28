"""Observe matched Lights operations and cross-route claims on K210 timers."""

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
from conformance.runner.run import ROOT, digest, read_json

import hkflash
from sky_glide_bench import command, lines_until


FIXTURE = ROOT / "conformance/fixtures/lights_correspondence.json"
NATIVE = Path(__file__).with_name("lights_correspondence_native.c")
PWM = Path(__file__).with_name("lights_correspondence_pwm.c")
SCRIPT = Path(__file__).with_name("lights_correspondence_script.py")
APP = "firmware/src/apps/buttons/buttons_app.c"
HAL = "platforms/k210/hal/hal_pwm.c"
DEBUG = "firmware/src/controllers/debug_controller.c"
IMAGE = "lights-correspondence.bin"
BUILD = "lights-correspondence-build.json"
SUFFIX = "-q03-lights"
SNAPSHOT = r"Q03PWMSNAP(?: \d+){21}"


def script_source(fixture: dict, *, conflict: bool) -> bytes:
    levels = ([("conflict", 12, (17, 33, 129))] if conflict else
              [(row["phase"], row["illumination"], tuple(row["rgb"])) for row in fixture["levels"]])
    return (f"LEVELS = {levels!r}\nHOLD_MS = {0 if conflict else fixture['hold_ms']}\n\n"
            + SCRIPT.read_text(encoding="utf-8")).encode("utf-8")


def instrument(stage: Path, fixture: dict) -> None:
    levels = []
    for row in fixture["levels"]:
        illumination = row["illumination"] * 10
        rgb = [(value * 1000 + 127) // 255 for value in row["rgb"]]
        levels.append("    {" + ", ".join(map(str, (illumination, *rgb))) + "},")
    values = "static const uint16_t q03_light_levels[][4] = {\n" + "\n".join(levels) + "\n};\n\n"
    marker = "static hk_result_t buttons_event("
    patch_text(stage / APP, marker, '#include <hackylens/capability/lights.h>\n\n' + values
               + NATIVE.read_text(encoding="utf-8") + "\n" + marker)
    marker = "    if(event->kind == HK_APP_EVENT_TIMER)\n    {"
    patch_text(stage / APP, marker, marker + "\n        q03_light_native(ctx);")

    marker = "void hal_pwm_init(uint8_t device)"
    patch_text(stage / HAL, marker, PWM.read_text(encoding="utf-8") + "\n" + marker)
    for signature in ("void hal_pwm_set(uint8_t device, uint8_t channel, double frequency_hz, double duty)",
                      "void hal_pwm_enable(uint8_t device, uint8_t channel, uint8_t enabled)"):
        marker = signature + "\n{"
        patch_text(stage / HAL, marker, marker + "\n    q03_pwm_writes[device][channel]++;")

    marker = "void debug_uart_handle_command(const char *cmd)\n{"
    patch_text(stage / DEBUG, marker, '#include <stdio.h>\n\nextern void q03_light_queue(unsigned step);\n'
               'extern void q03_pwm_snapshot(void);\n\n' + marker + r'''
    unsigned step;
    if(strcmp(cmd, "Q03PWMSNAP") == 0)
    {
        q03_pwm_snapshot();
        return;
    }
    if(sscanf(cmd, "Q03LIGHTSTEP %u", &step) == 1 && step < 32U)
    {
        q03_light_queue(step);
        printf("Q03LIGHTQUEUED %u\r\n", step);
        return;
    }''')


def fingerprints() -> dict:
    return {"adapter_sha256": digest(Path(__file__)), "native_sha256": digest(NATIVE),
            "pwm_sha256": digest(PWM), "script_template_sha256": digest(SCRIPT),
            "fixture_sha256": digest(FIXTURE)}


def build(records: Path) -> None:
    fixture = read_json(FIXTURE)
    data = build_diagnostic(records, IMAGE, (APP, HAL, DEBUG), lambda stage: instrument(stage, fixture), SUFFIX)
    write_json(records / BUILD, {**data, **fingerprints()})


def snapshot(link) -> str:
    return command(link, "Q03PWMSNAP", SNAPSHOT)[-1]


def native_step(link, index: int) -> dict:
    command(link, f"Q03LIGHTSTEP {index}", f"Q03LIGHTQUEUED {index}")
    result = lines_until(link, rf"Q03LIGHTRESULT {index} -?\d+ -?\d+", timeout=5)[-1]
    return {"status": result, "pwm": snapshot(link)}


def terminal(client, run_id: int, timeout: float) -> dict:
    state = observe(client, lambda status: status.run_id == run_id and status.runtime_state not in ACTIVE, timeout)
    client.poll(0.12)
    return {"terminal": asdict(state), "output": output(client, run_id).splitlines()}


def wait_stage(client, run_id: int, phase: str, timeout: float) -> None:
    marker = f"Q03LIGHT stage {phase}"
    observe(client, lambda state: marker in output(client, run_id).splitlines()
            or (state.run_id == run_id and state.runtime_state not in ACTIVE), timeout)
    if marker not in output(client, run_id).splitlines():
        raise RuntimeError(f"script stopped before {phase}: {output(client, run_id)}")


def install_script(client, name: str, source: bytes) -> str:
    client.upload(name, source)
    return hashlib.sha256(client.read_file(name)).hexdigest()


def exercise(link, event: dict, board: str, version: str, fixture: dict, names: tuple[str, str]) -> None:
    conflict_name, levels_name = names
    phases = [row["phase"] for row in fixture["levels"]]
    claim_only = len(phases)
    timeout = fixture["hold_ms"] / 1000 + 5
    command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
    client, event["hello"] = open_device(link, board, version)
    try:
        for name, conflict in ((conflict_name, True), (levels_name, False)):
            key = "conflict" if conflict else "levels"
            event["uploaded"][key] = install_script(client, name, script_source(fixture, conflict=conflict))
    finally:
        client.close()

    event["baseline"] = snapshot(link)
    command(link, "HKAPP buttons", "HKAPP OK")
    for index, phase in enumerate(phases):
        event["native"][phase] = native_step(link, index)
    client, _ = open_device(link, board, version)
    try:
        run_id = client.run(conflict_name, time_limit_ms=5000)
        event["script_conflict"] = {"run_id": run_id, **terminal(client, run_id, 7)}
    finally:
        client.close()
    event["script_conflict"]["pwm"] = snapshot(link)
    command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
    event["native_released"] = snapshot(link)

    command(link, "HKAPP buttons", "HKAPP OK")
    client, _ = open_device(link, board, version)
    try:
        run_id = client.run(levels_name, time_limit_ms=fixture["hold_ms"] * len(phases) + 15000)
        event["script"]["run_id"] = run_id
        wait_stage(client, run_id, phases[0], timeout)
    finally:
        client.close()
    event["script"][phases[0]] = snapshot(link)
    event["native_conflict"] = native_step(link, claim_only)
    for phase in phases[1:]:
        client, _ = open_device(link, board, version)
        try:
            wait_stage(client, run_id, phase, timeout)
        finally:
            client.close()
        event["script"][phase] = snapshot(link)
    client, _ = open_device(link, board, version)
    try:
        event["script"].update(terminal(client, run_id, timeout))
    finally:
        client.close()
    event["script_released"] = snapshot(link)
    event["native_retry"] = native_step(link, 0)
    command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
    event["retry_released"] = snapshot(link)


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
        raise ValueError("Lights diagnostic does not match the exact target")
    board, version = identity["board"], attestation["firmware_version"]
    diagnostic_version = version + SUFFIX
    fixture = read_json(FIXTURE)
    names = tuple(f"q03light_{secrets.token_hex(4)}.py" for _ in range(2))
    with session(port, board, version) as (client, _):
        original = files(client)
        state = client.status()
        if any(name in original for name in names) or (state.runtime_state in ACTIVE and
                                                        (state.run_id != 1 or state.deadline_us)):
            raise RuntimeError("Lights probe would interrupt an unrelated script or reuse a filename")
    event = {"event": "lights_correspondence", **provenance, **{field: identity[field] for field in fields},
             "native": {}, "script": {}, "uploaded": {}}
    try:
        load_ram(port, board, records / IMAGE, records / "lights-correspondence-ram.log")
        with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.07) as link:
            exercise(link, event, board, diagnostic_version, fixture, names)
    except (OSError, RuntimeError, ValueError) as error:
        event["collector_error"] = str(error)
    finally:
        try:
            restore(port, board)
            with session(port, board, version) as (client, _):
                for entry in client.list_files():
                    if entry.name in names:
                        client.delete(entry.name)
                event["userfs_restored"] = files(client) == original
        finally:
            write_json(records / "lights-correspondence-hardware.json", event)
    if "hello" not in event:
        raise RuntimeError(event.get("collector_error", "the Lights diagnostic did not connect"))
    expected = {key: hashlib.sha256(script_source(fixture, conflict=key == "conflict")).hexdigest()
                for key in ("conflict", "levels")}
    trace = bundle / "traces" / f"{fixture['id']}.jsonl"
    trace.write_text(json.dumps(event) + "\n", encoding="utf-8", newline="\n")
    target["lights_correspondence"] = {**provenance, "firmware_version": diagnostic_version, "uploaded": expected}
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
    manifest["traces_sha256"][fixture["id"]] = digest(trace)
    write_json(manifest_path, manifest)
    print(f"{board}: recorded Lights PWM states and both contention directions", flush=True)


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
