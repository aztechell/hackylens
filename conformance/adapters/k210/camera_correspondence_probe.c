/* Run within the production Object Gate application's callbacks. */
#ifndef Q03_CAMERA_COMPARE
#define Q03_CAMERA_COMPARE 0
#endif

static uint8_t q03_camera_probe;
static uint32_t q03_first_lease;
static uint32_t q03_pending;
static hk_app_camera_frame_t q03_model_frame;
static uint32_t q03_model_pending;
static uint32_t q03_inference_pending;

typedef enum
{
    Q03_MODEL_BAD_MANIFEST,
    Q03_MODEL_OPEN,
    Q03_MODEL_NOMINAL,
    Q03_MODEL_TIMEOUT,
    Q03_MODEL_REOPEN,
    Q03_MODEL_DETECT,
} q03_model_phase_t;

static q03_model_phase_t q03_model_phase;
static uint8_t q03_bad_manifest;
static uint8_t q03_manifest_reads;
static volatile uint8_t q03_drop_completion;
static volatile uint8_t q03_dropped_slot;
static volatile uint8_t q03_completion_interrupts;
static uint8_t q03_reset_attempts;
static uint8_t q03_clock_stops;
static uint8_t q03_resets;
static uint8_t q03_retired;
static uint8_t q03_retired_before_reset;

static void q03_camera_arm_faults(void)
{
    q03_manifest_reads = 0U;
    q03_completion_interrupts = 0U;
    q03_dropped_slot = 0U;
    q03_reset_attempts = 0U;
    q03_clock_stops = 0U;
    q03_resets = 0U;
    q03_retired = 0U;
    q03_retired_before_reset = 0U;
    q03_bad_manifest = 1U;
    q03_drop_completion = Q03_CAMERA_COMPARE ? 2U : 1U;
}

static void q03_camera_report_faults(void)
{
    if(q03_clock_stops)
    {
        printf("Q03CAMFAULTS %u %u %u %u %u %u %u\r\n", q03_manifest_reads,
               q03_completion_interrupts, q03_reset_attempts, q03_resets, q03_retired,
               q03_retired_before_reset, q03_clock_stops);
        return;
    }
    printf("Q03CAMFAULTS %u %u %u %u %u %u\r\n", q03_manifest_reads,
           q03_completion_interrupts, q03_reset_attempts, q03_resets, q03_retired, q03_retired_before_reset);
}

void q03_camera_fault_manifest(const char *path, uint8_t *raw)
{
    if(q03_bad_manifest && strcmp(path, "/hackylens.kmodels/object20/manifest.hkai") == 0)
    {
        q03_bad_manifest = 0U;
        q03_manifest_reads++;
        raw[4] ^= 0x80U;
    }
}

uint8_t q03_camera_drop_kpu_completion(uint8_t running_slot)
{
    if(!q03_drop_completion || !running_slot)
        return 0U;
    if(--q03_drop_completion)
        return 0U;
    q03_dropped_slot = running_slot;
    q03_completion_interrupts++;
    return 1U;
}

void q03_camera_kpu_clock_stopped(uint8_t slot)
{
    if(q03_dropped_slot == slot + 1U)
        q03_clock_stops++;
}

void q03_camera_kpu_reset_attempt(uint8_t slot)
{
    if(q03_dropped_slot == slot + 1U)
        q03_reset_attempts++;
}

void q03_camera_kpu_reset(uint8_t slot)
{
    if(q03_dropped_slot == slot + 1U)
        q03_resets++;
}

void q03_camera_kpu_unloaded(uint8_t slot)
{
    if(q03_dropped_slot != slot + 1U)
        return;
    q03_retired++;
    if(!q03_resets)
        q03_retired_before_reset++;
    q03_dropped_slot = 0U;
}

static void q03_camera_result(const char *name, hk_result_t result)
{
    printf("Q03CAM %s %ld\r\n", name, (long)result);
}

static hk_result_t q03_camera_finish(const hk_app_context_t *ctx, uint32_t lease)
{
    q03_camera_result("release_retry", hk_app_camera_release(ctx, lease));
    q03_camera_result("close", hk_app_camera_close(ctx));
    q03_camera_result("closed_after", hk_app_camera_acquire(ctx, &q03_model_frame));
    printf("Q03CAM MODEL_PENDING %" PRIu32 "\r\n", q03_model_pending);
    printf("Q03CAM INFERENCE_PENDING %" PRIu32 "\r\n", q03_inference_pending);
    printf("Q03CAM PENDING %" PRIu32 "\r\n", q03_pending);
    return hk_app_context_request_close(ctx);
}

static hk_result_t q03_camera_model_tick(const hk_app_context_t *ctx)
{
    vision_result_snapshot_t snapshot;
    const uint32_t lease = q03_model_frame.lease;
    hk_result_t result;

    if(q03_model_phase == Q03_MODEL_BAD_MANIFEST)
    {
        result = hk_app_camera_model_open_step(ctx, VISION_SOURCE_OBJECT_DETECT, "object20");
        if(result == HK_PENDING)
            return HK_OK;
        q03_camera_result("model_incompatible", result);
        if(result != HK_ERR_VERSION_INCOMPATIBLE)
            return HK_ERR_INTERNAL;
        q03_model_phase = Q03_MODEL_OPEN;
        return HK_OK;
    }

    if(q03_model_phase == Q03_MODEL_OPEN)
    {
        result = hk_app_camera_model_open_step(ctx, VISION_SOURCE_OBJECT_DETECT, "object20");
        if(result == HK_PENDING)
        {
            if(q03_model_pending++ == 0U)
                q03_camera_result("model_changed_pending", hk_app_camera_model_open_step(
                    ctx, VISION_SOURCE_OBJECT_DETECT, "q03-missing-camera"));
            return HK_OK;
        }
        q03_camera_result("model_open", result);
        if(result != HK_OK)
            return result;
        q03_camera_result("model_duplicate_ready", hk_app_camera_model_open_step(
            ctx, VISION_SOURCE_OBJECT_DETECT, "object20"));
        q03_camera_result("detect_stale", hk_app_camera_detect_begin(ctx, q03_first_lease));
        result = hk_app_camera_detect_begin(ctx, lease);
        q03_camera_result("detect_begin", result);
        if(result != HK_OK)
            return result;
        q03_camera_result("detect_running_busy", hk_app_camera_detect_begin(ctx, lease));
        q03_camera_result("detect_release_busy", hk_app_camera_release(ctx, lease));
        q03_model_phase = Q03_CAMERA_COMPARE ? Q03_MODEL_NOMINAL : Q03_MODEL_TIMEOUT;
        return HK_OK;
    }

    if(q03_model_phase == Q03_MODEL_REOPEN)
    {
        result = hk_app_camera_model_open_step(ctx, VISION_SOURCE_OBJECT_DETECT, "object20");
        if(result == HK_PENDING || result == HK_ERR_BUSY)
            return HK_OK;
        q03_camera_result("model_reopen", result);
        if(Q03_CAMERA_COMPARE && result == HK_ERR_IO)
        {
            const hk_color_rect_t one = {0U, 0U, 1U, 1U};
            const hk_color_threshold_t all = {0U, 31U, 0U, 63U, 0U, 31U};
            hk_color_blob_t pixel = {0};
            q03_camera_result("quarantine_camera", hk_app_camera_find_color(ctx, lease, &one, &all, 1U, &pixel));
            return q03_camera_finish(ctx, lease);
        }
        if(result != HK_OK)
            return result;
        result = hk_app_camera_detect_begin(ctx, lease);
        q03_camera_result("detect_retry_begin", result);
        if(result == HK_OK)
            q03_model_phase = Q03_MODEL_DETECT;
        return result;
    }

    result = hk_app_camera_detect_poll(ctx, &snapshot);
    if(result == HK_PENDING)
    {
        q03_inference_pending++;
        return HK_OK;
    }
    if(q03_model_phase == Q03_MODEL_TIMEOUT)
    {
        q03_camera_result("detect_timeout", result);
        if(result != HK_ERR_DEADLINE_EXCEEDED)
            return HK_ERR_INTERNAL;
        q03_camera_result("model_reopen_busy", hk_app_camera_model_open_step(
            ctx, VISION_SOURCE_OBJECT_DETECT, "object20"));
        q03_model_phase = Q03_MODEL_REOPEN;
        return HK_OK;
    }
    const uint8_t retry = Q03_CAMERA_COMPARE && q03_model_phase == Q03_MODEL_DETECT;
    q03_camera_result(retry ? "detect_retry" : "detect", result);
    if(result != HK_OK)
        return result;
    printf("Q03CAM %s %" PRIu32 " %u %u %u %u\r\n", retry ? "SNAPSHOT_RETRY" : "SNAPSHOT",
           snapshot.frame_id, (unsigned)snapshot.source, snapshot.width, snapshot.height, snapshot.count);
    if(q03_model_phase == Q03_MODEL_NOMINAL)
    {
        result = hk_app_camera_detect_begin(ctx, lease);
        if(result == HK_OK)
            q03_model_phase = Q03_MODEL_TIMEOUT;
        return result;
    }
    q03_camera_result("model_close", hk_app_camera_model_close(ctx));
    q03_camera_result("detect_closed", hk_app_camera_detect_begin(ctx, lease));
    return q03_camera_finish(ctx, lease);
}

static hk_result_t q03_camera_tick(const hk_app_context_t *ctx)
{
    if(q03_model_frame.lease)
        return q03_camera_model_tick(ctx);

    hk_app_camera_frame_t frame;
    hk_result_t result = hk_app_camera_acquire(ctx, &frame);
    if(result == HK_PENDING)
    {
        q03_pending++;
        return HK_OK;
    }
    q03_camera_result(q03_first_lease ? "acquire_retry" : "acquire", result);
    if(result != HK_OK)
        return result;

    printf("Q03CAM FRAME %u %u %" PRIu32 " %" PRIu32 "\r\n",
           frame.width, frame.height, frame.sequence, frame.lease);
    if(q03_first_lease)
    {
        q03_camera_result("release_stale_during_retry", hk_app_camera_release(ctx, q03_first_lease));
        q03_camera_result("detect_unopened", hk_app_camera_detect_begin(ctx, frame.lease));
        q03_camera_result("model_invalid", hk_app_camera_model_open_step(
            ctx, VISION_SOURCE_OBJECT_DETECT, "bad/name"));
        q03_camera_result("model_missing", hk_app_camera_model_open_step(
            ctx, VISION_SOURCE_OBJECT_DETECT, "q03-missing-camera"));
        q03_model_frame = frame;
        return HK_OK;
    }

    const hk_color_threshold_t full = {0U, 31U, 0U, 63U, 0U, 31U};
    const hk_color_threshold_t inverted = {31U, 0U, 0U, 63U, 0U, 31U};
    const hk_color_rect_t endpoint = {frame.width - 1U, frame.height - 1U, 1U, 1U};
    const hk_color_rect_t outside = {frame.width, frame.height - 1U, 1U, 1U};
    hk_app_camera_frame_t second;
    hk_color_blob_t blob = {0};

    q03_camera_result("held_acquire", hk_app_camera_acquire(ctx, &second));
    q03_camera_result("detector_unsupported", hk_app_camera_model_open_step(ctx, VISION_SOURCE_QR, NULL));
    result = hk_app_camera_find_color(ctx, frame.lease, &endpoint, &full, 1U, &blob);
    q03_camera_result("color_endpoint", result);
    if(result == HK_OK)
        printf("Q03CAM BLOB %u %u %u %u %" PRIu32 "\r\n", blob.bounds.x, blob.bounds.y,
               blob.bounds.width, blob.bounds.height, blob.pixels);
    result = hk_app_camera_find_color(ctx, frame.lease, &endpoint, &full, 2U, &blob);
    q03_camera_result("color_empty", result == HK_OK && !blob.pixels ? 2 : result);
    q03_camera_result("color_inverted", hk_app_camera_find_color(ctx, frame.lease, &endpoint, &inverted, 1U, &blob));
    q03_camera_result("color_zero_minimum", hk_app_camera_find_color(ctx, frame.lease, &endpoint, &full, 0U, &blob));
    q03_camera_result("color_outside", hk_app_camera_find_color(ctx, frame.lease, &outside, &full, 1U, &blob));
    q03_camera_result("present_outside", hk_app_camera_present(ctx, frame.lease, &outside, 0U));
    q03_camera_result("present_endpoint", hk_app_camera_present(ctx, frame.lease, &endpoint, UINT16_MAX));
    q03_camera_result("release", hk_app_camera_release(ctx, frame.lease));
    q03_camera_result("release_stale", hk_app_camera_release(ctx, frame.lease));
    q03_camera_result("present_stale", hk_app_camera_present(ctx, frame.lease, &endpoint, UINT16_MAX));
    q03_first_lease = frame.lease;
    return HK_OK;
}
