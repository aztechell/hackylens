#ifndef HK_MICROPYTHON_CAPABILITY_PRESSURE_H
#define HK_MICROPYTHON_CAPABILITY_PRESSURE_H

#include <stdint.h>

#define HK_LIGHTS_PRESSURE_ROWS 32U
#define HK_LIGHTS_PRESSURE_PROBES 8U

typedef struct
{
    uint32_t run_id;
    uint32_t ticket;
    uint32_t complete_before;
    uint32_t level;
    uint32_t competing_level;
    uint32_t busy;
    uint32_t unchanged;
    uint32_t completed_result;
    uint64_t rejection_us;
    uint64_t dispatch_us;
} hk_lights_pressure_row_t;

void micropython_lights_pressure_arm(unsigned probes);
unsigned micropython_lights_pressure_read(const hk_lights_pressure_row_t **rows,
                                          unsigned *dropped);

#endif
