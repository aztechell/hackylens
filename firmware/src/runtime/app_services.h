#ifndef HK_APP_SERVICES_H
#define HK_APP_SERVICES_H

#include "../app_runtime/runtime_private.h"

/* The SDK borrows the foreground runtime's authority only in a callback. */
static inline hk_result_t app_service_context(const hk_app_context_t *ctx,
                                              uint8_t starts_work)
{
    if(starts_work)
        return hk_app_context_allow_work(ctx);
    const char *id;
    uint32_t generation;
    return hk_app_context_identity(ctx, &id, &generation);
}

void app_camera_retire(void);
void app_data_retire(void);
hk_result_t app_audio_retire(hk_deadline_t deadline);

#endif
