
#include <dvp.h>
#include <stdio.h>
#include "hal_time.h"
#include "../services/camera_ai_input.h"
#include "../services/camera_client.h"
#include "../services/frame_workspace.h"
#include "../services/resource_cleanup.h"

enum { Q03_DVP_SAMPLES = 16, Q03_DVP_PATTERN = 0x5AA5 };
static const uint8_t q03_dvp_owner;
static volatile uint16_t *volatile q03_dvp_tail;

static void q03_dvp_seed(void *context)
{
    (void)context;
    uint16_t *pixels = camera_stream_slot_uncached((uint8_t)g_capture_slot);
    q03_dvp_tail = pixels + frame_pool_camera_frame_bytes() / 2U - Q03_DVP_SAMPLES;
    for(unsigned i = 0; i < Q03_DVP_SAMPLES; ++i)
        q03_dvp_tail[i] = (uint16_t)(Q03_DVP_PATTERN + i);
    __sync_synchronize();
}

static unsigned q03_dvp_changed(void)
{
    unsigned changed = 0;
    for(unsigned i = 0; i < Q03_DVP_SAMPLES; ++i)
        changed += q03_dvp_tail[i] != (uint16_t)(Q03_DVP_PATTERN + i);
    return changed;
}

static hk_result_t q03_dvp_acquire(camera_preview_frame_t *frame)
{
    const uint64_t start = hal_time_us();
    hk_result_t result;
    do
    {
        result = camera_client_acquire(&q03_dvp_owner, frame);
    } while(result == HK_PENDING && hal_time_us() - start < 500000U);
    return result;
}

static uint8_t q03_dvp_active(void)
{
    const uint64_t start = hal_time_us();
    do
    {
        uint32_t status = hal_dvp_status();
        if(q03_dvp_tail && g_capture_slot >= 0 && (status & DVP_STS_DVP_EN) &&
           !(status & DVP_STS_FRAME_FINISH))
            return 1;
    } while(hal_time_us() - start < 500000U);
    return 0;
}

void q03_dvp_run(void)
{
    camera_preview_frame_t old = {0};
    camera_preview_frame_t next = {0};
    frame_workspace_borrow_t borrow = FRAME_WORKSPACE_BORROW_NONE;
    uint64_t start;
    int phase = 1;

    if(camera_client_open(&q03_dvp_owner) != HK_OK || q03_dvp_acquire(&old) != HK_OK)
        goto cleanup;
    camera_stream_pause();
    start = hal_time_us();
    while(g_capture_slot >= 0 && hal_time_us() - start < 500000U) {}
    if(g_capture_slot >= 0 || camera_client_release(&q03_dvp_owner, old.lease_id) != HK_OK)
        goto cleanup;
    phase++;
    q03_dvp_tail = NULL;
    camera_stream_set_convert_hooks(q03_dvp_seed, NULL, (void *)&q03_dvp_owner);
    camera_stream_resume();
    if(!q03_dvp_active())
        goto cleanup;
    phase++;

    const uint32_t before = hal_dvp_status();
    const uint32_t reserved_bytes = frame_pool_camera_frame_bytes();
    camera_stream_clear_convert_hooks((void *)&q03_dvp_owner);
    start = hal_time_us();
    camera_client_close(&q03_dvp_owner);
    const uint32_t stopped = hal_dvp_status();
    const uint8_t retained = frame_pool_camera_frame_bytes() == reserved_bytes;
    const hk_result_t blocked_claim = camera_client_open(&q03_dvp_owner);
    const hk_result_t closed_access = camera_client_get(&q03_dvp_owner, old.lease_id, &next);
    const uint8_t borrowed_early = frame_workspace_borrow(32U, &borrow);
    const unsigned changed_before_finish = q03_dvp_changed();
    printf("Q03DVP close before=%08X after=%08X retained=%u reopen=%d stale=%d arena=%u tail=%u\r\n",
           (unsigned)before, (unsigned)stopped, (unsigned)retained,
           (int)blocked_claim, (int)closed_access, (unsigned)borrowed_early, changed_before_finish);
    if(!(before & DVP_STS_DVP_EN) || (stopped & DVP_STS_FRAME_FINISH) ||
       !retained || blocked_claim != HK_ERR_BUSY || closed_access != HK_ERR_STALE_HANDLE || borrowed_early)
        goto cleanup;
    phase++;

    do
    {
        resource_cleanup_poll();
    } while(frame_pool_camera_frame_bytes() && hal_time_us() - start < 500000U);
    const unsigned changed_after_finish = q03_dvp_changed();
    printf("Q03DVP retire last=%08X elapsed_us=%u tail=%u\r\n", (unsigned)g_last_status,
           (unsigned)(hal_time_us() - start), changed_after_finish);
    if(!(g_last_status & DVP_STS_FRAME_FINISH) || frame_pool_camera_frame_bytes() ||
       changed_after_finish <= changed_before_finish || !frame_workspace_borrow(32U, &borrow))
        goto cleanup;
    phase++;

    /* Inspect the new owner's memory while the sensor provides more frame edges. */
    const uintptr_t workspace = (uintptr_t)hk_shared_buffer_uncached(borrow.data);
    if((uintptr_t)q03_dvp_tail < workspace ||
       (uintptr_t)(q03_dvp_tail + Q03_DVP_SAMPLES) - workspace > borrow.size)
        goto cleanup;
    for(unsigned i = 0; i < Q03_DVP_SAMPLES; ++i)
        q03_dvp_tail[i] = (uint16_t)(Q03_DVP_PATTERN + i);
    if(!hal_time_wait_us(100000U) || q03_dvp_changed() || !frame_workspace_release(&borrow))
        goto cleanup;
    puts("Q03DVP successor stable=1");
    phase++;

    if(camera_client_open(&q03_dvp_owner) != HK_OK || q03_dvp_acquire(&next) != HK_OK ||
       next.lease_id == old.lease_id || !next.sequence || next.width != old.width || next.height != old.height)
        goto cleanup;
    printf("Q03DVP resume size=%ux%u old=%u new=%u\r\n",
           (unsigned)next.width, (unsigned)next.height, (unsigned)old.lease_id, (unsigned)next.lease_id);
    phase = 0;

cleanup:
    camera_stream_clear_convert_hooks((void *)&q03_dvp_owner);
    camera_client_close(&q03_dvp_owner);
    if(borrow.generation)
        (void)frame_workspace_release(&borrow);
    printf("Q03DVP result=%d\r\n", phase);
}

enum { Q03_PLANAR_BYTES = 320 * 240, Q03_PLANAR_SAMPLES = 16 };
static const uint8_t q03_planar_old_owner;
static const uint8_t q03_planar_new_owner;

static volatile uint8_t *q03_planar_sample(volatile uint8_t *buffer, unsigned plane)
{
    return buffer + (plane + 1) * Q03_PLANAR_BYTES - 320 - Q03_PLANAR_SAMPLES;
}

static unsigned q03_planar_changed(volatile uint8_t *buffer, unsigned plane, unsigned value)
{
    volatile uint8_t *sample = q03_planar_sample(buffer, plane);
    unsigned changed = 0;
    for(unsigned i = 0; i < Q03_PLANAR_SAMPLES; i++)
        changed += sample[i] != (value ? value + i : 0);
    return changed;
}

static int q03_planar_trial(uint8_t close_stream)
{
    hal_dvp_regs_t regs;
    camera_preview_frame_t preview = {0};
    uint64_t start;
    uint32_t sequence = 0;
    int phase = 1;

    if(camera_client_open(&q03_dvp_owner) != HK_OK)
        goto cleanup;
    camera_stream_pause();
    start = hal_time_us();
    while(g_capture_slot >= 0 && hal_time_us() - start < 500000U) {}

    uint8_t *buffer = camera_ai_input_acquire(&q03_planar_old_owner, 320, 240, 3 * Q03_PLANAR_BYTES);
    if(g_capture_slot >= 0 || !buffer || !camera_ai_input_attach(&q03_planar_old_owner))
        goto cleanup;
    for(unsigned plane = 0; plane < 3; plane++)
        for(unsigned i = 0; i < Q03_PLANAR_SAMPLES; i++)
            q03_planar_sample(buffer, plane)[i] = (uint8_t)(0xA0 + i);
    phase++;

    camera_stream_resume();
    start = hal_time_us();
    do
    {
        hal_dvp_read_regs(&regs);
        if(g_capture_slot >= 0 && (regs.cfg & DVP_CFG_AI_OUTPUT_ENABLE) &&
           (regs.sts & DVP_STS_DVP_EN) && !(regs.sts & DVP_STS_FRAME_FINISH))
            break;
    } while(hal_time_us() - start < 500000U);
    if(hal_time_us() - start >= 500000U)
        goto cleanup;
    phase++;

    const unsigned active = regs.sts;
    const uint32_t finished_before = g_irq_finish_count;
    start = hal_time_us();
    if(close_stream)
        camera_client_close(&q03_dvp_owner);
    camera_ai_input_release(&q03_planar_old_owner);
    const uint8_t blocked = !camera_ai_input_acquire(&q03_planar_new_owner, 320, 240, 3 * Q03_PLANAR_BYTES);
    const uint8_t old_inaccessible = camera_ai_input_data(&q03_planar_old_owner) == NULL;
    hal_dvp_read_regs(&regs);
    unsigned before[3];
    for(unsigned plane = 0; plane < 3; plane++)
        before[plane] = q03_planar_changed(buffer, plane, 0xA0);
    printf("Q03PLANAR release closed=%u active=%08X after=%08X ai=%u blocked=%u old_inaccessible=%u samples=%u/%u/%u\r\n",
           (unsigned)close_stream, active, (unsigned)regs.sts, !!(regs.cfg & DVP_CFG_AI_OUTPUT_ENABLE),
           (unsigned)blocked, (unsigned)old_inaccessible, before[0], before[1], before[2]);
    if(!blocked || !old_inaccessible || !(regs.cfg & DVP_CFG_AI_OUTPUT_ENABLE) ||
       (regs.sts & DVP_STS_FRAME_FINISH))
        goto cleanup;
    phase++;

    do
    {
        resource_cleanup_poll();
        hal_dvp_read_regs(&regs);
    } while((regs.cfg & DVP_CFG_AI_OUTPUT_ENABLE) && hal_time_us() - start < 500000U);
    unsigned after[3];
    for(unsigned plane = 0; plane < 3; plane++)
        after[plane] = q03_planar_changed(buffer, plane, 0xA0);
    const uint8_t finished = close_stream ? (!frame_pool_camera_frame_bytes() &&
            (g_last_status & DVP_STS_FRAME_FINISH)) : g_irq_finish_count != finished_before;
    printf("Q03PLANAR finish closed=%u finish=%u elapsed_us=%u samples=%u/%u/%u\r\n",
           (unsigned)close_stream, (unsigned)finished, (unsigned)(hal_time_us() - start),
           after[0], after[1], after[2]);
    if(!finished || (regs.cfg & DVP_CFG_AI_OUTPUT_ENABLE) ||
       after[0] <= before[0] || after[1] <= before[1] || after[2] <= before[2])
        goto cleanup;
    phase++;

    if(camera_ai_input_acquire(&q03_planar_new_owner, 320, 240, 3 * Q03_PLANAR_BYTES) != buffer)
        goto cleanup;
    if(close_stream && camera_client_open(&q03_dvp_owner) != HK_OK)
        goto cleanup;
    const uint32_t count = g_captured_count;
    start = hal_time_us();
    while(g_captured_count - count < 2 && hal_time_us() - start < 500000U) {}
    if(g_captured_count - count < 2 || q03_planar_changed(buffer, 0, 0) ||
       q03_planar_changed(buffer, 1, 0) || q03_planar_changed(buffer, 2, 0) ||
       q03_dvp_acquire(&preview) != HK_OK ||
       camera_client_release(&q03_dvp_owner, preview.lease_id) != HK_OK ||
       !camera_ai_input_attach(&q03_planar_new_owner))
        goto cleanup;
    phase++;

    start = hal_time_us();
    while(!camera_ai_input_take(&q03_planar_new_owner, &sequence) && hal_time_us() - start < 500000U) {}
    if(!sequence || !preview.sequence)
        goto cleanup;
    printf("Q03PLANAR successor closed=%u capture=%u preview=%u\r\n",
           (unsigned)close_stream, (unsigned)sequence, (unsigned)preview.sequence);
    phase = 0;

cleanup:
    camera_ai_input_release(&q03_planar_old_owner);
    camera_ai_input_release(&q03_planar_new_owner);
    camera_client_close(&q03_dvp_owner);
    start = hal_time_us();
    while(!camera_stream_poll_retirement() && hal_time_us() - start < 500000U) {}
    printf("Q03PLANAR result closed=%u result=%d\r\n", (unsigned)close_stream, phase);
    return phase;
}

void q03_planar_run(void)
{
    int result = q03_planar_trial(0);
    if(!result)
        result = q03_planar_trial(1);
    printf("Q03PLANAR terminal=%d\r\n", result);
}
