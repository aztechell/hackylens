#ifndef TEST_K210_SYSCTL_H
#define TEST_K210_SYSCTL_H

#include <stdint.h>

enum { SYSCTL_CLOCK_CPU };
uint32_t sysctl_clock_get_freq(int clock);

#endif
