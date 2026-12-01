#ifndef HK_APP_RUNTIME_PRIVATE_H
#define HK_APP_RUNTIME_PRIVATE_H

#include <stddef.h>
#include <stdint.h>

#include <hackylens/app/runtime.h>

#include "../core/hk_app.h"
#include "surface_private.h"

#ifdef __cplusplus
extern "C" {
#endif

#define HK_APP_RUNTIME_SLOT 1U
#define HK_APP_RUNTIME_TEARDOWN_BUDGET_US UINT64_C(100000)

typedef enum
{
    HK_APP_RUNTIME_INACTIVE = 0,
    HK_APP_RUNTIME_STARTING,
    HK_APP_RUNTIME_RUNNING,
    HK_APP_RUNTIME_STOPPING,
    HK_APP_RUNTIME_FAULTED,
} hk_app_runtime_state_t;

typedef enum
{
    HK_APP_STAGE_REUSABLE = 0,
    HK_APP_STAGE_STARTING,
    HK_APP_STAGE_RUNNING,
    HK_APP_STAGE_CLOSING,
    HK_APP_STAGE_STOPPING,
    HK_APP_STAGE_SCOPE_CLEANUP,
    HK_APP_STAGE_INVALIDATING,
} hk_app_runtime_stage_t;

/* Private compatibility names retained for focused lifecycle harnesses. */
typedef hk_app_event_t hk_app_runtime_event_t;
typedef hk_app_surface_t hk_app_runtime_surface_t;
typedef hk_app_wakeup_token_t hk_app_runtime_token_t;

/* Prepare binds integration resources before app.start. Cleanup also runs when
 * prepare fails, using the same deadline as all typed session retirements. */
typedef hk_result_t (*hk_app_runtime_prepare_fn)(
    void *user, const hk_app_t *descriptor);
typedef hk_result_t (*hk_app_runtime_cleanup_fn)(
    void *user, hk_deadline_t deadline);
typedef hk_result_t (*hk_app_runtime_claim_lights_fn)(
    void *user, const hk_lights_service_t *service,
    uint32_t channels, hk_lights_t *session);
typedef hk_result_t (*hk_app_runtime_claim_link_fn)(
    uint64_t features, hk_external_link_t *session);
typedef hk_result_t (*hk_app_runtime_deadline_after_fn)(
    void *user,
    uint64_t duration_us,
    hk_deadline_t *deadline);

typedef struct
{
    void *user;
    const hk_time_t *time;
    const hk_input_t *input;
    const hk_lights_service_t *lights;
    const hk_display_service_t *display;
    const hk_external_link_service_t *external_link;
    hk_app_runtime_prepare_fn prepare;
    hk_app_runtime_cleanup_fn cleanup;
    hk_app_runtime_claim_lights_fn claim_lights;
    hk_app_runtime_claim_link_fn claim_external_link;
    hk_app_runtime_deadline_after_fn deadline_after_us;
    hk_result_t (*now_us)(void *user, uint64_t *value);
} hk_app_runtime_ops_t;

typedef struct
{
    uint32_t operation;
    uint32_t value;
} hk_app_pending_wakeup_t;

typedef struct hk_app_runtime
{
    hk_app_runtime_ops_t ops;
    const hk_app_t *descriptor;
    hk_app_context_t context;
    hk_lights_t lights[3];
    hk_display_t display[2];
    hk_external_link_t external_link;
    hk_app_pending_wakeup_t pending_wakeups[HK_APP_MAX_PENDING_WAKEUPS];
    hk_display_rect_t invalidations[HK_APP_MAX_INVALIDATIONS];
    hk_deadline_t teardown_deadline;
    uint64_t event_sequence;
    uint64_t last_event_timestamp_us;
    hk_app_runtime_state_t state;
    hk_app_runtime_stage_t stage;
    hk_app_stop_reason_t stop_reason;
    hk_result_t first_error;
    uint64_t teardown_budget_us;
    uint32_t context_generation;
    uint32_t active_epoch;
    uint32_t last_wakeup_operation;
    uint8_t context_valid;
    uint8_t teardown_deadline_valid;
    uint8_t callback_active;
    uint8_t start_entered;
    uint8_t stop_called;
    uint8_t close_requested;
    uint8_t teardown_started;
    uint8_t invalidation_count;
    uint8_t full_invalidation;
    uint8_t retired;
} hk_app_runtime_t;

hk_result_t hk_app_runtime_init(
    hk_app_runtime_t *runtime,
    const hk_app_runtime_ops_t *ops,
    uint64_t teardown_budget_us);
hk_result_t hk_app_runtime_launch(
    hk_app_runtime_t *runtime,
    const hk_app_t *descriptor);
hk_result_t hk_app_runtime_stop(
    hk_app_runtime_t *runtime,
    hk_app_stop_reason_t reason);
hk_result_t hk_app_runtime_stop_with_result(
    hk_app_runtime_t *runtime,
    hk_app_stop_reason_t reason,
    hk_result_t result);
hk_result_t hk_app_runtime_event(
    hk_app_runtime_t *runtime,
    const hk_app_event_t *event);
/* The switch owns the Display transaction and completes any requested close. */
hk_result_t hk_app_runtime_render_callback(
    hk_app_runtime_t *runtime,
    hk_app_surface_t *surface);

hk_app_runtime_state_t hk_app_runtime_state(const hk_app_runtime_t *runtime);
hk_app_runtime_stage_t hk_app_runtime_stage(const hk_app_runtime_t *runtime);
hk_result_t hk_app_runtime_first_error(const hk_app_runtime_t *runtime);

hk_result_t hk_app_runtime_validate_wakeup_token(
    const hk_app_runtime_t *runtime,
    hk_app_wakeup_token_t token);
uint8_t hk_app_runtime_render_pending(const hk_app_runtime_t *runtime);
uint16_t hk_app_runtime_invalidations(
    const hk_app_runtime_t *runtime,
    const hk_display_rect_t **regions,
    uint8_t *full);
void hk_app_runtime_render_committed(hk_app_runtime_t *runtime);
hk_result_t hk_app_context_deferred_token(
    const hk_app_context_t *ctx,
    hk_app_runtime_token_t *token);
hk_result_t hk_app_runtime_validate_token(
    const hk_app_runtime_t *runtime,
    hk_app_runtime_token_t token);
hk_result_t hk_app_context_allow_work(const hk_app_context_t *ctx);

#ifdef __cplusplus
}
#endif

#endif
