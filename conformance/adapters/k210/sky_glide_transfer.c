/* Observe the bytes sent to the LCD, without producing or altering a scene. */
#include "../../../firmware/src/core/hk_binary.h"
#include <stdio.h>

typedef struct {
    uint32_t crc;
    uint16_t top, gate, score, phase, route;
} q03_sky_frame_t;

static q03_sky_frame_t q03_frames[350];
static unsigned q03_used, q03_pending, q03_errors;

void q03_sky_request(unsigned route)
{
    if(q03_pending || q03_used >= 350U)
    {
        ++q03_errors;
        return;
    }
    q03_pending = 1U;
    q03_frames[q03_used] = (q03_sky_frame_t){.top = 0xffff, .gate = 0xffff, .route = route};
}

static uint16_t q03_sky_pixel(const uint8_t *row, unsigned x)
{
    unsigned pos = 2U * ((LCD_W - 240U) / 2U + x);
    return ((uint16_t)row[pos] << 8U) | row[pos + 1U];
}

static void q03_sky_row(unsigned y, const uint8_t *row)
{
    if(!q03_pending)
        return;
    q03_sky_frame_t *f = &q03_frames[q03_used];
    f->crc = crc32_update(f->crc, row, LCD_W * 2U);
    if(y == 5U)
        f->score = q03_sky_pixel(row, 130U);
    if(y == 40U)
        for(unsigned x = 0; x < 240U; ++x)
            if(q03_sky_pixel(row, x) == 0x1453U)
            {
                f->gate = x;
                break;
            }
    if(y == 228U)
        f->phase = q03_sky_pixel(row, 14U);
    if(f->top == 0xffffU && q03_sky_pixel(row, 54U) == 0xffffU)
        f->top = y;
}

static void q03_sky_end(uint8_t success)
{
    if(!q03_pending)
        return;
    if(success)
        ++q03_used;
    else
        ++q03_errors;
    q03_pending = 0U;
}

void q03_sky_dump(int start)
{
    if(start < 0)
    {
        q03_used = q03_pending = q03_errors = 0U;
        puts("Q03SKY RESET");
        return;
    }
    for(unsigned i = (unsigned)start; i < q03_used && i < (unsigned)start + 16U; ++i)
    {
        const q03_sky_frame_t *f = &q03_frames[i];
        printf("Q03F %u %u %08x %u %u %04x %04x\r\n", i, (unsigned)f->route,
               (unsigned)f->crc, (unsigned)f->top, (unsigned)f->gate,
               (unsigned)f->score, (unsigned)f->phase);
    }
    printf("Q03SKY END %u %u %u %u %u\r\n", q03_used, q03_pending, q03_errors,
           (unsigned)LCD_W, (unsigned)LCD_H);
}
