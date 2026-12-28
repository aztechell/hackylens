/* Staged into the real Buttons timer callback. */
#include <inttypes.h>

extern uint64_t hal_time_us(void);
extern void q03_clock_arm(void);
extern unsigned q03_clock_disarm(void);

static unsigned q03_time_request;
static char q03_time_result[176];

void q03_time_queue(unsigned step)
{
    q03_time_result[0] = '\0';
    q03_time_request = step + 1U;
}

void q03_time_observe(void)
{
    if(q03_time_result[0])
        puts(q03_time_result);
    else
        puts("Q03TIME PENDING");
}

static uint8_t q03_cancel_when(const void *context)
{
    return (uint8_t)(hal_time_us() >= *(const uint64_t *)context);
}

static void q03_time_limits(const hk_time_t *time)
{
    uint64_t before = 0U;
    uint64_t after = 0U;
    hk_deadline_t maximum = HK_DEADLINE_IMMEDIATE;
    hk_deadline_t rejected = {UINT64_C(99)};
    const hk_result_t first = hk_time_now_us(time, &before);
    const hk_result_t max_result = hk_time_deadline_after_us(time, Q03_TIME_MAX_US, &maximum);
    const hk_result_t invalid_result = hk_time_deadline_after_us(time, Q03_TIME_MAX_US + 1U, &rejected);
    const hk_result_t last = hk_time_now_us(time, &after);
    snprintf(q03_time_result, sizeof(q03_time_result),
           "Q03TIME LIMIT %d %d %d %d %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64,
           (int)first, (int)max_result, (int)invalid_result, (int)last,
           before, maximum.at_us, rejected.at_us, after);
}

static void q03_time_wait(const hk_time_t *time, unsigned step)
{
    uint64_t before = 0U;
    uint64_t after = 0U;
    const hk_result_t start = hk_time_now_us(time, &before);
    const hk_deadline_t end = {before + Q03_TIME_FAR_US};
    hk_deadline_t wake = end;
    hk_deadline_t deadline = end;
    uint64_t cancel_at = before + Q03_TIME_INTERRUPT_US;
    const hk_cancel_t cancel = {q03_cancel_when, &cancel_at};
    const hk_cancel_t *probe = NULL;
    if(step == 2U)
        wake.at_us = deadline.at_us = before + Q03_TIME_NORMAL_US;
    else if(step == 3U)
        deadline.at_us = cancel_at;
    else if(step == 4U)
        probe = &cancel;
    else if(step == 5U || step == 6U)
    {
        cancel_at = before;
        deadline.at_us = before;
        probe = &cancel;
        if(step == 6U)
            wake.at_us = before;
    }
    const hk_result_t result = hk_time_sleep_until(time, wake, deadline, probe);
    const hk_result_t finish = hk_time_now_us(time, &after);
    snprintf(q03_time_result, sizeof(q03_time_result),
           "Q03TIME WAIT %u %d %d %d %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64 " %" PRIu64,
           step, (int)start, (int)result, (int)finish, before, wake.at_us, deadline.at_us,
           probe ? cancel_at : UINT64_C(0), after);
}

static void q03_time_freeze(const hk_time_t *time)
{
    uint64_t before = 0U;
    uint64_t next = UINT64_C(99);
    const hk_result_t start = hk_time_now_us(time, &before);
    const hk_deadline_t end = {before + Q03_TIME_NORMAL_US};
    const uint64_t observer_before = hal_time_us();
    q03_clock_arm();
    const hk_result_t sleep = hk_time_sleep_until(time, end, end, NULL);
    const unsigned reads = q03_clock_disarm();
    const uint64_t observer_after = hal_time_us();
    const hk_result_t latched = hk_time_now_us(time, &next);
    snprintf(q03_time_result, sizeof(q03_time_result),
           "Q03TIME FAULT %d %d %d %u %" PRIu64 " %" PRIu64 " %" PRIu64,
           (int)start, (int)sleep, (int)latched, reads, next, observer_before, observer_after);
}

static void q03_time_native(const hk_app_context_t *ctx)
{
    if(!q03_time_request)
        return;
    const unsigned step = q03_time_request - 1U;
    q03_time_request = 0U;
    const hk_time_t *time = NULL;
    const hk_result_t acquired = hk_app_context_time(ctx, &time);
    if(acquired != HK_OK)
    {
        snprintf(q03_time_result, sizeof(q03_time_result), "Q03TIME CONTEXT %d", (int)acquired);
        return;
    }
    if(step == 0U)
    {
        uint64_t now = 0U;
        const hk_result_t result = hk_time_now_us(time, &now);
        snprintf(q03_time_result, sizeof(q03_time_result), "Q03TIME CLOCK %d %" PRIu64, (int)result, now);
    }
    else if(step == 1U)
        q03_time_limits(time);
    else if(step <= 6U)
        q03_time_wait(time, step);
    else if(step == 7U)
        q03_time_freeze(time);
}
