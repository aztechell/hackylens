/* Staged into the Buttons app to drive the public wakeup-token API. */
#include <string.h>

#include "../../runtime/app_runtime_integration.h"

enum
{
    Q03_WAKE_IDLE,
    Q03_WAKE_FILL,
    Q03_WAKE_REFILL,
    Q03_WAKE_CANCEL,
};

static unsigned s_wake_action;
static unsigned s_wake_ready;
static unsigned s_wake_delivered;
static hk_result_t s_wake_results[HK_APP_MAX_PENDING_WAKEUPS];
static hk_app_wakeup_token_t s_wake_tokens[HK_APP_MAX_PENDING_WAKEUPS];
static hk_app_wakeup_token_t s_wake_replacement;
static hk_app_wakeup_token_t s_wake_previous;
static hk_app_wakeup_token_t s_wake_last_event;
static hk_result_t s_wake_overflow_result;
static hk_app_wakeup_token_t s_wake_refused;

static void q03_wake_token(const char *label, unsigned index, hk_result_t result, hk_app_wakeup_token_t token)
{
    printf("Q03WAKE %s %u %d %u %u %u %u\r\n", label, index, (int)result, (unsigned)token.value,
           (unsigned)token.operation, (unsigned)token.context_generation, (unsigned)token.epoch);
}

static void q03_wake_overflow(const hk_app_context_t *ctx)
{
    s_wake_refused = (hk_app_wakeup_token_t){.value = 123456789U};
    s_wake_overflow_result = hk_app_context_wakeup_token(ctx, 199U, &s_wake_refused);
}

static void q03_wake_event(const hk_app_context_t *ctx, const hk_app_event_t *event)
{
    if(event->kind == HK_APP_EVENT_WAKEUP)
    {
        s_wake_delivered++;
        s_wake_last_event = event->data.wakeup.token;
    }
    if(event->kind != HK_APP_EVENT_TIMER || s_wake_action == Q03_WAKE_IDLE)
        return;

    if(s_wake_action == Q03_WAKE_FILL)
    {
        for(unsigned i = 0U; i < HK_APP_MAX_PENDING_WAKEUPS; ++i)
            s_wake_results[i] = hk_app_context_wakeup_token(ctx, 100U + i, &s_wake_tokens[i]);
        q03_wake_overflow(ctx);
    }
    else if(s_wake_action == Q03_WAKE_REFILL)
    {
        s_wake_results[2] = hk_app_context_wakeup_token(ctx, s_wake_tokens[2].value, &s_wake_replacement);
        q03_wake_overflow(ctx);
    }
    else if(s_wake_action == Q03_WAKE_CANCEL)
        s_wake_results[0] = hk_app_context_cancel_wakeup_token(ctx, s_wake_tokens[0]);
    s_wake_ready = s_wake_action;
    s_wake_action = Q03_WAKE_IDLE;
}

static void q03_wake_schedule(unsigned action)
{
    s_wake_ready = Q03_WAKE_IDLE;
    s_wake_action = action;
    printf("Q03WAKE QUEUED %u\r\n", action);
}

static void q03_wake_observe(void)
{
    if(s_wake_ready == Q03_WAKE_FILL)
        for(unsigned i = 0U; i < HK_APP_MAX_PENDING_WAKEUPS; ++i)
            q03_wake_token("FILL", i, s_wake_results[i], s_wake_tokens[i]);
    if(s_wake_ready == Q03_WAKE_REFILL)
        q03_wake_token("REFILL", 2U, s_wake_results[2], s_wake_replacement);
    if(s_wake_ready == Q03_WAKE_FILL || s_wake_ready == Q03_WAKE_REFILL)
        q03_wake_token("REJECT", HK_APP_MAX_PENDING_WAKEUPS, s_wake_overflow_result, s_wake_refused);
    if(s_wake_ready == Q03_WAKE_CANCEL)
        q03_wake_token("CANCEL", 0U, s_wake_results[0], s_wake_tokens[0]);
    printf("Q03WAKE READY %u\r\n", s_wake_ready);
}

static void q03_wake_complete(const char *label, hk_app_wakeup_token_t token)
{
    const unsigned before = s_wake_delivered;
    hk_result_t result = app_runtime_integration_wakeup(token);
    if(s_wake_delivered != before)
        q03_wake_token("EVENT", s_wake_delivered, HK_OK, s_wake_last_event);
    printf("Q03WAKE COMPLETE %s %d %u\r\n", label, (int)result, s_wake_delivered);
}

uint8_t q03_wake_command(const char *cmd)
{
    if(strcmp(cmd, "Q03WAKE FILL") == 0)
        q03_wake_schedule(Q03_WAKE_FILL);
    else if(strcmp(cmd, "Q03WAKE REFILL") == 0)
        q03_wake_schedule(Q03_WAKE_REFILL);
    else if(strcmp(cmd, "Q03WAKE CANCEL") == 0)
        q03_wake_schedule(Q03_WAKE_CANCEL);
    else if(strcmp(cmd, "Q03WAKE OBS") == 0)
        q03_wake_observe();
    else if(strcmp(cmd, "Q03WAKE SEND2") == 0)
        q03_wake_complete("two", s_wake_tokens[2]);
    else if(strcmp(cmd, "Q03WAKE SEND0") == 0)
        q03_wake_complete("zero", s_wake_tokens[0]);
    else if(strcmp(cmd, "Q03WAKE SENDNEW") == 0)
        q03_wake_complete("replacement", s_wake_replacement);
    else if(strcmp(cmd, "Q03WAKE SAVE3") == 0)
    {
        s_wake_previous = s_wake_tokens[3];
        q03_wake_token("OLD", 3U, HK_OK, s_wake_previous);
    }
    else if(strcmp(cmd, "Q03WAKE SENDOLD") == 0)
        q03_wake_complete("previous", s_wake_previous);
    else if(strcmp(cmd, "Q03WAKE SEND3") == 0)
        q03_wake_complete("three", s_wake_tokens[3]);
    else
        return 0U;
    return 1U;
}
