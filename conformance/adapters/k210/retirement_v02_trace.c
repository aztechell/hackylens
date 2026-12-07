#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#include "scope_trace.h"

#define CHECK(condition) do { \
    if(!(condition)) { \
        fprintf(stderr, "line %d: %s\n", __LINE__, #condition); \
        return 1; \
    } \
} while(0)

static hk_app_runtime_host_t host;
static _Alignas(HK_APP_STATE_ALIGNMENT) uint8_t storage[16];
static hk_app_wakeup_token_t token;
static hk_app_wakeup_token_t old_token;
static hk_result_t stop_result;
static unsigned completed;
static uint8_t reopened;

static const char *outcome(hk_result_t result)
{
    switch(result)
    {
    case HK_OK: return "success";
    case HK_ERR_IO: return "io";
    case HK_ERR_STALE_HANDLE: return "stale";
    case HK_ERR_INVALID_STATE: return "invalid_state";
    default: return "other";
    }
}

static void try_delivery(const char *phase, const char *capability, hk_app_wakeup_token_t supplied)
{
    const unsigned before = completed;
    const unsigned state_before = storage[0];
    const uint64_t now = hk_app_runtime_host_now_us(&host);
    hk_result_t result = hk_app_switch_wakeup(hk_app_runtime_host_switch(&host), supplied, now);
    printf("{\"event\":\"delivery\",\"phase\":\"%s\",\"capability\":\"%s\",\"outcome\":\"%s\","
           "\"callbacks\":%u,\"state_changed\":%s}\n", phase, capability, outcome(result), completed - before,
           state_before != storage[0] ? "true" : "false");
}

static hk_result_t start(const hk_app_context_t *ctx)
{
    void *state;
    uint32_t bytes;
    if(hk_app_context_state(ctx, &state, &bytes) != HK_OK || state != storage || bytes != sizeof(storage))
        return HK_ERR_INTERNAL;
    storage[0] = 165U;
    if(!reopened)
        scope_trace_claim(ctx);
    return HK_OK;
}

static hk_result_t app_event(const hk_app_context_t *ctx, const hk_app_event_t *event)
{
    if(event->kind == HK_APP_EVENT_RUNTIME_CLOSE)
    {
        try_delivery("notification", "", old_token);
        if(!reopened)
            scope_trace_probe(ctx, "notification");
        return HK_OK;
    }
    if(event->kind == HK_APP_EVENT_WAKEUP)
    {
        ++completed;
        ++storage[0];
        return HK_OK;
    }
    return hk_app_context_wakeup_token(ctx, 17U, &token);
}

static hk_result_t stop(const hk_app_context_t *ctx)
{
    hk_deadline_t deadline;
    const hk_result_t status = hk_app_context_teardown_deadline(ctx, &deadline);
    if(status != HK_OK)
        return status;
    if(!reopened)
    {
        printf("{\"event\":\"stop\",\"deadline_us\":%" PRIu64 "}\n", deadline.at_us);
        try_delivery("stop", "", old_token);
        scope_trace_probe(ctx, "stop");
    }
    return stop_result;
}

static void observe_retirement(const char *capability)
{
    try_delivery("provider", capability, old_token);
}

static hk_result_t cleanup(void *user, hk_deadline_t deadline)
{
    (void)user;
    if(!reopened)
    {
        printf("{\"event\":\"cleanup\",\"deadline_us\":%" PRIu64 ",\"state_byte\":%u}\n",
               deadline.at_us, (unsigned)storage[0]);
        try_delivery("cleanup", "", old_token);
    }
    return HK_OK;
}

static hk_result_t register_completion(hk_app_switch_t *switcher)
{
    const hk_input_event_t input = {.sequence = 1U, .timestamp_us = hk_app_runtime_host_now_us(&host)};
    uint8_t consumed = 0;
    hk_result_t result = hk_app_switch_input(switcher, &input, &consumed);
    return result == HK_OK && !consumed ? HK_ERR_INTERNAL : result;
}

int main(int argc, char **argv)
{
    CHECK(argc == 2 && (strcmp(argv[1], "success") == 0 || strcmp(argv[1], "fault") == 0));
    CHECK(hk_app_runtime_host_init(&host) == HK_OK);
    hk_app_runtime_t *runtime = hk_app_runtime_host_runtime(&host);
    hk_app_switch_t *switcher = hk_app_runtime_host_switch(&host);
    static const hk_app_v2_entry_t entry = {
        .state_storage = storage, .state_capacity_bytes = sizeof(storage),
        .start = start, .event = app_event, .stop = stop,
    };
    hk_app_t app;
    hk_app_runtime_host_fill_app(&app, "retirement-v02", &entry, sizeof(storage));
    runtime->ops.cleanup = cleanup;
    scope_trace_arm(1U);
    scope_trace_observe_retirement(observe_retirement);
    CHECK(hk_app_switch_open(switcher, &app, NULL) == HK_OK);
    CHECK(register_completion(switcher) == HK_OK);
    try_delivery("before_close", "", token);
    CHECK(register_completion(switcher) == HK_OK);
    old_token = token;
    if(strcmp(argv[1], "fault") == 0)
    {
        stop_result = HK_ERR_IO;
        scope_trace_fail_light();
    }
    hk_result_t closed = hk_app_switch_close(switcher, HK_APP_STOP_BACK);
    printf("{\"event\":\"closed\",\"outcome\":\"%s\"}\n", outcome(closed));
    scope_trace_reuse(runtime, storage, sizeof(storage));
    try_delivery("closed", "", old_token);
    reopened = 1U;
    CHECK(hk_app_switch_open(switcher, &app, NULL) == HK_OK);
    CHECK(register_completion(switcher) == HK_OK);
    try_delivery("reopened_old", "", old_token);
    try_delivery("reopened_current", "", token);
    return 0;
}
