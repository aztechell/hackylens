#include "camera_ai_input.h"

#include <stddef.h>
#include <string.h>

#include "../core/shared_buffer.h"
#include "../core/camera_ai_transform.h"
#include "../config/camera_config.h"
#include "../drivers/camera_sensor.h"
#include "../drivers/camera_stream.h"
#include "hal_dvp.h"

#define CAMERA_AI_MAX_WIDTH 320U
#define CAMERA_AI_MAX_HEIGHT 240U
#define CAMERA_AI_MAX_INPUT_BYTES (CAMERA_AI_MAX_WIDTH * CAMERA_AI_MAX_HEIGHT * 3U)
#define CAMERA_AI_DVP_GUARD_BYTES CAMERA_AI_MAX_WIDTH

typedef enum
{
    CAMERA_AI_INPUT_DISABLED = 0,
    CAMERA_AI_INPUT_ARMED,
    CAMERA_AI_INPUT_CAPTURING,
    CAMERA_AI_INPUT_READY,
    CAMERA_AI_INPUT_BUSY,
} camera_ai_input_state_t;

static uint8_t g_camera_ai_input[CAMERA_AI_MAX_INPUT_BYTES + CAMERA_AI_DVP_GUARD_BYTES]
    __attribute__((aligned(256)));
static const void *g_owner;
static uint16_t g_width;
static uint16_t g_height;
static uint32_t g_input_bytes;
static uint8_t g_preview_input;
static uint8_t g_attached;
static uint8_t g_rotate;
static volatile camera_ai_input_state_t g_state;
static volatile uint32_t g_sequence;
static volatile uint8_t g_dvp_writing;

static uint8_t *camera_ai_uncached(void)
{
    return (uint8_t *)hk_shared_buffer_uncached(g_camera_ai_input);
}

static void camera_ai_convert_start(void *context)
{
    (void)context;
    if(g_state == CAMERA_AI_INPUT_ARMED)
    {
        uint8_t *input = camera_ai_uncached();
        const uint32_t plane_bytes = g_input_bytes / 3U;

        hal_dvp_set_ai_rgb888((uint32_t)(uintptr_t)input,
                              (uint32_t)(uintptr_t)(input + plane_bytes),
                              (uint32_t)(uintptr_t)(input + plane_bytes * 2U));
        g_state = CAMERA_AI_INPUT_CAPTURING;
        g_dvp_writing = 1U;
        hal_dvp_output_ai(1U);
    }
}

static void camera_ai_convert_finish(uint32_t sequence, void *context)
{
    (void)context;
    if(!g_dvp_writing)
        return;

    hal_dvp_output_ai(0U);
    __sync_synchronize();
    if(g_state == CAMERA_AI_INPUT_CAPTURING)
    {
        g_sequence = sequence;
        __sync_synchronize();
        g_state = sequence ? CAMERA_AI_INPUT_READY : CAMERA_AI_INPUT_ARMED;
    }
    g_dvp_writing = 0U;
}

uint8_t *camera_ai_input_acquire(const void *owner,
                                 uint16_t width,
                                 uint16_t height,
                                 uint32_t input_bytes)
{
    uint32_t logical_bytes = (uint32_t)width * height * 3U;

    if(!owner || !width || !height || width > CAMERA_AI_MAX_WIDTH ||
       height > CAMERA_AI_MAX_HEIGHT || input_bytes != logical_bytes ||
       input_bytes > CAMERA_AI_MAX_INPUT_BYTES ||
       g_owner || g_dvp_writing)
        return NULL;
    g_owner = owner;
    g_width = width;
    g_height = height;
    g_input_bytes = input_bytes;
    /* YUV DVP AI output contains only Y, not three RGB planes. */
    g_preview_input = camera_sensor_input_format() == CAMERA_INPUT_YUV422 ||
                      CAMERA_PREVIEW_ROTATE;
    g_rotate = CAMERA_PREVIEW_ROTATE;
    g_attached = 0U;
    g_state = CAMERA_AI_INPUT_DISABLED;
    g_sequence = 0U;
    memset(camera_ai_uncached(), 0, input_bytes + width);
    return camera_ai_uncached();
}

uint8_t *camera_ai_input_data(const void *owner)
{
    return owner && owner == g_owner ? camera_ai_uncached() : NULL;
}

uint8_t camera_ai_input_attach(const void *owner)
{
    if(!owner || owner != g_owner)
        return 0U;
    if(g_attached)
        return 1U;
    if(!g_preview_input)
        camera_stream_set_convert_hooks(camera_ai_convert_start,
                                        camera_ai_convert_finish, g_camera_ai_input);
    g_attached = 1U;
    g_sequence = 0U;
    __sync_synchronize();
    g_state = CAMERA_AI_INPUT_ARMED;
    return 1U;
}

void camera_ai_input_prepare_preview(const volatile uint16_t *pixels,
                                     uint16_t width, uint16_t height,
                                     uint32_t sequence)
{
    if(!g_owner || !g_attached || !g_preview_input || g_state != CAMERA_AI_INPUT_ARMED ||
       width != g_width || height != g_height || !sequence) return;
    /* Called in the main loop while the existing preview lease is held.
       KPU owns this separate immutable planar slot until completion. */
    if(!camera_ai_transform_rgb565(pixels, width, height, g_rotate,
                                   camera_ai_uncached())) return;
    g_sequence = sequence;
    __sync_synchronize();
    g_state = CAMERA_AI_INPUT_READY;
}

uint8_t camera_ai_input_submit_preview(const void *owner,
                                       const camera_preview_frame_t *frame)
{
    if(!owner || owner != g_owner || g_attached || !frame || !frame->sequence ||
       frame->width != g_width || frame->height != g_height ||
       (g_state != CAMERA_AI_INPUT_DISABLED && g_state != CAMERA_AI_INPUT_ARMED))
        return 0U;
    if(!camera_ai_transform_rgb565(frame->pixels, frame->width, frame->height,
                                  frame->rotate, camera_ai_uncached()))
        return 0U;
    g_rotate = frame->rotate;
    g_sequence = frame->sequence;
    __sync_synchronize();
    g_state = CAMERA_AI_INPUT_READY;
    return 1U;
}

uint8_t camera_ai_input_map_rect(const void *owner, int16_t *x, int16_t *y,
                                 int16_t *w, int16_t *h)
{
    return owner && owner == g_owner &&
        camera_ai_transform_rect(g_width, g_height, g_rotate, x, y, w, h);
}

uint8_t camera_ai_input_take(const void *owner, uint32_t *sequence)
{
    if(!owner || owner != g_owner || g_state != CAMERA_AI_INPUT_READY)
        return 0U;
    __sync_synchronize();
    if(sequence)
        *sequence = g_sequence;
    g_state = CAMERA_AI_INPUT_BUSY;
    return 1U;
}

void camera_ai_input_arm(const void *owner)
{
    if(!owner || owner != g_owner)
        return;
    camera_ai_input_cancel(owner);
    g_state = CAMERA_AI_INPUT_ARMED;
}

void camera_ai_input_cancel(const void *owner)
{
    if(!owner || owner != g_owner)
        return;
    /* Suppress publication. Only the paired finish callback retires DVP writes. */
    g_state = CAMERA_AI_INPUT_DISABLED;
    g_sequence = 0U;
    __sync_synchronize();
}

void camera_ai_input_release(const void *owner)
{
    if(!owner || owner != g_owner)
        return;
    camera_ai_input_cancel(owner);
    if(g_attached && !g_preview_input)
        camera_stream_clear_convert_hooks(g_camera_ai_input);
    g_owner = NULL;
    g_attached = 0U;
    g_width = 0U;
    g_height = 0U;
    g_input_bytes = 0U;
}
