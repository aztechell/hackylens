#include "../platforms/k210/hal/hal_time.h"
#include <encoding.h>
#include <sleep.h>
#include <sysctl.h>

#include <assert.h>

static uint64_t cycles;
static uint64_t step;
static uint32_t reads;
static uint32_t cpu_hz = 400000000U;

uint64_t read_cycle(void)
{
    uint64_t value = cycles;
    cycles += step;
    reads++;
    return value;
}

uint32_t sysctl_clock_get_freq(int clock)
{
    assert(clock == SYSCTL_CLOCK_CPU);
    return cpu_hz;
}

void msleep(uint64_t duration_ms)
{
    (void)duration_ms;
}

int main(void)
{
    cycles = UINT64_C(18446744073709);
    assert(hal_time_us() == UINT64_C(46116860184));
    cycles = UINT64_C(18446744074000);
    assert(hal_time_us() == UINT64_C(46116860185));
    cycles = UINT64_MAX;
    assert(hal_time_us() == UINT64_C(46116860184273879));
    cpu_hz = 0U;
    assert(hal_time_us() == UINT64_MAX);
    assert(!hal_time_wait_us(1U));

    cpu_hz = 400000000U;
    cycles = 4000U;
    step = 200U;
    assert(hal_time_wait_us(5U));
    assert(cycles == 6200U);
    step = 0U;
    reads = 0U;
    assert(!hal_time_wait_us(1U));
    assert(reads > 1U && reads < 10000U);
    cycles = 10000U;
    step = UINT64_MAX - 399U;
    assert(!hal_time_wait_us(1U));
    return 0;
}
