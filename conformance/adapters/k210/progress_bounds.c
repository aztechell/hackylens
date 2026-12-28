/* Numeric observations only. No assertion in this collector supplies a verdict. */
#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#ifdef Q12_CLOCK
#include "time_normative_backend.h"
extern uint64_t hal_time_us(void);

static unsigned polls;
static unsigned cancel_at;
static uint8_t cancelled_at_poll(const void *unused)
{
    (void)unused;
    ++polls;
    return cancel_at && polls >= cancel_at;
}

int main(int argc, char **argv)
{
    if(argc != 2)
        return 2;
    const hk_time_t *clock = hk_time_service();
    uint64_t base = time_normative_backend_reset();
    uint64_t start = 0, sample = 0;
    hk_deadline_t wake = {base + 12000}, limit = {base + 15000}, next = {1};
    hk_cancel_t cancel = {cancelled_at_poll, NULL};
    int first = hk_time_now_us(clock, &start);
    if(!strcmp(argv[1], "earlier"))
        limit.at_us = base + 7001;
    if(!strcmp(argv[1], "cancel"))
        cancel_at = 2;
    if(!strcmp(argv[1], "frozen"))
        time_normative_backend_set_freeze(1);
    if(!strcmp(argv[1], "backward"))
        time_normative_backend_set_now(base - 1);
    if(!strcmp(argv[1], "over-limit"))
        limit.at_us = base + 300000001;
    int result = hk_time_sleep_until(clock, wake, limit, &cancel);
    uint64_t finish = hal_time_us();
    time_normative_backend_set_now(base + 20000);
    int readback = hk_time_now_us(clock, &sample);
    int again = hk_time_deadline_after_us(clock, 1, &next);
    printf("clock %s %d %"PRIu64" %"PRIu64" %"PRIu64" %d %"PRIu64" %u %"PRIu64" %u %d %d %"PRIu64"\n",
           argv[1], first, start, wake.at_us, limit.at_us, result, finish, time_normative_backend_sleep_calls(),
           time_normative_backend_slept_us(), polls, readback, again, next.at_us);
    return 0;
}
#else
#define main binding_test_main
#include "micropython_bindings_harness.c"
#undef main

static void operation(const char *name, micropython_binding_op_t op, uint64_t run_limit,
                      test_schedule_t schedule)
{
    uint32_t args[6] = {21};
    const uint8_t data = 'A';
    const int link = op == MICROPYTHON_BINDING_OP_UART_WRITE || op == MICROPYTHON_BINDING_OP_I2C_WRITE;
    reset_run();
    g_now_us = 1200;
    g_run_deadline_us = run_limit;
    g_schedule = schedule;
    uint64_t start = g_now_us;
    int result = call_binding(op, args, link ? &data : NULL, link ? 1 : 0);
    const micropython_binding_control_t *c = micropython_binding_transport_control();
    uint64_t provider = link ? g_external_operation_deadline : g_display_operation_deadline;
    unsigned writes = g_light_writes;
    int ack = micropython_capability_bridge_test_cancel_acknowledged();
    micropython_capability_bridge_tick();
    micropython_capability_bridge_tick();
    printf("request %s %"PRIu64" %"PRIu64" %"PRIu64" %"PRIu64" %"PRIu64" %d %u %u %u %d %u %u %u\n",
           name, start, run_limit, g_now_us, (uint64_t)c->deadline_us, provider, result,
           writes, g_light_writes, g_overlay_present_calls, ack, g_vm_hook_calls, g_unwind_before_ack,
           c->complete_ticket == c->request_ticket && c->request_ticket != 0);
}

static void partial(const char *name, test_schedule_t schedule)
{
    const uint8_t data[] = "ABCD";
    const uint8_t fresh[] = "XY";
    reset_run();
    g_uart_budget = 1;
    g_external_cancel_pending = schedule == SCHEDULE_UART_CLOCK_FAIL_WHILE_PENDING;
    g_schedule = schedule;
    int result = call_binding(MICROPYTHON_BINDING_OP_UART_WRITE, NULL, data, 4);
    int ack = micropython_capability_bridge_test_cancel_acknowledged();
    unsigned initial = (unsigned)g_uart_length;
    unsigned attempts = g_external_cancel_calls;
    micropython_capability_bridge_tick();
    micropython_capability_bridge_tick();
    unsigned late = (unsigned)g_uart_length;
    g_schedule = SCHEDULE_TICK_EACH_SLEEP;
    g_sleep_calls = 0;
    g_uart_budget = sizeof(g_uart_bytes);
    int retry = call_binding(MICROPYTHON_BINDING_OP_UART_WRITE, NULL, fresh, 2);
    printf("partial %s %d %d %u %u %u %d %u %u %u %u\n", name, result, ack, attempts, initial, late, retry,
           (unsigned)g_uart_length, g_uart_bytes[0], g_uart_bytes[1], g_uart_bytes[2]);
}

static void retirement(void)
{
    uint32_t led[6] = {50}, rgb[6] = {50, 10, 20}, uart[6] = {115200};
    reset_run();
    int a = call_binding(MICROPYTHON_BINDING_OP_LED, led, NULL, 0);
    int b = call_binding(MICROPYTHON_BINDING_OP_RGB, rgb, NULL, 0);
    int c = call_binding(MICROPYTHON_BINDING_OP_UART_INIT, uart, NULL, 0);
    g_external_retire_result = HK_ERR_DEADLINE_EXCEEDED;
    g_fail_light_retire = 1;
    uint64_t start = g_now_us;
    int first = micropython_capability_bridge_cleanup();
    printf("retire failures %d %d %d %"PRIu64" %d %"PRIu64" %"PRIu64" %"PRIu64" %u %u %u\n",
           a, b, c, start, first, g_external_cleanup_deadline, g_light_cleanup_deadline, g_display_cleanup_deadline,
           g_deadline_mismatch, g_retired_light_mask, g_overlay_release_calls);
    g_external_retire_result = HK_OK;
    g_fail_light_retire = 0;
}

int main(void)
{
    const micropython_binding_op_t led = MICROPYTHON_BINDING_OP_LED;
    operation("short", led, 350000, SCHEDULE_DELAYED_FIRST_DISPATCH);
    operation("long", led, 7000000, SCHEDULE_TICK_EACH_SLEEP);
    operation("tie", led, 501200, SCHEDULE_TICK_EACH_SLEEP);
    operation("at-limit", led, 301200, SCHEDULE_DELAYED_FIRST_DISPATCH);
    operation("expired", led, 350000, SCHEDULE_RPC_EXPIRY_BEFORE_DISPATCH);
    operation("rpc", led, 7000000, SCHEDULE_RPC_EXPIRY_BEFORE_DISPATCH);
    operation("stop", led, 7000000, SCHEDULE_RUN_STOP_BEFORE_DISPATCH);
    operation("invalid", led, 7000000, SCHEDULE_RPC_CLOCK_FAIL_BEFORE_DISPATCH);
    operation("display", MICROPYTHON_BINDING_OP_DISPLAY_PRESENT, 350000, SCHEDULE_DELAYED_FIRST_DISPATCH);
    operation("display-rpc", MICROPYTHON_BINDING_OP_DISPLAY_PRESENT, 7000000, SCHEDULE_DELAYED_FIRST_DISPATCH);
    operation("uart", MICROPYTHON_BINDING_OP_UART_WRITE, 7000000, SCHEDULE_DELAYED_FIRST_DISPATCH);
    operation("uart-run", MICROPYTHON_BINDING_OP_UART_WRITE, 120000, SCHEDULE_TICK_EACH_SLEEP);
    operation("i2c", MICROPYTHON_BINDING_OP_I2C_WRITE, 7000000, SCHEDULE_DELAYED_FIRST_DISPATCH);
    operation("i2c-wire", MICROPYTHON_BINDING_OP_I2C_WRITE, 350000, SCHEDULE_TICK_EACH_SLEEP);
    partial("expired", SCHEDULE_UART_TICK_THEN_TIMEOUT);
    partial("invalid", SCHEDULE_UART_CLOCK_FAIL_WHILE_PENDING);
    retirement();
    return 0;
}
#endif
