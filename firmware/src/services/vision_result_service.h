#ifndef HK_VISION_RESULT_SERVICE_H
#define HK_VISION_RESULT_SERVICE_H

#include <hackylens/capability/vision.h>

#define VISION_APRILTAG_CORNER_COUNT 4U
#define VISION_APRILTAG_SUBPIXEL_SCALE 16U

typedef struct
{
    int16_t xy[VISION_APRILTAG_CORNER_COUNT][2];
} vision_apriltag_corners_t;

typedef struct
{
    uint16_t id;
    vision_apriltag_corners_t corners;
} vision_apriltag_item_t;

typedef struct
{
    uint32_t frame_id;
    uint8_t source;
    uint8_t count;
    uint16_t width;
    uint16_t height;
    vision_apriltag_item_t items[VISION_RESULT_MAX_ITEMS];
} vision_apriltag_snapshot_t;

/* Convert a half-open sensor rectangle to logical camera coordinates. */
vision_result_item_t vision_result_block(uint16_t id, uint8_t flags, uint16_t confidence,
                                         uint16_t x0, uint16_t y0, uint16_t x1, uint16_t y1,
                                         uint16_t sensor_height, uint8_t rotate);
void vision_result_publish(vision_source_t source, uint16_t width, uint16_t height,
                           const vision_result_item_t *items, uint8_t count);
/* Core 0 only. Publish one set of ordered corners per block, in 1/16 pixels. */
void vision_result_publish_apriltag(uint16_t width, uint16_t height,
                                    const vision_result_item_t *items,
                                    const vision_apriltag_corners_t *corners, uint8_t count);
void vision_result_read_apriltag(vision_apriltag_snapshot_t *snapshot);
void vision_result_publish_qr(uint16_t width, uint16_t height,
                              const vision_result_item_t *block,
                              const uint8_t *payload, uint16_t length);
void vision_result_clear(vision_source_t source);

#endif
