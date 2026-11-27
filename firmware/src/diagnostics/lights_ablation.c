#include "hk_config.h"

#if HK_LIGHTS_ABLATION
#include "lights_ablation.h"

#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#include <hackylens/capability/time.h>

#include "../capabilities/lights_provider.h"
#include "../drivers/hk_lights.h"
#include "../services/micropython_runtime.h"
#include "../services/settings_lights.h"
#include "hal_time.h"

#define OPS 128U
#define WARMUP 32U
#define OPERATION_BUDGET_US UINT64_C(200000)
#define CHANNEL HK_LIGHTS_CHANNEL_ILLUMINATION

typedef hk_result_t (*write_level_fn)(const hk_lights_t *, uint16_t, hk_deadline_t);

static struct
{
    uint32_t run_id;
    uint64_t elapsed_us;
    hk_result_t result;
} s_cleanup;

void hk_lights_ablation_cleanup(uint32_t run_id, uint64_t elapsed_us, hk_result_t result)
{
    s_cleanup.run_id = run_id;
    s_cleanup.elapsed_us = elapsed_us;
    s_cleanup.result = result;
}

static hk_result_t write_raw(const hk_lights_t *scope, uint16_t level, hk_deadline_t deadline)
{
    (void)scope;
    (void)deadline;
    lights_illum_set(level != 0U, (uint8_t)(level / 10U));
    return HK_OK;
}

static hk_result_t write_provider(const hk_lights_t *scope, uint16_t level, hk_deadline_t deadline)
{
    return scope->service->set_level(scope->service->context, CHANNEL, level, deadline, NULL);
}

static hk_result_t write_owned(const hk_lights_t *scope, uint16_t level, hk_deadline_t deadline)
{
    return hk_lights_set_level(scope, CHANNEL, level, deadline, NULL);
}

static hk_result_t write_batch(write_level_fn write_level, const hk_lights_t *scope,
    unsigned count, hk_deadline_t deadline, unsigned *completed)
{
    for(*completed = 0U; *completed < count; ++*completed)
    {
        uint16_t level = (*completed & 1U) == 0U ? 100U : 0U;
        hk_result_t result = write_level(scope, level, deadline);
        if(result != HK_OK)
            return result;
    }
    return HK_OK;
}

static void measure(const char *path, write_level_fn write_level)
{
    micropython_runtime_status_t status;
    micropython_runtime_get_status(&status);
    if(status.state == MICROPYTHON_RUNTIME_STARTING ||
       status.state == MICROPYTHON_RUNTIME_RUNNING ||
       status.state == MICROPYTHON_RUNTIME_STOPPING)
    {
        puts("HKLB ERROR script-active");
        return;
    }

    hk_lights_t scope = {0};
    uint64_t start = hal_time_us();
    settings_lights_suspend(CHANNEL);
    hk_result_t result = hk_lights_open(hk_lights_service(), CHANNEL, &scope);
    uint64_t acquire_us = hal_time_us() - start;
    hk_deadline_t deadline;
    unsigned completed = 0U;
    if(result == HK_OK)
        result = hk_time_deadline_after_us(hk_time_service(), OPERATION_BUDGET_US, &deadline);
    if(result == HK_OK)
        result = write_batch(write_level, &scope, WARMUP, deadline, &completed);
    if(result == HK_OK)
        result = hk_time_deadline_after_us(hk_time_service(), OPERATION_BUDGET_US, &deadline);
    completed = 0U;
    start = hal_time_us();
    if(result == HK_OK)
        result = write_batch(write_level, &scope, OPS, deadline, &completed);
    uint64_t elapsed_us = hal_time_us() - start;
    hk_deadline_t cleanup_deadline = HK_DEADLINE_IMMEDIATE;
    hk_result_t cleanup_clock = hk_time_deadline_after_us(
        hk_time_service(), OPERATION_BUDGET_US, &cleanup_deadline);
    start = hal_time_us();
    hk_result_t cleanup = hk_lights_retire(&scope, cleanup_deadline);
    settings_lights_restore(CHANNEL);
    uint64_t cleanup_us = hal_time_us() - start;
    if(cleanup == HK_OK)
        cleanup = cleanup_clock;
    printf("HKLB N %s %u %" PRIu64 " %" PRIu64 " %" PRIu64 " %d %d\n",
           path, completed, elapsed_us, acquire_us, cleanup_us, result, cleanup);
}

uint8_t hk_lights_ablation_command(const char *command)
{
    if(strcmp(command, "HKLB RAW") == 0)
        measure("raw", write_raw);
    else if(strcmp(command, "HKLB PROVIDER") == 0)
        measure("provider", write_provider);
    else if(strcmp(command, "HKLB OWNED") == 0)
        measure("owned", write_owned);
    else if(strcmp(command, "HKLB CLEANUP") == 0)
        printf("HKLB C %" PRIu32 " %" PRIu64 " %d\n",
               s_cleanup.run_id, s_cleanup.elapsed_us, s_cleanup.result);
    else
        return 0U;
    return 1U;
}
#endif
