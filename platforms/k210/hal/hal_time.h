#ifndef HAL_TIME_H
#define HAL_TIME_H

#include <stdint.h>

/* UINT64_MAX indicates that the clock could not be converted. */
uint64_t hal_time_us(void);
/* Returns zero if the clock stalls, regresses or cannot be read. */
uint8_t hal_time_wait_us(uint64_t duration_us);
void hal_sleep_ms(uint32_t ms);

#endif
