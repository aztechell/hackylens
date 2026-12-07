#ifndef _WIN32
#define _POSIX_C_SOURCE 200809L
#endif

#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#else
#include <time.h>
#endif

#include "../firmware/src/app_runtime/runtime_private.h"

#define CHECK(condition)                                                     \
    do                                                                       \
    {                                                                        \
        if(!(condition))                                                     \
        {                                                                    \
            printf("FAIL line=%d: %s\n", __LINE__, #condition);             \
            return 1;                                                        \
        }                                                                    \
    } while(0)

typedef enum
{
    FAIL_NONE = 0,
    FAIL_PREPARE,
    FAIL_PREPARE_PARTIAL,
    FAIL_START,
    FAIL_EVENT,
    FAIL_TICK,
    FAIL_RENDER,
    FAIL_STOP,
    FAIL_CLEANUP,
    FAIL_DEADLINE,
    FAIL_INVALID_DEADLINE,
    PENDING_START,
} fail_point_t;

typedef struct
{
    hk_app_runtime_t *runtime;
    fail_point_t fail;
    char trace[128];
    uint32_t trace_size;
    uint32_t deadline_calls;
    uint32_t cleanup_calls;
    uint32_t stop_calls;
    uint32_t close_event_calls;
    hk_deadline_t stop_deadline;
    hk_deadline_t cleanup_deadline;
    hk_app_stop_reason_t observed_reason;
    hk_app_stop_reason_t close_reason;
    hk_app_runtime_token_t token;
    hk_result_t reentrant_stop;
    hk_result_t reentrant_event;
    uint8_t test_reentrant;
    uint8_t close_event_fails;
    uint8_t request_close;
    volatile uint32_t callback_count;
} fixture_t;

static fixture_t *s_fixture;
static _Alignas(HK_APP_STATE_ALIGNMENT) uint8_t s_state[64];

static hk_app_runtime_event_t input_event(void)
{
    hk_app_runtime_event_t event = {0};

    event.struct_size = sizeof(event);
    event.struct_version = HK_APP_EVENT_VERSION;
    event.kind = HK_APP_EVENT_INPUT;
    return event;
}

static void trace(char value)
{
    if(s_fixture->trace_size + 1U < sizeof(s_fixture->trace))
    {
        s_fixture->trace[s_fixture->trace_size++] = value;
        s_fixture->trace[s_fixture->trace_size] = '\0';
    }
}

static hk_result_t callback_state(const hk_app_context_t *ctx)
{
    void *state = NULL;
    uint32_t size = 0U;
    hk_result_t result = hk_app_context_state(ctx, &state, &size);

    if(result != HK_OK || state != s_state || size != sizeof(s_state))
        return HK_ERR_INTERNAL;
    return HK_OK;
}

static hk_result_t fake_start(const hk_app_context_t *ctx)
{
    hk_app_runtime_event_t event = input_event();

    trace('S');
    if(hk_app_runtime_state(s_fixture->runtime) != HK_APP_RUNTIME_STARTING ||
       hk_app_runtime_stage(s_fixture->runtime) != HK_APP_STAGE_STARTING ||
       callback_state(ctx) != HK_OK ||
       hk_app_context_deferred_token(ctx, &s_fixture->token) != HK_ERR_INVALID_STATE)
        return HK_ERR_INTERNAL;
    s_state[0] = 0x5aU;
    if(s_fixture->test_reentrant)
    {
        s_fixture->reentrant_stop = hk_app_runtime_stop(
            s_fixture->runtime, HK_APP_STOP_SWITCH);
        s_fixture->reentrant_event = hk_app_runtime_event(
            s_fixture->runtime, &event);
    }
    if(s_fixture->fail == PENDING_START)
        return HK_PENDING;
    return s_fixture->fail == FAIL_START ? HK_ERR_IO : HK_OK;
}

static hk_result_t fake_event(
    const hk_app_context_t *ctx,
    const hk_app_runtime_event_t *event)
{
    s_fixture->callback_count++;
    if(event->kind == HK_APP_EVENT_TIMER)
        trace('T');
    else
        trace('E');
    hk_app_runtime_stage_t stage = event->kind == HK_APP_EVENT_RUNTIME_CLOSE ?
        HK_APP_STAGE_CLOSING : HK_APP_STAGE_RUNNING;
    if(hk_app_runtime_state(s_fixture->runtime) != HK_APP_RUNTIME_RUNNING ||
       hk_app_runtime_stage(s_fixture->runtime) != stage ||
       callback_state(ctx) != HK_OK)
        return HK_ERR_INTERNAL;
    if(event->kind == HK_APP_EVENT_RUNTIME_CLOSE)
    {
        s_fixture->close_event_calls++;
        s_fixture->close_reason = event->data.close.reason;
        s_fixture->observed_reason = event->data.close.reason;
        if(s_fixture->close_event_fails)
            return HK_ERR_LIMIT;
    }
    if(event->kind == HK_APP_EVENT_INPUT && s_fixture->token.slot == 0U &&
       hk_app_context_deferred_token(ctx, &s_fixture->token) != HK_OK)
        return HK_ERR_INTERNAL;
    if(s_fixture->request_close && event->kind == HK_APP_EVENT_INPUT &&
       hk_app_context_request_close(ctx) != HK_OK)
        return HK_ERR_INTERNAL;
    if(s_fixture->test_reentrant)
    {
        s_fixture->reentrant_stop = hk_app_runtime_stop(
            s_fixture->runtime, HK_APP_STOP_SWITCH);
        s_fixture->reentrant_event = hk_app_runtime_event(
            s_fixture->runtime, event);
    }
    if(event->kind == HK_APP_EVENT_TIMER)
        return s_fixture->fail == FAIL_TICK ? HK_ERR_IO : HK_OK;
    return s_fixture->fail == FAIL_EVENT ? HK_ERR_IO : HK_OK;
}

static hk_result_t fake_render(
    const hk_app_context_t *ctx,
    hk_app_surface_t surface)
{
    (void)surface;
    trace('R');
    if(hk_app_runtime_state(s_fixture->runtime) != HK_APP_RUNTIME_RUNNING ||
       hk_app_runtime_stage(s_fixture->runtime) != HK_APP_STAGE_RUNNING ||
       callback_state(ctx) != HK_OK)
        return HK_ERR_INTERNAL;
    return s_fixture->fail == FAIL_RENDER ? HK_ERR_IO : HK_OK;
}

static hk_result_t fake_stop(const hk_app_context_t *ctx)
{
    trace('X');
    s_fixture->stop_calls++;
    if(hk_app_runtime_state(s_fixture->runtime) != HK_APP_RUNTIME_STOPPING ||
       hk_app_runtime_stage(s_fixture->runtime) != HK_APP_STAGE_STOPPING ||
       callback_state(ctx) != HK_OK ||
       hk_app_context_teardown_deadline(
           ctx, &s_fixture->stop_deadline) != HK_OK)
        return HK_ERR_INTERNAL;
    if(hk_app_runtime_validate_token(
           s_fixture->runtime, s_fixture->token) != HK_ERR_STALE_HANDLE)
        return HK_ERR_INTERNAL;
    return s_fixture->fail == FAIL_STOP ? HK_ERR_IO : HK_OK;
}

static const hk_app_v2_entry_t s_entry = {
    .state_storage = s_state,
    .state_capacity_bytes = sizeof(s_state),
    .start = fake_start,
    .event = fake_event,
    .render = fake_render,
    .stop = fake_stop,
};

static hk_app_t descriptor(void)
{
    hk_app_t app = {0};

    app.struct_size = sizeof(hk_app_t);
    app.struct_version = HK_APP_DESCRIPTOR_VERSION;
    app.id = "fixture";
    app.entry = &s_entry;
    app.limits.static_ram_bytes = sizeof(s_state);
    app.limits.stack_bytes = 256U;
    app.limits.state_bytes = sizeof(s_state);
    app.limits.state_alignment = HK_APP_STATE_ALIGNMENT;
    app.limits.tick_interval_us = 20000U;
    app.limits.tick_budget_us = 1000U;
    app.limits.render_budget_us = 1000U;
    return app;
}

static hk_result_t fake_prepare(
    void *user,
    const hk_app_t *app)
{
    fixture_t *fixture = user;

    (void)app;
    trace('I');
    if(hk_app_runtime_state(fixture->runtime) != HK_APP_RUNTIME_STARTING ||
       hk_app_runtime_stage(fixture->runtime) != HK_APP_STAGE_STARTING)
        return HK_ERR_INTERNAL;
    if(fixture->fail == FAIL_PREPARE ||
       fixture->fail == FAIL_PREPARE_PARTIAL)
        return HK_ERR_NOT_DECLARED;
    return HK_OK;
}

static hk_result_t fake_cleanup(
    void *user,
    hk_deadline_t deadline)
{
    fixture_t *fixture = user;

    trace('O');
    fixture->cleanup_calls++;
    fixture->cleanup_deadline = deadline;
    if(hk_app_runtime_state(fixture->runtime) != HK_APP_RUNTIME_STOPPING ||
       hk_app_runtime_stage(fixture->runtime) != HK_APP_STAGE_SCOPE_CLEANUP ||
       (fixture->fail != FAIL_PREPARE_PARTIAL && fixture->fail != FAIL_PREPARE && s_state[0] != 0x5aU))
        return HK_ERR_INTERNAL;
    return fixture->fail == FAIL_CLEANUP ? HK_ERR_IO : HK_OK;
}

static hk_result_t fake_deadline(
    void *user,
    uint64_t duration_us,
    hk_deadline_t *deadline)
{
    fixture_t *fixture = user;

    trace('D');
    fixture->deadline_calls++;
    if(duration_us != HK_APP_RUNTIME_TEARDOWN_BUDGET_US)
        return HK_ERR_LIMIT;
    if(fixture->fail == FAIL_DEADLINE)
        return HK_ERR_IO;
    if(fixture->fail == FAIL_INVALID_DEADLINE)
    {
        deadline->at_us = UINT64_MAX;
        return HK_OK;
    }
    deadline->at_us = UINT64_C(987654321);
    return HK_OK;
}

static hk_result_t fake_now(void *user, uint64_t *value)
{
    (void)user;
    *value = 0U;
    return HK_OK;
}

static int reset_fixture(fixture_t *fixture, hk_app_runtime_t *runtime)
{
    static const hk_app_runtime_ops_t ops_template = {
        .prepare = fake_prepare,
        .cleanup = fake_cleanup,
        .deadline_after_us = fake_deadline,
        .now_us = fake_now,
    };
    hk_app_runtime_ops_t ops = ops_template;

    memset(fixture, 0, sizeof(*fixture));
    memset(runtime, 0, sizeof(*runtime));
    fixture->runtime = runtime;
    s_fixture = fixture;
    ops.user = fixture;
    CHECK(hk_app_runtime_init(
        runtime, &ops, HK_APP_RUNTIME_TEARDOWN_BUDGET_US) == HK_OK);
    return 0;
}

static int check_normal_lifecycle(void)
{
    fixture_t fixture;
    hk_app_runtime_t runtime;
    hk_app_runtime_event_t event = input_event();
    hk_app_runtime_surface_t surface = {0};
    hk_app_t app = descriptor();
    hk_app_context_t *retained;
    void *state = NULL;
    uint32_t state_size = 0U;

    CHECK(reset_fixture(&fixture, &runtime) == 0);
    CHECK(hk_app_runtime_launch(&runtime, &app) == HK_OK);
    CHECK(strcmp(fixture.trace, "IS") == 0);
    CHECK(hk_app_runtime_state(&runtime) == HK_APP_RUNTIME_RUNNING);
    CHECK(hk_app_runtime_stage(&runtime) == HK_APP_STAGE_RUNNING);
    retained = &runtime.context;
    CHECK(hk_app_context_state(retained, &state, &state_size) ==
          HK_ERR_WRONG_CONTEXT);
    CHECK(hk_app_runtime_event(&runtime, &event) == HK_OK);
    CHECK(hk_app_runtime_validate_token(&runtime, fixture.token) == HK_OK);
    event.kind = HK_APP_EVENT_TIMER;
    CHECK(hk_app_runtime_event(&runtime, &event) == HK_OK);
    surface.context_generation = runtime.context_generation;
    surface.valid = 1U;
    CHECK(hk_app_runtime_render_callback(&runtime, &surface) == HK_OK);
    CHECK(hk_app_runtime_stop(&runtime, HK_APP_STOP_BACK) == HK_OK);
    CHECK(strcmp(fixture.trace, "ISETREDXO") == 0);
    CHECK(fixture.deadline_calls == 1U);
    CHECK(fixture.cleanup_calls == 1U);
    CHECK(fixture.stop_calls == 1U);
    CHECK(fixture.observed_reason == HK_APP_STOP_BACK);
    CHECK(fixture.stop_deadline.at_us == UINT64_C(987654321));
    CHECK(fixture.cleanup_deadline.at_us == fixture.stop_deadline.at_us);
    CHECK(hk_app_runtime_validate_token(&runtime, fixture.token) ==
          HK_ERR_STALE_HANDLE);
    CHECK(hk_app_context_teardown_deadline(
        retained, &fixture.stop_deadline) == HK_ERR_STALE_HANDLE);
    CHECK(hk_app_runtime_state(&runtime) == HK_APP_RUNTIME_INACTIVE);
    CHECK(hk_app_runtime_stage(&runtime) == HK_APP_STAGE_REUSABLE);
    CHECK(hk_app_runtime_stop(&runtime, HK_APP_STOP_SWITCH) == HK_OK);
    CHECK(fixture.stop_calls == 1U);
    for(uint32_t index = 0U; index < sizeof(s_state); index++)
        CHECK(s_state[index] == 0U);

    {
        hk_app_runtime_token_t stale = fixture.token;

        fixture.token = (hk_app_runtime_token_t){0};
        fixture.trace_size = 0U;
        fixture.trace[0] = '\0';
        CHECK(hk_app_runtime_launch(&runtime, &app) == HK_OK);
        CHECK(hk_app_runtime_validate_token(&runtime, stale) ==
              HK_ERR_STALE_HANDLE);
        event.kind = HK_APP_EVENT_INPUT;
        CHECK(hk_app_runtime_event(&runtime, &event) == HK_OK);
        CHECK(hk_app_runtime_validate_token(&runtime, fixture.token) == HK_OK);
        CHECK(hk_app_runtime_stop(&runtime, HK_APP_STOP_COMPLETED) == HK_OK);
    }
    return 0;
}

static int check_launch_faults(void)
{
    static const struct
    {
        fail_point_t fail;
        hk_result_t expected;
        const char *trace;
        uint32_t stop_calls;
        uint32_t cleanup_calls;
        uint32_t deadline_calls;
    } cases[] = {
        {FAIL_PREPARE, HK_ERR_NOT_DECLARED, "IDO", 0U, 1U, 1U},
        {FAIL_PREPARE_PARTIAL, HK_ERR_NOT_DECLARED, "IDO", 0U, 1U, 1U},
        {FAIL_START, HK_ERR_IO, "ISDXO", 1U, 1U, 1U},
        {PENDING_START, HK_ERR_INVALID_STATE, "ISDXO", 1U, 1U, 1U},
    };

    for(uint32_t index = 0U; index < sizeof(cases) / sizeof(cases[0]); index++)
    {
        fixture_t fixture;
        hk_app_runtime_t runtime;
        hk_app_t app = descriptor();

        CHECK(reset_fixture(&fixture, &runtime) == 0);
        fixture.fail = cases[index].fail;
        CHECK(hk_app_runtime_launch(&runtime, &app) == cases[index].expected);
        CHECK(strcmp(fixture.trace, cases[index].trace) == 0);
        CHECK(fixture.stop_calls == cases[index].stop_calls);
        CHECK(fixture.cleanup_calls == cases[index].cleanup_calls);
        CHECK(fixture.deadline_calls == cases[index].deadline_calls);
        CHECK(hk_app_runtime_state(&runtime) == HK_APP_RUNTIME_INACTIVE);
    }
    return 0;
}

static int check_running_faults(void)
{
    static const fail_point_t failures[] = {
        FAIL_EVENT, FAIL_TICK, FAIL_RENDER,
    };

    for(uint32_t index = 0U; index < sizeof(failures) / sizeof(failures[0]); index++)
    {
        fixture_t fixture;
        hk_app_runtime_t runtime;
        hk_app_runtime_event_t event = input_event();
        hk_app_runtime_surface_t surface = {0};
        hk_app_t app = descriptor();
        hk_result_t result;

        CHECK(reset_fixture(&fixture, &runtime) == 0);
        CHECK(hk_app_runtime_launch(&runtime, &app) == HK_OK);
        fixture.fail = failures[index];
        fixture.close_event_fails = failures[index] == FAIL_TICK;
        if(failures[index] == FAIL_EVENT)
            result = hk_app_runtime_event(&runtime, &event);
        else if(failures[index] == FAIL_TICK)
        {
            event.kind = HK_APP_EVENT_TIMER;
            result = hk_app_runtime_event(&runtime, &event);
        }
        else
        {
            surface.context_generation = runtime.context_generation;
            surface.valid = 1U;
            result = hk_app_runtime_render_callback(&runtime, &surface);
            CHECK(result == HK_ERR_IO);
            CHECK(hk_app_runtime_state(&runtime) == HK_APP_RUNTIME_RUNNING);
            result = hk_app_runtime_stop_with_result(&runtime, HK_APP_STOP_CALLBACK_FAILED, result);
        }
        CHECK(result == HK_ERR_IO);
        CHECK(fixture.close_event_calls == 1U);
        CHECK(fixture.close_reason == HK_APP_STOP_CALLBACK_FAILED);
        CHECK(fixture.observed_reason == HK_APP_STOP_CALLBACK_FAILED);
        CHECK(fixture.stop_calls == 1U);
        CHECK(fixture.cleanup_calls == 1U && fixture.deadline_calls == 1U);
        CHECK(hk_app_runtime_first_error(&runtime) == HK_ERR_IO);
        CHECK(hk_app_runtime_state(&runtime) == HK_APP_RUNTIME_INACTIVE);
    }
    return 0;
}

static int check_teardown_faults_and_reentrancy(void)
{
    static const fail_point_t failures[] = {
        FAIL_DEADLINE, FAIL_INVALID_DEADLINE, FAIL_STOP,
        FAIL_CLEANUP,
    };

    for(uint32_t index = 0U; index < sizeof(failures) / sizeof(failures[0]); index++)
    {
        fixture_t fixture;
        hk_app_runtime_t runtime;
        hk_app_t app = descriptor();

        CHECK(reset_fixture(&fixture, &runtime) == 0);
        CHECK(hk_app_runtime_launch(&runtime, &app) == HK_OK);
        fixture.fail = failures[index];
        CHECK(hk_app_runtime_stop(&runtime, HK_APP_STOP_SWITCH) ==
              (failures[index] == FAIL_INVALID_DEADLINE ? HK_ERR_INTERNAL :
                                                        HK_ERR_IO));
        CHECK(fixture.deadline_calls == 1U);
        CHECK(fixture.stop_calls == 1U);
        CHECK(fixture.cleanup_calls == 1U);
        CHECK(hk_app_runtime_state(&runtime) == HK_APP_RUNTIME_INACTIVE);
        if(failures[index] == FAIL_DEADLINE ||
           failures[index] == FAIL_INVALID_DEADLINE)
        {
            CHECK(fixture.stop_deadline.at_us == 0U);
            CHECK(fixture.cleanup_deadline.at_us == 0U);
        }
    }

    {
        fixture_t fixture;
        hk_app_runtime_t runtime;
        hk_app_runtime_event_t event = input_event();
        hk_app_t app = descriptor();

        CHECK(reset_fixture(&fixture, &runtime) == 0);
        fixture.test_reentrant = 1U;
        CHECK(hk_app_runtime_launch(&runtime, &app) == HK_OK);
        CHECK(fixture.reentrant_stop == HK_ERR_INVALID_STATE);
        CHECK(fixture.reentrant_event == HK_ERR_INVALID_STATE);
        CHECK(hk_app_runtime_event(&runtime, &event) == HK_OK);
        CHECK(fixture.reentrant_stop == HK_ERR_INVALID_STATE);
        CHECK(fixture.reentrant_event == HK_ERR_INVALID_STATE);
        CHECK(hk_app_runtime_stop(&runtime, HK_APP_STOP_COMPLETED) == HK_OK);
    }
    return 0;
}

static int check_stop_reasons_and_descriptor_guards(void)
{
    for(unsigned reason = 0U; reason <= 8U; reason++)
    {
        fixture_t fixture;
        hk_app_runtime_t runtime;
        hk_app_t app = descriptor();

        CHECK(reset_fixture(&fixture, &runtime) == 0);
        CHECK(hk_app_runtime_launch(&runtime, &app) == HK_OK);
        CHECK(hk_app_runtime_stop(
            &runtime, (hk_app_stop_reason_t)reason) == HK_OK);
        CHECK(fixture.observed_reason ==
              (reason <= HK_APP_STOP_SHUTDOWN ? (hk_app_stop_reason_t)reason :
                                                HK_APP_STOP_FORCED));
    }

    {
        fixture_t fixture;
        hk_app_runtime_t runtime;
        hk_app_t app = descriptor();
        hk_app_v2_entry_t bad_entry = s_entry;

        CHECK(reset_fixture(&fixture, &runtime) == 0);
        app.limits.state_bytes = sizeof(s_state) + 1U;
        CHECK(hk_app_runtime_launch(&runtime, &app) == HK_ERR_INVALID_ARGUMENT);
        app = descriptor();
        app.limits.state_alignment = 32U;
        CHECK(hk_app_runtime_launch(&runtime, &app) == HK_ERR_INVALID_ARGUMENT);
        app = descriptor();
        app.limits.state_alignment = 8U;
        CHECK(hk_app_runtime_launch(&runtime, &app) == HK_ERR_INVALID_ARGUMENT);
        app = descriptor();
        app.limits.tick_budget_us = 0U;
        CHECK(hk_app_runtime_launch(&runtime, &app) == HK_ERR_INVALID_ARGUMENT);
        app = descriptor();
        bad_entry.state_storage = &s_state[1];
        app.entry = &bad_entry;
        CHECK(hk_app_runtime_launch(&runtime, &app) == HK_ERR_INVALID_ARGUMENT);
        app = descriptor();
        app.entry = NULL;
        CHECK(hk_app_runtime_launch(&runtime, &app) == HK_ERR_INVALID_ARGUMENT);
    }
    return 0;
}

static int check_request_close(void)
{
    fixture_t fixture;
    hk_app_runtime_t runtime;
    hk_app_runtime_event_t event = input_event();
    hk_app_t app = descriptor();

    CHECK(reset_fixture(&fixture, &runtime) == 0);
    CHECK(hk_app_runtime_launch(&runtime, &app) == HK_OK);
    fixture.request_close = 1U;
    CHECK(hk_app_runtime_event(&runtime, &event) == HK_OK);
    CHECK(fixture.close_reason == HK_APP_STOP_COMPLETED);
    CHECK(fixture.stop_calls == 1U);
    CHECK(hk_app_runtime_state(&runtime) == HK_APP_RUNTIME_INACTIVE);
    return 0;
}

static int check_generation_retirement(void)
{
    fixture_t fixture;
    hk_app_runtime_t runtime;
    hk_app_t app = descriptor();

    CHECK(reset_fixture(&fixture, &runtime) == 0);
    runtime.context_generation = UINT32_MAX;
    CHECK(hk_app_runtime_launch(&runtime, &app) == HK_OK);
    CHECK(hk_app_runtime_stop(&runtime, HK_APP_STOP_COMPLETED) == HK_OK);
    CHECK(hk_app_runtime_state(&runtime) == HK_APP_RUNTIME_FAULTED);
    CHECK(hk_app_runtime_launch(&runtime, &app) == HK_ERR_INVALID_STATE);
    return 0;
}

static hk_app_wakeup_token_t *s_wakeup_probe;
static hk_result_t s_wakeup_result;
static uint8_t s_cancel_wakeup;

static hk_result_t wakeup_probe_event(const hk_app_context_t *ctx,
                                      const hk_app_event_t *event)
{
    if(event->kind != HK_APP_EVENT_MEDIA)
        return fake_event(ctx, event);
    s_wakeup_result = s_cancel_wakeup ? hk_app_context_cancel_wakeup_token(ctx, *s_wakeup_probe) :
        hk_app_context_wakeup_token(ctx, 7U, s_wakeup_probe);
    return HK_OK;
}

static hk_result_t wakeup_probe(hk_app_runtime_t *runtime, hk_app_wakeup_token_t *token,
                                uint8_t cancel)
{
    hk_app_event_t event = input_event();
    event.kind = HK_APP_EVENT_MEDIA;
    s_wakeup_probe = token;
    s_cancel_wakeup = cancel;
    hk_result_t result = hk_app_runtime_event(runtime, &event);
    return result == HK_OK ? s_wakeup_result : result;
}

static hk_result_t complete_wakeup(hk_app_runtime_t *runtime, hk_app_wakeup_token_t token)
{
    hk_app_event_t event = input_event();
    event.kind = HK_APP_EVENT_WAKEUP;
    event.data.wakeup.token = token;
    return hk_app_runtime_event(runtime, &event);
}

static int check_bounded_wakeup_operations(void)
{
    fixture_t fixture;
    hk_app_runtime_t runtime, reopened;
    hk_app_t app = descriptor();
    hk_app_v2_entry_t entry = s_entry;
    hk_app_wakeup_token_t registered[HK_APP_MAX_PENDING_WAKEUPS];
    hk_app_wakeup_token_t replacement = {.value = 99U};
    hk_app_wakeup_token_t last = {0};

    entry.event = wakeup_probe_event;
    app.entry = &entry;
    CHECK(reset_fixture(&fixture, &runtime) == 0);
    CHECK(hk_app_runtime_launch(&runtime, &app) == HK_OK);
    for(unsigned i = 0U; i < HK_APP_MAX_PENDING_WAKEUPS; ++i)
    {
        CHECK(wakeup_probe(&runtime, &registered[i], 0U) == HK_OK);
        CHECK(registered[i].operation == i + 1U);
    }
    CHECK(wakeup_probe(&runtime, &replacement, 0U) == HK_ERR_BUSY);
    CHECK(replacement.value == 99U && replacement.operation == 0U);
    CHECK(wakeup_probe(&runtime, &registered[0], 1U) == HK_OK);
    CHECK(wakeup_probe(&runtime, &registered[0], 1U) == HK_ERR_STALE_HANDLE);
    CHECK(complete_wakeup(&runtime, registered[0]) == HK_ERR_STALE_HANDLE);
    CHECK(wakeup_probe(&runtime, &replacement, 0U) == HK_OK);
    CHECK(replacement.value == registered[0].value && replacement.operation > registered[0].operation);
    CHECK(complete_wakeup(&runtime, registered[0]) == HK_ERR_STALE_HANDLE);
    CHECK(complete_wakeup(&runtime, replacement) == HK_OK);
    CHECK(complete_wakeup(&runtime, replacement) == HK_ERR_STALE_HANDLE);
    CHECK(hk_app_runtime_validate_wakeup_token(&runtime, registered[1]) == HK_OK);

    runtime.last_wakeup_operation = UINT32_MAX - 1U;
    CHECK(wakeup_probe(&runtime, &last, 0U) == HK_OK && last.operation == UINT32_MAX);
    CHECK(complete_wakeup(&runtime, last) == HK_OK);
    CHECK(wakeup_probe(&runtime, &last, 0U) == HK_ERR_LIMIT && last.operation == UINT32_MAX);
    CHECK(hk_app_runtime_stop(&runtime, HK_APP_STOP_COMPLETED) == HK_OK);

    /* Match the local generation and operation in two freshly initialized runtimes. */
    CHECK(reset_fixture(&fixture, &runtime) == 0);
    CHECK(hk_app_runtime_launch(&runtime, &app) == HK_OK);
    CHECK(wakeup_probe(&runtime, &registered[0], 0U) == HK_OK);
    CHECK(hk_app_runtime_stop(&runtime, HK_APP_STOP_COMPLETED) == HK_OK);
    CHECK(reset_fixture(&fixture, &reopened) == 0);
    CHECK(hk_app_runtime_launch(&reopened, &app) == HK_OK);
    CHECK(wakeup_probe(&reopened, &replacement, 0U) == HK_OK);
    CHECK(registered[0].context_generation == replacement.context_generation);
    CHECK(registered[0].operation == replacement.operation);
    CHECK(registered[0].value == replacement.value);
    CHECK(registered[0].epoch != replacement.epoch);
    CHECK(complete_wakeup(&reopened, registered[0]) == HK_ERR_STALE_HANDLE);
    CHECK(complete_wakeup(&reopened, replacement) == HK_OK);
    CHECK(hk_app_runtime_stop(&reopened, HK_APP_STOP_COMPLETED) == HK_OK);
    return 0;
}

static uint64_t monotonic_ns(void)
{
#ifdef _WIN32
    LARGE_INTEGER counter;
    LARGE_INTEGER frequency;
    uint64_t seconds;
    uint64_t remainder;

    if(!QueryPerformanceFrequency(&frequency) || frequency.QuadPart <= 0 ||
       !QueryPerformanceCounter(&counter) || counter.QuadPart < 0)
        return 0U;
    seconds = (uint64_t)counter.QuadPart / (uint64_t)frequency.QuadPart;
    remainder = (uint64_t)counter.QuadPart % (uint64_t)frequency.QuadPart;
    return seconds * UINT64_C(1000000000) +
           remainder * UINT64_C(1000000000) /
               (uint64_t)frequency.QuadPart;
#else
    struct timespec value;

    if(clock_gettime(CLOCK_MONOTONIC, &value) != 0)
        return 0U;
    return (uint64_t)value.tv_sec * UINT64_C(1000000000) +
           (uint64_t)value.tv_nsec;
#endif
}

static int compare_u64(const void *left, const void *right)
{
    uint64_t a = *(const uint64_t *)left;
    uint64_t b = *(const uint64_t *)right;
    return a < b ? -1 : a > b ? 1 : 0;
}

static hk_result_t benchmark_callback(const hk_app_context_t *ctx)
{
    (void)ctx;
    return HK_OK;
}

static hk_result_t benchmark_event(
    const hk_app_context_t *ctx,
    const hk_app_runtime_event_t *event)
{
    (void)ctx;
    (void)event;
    return HK_OK;
}

static hk_result_t benchmark_render(
    const hk_app_context_t *ctx,
    hk_app_surface_t surface)
{
    (void)ctx;
    (void)surface;
    return HK_OK;
}

static hk_result_t benchmark_stop(const hk_app_context_t *ctx)
{
    (void)ctx;
    return HK_OK;
}

static hk_result_t benchmark_prepare(
    void *user,
    const hk_app_t *descriptor)
{
    (void)user;
    (void)descriptor;
    return HK_OK;
}

static hk_result_t benchmark_cleanup(
    void *user,
    hk_deadline_t deadline)
{
    (void)user;
    (void)deadline;
    return HK_OK;
}

static hk_result_t benchmark_deadline(
    void *user,
    uint64_t duration_us,
    hk_deadline_t *deadline)
{
    (void)user;
    deadline->at_us = duration_us;
    return HK_OK;
}

static int check_lifecycle_latency(
    uint64_t *event_p99_ns,
    uint64_t *launch_p99_ns,
    uint64_t *stop_p99_ns)
{
    enum { SAMPLE_COUNT = 101, ITERATIONS = 1000 };
    static _Alignas(HK_APP_STATE_ALIGNMENT) uint8_t benchmark_state[16];
    static const hk_app_v2_entry_t benchmark_entry = {
        .state_storage = benchmark_state,
        .state_capacity_bytes = sizeof(benchmark_state),
        .start = benchmark_callback,
        .event = benchmark_event,
        .render = benchmark_render,
        .stop = benchmark_stop,
    };
    const hk_app_runtime_ops_t ops = {
        .prepare = benchmark_prepare,
        .cleanup = benchmark_cleanup,
        .deadline_after_us = benchmark_deadline,
    };
    hk_app_runtime_t runtime;
    hk_app_runtime_event_t event = input_event();
    hk_app_t app = descriptor();
    uint64_t event_samples[SAMPLE_COUNT];
    uint64_t launch_samples[SAMPLE_COUNT];
    uint64_t stop_samples[SAMPLE_COUNT];

    app.entry = &benchmark_entry;
    app.limits.static_ram_bytes = sizeof(benchmark_state);
    app.limits.state_bytes = sizeof(benchmark_state);
    CHECK(hk_app_runtime_init(
        &runtime, &ops, HK_APP_RUNTIME_TEARDOWN_BUDGET_US) == HK_OK);
    CHECK(hk_app_runtime_launch(&runtime, &app) == HK_OK);
    for(uint32_t sample = 0U; sample < SAMPLE_COUNT; sample++)
    {
        uint64_t started = monotonic_ns();
        CHECK(started != 0U);
        for(uint32_t iteration = 0U; iteration < ITERATIONS; iteration++)
            CHECK(hk_app_runtime_event(&runtime, &event) == HK_OK);
        event_samples[sample] = (monotonic_ns() - started) / ITERATIONS;
    }
    CHECK(hk_app_runtime_stop(&runtime, HK_APP_STOP_COMPLETED) == HK_OK);

    for(uint32_t sample = 0U; sample < SAMPLE_COUNT; sample++)
    {
        uint64_t launch_total = 0U;
        uint64_t stop_total = 0U;

        for(uint32_t iteration = 0U; iteration < ITERATIONS; iteration++)
        {
            uint64_t started = monotonic_ns();
            CHECK(started != 0U);
            CHECK(hk_app_runtime_launch(&runtime, &app) == HK_OK);
            launch_total += monotonic_ns() - started;

            started = monotonic_ns();
            CHECK(started != 0U);
            CHECK(hk_app_runtime_stop(
                &runtime, HK_APP_STOP_COMPLETED) == HK_OK);
            stop_total += monotonic_ns() - started;
        }
        launch_samples[sample] = launch_total / ITERATIONS;
        stop_samples[sample] = stop_total / ITERATIONS;
    }

    qsort(event_samples, SAMPLE_COUNT, sizeof(event_samples[0]), compare_u64);
    qsort(launch_samples, SAMPLE_COUNT, sizeof(launch_samples[0]), compare_u64);
    qsort(stop_samples, SAMPLE_COUNT, sizeof(stop_samples[0]), compare_u64);
    *event_p99_ns = event_samples[99];
    *launch_p99_ns = launch_samples[99];
    *stop_p99_ns = stop_samples[99];
    CHECK(*event_p99_ns <= UINT64_C(100000));
    CHECK(*launch_p99_ns <= UINT64_C(100000));
    CHECK(*stop_p99_ns <= UINT64_C(100000));
    return 0;
}

int main(void)
{
    uint64_t event_p99_ns = 0U;
    uint64_t launch_p99_ns = 0U;
    uint64_t stop_p99_ns = 0U;

    CHECK(check_normal_lifecycle() == 0);
    CHECK(check_launch_faults() == 0);
    CHECK(check_running_faults() == 0);
    CHECK(check_teardown_faults_and_reentrancy() == 0);
    CHECK(check_stop_reasons_and_descriptor_guards() == 0);
    CHECK(check_request_close() == 0);
    CHECK(check_generation_retirement() == 0);
    CHECK(check_bounded_wakeup_operations() == 0);
    CHECK(check_lifecycle_latency(
        &event_p99_ns, &launch_p99_ns, &stop_p99_ns) == 0);
    printf(
        "APP_RUNTIME_V2_OK host_event_p99_ns=%llu host_launch_p99_ns=%llu "
        "host_stop_p99_ns=%llu limit_us=100 "
        "samples=101 iterations=1000\n",
        (unsigned long long)event_p99_ns,
        (unsigned long long)launch_p99_ns,
        (unsigned long long)stop_p99_ns);
    return 0;
}
