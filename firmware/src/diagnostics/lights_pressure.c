#include "hk_config.h"

#if HK_LIGHTS_ABLATION
#include "lights_pressure.h"

#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#include "../adapters/micropython/micropython_capability_pressure.h"
#include "../services/micropython_runtime.h"

uint8_t hk_lights_pressure_command(const char *command)
{
    if(strcmp(command, "HKLP ARM CONTROL") == 0 || strcmp(command, "HKLP ARM FULL") == 0)
    {
        micropython_runtime_status_t status;
        micropython_runtime_get_status(&status);
        if(status.state == MICROPYTHON_RUNTIME_STARTING ||
           status.state == MICROPYTHON_RUNTIME_RUNNING ||
           status.state == MICROPYTHON_RUNTIME_STOPPING)
        {
            puts("HKLP ERROR script-active");
            return 1U;
        }
        unsigned probes = strcmp(command, "HKLP ARM FULL") == 0 ? HK_LIGHTS_PRESSURE_PROBES : 0U;
        micropython_lights_pressure_arm(probes);
        printf("HKLP ARMED %u %u\n", HK_LIGHTS_PRESSURE_ROWS, probes);
        return 1U;
    }
    if(strcmp(command, "HKLP READ") != 0)
        return 0U;

    const hk_lights_pressure_row_t *rows;
    unsigned dropped;
    unsigned used = micropython_lights_pressure_read(&rows, &dropped);
    printf("HKLP TRACE %u %u\n", used, dropped);
    for(unsigned index = 0; index < used; ++index)
    {
        const hk_lights_pressure_row_t *row = &rows[index];
        printf("HKLP R %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32
               " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32
               " %" PRIu64 " %" PRIu64 "\n",
               row->run_id, row->ticket, row->complete_before, row->level,
               row->competing_level, row->busy, row->unchanged, row->completed_result,
               row->rejection_us, row->dispatch_us);
    }
    puts("HKLP END");
    return 1U;
}
#endif
