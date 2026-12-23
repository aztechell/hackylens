#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <hackylens/capability/external_link.h>
#include <hackylens/capability/time.h>

#include "board_config.h"
#include "../firmware/src/internal/hk_board_port.h"
#include "external_link_protocol.h"
#include "external_link_scan.h"
#include "external_link_service.h"
#include "vision_result_service.h"

#define CHECK(condition)                                                   \
    do                                                                     \
    {                                                                      \
        if(!(condition))                                                   \
        {                                                                  \
            fprintf(stderr, "CHECK failed at line %d: %s\n",             \
                    __LINE__, #condition);                                 \
            return 1;                                                      \
        }                                                                  \
    } while(0)

static uint64_t s_now_us;
static uint32_t s_acquires;
static uint32_t s_releases;
static uint32_t s_uart_configs;
static uint32_t s_target_configs;
static uint32_t s_probe_calls;
static uint8_t s_probe_fault;
static uint32_t s_cancel_calls;
static uint32_t s_poll_calls;
static uint32_t s_request_capability_id;
static uint8_t s_uart_rx[HK_LINK_MAX_FRAME * 2U];
static uint32_t s_uart_rx_size;
static uint32_t s_uart_read_limit;
static uint32_t s_uart_read_calls;
static uint8_t s_uart_tx[HK_LINK_MAX_FRAME];
static uint32_t s_uart_tx_size;
static uint8_t s_uart_tx_history[8][HK_LINK_MAX_FRAME];
static uint32_t s_uart_tx_history_size[8];
static uint32_t s_uart_tx_count;
static const uint8_t *s_borrowed_uart_tx;
static uint32_t s_borrowed_uart_size;
static hk_external_link_op_t s_operation;
static uint8_t s_target_pending;
static hk_external_link_target_event_t s_target_event;
static uint8_t s_target_rx[HK_LINK_MAX_FRAME];
static uint8_t s_target_tx[HK_LINK_MAX_FRAME];
static uint32_t s_target_tx_size;
static unsigned s_setting_writes;
static uint8_t s_fail_uart_config;
static external_link_uart_speed_t s_saved_speed = EXTERNAL_LINK_UART_SPEED_115200;
static char s_debug_line[128];

#ifdef IO_EXTERNAL_SPMOD_UART_R
static uint8_t s_fail_next_open;
static uint8_t s_live_mux_change;
static uint8_t s_board_connector;
static external_link_connector_t s_saved_connector;

static void select_connector(uint8_t alternate)
{
    if(s_acquires != s_releases)
        s_live_mux_change = 1U;
    s_board_connector = alternate;
}

const hk_board_ops_t hk_board_ops = {.external_connector_select = select_connector};

external_link_connector_t settings_external_link_connector(void)
{
    return s_saved_connector;
}

void settings_set_external_link_connector(external_link_connector_t connector)
{
    s_saved_connector = connector;
}
#endif

struct hk_time { uint8_t binding; };
static const hk_time_t s_time = {1U};
const hk_time_t *hk_time_service(void) { return &s_time; }

hk_result_t hk_time_now_us(
    const hk_time_t *handle, uint64_t *now_us)
{
    if(!handle || !now_us)
        return HK_ERR_INVALID_ARGUMENT;
    *now_us = s_now_us;
    return HK_OK;
}

hk_result_t hk_time_deadline_after_us(
    const hk_time_t *handle, uint64_t duration_us,
    hk_deadline_t *deadline)
{
    (void)handle;
    if(!deadline || UINT64_MAX - s_now_us < duration_us)
        return HK_ERR_LIMIT;
    deadline->at_us = s_now_us + duration_us;
    return HK_OK;
}

struct hk_external_link_service { uint8_t unused; };
static const hk_external_link_service_t s_external_binding = {0};
static uint8_t s_fail_uart_open;
const hk_external_link_service_t *hk_external_link_service(void) { return &s_external_binding; }
hk_result_t hk_external_link_open(
    const hk_external_link_service_t *service,
    uint64_t mode_features, hk_external_link_t *handle)
{
    if(!service || !handle || !mode_features ||
       (mode_features & ~HK_EXTERNAL_LINK_FEATURES_0_1))
        return HK_ERR_INVALID_ARGUMENT;
    if(s_fail_uart_open && mode_features == HK_EXTERNAL_LINK_FEATURE_UART)
        return HK_ERR_IO;
#ifdef IO_EXTERNAL_SPMOD_UART_R
    if(s_fail_next_open)
    {
        s_fail_next_open = 0U;
        return HK_ERR_IO;
    }
#endif
    s_request_capability_id = HK_CAPABILITY_ID_EXTERNAL_LINK;
    s_acquires++;
    *handle = (hk_external_link_t){service, mode_features};
    return HK_OK;
}

hk_result_t hk_external_link_retire(
    hk_external_link_t *handle, hk_deadline_t deadline)
{
    (void)deadline;
    if(!handle)
        return HK_ERR_INVALID_ARGUMENT;
    if(!handle->service)
        return HK_OK;
    s_releases++;
    *handle = (hk_external_link_t){0};
    return HK_OK;
}

hk_result_t hk_external_link_configure_uart(
    const hk_external_link_t *handle,
    const hk_external_link_uart_config_t *config)
{
    if(!handle || !config ||
       (config->baud != 9600U && config->baud != 115200U &&
        config->baud != 1000000U))
        return HK_ERR_INVALID_ARGUMENT;
    s_uart_configs++;
    if(s_fail_uart_config)
    {
        s_fail_uart_config = 0U;
        return HK_ERR_IO;
    }
    return HK_OK;
}

hk_result_t hk_external_link_configure_i2c_target(
    const hk_external_link_t *handle,
    const hk_external_link_i2c_target_config_t *config)
{
    if(!handle || !config || config->address != 0x32U ||
       config->flags != HK_EXTERNAL_LINK_TARGET_STREAM_RESPONSE)
        return HK_ERR_INVALID_ARGUMENT;
    s_target_configs++;
    return HK_OK;
}

hk_result_t hk_external_link_configure_i2c_controller(
    const hk_external_link_t *handle,
    const hk_external_link_i2c_controller_config_t *config)
{
    return handle->mode_features == HK_EXTERNAL_LINK_FEATURE_I2C_CONTROLLER &&
           config->frequency_hz == 100000U ? HK_OK : HK_ERR_INVALID_ARGUMENT;
}

hk_result_t hk_external_link_i2c_probe(const hk_external_link_t *handle, uint8_t address,
                                       uint8_t *acknowledged)
{
    if(handle->mode_features != HK_EXTERNAL_LINK_FEATURE_I2C_CONTROLLER ||
       address != 0x08U + s_probe_calls++)
        return HK_ERR_INVALID_ARGUMENT;
    if(s_probe_fault)
        return HK_ERR_BUSY;
    *acknowledged = address == 0x08U || address == 0x42U || address == 0x77U;
    return HK_OK;
}

static int test_scan_restore(void)
{
    external_link_scan_t scan = {0};
    CHECK(external_link_service_set_config(EXTERNAL_LINK_I2C, EXTERNAL_LINK_UART_SPEED_115200) == HK_OK);
    uint32_t before = s_target_configs;
    external_link_scan_start(&scan);
    CHECK(scan.result == HK_PENDING && scan.link.service && before == s_target_configs);
    CHECK(!external_link_scan_step(&scan) && s_probe_calls == 8U);
    for(unsigned step = 1U; step < 14U; ++step)
        CHECK(external_link_scan_step(&scan) == (step == 13U));
    CHECK(scan.result == HK_OK && !scan.link.service && s_probe_calls == 112U);
    CHECK(scan.count == 3U && external_link_scan_address(&scan, 0U) == 0x08U &&
          external_link_scan_address(&scan, 1U) == 0x42U &&
          external_link_scan_address(&scan, 2U) == 0x77U);
    CHECK(s_target_configs == ++before);
    CHECK(external_link_service_transport() == EXTERNAL_LINK_I2C);

    external_link_scan_start(&scan);
    external_link_scan_stop(&scan);
    CHECK(scan.result == HK_ERR_CANCELLED && !scan.link.service && s_target_configs == ++before);
    external_link_scan_stop(&scan);
    CHECK(s_target_configs == before);

    s_probe_calls = 0U;
    s_probe_fault = 1U;
    external_link_scan_start(&scan);
    CHECK(external_link_scan_step(&scan) && scan.result == HK_ERR_BUSY);
    CHECK(!scan.link.service && s_target_configs == before + 1U);
    return 0;
}

hk_result_t hk_external_link_uart_read(
    const hk_external_link_t *handle,
    hk_buffer_view_t *rx, uint32_t *received_bytes)
{
    uint32_t size;

    (void)handle;
    if(!rx || !received_bytes)
        return HK_ERR_INVALID_ARGUMENT;
    s_uart_read_calls++;
    size = s_uart_rx_size;
    if(size > rx->size_bytes)
        size = rx->size_bytes;
    if(s_uart_read_limit && size > s_uart_read_limit)
        size = s_uart_read_limit;
    if(size != 0U)
        memcpy(rx->data, s_uart_rx, size);
    if(size < s_uart_rx_size)
        memmove(s_uart_rx, s_uart_rx + size, s_uart_rx_size - size);
    s_uart_rx_size -= size;
    *received_bytes = size;
    return HK_OK;
}

hk_result_t hk_external_link_uart_write_begin(
    const hk_external_link_t *handle,
    const hk_buffer_view_t *tx, hk_deadline_t deadline,
    const hk_cancel_t *cancel, hk_external_link_op_t *operation)
{
    (void)handle;
    (void)cancel;
    if(!tx || !operation || deadline.at_us != s_now_us + UINT64_C(1000000))
        return HK_ERR_INVALID_ARGUMENT;
    s_borrowed_uart_tx = (const uint8_t *)tx->data;
    s_borrowed_uart_size = tx->size_bytes;
    s_operation = (hk_external_link_op_t){1U, 1U};
    *operation = s_operation;
    s_poll_calls = 0U;
    return HK_PENDING;
}

hk_result_t hk_external_link_poll(
    const hk_external_link_t *handle,
    const hk_external_link_op_t *operation,
    hk_external_link_op_progress_t *progress)
{
    (void)handle;
    if(!operation || !progress || operation->generation != s_operation.generation)
        return HK_ERR_STALE_HANDLE;
    *progress = (hk_external_link_op_progress_t){
        sizeof(*progress), HK_EXTERNAL_LINK_OP_PROGRESS_VERSION,
        HK_EXTERNAL_LINK_OP_UART_WRITE, 0U, 0U, 0U, HK_PENDING, 0U,
    };
    if(s_poll_calls++ == 0U)
    {
        progress->tx_completed_bytes = s_borrowed_uart_size > 4U ?
            4U : s_borrowed_uart_size;
        return HK_PENDING;
    }
    memcpy(s_uart_tx, s_borrowed_uart_tx, s_borrowed_uart_size);
    s_uart_tx_size = s_borrowed_uart_size;
    if(s_uart_tx_count < 8U)
    {
        memcpy(s_uart_tx_history[s_uart_tx_count], s_borrowed_uart_tx,
               s_borrowed_uart_size);
        s_uart_tx_history_size[s_uart_tx_count] = s_borrowed_uart_size;
    }
    s_uart_tx_count++;
    progress->tx_completed_bytes = s_borrowed_uart_size;
    progress->flags = HK_EXTERNAL_LINK_PROGRESS_TERMINAL;
    progress->terminal_result = HK_OK;
    s_borrowed_uart_tx = NULL;
    s_borrowed_uart_size = 0U;
    return HK_OK;
}

hk_result_t hk_external_link_cancel(
    const hk_external_link_t *handle,
    const hk_external_link_op_t *operation,
    hk_external_link_op_progress_t *progress)
{
    (void)handle;
    (void)operation;
    s_cancel_calls++;
    s_borrowed_uart_tx = NULL;
    s_borrowed_uart_size = 0U;
    if(progress)
        memset(progress, 0, sizeof(*progress));
    return HK_ERR_CANCELLED;
}

hk_result_t hk_external_link_i2c_target_poll(
    const hk_external_link_t *handle,
    hk_buffer_view_t *rx, hk_external_link_target_event_t *event)
{
    (void)handle;
    if(!rx || !event)
        return HK_ERR_INVALID_ARGUMENT;
    if(!s_target_pending)
        return HK_PENDING;
    *event = s_target_event;
    if(event->type == HK_EXTERNAL_LINK_TARGET_EVENT_WRITE)
        memcpy(rx->data, s_target_rx, event->received_bytes);
    s_target_pending = 0U;
    return HK_OK;
}

hk_result_t hk_external_link_i2c_target_preload_response(
    const hk_external_link_t *handle,
    const hk_buffer_view_t *tx)
{
    (void)handle;
    if(!tx || tx->size_bytes > sizeof(s_target_tx))
        return HK_ERR_INVALID_ARGUMENT;
    memcpy(s_target_tx, tx->data, tx->size_bytes);
    s_target_tx_size = tx->size_bytes;
    return HK_OK;
}

external_link_uart_speed_t settings_external_link_uart_speed(void)
{
    return s_saved_speed;
}

void settings_set_external_link_transport(external_link_transport_t transport)
{
    (void)transport;
    s_setting_writes++;
}

void settings_set_external_link_uart_speed(external_link_uart_speed_t speed)
{
    s_saved_speed = speed;
    s_setting_writes++;
}

void settings_mark_dirty(uint8_t immediate)
{
    (void)immediate;
    s_setting_writes++;
}

uint8_t str_eq_ci(const char *left, const char *right)
{
    return (uint8_t)(left && right && strcmp(left, right) == 0);
}

void debug_console_write_text(const char *text)
{
    (void)snprintf(s_debug_line, sizeof(s_debug_line), "%s", text);
}

static uint8_t request_tag_corners(hk_link_message_t *message)
{
    size_t length = hk_link_frame_encode(HK_LINK_GET_TAG_CORNERS, 0x2468U,
                                         NULL, 0U, s_target_rx, sizeof(s_target_rx));
    s_target_event = (hk_external_link_target_event_t){
        sizeof(s_target_event), HK_EXTERNAL_LINK_TARGET_EVENT_VERSION,
        HK_EXTERNAL_LINK_TARGET_EVENT_WRITE, (uint32_t)length, 0U, 0U,
    };
    s_target_pending = 1U;
    external_link_service_tick();
    return hk_link_frame_decode(s_target_tx, s_target_tx_size, message) &&
           message->type == HK_LINK_TAG_CORNERS && message->sequence == 0x2468U;
}

static int check_i2c_vision_results(void)
{
    static const vision_source_t sources[] = {
        VISION_SOURCE_FACE, VISION_SOURCE_QR, VISION_SOURCE_APRILTAG,
        VISION_SOURCE_OBJECT_DETECT, VISION_SOURCE_FACE_RECOGNITION,
        VISION_SOURCE_USER, VISION_SOURCE_NONE,
    };
    static const uint8_t block_wire[] = {
        1U, 2U, 0x34U, 0x12U, 19U, 0U, 31U, 0U,
        4U, 1U, 201U, 0U, 0xe8U, 3U, 0U, 0U,
    };
    vision_result_item_t items[VISION_RESULT_MAX_ITEMS + 1U];
    size_t request_size = hk_link_frame_encode(
        HK_LINK_GET_RESULTS, 0xabcdU, NULL, 0U, s_target_rx, sizeof(s_target_rx));

    for(size_t i = 0U; i < sizeof(items) / sizeof(items[0]); i++)
        items[i] = vision_result_block(0x1234U, 2U, 1000U, 19U, 31U,
                                       260U, 201U, 240U, 0U);
    for(size_t i = 0U; i < sizeof(sources) / sizeof(sources[0]); i++)
    {
        hk_link_message_t message;
        vision_source_t source = sources[i];
        uint8_t count = 1U;
        uint8_t kind = VISION_ITEM_BLOCK;
        if(source == VISION_SOURCE_NONE)
        {
            vision_result_clear(VISION_SOURCE_USER);
            count = 0U;
        }
        else if(source == VISION_SOURCE_QR)
            vision_result_publish_qr(320U, 240U, items, (const uint8_t *)"HL", 2U);
        else if(source == VISION_SOURCE_USER)
        {
            kind = VISION_ITEM_ARROW;
            count = VISION_RESULT_MAX_ITEMS;
            items[0].kind = kind;
            vision_result_publish(source, 320U, 240U, items,
                                  VISION_RESULT_MAX_ITEMS + 1U);
        }
        else
            vision_result_publish(source, 320U, 240U, items, 1U);

        s_target_event = (hk_external_link_target_event_t){
            sizeof(s_target_event), HK_EXTERNAL_LINK_TARGET_EVENT_VERSION,
            HK_EXTERNAL_LINK_TARGET_EVENT_WRITE, (uint32_t)request_size, 0U, 0U,
        };
        s_target_pending = 1U;
        external_link_service_tick();
        CHECK(hk_link_frame_decode(s_target_tx, s_target_tx_size, &message));
        CHECK(message.type == HK_LINK_RESULTS && message.sequence == 0xabcdU);
        CHECK(message.payload_length == 10U + count * sizeof(block_wire));
        CHECK(message.payload[0] == i + 1U && message.payload[1] == 0U &&
              message.payload[2] == 0U && message.payload[3] == 0U);
        CHECK(message.payload[4] == source && message.payload[5] == count);
        CHECK(message.payload[6] == (count ? 64U : 0U) &&
              message.payload[7] == (count ? 1U : 0U) &&
              message.payload[8] == (count ? 240U : 0U) &&
              message.payload[9] == 0U);
        for(uint8_t j = 0U; j < count; j++)
        {
            const uint8_t *item = message.payload + 10U + j * sizeof(block_wire);
            CHECK(item[0] == (j == 0U ? kind : VISION_ITEM_BLOCK));
            CHECK(memcmp(item + 1U, block_wire + 1U, sizeof(block_wire) - 1U) == 0);
        }
    }
    return 0;
}

static int check_i2c_tag_corners(void)
{
    const uint8_t header[] = {VISION_SOURCE_APRILTAG, VISION_RESULT_MAX_ITEMS,
                              64U, 1U, 240U, 0U};
    const uint8_t tag_wire[] = {
        42U, 0U, 0xf8U, 0xffU, 0x23U, 0x01U, 0x45U, 0x02U, 0x67U, 0x03U,
        0x89U, 0x04U, 0xabU, 0x05U, 0xcdU, 0x06U, 0xefU, 0x07U,
    };
    const vision_apriltag_corners_t ordered = {
        .xy = {{-8, 0x123}, {0x245, 0x367}, {0x489, 0x5ab}, {0x6cd, 0x7ef}},
    };
    vision_result_item_t blocks[VISION_RESULT_MAX_ITEMS];
    vision_apriltag_corners_t corners[VISION_RESULT_MAX_ITEMS];
    for(uint8_t i = 0U; i < VISION_RESULT_MAX_ITEMS; i++)
    {
        blocks[i] = vision_result_block(42U + i, 0U, 900U, 0U, 18U, 110U, 127U, 240U, 0U);
        corners[i] = ordered;
    }

    vision_result_publish_apriltag(320U, 240U, blocks, corners, VISION_RESULT_MAX_ITEMS);
    hk_link_message_t message;
    CHECK(request_tag_corners(&message));
    CHECK(message.payload_length == 10U + VISION_RESULT_MAX_ITEMS * sizeof(tag_wire));
    CHECK(memcmp(message.payload + 4U, header, sizeof(header)) == 0);
    for(uint8_t i = 0U; i < VISION_RESULT_MAX_ITEMS; i++)
    {
        const uint8_t *item = message.payload + 10U + i * sizeof(tag_wire);
        CHECK(item[0] == tag_wire[0] + i);
        CHECK(memcmp(item + 1U, tag_wire + 1U, sizeof(tag_wire) - 1U) == 0);
    }

    vision_result_snapshot_t boxes;
    hk_vision_read(&boxes);
    CHECK(boxes.source == VISION_SOURCE_APRILTAG && boxes.count == VISION_RESULT_MAX_ITEMS);
    CHECK(memcmp(boxes.items, blocks, sizeof(blocks)) == 0);
    CHECK(message.payload[0] == (uint8_t)boxes.frame_id);
    CHECK(request_tag_corners(&message));
    CHECK(message.payload[0] == (uint8_t)boxes.frame_id);

    vision_result_publish_apriltag(320U, 240U, NULL, NULL, 0U);
    CHECK(request_tag_corners(&message));
    CHECK(message.payload_length == 10U && message.payload[5] == 0U);
    CHECK(message.payload[0] == (uint8_t)(boxes.frame_id + 1U));
    CHECK(message.payload[4] == VISION_SOURCE_APRILTAG && message.payload[8] == 240U);

    vision_result_publish_apriltag(320U, 240U, blocks, corners, 1U);
    vision_result_clear(VISION_SOURCE_APRILTAG);
    CHECK(request_tag_corners(&message));
    CHECK(message.payload_length == 10U);
    CHECK(memcmp(message.payload + 4U, (uint8_t[6]){0}, 6U) == 0);

    vision_result_publish_apriltag(320U, 240U, blocks, corners, 1U);
    vision_result_publish(VISION_SOURCE_FACE, 320U, 240U, blocks, 1U);
    CHECK(request_tag_corners(&message));
    CHECK(message.payload_length == 10U);
    CHECK(memcmp(message.payload + 4U, (uint8_t[6]){0}, 6U) == 0);
    return 0;
}

int main(void)
{
    static const uint8_t ping_payload[] = {0x11U, 0x22U, 0x33U};
    uint8_t ping[HK_LINK_MAX_FRAME];
    uint8_t ping2[HK_LINK_MAX_FRAME];
    uint8_t expected[HK_LINK_MAX_FRAME];
    uint8_t expected2[HK_LINK_MAX_FRAME];
    size_t ping_size;
    size_t ping2_size;
    size_t expected_size;
    size_t expected2_size;
    uint32_t reads_before;

    ping_size = hk_link_frame_encode(
        HK_LINK_PING, 0x1234U, ping_payload, sizeof(ping_payload),
        ping, sizeof(ping));
    expected_size = hk_link_frame_encode(
        HK_LINK_PONG, 0x1234U, ping_payload, sizeof(ping_payload),
        expected, sizeof(expected));
    ping2_size = hk_link_frame_encode(
        HK_LINK_PING, 0x5678U, ping_payload, sizeof(ping_payload),
        ping2, sizeof(ping2));
    expected2_size = hk_link_frame_encode(
        HK_LINK_PONG, 0x5678U, ping_payload, sizeof(ping_payload),
        expected2, sizeof(expected2));
    CHECK(ping_size != 0U && expected_size != 0U);
    CHECK(ping2_size != 0U && expected2_size != 0U);
    CHECK(ping_size + ping2_size <= 32U);

    external_link_service_init(EXTERNAL_LINK_UART);
    CHECK(s_request_capability_id == HK_CAPABILITY_ID_EXTERNAL_LINK);
    CHECK(s_acquires == 1U && s_uart_configs == 1U);
    memcpy(s_uart_rx, ping, ping_size);
    s_uart_rx_size = (uint32_t)ping_size;
    external_link_service_tick();
    CHECK(s_uart_tx_size == 0U);
    s_now_us = 999U;
    external_link_service_tick();
    CHECK(s_operation.generation == 0U);
    s_now_us = 1000U;
    external_link_service_tick();
    CHECK(s_operation.generation == 1U && s_borrowed_uart_tx != NULL);
    external_link_service_tick();
    CHECK(s_uart_tx_size == 0U);
    external_link_service_tick();
    CHECK(s_uart_tx_size == expected_size);
    CHECK(memcmp(s_uart_tx, expected, expected_size) == 0);

    /* Both frames arrive in one provider read. The second must wait behind
     * the first borrowed asynchronous response, without another read. */
    memcpy(s_uart_rx, ping, ping_size);
    memcpy(s_uart_rx + ping_size, ping2, ping2_size);
    s_uart_rx_size = (uint32_t)(ping_size + ping2_size);
    reads_before = s_uart_read_calls;
    external_link_service_tick();
    CHECK(s_uart_read_calls == reads_before + 1U);
    CHECK(s_uart_tx_count == 1U);
    s_now_us += 1000U;
    external_link_service_tick();
    external_link_service_tick();
    CHECK(s_uart_tx_count == 1U);
    external_link_service_tick();
    CHECK(s_uart_tx_count == 2U);
    CHECK(s_uart_read_calls == reads_before + 1U);
    CHECK(s_uart_tx_history_size[1] == expected_size);
    CHECK(memcmp(s_uart_tx_history[1], expected, expected_size) == 0);
    s_now_us += 1000U;
    external_link_service_tick();
    external_link_service_tick();
    external_link_service_tick();
    CHECK(s_uart_tx_count == 3U);
    CHECK(s_uart_tx_history_size[2] == expected2_size);
    CHECK(memcmp(s_uart_tx_history[2], expected2, expected2_size) == 0);

    /* Arbitrary read boundaries include boundaries inside frame headers. */
    s_uart_read_limit = 3U;
    memcpy(s_uart_rx, ping, ping_size);
    memcpy(s_uart_rx + ping_size, ping2, ping2_size);
    s_uart_rx_size = (uint32_t)(ping_size + ping2_size);
    for(unsigned i = 0U; i < 80U && s_uart_tx_count < 5U; ++i)
    {
        s_now_us += 1000U;
        external_link_service_tick();
    }
    CHECK(s_uart_tx_count == 5U);
    CHECK(memcmp(s_uart_tx_history[3], expected, expected_size) == 0);
    CHECK(memcmp(s_uart_tx_history[4], expected2, expected2_size) == 0);
    s_uart_read_limit = 0U;

    /* Reconfiguration, transport switching and suspend discard a staged
     * second frame and any partially parsed bytes. */
    memcpy(s_uart_rx, ping, ping_size);
    memcpy(s_uart_rx + ping_size, ping2, ping2_size);
    s_uart_rx_size = (uint32_t)(ping_size + ping2_size);
    external_link_service_tick();
    CHECK(external_link_service_set_config(EXTERNAL_LINK_UART, EXTERNAL_LINK_UART_SPEED_9600) == HK_OK);
    CHECK(s_cancel_calls == 0U);
    for(unsigned i = 0U; i < 4U; ++i) external_link_service_tick();
    CHECK(s_uart_tx_count == 5U);
    CHECK(external_link_service_set_config(EXTERNAL_LINK_UART, EXTERNAL_LINK_UART_SPEED_115200) == HK_OK);

    memcpy(s_uart_rx, ping, ping_size);
    memcpy(s_uart_rx + ping_size, ping2, ping2_size);
    s_uart_rx_size = (uint32_t)(ping_size + ping2_size);
    external_link_service_tick();
    CHECK(external_link_service_set_config(EXTERNAL_LINK_I2C, EXTERNAL_LINK_UART_SPEED_115200) == HK_OK);
    CHECK(external_link_service_set_config(EXTERNAL_LINK_UART, EXTERNAL_LINK_UART_SPEED_115200) == HK_OK);
    for(unsigned i = 0U; i < 4U; ++i) external_link_service_tick();
    CHECK(s_uart_tx_count == 5U);

    memcpy(s_uart_rx, ping, ping_size);
    memcpy(s_uart_rx + ping_size, ping2, ping2_size);
    s_uart_rx_size = (uint32_t)(ping_size + ping2_size);
    external_link_service_tick();
    hk_external_link_t borrower = {0};
    CHECK(external_link_service_claim(HK_EXTERNAL_LINK_FEATURE_UART, &borrower) == HK_OK);
    CHECK(hk_external_link_retire(&borrower, HK_DEADLINE_IMMEDIATE) == HK_OK);
    external_link_service_restore(&borrower);
    for(unsigned i = 0U; i < 4U; ++i) external_link_service_tick();
    CHECK(s_uart_tx_count == 5U);

    CHECK(external_link_service_set_config(EXTERNAL_LINK_I2C, EXTERNAL_LINK_UART_SPEED_115200) == HK_OK);
    CHECK(s_target_configs >= 1U);
    memcpy(s_target_rx, ping, ping_size);
    s_target_event = (hk_external_link_target_event_t){
        sizeof(s_target_event), HK_EXTERNAL_LINK_TARGET_EVENT_VERSION,
        HK_EXTERNAL_LINK_TARGET_EVENT_WRITE, (uint32_t)ping_size, 0U, 0U,
    };
    s_target_pending = 1U;
    external_link_service_tick();
    CHECK(s_target_tx_size == expected_size);
    CHECK(memcmp(s_target_tx, expected, expected_size) == 0);
    CHECK(check_i2c_vision_results() == 0);
    CHECK(check_i2c_tag_corners() == 0);

    hk_external_link_t other = {0};
    const uint32_t target_configs = s_target_configs;
    CHECK(external_link_service_claim(HK_EXTERNAL_LINK_FEATURE_UART, &borrower) == HK_OK);
    CHECK(external_link_service_claim(HK_EXTERNAL_LINK_FEATURE_UART, &other) == HK_ERR_BUSY);
    const unsigned writes = s_setting_writes;
    CHECK(external_link_service_handle_debug_command("HKLINKUART"));
    CHECK(strcmp(s_debug_line, "HKLINK ERROR BUSY\r\n") == 0);
    CHECK(external_link_service_handle_debug_command("HKLINK9600"));
    CHECK(strcmp(s_debug_line, "HKLINK ERROR BUSY\r\n") == 0);
    CHECK(external_link_service_transport() == EXTERNAL_LINK_I2C);
    CHECK(external_link_service_uart_baud() == 115200U);
    CHECK(s_setting_writes == writes);
    external_link_scan_t blocked_scan = {0};
    external_link_scan_start(&blocked_scan);
    CHECK(blocked_scan.result == HK_ERR_BUSY && !blocked_scan.link.service && !s_probe_calls);
    external_link_service_restore(&other);
    external_link_service_restore(&borrower);
    CHECK(s_target_configs == target_configs);
    CHECK(s_releases >= 1U);
    CHECK(hk_external_link_retire(&borrower, HK_DEADLINE_IMMEDIATE) == HK_OK);
    external_link_service_restore(&borrower);
    external_link_service_restore(&borrower);
    CHECK(s_target_configs == target_configs + 1U);
    s_fail_uart_open = 1U;
    CHECK(external_link_service_claim(HK_EXTERNAL_LINK_FEATURE_UART, &borrower) == HK_ERR_IO);
    CHECK(!borrower.service && s_target_configs == target_configs + 2U);
    CHECK(s_acquires >= 2U && s_target_configs >= 2U);
    CHECK(s_cancel_calls == 0U);

    s_fail_uart_config = 1U;
    CHECK(external_link_service_handle_debug_command("HKLINK9600"));
    CHECK(strcmp(s_debug_line, "HKLINK ERROR configuration\r\n") == 0);
    CHECK(external_link_service_transport() == EXTERNAL_LINK_I2C);
    CHECK(external_link_service_uart_baud() == 115200U && s_setting_writes == writes);
    CHECK(s_target_configs == target_configs + 3U);

    CHECK(external_link_service_handle_debug_command("HKLINK9600"));
    CHECK(strstr(s_debug_line, "HKLINKINFO mode=UART") && strstr(s_debug_line, "uart=9600 "));
    CHECK(external_link_service_uart_baud() == 9600U && s_saved_speed == EXTERNAL_LINK_UART_SPEED_9600);
    CHECK(external_link_service_handle_debug_command("HKLINK115200"));
    CHECK(external_link_service_handle_debug_command("HKLINKI2C"));
#ifdef IO_EXTERNAL_SPMOD_UART_R
    char info[128];
    s_fail_uart_open = 0U;
    CHECK(external_link_service_has_connector_choice());
    CHECK(external_link_service_claim(HK_EXTERNAL_LINK_FEATURE_UART, &borrower) == HK_OK);
    CHECK(external_link_service_set_connector(EXTERNAL_LINK_CONNECTOR_ALTERNATE) == HK_ERR_BUSY);
    CHECK(hk_external_link_retire(&borrower, HK_DEADLINE_IMMEDIATE) == HK_OK);
    external_link_service_restore(&borrower);

    s_fail_next_open = 1U;
    CHECK(external_link_service_set_connector(EXTERNAL_LINK_CONNECTOR_ALTERNATE) == HK_ERR_IO);
    CHECK(!s_board_connector && s_acquires == s_releases + 1U);
    CHECK(external_link_service_handle_debug_command("HKLINKSPMOD"));
    CHECK(s_board_connector && s_saved_connector == EXTERNAL_LINK_CONNECTOR_ALTERNATE);
    external_link_service_format_info(info, sizeof(info));
    CHECK(strstr(info, "mode=I2C pins=IO6/IO7 "));

    external_link_service_init(EXTERNAL_LINK_UART);
    external_link_service_format_info(info, sizeof(info));
    CHECK(strstr(info, "mode=UART pins=IO6/IO7 "));
    CHECK(external_link_service_handle_debug_command("HKLINKGROVE"));
    external_link_service_format_info(info, sizeof(info));
    CHECK(strstr(info, "mode=UART pins=IO24/IO25 "));
    CHECK(!s_live_mux_change && !s_board_connector);
#else
    CHECK(!external_link_service_has_connector_choice());
    CHECK(external_link_service_set_connector(EXTERNAL_LINK_CONNECTOR_ALTERNATE) == HK_ERR_CAPABILITY_ABSENT);
#endif
    CHECK(test_scan_restore() == 0);
    puts("EXTERNAL_LINK_SERVICE_OK protocol=v1 reacquire=1 uart_async=1 target=1 vision_results=1 coalesced=1 fragmented=1 reset=1");
    return 0;
}
