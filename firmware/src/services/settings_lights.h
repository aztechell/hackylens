#ifndef SETTINGS_LIGHTS_H
#define SETTINGS_LIGHTS_H

#include <stdint.h>
#include <hackylens/capability/lights.h>

void screen_brightness_apply(void);
void settings_backlight_preview(uint8_t percent);
void settings_illumination_preview(uint8_t percent);
void settings_rgb_preview(uint8_t red, uint8_t green, uint8_t blue);
void screen_brightness_off(void);
void illum_led_apply(void);
void rgb_led_apply(void);
uint8_t settings_lights_conflict(uint32_t channels);
void settings_lights_suspend(uint32_t channels);
void settings_lights_restore(uint32_t channels);

/* App and camera handoffs run on the same dispatcher. Check the whole
   request before closing any settings handle, since closing writes PWM. */
static inline hk_result_t settings_lights_claim(
    const hk_lights_service_t *service, uint32_t channels, hk_lights_t *session)
{
    if(settings_lights_conflict(channels))
        return HK_ERR_BUSY;
    settings_lights_suspend(channels);
    hk_result_t result = hk_lights_open(service, channels, session);
    if(result != HK_OK)
        settings_lights_restore(channels);
    return result;
}

#endif
