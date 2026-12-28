#ifndef HK_CAMERA_AI_INPUT_H
#define HK_CAMERA_AI_INPUT_H

#include <stdint.h>

#include "camera_frame.h"

/*
 * One camera/KPU application is active at a time. This shared planar RGB888
 * slot avoids permanently reserving a separate 230 KiB DVP input in every
 * feature module. A direct conversion retains the slot until DVP completion,
 * including after cancellation or release of the software owner.
 */
uint8_t *camera_ai_input_acquire(const void *owner,
                                 uint16_t width,
                                 uint16_t height,
                                 uint32_t input_bytes);
uint8_t *camera_ai_input_data(const void *owner);
uint8_t camera_ai_input_attach(const void *owner);
uint8_t camera_ai_input_take(const void *owner, uint32_t *sequence);
void camera_ai_input_prepare_preview(const volatile uint16_t *pixels,
                                     uint16_t width, uint16_t height,
                                     uint32_t sequence);
/* Convert an explicitly leased frame for a client without DVP AI hooks.
 * The camera lease can be released after conversion. */
uint8_t camera_ai_input_submit_preview(const void *owner,
                                       const camera_preview_frame_t *frame);
uint8_t camera_ai_input_map_rect(const void *owner, int16_t *x, int16_t *y,
                                 int16_t *w, int16_t *h);
void camera_ai_input_arm(const void *owner);
void camera_ai_input_cancel(const void *owner);
void camera_ai_input_release(const void *owner);

#endif
