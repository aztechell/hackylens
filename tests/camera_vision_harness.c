#include <assert.h>
#include <stddef.h>
#include <hackylens/capability/time.h>

#include "camera_client.h"
#include "camera_vision_client.h"
#include "object_detect_detector.h"

static const char owner;
static uint64_t now_us;
static uint64_t poll_time_us;
static hk_result_t poll_result;
static unsigned submits;
static unsigned polls;
static unsigned closes;

const hk_time_t *hk_time_service(void)
{
    return NULL;
}

hk_result_t hk_time_now_us(const hk_time_t *handle, uint64_t *value)
{
    (void)handle;
    *value = now_us;
    return HK_OK;
}

hk_result_t hk_time_deadline_after_us(const hk_time_t *handle, uint64_t duration_us, hk_deadline_t *deadline)
{
    (void)handle;
    deadline->at_us = now_us + duration_us;
    return HK_OK;
}

uint8_t camera_client_is_open(const void *client)
{
    return client == &owner;
}

hk_result_t camera_client_get(const void *client, uint32_t lease_id, camera_preview_frame_t *frame)
{
    if(client != &owner || lease_id != 1U)
        return HK_ERR_STALE_HANDLE;
    *frame = (camera_preview_frame_t){.width = 320, .height = 240, .sequence = 9};
    return HK_OK;
}

uint8_t ai_model_package_name_valid(const char *name)
{
    return name && name[0];
}

ai_model_result_t object_detect_detector_load_preview_step(const char *package)
{
    assert(package && !package[0]);
    return AI_MODEL_RESULT_OK;
}

hk_result_t object_detect_detector_submit_preview(const camera_preview_frame_t *frame)
{
    assert(frame->sequence == 9U);
    submits++;
    return HK_OK;
}

hk_result_t object_detect_detector_poll_preview(void)
{
    polls++;
    now_us += poll_time_us;
    return poll_result;
}

void object_detect_detector_unload(void)
{
    closes++;
}

const object_detect_result_t *object_detect_detector_results(uint8_t *count)
{
    *count = 0U;
    return NULL;
}

static void open_detector(void)
{
    now_us = 100U;
    poll_time_us = 0U;
    poll_result = HK_OK;
    submits = polls = closes = 0U;
    assert(camera_vision_open_step(&owner, VISION_SOURCE_OBJECT_DETECT, "") == HK_OK);
}

int main(void)
{
    const vision_result_snapshot_t original = {.frame_id = 42U};
    vision_result_snapshot_t result = original;

    open_detector();
    assert(camera_vision_submit(&owner, 1U) == HK_OK);
    now_us = 2000100U;
    assert(camera_vision_poll(&owner, &result) == HK_ERR_DEADLINE_EXCEEDED);
    assert(polls == 0U && closes == 1U && result.frame_id == original.frame_id);

    open_detector();
    assert(camera_vision_submit(&owner, 1U) == HK_OK);
    now_us = 2000099U;
    poll_time_us = 1U;
    assert(camera_vision_poll(&owner, &result) == HK_ERR_DEADLINE_EXCEEDED);
    assert(polls == 1U && closes == 1U && result.frame_id == original.frame_id);

    open_detector();
    assert(camera_vision_submit_until(&owner, 1U, (hk_deadline_t){100U}) == HK_ERR_DEADLINE_EXCEEDED);
    assert(submits == 0U && closes == 0U);
    assert(camera_vision_submit_until(&owner, 1U, (hk_deadline_t){500U}) == HK_OK);
    now_us = 500U;
    assert(camera_vision_poll_until(&owner, &result, (hk_deadline_t){1000U}) == HK_ERR_DEADLINE_EXCEEDED);
    assert(submits == 1U && polls == 0U && closes == 1U && result.frame_id == original.frame_id);

    open_detector();
    assert(camera_vision_submit(&owner, 1U) == HK_OK);
    assert(camera_vision_poll_until(&owner, &result, (hk_deadline_t){100U}) == HK_ERR_DEADLINE_EXCEEDED);
    assert(polls == 0U && closes == 1U && result.frame_id == original.frame_id);

    open_detector();
    assert(camera_vision_submit(&owner, 1U) == HK_OK);
    poll_result = HK_PENDING;
    assert(camera_vision_poll_until(&owner, &result, (hk_deadline_t){200U}) == HK_PENDING);
    assert(result.frame_id == original.frame_id);
    now_us = 300U;
    poll_result = HK_OK;
    assert(camera_vision_poll_until(&owner, &result, (hk_deadline_t){400U}) == HK_OK);
    assert(polls == 2U && closes == 0U && result.frame_id == 9U);
    camera_vision_close(&owner);
}
