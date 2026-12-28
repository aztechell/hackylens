"""Observe active DMA5 stopping and KPU quarantine on the exact staged image."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from conformance.adapters.k210 import camera_correspondence as camera
from conformance.adapters.k210.diagnostic import binary_digest, build_diagnostic, load_ram, patch_text
from conformance.adapters.k210.launcher_probe import ACTIVE, files, restore, session, write_json
from conformance.runner.run import ROOT, digest, read_json
import hkflash
from sky_glide_bench import command, lines_until


IMAGE = "kpu-retirement-exact.bin"
SUFFIX = "-q03-kpu-retirement"
RUNTIME = "firmware/src/services/ai_model_runtime.c"
BUILD = "kpu-retirement-exact-build.json"
HARDWARE = "kpu-retirement-exact-hardware.json"
FIXTURE = ROOT / "conformance/fixtures/kpu_retirement.json"


def instrument(stage: Path) -> None:
    camera.instrument_camera(stage)
    app = stage / camera.NATIVE
    marker = '        q03_camera_result("model_reopen", result);'
    patch_text(app, marker, marker + '''
        if(result == HK_ERR_IO)
        {
            const hk_color_threshold_t all = {0U, 31U, 0U, 63U, 0U, 31U};
            const hk_color_rect_t one = {0U, 0U, 1U, 1U};
            hk_color_blob_t pixel = {0};
            q03_camera_result("quarantine_camera_probe", hk_app_camera_find_color(ctx, lease, &one, &all, 1U, &pixel));
            q03_camera_result("quarantine_frame_release", hk_app_camera_release(ctx, lease));
        }
''')
    hal = stage / camera.KPU
    marker = '#include "hal_kpu.h"'
    patch_text(hal, marker, marker + '''
#include <stdio.h>
#include <string.h>

extern uint8_t q03_camera_drop_kpu_completion(uint8_t slot);
extern void hal_debug_uart_send(const uint8_t *data, size_t len);

static void q03_dma5_log(const char *line)
{
    hal_debug_uart_send((const uint8_t *)line, strlen(line));
}
''')
    marker = '    (void)userdata;\n    if(g_quarantined)'
    patch_text(hal, marker, r'''    (void)userdata;
    if(q03_camera_drop_kpu_completion(g_running_slot))
    {
        if(dmac_is_idle(DMAC_CHANNEL5))
        {
            dmac_irq_unregister(DMAC_CHANNEL5);
            sysctl_dma_select(DMAC_CHANNEL5, SYSCTL_DMA_SELECT_AI_RX_REQ);
            dmac_set_single_mode(DMAC_CHANNEL5, (void *)&kpu->fifo_data_out,
                                 g_contexts[g_running_slot - 1U].main_buffer,
                                 DMAC_ADDR_NOCHANGE, DMAC_ADDR_INCREMENT, DMAC_MSIZE_8,
                                 DMAC_TRANS_WIDTH_64, 4U);
        }
        q03_dma5_log(dmac_is_idle(DMAC_CHANNEL5) ? "Q03DMA arm-idle\r\n" : "Q03DMA arm-active\r\n");
        return;
    }
    if(g_quarantined)''')
    marker = '        g_quarantined = 1U;'
    patch_text(hal, marker, r'''        q03_dma5_log(dmac_is_idle(DMAC_CHANNEL5) ? "Q03DMA stop-idle\r\n" : "Q03DMA stop-active\r\n");
''' + marker)
    marker = '            dmac->channel[DMAC_CHANNEL5].intclear = UINT32_MAX;'
    patch_text(hal, marker, r'''            q03_dma5_log("Q03DMA quiesced-before-retirement\r\n");
''' + marker)
    gate = '            sysctl_clock_disable(SYSCTL_CLOCK_AI);\n            __sync_synchronize();'
    if gate in hal.read_text(encoding="utf-8"):
        patch_text(hal, gate, gate + r'''
            q03_dma5_log(sysctl->clk_en_peri.ai_clk_en ? "Q03CLOCK ai=1\r\n" : "Q03CLOCK ai=0\r\n");''')
    else:
        marker = '    /* A reset pulse can return with the accelerator rejecting configuration. */'
        patch_text(hal, marker, r'''    printf("Q03RESET mask=%lx fifo=%lx status=%lx\r\n",
           (unsigned long)kpu->interrupt_mask.reg, (unsigned long)kpu->fifo_threshold.reg,
           (unsigned long)kpu->interrupt_status.reg);
''' + marker)
    runtime = stage / RUNTIME
    marker = '    runtime->result = AI_MODEL_RESULT_STOP;'
    patch_text(runtime, marker, marker + r'''
    printf("Q03QUARANTINE model=%u slot_busy=%u\r\n",
           (unsigned)(runtime->model != NULL), (unsigned)hal_kpu_slot_busy(runtime->slot));''')


def reset_policy(records: Path) -> dict:
    # Identify the compiled diagnostic independently of its serial output.
    return {"reset_policy": "clock-gate"} if b"Q03CLOCK ai=0" in (records / IMAGE).read_bytes() else {}


def build(records: Path) -> None:
    provenance = build_diagnostic(records, IMAGE, (camera.NATIVE, camera.REGISTRY, camera.STORAGE,
                                                   camera.KPU, RUNTIME), instrument, SUFFIX)
    write_json(records / BUILD, {**provenance, **reset_policy(records), "probe_sha256": digest(Path(__file__)),
                                "camera_probe_sha256": digest(camera.PROBE),
                                "camera_instrumentation_sha256": digest(Path(camera.__file__))})


def verified_build(records: Path, producer: Path) -> tuple[dict, dict, dict]:
    def matching_source(current: Path) -> Path:
        archived = producer.with_name(current.name)
        return archived if archived.is_file() else current

    identity = read_json(records / "image.json")
    image = Path(identity["image"])
    attestation = read_json(image.with_suffix(".attestation.json"))
    provenance = read_json(records / BUILD)
    if (binary_digest(image) != identity["image_sha256"] or provenance["image_sha256"] != identity["image_sha256"]
            or attestation["image"]["sha256"] != identity["image_sha256"]
            or attestation["board_id"] != identity["board"]
            or binary_digest(records / IMAGE) != provenance["diagnostic_sha256"]
            or binary_digest(Path(identity["elf"])) != provenance["release_elf_sha256"]
            or reset_policy(records).get("reset_policy") != provenance.get("reset_policy")
            or digest(producer) != provenance["probe_sha256"]
            or digest(matching_source(camera.PROBE)) != provenance["camera_probe_sha256"]
            or ("camera_instrumentation_sha256" in provenance
                and digest(matching_source(Path(camera.__file__))) != provenance["camera_instrumentation_sha256"])):
        raise ValueError("KPU diagnostic does not match the exact built image and probe sources")
    return identity, attestation, provenance


def collect(records: Path, port: str, *, producer: Path = Path(__file__), suffix: str = SUFFIX,
            model_files: dict[str, bytes] | None = None) -> None:
    identity, attestation, provenance = verified_build(records, producer)
    version = attestation["firmware_version"]
    board = identity["board"]
    report = {**provenance, "board": board,
              "firmware_source_diff_sha256": identity["firmware_source_diff_sha256"], "lines": []}
    with session(port, board, version) as (client, _):
        original = files(client)
        state = client.status()
        if state.runtime_state in ACTIVE and (state.run_id != 1 or state.deadline_us):
            raise RuntimeError("manual script is active")
    model_files = model_files or {}
    if original.keys() & model_files.keys():
        raise RuntimeError("a KPU fixture file already exists on the device")
    try:
        load_ram(port, board, records / IMAGE, records / "kpu-retirement-exact-ram.log")
        with session(port, board, version + suffix) as (client, report["hello"]):
            for name, data in model_files.items():
                print(f"{board}: uploading {name} ({len(data)} bytes)", flush=True)
                client.upload(name, data)
                if client.stat(name).size != len(data):
                    raise RuntimeError(f"incomplete KPU fixture upload for {name}")
        with hkflash.open_runtime_serial(hkflash.require_serial(), port, 115200, timeout=0.1) as link:
            command(link, "HKMENU", r"\[SHELL\] screen MENU .*")
            command(link, "Q03CAMERA", "Q03CAMERA OK")
            command(link, "Q03CAMARM", "Q03CAMARM OK")
            report["lines"].extend(command(link, "HKAPP object-gate", "HKAPP OK"))
            try:
                lines_until(link, r"(?:Q03CAM quarantine_frame_release -?\d+|Q03CAM PENDING \d+|"
                            r"\[APP\] poll failed result=-?\d+)", timeout=75, capture=report["lines"])
            except TimeoutError:
                report["observation_timeout"] = True
    finally:
        try:
            restore(port, board)
            with session(port, board, version) as (client, _):
                for entry in client.list_files():
                    if entry.name in model_files:
                        client.delete(entry.name)
                report["userfs_restored"] = files(client) == original
        finally:
            write_json(records / HARDWARE, report)


def attach(records: Path, bundle: Path, producer: Path) -> None:
    identity, attestation, provenance = verified_build(records, producer)
    report = read_json(records / HARDWARE)
    manifest_path = bundle / "progressive-manifest.json"
    manifest = read_json(manifest_path)
    target = manifest["target"]
    fields = ("board", "image_sha256", "firmware_source_diff_sha256")
    if (any(identity[field] != target[field] or identity[field] != report[field] for field in fields)
            or identity["revision"] != manifest["implementation_revision"]
            or any(report[key] != value for key, value in provenance.items())
            or report["hello"]["firmware_version"] != attestation["firmware_version"] + SUFFIX):
        raise ValueError("KPU trial provenance differs from the qualification target")
    fixture_sha = digest(FIXTURE)
    case = read_json(FIXTURE)
    trace = bundle / "traces" / f"{case['id']}.jsonl"
    trace.write_text(json.dumps({"event": "kpu_retirement", **report, "fixture_sha256": fixture_sha}) + "\n",
                     encoding="utf-8", newline="\n")
    target["kpu_retirement"] = {**provenance, "firmware_version": report["hello"]["firmware_version"]}
    manifest["fixtures_sha256"][FIXTURE.stem] = fixture_sha
    manifest["traces_sha256"][case["id"]] = digest(trace)
    write_json(manifest_path, manifest)
    print(f"{identity['board']}: recorded KPU retirement trial", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    parser.add_argument("--port")
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--producer", type=Path, help="validate the source of an archived diagnostic")
    options = parser.parse_args()
    if options.producer and (options.port or not options.bundle):
        parser.error("--producer is only for attaching an archived run")
    if options.port:
        collect(options.records, options.port)
    if options.bundle:
        attach(options.records, options.bundle, options.producer or Path(__file__))
    if not options.port and not options.bundle:
        build(options.records)


if __name__ == "__main__":
    main()
