"""Build a RAM-only ownership fixture against the identified full K210 release."""
from pathlib import Path
import argparse
from conformance.adapters.k210 import audio_retirement as audio, lights_correspondence as lights
from conformance.adapters.k210.diagnostic import build_diagnostic, patch_text
from conformance.adapters.k210.launcher_probe import write_json
from conformance.runner.run import ROOT, read_json, digest

HERE = Path(__file__).parent
FIXTURE = ROOT / "conformance/fixtures/resource_ownership.json"
IMAGE = "ownership.bin"
BUILD = "ownership-build.json"
SUFFIX = "-q10-owners"
SERVICE = "firmware/src/services/audio_service.c"
INPUTS = ("ownership_build.py", "ownership_native.c", "ownership_probe.c", "ownership_audio.c",
          "lights_correspondence_pwm.c", "diagnostic.py")


def instrument(stage: Path, cube: bool) -> None:
    marker = "void debug_uart_handle_command(const char *cmd)\n{"
    patch_text(stage / lights.DEBUG, marker, (HERE / "ownership_probe.c").read_text() + "\n" + marker
               + "\n    if(q10_command(cmd)) return;")
    marker = "static hk_result_t buttons_event("
    patch_text(stage / lights.APP, marker, (HERE / "ownership_native.c").read_text() + "\n" + marker)
    marker = "    if(event->kind == HK_APP_EVENT_TIMER)\n    {"
    patch_text(stage / lights.APP, marker, marker + "\n        if(q10_mode) return q10_tick(ctx);")
    marker = "void hal_pwm_init(uint8_t device)"
    patch_text(stage / lights.HAL, marker, lights.PWM.read_text() + """
unsigned q10_light_writes(void)
{
    return q03_pwm_writes[LED_PWM_DEVICE][LED_PWM_CHANNEL]
        + q03_pwm_writes[RGB_PWM_DEVICE][RGB_PWM_CHANNEL0]
        + q03_pwm_writes[RGB_PWM_DEVICE][RGB_PWM_CHANNEL1]
        + q03_pwm_writes[RGB_PWM_DEVICE][RGB_PWM_CHANNEL2];
}
""" + marker)
    for signature in ("void hal_pwm_set(uint8_t device, uint8_t channel, double frequency_hz, double duty)",
                      "void hal_pwm_enable(uint8_t device, uint8_t channel, uint8_t enabled)"):
        marker = signature + "\n{"
        patch_text(stage / lights.HAL, marker, marker + "\n    q03_pwm_writes[device][channel]++;")
    if not cube:
        return
    marker = "        HK_APP_DESCRIPTOR_STATE_ALIGNMENT,\n        20000U,\n        20000U,\n        500000U,\n    },\n    .draw_icon = buttons_draw_icon,"
    patch_text(stage / audio.REGISTRY, marker, marker.replace("        20000U,\n        500000U,",
                                                           "        1000000U,\n        500000U,"))
    service = stage / SERVICE
    patch_text(service, "hk_result_t audio_service_begin(", "static hk_result_t q10_original_begin(")
    with service.open("a", encoding="utf-8") as handle:
        handle.write("\n" + (HERE / "ownership_audio.c").read_text())
    hal = stage / audio.HAL
    marker = "hk_result_t hal_audio_set_volume(uint8_t percent)\n{"
    patch_text(hal, marker, "unsigned q10_audio_changes;\n" + marker + "\n    ++q10_audio_changes;")
    for action in ("audio_prepare(hk_audio_direction_t direction)", "audio_stop_dma(hk_deadline_t deadline)",
                   "hal_audio_cancel(void)", "hal_audio_cancel_until(hk_deadline_t deadline)"):
        marker = "hk_result_t " + action + "\n{"
        patch_text(hal, marker, marker + "\n    ++q10_audio_changes;")
    with hal.open("a", encoding="utf-8") as handle:
        handle.write("""
unsigned q10_audio_active(void) { return !dmac_is_idle(AUDIO_DMA); }
uint32_t q10_dma_signature(void)
{
    const volatile uint32_t *data = audio_dma_buffer();
    uint32_t crc = 2166136261U;
    for(size_t i = 0; i < 2U * s_audio.frames; ++i)
        crc = (crc ^ data[i]) * 16777619U;
    return crc;
}
""")


def build(records: Path) -> None:
    info = read_json(records / "image.json")
    case = read_json(FIXTURE)
    cube = case["boards"][info["board"]]["audio"]
    files = (lights.DEBUG, lights.APP, lights.HAL)
    if cube:
        files += (audio.REGISTRY, audio.HAL, SERVICE)
    proof = build_diagnostic(records, IMAGE, files, lambda stage: instrument(stage, cube), SUFFIX)
    write_json(records / BUILD, {**proof, "board": info["board"], "fixture_sha256": digest(FIXTURE),
               "inputs": {name: digest(HERE / name) for name in INPUTS}, "instrumented": list(files),
               "firmware_source_diff_sha256": info["firmware_source_diff_sha256"]})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("records", type=Path)
    build(parser.parse_args().records)
