/* Reduced-profile PN-10 only. Supply an RGB565 calibration field at the
 * camera service boundary. Controller, renderer, preview counter, settings,
 * accelerometer lookup and AprilTag calculations remain production code. */
static uint16_t q03_pixels[320U * 240U];
static uint32_t q03_delivered;
static uint32_t q03_released;
static uint8_t q03_field_enabled;

static uint8_t q03_start_field(uint8_t apriltag)
{
    q03_field_enabled = apriltag;
    if(!apriltag)
        return camera_service_start();

    for(unsigned y = 0; y < 240U; ++y)
        for(unsigned x = 0; x < 320U; ++x)
            q03_pixels[y * 320U + x] = (uint16_t)(((x / 10U) << 11U) | (y / 8U));
    return 1;
}

static uint8_t q03_acquire_field(camera_preview_frame_t *frame)
{
    if(!q03_field_enabled)
        return camera_service_preview_acquire(frame);
    if(q03_released != q03_delivered)
        return 0;
    ++q03_delivered;
    *frame = (camera_preview_frame_t){
        .pixels = q03_pixels, .width = 320U, .height = 240U, .rotate = 1U,
        .lease_id = q03_delivered, .sequence = q03_delivered,
    };
    return 1;
}

static void q03_release_field(camera_preview_frame_t *frame)
{
    if(!q03_field_enabled)
    {
        camera_service_preview_release(frame);
        return;
    }
    if(frame->pixels == q03_pixels && frame->lease_id == q03_delivered)
        q03_released = frame->lease_id;
    frame->lease_id = 0U;
}

void q03_report_field(void)
{
    printf("Q03CFIELD %u %lu %lu %u %u\r\n", q03_field_enabled, (unsigned long)q03_delivered,
           (unsigned long)q03_released, q03_pixels[0], q03_pixels[320U * 240U - 1U]);
}

#define camera_service_start() q03_start_field(apriltag_mode)
#define camera_service_capture_ready() (q03_field_enabled || camera_service_capture_ready())
#define camera_service_capture_frame_tick() (q03_field_enabled || camera_service_capture_frame_tick())
#define camera_service_preview_acquire(frame) q03_acquire_field(frame)
#define camera_service_preview_release(frame) q03_release_field(frame)
