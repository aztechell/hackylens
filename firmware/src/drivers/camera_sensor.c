#include "camera_sensor.h"

#include "board_config.h"
#include "../internal/hk_board_port.h"
#include "../config/camera_config.h"
#include "hal_dvp.h"
#include "hal_time.h"
#include <stdio.h>

#if HK_BOARD_CAMERA_OV7740
#include "ov7740_sensor.h"
#define SENSOR_FN(name) ov7740_##name
#else
#include "ov2640_sensor.h"
#include "camera_register_types.h"
#define SENSOR_FN(name) ov2640_##name

#define GC0328_ADDRESS 0x21U
#define GC0328_ID 0x9DU

static uint8_t g_gc0328;

static hk_result_t gc0328_read_reg(uint8_t reg, uint8_t *value)
{
    return hal_camera_sccb_read8(GC0328_ADDRESS, reg, value, hal_time_us() + 20000U);
}

static hk_result_t gc0328_write_reg(uint8_t reg, uint8_t value)
{
    return hal_camera_sccb_write8(GC0328_ADDRESS, reg, value, hal_time_us() + 20000U);
}

static hk_result_t gc0328_write_table(const camera_reg8_t *registers, size_t count)
{
    for(size_t i = 0; i < count; i++)
    {
        hk_result_t result = gc0328_write_reg(registers[i].reg, registers[i].value);
        if(result != HK_OK)
            return result;
    }
    return HK_OK;
}

static hk_result_t gc0328_apply_init_table(void)
{
    hk_result_t result = gc0328_write_reg(0xFEU, 0x80U);
    if(result != HK_OK)
        return result;
    hal_sleep_ms(10U);
    static const camera_reg8_t registers[] = {
        /* Digital clocks and regulators, then page 0. */
        {0xFC, 0x16}, {0xFC, 0x16}, {0xFC, 0x16}, {0xFC, 0x16}, {0xFE, 0x00},
        /* Hold the automatic controls while setting the sensor timing and ISP. */
        {0x4F, 0x00}, {0x42, 0x00},
        /* 648x488 sensor window, timing and output format. */
        {0x05, 0x00}, {0x06, 0x90}, {0x07, 0x00}, {0x08, 0x60},
        {0x09, 0x00}, {0x0A, 0x00}, {0x0B, 0x00}, {0x0C, 0x00},
        {0x0D, 0x01}, {0x0E, 0xE8}, {0x0F, 0x02}, {0x10, 0x88},
        {0x17, 0x14}, {0x18, 0x0E}, {0x19, 0x06}, {0x44, 0x26}, {0x46, 0x02},
        /* Seed exposure and white balance before enabling the feedback loops. */
        {0x03, 0x00}, {0x04, 0xC0}, {0x70, 0x45},
        {0x77, 0x62}, {0x78, 0x40}, {0x79, 0x4D},
        /* Exposure metering window, weighting, target, and gain limits. */
        {0xFE, 0x01}, {0x08, 0xA0}, {0x09, 0xE8},
        {0x10, 0x00}, {0x11, 0x11}, {0x12, 0x10}, {0x13, 0x80},
        {0x18, 0x03}, {0x21, 0xC0}, {0x22, 0x60}, {0x23, 0x30},
        {0x29, 0x00}, {0x2A, 0x60},
        {0x2B, 0x02}, {0x2C, 0xA0}, {0x2D, 0x03}, {0x2E, 0x00},
        {0x2F, 0x03}, {0x30, 0xC0}, {0x31, 0x05}, {0x32, 0x40},
        /* Optical black correction and channel offsets. */
        {0xFE, 0x00}, {0x27, 0xF7}, {0x28, 0x7F}, {0x29, 0x20}, {0x32, 0x08},
        {0x33, 0x20}, {0x34, 0x20}, {0x35, 0x20}, {0x36, 0x20},
        /* RGB gamma, then luminance gamma. */
        {0xBF, 0x10}, {0xC0, 0x1C}, {0xC1, 0x33}, {0xC2, 0x48},
        {0xC3, 0x5A}, {0xC4, 0x6B}, {0xC5, 0x7B}, {0xC6, 0x95},
        {0xC7, 0xAB}, {0xC8, 0xBF}, {0xC9, 0xCD}, {0xCA, 0xD9},
        {0xCB, 0xE3}, {0xCC, 0xEB}, {0xCD, 0xF7}, {0xCE, 0xFD}, {0xCF, 0xFF},
        {0x63, 0x00}, {0x64, 0x05}, {0x65, 0x0C}, {0x66, 0x1A}, {0x67, 0x29},
        {0x68, 0x39}, {0x69, 0x4B}, {0x6A, 0x5E}, {0x6B, 0x82}, {0x6C, 0xA4},
        {0x6D, 0xC5}, {0x6E, 0xE5}, {0x6F, 0xFF},
        {0x40, 0x7F}, {0x41, 0x26}, {0x42, 0xF7}, {0x4B, 0x01}, {0x4F, 0x01},
        {0xF1, 0x07}, {0xF2, 0x01},
    };
    return gc0328_write_table(registers, sizeof(registers) / sizeof(registers[0]));
}

static hk_result_t gc0328_apply_output_size(uint16_t width, uint16_t height)
{
    uint8_t subsampling, mode;
    if(width == 160U && height == 120U)
    {
        subsampling = 0x44U;
        mode = 0x03U;
    }
    else if(width == 320U && height == 240U)
    {
        subsampling = 0x22U;
        mode = 0x00U;
    }
    else if(width == 640U && height == 480U)
    {
        subsampling = 0x11U;
        mode = 0x02U;
    }
    else
        return HK_ERR_INVALID_ARGUMENT;

    const camera_reg8_t registers[] = {
        {0xFE, 0x00}, {0x50, 0x01},
        {0x51, 0x00}, {0x52, 0x00}, {0x53, 0x00}, {0x54, 0x00},
        {0x55, (uint8_t)(height >> 8)}, {0x56, (uint8_t)height},
        {0x57, (uint8_t)(width >> 8)}, {0x58, (uint8_t)width},
        {0x59, subsampling}, {0x5A, mode},
        {0x5B, 0x00}, {0x5C, 0x00}, {0x5D, 0x00}, {0x5E, 0x00},
        {0x5F, 0x00}, {0x60, 0x00}, {0x61, 0x00}, {0x62, 0x00},
    };
    return gc0328_write_table(registers, sizeof(registers) / sizeof(registers[0]));
}
#endif

hk_result_t camera_sensor_init_bus(uint32_t *xclk, uint32_t *sccb)
{
    hal_camera_bus_info_t info;
    hk_board_ops.camera_prepare();
    hal_dvp_init_bus(8U);
    *xclk = hal_dvp_set_xclk_rate(CAMERA_XCLK_HZ);
    *sccb = 0;
    hk_result_t result = hal_camera_bus_init(&info, hal_time_us() + 20000U);
    if(result != HK_OK) return result;
    *sccb = info.configured_hz;
    printf("[CAMBUS] backend=%s addr7=0x%02X configured_hz=%u scl_low=%u scl_high=%u\r\n",
           CAMERA_CONTROL_BACKEND, info.address_7bit, info.configured_hz, info.scl_low_count, info.scl_high_count);
#if HK_BOARD_CAMERA_OV7740
    hal_sleep_ms(20U);
#endif
    return HK_OK;
}

hk_result_t camera_sensor_probe_id(uint16_t *mid, uint16_t *pid)
{
#if !HK_BOARD_CAMERA_OV7740
    uint16_t ov_mid = 0U, ov_pid = 0U;
    uint8_t gc_id = 0U;
    g_gc0328 = 0U;
    hk_result_t result = ov2640_probe_id(&ov_mid, &ov_pid);
    if(result == HK_OK && !camera_sensor_matches_id(ov_mid, ov_pid))
    {
        result = gc0328_read_reg(0xF0U, &gc_id);
        printf("[CAM] GC0328 addr7=0x%02X chip=0x%02X result=%d\r\n",
               GC0328_ADDRESS, gc_id, (int)result);
        if(result == HK_OK && gc_id == GC0328_ID)
        {
            g_gc0328 = 1U;
            ov_mid = 0U;
            ov_pid = gc_id;
        }
    }
    if(result != HK_OK)
        return result;
    if(mid) *mid = ov_mid;
    if(pid) *pid = ov_pid;
    return HK_OK;
#else
    return SENSOR_FN(probe_id)(mid, pid);
#endif
}

uint8_t camera_sensor_matches_id(uint16_t mid, uint16_t pid)
{
#if HK_BOARD_CAMERA_OV7740
    return (uint8_t)(mid == 0x7FA2U && pid == 0x7742U);
#else
    if(g_gc0328)
        return (uint8_t)(mid == 0U && pid == GC0328_ID);
    return (uint8_t)(mid == 0x7FA2U && pid == 0x2642U);
#endif
}

const char *camera_sensor_name(void)
{
#if HK_BOARD_CAMERA_OV7740
    return "OV7740";
#else
    return g_gc0328 ? "GC0328" : "OV2640";
#endif
}

hk_result_t camera_sensor_apply_init_table(void)
{
#if !HK_BOARD_CAMERA_OV7740
    if(g_gc0328) return gc0328_apply_init_table();
#endif
    return SENSOR_FN(apply_init_table)();
}
hk_result_t camera_sensor_apply_common_tuning(void)
{
#if !HK_BOARD_CAMERA_OV7740
    if(g_gc0328) return HK_OK;
#endif
    return SENSOR_FN(apply_common_tuning)();
}
hk_result_t camera_sensor_apply_output_size(uint16_t width, uint16_t height)
{
#if !HK_BOARD_CAMERA_OV7740
    if(g_gc0328) return gc0328_apply_output_size(width, height);
#endif
    return SENSOR_FN(apply_output_size)(width, height);
}
uint8_t camera_sensor_supports_colorbar(void)
{
#if HK_BOARD_CAMERA_OV7740
    return 1U;
#else
    return !g_gc0328;
#endif
}
hk_result_t camera_sensor_apply_colorbar(uint8_t enabled)
{
    if(!camera_sensor_supports_colorbar())
        return enabled ? HK_ERR_FEATURE_UNAVAILABLE : HK_OK;
    return SENSOR_FN(apply_colorbar)(enabled);
}
hk_result_t camera_sensor_select_bank(uint8_t bank)
{
#if HK_BOARD_CAMERA_OV7740
    /* OV7740 has a flat register file. A debug bank must never write 0xFF. */
    (void)bank;
    return HK_OK;
#else
    if(g_gc0328) return gc0328_write_reg(0xFEU, bank);
    return ov2640_write_reg(0xFFU, bank);
#endif
}
hk_result_t camera_sensor_read_reg(uint8_t reg, uint8_t *out)
{
#if !HK_BOARD_CAMERA_OV7740
    if(g_gc0328) return gc0328_read_reg(reg, out);
#endif
    return SENSOR_FN(read_reg)(reg, out);
}

camera_input_format_t camera_sensor_input_format(void)
{
#if HK_BOARD_CAMERA_OV7740
    return CAMERA_INPUT_YUV422;
#else
    return CAMERA_INPUT_RGB565;
#endif
}
