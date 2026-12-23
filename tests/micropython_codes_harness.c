#include <assert.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <hackylens/capability/time.h>
#include "apriltag.h"
#include "common/pnm.h"
#include "tag36h11.h"
#include "../firmware/src/adapters/micropython/micropython_camera_codes.h"
#include "../firmware/src/apps/apriltag/apriltag_distance.h"
#include "../firmware/src/services/apriltag_decoder.h"
#include "../firmware/src/services/camera_client.h"
#include "../firmware/src/services/camera_code_client.h"
#include "../firmware/src/services/camera_code_decoder.h"
#include "../firmware/src/services/core1_executor.h"
#include "../firmware/src/services/resource_cleanup.h"
#include "qr_fixture.h"

static const char owner;
static uint16_t pixels[320U * 240U];
static uint8_t rotate;
static uint32_t copy_count;
static uint32_t local_pass_count;
static core1_executor_job_fn worker_job;
static void *worker_context;
static uint32_t worker_ticket;
static uint32_t worker_finished;

/* The firmware build discards the bundled library's unused PNM file reader. */
pnm_t *pnm_create_from_file(const char *path) { (void)path; abort(); }
void pnm_destroy(pnm_t *image) { (void)image; abort(); }

void *hk_shared_buffer_uncached(void *data) { return data; }
const hk_time_t *hk_time_service(void) { return NULL; }
hk_result_t hk_time_now_us(const hk_time_t *service, uint64_t *now)
{
    (void)service;
    *now = 0U;
    return HK_OK;
}

hk_result_t hk_time_deadline_after_us(const hk_time_t *service, uint64_t duration,
                                     hk_deadline_t *deadline)
{
    (void)service;
    deadline->at_us = duration;
    return HK_OK;
}

uint8_t core1_executor_init(void) { return 1U; }
uint8_t core1_executor_idle(void) { return worker_job == NULL; }
uint8_t core1_executor_complete(uint32_t ticket) { return ticket <= worker_finished; }

uint32_t core1_executor_submit(core1_executor_job_fn job, void *context)
{
    if(worker_job)
        return 0U;
    worker_job = job;
    worker_context = context;
    return ++worker_ticket;
}

static void finish_worker(void)
{
    assert(worker_job);
    worker_job(worker_context);
    worker_job = NULL;
    worker_finished = worker_ticket;
}

hk_result_t camera_client_get(const void *client, uint32_t lease,
                              camera_preview_frame_t *frame)
{
    assert(client == &owner);
    if(lease != 7U)
        return HK_ERR_STALE_HANDLE;
    *frame = (camera_preview_frame_t){pixels, 320U, 240U, rotate, lease, 13U};
    copy_count++;
    return HK_OK;
}

micropython_binding_result_t micropython_binding_call(
    micropython_binding_op_t operation, const uint32_t arguments[6],
    const uint8_t *input, size_t input_length,
    uint8_t *output, size_t output_capacity, size_t *output_length)
{
    camera_code_frame_t frame;
    uint8_t *qr_image;
    assert(operation == MICROPYTHON_BINDING_OP_CAMERA_CODE_FRAME);
    assert(input && input_length == sizeof(qr_image) && output_capacity == sizeof(frame));
    memcpy(&qr_image, input, sizeof(qr_image));
    assert((qr_image != NULL) == (arguments[1] == VISION_SOURCE_QR));
    if(arguments[1] == VISION_SOURCE_QR && arguments[2] == 2U)
        local_pass_count++;
    *output_length = 0U;
    hk_result_t result = camera_code_stage(
        &owner, arguments[0], (vision_source_t)arguments[1], arguments[2], qr_image, &frame);
    if(result == HK_ERR_STALE_HANDLE)
        return MICROPYTHON_BINDING_ERROR_NOT_ACTIVE;
    assert(result == HK_OK);
    memcpy(output, &frame, sizeof(frame));
    *output_length = sizeof(frame);
    return MICROPYTHON_BINDING_OK;
}

static void draw_tag(uint32_t id, int left, int top, int edge)
{
    apriltag_family_t *family = tag36h11_create();
    image_u8_t *image = apriltag_to_image(family, id);
    memset(pixels, 0xff, sizeof(pixels));
    for(int y = 0; y < edge; y++)
        for(int x = 0; x < edge; x++)
            if(!image->buf[(1 + y * 8 / edge) * image->stride + 1 + x * 8 / edge])
                pixels[(top + y) * 320 + left + x] = 0U;
    image_u8_destroy(image);
    tag36h11_destroy(family);
}

static void draw_uneven_qr(void)
{
    draw_qr_fixture(pixels, 320U, 240U, 0U);
    for(unsigned y = 0U; y < 240U; y++)
    {
        for(unsigned x = 0U; x < 320U; x++)
        {
            unsigned gray = x * 180U / 320U;
            if(pixels[y * 320U + x])
                gray += 68U;
            pixels[y * 320U + x] =
                (uint16_t)(((gray >> 3U) << 11U) |
                           ((gray >> 2U) << 5U) | (gray >> 3U));
        }
    }
}

/* A 3 px/module code sheared in both axes. Center-only extraction finds
 * the grid but fails error correction on this raster. */
static void draw_sheared_qr(void)
{
    for(int y = 0; y < 240; y++)
    {
        for(int x = 0; x < 320; x++)
        {
            int u = 16 * (x - 88) - 3 * (y - 48);
            int v = 16 * (y - 48) - 3 * (x - 88);
            unsigned black = u >= 0 && v >= 0 && u < 21 * 48 && v < 21 * 48 &&
                (qr_fixture_rows[v / 48] & (1U << (u / 48)));
            pixels[y * 320 + x] = black ? 0U : UINT16_MAX;
        }
    }
}

static void assert_rotation(vision_result_item_t original, vision_result_item_t rotated)
{
    assert(rotated.x0 == 240U - original.y1 && rotated.y0 == original.x0);
    assert(rotated.x1 == 240U - original.y0 && rotated.y1 == original.x1);
}

static void assert_native_scan(vision_source_t source, const vision_result_snapshot_t *python)
{
    vision_result_snapshot_t native;
    assert(camera_code_client_begin(&owner, 7U, source) == HK_OK);
    assert(camera_code_client_holds(&owner, 7U));
    assert(camera_code_client_poll(&owner, &native) == HK_PENDING);
    hk_result_t result;
    do
    {
        finish_worker();
        result = camera_code_client_poll(&owner, &native);
    } while(result == HK_PENDING);
    assert(result == HK_OK && !camera_code_client_holds(&owner, 7U));
    assert(native.source == python->source && native.frame_id == python->frame_id);
    assert(native.width == python->width && native.height == python->height);
    assert(native.count == python->count && native.qr_length == python->qr_length);
    assert(memcmp(native.items, python->items, native.count * sizeof(native.items[0])) == 0);
    assert(memcmp(native.qr_payload, python->qr_payload, native.qr_length) == 0);

    /* Close while an executor job is pending, then let cleanup join it. */
    assert(camera_code_client_begin(&owner, 7U, source) == HK_OK);
    camera_code_client_close(&owner);
    assert(!camera_code_client_holds(&owner, 7U));
    assert(camera_code_client_begin(&owner, 7U, source) == HK_ERR_BUSY);
    finish_worker();
    resource_cleanup_poll();
    finish_worker();
    resource_cleanup_poll();
}

int main(void)
{
    vision_result_snapshot_t result;
    assert(micropython_camera_codes_scan(6U, VISION_SOURCE_QR, &result) ==
           MICROPYTHON_BINDING_ERROR_NOT_ACTIVE);
    assert(copy_count == 0U);
    draw_qr_fixture(pixels, 320U, 240U, 0U);
    pack_qr_fixture_dvp(pixels, 320U * 240U);
    assert(micropython_camera_codes_scan(7U, VISION_SOURCE_QR, &result) ==
           MICROPYTHON_BINDING_OK);
    assert(result.source == VISION_SOURCE_QR && result.frame_id == 13U);
    assert(result.count == 1U && result.width == 320U && result.height == 240U);
    assert(result.qr_length == 2U && memcmp(result.qr_payload, "HL", 2U) == 0);
    vision_result_item_t original = result.items[0];

    rotate = 1U;
    draw_qr_fixture(pixels, 320U, 240U, 1U);
    pack_qr_fixture_dvp(pixels, 320U * 240U);
    assert(micropython_camera_codes_scan(7U, VISION_SOURCE_QR, &result) ==
           MICROPYTHON_BINDING_OK);
    assert(copy_count == 3U && result.width == 240U && result.height == 320U);
    assert(result.count == 1U && result.qr_length == 2U);
    assert(memcmp(result.qr_payload, "HL", 2U) == 0);
    assert_rotation(original, result.items[0]);

    draw_uneven_qr();
    pack_qr_fixture_dvp(pixels, 320U * 240U);
    assert(micropython_camera_codes_scan(7U, VISION_SOURCE_QR, &result) ==
           MICROPYTHON_BINDING_OK);
    assert(local_pass_count == 1U);
    assert(result.count == 1U && result.qr_length == 2U);
    assert(memcmp(result.qr_payload, "HL", 2U) == 0);

    draw_sheared_qr();
    pack_qr_fixture_dvp(pixels, 320U * 240U);
    unsigned before = copy_count;
    assert(micropython_camera_codes_scan(7U, VISION_SOURCE_QR, &result) ==
           MICROPYTHON_BINDING_OK);
    assert(copy_count == before + 1U);
    assert(result.count == 1U && result.qr_length == 2U);
    assert(memcmp(result.qr_payload, "HL", 2U) == 0);

    draw_tag(42U, 100, 60, 96);
    pack_qr_fixture_dvp(pixels, 320U * 240U);
    rotate = 0U;
    assert(micropython_camera_codes_scan(7U, VISION_SOURCE_APRILTAG, &result) ==
           MICROPYTHON_BINDING_OK);
    assert(result.count == 1U && result.items[0].id == 42U && result.items[0].flags == 0U);
    assert(result.frame_id == 13U && result.source == VISION_SOURCE_APRILTAG && !result.qr_length);
    original = result.items[0];
    rotate = 1U;
    assert(micropython_camera_codes_scan(7U, VISION_SOURCE_APRILTAG, &result) ==
           MICROPYTHON_BINDING_OK);
    assert_rotation(original, result.items[0]);
    assert_native_scan(VISION_SOURCE_APRILTAG, &result);
    micropython_camera_codes_cleanup();

    draw_uneven_qr();
    pack_qr_fixture_dvp(pixels, 320U * 240U);
    assert(micropython_camera_codes_scan(7U, VISION_SOURCE_QR, &result) ==
           MICROPYTHON_BINDING_OK);
    assert_native_scan(VISION_SOURCE_QR, &result);
    draw_tag(42U, 100, 60, 96);
    pack_qr_fixture_dvp(pixels, 320U * 240U);

    apriltag_decoder_t decoder = {0};
    apriltag_result_t tags[APRILTAG_RESULT_MAX];
    assert(apriltag_decoder_open(&decoder));
    apriltag_decoder_fill(pixels, 320U, 240U, NULL);
    assert(apriltag_decoder_scan(&decoder, 320U, 240U, 1U, NULL, tags) == 1U);
    assert(tags[0].id == 42U);
    for(uint8_t i = 0U; i < VISION_APRILTAG_CORNER_COUNT; i++)
    {
        const int16_t *point = tags[0].pixel_corners.xy[i];
        assert(point[0] > 98 * 16 && point[0] < 198 * 16);
        assert(point[1] > 58 * 16 && point[1] < 158 * 16);
        assert(fabsf(point[0] - tags[0].corners[i][0] * 32.0f) <= 0.51f);
        assert(fabsf(point[1] - tags[0].corners[i][1] * 32.0f) <= 0.51f);
    }
    apriltag_vector_t pose;
    assert(apriltag_distance_pose(tags[0].corners, 60U, 120.0f, 0U, &pose));
    /* An eight-module black edge is 48 detector pixels at this scale. */
    assert(fabsf(pose.z - 150.0f) < 5.0f);

    /* Native detail recovers a 16 px tag from an off-center odd-aligned
     * crop and maps the same corners to capture and calibration coordinates. */
    draw_tag(42U, 201, 157, 16);
    pack_qr_fixture_dvp(pixels, 320U * 240U);
    const apriltag_scan_region_t region = {179U, 131U, 64U, 64U, 1U};
    apriltag_decoder_fill(pixels, 320U, 240U, &region);
    assert(apriltag_decoder_scan(&decoder, 320U, 240U, 1U, &region, tags) == 1U);
    assert(tags[0].id == 42U && tags[0].native_resolution);
    assert(abs(tags[0].center_x - 209) <= 1 && abs(tags[0].center_y - 165) <= 1);
    for(uint8_t i = 0U; i < VISION_APRILTAG_CORNER_COUNT; i++)
    {
        const int16_t *point = tags[0].pixel_corners.xy[i];
        assert(point[0] > 199 * 16 && point[0] < 219 * 16);
        assert(point[1] > 155 * 16 && point[1] < 175 * 16);
        assert(fabsf(point[0] - tags[0].corners[i][0] * 32.0f) <= 0.51f);
        assert(fabsf(point[1] - tags[0].corners[i][1] * 32.0f) <= 0.51f);
    }
    assert(apriltag_distance_pose(tags[0].corners, 100U, 154.0f, 1U, &pose));
    assert(fabsf(pose.z - 1925.0f) < 125.0f);
    apriltag_decoder_close(&decoder);

    memset(pixels, 0xff, sizeof(pixels));
    assert(micropython_camera_codes_scan(7U, VISION_SOURCE_APRILTAG, &result) ==
           MICROPYTHON_BINDING_OK);
    assert(!result.count);
    micropython_camera_codes_cleanup();
    puts("MICROPYTHON_CODES_OK");
    return 0;
}
