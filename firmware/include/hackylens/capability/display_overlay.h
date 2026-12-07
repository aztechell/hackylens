#ifndef HACKYLENS_CAPABILITY_DISPLAY_OVERLAY_H
#define HACKYLENS_CAPABILITY_DISPLAY_OVERLAY_H

#include "display.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Overlay batch edits are single-level and scoped to the open batch.
 * Finishing with rollback restores the commands, clip and dirty regions. */
hk_result_t hk_display_overlay_edit_begin(const hk_display_t *handle);
hk_result_t hk_display_overlay_edit_finish(const hk_display_t *handle, uint8_t rollback);

/* Replace the staged overlay with a clear, or an empty batch if color is NULL.
 * An edit may replace the batch or append commands. */
hk_result_t hk_display_overlay_replace(const hk_display_t *handle, const uint16_t *color);

/* Present an overlay batch and keep it open with its commands and clip.
 * On success, has_commands reports whether the committed overlay is nonempty. */
hk_result_t hk_display_overlay_present(
    const hk_display_t *handle, hk_deadline_t deadline, const hk_cancel_t *cancel,
    uint8_t *has_commands);

#ifdef __cplusplus
}
#endif

#endif
