#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "../firmware/src/services/camera_session.h"
#include "../firmware/src/services/camera_status.h"
#include "../firmware/src/drivers/camera_sensor.h"
#include "../firmware/src/services/camera_debug.h"
#include "hal_dvp.h"
#include "../firmware/src/services/internal/camera_session_state.h"
#include "../firmware/src/services/camera_frame.h"
#include "../firmware/src/services/camera_capture.h"
#include "../firmware/src/services/camera_persist_settings.h"

static camera_size_t requested_size;
static uint16_t capture_width, capture_height;
static uint16_t pixels[641];
static const uint16_t *snapshot_pixels;
static unsigned released, capture_calls, init_calls, probe_calls, config_calls, light_restores;
static hk_result_t init_result, probe_result, config_result;
static uint8_t wrong_id, control_available = 1;
static uint8_t colorbar_supported = 1;
static unsigned pauses, resumes;
uint8_t camera_capture_control_available(void) { return control_available; }
uint32_t camera_fps_current_x10(void) { return 0; }
uint32_t camera_fps_average_x10(void) { return 0; }
uint8_t camera_fps_enabled_state(void) { return 0; }
uint32_t hal_dvp_status(void) { return 0; }
void hal_dvp_read_regs(hal_dvp_regs_t *regs) { memset(regs, 0, sizeof(*regs)); }
hk_result_t camera_sensor_select_bank(uint8_t bank) { (void)bank; return config_result; }
hk_result_t camera_sensor_read_reg(uint8_t reg, uint8_t *out)
{ (void)reg; if(probe_result != HK_OK) return probe_result; *out = 0xFF; return HK_OK; }


camera_size_t camera_service_size(void) { return requested_size; }
void camera_settings_force_size(camera_size_t size) { requested_size = size; }
uint8_t camera_settings_consume_size_pending(void) { return 0; }
void camera_input_reset(uint8_t down) { (void)down; }
void camera_input_return_from_settings(uint8_t down) { (void)down; }
void camera_input_cancel(void) {}
void camera_service_set_light_active(uint8_t active) { (void)active; }
void camera_service_set_light_level(uint8_t level) { (void)level; }
void camera_light_apply(void) {}
void camera_light_restore_global(void) { light_restores++; }
void camera_service_fps_reset(void) {}
void camera_fps_mark_stopped(void) {}
void camera_fps_log_summary(const char *prefix, uint16_t width, uint16_t height)
{ (void)prefix; (void)width; (void)height; }
void camera_capture_reset_session(void) {}
void camera_capture_reset_flow(void) {}
void camera_capture_pause(void) { pauses++; }
void camera_capture_resume_preview(void) { resumes++; }
void camera_capture_status(camera_capture_status_t *status)
{ memset(status, 0, sizeof(*status)); }
uint8_t camera_capture_have_frame(void) { return 1; }
uint8_t camera_capture_tick(const char *prefix) { (void)prefix; return 1; }
uint8_t camera_capture_consume_timeout(void) { return 0; }
uint8_t camera_capture_snapshot(uint16_t width, uint16_t height, uint32_t wait_ms,
                                const char *prefix)
{ (void)width; (void)height; (void)wait_ms; (void)prefix; return 1; }
void camera_capture_snapshot_done(uint8_t resume) { (void)resume; }
uint8_t camera_capture_start(uint16_t width, uint16_t height, uint8_t burst, camera_input_format_t input_format)
{ capture_calls++; capture_width = width; capture_height = height; assert(input_format == CAMERA_INPUT_YUV422); (void)burst; return 1; }
uint8_t camera_capture_acquire(camera_capture_frame_t *frame)
{ *frame = (camera_capture_frame_t){pixels, 1, 1}; return 1; }
void camera_capture_release(uint32_t lease_id) { assert(lease_id == 1); released++; }
const uint16_t *camera_capture_snapshot_pixels(void) { return snapshot_pixels; }
hk_result_t camera_sensor_init_bus(uint32_t *xclk, uint32_t *sccb)
{ init_calls++; *xclk = 22000000; *sccb = 100000; return init_result; }
hk_result_t camera_sensor_probe_id(uint16_t *mid, uint16_t *pid)
{ probe_calls++; if(probe_result != HK_OK) return probe_result; *mid = 0x7fa2; *pid = wrong_id ? 0xFFFF : 0x7742; return HK_OK; }
uint8_t camera_sensor_matches_id(uint16_t mid, uint16_t pid)
{ return mid == 0x7fa2 && pid == 0x7742; }
camera_input_format_t camera_sensor_input_format(void) { return CAMERA_INPUT_YUV422; }
const char *camera_sensor_name(void) { return "FAKE"; }
hk_result_t camera_sensor_apply_init_table(void) { config_calls++; return config_result; }
hk_result_t camera_sensor_apply_common_tuning(void) { return HK_OK; }
hk_result_t camera_sensor_apply_output_size(uint16_t width, uint16_t height)
{ (void)width; (void)height; return HK_OK; }
uint8_t camera_sensor_supports_colorbar(void) { return colorbar_supported; }
hk_result_t camera_sensor_apply_colorbar(uint8_t enabled)
{
    return enabled && !colorbar_supported ? HK_ERR_FEATURE_UNAVAILABLE : config_result;
}
void hal_sleep_ms(uint32_t ms) { (void)ms; }
void hal_dvp_output_display(uint8_t enabled) { (void)enabled; }
void hal_dvp_output_ai(uint8_t enabled) { (void)enabled; }

static void check_colorbar_control(void)
{
    uint8_t enabled = 0U;
    /* A request before the first probe must not prevent camera startup. */
    assert(camera_service_toggle_colorbar(&enabled) == HK_OK && enabled);
    colorbar_supported = 0U;
    assert(camera_service_enter_begin(0, 1, 0) == HK_OK);
    assert(camera_service_start() && !camera_session_colorbar_enabled());
    pauses = resumes = 0U;
    enabled = 0xA5U;
    assert(camera_service_toggle_colorbar(&enabled) == HK_ERR_FEATURE_UNAVAILABLE);
    assert(enabled == 0xA5U && !camera_session_colorbar_enabled());
    assert(camera_service_capture_ready() && !pauses && !resumes);
    assert(strcmp(camera_service_fail_reason(), "NONE") == 0);
    camera_stop();
    assert(camera_service_toggle_colorbar(&enabled) == HK_ERR_FEATURE_UNAVAILABLE);

    /* A real register error on a supported sensor is still fatal. */
    colorbar_supported = 1U;
    assert(camera_service_enter_begin(0, 1, 0) == HK_OK && camera_service_start());
    config_result = HK_ERR_IO;
    assert(camera_service_toggle_colorbar(&enabled) == HK_ERR_IO);
    assert(!camera_session_ready() && !camera_session_colorbar_enabled());
    assert(strcmp(camera_service_fail_reason(), "SENSOR CONFIG") == 0);
    camera_stop();
    config_result = HK_OK;
}

int main(int argc, char **argv)
{
    const camera_size_t sizes[] = {
        CAMERA_SIZE_160X120, CAMERA_SIZE_320X240, CAMERA_SIZE_640X480,
    };
    assert(argc == 2);
    const unsigned expected_rotate = (unsigned)atoi(argv[1]);
    check_colorbar_control();

    for(unsigned size = 0; size < 3; size++)
        for(uint8_t qr = 0; qr < 2; qr++)
            for(uint8_t qvga = 0; qvga < 2; qvga++)
            {
                camera_preview_frame_t frame;
                requested_size = sizes[size];
                const uint16_t expected_width = qr ? 640 : qvga ? 320 :
                    size == 0 ? 160 : size == 1 ? 320 : 640;
                assert(camera_service_enter_begin(qr, qvga, 0) == HK_OK);
                assert(camera_service_start());
                assert(camera_service_preview_acquire(&frame));
                assert(frame.rotate == expected_rotate);
                assert(frame.width == expected_width);
                assert(frame.height == expected_width * 3 / 4);
                assert(capture_width == frame.width && capture_height == frame.height);
                camera_service_preview_release(&frame);
                assert(frame.lease_id == 0);

                /* The photo reader must undo the packed order, even at row edges.
                 * The raw snapshot API still exposes the original DVP buffer. */
                const uint8_t *raw = NULL;
                pixels[0] = 0x07e0U;
                pixels[1] = 0xf800U;
                pixels[expected_width - 2U] = 0xffffU;
                pixels[expected_width - 1U] = 0x001fU;
                pixels[expected_width] = 0x1234U;
                snapshot_pixels = pixels;
                assert(camera_service_frame_snapshot(1U, &raw, NULL, NULL, NULL));
                assert(raw == (const uint8_t *)pixels && pixels[0] == 0x07e0U);
                assert(camera_service_frame_pixel(0U, 0U) == 0xf800U);
                assert(camera_service_frame_pixel(1U, 0U) == 0x07e0U);
                assert(camera_service_frame_pixel(expected_width - 2U, 0U) == 0x001fU);
                assert(camera_service_frame_pixel(expected_width - 1U, 0U) == 0xffffU);
                assert(camera_service_frame_pixel(1U, 1U) == 0x1234U);
                camera_service_frame_snapshot_done(1U);
                snapshot_pixels = NULL;
                camera_stop();
                assert(!camera_session_ready());
                camera_service_clear_mode();
            }
    assert(released == 12);
    /* Transport failure retries once; no ID/config/capture fabricated. */
    init_calls = probe_calls = capture_calls = config_calls = 0;
    init_result = HK_ERR_DEADLINE_EXCEEDED;
    assert(!camera_service_start());
    assert(init_calls == 2 && probe_calls == 0 && config_calls == 0 && capture_calls == 0);
    assert(!camera_session_ready() && strcmp(camera_service_fail_reason(), "SENSOR BUS") == 0);
    init_result = HK_OK; probe_result = HK_ERR_IO;
    init_calls = probe_calls = 0;
    assert(!camera_service_start());
    assert(init_calls == 2 && probe_calls == 2 && capture_calls == 0);
    probe_result = HK_OK; wrong_id = 1; init_calls = probe_calls = 0;
    assert(!camera_service_start());
    assert(init_calls == 2 && probe_calls == 2 && config_calls == 0 && capture_calls == 0);
    assert(strcmp(camera_service_fail_reason(), "NO SENSOR ID") == 0);
    wrong_id = 0; config_result = HK_ERR_IO;
    assert(!camera_service_start());
    assert(config_calls == 1 && capture_calls == 0 && !camera_session_ready());
    assert(strcmp(camera_service_fail_reason(), "SENSOR CONFIG") == 0);
    config_result = HK_OK;
    assert(camera_service_enter_begin(0, 0, 0) == HK_OK);
    assert(camera_service_start());
    char line[256];
    unsigned before_init = init_calls, before_capture = capture_calls, before_lights = light_restores;
    control_available = 0;
    camera_debug_format_probe(line, sizeof(line), "CAM");
    assert(strstr(line, "ERR BUSY") && init_calls == before_init && capture_calls == before_capture);
    assert(camera_session_ready() && camera_session_blocks_sd_poll());
    control_available = 1;
    camera_service_freeze(1);
    camera_debug_format_probe(line, sizeof(line), "CAM");
    assert(strstr(line, "ok=1") && camera_session_ready() && !camera_service_capture_ready());
    assert(camera_session_blocks_sd_poll() && light_restores == before_lights && capture_calls == before_capture + 1);
    camera_service_freeze(0);
    camera_debug_format_probe(line, sizeof(line), "CAM");
    assert(strstr(line, "ok=1") && camera_service_capture_ready() && camera_session_blocks_sd_poll());
    assert(light_restores == before_lights);
    uint8_t out = 0xA5;
    probe_result = HK_ERR_IO;
    assert(camera_debug_read_reg(0, 0x0A, &out) == HK_ERR_IO && out == 0xA5);
    before_capture = capture_calls;
    camera_debug_format_probe(line, sizeof(line), "CAM");
    assert(strstr(line, "ERR BUS") && !camera_session_ready() && capture_calls == before_capture);
    assert(camera_session_blocks_sd_poll() && light_restores == before_lights);
    puts("CAMERA_ORIENTATION_OK modes=sizes/qr/ai restarts=12 capture=unchanged");
    return 0;
}
