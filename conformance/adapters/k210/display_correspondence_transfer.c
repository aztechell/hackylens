/* Staged in the K210 Display provider to observe completed panel transfers. */
#include <stdio.h>
#include "../../../firmware/src/core/hk_binary.h"

typedef struct
{
    uint32_t crc;
    uint16_t samples[sizeof(q03_display_points) / sizeof(q03_display_points[0])];
} q03_display_frame_t;

static q03_display_frame_t q03_display_pending;
static q03_display_frame_t q03_display_completed;
static unsigned q03_display_transfers;
static uint8_t q03_display_unrecorded;

static void q03_display_row(uint16_t y, const uint8_t *payload)
{
    q03_display_pending.crc = crc32_update(q03_display_pending.crc, payload, LCD_W * 2U);
    for(unsigned i = 0; i < sizeof(q03_display_points) / sizeof(q03_display_points[0]); ++i)
    {
        int x = q03_display_points[i][0];
        int point_y = q03_display_points[i][1];
        if(x < 0)
            x += LCD_W;
        if(point_y < 0)
            point_y += LCD_H;
        if(point_y == y)
            q03_display_pending.samples[i] = ((uint16_t)payload[2U * x] << 8U) | payload[2U * x + 1U];
    }
}

void q03_display_sample(void)
{
    printf("Q03DSPCRC %u %u %08x", (unsigned)LCD_W, (unsigned)LCD_H, (unsigned)q03_display_completed.crc);
    for(unsigned i = 0; i < sizeof(q03_display_points) / sizeof(q03_display_points[0]); ++i)
        printf(" %04x", (unsigned)q03_display_completed.samples[i]);
    printf(" transfers=%u pending=%u\r\n", q03_display_transfers, (unsigned)q03_display_unrecorded);
}
