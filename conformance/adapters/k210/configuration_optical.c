/* Inserted after measure() in the diagnostic AprilTag controller. */
extern uint8_t q03_config_select_zero(uint8_t selected);

void q03_config_optical_trial(void)
{
    if(!g_preview_count || g_calibration_armed)
    {
        puts("Q03COPT UNAVAILABLE");
        return;
    }
    uint16_t id = 0;
    while(id < APRILTAG_FAMILY_ID_COUNT && !apriltag_settings_selected(id))
        ++id;
    const uint8_t seeded = id == APRILTAG_FAMILY_ID_COUNT;
    const uint8_t old_selection = seeded ? q03_config_select_zero(1U) : 0U;

    apriltag_distance_settings_t *settings = apriltag_settings_distance();
    const apriltag_distance_settings_t original = *settings;
    settings->enabled = 1U;
    settings->level = 1U;
    settings->tag_mm = 100U;
    settings->focal_millipixels = 240000U;
    const apriltag_result_t tag = {
        .id = seeded ? 0U : id,
        .corners = {{59.5f, 39.5f}, {99.5f, 39.5f}, {99.5f, 79.5f}, {59.5f, 79.5f}},
    };
    measure(&tag, 0);
    printf("Q03COPT %u %u %lu %lu %lu\r\n", g_sensor != NULL, tag.id, (unsigned long)g_range_mm,
           (unsigned long)g_horizontal_mm, (unsigned long)g_preview_count);
    *settings = original;
    if(seeded)
        (void)q03_config_select_zero(old_selection);
}
