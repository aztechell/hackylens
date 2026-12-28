/* Inserted after BENCH_FRAMES in the native application for a RAM replay. */
typedef struct
{
    uint32_t sequence, detector_sequence, entries;
    uint16_t width, height;
    uint8_t occupied, presented, released, count;
    object_gate_view_t view;
    vision_result_item_t items[VISION_RESULT_MAX_ITEMS];
} q03_gate_frame_t;

static q03_gate_frame_t q03_gate_frames[BENCH_FRAMES];
static int q03_gate_closed;
extern uint32_t q03_gate_model_crc(void);

static void q03_gate_observe(uint32_t index, uint32_t sequence, const vision_result_snapshot_t *snapshot,
                             object_gate_view_t view, const object_gate_state_t *gate, hk_result_t present)
{
    q03_gate_frame_t *frame = &q03_gate_frames[index];
    *frame = (q03_gate_frame_t){
        .sequence = sequence,
        .detector_sequence = snapshot->frame_id,
        .entries = gate->entries,
        .width = snapshot->width,
        .height = snapshot->height,
        .occupied = gate->occupied,
        .presented = present == HK_OK,
        .view = view,
        .count = snapshot->count,
    };
    memcpy(frame->items, snapshot->items, sizeof(frame->items));
}

static void q03_gate_trace(uint32_t processed)
{
    for(uint32_t index = 0; index < processed && index < BENCH_FRAMES; ++index)
    {
        const q03_gate_frame_t *frame = &q03_gate_frames[index];
        printf("Q03OG FRAME %" PRIu32 " %" PRIu32 " %" PRIu32 " %u %u %u %" PRIu32
               " %u %u %u %u %u %u %u %u",
               index, frame->sequence, frame->detector_sequence, frame->width, frame->height,
               frame->view.color, frame->entries, frame->occupied, frame->presented, frame->released,
               frame->view.box.x, frame->view.box.y, frame->view.box.width, frame->view.box.height, frame->count);
        for(uint8_t i = 0; i < frame->count && i < VISION_RESULT_MAX_ITEMS; ++i)
        {
            const vision_result_item_t *item = &frame->items[i];
            printf(" %u %u %u %u %u %u %u %u", item->kind, item->flags, item->id,
                   item->x0, item->y0, item->x1, item->y1, item->confidence);
        }
        puts("");
    }
    printf("Q03OG END %" PRIu32 "\r\n", processed);
}
