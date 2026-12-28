/* Same release bridge, controlled scheduler and fake provider from the binding tests.
 * Force a collision of visible run IDs without resetting the mailbox or scheduler. */
#define main binding_test_main
#include "micropython_bindings_harness.c"
#undef main

int main(void)
{
    g_run_id = 0;
    reset_run();
    g_now_us = 1100;
    g_uart_budget = 1;
    g_external_cancel_pending = 1;
    micropython_binding_control_t *c = micropython_binding_transport_control();
    c->operation = MICROPYTHON_BINDING_OP_UART_WRITE;
    c->deadline_us = 500000;
    c->input_length = 4;
    for(unsigned i = 0; i < 4; i++)
        c->data[i] = (uint8_t)('A' + i);
    micropython_binding_transport_fence();
    c->request_ticket = 1;
    micropython_capability_bridge_tick();
    if(!g_uart_length)
        micropython_capability_bridge_tick();
    uint32_t led[6] = {21};
    int busy = call_binding(MICROPYTHON_BINDING_OP_LED, led, NULL, 0);
    printf("held %u %u %u %u %u %u %d %u\n", c->run_id, c->request_ticket, c->accepted_ticket,
           c->complete_ticket, g_external_operation_active, (unsigned)g_uart_length, busy, g_light_writes);
    int cleaned = micropython_capability_bridge_cleanup();
    printf("retire %d %u %u %u %u %u %u %u\n", cleaned, c->run_active, c->cancel_ticket,
           c->cancel_ack_ticket, c->complete_ticket, c->result, g_external_cancel_calls, g_external_operation_active);
    g_uart_budget = sizeof(g_uart_bytes);
    micropython_capability_bridge_tick();
    micropython_capability_bridge_prepare(g_run_id);
    micropython_capability_bridge_tick();
    micropython_capability_bridge_tick();
    printf("reenter %u %u %u %u %u %u %u\n", c->run_id, c->run_active, c->request_ticket,
           c->complete_ticket, c->cancel_ack_ticket, (unsigned)g_uart_length, g_light_writes);
    /* Seed both completed counters at the last ticket and let production code wrap to 1. */
    c->request_ticket = UINT32_MAX;
    c->complete_ticket = UINT32_MAX;
    const uint8_t fresh[] = "XY";
    int next = call_binding(MICROPYTHON_BINDING_OP_UART_WRITE, NULL, fresh, 2);
    micropython_capability_bridge_tick();
    micropython_capability_bridge_tick();
    printf("fresh %d %u %u %u %u %u %u %u %u %u %u\n", next, c->run_id, c->request_ticket,
           c->complete_ticket, c->cancel_ack_ticket, (unsigned)g_uart_length, g_uart_bytes[0],
           g_uart_bytes[1], g_uart_bytes[2], g_light_writes, g_external_operation_generation);
    return 0;
}
