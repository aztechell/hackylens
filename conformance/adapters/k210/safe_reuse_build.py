"""Instrument a verified release in RAM. Delay abort requests, never synthesize DMAC state."""
from pathlib import Path

from conformance.adapters.k210.diagnostic import build_diagnostic, patch_text
from conformance.adapters.k210.launcher_probe import write_json
from conformance.runner.run import ROOT, digest, read_json

HERE = Path(__file__).parent
FIXTURE = ROOT / "conformance/fixtures/safe_reuse.json"
IMAGE = "safe-reuse.bin"
BUILD = "safe-reuse-build.json"
SUFFIX = "-q11-reuse"
INPUTS = ("safe_reuse_build.py", "safe_reuse_probe.c", "diagnostic.py")
SOURCES = ("firmware/src/controllers/debug_controller.c", "platforms/k210/hal/hal_external_link.c",
           "platforms/k210/hal/hal_spi.c")


def instrument(stage: Path) -> None:
    debug, link, spi = (stage / path for path in SOURCES)
    marker = "void debug_uart_handle_command(const char *cmd)\n{"
    patch_text(debug, marker, (HERE / "safe_reuse_probe.c").read_text() + "\n" + marker
               + "\n    if(q11_trial(cmd)) return;")
    marker = "static uint8_t external_dma_stop(dmac_channel_number_t channel, uint64_t deadline)\n{"
    patch_text(link, marker + "\n    if(!dmac_is_idle(channel))",
               "unsigned q11_hold, q11_attempts, q11_clears;\n" + marker +
               "\n    if(q11_hold && !dmac_is_idle(channel)) ++q11_attempts;"
               "\n    if(!q11_hold && !dmac_is_idle(channel))")
    for name in ("uart", "i2c"):
        marker = f"    g_{name}_rx_bank = 0U;"
        patch_text(link, marker, "    ++q11_clears;\n" + marker)
    with link.open("a", encoding="utf-8") as out:
        out.write("""
unsigned q11_rx(unsigned uart, unsigned *words, unsigned *channel)
{
    dmac_channel_number_t ch = uart ? HAL_EXTERNAL_UART_RX_DMA : HAL_EXTERNAL_LINK_DMA;
    uintptr_t bank = (uintptr_t)hal_shared_buffer_uncached(
        uart ? g_uart_rx_words[g_uart_rx_bank] : g_i2c_rx_words[g_i2c_rx_bank]);
    uint64_t dar = dmac->channel[ch].dar;
    *words = uart ? HAL_EXTERNAL_UART_RX_WORDS : HAL_EXTERNAL_I2C_DMA_WORDS;
    *channel = ch;
    return (!dmac_is_idle(ch) ? 1U : 0U) |
           ((dmac->chen & (UINT64_C(1) << ch)) ? 2U : 0U) |
           ((dar >= bank && dar < bank + *words * sizeof(uint32_t)) ? 4U : 0U);
}
unsigned q11_stop(void)
{
    uint8_t a = hal_external_uart_stop(UINT64_MAX);
    uint8_t b = hal_external_i2c_stop(UINT64_MAX);
    return a && b;
}
unsigned q11_idle(void)
{
    return dmac_is_idle(HAL_EXTERNAL_LINK_DMA) && dmac_is_idle(HAL_EXTERNAL_UART_RX_DMA) &&
        !(dmac->chen & ((UINT64_C(1) << HAL_EXTERNAL_LINK_DMA) | (UINT64_C(1) << HAL_EXTERNAL_UART_RX_DMA)));
}
""")
    marker = "uint8_t hal_spi_fifo_tx_end_until(uint8_t device, uint64_t deadline_us)"
    patch_text(spi, marker, "unsigned q11_transfers, q11_active, q11_completed;\n" + marker)
    marker = "        spi->ser = s_fifo_tx_pending_select[device];\n        while(!dmac_is_idle(DMAC_CHANNEL0))"
    patch_text(spi, marker, "        ++q11_transfers;\n        if(!dmac_is_idle(DMAC_CHANNEL0)) ++q11_active;\n" + marker)
    marker = "        spi->dmacr = 0U;\n#endif\n    s_fifo_tx_pending_select[device] = 0U;"
    patch_text(spi, marker, """    {
        spi->dmacr = 0U;
        if(s_parallel_count && dmac_is_idle(DMAC_CHANNEL0) && !(dmac->chen & 1U)) ++q11_completed;
    }
#endif
    s_fifo_tx_pending_select[device] = 0U;""")


def build(records: Path) -> None:
    identity = read_json(records / "image.json")
    proof = build_diagnostic(records, IMAGE, SOURCES, instrument, SUFFIX)
    write_json(records / BUILD, {**proof, "board": identity["board"], "fixture_sha256": digest(FIXTURE),
               "inputs": {name: digest(HERE / name) for name in INPUTS}, "instrumented": list(SOURCES),
               "source_diff_sha256": identity["firmware_source_diff_sha256"]})
