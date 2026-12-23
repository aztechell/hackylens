#ifndef HK_APRILTAG_CORNERS_H
#define HK_APRILTAG_CORNERS_H

#include <stdint.h>

#define VISION_APRILTAG_CORNER_COUNT 4U
#define VISION_APRILTAG_SUBPIXEL_SCALE 16U

typedef struct
{
    int16_t xy[VISION_APRILTAG_CORNER_COUNT][2];
} vision_apriltag_corners_t;

#endif
