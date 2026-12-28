/* Staged in the Buttons application to exercise the native Render API. */
static unsigned q03_display_scene;

void q03_display_arm(unsigned scene)
{
    q03_display_scene = scene;
}

static hk_result_t q03_display_render(hk_app_surface_t surface)
{
    hk_display_info_t info;
    hk_result_t result = hk_app_surface_get_info(surface, &info);
    if(result != HK_OK)
        return result;
    result = hk_app_surface_clear(surface, q03_display_scene == 1 ? Q03_DISP_BASE : Q03_DISP_BACKGROUND);
    if(result != HK_OK || q03_display_scene == 1)
    {
        printf("Q03DSPDRAW %u %u %u %d\r\n", q03_display_scene,
               (unsigned)info.width, (unsigned)info.height, (int)result);
        return result;
    }

    const hk_display_rect_t empty = {3, 3, 0, 1};
    const hk_display_rect_t outside = {(int32_t)info.width, 0, 1, 1};
    const hk_result_t empty_result = hk_app_surface_fill_rect(surface, &empty, UINT16_MAX);
    const hk_result_t outside_result = hk_app_surface_fill_rect(surface, &outside, UINT16_MAX);
    const hk_result_t missing_result = hk_app_surface_fill_rect(surface, NULL, UINT16_MAX);
    printf("Q03DSPNATIVE %d %d %d\r\n", (int)empty_result, (int)outside_result, (int)missing_result);

    for(unsigned i = 0; i < sizeof(q03_display_shapes) / sizeof(q03_display_shapes[0]); ++i)
    {
        hk_display_rect_t rect = q03_display_shapes[i].rect;
        if(rect.x < 0)
            rect.x += (int32_t)info.width;
        if(rect.y < 0)
            rect.y += (int32_t)info.height;
        result = q03_display_shapes[i].filled ?
            hk_app_surface_fill_rect(surface, &rect, q03_display_shapes[i].color) :
            hk_app_surface_stroke_rect(surface, &rect, q03_display_shapes[i].color);
        if(result != HK_OK)
            break;
    }
    printf("Q03DSPDRAW %u %u %u %d\r\n", q03_display_scene,
           (unsigned)info.width, (unsigned)info.height, (int)result);
    return result;
}
