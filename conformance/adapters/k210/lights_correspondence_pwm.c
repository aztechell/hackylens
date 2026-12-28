/* Staged into the real PWM HAL. Read registers and count actual calls. */
#include <stdio.h>
#include <sysctl.h>
#include <timer.h>
#include "board_config.h"

static unsigned q03_pwm_writes[3][4];

static void q03_pwm_channel(unsigned device, unsigned channel)
{
    const volatile kendryte_timer_t *controller = timer[device];
    printf(" %u %u %u %u %u", (unsigned)sysctl_clock_get_freq(SYSCTL_CLOCK_TIMER0 + device),
           (unsigned)controller->channel[channel].load_count, (unsigned)controller->load_count2[channel],
           (unsigned)controller->channel[channel].control, q03_pwm_writes[device][channel]);
}

void q03_pwm_snapshot(void)
{
    printf("Q03PWMSNAP %u", (unsigned)PWM_FREQ_HZ);
    q03_pwm_channel(LED_PWM_DEVICE, LED_PWM_CHANNEL);
    q03_pwm_channel(RGB_PWM_DEVICE, RGB_PWM_CHANNEL0);
    q03_pwm_channel(RGB_PWM_DEVICE, RGB_PWM_CHANNEL1);
    q03_pwm_channel(RGB_PWM_DEVICE, RGB_PWM_CHANNEL2);
    printf("\r\n");
}
