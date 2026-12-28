#include <assert.h>
#include <stdio.h>
#include <hackylens/capability/common.h>

#include "../firmware/src/core/hk_app.h"

#define HK_ENABLE_APP_MICROPYTHON 1
#define HK_ENABLE_CAMERA_FEATURE 1

enum { CAMERA_PREVIEW_NONE, CAMERA_PREVIEW_IDE, CAMERA_PREVIEW_CLIENT };
static uint8_t s_preview_owner;
static uint8_t camera_lease;
static uint8_t g_camera_colorbar_enabled, g_camera_ready = 1U, g_camera_frozen;
static unsigned pauses, sensor_writes, resumes, stops, releases, launches;

static uint8_t camera_capture_control_available(void) { return !camera_lease; }
static void camera_capture_pause(void) { ++pauses; }
static void camera_capture_resume_preview(void) { ++resumes; }
static void camera_session_set_ready(uint8_t ready) { g_camera_ready = ready; }
static void camera_session_set_fail_reason(const char *reason) { (void)reason; }
static uint8_t camera_sensor_supports_colorbar(void) { return 1U; }
static hk_result_t camera_sensor_apply_colorbar(uint8_t enabled)
{
    assert(enabled);
    ++sensor_writes;
    return HK_OK;
}
static hk_result_t hk_ui_display_release(void) { ++releases; return HK_OK; }
static hk_result_t hk_ui_display_prepare(void) { assert(0); return HK_OK; }
static void hk_ui_display_unbind(void) { assert(0); }
static void hmpy_session_stop_camera(void)
{
    ++stops;
    assert(s_preview_owner == CAMERA_PREVIEW_IDE && !camera_lease);
    s_preview_owner = CAMERA_PREVIEW_NONE;
}
static hk_result_t app_runtime_integration_open(const hk_app_t *app, const hk_input_snapshot_t *input)
{
    (void)app;
    (void)input;
    ++launches;
    return HK_OK;
}

#include "camera_owner_under_test.h"

int main(void)
{
    const hk_app_t settings = {.title = "Settings"};
    const hk_app_t camera = {.title = "Camera", .requires_camera = 1U};
    uint8_t colorbar = 9U;
    s_preview_owner = CAMERA_PREVIEW_CLIENT;
    camera_lease = 1U;

    assert(camera_service_toggle_colorbar(&colorbar) == HK_ERR_BUSY);
    assert(colorbar == 9U && !g_camera_colorbar_enabled && !sensor_writes && !pauses);
    assert(firmware_app_enter(&settings, NULL));
    assert(camera_lease && s_preview_owner == CAMERA_PREVIEW_CLIENT);
    assert(launches == 1U && stops == 0U && releases == 1U);
    assert(!firmware_app_enter(&camera, NULL));
    assert(launches == 1U && stops == 0U && releases == 1U);

    camera_lease = 0U;
    assert(!firmware_app_enter(&camera, NULL));
    assert(launches == 1U && stops == 0U && releases == 1U);
    assert(camera_service_toggle_colorbar(&colorbar) == HK_ERR_BUSY);
    assert(colorbar == 9U && !g_camera_colorbar_enabled && !sensor_writes && !pauses);
    s_preview_owner = CAMERA_PREVIEW_IDE;
    assert(firmware_app_enter(&camera, NULL));
    assert(launches == 2U && stops == 1U && releases == 2U);
    assert(camera_service_toggle_colorbar(&colorbar) == HK_OK);
    assert(colorbar == 1U && sensor_writes == 1U && pauses == 1U && resumes == 1U);
    return 0;
}
