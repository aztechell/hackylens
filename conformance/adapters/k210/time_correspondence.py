"""Measure native and MicroPython Time behavior on physical K210 boards."""

from __future__ import annotations

import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import secrets
import time

from conformance.adapters.k210.diagnostic import binary_digest, build_diagnostic, load_ram, patch_text
from conformance.adapters.k210.launcher_probe import ACTIVE, files, open_device, restore, session, write_json
from conformance.adapters.k210.micropython_pressure import observe, output
from conformance.runner.run import ROOT, digest, read_json

import hkflash
from sky_glide_bench import command


FIXTURE = ROOT / "conformance/fixtures/time_correspondence.json"
NATIVE = Path(__file__).with_name("time_correspondence_native.c")
SCRIPT = Path(__file__).with_name("time_correspondence_script.py")
APP = "firmware/src/apps/buttons/buttons_app.c"
HAL = "platforms/k210/hal/hal_time.c"
BINDINGS = "firmware/src/apps/micropython/micropython_bindings.c"
DEBUG = "firmware/src/controllers/debug_controller.c"
IMAGE = "time-correspondence.bin"
BUILD = "time-correspondence-build.json"
SUFFIX = "-q03-time"
NATIVE_LINE = r"Q03TIME (?:CLOCK|LIMIT|WAIT|FAULT|CONTEXT)(?: -?\d+)+"


def script_source(fixture: dict, *, long_wait: bool) -> bytes:
    prefix = (f"LONG_WAIT = {long_wait!r}\nMAXIMUM_MS = {fixture['maximum_sleep_ms']}\n"
              f"NORMAL_MS = {fixture['normal_sleep_ms']}\n\n")
    return (prefix + SCRIPT.read_text(encoding="utf-8")).encode("utf-8")


def instrument(stage: Path, fixture: dict) -> None:
    config = (f"#define Q03_TIME_NORMAL_US UINT64_C({fixture['normal_sleep_ms'] * 1000})\n"
              f"#define Q03_TIME_MAX_US UINT64_C({fixture['maximum_sleep_ms'] * 1000})\n"
              f"#define Q03_TIME_INTERRUPT_US UINT64_C({fixture['native_interrupt_us']})\n"
              f"#define Q03_TIME_FAR_US UINT64_C({fixture['native_far_target_us']})\n\n")
    marker = "static hk_result_t buttons_event("
    patch_text(stage / APP, marker, config + NATIVE.read_text(encoding="utf-8") + "\n" + marker)
    marker = "    if(event->kind == HK_APP_EVENT_TIMER)\n    {"
    patch_text(stage / APP, marker, marker + "\n        q03_time_native(ctx);")

    marker = "uint8_t hal_time_wait_us(uint64_t duration_us)"
    patch_text(stage / HAL, marker, """static uint64_t q03_frozen_time;
static unsigned q03_frozen_reads;
static uint8_t q03_freeze_wait;

void q03_clock_arm(void)
{
    q03_frozen_time = hal_time_us();
    q03_frozen_reads = 0U;
    q03_freeze_wait = 1U;
}

unsigned q03_clock_disarm(void)
{
    q03_freeze_wait = 0U;
    return q03_frozen_reads;
}

static uint64_t q03_wait_clock(void)
{
    if(!q03_freeze_wait)
        return hal_time_us();
    q03_frozen_reads++;
    return q03_frozen_time;
}

""" + marker)
    patch_text(stage / HAL, "    uint64_t start = hal_time_us();", "    uint64_t start = q03_wait_clock();")
    patch_text(stage / HAL, "        uint64_t now = hal_time_us();", "        uint64_t now = q03_wait_clock();")

    marker = "static mp_obj_t binding_sleep_ms(mp_obj_t duration_object)"
    patch_text(stage / BINDINGS, marker, r'''#include <inttypes.h>
#include <stdio.h>

static void q03_sleep_trace(const char *branch, hk_deadline_t wake, hk_result_t result)
{
    char line[112];
    uint64_t now = 0U;
    const hk_result_t clock = hk_time_now_us(hk_time_service(), &now);
    const int written = snprintf(line, sizeof(line), "Q03TIME %s %d %d %" PRIu64 " %" PRIu64 "\n",
                                 branch, (int)result, (int)clock, now, wake.at_us);
    if(written > 0 && (size_t)written < sizeof(line))
        micropython_runtime_stdout_write(line, (size_t)written);
}

''' + marker)
    marker = "    if(result == HK_OK)\n        result = hk_time_sleep_until(\n            hk_time_service(), wake, wake, &cancel);"
    patch_text(stage / BINDINGS, marker, f'''    if(result == HK_OK)
    {{
        if(duration == {fixture['maximum_sleep_ms']}U)
            q03_sleep_trace("BEGIN", wake, result);
        result = hk_time_sleep_until(hk_time_service(), wake, wake, &cancel);
        if(duration == {fixture['maximum_sleep_ms']}U)
            q03_sleep_trace("RETURN", wake, result);
    }}''')

    marker = "void debug_uart_handle_command(const char *cmd)\n{"
    patch_text(stage / DEBUG, marker, '#include <stdio.h>\n\nextern void q03_time_queue(unsigned step);\n'
               'extern void q03_time_observe(void);\n\n'
               + marker + r'''
    unsigned step;
    if(strcmp(cmd, "Q03TIMEOBS") == 0)
    {
        q03_time_observe();
        return;
    }
    if(sscanf(cmd, "Q03TIMESTEP %u", &step) == 1 && step <= 7U)
    {
        q03_time_queue(step);
        printf("Q03TIME QUEUED %u\r\n", step);
        return;
    }''')


def fingerprints() -> dict:
    return {"adapter_sha256": digest(Path(__file__)), "native_sha256": digest(NATIVE),
            "script_template_sha256": digest(SCRIPT), "fixture_sha256": digest(FIXTURE)}


def build(records: Path) -> None:
    fixture = read_json(FIXTURE)
    data = build_diagnostic(records, IMAGE, (APP, HAL, BINDINGS, DEBUG), lambda stage: instrument(stage, fixture), SUFFIX)
    write_json(records / BUILD, {**data, **fingerprints()})


def native_step(link, step: int) -> str:
    command(link, f"Q03TIMESTEP {step}", f"Q03TIME QUEUED {step}")
    deadline = time.monotonic() + 4
    while time.monotonic() < deadline:
        line = command(link, "Q03TIMEOBS", rf"(?:{NATIVE_LINE}|Q03TIME PENDING)")[-1]
        if line != "Q03TIME PENDING":
            return line
        time.sleep(0.025)
    raise TimeoutError(f"native Time callback did not publish step {step}")


def run_script(client, event: dict, name: str, limit_ms: int, *, stop: bool = False) -> None:
    run_id = client.run(name, time_limit_ms=limit_ms)
    event.update(run_id=run_id, time_limit_ms=limit_ms)
    try:
        if stop:
            active = observe(client, lambda status: "Q03TIME BEGIN " in output(client, run_id)
                             or (status.run_id == run_id and status.runtime_state not in ACTIVE), timeout=6)
            event["before_stop"] = asdict(active)
            if active.run_id == run_id and active.runtime_state in ACTIVE:
                begin = time.monotonic_ns()
                client.stop()
                event["stop_ack_ns"] = time.monotonic_ns() - begin
                event["after_ack"] = asdict(client.status())
        event["terminal"] = asdict(observe(client, lambda status: status.run_id == run_id
                                           and status.runtime_state not in ACTIVE, timeout=7))
        client.poll(0.12)
    finally:
        event["output"] = output(client, run_id).splitlines()


def exercise(link, event: dict, board: str, version: str, fixture: dict, names: tuple[str, str]) -> None:
    command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
    command(link, "HKAPP buttons", "HKAPP OK")
    for step in range(7):
        event["native"][str(step)] = native_step(link, step)
    event["pre_script"] = native_step(link, 0)
    client, _ = open_device(link, board, version)
    try:
        for (key, long_wait), name in zip((("ordinary", False), ("wait", True)), names, strict=True):
            client.upload(name, script_source(fixture, long_wait=long_wait))
            event["uploaded"][key] = hashlib.sha256(client.read_file(name)).hexdigest()
        for phase, name, limit in (("ordinary", names[0], 5000), ("stop", names[1], fixture["script_stop_run_ms"]),
                                   ("deadline", names[1], fixture["script_deadline_ms"]), ("recovered", names[0], 5000)):
            event["script"][phase] = {}
            run_script(client, event["script"][phase], name, limit, stop=phase == "stop")
    finally:
        client.close()
    event["post_script"] = native_step(link, 0)
    event["freeze"] = native_step(link, 7)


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
        raise ValueError("Time diagnostics do not match the exact target")
    board, version = identity["board"], attestation["firmware_version"]
    diagnostic_version = version + SUFFIX
    fixture = read_json(FIXTURE)
    names = tuple(f"q03time_{secrets.token_hex(4)}.py" for _ in range(2))
    with session(port, board, version) as (client, _):
        original = files(client)
        state = client.status()
        if any(name in original for name in names) or (state.runtime_state in ACTIVE and
                                                        (state.run_id != 1 or state.deadline_us)):
            raise RuntimeError("Time probe would interrupt an unrelated script or reuse a filename")
    event = {"event": "time_correspondence", **provenance, **{field: identity[field] for field in fields},
             "native": {}, "script": {}, "uploaded": {}}
    try:
        load_ram(port, board, records / IMAGE, records / "time-correspondence-ram.log")
        with session(port, board, diagnostic_version) as (_, event["hello"]):
            pass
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
            write_json(records / "time-correspondence-hardware.json", event)
    if "hello" not in event:
        raise RuntimeError(event.get("collector_error", "the Time diagnostic did not connect"))
    expected = {key: hashlib.sha256(script_source(fixture, long_wait=key == "wait")).hexdigest()
                for key in ("ordinary", "wait")}
    trace = bundle / "traces" / f"{fixture['id']}.jsonl"
    trace.write_text(json.dumps(event) + "\n", encoding="utf-8", newline="\n")
    target["time_correspondence"] = {**provenance, "firmware_version": diagnostic_version, "uploaded": expected}
    manifest["fixtures_sha256"][FIXTURE.stem] = digest(FIXTURE)
    manifest["traces_sha256"][fixture["id"]] = digest(trace)
    write_json(manifest_path, manifest)
    print(f"{board}: recorded Time correspondence, terminal waits and stalled-clock behavior", flush=True)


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
