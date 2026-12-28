/* Staged into Buttons. Every operation runs in its normal timer callback. */
static int q03_light_request = -1;

void q03_light_queue(unsigned step)
{
    q03_light_request = (int)step;
}

static void q03_light_native(const hk_app_context_t *ctx)
{
    const int step = q03_light_request;
    if(step < 0)
        return;
    q03_light_request = -1;
    hk_lights_t *illum = NULL;
    hk_lights_t *rgb = NULL;
    hk_result_t illumination_result = hk_app_context_lights(ctx, HK_LIGHTS_CHANNEL_ILLUMINATION, &illum);
    hk_result_t rgb_result = hk_app_context_lights(ctx, HK_LIGHTS_CHANNEL_RGB, &rgb);
    if(step < (int)(sizeof(q03_light_levels) / sizeof(q03_light_levels[0])))
    {
        const uint16_t *level = q03_light_levels[step];
        if(illumination_result == HK_OK)
            illumination_result = hk_lights_set_level(illum, HK_LIGHTS_CHANNEL_ILLUMINATION,
                level[0], HK_DEADLINE_IMMEDIATE, NULL);
        if(rgb_result == HK_OK)
            rgb_result = hk_lights_set_rgb(rgb, level[1], level[2], level[3], HK_DEADLINE_IMMEDIATE, NULL);
    }
    printf("Q03LIGHTRESULT %d %d %d\r\n", step, (int)illumination_result, (int)rgb_result);
}
