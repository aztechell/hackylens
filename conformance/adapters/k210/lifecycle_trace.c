#include "app_runtime_host_support.h"
#include "scope_trace.h"

#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static hk_app_runtime_host_t host;
static hk_app_switch_t *switcher;
static hk_result_t (*prepare_next)(void *, const hk_app_t *);
static hk_result_t (*cleanup_next)(void *, hk_deadline_t);
static hk_result_t (*deadline_next)(void *, uint64_t, hk_deadline_t *);
static hk_result_t (*switch_clock_next)(void *, uint64_t *);
static hk_result_t (*runtime_clock_next)(void *, uint64_t *);
static hk_result_t (*present_next)(void *, hk_deadline_t);
static hk_result_t (*abort_next)(void *);
static hk_app_wakeup_token_t saved_wakeup;
static hk_app_wakeup_token_t prior_wakeup;
static hk_app_context_t saved_context;
static const hk_app_context_t *active_context;
static int fail_start;
static int fail_event;
static int close_during_start;
static int media_during_start;
static int close_during_media;
static uint64_t timer_work_us;
static int fail_deadline;
static int stop_overrun;
static int probe_saved_context;
static int fail_switch_clock;
static int fail_clock_after_timer;
static int fail_next_clock;
static int regress_clock_at_timer_start;
static int regress_clock_after_timer;
static int close_on_timer;
static int fail_timer_callback;
static int fail_close_event;
static int fail_stop;
static int fail_render;
static int fail_present;
static int back_during_start;
static int close_on_back;
static int probe_close_phases;
static int fail_after_close_request;
static const char *pending_phase;
static hk_app_surface_t *returned_surface;
static uint64_t render_work_us;
static int close_on_render;
static int fail_clock_after_render;
static int trace_render_boundary;
static _Alignas(HK_APP_STATE_ALIGNMENT) uint8_t state[16];

static const char *outcome(hk_result_t result)
{
    switch(result)
    {
    case HK_OK: return "success";
    case HK_PENDING: return "pending";
    case HK_ERR_INVALID_ARGUMENT: return "invalid_argument";
    case HK_ERR_CANCELLED: return "cancelled";
    case HK_ERR_STALE_HANDLE: return "stale";
    case HK_ERR_INVALID_STATE: return "invalid_state";
    case HK_ERR_WRONG_CONTEXT: return "wrong_context";
    case HK_ERR_BUSY: return "busy";
    case HK_ERR_IO: return "io";
    case HK_ERR_INTERNAL: return "internal";
    case HK_ERR_DEADLINE_EXCEEDED: return "deadline";
    case HK_ERR_LIMIT: return "limit";
    default: return "unexpected_result";
    }
}

static hk_result_t prepare(void *user, const hk_app_t *app)
{
    hk_result_t result = prepare_next(user, app);
    result = scope_trace_prepare(hk_app_runtime_host_runtime(&host), result);
    printf("{\"event\":\"prepare\",\"app\":\"%s\",\"outcome\":\"%s\"}\n",
           app->id, outcome(result));
    return result;
}

static hk_result_t cleanup(void *user, hk_deadline_t deadline)
{
    hk_result_t result = cleanup_next(user, deadline);
    printf("{\"event\":\"retire\",\"deadline_us\":%" PRIu64
           ",\"now_us\":%" PRIu64 ",\"outcome\":\"%s\"}\n",
           deadline.at_us, hk_app_runtime_host_now_us(&host), outcome(result));
    return result;
}

static hk_result_t create_deadline(void *user, uint64_t budget, hk_deadline_t *deadline)
{
    hk_result_t result = fail_deadline ? HK_ERR_INTERNAL : deadline_next(user, budget, deadline);
    scope_trace_deadline(budget, *deadline, result);
    return result;
}

static hk_result_t read_switch_clock(void *user, uint64_t *now)
{
    if(fail_switch_clock || fail_next_clock)
    {
        fail_switch_clock = 0;
        fail_next_clock = 0;
        return HK_ERR_IO;
    }
    hk_result_t result = switch_clock_next(user, now);
    if(result == HK_OK && regress_clock_at_timer_start)
    {
        regress_clock_at_timer_start = 0;
        --*now;
    }
    return result;
}

static hk_result_t read_runtime_clock(void *user, uint64_t *now)
{
    if(fail_next_clock)
    {
        fail_next_clock = 0;
        return HK_ERR_IO;
    }
    return runtime_clock_next(user, now);
}

static hk_result_t present(void *user, hk_deadline_t deadline)
{
    hk_result_t result = fail_present ? HK_ERR_IO : present_next(user, deadline);
    printf("{\"event\":\"present\",\"outcome\":\"%s\"}\n", outcome(result));
    return result;
}

static hk_result_t abort_render(void *user)
{
    hk_result_t result = abort_next(user);
    if(trace_render_boundary)
        printf("{\"event\":\"abort_render\",\"outcome\":\"%s\"}\n", outcome(result));
    return result;
}

static int pending_at(const char *phase)
{
    return pending_phase && strcmp(pending_phase, phase) == 0;
}

static hk_result_t send_back(uint64_t sequence)
{
    hk_input_event_t input = {
        .sequence = sequence, .timestamp_us = hk_app_runtime_host_now_us(&host),
        .state = HK_INPUT_BUTTON_BACK, .changed = HK_INPUT_BUTTON_BACK,
        .pressed = HK_INPUT_BUTTON_BACK,
    };
    uint8_t consumed;
    hk_result_t result = hk_app_switch_input(switcher, &input, &consumed);
    printf("{\"event\":\"input_result\",\"consumed\":%u}\n", (unsigned)consumed);
    return result;
}

static void request_app_close(const hk_app_context_t *context, const char *phase)
{
    printf("{\"event\":\"app_close_request\",\"phase\":\"%s\",\"outcome\":\"%s\"}\n",
           phase, outcome(hk_app_context_request_close(context)));
}

static hk_result_t start(const hk_app_context_t *context)
{
    const char *app;
    uint32_t identity;
    void *storage;
    uint32_t size;
    if(hk_app_context_identity(context, &app, &identity) != HK_OK ||
       hk_app_context_state(context, &storage, &size) != HK_OK)
        return HK_ERR_INTERNAL;
    unsigned int nonzero_bytes = 0;
    for(uint32_t i = 0; i < size; ++i)
        nonzero_bytes += ((uint8_t *)storage)[i] != 0;
    memset(storage, 0xa5, size);
    printf("{\"event\":\"start\",\"app\":\"%s\",\"instance\":%" PRIu32
           ",\"state_nonzero_bytes\":%u}\n", app, identity, nonzero_bytes);
    active_context = context;
    scope_trace_claim(context);
    if(probe_close_phases)
        request_app_close(context, "start");
    if(back_during_start)
    {
        for(uint64_t sequence = 11; sequence <= 13; ++sequence)
            if(send_back(sequence) != HK_OK)
                return HK_ERR_INTERNAL;
    }
    if(close_during_start)
    {
        hk_result_t result = hk_app_switch_close(switcher, HK_APP_STOP_FORCED);
        printf("{\"event\":\"request_close\",\"outcome\":\"%s\"}\n", outcome(result));
    }
    if(media_during_start)
    {
        hk_result_t result = hk_app_switch_media(switcher, HK_APP_MEDIA_INSERTED, 1,
                                                hk_app_runtime_host_now_us(&host));
        printf("{\"event\":\"nested_dispatch\",\"action\":\"media\",\"outcome\":\"%s\"}\n", outcome(result));
    }
    if(pending_at("start"))
        return HK_PENDING;
    return fail_start ? HK_ERR_IO : HK_OK;
}

static hk_result_t event(const hk_app_context_t *context, const hk_app_event_t *input)
{
    const char *app;
    uint32_t identity;
    if(hk_app_context_identity(context, &app, &identity) != HK_OK)
        return HK_ERR_INTERNAL;
    const char *kind = "unexpected_event";
    if(input->kind == HK_APP_EVENT_MEDIA)
        kind = "media";
    else if(input->kind == HK_APP_EVENT_RUNTIME_CLOSE)
        kind = "runtime_close";
    else if(input->kind == HK_APP_EVENT_WAKEUP)
        kind = "wakeup";
    else if(input->kind == HK_APP_EVENT_TIMER)
        kind = "timer";
    else if(input->kind == HK_APP_EVENT_INPUT && input->data.input.pressed == HK_INPUT_BUTTON_BACK)
        kind = "back";
    printf("{\"event\":\"%s\",\"app\":\"%s\",\"instance\":%" PRIu32
           ",\"sequence\":%" PRIu64 ",\"timestamp_us\":%" PRIu64,
           kind, app, identity, input->sequence, input->timestamp_us);
    if(input->kind == HK_APP_EVENT_TIMER)
        printf(",\"scheduled_us\":%" PRIu64 ",\"observed_us\":%" PRIu64,
               input->data.timer.scheduled_us, input->data.timer.now_us);
    if(input->kind == HK_APP_EVENT_WAKEUP)
        printf(",\"value\":%" PRIu32, input->data.wakeup.token.value);
    if(input->kind == HK_APP_EVENT_INPUT)
        printf(",\"input_sequence\":%" PRIu64, input->data.input.sequence);
    if(input->kind == HK_APP_EVENT_RUNTIME_CLOSE)
        printf(",\"reason\":%u", (unsigned)input->data.close.reason);
    puts("}");
    if(input->kind == HK_APP_EVENT_TIMER)
    {
        if(close_on_timer)
            request_app_close(context, "timer");
        if(fail_clock_after_timer)
            fail_next_clock = 1;
        if(fail_timer_callback)
            return HK_ERR_LIMIT;
        if(regress_clock_after_timer)
            return hk_app_runtime_host_set_now_us(&host, input->data.timer.now_us - 1U);
        return timer_work_us ? hk_app_runtime_host_advance_us(&host, timer_work_us) : HK_OK;
    }
    if(input->kind == HK_APP_EVENT_RUNTIME_CLOSE)
    {
        scope_trace_probe(context, "notification");
        if(probe_close_phases)
            request_app_close(context, "notification");
        if(returned_surface)
        {
            hk_display_info_t info;
            hk_result_t result = hk_app_surface_get_info(returned_surface, &info);
            printf("{\"event\":\"surface_after_render\",\"outcome\":\"%s\"}\n", outcome(result));
        }
        if(pending_at("notification"))
            return HK_PENDING;
    }
    if(fail_close_event && input->kind == HK_APP_EVENT_RUNTIME_CLOSE)
        return HK_ERR_INTERNAL;
    if(close_on_back && input->kind == HK_APP_EVENT_INPUT)
    {
        close_on_back = 0;
        request_app_close(context, "event");
        hk_result_t result = fail_after_close_request ? HK_ERR_IO : HK_OK;
        printf("{\"event\":\"callback_exit\",\"outcome\":\"%s\"}\n", outcome(result));
        return result;
    }
    if(input->kind == HK_APP_EVENT_MEDIA)
    {
        if(pending_at("event"))
            return HK_PENDING;
        if(close_during_media)
        {
            hk_result_t result = hk_app_switch_close(switcher, HK_APP_STOP_FORCED);
            printf("{\"event\":\"nested_dispatch\",\"action\":\"close\",\"outcome\":\"%s\"}\n", outcome(result));
        }
        if(probe_saved_context)
        {
            void *borrow = NULL;
            uint32_t size = 0;
            hk_result_t result = hk_app_context_state(&saved_context, &borrow, &size);
            printf("{\"event\":\"saved_context\",\"outcome\":\"%s\",\"borrowed\":%s}\n",
                   outcome(result), borrow ? "true" : "false");
        }
        else
        {
            saved_context = *context;
            if(hk_app_context_wakeup_token(context, 7, &saved_wakeup) != HK_OK)
                return HK_ERR_INTERNAL;
        }
    }
    return fail_event && input->kind == HK_APP_EVENT_MEDIA ? HK_ERR_IO : HK_OK;
}

static hk_result_t render(const hk_app_context_t *context, hk_app_surface_t *surface)
{
    const char *app;
    uint32_t identity;
    if(hk_app_context_identity(context, &app, &identity) != HK_OK)
        return HK_ERR_INTERNAL;
    printf("{\"event\":\"render\",\"app\":\"%s\",\"instance\":%" PRIu32 "}\n", app, identity);
    if(trace_render_boundary)
        returned_surface = surface;
    if(close_on_render)
        request_app_close(context, "render");
    if(fail_clock_after_render)
        fail_next_clock = 1;
    if(pending_at("render"))
        return HK_PENDING;
    if(render_work_us && hk_app_runtime_host_advance_us(&host, render_work_us) != HK_OK)
        return HK_ERR_INTERNAL;
    return fail_render ? HK_ERR_IO : hk_app_surface_invalidate(surface, NULL);
}

static hk_result_t stop(const hk_app_context_t *context)
{
    const char *app;
    uint32_t identity;
    hk_deadline_t deadline;
    if(hk_app_context_identity(context, &app, &identity) != HK_OK ||
       hk_app_context_teardown_deadline(context, &deadline) != HK_OK)
        return HK_ERR_INTERNAL;
    printf("{\"event\":\"stop\",\"app\":\"%s\",\"instance\":%" PRIu32
           ",\"deadline_us\":%" PRIu64 ",\"now_us\":%" PRIu64 "}\n",
           app, identity, deadline.at_us, hk_app_runtime_host_now_us(&host));
    scope_trace_probe(context, "stop");
    if(probe_close_phases)
        request_app_close(context, "stop");
    if(stop_overrun)
    {
        if(hk_app_runtime_host_advance_us(&host, HK_APP_RUNTIME_HOST_TEARDOWN_BUDGET_US + 1) != HK_OK)
            return HK_ERR_INTERNAL;
        return HK_ERR_IO;
    }
    if(pending_at("stop"))
        return HK_PENDING;
    return fail_stop ? HK_ERR_LIMIT : HK_OK;
}

static const hk_app_v2_entry_t entry = {
    .state_storage = state, .state_capacity_bytes = sizeof(state),
    .start = start, .event = event, .stop = stop,
};

int main(int argc, char **argv)
{
    hk_app_t app_a;
    hk_app_t app_b;
    hk_app_runtime_t competing_runtime;
    hk_app_v2_entry_t running_entry = entry;
    if(hk_app_runtime_host_init(&host) != HK_OK)
        return 2;
    switcher = hk_app_runtime_host_switch(&host);
    hk_app_runtime_t *runtime = hk_app_runtime_host_runtime(&host);
    prepare_next = runtime->ops.prepare;
    cleanup_next = runtime->ops.cleanup;
    deadline_next = runtime->ops.deadline_after_us;
    runtime_clock_next = runtime->ops.now_us;
    runtime->ops.prepare = prepare;
    runtime->ops.cleanup = cleanup;
    runtime->ops.deadline_after_us = create_deadline;
    runtime->ops.now_us = read_runtime_clock;
    if(hk_app_runtime_init(&competing_runtime, &runtime->ops, runtime->teardown_budget_us) != HK_OK)
        return 2;
    switch_clock_next = switcher->ops.now_us;
    switcher->ops.now_us = read_switch_clock;
    present_next = switcher->ops.render_present;
    switcher->ops.render_present = present;
    abort_next = switcher->ops.render_abort;
    switcher->ops.render_abort = abort_render;
    hk_app_runtime_host_fill_app(&app_a, "A", &running_entry, sizeof(state));
    hk_app_runtime_host_fill_app(&app_b, "B", &entry, sizeof(state));
    memset(state, 0xa5, sizeof(state));

    for(int i = 1; i < argc; ++i)
    {
        const char *action = argv[i];
        hk_result_t result;
        if(strcmp(action, "hold-scope") == 0 || strcmp(action, "hold-scope-without-link") == 0)
        {
            scope_trace_arm(strcmp(action, "hold-scope") == 0);
            continue;
        }
        if(strcmp(action, "fail-light-retire") == 0)
        {
            scope_trace_fail_light();
            continue;
        }
        if(strcmp(action, "fail-after-prepare-display") == 0)
        {
            scope_trace_arm_partial_prepare();
            continue;
        }
        if(strcmp(action, "probe-scope-reuse") == 0)
        {
            scope_trace_reuse(runtime, state, sizeof(state));
            continue;
        }
        if(strcmp(action, "prepare-fails") == 0)
        {
            hk_app_runtime_host_fail_prepare(&host, HK_ERR_IO);
            continue;
        }
        if(strcmp(action, "retire-fails") == 0)
        {
            hk_app_runtime_host_fail_cleanup(&host, HK_ERR_INTERNAL);
            continue;
        }
        if(strcmp(action, "retire-deadline") == 0)
        {
            hk_app_runtime_host_fail_cleanup(&host, HK_ERR_DEADLINE_EXCEEDED);
            continue;
        }
        if(strcmp(action, "start-fails") == 0)
        {
            fail_start = 1;
            continue;
        }
        if(strcmp(action, "event-fails") == 0)
        {
            fail_event = 1;
            continue;
        }
        if(strcmp(action, "close-event-fails") == 0)
        {
            fail_close_event = 1;
            continue;
        }
        if(strcmp(action, "stop-fails") == 0)
        {
            fail_stop = 1;
            continue;
        }
        if(strcmp(action, "render-fails") == 0 || strcmp(action, "present-fails") == 0)
        {
            running_entry.render = render;
            fail_render = strcmp(action, "render-fails") == 0;
            fail_present = !fail_render;
            continue;
        }
        if(strncmp(action, "pending-", 8) == 0)
        {
            pending_phase = action + 8;
            continue;
        }
        if(strcmp(action, "trace-render-boundary") == 0)
        {
            running_entry.render = render;
            trace_render_boundary = 1;
            continue;
        }
        if(strcmp(action, "close-on-render") == 0)
        {
            close_on_render = 1;
            continue;
        }
        if(strncmp(action, "render-work-", 12) == 0)
        {
            render_work_us = strtoumax(action + 12, NULL, 10);
            continue;
        }
        if(strcmp(action, "fail-clock-after-render") == 0)
        {
            fail_clock_after_render = 1;
            continue;
        }
        if(strcmp(action, "fail-switch-clock") == 0)
        {
            fail_switch_clock = 1;
            continue;
        }
        if(strcmp(action, "fail-clock-after-timer") == 0)
        {
            fail_clock_after_timer = 1;
            continue;
        }
        if(strcmp(action, "regress-clock-at-timer-start") == 0)
        {
            regress_clock_at_timer_start = 1;
            continue;
        }
        if(strcmp(action, "regress-clock-after-timer") == 0)
        {
            regress_clock_after_timer = 1;
            continue;
        }
        if(strcmp(action, "close-on-timer") == 0)
        {
            close_on_timer = 1;
            continue;
        }
        if(strcmp(action, "fail-timer-callback") == 0)
        {
            fail_timer_callback = 1;
            continue;
        }
        if(strncmp(action, "timer-period-", 13) == 0)
        {
            app_a.limits.tick_interval_us = (uint32_t)strtoul(action + 13, NULL, 10);
            continue;
        }
        if(strncmp(action, "timer-budget-", 13) == 0)
        {
            app_a.limits.tick_budget_us = (uint32_t)strtoul(action + 13, NULL, 10);
            continue;
        }
        if(strncmp(action, "timer-work-", 11) == 0)
        {
            timer_work_us = strtoumax(action + 11, NULL, 10);
            continue;
        }
        if(strcmp(action, "close-during-start") == 0)
        {
            close_during_start = 1;
            continue;
        }
        if(strcmp(action, "back-during-start") == 0)
        {
            back_during_start = 1;
            continue;
        }
        if(strcmp(action, "probe-close-phases") == 0)
        {
            probe_close_phases = 1;
            continue;
        }
        if(strcmp(action, "close-on-back") == 0 || strcmp(action, "fail-after-close-on-back") == 0)
        {
            close_on_back = 1;
            fail_after_close_request = strcmp(action, "fail-after-close-on-back") == 0;
            continue;
        }
        if(strcmp(action, "probe-close-outside-callback") == 0)
        {
            request_app_close(active_context, "outside");
            continue;
        }
        if(strcmp(action, "near-event-sequence-limit") == 0)
        {
            runtime->event_sequence = UINT64_MAX - 2U;
            continue;
        }
        if(strcmp(action, "media-during-start") == 0)
        {
            media_during_start = 1;
            continue;
        }
        if(strcmp(action, "close-during-media") == 0)
        {
            close_during_media = 1;
            continue;
        }
        if(strcmp(action, "overrun-timer") == 0)
        {
            timer_work_us = 101U;
            continue;
        }
        if(strcmp(action, "fail-deadline-clock") == 0)
        {
            fail_deadline = 1;
            continue;
        }
        if(strcmp(action, "overrun-stop") == 0)
        {
            stop_overrun = 1;
            continue;
        }
        if(strcmp(action, "exhaust-instance-identity") == 0)
        {
            /* Scale the counter to its boundary without billions of fixture launches. */
            runtime->context_generation = UINT32_MAX;
            continue;
        }
        if(strcmp(action, "probe-saved-context") == 0)
        {
            probe_saved_context = 1;
            continue;
        }
        if(strcmp(action, "save-wakeup") == 0)
        {
            prior_wakeup = saved_wakeup;
            continue;
        }
        if(strncmp(action, "advance-", 8) == 0)
        {
            if(hk_app_runtime_host_advance_us(&host, strtoumax(action + 8, NULL, 10)) != HK_OK)
                return 2;
            continue;
        }
        if(strncmp(action, "set-clock-", 10) == 0)
        {
            if(hk_app_runtime_host_set_now_us(&host, strtoumax(action + 10, NULL, 10)) != HK_OK)
                return 2;
            continue;
        }
        if(strcmp(action, "open-a") == 0)
            result = hk_app_switch_open(switcher, &app_a, NULL);
        else if(strcmp(action, "open-b") == 0)
            result = hk_app_switch_open(switcher, &app_b, NULL);
        else if(strcmp(action, "open-competing-runtime") == 0)
            result = hk_app_runtime_launch(&competing_runtime, &app_b);
        else if(strcmp(action, "open-invalid") == 0)
        {
            hk_app_t invalid = app_a;
            invalid.struct_version = 0;
            result = hk_app_switch_open(switcher, &invalid, NULL);
        }
        else if(strcmp(action, "send-media") == 0)
        {
            if(hk_app_runtime_host_advance_us(&host, 11) != HK_OK)
                return 2;
            result = hk_app_switch_media(switcher, HK_APP_MEDIA_INSERTED, 1,
                                         hk_app_runtime_host_now_us(&host));
        }
        else if(strncmp(action, "send-back-", 10) == 0)
            result = send_back(strtoumax(action + 10, NULL, 10));
        else if(strcmp(action, "send-wakeup") == 0)
            result = hk_app_switch_wakeup(switcher, saved_wakeup,
                                          hk_app_runtime_host_now_us(&host));
        else if(strcmp(action, "send-prior-wakeup") == 0)
            result = hk_app_switch_wakeup(switcher, prior_wakeup,
                                          hk_app_runtime_host_now_us(&host));
        else if(strcmp(action, "send-wakeup-other-value") == 0 ||
                strcmp(action, "send-wakeup-other-instance") == 0)
        {
            hk_app_wakeup_token_t changed = saved_wakeup;
            if(strcmp(action, "send-wakeup-other-value") == 0)
                changed.value ^= 1U;
            else
            {
                changed.context_generation ^= 1U;
                changed.epoch ^= 1U;
            }
            result = hk_app_switch_wakeup(switcher, changed, hk_app_runtime_host_now_us(&host));
        }
        else if(strcmp(action, "send-direct-wakeup-other-value") == 0)
        {
            hk_app_event_t input = {
                .struct_size = sizeof(input), .struct_version = HK_APP_EVENT_VERSION,
                .kind = HK_APP_EVENT_WAKEUP, .sequence = runtime->event_sequence + 1U,
                .timestamp_us = hk_app_runtime_host_now_us(&host),
            };
            input.data.wakeup.token = saved_wakeup;
            input.data.wakeup.token.value ^= 1U;
            result = hk_app_runtime_event(runtime, &input);
        }
        else if(strcmp(action, "close") == 0)
            result = hk_app_switch_close(switcher, HK_APP_STOP_FORCED);
        else if(strcmp(action, "poll") == 0)
            result = hk_app_switch_poll(switcher, hk_app_runtime_host_now_us(&host));
        else
            return 2;
        const hk_app_t *active = hk_app_switch_active(switcher);
        printf("{\"event\":\"return\",\"action\":\"%s\",\"outcome\":\"%s\","
               "\"active_app\":\"%s\",\"first_error\":\"%s\",\"dispatch_sequence\":%" PRIu64 "}\n",
               action, outcome(result), active ? active->id : "none",
               outcome(hk_app_runtime_first_error(runtime)), runtime->event_sequence);
    }
    return 0;
}
