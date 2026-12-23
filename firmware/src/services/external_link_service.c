#include "external_link_service.h"

#include <stdio.h>
#include <string.h>

#include <hackylens/capability/external_link.h>
#include <hackylens/capability/time.h>

#include "board_config.h"
#include "../core/hk_string.h"
#include "../internal/hk_board_port.h"
#include "debug_console_service.h"
#include "external_link_protocol.h"
#include "settings_persistence.h"
#include "settings_service.h"
#include "vision_result_service.h"

#define LINK_RESULT_HEADER_SIZE 10U
#define LINK_ITEM_WIRE_SIZE 16U
#define LINK_TAG_WIRE_SIZE (2U + 4U * VISION_APRILTAG_CORNER_COUNT)
#define UART_RX_STAGING_BYTES 32U

_Static_assert(LINK_RESULT_HEADER_SIZE + VISION_RESULT_MAX_ITEMS * LINK_TAG_WIRE_SIZE <=
               HK_LINK_MAX_PAYLOAD, "AprilTag corners must fit in one frame");

static external_link_transport_t g_transport = EXTERNAL_LINK_UART;
#ifdef IO_EXTERNAL_SPMOD_UART_R
static external_link_connector_t g_connector;
#endif
typedef union
{
    hk_link_stream_parser_t parser;
    uint8_t response[HK_LINK_MAX_FRAME];
} external_link_uart_storage_t;

static external_link_uart_storage_t g_uart_storage;
static uint8_t g_uart_rx_staging[UART_RX_STAGING_BYTES];
static uint32_t g_uart_rx_count;
static uint32_t g_uart_rx_cursor;
static hk_external_link_t g_link;
static hk_external_link_op_t g_uart_operation;
static uint16_t g_uart_response_length;
static uint64_t g_uart_response_not_before;
static uint32_t g_rx_frames;
static uint32_t g_tx_frames;
static uint32_t g_bad_frames;
static uint32_t g_rx_bytes;
static uint32_t g_uart_baud = 115200U;
static const hk_external_link_t *g_borrower;
static const uint32_t s_uart_baud[] = {
    [EXTERNAL_LINK_UART_SPEED_9600] = 9600U,
    [EXTERNAL_LINK_UART_SPEED_115200] = 115200U,
    [EXTERNAL_LINK_UART_SPEED_1000000] = 1000000U,
};

#define EXTERNAL_LINK_SERVICE_UART_RESPONSE_TIMEOUT_US UINT64_C(1000000)
#define EXTERNAL_LINK_SERVICE_UART_TURNAROUND_US UINT64_C(1000)

static void write_u16(uint8_t *data, uint16_t value)
{
    data[0] = (uint8_t)value;
    data[1] = (uint8_t)(value >> 8);
}

static void write_u32(uint8_t *data, uint32_t value)
{
    data[0] = (uint8_t)value;
    data[1] = (uint8_t)(value >> 8);
    data[2] = (uint8_t)(value >> 16);
    data[3] = (uint8_t)(value >> 24);
}

static void write_result_header(uint8_t *data, uint32_t frame_id, uint8_t source,
                                uint8_t count, uint16_t width, uint16_t height)
{
    write_u32(data, frame_id);
    data[4] = source;
    data[5] = count;
    write_u16(data + 6, width);
    write_u16(data + 8, height);
}

static uint16_t make_response(const hk_link_message_t *request, uint8_t *frame, size_t capacity)
{
    uint8_t payload[HK_LINK_MAX_PAYLOAD];
    uint16_t payload_length = 0U;
    uint8_t response_type;

    if(request->payload_length != 0U && request->type != HK_LINK_PING)
    {
        response_type = HK_LINK_ERROR;
        payload[0] = 2U;
        payload_length = 1U;
    }
    else if(request->type == HK_LINK_GET_INFO)
    {
        response_type = HK_LINK_INFO;
        write_u16(payload, 0x000FU); /* UART, I2C, BLOCK and ARROW. */
        payload[2] = VISION_RESULT_MAX_ITEMS;
        payload[3] = (uint8_t)g_transport;
        payload[4] = EXTERNAL_LINK_I2C_ADDRESS;
        payload[5] = 0U;
        write_u32(payload + 6, g_uart_baud);
        payload_length = 10U;
    }
    else if(request->type == HK_LINK_GET_RESULTS)
    {
        vision_result_snapshot_t results;
        response_type = HK_LINK_RESULTS;
        hk_vision_read(&results);
        write_result_header(payload, results.frame_id, results.source, results.count,
                            results.width, results.height);
        payload_length = LINK_RESULT_HEADER_SIZE;
        for(uint8_t i = 0U; i < results.count; i++)
        {
            const vision_result_item_t *item = &results.items[i];
            uint8_t *wire = payload + payload_length;
            wire[0] = item->kind;
            wire[1] = item->flags;
            write_u16(wire + 2, item->id);
            write_u16(wire + 4, item->x0);
            write_u16(wire + 6, item->y0);
            write_u16(wire + 8, item->x1);
            write_u16(wire + 10, item->y1);
            write_u16(wire + 12, item->confidence);
            write_u16(wire + 14, item->reserved);
            payload_length += LINK_ITEM_WIRE_SIZE;
        }
    }
    else if(request->type == HK_LINK_GET_TAG_CORNERS)
    {
        vision_apriltag_snapshot_t results;
        response_type = HK_LINK_TAG_CORNERS;
        vision_result_read_apriltag(&results);
        write_result_header(payload, results.frame_id, results.source, results.count,
                            results.width, results.height);
        payload_length = LINK_RESULT_HEADER_SIZE;
        for(uint8_t i = 0U; i < results.count; i++)
        {
            const vision_apriltag_item_t *item = &results.items[i];
            uint8_t *wire = payload + payload_length;
            write_u16(wire, item->id);
            for(uint8_t corner = 0U; corner < VISION_APRILTAG_CORNER_COUNT; corner++)
            {
                write_u16(wire + 2U + 4U * corner, (uint16_t)item->corners.xy[corner][0]);
                write_u16(wire + 4U + 4U * corner, (uint16_t)item->corners.xy[corner][1]);
            }
            payload_length += LINK_TAG_WIRE_SIZE;
        }
    }
    else if(request->type == HK_LINK_PING)
    {
        response_type = HK_LINK_PONG;
        payload_length = request->payload_length;
        if(payload_length)
            memcpy(payload, request->payload, payload_length);
    }
    else
    {
        response_type = HK_LINK_ERROR;
        payload[0] = 1U;
        payload_length = 1U;
    }

    return (uint16_t)hk_link_frame_encode(response_type, request->sequence, payload,
                                          payload_length, frame, capacity);
}

static void handle_uart_message(const hk_link_message_t *message)
{
    uint64_t now = 0U;

    g_rx_frames++;
    g_uart_response_length = make_response(
        message, g_uart_storage.response, sizeof(g_uart_storage.response));
    if(g_uart_response_length == 0U)
        return;
    (void)hk_time_now_us(hk_time_service(), &now);
    /* Preserve the existing half-duplex turnaround without blocking core 0. */
    g_uart_response_not_before = now +
        EXTERNAL_LINK_SERVICE_UART_TURNAROUND_US;
}

static hk_result_t service_configure(external_link_transport_t transport, uint32_t uart_baud)
{
    if((g_link.service == NULL))
        return HK_ERR_STALE_HANDLE;
    if(transport == EXTERNAL_LINK_I2C)
    {
        const hk_external_link_i2c_target_config_t config = {
            sizeof(hk_external_link_i2c_target_config_t),
            HK_EXTERNAL_LINK_I2C_TARGET_CONFIG_VERSION,
            EXTERNAL_LINK_I2C_ADDRESS, HK_EXTERNAL_LINK_TARGET_STREAM_RESPONSE, 0U,
        };
        return hk_external_link_configure_i2c_target(
            &g_link, &config);
    }
    else
    {
        const hk_external_link_uart_config_t config = {
            sizeof(hk_external_link_uart_config_t),
            HK_EXTERNAL_LINK_UART_CONFIG_VERSION,
            uart_baud, 0U,
        };
        return hk_external_link_configure_uart(&g_link, &config);
    }
}

static hk_result_t service_acquire(external_link_transport_t transport, uint32_t uart_baud)
{
    uint64_t features;
    hk_result_t result;

    if((g_link.service != NULL))
        return HK_OK;
    features =
        HK_EXTERNAL_LINK_FEATURE_UART |
        HK_EXTERNAL_LINK_FEATURE_I2C_TARGET;
    result = hk_external_link_open(
        hk_external_link_service(), features, &g_link);
    if(result == HK_OK)
        result = service_configure(transport, uart_baud);
    if(result != HK_OK && (g_link.service != NULL))
    {
        (void)hk_external_link_retire(
            &g_link, HK_DEADLINE_IMMEDIATE);
    }
    return result;
}

static void service_cancel_uart(void)
{
    hk_external_link_op_progress_t progress;

    if(g_uart_operation.generation != 0U &&
       (g_link.service != NULL))
        (void)hk_external_link_cancel(
            &g_link, &g_uart_operation, &progress);
    g_uart_operation = HK_EXTERNAL_LINK_OP_NONE;
    g_uart_response_length = 0U;
    g_uart_response_not_before = 0U;
    g_uart_rx_count = 0U;
    g_uart_rx_cursor = 0U;
    hk_link_stream_reset(&g_uart_storage.parser);
}

static const char *link_pin_labels(void)
{
#ifdef IO_EXTERNAL_SPMOD_UART_R
    if(g_connector == EXTERNAL_LINK_CONNECTOR_ALTERNATE)
        return g_transport == EXTERNAL_LINK_I2C ?
            IO_EXTERNAL_SPMOD_I2C_R_LABEL "/" IO_EXTERNAL_SPMOD_I2C_T_LABEL :
            IO_EXTERNAL_SPMOD_UART_R_LABEL "/" IO_EXTERNAL_SPMOD_UART_T_LABEL;
#endif
    return g_transport == EXTERNAL_LINK_I2C ?
        IO_EXTERNAL_I2C_R_LABEL "/" IO_EXTERNAL_I2C_T_LABEL :
        IO_EXTERNAL_UART_R_LABEL "/" IO_EXTERNAL_UART_T_LABEL;
}

void external_link_service_init(external_link_transport_t transport)
{
    external_link_uart_speed_t speed = settings_external_link_uart_speed();
    if((unsigned)speed >= EXTERNAL_LINK_UART_SPEED_COUNT)
        speed = EXTERNAL_LINK_UART_SPEED_115200;
    memset(&g_uart_storage, 0, sizeof(g_uart_storage));
    (void)hk_external_link_retire(&g_link, HK_DEADLINE_IMMEDIATE);
    g_uart_operation = HK_EXTERNAL_LINK_OP_NONE;
    g_uart_response_length = 0U;
    g_uart_response_not_before = 0U;
    g_transport = transport == EXTERNAL_LINK_I2C ? EXTERNAL_LINK_I2C : EXTERNAL_LINK_UART;
    g_uart_baud = s_uart_baud[speed];
    g_borrower = NULL;
#ifdef IO_EXTERNAL_SPMOD_UART_R
    g_connector = settings_external_link_connector();
    hk_board_ops.external_connector_select(g_connector);
#endif
    (void)external_link_service_set_config(g_transport, speed);
}

uint8_t external_link_service_has_connector_choice(void)
{
#ifdef IO_EXTERNAL_SPMOD_UART_R
    return 1U;
#else
    return 0U;
#endif
}

hk_result_t external_link_service_set_connector(external_link_connector_t connector)
{
    if(connector != EXTERNAL_LINK_CONNECTOR_DEFAULT &&
       connector != EXTERNAL_LINK_CONNECTOR_ALTERNATE)
        return HK_ERR_INVALID_ARGUMENT;
#ifdef IO_EXTERNAL_SPMOD_UART_R
    if(g_borrower)
        return HK_ERR_BUSY;
    if(connector == g_connector)
        return HK_OK;
    service_cancel_uart();
    hk_result_t result = hk_external_link_retire(&g_link, HK_DEADLINE_IMMEDIATE);
    if(result != HK_OK)
        return result;
    hk_board_ops.external_connector_select(connector);
    result = service_acquire(g_transport, g_uart_baud);
    if(result == HK_OK)
        g_connector = connector;
    else
    {
        hk_board_ops.external_connector_select(g_connector);
        (void)service_acquire(g_transport, g_uart_baud);
    }
    return result;
#else
    return connector == EXTERNAL_LINK_CONNECTOR_DEFAULT ? HK_OK : HK_ERR_CAPABILITY_ABSENT;
#endif
}

hk_result_t external_link_service_set_config(external_link_transport_t transport,
                                             external_link_uart_speed_t speed)
{
    if((transport != EXTERNAL_LINK_I2C && transport != EXTERNAL_LINK_UART) ||
       (unsigned)speed >= EXTERNAL_LINK_UART_SPEED_COUNT)
        return HK_ERR_INVALID_ARGUMENT;
    if(g_borrower)
        return HK_ERR_BUSY;

    const uint32_t baud = s_uart_baud[speed];
    if(g_link.service && transport == EXTERNAL_LINK_I2C && g_transport == transport)
    {
        g_uart_baud = baud;
        return HK_OK;
    }

    service_cancel_uart();
    hk_result_t result;
    if(g_link.service)
    {
        result = service_configure(transport, baud);
        if(result != HK_OK && service_configure(g_transport, g_uart_baud) != HK_OK)
            (void)hk_external_link_retire(&g_link, HK_DEADLINE_IMMEDIATE);
    }
    else
        result = service_acquire(transport, baud);
    if(result != HK_OK)
        return result;

    g_transport = transport;
    g_uart_baud = baud;
    if(g_transport == EXTERNAL_LINK_I2C)
        printf("[LINK] I2C slave 0x32 %s\r\n", link_pin_labels());
    else
        printf("[LINK] UART1 %u %s\r\n", (unsigned)g_uart_baud, link_pin_labels());
    return HK_OK;
}

external_link_transport_t external_link_service_transport(void)
{
    return g_transport;
}

uint32_t external_link_service_uart_baud(void)
{
    return g_uart_baud;
}

hk_result_t external_link_service_claim(uint64_t features, hk_external_link_t *session)
{
    const hk_external_link_service_t *provider = hk_external_link_service();
    if(!session || !features || (features & ~HK_EXTERNAL_LINK_FEATURES_0_1))
        return HK_ERR_INVALID_ARGUMENT;
    if(!provider)
        return HK_ERR_CAPABILITY_ABSENT;
    if(g_borrower || session->service)
        return HK_ERR_BUSY;

    service_cancel_uart();
    hk_result_t result = hk_external_link_retire(&g_link, HK_DEADLINE_IMMEDIATE);
    if(result == HK_OK)
        result = hk_external_link_open(provider, features, session);
    if(result == HK_OK)
        g_borrower = session;
    else
        (void)service_acquire(g_transport, g_uart_baud);
    return result;
}

void external_link_service_restore(const hk_external_link_t *session)
{
    if(!session || session != g_borrower || session->service)
        return;
    g_borrower = NULL;
    (void)service_acquire(g_transport, g_uart_baud);
}

void external_link_service_tick(void)
{
    hk_result_t result;

    if(g_borrower)
        return;
    if(service_acquire(g_transport, g_uart_baud) != HK_OK)
        return;
    if(g_transport == EXTERNAL_LINK_UART)
    {
        hk_link_message_t message;

        if(g_uart_operation.generation != 0U)
        {
            hk_external_link_op_progress_t progress;

            result = hk_external_link_poll(
                &g_link, &g_uart_operation, &progress);
            if(result == HK_PENDING)
                return;
            if(result == HK_OK)
                g_tx_frames++;
            else
                g_bad_frames++;
            g_uart_operation = HK_EXTERNAL_LINK_OP_NONE;
            g_uart_response_length = 0U;
        }
        if(g_uart_response_length != 0U)
        {
            uint64_t now;
            hk_deadline_t deadline;
            hk_buffer_view_t response = {
                g_uart_storage.response, g_uart_response_length, 0U,
                HK_BUFFER_ACCESS_READABLE,
            };

            if(hk_time_now_us(hk_time_service(), &now) != HK_OK ||
               now < g_uart_response_not_before)
                return;
            if(hk_time_deadline_after_us(
                   hk_time_service(),
                   EXTERNAL_LINK_SERVICE_UART_RESPONSE_TIMEOUT_US,
                   &deadline) != HK_OK)
            {
                g_bad_frames++;
                g_uart_response_length = 0U;
                return;
            }
            result = hk_external_link_uart_write_begin(
                &g_link, &response, deadline, NULL,
                &g_uart_operation);
            if(result != HK_PENDING)
            {
                g_bad_frames++;
                g_uart_operation = HK_EXTERNAL_LINK_OP_NONE;
                g_uart_response_length = 0U;
            }
            return;
        }
        if(g_uart_rx_cursor == g_uart_rx_count)
        {
            hk_buffer_view_t view = {
                g_uart_rx_staging, sizeof(g_uart_rx_staging), 0U,
                HK_BUFFER_ACCESS_WRITABLE,
            };
            g_uart_rx_cursor = 0U;
            g_uart_rx_count = 0U;
            result = hk_external_link_uart_read(
                &g_link, &view, &g_uart_rx_count);
            if(result != HK_OK)
            {
                g_bad_frames++;
                return;
            }
            g_rx_bytes += g_uart_rx_count;
        }
        while(g_uart_rx_cursor < g_uart_rx_count)
        {
            if(hk_link_stream_feed(
                   &g_uart_storage.parser,
                   g_uart_rx_staging[g_uart_rx_cursor++], &message))
            {
                handle_uart_message(&message);
                /* The remaining bytes stay staged until the borrowed response
                 * buffer is released by the asynchronous write. */
                break;
            }
        }
        return;
    }

    {
        uint8_t i2c_frame[HK_LINK_MAX_FRAME];
        hk_buffer_view_t rx = {
            i2c_frame, sizeof(i2c_frame), 0U,
            HK_BUFFER_ACCESS_WRITABLE,
        };
        hk_external_link_target_event_t event;

        result = hk_external_link_i2c_target_poll(
            &g_link, &rx, &event);
        if(result == HK_PENDING)
            return;
        if(result != HK_OK)
        {
            g_bad_frames++;
            (void)service_configure(g_transport, g_uart_baud);
            return;
        }
        if(event.type == HK_EXTERNAL_LINK_TARGET_EVENT_WRITE)
        {
            hk_link_message_t message;

            g_rx_bytes += event.received_bytes;
            if(hk_link_frame_decode(
                   i2c_frame, event.received_bytes, &message))
            {
                uint16_t length;
                hk_buffer_view_t tx;

                g_rx_frames++;
                length = make_response(
                    &message, i2c_frame, sizeof(i2c_frame));
                tx = (hk_buffer_view_t){
                    i2c_frame, length, 0U, HK_BUFFER_ACCESS_READABLE,
                };
                if(length != 0U &&
                   hk_external_link_i2c_target_preload_response(
                       &g_link, &tx) == HK_OK)
                    g_tx_frames++;
                else
                    g_bad_frames++;
            }
            else
                g_bad_frames++;
        }
    }
}

void external_link_service_format_info(char *line, size_t line_size)
{
    if(line && line_size)
    {
        snprintf(
            line, line_size,
            "HKLINKINFO mode=%s pins=%s uart=%u i2c=0x32 bytes=%u rx=%u tx=%u bad=%u\r\n",
            g_transport == EXTERNAL_LINK_I2C ? "I2C" : "UART",
            link_pin_labels(),
            (unsigned)g_uart_baud,
            (unsigned)g_rx_bytes, (unsigned)g_rx_frames, (unsigned)g_tx_frames,
            (unsigned)g_bad_frames
        );
    }
}

static uint8_t debug_config_result(hk_result_t result)
{
    if(result == HK_OK)
    {
        char line[128];
        external_link_service_format_info(line, sizeof(line));
        debug_console_write_text(line);
    }
    else
        debug_console_write_text(result == HK_ERR_BUSY ? "HKLINK ERROR BUSY\r\n" :
                                 "HKLINK ERROR configuration\r\n");
    return 1U;
}

uint8_t external_link_service_handle_debug_command(const char *command)
{
    external_link_transport_t transport;
    external_link_uart_speed_t speed;

    if(str_eq_ci(command, "HKLINKINFO"))
        return debug_config_result(HK_OK);
#ifdef IO_EXTERNAL_SPMOD_UART_R
    uint8_t spmod = str_eq_ci(command, "HKLINKSPMOD");
    if(spmod || str_eq_ci(command, "HKLINKGROVE"))
    {
        external_link_connector_t connector = spmod ?
            EXTERNAL_LINK_CONNECTOR_ALTERNATE : EXTERNAL_LINK_CONNECTOR_DEFAULT;
        const hk_result_t result = external_link_service_set_connector(connector);
        if(result == HK_OK)
        {
            settings_set_external_link_connector(connector);
            settings_mark_dirty(1U);
        }
        return debug_config_result(result);
    }
#endif
    if(str_eq_ci(command, "HKLINK9600"))
        speed = EXTERNAL_LINK_UART_SPEED_9600;
    else if(str_eq_ci(command, "HKLINK115200"))
        speed = EXTERNAL_LINK_UART_SPEED_115200;
    else if(str_eq_ci(command, "HKLINK1000000"))
        speed = EXTERNAL_LINK_UART_SPEED_1000000;
    else
        speed = EXTERNAL_LINK_UART_SPEED_COUNT;

    if(speed < EXTERNAL_LINK_UART_SPEED_COUNT)
        transport = EXTERNAL_LINK_UART;
    else
    {
        speed = settings_external_link_uart_speed();
        if(str_eq_ci(command, "HKLINKUART"))
            transport = EXTERNAL_LINK_UART;
        else if(str_eq_ci(command, "HKLINKI2C"))
            transport = EXTERNAL_LINK_I2C;
        else
            return 0U;
    }

    const hk_result_t result = external_link_service_set_config(transport, speed);
    if(result == HK_OK)
    {
        settings_set_external_link_uart_speed(speed);
        settings_set_external_link_transport(transport);
        settings_mark_dirty(1U);
    }
    return debug_config_result(result);
}
