/* Drive the production public Display and Time calls with a host LCD and
 * clock. Emit raw observations. The Python oracle owns the expectations. */
#define main display_contract_main
#include "k210_display_harness.c"
#undef main
#include <hackylens/capability/time.h>
#include "screenshot_source.h"

unsigned g_test_lock_depth, g_test_lock_calls, g_test_unlock_calls, g_test_lock_violations;
uint8_t hal_time_wait_us(uint64_t duration_us)
{
    s_now_us += duration_us;
    return 1U;
}

static const hk_deadline_t limit = {500000U};
static const hk_display_rect_t pixel = {0, 0, 1U, 1U};
static uint8_t before_panel[TEST_FRAME_BYTES], before_shadow[TEST_FRAME_BYTES];

static void observation(const char *label, int result)
{
    printf("%s %d %u %u %u %u %u %u\n", label, result, s_begin_calls, s_write_calls,
           s_end_calls, s_abort_calls, fixture_panel_pixel(0, 0),
           lcd_st7789_transport_shadow_pixel(0, 0));
}

static void contend(uint32_t plane, uint32_t peer)
{
    hk_display_t first = {0}, other = {0}, contender = {0};
    const hk_display_service_t *service = hk_display_service();
    fixture_reset();
    printf("order %u %u\n", plane, peer);
    observation("open", hk_display_open(service, plane, &first));
    observation("peer", hk_display_open(hk_display_service(), peer, &other));
    observation("begin", hk_display_begin_batch(&first));
    observation("stage", hk_display_fill_rect(&first, &pixel, 0xf800U));
    memcpy(before_panel, s_panel, sizeof(s_panel));
    memcpy(before_shadow, s_shadow, sizeof(s_shadow));
    hk_display_t copy = first;
    observation("duplicate", hk_display_open(service, plane, &contender));
    printf("denied_handle %u %u\n", contender.service != NULL, contender.plane);
    observation("copied", hk_display_fill_rect(&copy, &pixel, 0xffffU));
    observation("compete", hk_display_begin_batch(&other));
    observation("foreign_abort", hk_display_abort(&other));
    const screenshot_pixel_source_t *diag = screenshot_source_lcd_shadow();
    observation("screenshot", diag->pixel_at(diag->context, 0U, 0U));
    printf("changed %u %u\n", memcmp(before_panel, s_panel, sizeof(s_panel)) != 0,
           memcmp(before_shadow, s_shadow, sizeof(s_shadow)) != 0);
    observation("commit", hk_display_present(&first, limit, NULL));
    observation("release", hk_display_close(&first, limit));
    observation("reopen", hk_display_open(service, plane, &contender));
    observation("stale", hk_display_begin_batch(&first));
    observation("retry", hk_display_begin_batch(&other));
    observation("retry_fill", hk_display_fill_rect(&other, &pixel, 0x07e0U));
    observation("retry_commit", hk_display_present(&other, limit, NULL));
    observation("peer_release", hk_display_close(&other, limit));
    observation("last_release", hk_display_close(&contender, limit));
}

static void compatible(void)
{
    hk_display_t base = {0}, overlay = {0};
    hk_display_surface_t surface = {0};
    const screenshot_pixel_source_t *diag = screenshot_source_lcd_shadow();
    fixture_reset();
    observation("base", hk_display_open(hk_display_service(), HK_DISPLAY_PLANE_BASE, &base));
    observation("borrow", hk_display_surface_acquire(&base, &surface));
    if(!surface.pixels.data || surface.pixels.size_bytes < 2U)
        return;
    uint8_t *data = surface.pixels.data;
    data[0] = 0x12U;
    data[1] = 0x34U;
    observation("dirty", hk_display_mark_dirty(&base, &pixel));
    observation("overlay", hk_display_open(hk_display_service(), HK_DISPLAY_PLANE_OVERLAY, &overlay));
    observation("overlay_begin", hk_display_begin_batch(&overlay));
    observation("overlay_fill", hk_display_fill_rect(&overlay, &pixel, 0xffffU));
    observation("overlay_abort", hk_display_abort(&overlay));
    observation("read", diag->pixel_at(diag->context, 0, 0));
    printf("borrowed %u %u %u %u\n", surface.width, surface.height, data[0], data[1]);
    observation("publish", hk_display_present(&base, limit, NULL));
    observation("close_overlay", hk_display_close(&overlay, limit));
    observation("close_base", hk_display_close(&base, limit));
}

int main(void)
{
    contend(HK_DISPLAY_PLANE_BASE, HK_DISPLAY_PLANE_OVERLAY);
    contend(HK_DISPLAY_PLANE_OVERLAY, HK_DISPLAY_PLANE_BASE);
    compatible();
    const hk_time_t *a = hk_time_service(), *b = hk_time_service();
    uint64_t first = 0U, second = 0U, third = 0U;
    s_now_us = 101U;
    int x = hk_time_now_us(a, &first);
    s_now_us = 100U;
    int y = hk_time_now_us(b, &second);
    s_now_us = 102U;
    int z = hk_time_now_us(a, &third);
    printf("clock %u %d %llu %d %llu %d %llu %u\n", a == b, x, (unsigned long long)first,
           y, (unsigned long long)second, z, (unsigned long long)third, g_test_lock_violations);
    return 0;
}
