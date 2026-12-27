#include "../../core/shared_buffer.h"
#include "hal_time.h"
#include <stdio.h>

enum
{
    DISPATCH_UNARMED,
    DISPATCH_AFTER_STOP,
    DISPATCH_AFTER_RUN_DEADLINE,
    DISPATCH_AFTER_REQUEST_DEADLINE,
};

typedef struct
{
    uint32_t mode;
    uint32_t ticket;
    uint32_t state_at_dispatch;
    uint32_t accepted;
    uint32_t result;
    uint32_t acknowledged;
    uint32_t led_dispatches;
    uint32_t worker_wait_failed;
    uint32_t complete;
    uint64_t gate_us;
    uint64_t observed_us;
    uint64_t request_deadline_us;
} dispatch_probe_t;

static dispatch_probe_t s_dispatch_probe_storage __attribute__((aligned(64)));

static volatile dispatch_probe_t *dispatch_probe(void)
{
    return hk_shared_buffer_uncached(&s_dispatch_probe_storage);
}

void q03_dispatch_arm(unsigned mode)
{
    volatile dispatch_probe_t *probe = dispatch_probe();
    *probe = (dispatch_probe_t){.mode = mode};
    printf("Q03DISPATCH ARM %u\r\n", mode);
}

void q03_dispatch_observe(void)
{
    const volatile dispatch_probe_t *probe = dispatch_probe();
    printf("Q03DISPATCH OBS %u %u %u %u %u %u %u %u %u %llu %llu %llu\r\n", probe->mode, probe->ticket,
           probe->state_at_dispatch, probe->accepted, probe->result, probe->acknowledged,
           probe->led_dispatches, probe->worker_wait_failed, probe->complete,
           (unsigned long long)probe->gate_us, (unsigned long long)probe->observed_us,
           (unsigned long long)probe->request_deadline_us);
}

static void dispatch_probe_hold_worker(micropython_binding_op_t op)
{
    volatile dispatch_probe_t *probe = dispatch_probe();
    if(probe->mode == DISPATCH_UNARMED || op != MICROPYTHON_BINDING_OP_LED)
        return;
    static const char queued[] = "Q03LIGHT queued\n";
    micropython_runtime_stdout_write(queued, sizeof(queued) - 1U);
    const uint64_t started = hal_time_us();
    while(started != UINT64_MAX && !probe->complete && hal_time_us() - started < 3200000ULL)
        ;
    if(!probe->complete)
        probe->worker_wait_failed = 1U;
}

static uint8_t dispatch_probe_wait_on_core0(const micropython_binding_control_t *control)
{
    volatile dispatch_probe_t *probe = dispatch_probe();
    if(probe->mode == DISPATCH_UNARMED || control->request_ticket == control->complete_ticket ||
       control->operation != MICROPYTHON_BINDING_OP_LED)
        return 0U;
    micropython_runtime_status_t status;
    micropython_runtime_get_status(&status);
    uint64_t now = hal_time_us();
    if(probe->mode == DISPATCH_AFTER_STOP)
    {
        if(status.state != MICROPYTHON_RUNTIME_STOPPING)
            return 1U;
        probe->gate_us = 0U;
    }
    else
    {
        probe->gate_us = probe->mode == DISPATCH_AFTER_RUN_DEADLINE ? status.deadline_us : control->deadline_us;
        if(!probe->gate_us || now == UINT64_MAX || now < probe->gate_us)
            return 1U;
    }
    if(now == UINT64_MAX)
        return 1U;
    probe->ticket = control->request_ticket;
    probe->state_at_dispatch = status.state;
    probe->observed_us = now;
    probe->request_deadline_us = control->deadline_us;
    return 0U;
}

static void dispatch_probe_completion(const micropython_binding_control_t *control, uint32_t ticket)
{
    volatile dispatch_probe_t *probe = dispatch_probe();
    if(probe->mode == DISPATCH_UNARMED || ticket != probe->ticket)
        return;
    probe->accepted = control->accepted_ticket;
    probe->result = control->result;
    probe->acknowledged = control->cancel_ack_ticket;
    __sync_synchronize();
    probe->complete = control->complete_ticket;
}
