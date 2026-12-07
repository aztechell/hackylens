#include "scope_trace.h"

#include <inttypes.h>
#include <stdio.h>

#include "capability_fake_external_link.h"
#include "lights_normative_backend.h"
#include "../../../firmware/src/runtime/app_services.h"

static uint8_t armed;
static uint8_t hold_link;
static uint8_t fail_light;
static uint8_t partial_prepare;
static void (*retirement_observer)(const char *capability);

static const char *outcome(hk_result_t result)
{
    switch(result)
    {
    case HK_OK: return "success";
    case HK_ERR_DEADLINE_EXCEEDED: return "deadline";
    case HK_ERR_INTERNAL: return "internal";
    case HK_ERR_BUSY: return "busy";
    case HK_ERR_INVALID_STATE: return "invalid_state";
    case HK_ERR_STALE_HANDLE: return "stale";
    default: return "unexpected_result";
    }
}

void scope_trace_arm(uint8_t link)
{
    armed = 1U;
    hold_link = link;
}

void scope_trace_fail_light(void) { fail_light = 1U; }

void scope_trace_observe_retirement(void (*observer)(const char *capability))
{
    retirement_observer = observer;
}

void scope_trace_arm_partial_prepare(void)
{
    armed = 1U;
    partial_prepare = 1U;
}

void scope_trace_deadline(uint64_t budget, hk_deadline_t deadline, hk_result_t result)
{
    if(armed)
        printf("{\"event\":\"teardown_clock\",\"budget_us\":%" PRIu64
               ",\"now_us\":%" PRIu64 ",\"deadline_us\":%" PRIu64 ",\"outcome\":\"%s\"}\n",
               budget, hk_app_runtime_host_now_us(NULL), deadline.at_us, outcome(result));
}

static void trace_claim(const char *phase, const char *capability, hk_result_t result, uint8_t granted)
{
    printf("{\"event\":\"scope_claim\",\"phase\":\"%s\",\"capability\":\"%s\",\"outcome\":\"%s\",\"granted\":%s}\n",
           phase, capability, outcome(result), granted ? "true" : "false");
}

hk_result_t scope_trace_prepare(hk_app_runtime_t *runtime, hk_result_t result)
{
    if(!partial_prepare || result != HK_OK)
        return result;
    hk_display_t *display = &runtime->display[0];
    result = hk_display_open(runtime->ops.display, HK_DISPLAY_PLANE_BASE, display);
    trace_claim("prepare", "display-base", result, display->service != NULL);
    return result == HK_OK ? HK_ERR_IO : result;
}

void scope_trace_claim(const hk_app_context_t *ctx)
{
    if(!armed)
        return;
    hk_lights_t *lights = NULL;
    hk_display_t *display = NULL;
    hk_result_t result = hk_app_context_lights(ctx, HK_LIGHTS_CHANNEL_BACKLIGHT, &lights);
    trace_claim("start", "light-base", result, lights != NULL);
    result = hk_app_context_display(ctx, HK_DISPLAY_PLANE_BASE, &display);
    trace_claim("start", "display-base", result, display != NULL);
    if(hold_link)
    {
        hk_external_link_t *link = NULL;
        result = hk_app_context_external_link(ctx, HK_EXTERNAL_LINK_FEATURE_UART, &link);
        trace_claim("start", "link", result, link != NULL);
    }
}

void scope_trace_probe(const hk_app_context_t *ctx, const char *phase)
{
    if(!armed)
        return;
    hk_lights_t *existing = NULL;
    hk_lights_t *lights = NULL;
    hk_display_t *display = NULL;
    hk_external_link_t *link = NULL;
    hk_result_t result = hk_app_context_lights(ctx, HK_LIGHTS_CHANNEL_BACKLIGHT, &existing);
    trace_claim(phase, "light-base", result, existing != NULL);
    result = hk_app_context_lights(ctx, HK_LIGHTS_CHANNEL_RGB, &lights);
    trace_claim(phase, "light-rgb", result, lights != NULL);
    result = hk_app_context_display(ctx, HK_DISPLAY_PLANE_OVERLAY, &display);
    trace_claim(phase, "display-overlay", result, display != NULL);
    result = hk_app_context_external_link(ctx, HK_EXTERNAL_LINK_FEATURE_UART, &link);
    trace_claim(phase, "link", result, link != NULL);
    result = app_service_context(ctx, 1U);
    trace_claim(phase, "service-work", result, result == HK_OK);
}

static void trace_retire(const char *capability, hk_deadline_t deadline, hk_result_t result, uint8_t held)
{
    printf("{\"event\":\"provider_retire\",\"capability\":\"%s\",\"deadline_us\":%" PRIu64
           ",\"now_us\":%" PRIu64 ",\"outcome\":\"%s\",\"held_after\":%s}\n",
           capability, deadline.at_us, hk_app_runtime_host_now_us(NULL), outcome(result), held ? "true" : "false");
    if(retirement_observer)
        retirement_observer(capability);
}

hk_result_t __real_hk_lights_retire(hk_lights_t *, hk_deadline_t);
hk_result_t __wrap_hk_lights_retire(hk_lights_t *session, hk_deadline_t deadline)
{
    uint32_t channel = session->channels;
    if(armed && channel)
        lights_normative_backend_set_now(fail_light && channel == HK_LIGHTS_CHANNEL_BACKLIGHT
                                        ? deadline.at_us : hk_app_runtime_host_now_us(NULL));
    hk_result_t result = __real_hk_lights_retire(session, deadline);
    if(armed && channel)
        trace_retire(channel == HK_LIGHTS_CHANNEL_BACKLIGHT ? "light-base" : "light-rgb",
                     deadline, result, session->service != NULL);
    return result;
}

hk_result_t __real_hk_display_retire(hk_display_t *, hk_deadline_t);
hk_result_t __wrap_hk_display_retire(hk_display_t *session, hk_deadline_t deadline)
{
    uint32_t plane = session->plane;
    hk_result_t result = __real_hk_display_retire(session, deadline);
    if(armed && plane)
        trace_retire(plane == HK_DISPLAY_PLANE_BASE ? "display-base" : "display-overlay",
                     deadline, result, session->service != NULL);
    return result;
}

hk_result_t __real_hk_external_link_retire(hk_external_link_t *, hk_deadline_t);
hk_result_t __wrap_hk_external_link_retire(hk_external_link_t *session, hk_deadline_t deadline)
{
    uint8_t held = session->service != NULL;
    if(armed && held)
        hk_fake_external_link_set_now_us(hk_app_runtime_host_now_us(NULL));
    hk_result_t result = __real_hk_external_link_retire(session, deadline);
    if(armed && held)
        trace_retire("link", deadline, result, session->service != NULL);
    return result;
}

void scope_trace_reuse(const hk_app_runtime_t *runtime, const uint8_t *state, size_t size)
{
    unsigned nonzero = 0U;
    for(size_t i = 0U; i < size; ++i)
        nonzero += state[i] != 0U;
    const char *id;
    uint32_t generation;
    hk_result_t context = hk_app_context_identity(&runtime->context, &id, &generation);
    printf("{\"event\":\"scope_retired\",\"context\":\"%s\",\"state_nonzero_bytes\":%u}\n",
           outcome(context), nonzero);

    hk_lights_t affected = {0}, unrelated = {0};
    hk_display_t display = {0};
    hk_external_link_t link = {0};
    hk_result_t result = hk_lights_open(hk_lights_service(), HK_LIGHTS_CHANNEL_BACKLIGHT, &affected);
    trace_claim("reuse", "light-base", result, affected.service != NULL);
    result = hk_lights_open(hk_lights_service(), HK_LIGHTS_CHANNEL_RGB, &unrelated);
    trace_claim("reuse", "light-rgb", result, unrelated.service != NULL);
    result = hk_display_open(hk_display_service(), HK_DISPLAY_PLANE_BASE, &display);
    trace_claim("reuse", "display-base", result, display.service != NULL);
    result = hk_external_link_open(hk_external_link_service(), HK_EXTERNAL_LINK_FEATURE_UART, &link);
    trace_claim("reuse", "link", result, link.service != NULL);
    (void)__real_hk_lights_retire(&affected, HK_DEADLINE_IMMEDIATE);
    (void)__real_hk_lights_retire(&unrelated, HK_DEADLINE_IMMEDIATE);
    (void)__real_hk_display_retire(&display, HK_DEADLINE_IMMEDIATE);
    (void)__real_hk_external_link_retire(&link, HK_DEADLINE_IMMEDIATE);
}
