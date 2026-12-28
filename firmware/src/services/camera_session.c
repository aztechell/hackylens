#include "camera_frame.h"

#include <stdio.h>
#include "board_config.h"
#include "camera_light.h"
#include "camera_persist_settings.h"
#include "camera_status.h"

#include "../core/camera_types.h"

#include "../config/camera_config.h"

#include "settings_lights.h"
#include "../core/hk_camera_sizes.h"
#include "../drivers/camera_sensor.h"
#include "hal_time.h"
#include "camera_capture.h"
#include "camera_fps.h"
#include "camera_input.h"
#include "camera_session.h"
#include "internal/camera_session_state.h"
#include "internal/camera_settings_state.h"

static uint8_t s_blocks_sd_poll;
typedef enum
{
    CAMERA_PREVIEW_NONE = 0,
    CAMERA_PREVIEW_IDE,
    CAMERA_PREVIEW_CLIENT,
} camera_preview_owner_t;
static camera_preview_owner_t s_preview_owner;

uint8_t camera_session_snapshot_capture(uint32_t wait_ms)
{
    if(!camera_session_ready())
        return 0;

    return camera_capture_snapshot(camera_session_width(), camera_session_height(), wait_ms, camera_log_prefix());
}

void camera_session_snapshot_resume(uint8_t resume_preview)
{
    camera_capture_snapshot_done(camera_session_ready() && resume_preview);
}

uint8_t camera_service_control_available(void)
{
    return s_preview_owner != CAMERA_PREVIEW_CLIENT && camera_capture_control_available();
}

hk_result_t camera_service_enter_begin(uint8_t qr_mode, uint8_t qvga_mode, uint8_t ok_is_down)
{
    if(!camera_service_control_available())
        return HK_ERR_BUSY;
    camera_service_ide_stop();
    if(!camera_capture_control_available())
        return HK_ERR_BUSY;
    s_blocks_sd_poll = 1U;
    camera_session_set_qr_mode(qr_mode);
    camera_session_set_qvga_mode(qvga_mode);

    camera_session_set_frozen(0);
    camera_capture_reset_session();
    camera_input_reset(ok_is_down);
    camera_service_set_light_active(1);
    camera_service_set_light_level(0);
    camera_light_apply();
    camera_service_fps_reset();
    return HK_OK;
}

uint8_t camera_service_have_frame(void)
{
    return camera_capture_have_frame();
}

uint8_t camera_service_capture_frame_tick(void)
{
    if(!camera_capture_tick(camera_log_prefix()))
        return 0;

    return 1;
}

uint8_t camera_service_start(void)
{
    uint32_t actual_xclk;
    uint32_t actual_sccb;
    uint16_t width;
    uint16_t height;
    uint16_t mid;
    uint16_t pid;
    camera_size_t requested;

    if(camera_session_initialized())
        return camera_session_ready();
    if(!camera_capture_control_available())
    {
        camera_session_set_fail_reason("DVP BUSY");
        return 0;
    }

    requested = camera_session_qr_mode() ? CAMERA_SIZE_640X480 :
        (camera_session_qvga_mode() ? CAMERA_SIZE_320X240 : camera_service_size());

    printf(camera_session_ever_initialized() ? "%s reinit\r\n" : "%s init\r\n", camera_log_prefix());
    printf(
        "%s pins PCLK=" IO_CAM_PCLK_LABEL
        " XCLK=" IO_CAM_XCLK_LABEL
        " HREF=" IO_CAM_HREF_LABEL
        " PWDN=" IO_CAM_PWDN_LABEL
        " VSYNC=" IO_CAM_VSYNC_LABEL
        " RST=" IO_CAM_RST_LABEL
        " SCCB=" IO_CAM_SCCB_SCLK_LABEL "/" IO_CAM_SCCB_SDA_LABEL "\r\n",
        camera_log_prefix()
    );
    camera_session_set_fail_reason("NO SENSOR");

    if(!camera_size_is_safe(requested))
    {
        requested = CAMERA_SIZE_320X240;
        if(!camera_session_qr_mode())
            camera_settings_force_size(requested);
    }
    printf("%s safe size=%s\r\n", camera_log_prefix(), camera_size_label(requested));

    camera_active_size_set(requested);
    camera_session_set_preview_rotate(CAMERA_PREVIEW_ROTATE);
    width = camera_session_width();
    height = camera_session_height();

    hk_result_t result = HK_ERR_IO;
    mid = pid = 0;
    for(unsigned attempt = 0; attempt < 2; ++attempt)
    {
        result = camera_sensor_init_bus(&actual_xclk, &actual_sccb);
        printf("%s xclk=%u sccb=%u\r\n", camera_log_prefix(), actual_xclk, actual_sccb);
        if(attempt) hal_sleep_ms(20U);
        if(result == HK_OK) result = camera_sensor_probe_id(&mid, &pid);
        if(result == HK_OK)
        {
            camera_service_note_probe_result(mid, pid);
            printf("%s sccb addr7=0x%02X mid=0x%04X pid=0x%04X\r\n", camera_log_prefix(), CAMERA_CONTROL_ADDRESS_7BIT, mid, pid);
            if(camera_sensor_matches_id(mid, pid)) break;
        }
        printf("%s sensor probe attempt=%u result=%d\r\n", camera_log_prefix(), attempt + 1U, (int)result);
    }
    if(result != HK_OK || !camera_sensor_matches_id(mid, pid))
    {
        camera_session_set_fail_reason(result != HK_OK ? "SENSOR BUS" : "NO SENSOR ID");
        camera_session_set_ready(0);
        return 0;
    }
    printf("%s sensor %s\r\n", camera_log_prefix(), camera_sensor_name());
    result = camera_sensor_apply_init_table();
    if(result == HK_OK) result = camera_sensor_apply_common_tuning();
    if(result == HK_OK) result = camera_sensor_apply_output_size(width, height);
    if(result == HK_OK) result = camera_sensor_apply_colorbar(camera_session_colorbar_enabled());
    if(result != HK_OK)
    {
        printf("%s sensor configuration failed result=%d\r\n", camera_log_prefix(), (int)result);
        camera_session_set_fail_reason("SENSOR CONFIG");
        camera_session_set_ready(0);
        return 0;
    }
    camera_session_set_fail_reason("NONE");

    if((width % 32U) == 0)
    {
        printf("%s dvp burst=1 width=%u\r\n", camera_log_prefix(), width);
    }
    else
    {
        printf("%s dvp burst=0 width=%u\r\n", camera_log_prefix(), width);
    }
    if(!camera_capture_start(width, height, (width % 32U) == 0, camera_sensor_input_format()))
    {
        camera_session_set_fail_reason("DVP IRQ");
        camera_session_set_ready(0);
        return 0;
    }
    camera_session_mark_started();
    printf("%s dvp %ux%u RGB565 display\r\n", camera_log_prefix(), width, height);
    return 1;
}

uint8_t camera_service_consume_frame_timeout(void)
{
    return camera_capture_consume_timeout();
}

static uint8_t camera_service_preview_start(camera_preview_owner_t owner)
{
    camera_service_set_qvga_mode(1U);
    if(!camera_service_start())
    {
        camera_service_clear_mode();
        return 0U;
    }
    s_preview_owner = owner;
    return 1U;
}

static void camera_service_preview_stop(camera_preview_owner_t owner)
{
    if(s_preview_owner != owner)
        return;
    s_preview_owner = CAMERA_PREVIEW_NONE;
    camera_session_suspend_control();
    camera_service_clear_mode();
}

uint8_t camera_service_ide_start(void)
{
    if(camera_session_initialized() || s_preview_owner != CAMERA_PREVIEW_NONE)
        return camera_service_capture_ready();
    return camera_service_preview_start(CAMERA_PREVIEW_IDE);
}

void camera_service_ide_stop(void)
{
    camera_service_preview_stop(CAMERA_PREVIEW_IDE);
}

void camera_service_ide_tick(void)
{
    if(s_preview_owner == CAMERA_PREVIEW_IDE)
        (void)camera_service_capture_frame_tick();
}

hk_result_t camera_service_client_start(void)
{
    if(s_preview_owner == CAMERA_PREVIEW_IDE && camera_service_capture_ready())
    {
        s_preview_owner = CAMERA_PREVIEW_CLIENT;
        return HK_OK;
    }
    camera_service_ide_stop();
    if(camera_session_initialized() || s_preview_owner != CAMERA_PREVIEW_NONE ||
       !camera_capture_control_available())
        return HK_ERR_BUSY;
    return camera_service_preview_start(CAMERA_PREVIEW_CLIENT) ? HK_OK : HK_ERR_IO;
}

void camera_service_client_stop(void)
{
    camera_service_preview_stop(CAMERA_PREVIEW_CLIENT);
}

void camera_service_client_tick(void)
{
    if(s_preview_owner == CAMERA_PREVIEW_CLIENT)
        (void)camera_service_capture_frame_tick();
}

void camera_stop(void)
{
    if(!s_blocks_sd_poll)
        return;
    s_blocks_sd_poll = 0U;
    camera_light_restore_global();

    if(camera_session_initialized())
    {
        camera_fps_log_summary(camera_log_prefix(), camera_session_width(), camera_session_height());
        camera_session_mark_stopped();
        camera_capture_reset_session();
        camera_input_cancel();
        camera_fps_mark_stopped();
        printf("%s stop\r\n", camera_log_prefix());
    }
}

camera_settings_return_t camera_service_prepare_settings_return(uint8_t qr_mode,
                                                                 uint8_t ok_is_down)
{
    if(qr_mode)
    {
        camera_session_set_frozen(0);
        camera_capture_reset_flow();
        camera_input_return_from_settings(ok_is_down);
        return CAMERA_SETTINGS_RETURN_QR_CAMERA;
    }

    if(camera_settings_consume_size_pending() || !camera_session_ready())
    {
        return CAMERA_SETTINGS_RETURN_REINIT;
    }

    camera_session_set_frozen(0);
    camera_capture_reset_flow();
    camera_input_return_from_settings(ok_is_down);
    return CAMERA_SETTINGS_RETURN_CAMERA;
}

void camera_service_resume_from_settings(uint8_t ok_is_down)
{
    camera_session_set_frozen(0);
    camera_capture_reset_flow();
    camera_input_return_from_settings(ok_is_down);
}

uint8_t camera_session_blocks_sd_poll(void)
{
    return s_blocks_sd_poll;
}

void camera_session_suspend_control(void)
{
    /* Keep entry policy (lights and SD polling) while retiring DVP/leases. */
    camera_capture_reset_session();
    camera_session_mark_stopped();
}
