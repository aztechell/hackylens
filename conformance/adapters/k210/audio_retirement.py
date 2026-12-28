"""Observe Cube DMA3 retirement with the original native and MicroPython deadlines."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
import secrets
import time

from conformance.adapters.k210.diagnostic import binary_digest, build_diagnostic, load_ram, patch_text
from conformance.adapters.k210.launcher_probe import ACTIVE, files, open_device, restore, session, write_json
from conformance.adapters.k210.micropython_pressure import observe, output
from conformance.runner.run import digest, read_json
import hkflash
from sky_glide_bench import command


APP = "firmware/src/apps/buttons/buttons_app.c"
DEBUG = "firmware/src/controllers/debug_controller.c"
REGISTRY = "firmware/generated/app_registry/registry.c"
HAL = "platforms/k210/hal/hal_audio.c"
NATIVE = Path(__file__).with_name("audio_retirement_native.c")
PROBE = Path(__file__).with_name("audio_retirement_probe.c")
IMAGE = "audio-retirement.bin"
BUILD = "audio-retirement-build.json"
SUFFIX = "-q03-audio-retirement"
DMA_LINE = r"Q03AUDIODMA \d+ \d+ \d+ \d+ -?\d+ [01]"
SOURCE = b'''import hackylens as hl
print("Q03AUDIO BEGIN")
hl.audio_play(bytes(LENGTH))
print("Q03AUDIO COMPLETE")
'''


def instrument(stage: Path) -> None:
    marker = "static hk_result_t buttons_event("
    patch_text(stage / APP, marker, NATIVE.read_text(encoding="utf-8") + "\n" + marker)
    marker = "    if(event->kind == HK_APP_EVENT_TIMER)\n    {"
    patch_text(stage / APP, marker, marker + "\n        if(q03_audio_phase && q03_audio_phase < 3U)"
               "\n            return q03_audio_event(ctx);")
    marker = "    return hk_app_context_teardown_deadline(ctx, &deadline);"
    patch_text(stage / APP, marker, "    hk_result_t result = hk_app_context_teardown_deadline(ctx, &deadline);\n"
               "    if(result == HK_OK && q03_audio_phase == 3U)\n        q03_audio_app_deadline = deadline;\n"
               "    return result;")
    # Match the recorder callback budget while keeping normal Buttons stop handling.
    marker = "        HK_APP_DESCRIPTOR_STATE_ALIGNMENT,\n        20000U,\n        20000U,\n        500000U,\n    },\n    .draw_icon = buttons_draw_icon,"
    patch_text(stage / REGISTRY, marker, marker.replace("        20000U,\n        500000U,",
                                                     "        1000000U,\n        500000U,"))
    marker = "static hk_result_t audio_stop_dma(hk_deadline_t deadline)"
    patch_text(stage / HAL, marker, marker.replace("audio_stop_dma", "q03_original_audio_stop_dma"))
    marker = "static hk_result_t audio_finish("
    patch_text(stage / HAL, marker, PROBE.read_text(encoding="utf-8") + "\n" + marker)
    marker = "void debug_uart_handle_command(const char *cmd)\n{"
    patch_text(stage / DEBUG, marker, '#include <stdio.h>\n\nextern void q03_audio_arm(void);\n'
               'extern void q03_audio_native_observe(void);\nextern void q03_audio_dma_observe(void);\n\n'
               + marker + '''
    if(strcmp(cmd, "Q03AUDIOARM") == 0)
    {
        q03_audio_arm();
        puts("Q03AUDIOARM OK");
        return;
    }
    if(strcmp(cmd, "Q03AUDIONATIVE") == 0)
    {
        q03_audio_native_observe();
        return;
    }
    if(strcmp(cmd, "Q03AUDIODMA") == 0)
    {
        q03_audio_dma_observe();
        return;
    }
''')


def fingerprints() -> dict:
    return {"producer_sha256": digest(Path(__file__)), "native_sha256": digest(NATIVE), "probe_sha256": digest(PROBE)}


def build(records: Path) -> None:
    if read_json(records / "image.json")["board"] != "sipeed-maix-cube":
        raise ValueError("only Cube provides the built-in Audio DMA channel")
    provenance = build_diagnostic(records, IMAGE, (APP, DEBUG, REGISTRY, HAL), instrument, SUFFIX)
    write_json(records / BUILD, {**provenance, **fingerprints()})


def snapshot(link) -> str:
    return command(link, "Q03AUDIODMA", DMA_LINE)[-1]


def script_trial(link, event: dict, board: str, version: str, name: str, length: int,
                 limit: int, *, stop: bool = False) -> None:
    source = f"LENGTH = {length}\n".encode("ascii") + SOURCE
    client, _ = open_device(link, board, version)
    try:
        client.upload(name, source)
        event["source_sha256"] = sha256(source).hexdigest()
        event["uploaded_sha256"] = sha256(client.read_file(name)).hexdigest()
        run_id = client.run(name, time_limit_ms=limit)
        event.update(run_id=run_id, limit_ms=limit)
        if stop:
            observe(client, lambda state: "Q03AUDIO BEGIN" in output(client, run_id))
            time.sleep(0.20)
            active = client.status()
            if active.run_id != run_id or active.runtime_state not in ACTIVE:
                raise RuntimeError("the Audio script ended before STOP")
            event["before_stop"] = asdict(active)
            client.stop()
            event["stop_status"] = asdict(client.status())
        event["terminal"] = asdict(observe(
            client, lambda state: state.run_id == run_id and state.runtime_state not in ACTIVE))
        client.poll(0.12)
        event["stdout"] = output(client, run_id).splitlines()
        client.delete(name)
    finally:
        client.close()
    event["dma"] = snapshot(link)


def collect(records: Path, port: str) -> None:
    identity = read_json(records / "image.json")
    image = Path(identity["image"])
    attestation = read_json(image.with_suffix(".attestation.json"))
    provenance = read_json(records / BUILD)
    if (binary_digest(image) != identity["image_sha256"] or provenance["image_sha256"] != identity["image_sha256"]
            or attestation["image"]["sha256"] != identity["image_sha256"]
            or binary_digest(Path(identity["elf"])) != provenance["release_elf_sha256"]
            or binary_digest(records / IMAGE) != provenance["diagnostic_sha256"]
            or any(provenance[key] != value for key, value in fingerprints().items())):
        raise ValueError("Audio retirement diagnostic does not identify the exact candidate image")
    board, version = identity["board"], attestation["firmware_version"]
    diagnostic_version = version + SUFFIX
    name = f"q03audio_{secrets.token_hex(4)}.py"
    with session(port, board, version) as (client, _):
        original = files(client)
        state = client.status()
        if name in original or (state.runtime_state in ACTIVE and (state.run_id != 1 or state.deadline_us)):
            raise RuntimeError("an unrelated script or file would be affected")
    event = {"board": board, "firmware_source_diff_sha256": identity["firmware_source_diff_sha256"],
             **provenance, "script": {}, "native": {}}
    try:
        load_ram(port, board, records / IMAGE, records / "audio-retirement-ram.log")
        with session(port, board, diagnostic_version) as (_, event["hello"]):
            pass
        with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.07) as link:
            event["script"]["warm"] = {}
            script_trial(link, event["script"]["warm"], board, diagnostic_version, name, 128, 4000)
            command(link, "Q03AUDIOARM", "Q03AUDIOARM OK")
            event["native"]["launch"] = command(link, "HKAPP buttons", "HKAPP OK")
            for _ in range(25):
                event["native"]["dma"] = snapshot(link)
                if event["native"]["dma"].split()[1] != event["script"]["warm"]["dma"].split()[1]:
                    break
                time.sleep(0.04)
            event["native"]["stop"] = command(link, "Q03AUDIONATIVE", r"Q03AUDIONATIVE \d+ \d+")[-1]
            for case, length, limit in (("stop", 16000, 650), ("expiry", 16000, 350), ("retry", 128, 4000)):
                event["script"][case] = {}
                script_trial(link, event["script"][case], board, diagnostic_version, name, length, limit,
                             stop=case == "stop")
    finally:
        try:
            restore(port, board)
            with session(port, board, version) as (client, _):
                if any(entry.name == name for entry in client.list_files()):
                    client.delete(name)
                event["userfs_restored"] = files(client) == original
        finally:
            write_json(records / "audio-retirement-hardware.json", event)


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
