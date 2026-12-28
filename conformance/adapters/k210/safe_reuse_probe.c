/* Diagnostic only. Never feed simulated idle bits to production code. */
#include <stdio.h>
#include "../services/frame_workspace.h"
extern unsigned q11_hold, q11_attempts, q11_clears, q11_transfers, q11_active, q11_completed;
extern unsigned q11_rx(unsigned uart, unsigned *words, unsigned *channel);
extern unsigned q11_stop(void);
extern unsigned q11_idle(void);
extern uint64_t hal_time_us(void);

static int q11_configure(hk_external_link_t *session, unsigned uart)
{
    const hk_external_link_uart_config_t config = {
        sizeof(config), HK_EXTERNAL_LINK_UART_CONFIG_VERSION, 115200U, 0U,
    };
    const hk_external_link_i2c_target_config_t target = {
        sizeof(target), HK_EXTERNAL_LINK_I2C_TARGET_CONFIG_VERSION, 0x32U, 0U, 0U,
    };
    return uart ? hk_external_link_configure_uart(session, &config) :
                  hk_external_link_configure_i2c_target(session, &target);
}

static unsigned q11_trial(const char *cmd)
{
    unsigned uart = !strncmp(cmd, "Q11U", 4);
    if(strcmp(cmd, "Q11UR") && strcmp(cmd, "Q11IR") && strcmp(cmd, "Q11UF") && strcmp(cmd, "Q11IF"))
        return 0U;

    unsigned force = cmd[4] == 'F', count = 0, channel = 0;
    uint64_t feature = uart ? HK_EXTERNAL_LINK_FEATURE_UART : HK_EXTERNAL_LINK_FEATURE_I2C_TARGET;
    const hk_external_link_service_t *provider = hk_external_link_service();
    hk_external_link_t owner = {0}, rival = {0};
    frame_workspace_borrow_t peer = {0}, other = {0};
    unsigned held = frame_workspace_borrow(4096U, &peer);
    if(held)
        for(unsigned i = 0; i < 4096U; ++i)
            peer.data[i] = (uint8_t)(i * 37U + 11U);

    int claimed = external_link_service_claim(feature, &owner);
    int ready = q11_configure(&owner, uart);
    hk_external_link_t copy = owner;
    unsigned active = q11_rx(uart, &count, &channel);
    unsigned resets = q11_clears;
    q11_attempts = 0;
    q11_hold = 1;
    uint64_t start = hal_time_us();
    hk_deadline_t deadline = {start + 50U};
    int result = force ? hk_external_link_retire(&owner, deadline) : hk_external_link_close(&owner, deadline);
    unsigned elapsed = (unsigned)(hal_time_us() - start);
    int new_claim = hk_external_link_open(provider, feature, &rival);
    int configure = q11_configure(&owner, uart);
    unsigned retained = q11_rx(uart, &count, &channel);
    unsigned cleared = q11_clears - resets;
    unsigned blocked = frame_workspace_borrow(4096U, &other);
    unsigned good = 0;
    if(held)
        for(unsigned i = 0; i < 4096U; ++i)
            good += peer.data[i] == (uint8_t)(i * 37U + 11U);
    unsigned release = frame_workspace_release(&peer);
    unsigned again = frame_workspace_borrow(4096U, &other);
    unsigned done = frame_workspace_release(&other);
    unsigned during = q11_rx(uart, &count, &channel);
    q11_hold = 0;
    int retry = force ? (int)q11_stop() : hk_external_link_close(&owner, (hk_deadline_t){hal_time_us() + 5000U});
    unsigned idle = q11_idle();
    int reopened = hk_external_link_open(provider, feature, &rival);
    int rearmed = force ? 0 : q11_configure(&rival, uart);
    unsigned current = q11_rx(uart, &count, &channel);
    int stale = q11_configure(&copy, uart);
    unsigned same = q11_rx(uart, &count, &channel);
    int closed = hk_external_link_close(&rival, (hk_deadline_t){hal_time_us() + 5000U});
    unsigned quiet = q11_idle();
    external_link_service_restore(&owner);
    printf("Q11RX %u %u %d %d %u %d %u %u %d %d %u %u\r\n",
           channel, count, claimed, ready, active, result, elapsed, q11_attempts, new_claim, configure, retained, cleared);
    printf("Q11PEER %u %u %u %u %u %u %u\r\n", held, blocked, good, release, again, done, during);
    printf("Q11END %d %u %d %d %u %d %u %d %u\r\n", retry, idle, reopened, rearmed, current, stale, same, closed, quiet);
    printf("%s %u %u %u\r\n", cmd, q11_transfers, q11_active, q11_completed);
    return 1U;
}
