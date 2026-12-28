/* Render both boundary cases through the public native Surface API. */
static hk_result_t q03_display_limit_fill(hk_app_surface_t surface, const uint16_t args[5])
{
    const hk_display_rect_t rect = {args[0], args[1], args[2], args[3]};
    return hk_app_surface_fill_rect(surface, &rect, args[4]);
}

static hk_result_t q03_display_limits_render(hk_app_surface_t surface)
{
    const uint8_t commands = q03_display_scene == 3U;
    hk_display_info_t info = {0};
    int rejected = 0;
    unsigned admitted = 0U;
    hk_result_t result = hk_app_surface_get_info(surface, &info);
    if(result == HK_OK)
        result = hk_app_surface_clear(surface, commands ? Q03_LIMIT_BG : Q03_LIMIT_TEXT_BG);

    if(result == HK_OK && commands)
    {
        admitted = 1U;
        for(unsigned i = 1U; i < Q03_LIMIT_COMMANDS; ++i)
        {
            result = q03_display_limit_fill(surface,
                i == Q03_LIMIT_COMMANDS - 1U ? q03_limit_last_rect : q03_limit_first_rect);
            if(result != HK_OK)
                break;
            admitted++;
        }
        if(result == HK_OK)
            rejected = (int)q03_display_limit_fill(surface, q03_limit_forbidden_rect);
    }
    else if(result == HK_OK)
    {
        char text[Q03_LIMIT_TEXT_BYTES];
        for(unsigned i = 0; i < sizeof(text); ++i)
            text[i] = ' ';
        const hk_display_rect_t accepted = {0, 0, 40, 8};
        const hk_display_rect_t forbidden = {q03_limit_forbidden_rect[0], q03_limit_forbidden_rect[1], 6, 8};
        result = hk_app_surface_text(surface, &accepted, text, sizeof(text), Q03_LIMIT_TEXT_BG);
        if(result == HK_OK)
        {
            admitted = sizeof(text);
            rejected = (int)hk_app_surface_text(surface, &forbidden, "X", 1U, q03_limit_forbidden_rect[4]);
            result = q03_display_limit_fill(surface, q03_limit_last_rect);
        }
    }
    printf("Q03DSPLIMITDRAW %u %u %u %u %d %d\r\n", q03_display_scene,
           (unsigned)info.maximum_commands, (unsigned)info.maximum_text_bytes,
           admitted, rejected, (int)result);
    printf("Q03DSPDRAW %u %u %u %d\r\n", q03_display_scene,
           (unsigned)info.width, (unsigned)info.height, (int)result);
    return result;
}
