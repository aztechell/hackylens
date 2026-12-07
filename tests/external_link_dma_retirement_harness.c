#include <hackylens/capability/external_link.h>

#include "external_link_provider.h"

#define main hal_fixture_main
#define dmac_channel_disable fixture_dmac_channel_disable
#define hal_time_us fixture_hal_time_us
#include "hal_external_link_harness.c"
#undef hal_time_us
#undef dmac_channel_disable
#undef main

static int stuck_channel = -1;
static unsigned clock_reads;
static uint64_t clock_step;

hal_i2c_probe_result_t hal_external_i2c_probe(uint8_t address)
{
    (void)address;
    return HAL_I2C_PROBE_UNAVAILABLE;
}

uint64_t hal_time_us(void)
{
    ++clock_reads;
    g_now_us += clock_step;
    return fixture_hal_time_us();
}

void dmac_channel_disable(int channel)
{
    if(channel != stuck_channel)
        fixture_dmac_channel_disable(channel);
}

static hk_result_t configure(hk_external_link_t *session, uint64_t feature)
{
    const hk_external_link_uart_config_t uart_config = {
        sizeof(uart_config), HK_EXTERNAL_LINK_UART_CONFIG_VERSION, 115200U, 0U,
    };
    const hk_external_link_i2c_target_config_t target_config = {
        sizeof(target_config), HK_EXTERNAL_LINK_I2C_TARGET_CONFIG_VERSION, 0x32U, 0U, 0U,
    };
    return feature == HK_EXTERNAL_LINK_FEATURE_UART ? hk_external_link_configure_uart(session, &uart_config) :
        hk_external_link_configure_i2c_target(session, &target_config);
}

static uint32_t *open_receive(hk_external_link_t *session, uint64_t feature, int channel)
{
    require_true(hk_external_link_open(hk_external_link_service(), feature, session) == HK_OK,
                 "Connector must open before injecting a fault");
    require_true(configure(session, feature) == HK_OK && !dmac_is_idle(channel), "Receive channel must be armed");
    uint32_t *bank = channel == DMAC_CHANNEL2 ? g_uart_rx_dma_words : g_dma_rx_words;
    bank[0] = 0x5aU;
    return bank;
}

static void verify_close_retry(uint64_t feature, int channel)
{
    hk_external_link_t session = {0}, next = {0};
    uint32_t *bank = open_receive(&session, feature, channel);
    const uint64_t before = g_now_us;
    stuck_channel = channel;
    clock_step = 5U;
    const hk_deadline_t deadline = {before + 25U};
    require_true(hk_external_link_close(&session, deadline) == HK_ERR_DEADLINE_EXCEEDED,
                 "Ordinary close must report the original deadline when abort cannot finish");
    require_true(g_now_us - before <= 35U, "Close renewed the caller's deadline");
    require_true(hk_external_link_open(hk_external_link_service(), feature, &next) == HK_ERR_BUSY,
                 "An unsuccessful ordinary close must keep the original claim");
    require_true(configure(&session, feature) == HK_ERR_BUSY, "Failed stop must block reconfiguration");
    require_true(!hal_external_uart_init(115200U, NULL, NULL) && !hal_external_i2c_init(0x32U, NULL),
                 "HAL reconfiguration must be blocked while the old receive channel is busy");
    require_true(bank[0] == 0x5aU && !dmac_is_idle(channel), "Busy receive memory must be untouched");
    stuck_channel = -1;
    clock_step = 0U;
    require_true(hk_external_link_close(&session, HK_DEADLINE_IMMEDIATE) == HK_OK,
                 "Ordinary close can retry and release an acknowledged abort");
    (void)open_receive(&next, feature, channel);
    require_true(hk_external_link_close(&next, HK_DEADLINE_IMMEDIATE) == HK_OK,
                 "Acknowledged close must allow a new claim");
}

static void verify_forced_retirement(uint64_t feature, int channel)
{
    hk_external_link_t session = {0}, next = {0};
    uint32_t *bank = open_receive(&session, feature, channel);
    stuck_channel = channel;
    clock_reads = 0U;
    require_true(hk_external_link_retire(&session, (hk_deadline_t){g_now_us + 1000U}) == HK_ERR_IO,
                 "Failed abort with a frozen clock must report I/O and return");
    require_true(clock_reads <= 5000U, "Frozen clock stop must have a finite poll limit");
    uint32_t mode = UINT32_MAX;
    require_true(hk_external_link_get_mode(&session, &mode) == HK_ERR_STALE_HANDLE && mode == UINT32_MAX,
                 "Forced retirement must revoke the old session even on failure");
    require_true(hk_external_link_open(hk_external_link_service(), feature, &next) == HK_ERR_INTERNAL,
                 "Failed forced retirement must quarantine the connector");
    require_true(bank[0] == 0x5aU && !dmac_is_idle(channel), "Retirement must not clear a busy DMA bank");
    stuck_channel = -1;
    require_true(hal_external_uart_stop(UINT64_MAX) && hal_external_i2c_stop(UINT64_MAX), "Reset fixture DMA");
    require_true(hk_external_link_open(hk_external_link_service(), feature, &next) == HK_ERR_INTERNAL,
                 "A late abort must not silently clear a quarantine");
    *hk_external_link_binding.state = (hk_external_link_state_t){0};
}

int main(void)
{
    verify_close_retry(HK_EXTERNAL_LINK_FEATURE_UART, DMAC_CHANNEL2);
    verify_close_retry(HK_EXTERNAL_LINK_FEATURE_I2C_TARGET, DMAC_CHANNEL1);
    verify_forced_retirement(HK_EXTERNAL_LINK_FEATURE_UART, DMAC_CHANNEL2);
    verify_forced_retirement(HK_EXTERNAL_LINK_FEATURE_I2C_TARGET, DMAC_CHANNEL1);
    return 0;
}
