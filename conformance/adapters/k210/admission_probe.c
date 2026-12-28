/* Inserted into the diagnostic debug controller only. No file uploads. */
#include "../runtime/app_runtime_integration.h"
#include "../services/micropython_runtime.h"
#include "../services/core1_executor.h"
#include <stdio.h>

extern void q03_dispatch_arm(unsigned mode);
extern void q03_dispatch_observe(void);
extern void q13_vm_report(void);
extern void q13_bridge_report(void);
extern void q13_hold(unsigned value);
extern unsigned q13_submit_failure;

unsigned q13_n_start, q13_n_stop, q13_n_prepare, q13_n_cleanup, q13_wakes;
unsigned q13_n_fail, q13_n_generation;
int q13_open_result, q13_close_result;
int q13_n_prepare_result, q13_n_cleanup_result, q13_n_render, q13_n_token, q13_n_nested;
uint64_t q13_n_limit;
hk_app_wakeup_token_t q13_saved;
static const char q13_led[] = Q13_TEST_SCRIPT;
static const char q13_peer[] = "print('Q13live')\nwhile True:\n    pass\n";
static const char q13_exception[] = "raise ValueError('q13-worker')\n";
static const char q13_rival[] = "print('Q13rival')\n";

static int q13_native(const char *verb)
{
    if(!strcmp(verb, "INVALID"))
        return app_runtime_integration_open(NULL, NULL);
    if(!strcmp(verb, "OCCUPIED"))
        return app_runtime_integration_open(hk_app_for_id("buttons"), NULL);
    if(!strcmp(verb, "PARTIAL") || !strcmp(verb, "OPEN"))
    {
        q13_n_fail = !strcmp(verb, "PARTIAL");
        q13_open_result = -999;
        uint8_t opened = shell_open_app_id("buttons", NULL);
        return opened == (q13_open_result == HK_OK) ? q13_open_result : -998;
    }
    if(!strcmp(verb, "TOKEN") || !strcmp(verb, "EVENT"))
    {
        q13_n_fail = !strcmp(verb, "EVENT") ? 2U : 0U;
        return app_runtime_integration_media(HK_APP_MEDIA_ERROR, 1U);
    }
    if(!strcmp(verb, "WAKE"))
        return app_runtime_integration_wakeup(q13_saved);
    if(!strcmp(verb, "CLOSE"))
    {
        q13_close_result = -999;
        shell_show_menu_reason(HK_APP_STOP_BACK);
        return q13_close_result;
    }
    return -999;
}

static uint8_t q13_command(const char *cmd)
{
    if(strncmp(cmd, "Q13 ", 4U))
        return 0U;
    const char *verb = cmd + 4;
    int result = -999, rival = -1;
    if(!strcmp(verb, "STATE"))
        result = 0;
    else if(!strcmp(verb, "EMPTY"))
        result = micropython_runtime_start("", 0U, 1000U);
    else if(!strcmp(verb, "DROP"))
    {
        q13_submit_failure = 1U;
        result = micropython_runtime_start(q13_rival, sizeof(q13_rival)-1U, 1000U);
        q13_submit_failure = 0U;
    }
    else if(!strcmp(verb, "LOOP"))
        result = micropython_runtime_start(q13_peer, sizeof(q13_peer)-1U, 15000U);
    else if(!strcmp(verb, "HALT") || !strcmp(verb, "RIVAL"))
    {
        result = !strcmp(verb, "HALT") ? micropython_runtime_request_stop() : 0;
        rival = micropython_runtime_start(q13_rival, sizeof(q13_rival)-1U, 1000U);
    }
    else if(!strcmp(verb, "QUEUE") || !strcmp(verb, "DEADLINE") ||
            !strcmp(verb, "REQUEST") || !strcmp(verb, "RETRY"))
    {
        unsigned mode = !strcmp(verb, "QUEUE") ? 1U : !strcmp(verb, "DEADLINE") ? 2U :
                        !strcmp(verb, "REQUEST") ? 3U : 0U;
        q03_dispatch_arm(mode);
        result = micropython_runtime_start(q13_led, sizeof(q13_led)-1U, mode == 2U ? 350U : 7000U);
    }
    else if(!strcmp(verb, "FAULT"))
    {
        q03_dispatch_arm(0U);
        q13_hold(1U);
        result = micropython_runtime_start(q13_exception, sizeof(q13_exception)-1U, 7000U);
    }
    else if(!strcmp(verb, "RELEASE"))
    {
        q13_hold(0U);
        result = 0;
    }
    else
        result = q13_native(verb);

    micropython_runtime_status_t s;
    micropython_runtime_get_status(&s);
    printf("Q13 S %d %d %u %u %u %u %u %llu %llu %llu %u %u\r\n",
           result, rival, (unsigned)s.state, (unsigned)s.exit_reason, s.run_id,
           s.source_bytes, s.output_dropped, (unsigned long long)s.started_us,
           (unsigned long long)s.heartbeat_us, (unsigned long long)s.deadline_us,
           (unsigned)micropython_runtime_run_cancelled(s.run_id), (unsigned)core1_executor_idle());
    printf("Q13 N %u %u %u %u %u %u %d %d %d %d %d %llu %u %u %u %u\r\n",
           app_runtime_integration_active()!=NULL, q13_n_prepare, q13_n_start, q13_n_stop,
           q13_n_cleanup, q13_n_generation, q13_n_prepare_result, q13_n_cleanup_result,
           q13_n_render, q13_n_token, q13_n_nested, (unsigned long long)q13_n_limit,
           (unsigned)q13_saved.context_generation, (unsigned)q13_saved.epoch,
           (unsigned)q13_saved.operation, q13_wakes);
    q13_vm_report();
    q13_bridge_report();
    q03_dispatch_observe();
    uint32_t cursor = 0, lost = 0;
    char output[256];
    size_t count = micropython_runtime_read_output_since(&cursor, output, sizeof(output), &lost);
    printf("Q13 OUT %u ", lost);
    for(size_t i=0; i<count; ++i)
        printf("%02x", (unsigned)(uint8_t)output[i]);
    printf(".\r\nQ13 END %s\r\n", verb);
    return 1U;
}
