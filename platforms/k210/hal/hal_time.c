#include "hal_time.h"

#include <encoding.h>
#include <sleep.h>
#include <sysctl.h>

#define US_PER_SECOND UINT64_C(1000000)
#define CLOCK_STALL_POLL_LIMIT 4096U

uint64_t hal_time_us(void)
{
    uint64_t cycles = read_cycle();
    uint32_t hz = sysctl_clock_get_freq(SYSCTL_CLOCK_CPU);
    if(hz == 0U)
        return UINT64_MAX;

    uint64_t seconds = cycles / hz;
    uint64_t fraction_us = (cycles % hz) * US_PER_SECOND / hz;
    if(seconds > (UINT64_MAX - 1U - fraction_us) / US_PER_SECOND)
        return UINT64_MAX;
    return seconds * US_PER_SECOND + fraction_us;
}

uint8_t hal_time_wait_us(uint64_t duration_us)
{
    uint64_t start = hal_time_us();
    if(start == UINT64_MAX)
        return 0U;
    uint64_t previous = start;
    uint32_t stagnant = 0U;

    for(;;)
    {
        uint64_t now = hal_time_us();
        if(now == UINT64_MAX || now < previous)
            return 0U;
        if(now - start >= duration_us)
            return 1U;
        if(now != previous)
        {
            previous = now;
            stagnant = 0U;
        }
        else if(++stagnant == CLOCK_STALL_POLL_LIMIT)
            return 0U;
    }
}

void hal_sleep_ms(uint32_t ms)
{
    msleep(ms);
}
