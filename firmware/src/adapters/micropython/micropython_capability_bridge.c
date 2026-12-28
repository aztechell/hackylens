#include "micropython_capability_bridge.h"

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include <hackylens/capability/accelerometer.h>
#include <hackylens/capability/display.h>
#include <hackylens/capability/external_link.h>
#include <hackylens/capability/input.h>
#include <hackylens/capability/lights.h>
#include <hackylens/capability/time.h>
#include <hackylens/capability/vision.h>

#include <hackylens/capability/display_overlay.h>
#include "hackylens_font_1bpp.h"
#include "../../services/audio_service.h"
#include "../../services/external_link_service.h"
#include "../../services/micropython_binding_transport.h"
#include "../../services/micropython_runtime.h"
#include "../../services/settings_lights.h"

#if defined(MICROPYTHON_BINDING_TESTING)
#include "micropython_binding_test_platform.h"
#else
#include "hk_config.h"
#endif
#if HK_LIGHTS_ABLATION
#include "micropython_capability_pressure.h"
#endif

#if HK_ENABLE_APP_MICROPYTHON || HK_ENABLE_CAMERA_FEATURE || HK_ENABLE_APP_KIBBLE_LM
#include "../../core/hk_menu.h"
#include "../../core/hk_screen.h"
#endif
#if HK_ENABLE_APP_MICROPYTHON
#include "../../services/script_sd_store.h"
static const char g_storage_owner;
#endif
#if HK_ENABLE_APP_KIBBLE_LM
#include "../../services/kibble_session.h"
static const char g_kibble_owner;
#endif
#if HK_ENABLE_CAMERA_FEATURE
#include "../../controllers/camera_client_preview.h"
#include "../../services/camera_client.h"
#include "../../services/camera_code_decoder.h"
#include "../../services/camera_data_save.h"
#include "../../services/camera_vision_client.h"

static const char g_camera_owner;
static uint8_t g_camera_presented;
#endif

#if HK_ENABLE_AUDIO_FEATURE
_Static_assert(HK_AUDIO_PCM_MAX_BYTES >= MICROPYTHON_BINDING_RECTS_BYTES,
               "audio mailbox must also fit display batches");
#endif

_Static_assert(sizeof(vision_result_snapshot_t) <= MICROPYTHON_BINDING_MAILBOX_BYTES,
               "vision snapshot must fit the existing binding mailbox");

#define MICROPYTHON_BINDING_RPC_TIMEOUT_US 500000ULL
#define MICROPYTHON_BINDING_CAMERA_OPEN_TIMEOUT_US 2000000ULL
/* A full combined transfer takes about 46 ms on the wire. The main loop
 * also needs time to start the transfer and publish its completion. */
#define MICROPYTHON_BINDING_I2C_TIMEOUT_US 250000ULL
#define MICROPYTHON_BINDING_I2C_HZ 100000U
#define MICROPYTHON_BINDING_UART_BITS_PER_BYTE 10ULL
#define MICROPYTHON_BINDING_UART_MIN_BAUD 1200ULL

#if !defined(MICROPYTHON_BINDING_TESTING)
static hk_result_t binding_input_state(uint32_t *state)
{
    return hk_input_get_state(hk_input_service(), state);
}
#endif

typedef enum
{
    BINDING_EXTERNAL_NONE = 0,
    BINDING_EXTERNAL_UART,
    BINDING_EXTERNAL_I2C,
} binding_external_mode_t;

typedef struct
{
    uint32_t ticket;
    uint32_t run_id;
    hk_external_link_op_t operation;
    uint32_t binding_operation;
    micropython_binding_result_t interruption;
    uint8_t active;
} binding_external_operation_t;

typedef struct
{
    uint32_t ticket;
    uint32_t run_id;
    uint8_t active;
} binding_display_transaction_t;

typedef struct
{
    micropython_binding_control_t *control;
    uint32_t ticket;
    uint32_t run_id;
} binding_display_cancel_context_t;

static uint8_t g_external_owned;
static hk_external_link_t g_external;
static uint32_t g_lights_owned;
static hk_lights_t g_illumination_lights;
static hk_lights_t g_rgb_lights;
static binding_external_mode_t g_external_mode;
static uint32_t g_uart_baud = 115200U;
static binding_external_operation_t g_external_operation;
static binding_display_transaction_t g_display_transaction;
static hk_display_t g_display;
static uint32_t g_display_run_id;
static uint8_t g_display_owned;
static uint8_t g_display_presented;
static uint8_t g_display_batch_started;
#if HK_ENABLE_AUDIO_FEATURE
static uint32_t g_audio_ticket;
static uint32_t g_audio_run_id;
static micropython_binding_result_t g_audio_interruption;
#endif

static micropython_binding_result_t binding_request_status(
    const micropython_binding_control_t *control,
    uint32_t ticket, uint32_t run_id)
{
    if(!control->run_active || control->run_id != run_id || control->cancel_ticket == ticket)
        return MICROPYTHON_BINDING_ERROR_TIMEOUT;
    uint64_t now;
    if(hk_time_now_us(hk_time_service(), &now) != HK_OK)
        return MICROPYTHON_BINDING_ERROR_IO;
    if(now >= control->deadline_us || micropython_runtime_run_cancelled(run_id))
        return MICROPYTHON_BINDING_ERROR_TIMEOUT;
    return MICROPYTHON_BINDING_OK;
}

static uint8_t binding_display_cancelled(const void *context)
{
    const binding_display_cancel_context_t *cancel_context =
        (const binding_display_cancel_context_t *)context;

    return !cancel_context || binding_request_status(
        cancel_context->control, cancel_context->ticket,
        cancel_context->run_id) != MICROPYTHON_BINDING_OK;
}

#if HK_LIGHTS_ABLATION
static uint64_t binding_now_us(void)
{
    uint64_t now = 0U;

    (void)hk_time_now_us(hk_time_service(), &now);
    return now;
}

static hk_lights_pressure_row_t s_pressure_rows[HK_LIGHTS_PRESSURE_ROWS];
static unsigned s_pressure_used;
static unsigned s_pressure_dropped;
static unsigned s_pressure_probes;
static uint8_t s_pressure_armed;

void micropython_lights_pressure_arm(unsigned probes)
{
    s_pressure_used = 0U;
    s_pressure_dropped = 0U;
    s_pressure_probes = probes;
    s_pressure_armed = 1U;
}

unsigned micropython_lights_pressure_read(const hk_lights_pressure_row_t **rows,
                                          unsigned *dropped)
{
    s_pressure_armed = 0U;
    *rows = s_pressure_rows;
    *dropped = s_pressure_dropped;
    return s_pressure_used;
}

static hk_lights_pressure_row_t *probe_light_admission(
    const micropython_binding_control_t *control, uint32_t run_id, uint32_t ticket)
{
    if(!s_pressure_armed || control->operation != MICROPYTHON_BINDING_OP_LED)
        return NULL;
    if(s_pressure_used == HK_LIGHTS_PRESSURE_ROWS)
    {
        ++s_pressure_dropped;
        return NULL;
    }

    uint32_t arguments[6];
    for(unsigned i = 0; i < 6U; ++i)
        arguments[i] = control->arguments[i];
    uint32_t accepted_before = control->accepted_ticket;
    uint32_t input_before = control->input_length;
    uint32_t output_before = control->output_length;
    uint32_t result_before = control->result;
    hk_lights_pressure_row_t *row = &s_pressure_rows[s_pressure_used++];
    *row = (hk_lights_pressure_row_t){
        .run_id = run_id, .ticket = ticket, .complete_before = control->complete_ticket,
        .level = arguments[0], .competing_level = arguments[0] ? 0U : 10U,
    };
    const uint32_t competing[6] = {row->competing_level};
    uint64_t start = s_pressure_probes ? binding_now_us() : 0U;
    for(unsigned index = 0; index < s_pressure_probes; ++index)
    {
        size_t bytes = SIZE_MAX;
        /* Core 0 still owns dispatch of the queued request. The second
         * caller must return at admission while that ticket is outstanding. */
        micropython_binding_result_t result = micropython_binding_call(
            MICROPYTHON_BINDING_OP_LED, competing, NULL, 0U, NULL, 0U, &bytes);
        if(result == MICROPYTHON_BINDING_ERROR_BUSY && bytes == 0U)
            ++row->busy;
    }
    if(s_pressure_probes)
        row->rejection_us = binding_now_us() - start;
    row->unchanged = control->run_active && control->run_id == run_id &&
        control->request_ticket == ticket && control->complete_ticket == row->complete_before &&
        control->accepted_ticket == accepted_before && control->operation == MICROPYTHON_BINDING_OP_LED &&
        control->input_length == input_before && control->output_length == output_before &&
        control->result == result_before;
    for(unsigned i = 0; i < 6U; ++i)
        row->unchanged &= control->arguments[i] == arguments[i];
    return row;
}
#endif

static hk_result_t binding_deadline_after(
    uint64_t duration_us, hk_deadline_t *deadline)
{
    return hk_time_deadline_after_us(
        hk_time_service(), duration_us, deadline);
}

static void binding_sleep_ms(uint32_t duration_ms)
{
    hk_deadline_t wake;

    if(binding_deadline_after((uint64_t)duration_ms * 1000U, &wake) == HK_OK)
        (void)hk_time_sleep_until(
            hk_time_service(), wake, wake, NULL);
}

static uint8_t binding_lights_cancelled(const void *context)
{
    const binding_display_cancel_context_t *cancel_context =
        (const binding_display_cancel_context_t *)context;

    return !cancel_context || binding_request_status(
        cancel_context->control, cancel_context->ticket,
        cancel_context->run_id) != MICROPYTHON_BINDING_OK;
}

static hk_result_t binding_claim_light(uint32_t channel, hk_lights_t *handle)
{
    hk_result_t result;
    if(handle->service)
        return HK_OK;
    settings_lights_suspend(channel);
    result = hk_lights_open(hk_lights_service(), channel, handle);
    if(result != HK_OK)
        settings_lights_restore(channel);
    else
        g_lights_owned |= channel;
    return result;
}

static micropython_binding_result_t binding_lights_result(hk_result_t result)
{
    if(result == HK_OK)
        return MICROPYTHON_BINDING_OK;
    if(result == HK_ERR_INVALID_ARGUMENT || result == HK_ERR_LIMIT)
        return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
    if(result == HK_ERR_CANCELLED || result == HK_ERR_DEADLINE_EXCEEDED)
        return MICROPYTHON_BINDING_ERROR_TIMEOUT;
    if(result == HK_ERR_BUSY)
        return MICROPYTHON_BINDING_ERROR_BUSY;
    return MICROPYTHON_BINDING_ERROR_IO;
}

static uint16_t binding_rgb_level(uint32_t value)
{
    return (uint16_t)((value * 1000U + 127U) / 255U);
}

static void binding_display_stage_reset(uint32_t run_id)
{
    g_display_run_id = run_id;
    g_display_transaction.active = 0U;
    g_display_batch_started = 0U;
    g_display_presented = 0U;
}

static hk_result_t binding_display_begin(void)
{
    if(g_display_batch_started)
        return HK_OK;
    hk_result_t result = hk_display_begin_batch(&g_display);
    g_display_batch_started = result == HK_OK;
    return result;
}

static hk_result_t binding_display_transaction_begin(uint32_t ticket, uint32_t run_id)
{
    hk_result_t result = binding_display_begin();
    if(result == HK_OK)
        result = hk_display_overlay_edit_begin(&g_display);
    if(result == HK_OK)
        g_display_transaction = (binding_display_transaction_t){ticket, run_id, 1U};
    return result;
}

static void binding_display_transaction_finish(uint32_t ticket,
                                               uint32_t run_id,
                                               uint8_t rollback)
{
    if(!g_display_transaction.active ||
       g_display_transaction.ticket != ticket ||
       g_display_transaction.run_id != run_id)
        return;
    (void)hk_display_overlay_edit_finish(&g_display, rollback);
    g_display_transaction.active = 0U;
}

static micropython_binding_result_t binding_display_result(hk_result_t result)
{
    if(result == HK_OK)
        return MICROPYTHON_BINDING_OK;
    if(result == HK_ERR_LIMIT)
        return MICROPYTHON_BINDING_ERROR_LIMIT;
    if(result == HK_ERR_CANCELLED || result == HK_ERR_DEADLINE_EXCEEDED)
        return MICROPYTHON_BINDING_ERROR_TIMEOUT;
    if(result == HK_ERR_BUSY)
        return MICROPYTHON_BINDING_ERROR_BUSY;
    if(result == HK_ERR_CAPABILITY_ABSENT || result == HK_ERR_FEATURE_UNAVAILABLE)
        return MICROPYTHON_BINDING_ERROR_UNAVAILABLE;
    if(result == HK_ERR_INVALID_ARGUMENT || result == HK_ERR_INVALID_STATE)
        return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
    return MICROPYTHON_BINDING_ERROR_IO;
}

static uint16_t binding_display_glyph_count(
    const uint8_t *text, uint32_t size_bytes)
{
    uint16_t count = 0U;
    uint32_t position = 0U;

    while(position < size_bytes)
    {
        uint8_t first = text[position++];
        uint8_t continuation = (first & 0x80U) == 0U ? 0U :
            (first & 0xE0U) == 0xC0U ? 1U :
            (first & 0xF0U) == 0xE0U ? 2U : 3U;
        while(continuation && position < size_bytes &&
              (text[position] & 0xC0U) == 0x80U)
        {
            position++;
            continuation--;
        }
        count++;
    }
    return count;
}

static void binding_complete_request(
    micropython_binding_control_t *control, uint32_t ticket,
    micropython_binding_result_t result, uint8_t cancelled)
{
    control->result = result;
    if(cancelled)
    {
        control->output_length = 0U;
        control->cancel_ack_ticket = ticket;
    }
    micropython_binding_transport_fence();
    control->complete_ticket = ticket;
}

static uint64_t binding_rpc_timeout_us(
    micropython_binding_op_t operation, size_t input_length)
{
    if(operation == MICROPYTHON_BINDING_OP_CAMERA_OPEN)
        return MICROPYTHON_BINDING_CAMERA_OPEN_TIMEOUT_US;
    uint64_t timeout = MICROPYTHON_BINDING_RPC_TIMEOUT_US;

    if(operation == MICROPYTHON_BINDING_OP_UART_WRITE)
    {
        uint64_t wire_us =
            ((uint64_t)input_length * MICROPYTHON_BINDING_UART_BITS_PER_BYTE *
             1000000ULL + MICROPYTHON_BINDING_UART_MIN_BAUD - 1ULL) /
            MICROPYTHON_BINDING_UART_MIN_BAUD;
        timeout += wire_us;
    }
    if(operation == MICROPYTHON_BINDING_OP_AUDIO_PLAY ||
       operation == MICROPYTHON_BINDING_OP_AUDIO_RECORD)
        timeout += 250000ULL;
    if(operation >= MICROPYTHON_BINDING_OP_SD_BEGIN &&
       operation <= MICROPYTHON_BINDING_OP_CAMERA_SAVE_STEP)
        timeout += 2000000ULL;
    return timeout;
}

static void binding_cancel_and_wait(
    micropython_binding_control_t *control, uint32_t ticket)
{
    /* The shared request buffer is single-slot storage.  Keep its lifetime
     * until core 0 publishes completion, which is also the final cancel ack.
     * Core-0 operations are bounded or incremental, so this wait cannot pin
     * the system tick behind a blocking peripheral call. */
    control->cancel_ticket = ticket;
    micropython_binding_transport_fence();
    while(control->complete_ticket != ticket)
        binding_sleep_ms(1U);
    micropython_binding_transport_fence();
}

static micropython_binding_result_t binding_external_result(hk_result_t result)
{
    if(result == HK_OK)
        return MICROPYTHON_BINDING_OK;
    if(result == HK_ERR_CAPABILITY_ABSENT || result == HK_ERR_FEATURE_UNAVAILABLE)
        return MICROPYTHON_BINDING_ERROR_UNAVAILABLE;
    if(result == HK_ERR_INVALID_ARGUMENT ||
       result == HK_ERR_INVALID_STATE || result == HK_ERR_NOT_DECLARED)
        return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
    if(result == HK_ERR_LIMIT)
        return MICROPYTHON_BINDING_ERROR_LIMIT;
    if(result == HK_ERR_BUSY)
        return MICROPYTHON_BINDING_ERROR_BUSY;
    if(result == HK_ERR_CANCELLED || result == HK_ERR_DEADLINE_EXCEEDED)
        return MICROPYTHON_BINDING_ERROR_TIMEOUT;
    return MICROPYTHON_BINDING_ERROR_IO;
}

static hk_result_t binding_claim_external(void)
{
    uint64_t features;
    hk_result_t result;

    if(g_external_owned)
        return HK_OK;
    features =
        HK_EXTERNAL_LINK_FEATURE_UART |
        HK_EXTERNAL_LINK_FEATURE_I2C_CONTROLLER;
    result = external_link_service_claim(features, &g_external);
    if(result != HK_OK)
        return result;
    g_external_owned = 1U;
    return HK_OK;
}

static hk_result_t binding_select_uart(uint32_t baud)
{
    const hk_external_link_uart_config_t config = {
        sizeof(hk_external_link_uart_config_t),
        HK_EXTERNAL_LINK_UART_CONFIG_VERSION, baud, 0U,
    };
    hk_result_t result = binding_claim_external();

    if(result != HK_OK)
        return result;
    if(g_external_mode != BINDING_EXTERNAL_UART || g_uart_baud != baud)
        result = hk_external_link_configure_uart(
            &g_external, &config);
    if(result != HK_OK)
        return result;
    g_uart_baud = baud;
    g_external_mode = BINDING_EXTERNAL_UART;
    return HK_OK;
}

static hk_result_t binding_select_i2c(void)
{
    const hk_external_link_i2c_controller_config_t config = {
        sizeof(hk_external_link_i2c_controller_config_t),
        HK_EXTERNAL_LINK_I2C_CONTROLLER_CONFIG_VERSION,
        MICROPYTHON_BINDING_I2C_HZ, 0U,
    };
    hk_result_t result = binding_claim_external();

    if(result != HK_OK)
        return result;
    if(g_external_mode != BINDING_EXTERNAL_I2C)
        result = hk_external_link_configure_i2c_controller(
            &g_external, &config);
    if(result != HK_OK)
        return result;
    g_external_mode = BINDING_EXTERNAL_I2C;
    return HK_OK;
}

static uint16_t binding_read_le16(const volatile uint8_t *data)
{
    return (uint16_t)(data[0] | ((uint16_t)data[1] << 8));
}

static hk_result_t binding_display_info(hk_display_info_t *info)
{
    hk_result_t result = hk_display_get_info(&g_display, info);
    if(result == HK_OK && (info->width > UINT16_MAX || info->height > UINT16_MAX))
        return HK_ERR_LIMIT;
    return result;
}

static hk_result_t binding_display_records(const volatile uint8_t *data,
                                           uint32_t length,
                                           const hk_display_info_t *info,
                                           uint8_t validate_only)
{
    for(uint32_t offset = 0U; offset < length; offset += MICROPYTHON_BINDING_RECT_BYTES)
    {
        const volatile uint8_t *record = data + offset;
        const hk_display_rect_t rect = {
            binding_read_le16(record), binding_read_le16(record + 2),
            binding_read_le16(record + 4), binding_read_le16(record + 6),
        };
        if((uint32_t)rect.x >= info->width || (uint32_t)rect.y >= info->height ||
           !rect.width || !rect.height)
            return HK_ERR_INVALID_ARGUMENT;
        if(!validate_only)
        {
            hk_result_t result = hk_display_fill_rect(
                &g_display, &rect, binding_read_le16(record + 8));
            if(result != HK_OK)
                return result;
        }
    }
    return HK_OK;
}

static hk_result_t binding_display_commit(micropython_binding_control_t *control,
                                          uint32_t ticket, uint32_t run_id)
{
    binding_display_cancel_context_t context = {control, ticket, run_id};
    hk_cancel_t cancel = {binding_display_cancelled, &context};
    const hk_deadline_t deadline = {control->deadline_us};
    hk_result_t result = binding_display_begin();
    if(result == HK_OK)
        result = hk_display_overlay_present(&g_display, deadline, &cancel, &g_display_presented);
    return result;
}

static size_t binding_input_limit(uint32_t operation)
{
#if HK_ENABLE_AUDIO_FEATURE
    if(operation == MICROPYTHON_BINDING_OP_AUDIO_PLAY)
        return HK_AUDIO_PCM_MAX_BYTES;
#endif
    if(operation == MICROPYTHON_BINDING_OP_DISPLAY_RECTS)
        return MICROPYTHON_BINDING_RECTS_BYTES;
    if(operation == MICROPYTHON_BINDING_OP_DISPLAY_FRAME)
        return MICROPYTHON_BINDING_RECTS_BYTES - MICROPYTHON_BINDING_RECT_BYTES;
    return MICROPYTHON_BINDING_DATA_MAX;
}

void micropython_capability_bridge_release_storage(void)
{
#if HK_ENABLE_APP_MICROPYTHON
    script_sd_abort(&g_storage_owner);
#if HK_ENABLE_CAMERA_FEATURE
    camera_data_save_cancel(&g_camera_owner);
#endif
#endif
}

void micropython_capability_bridge_release_camera(void)
{
#if HK_ENABLE_CAMERA_FEATURE
    camera_data_save_cancel(&g_camera_owner);
    camera_vision_close(&g_camera_owner);
    camera_client_close(&g_camera_owner);
    if(g_camera_presented && hk_screen_get() == SCREEN_MENU)
        menu_render();
    g_camera_presented = 0U;
#endif
}

void micropython_capability_bridge_release_kibble(void)
{
#if HK_ENABLE_APP_KIBBLE_LM
    hk_deadline_t deadline = HK_DEADLINE_IMMEDIATE;
    (void)binding_deadline_after(250000U, &deadline);
    kibble_session_close(&g_kibble_owner, deadline);
#endif
}

uint8_t micropython_capability_bridge_camera_presented(void)
{
#if HK_ENABLE_CAMERA_FEATURE
    return g_camera_presented;
#else
    return 0U;
#endif
}

uint8_t micropython_capability_bridge_display_presented(void)
{
    return g_display_presented;
}

#if HK_ENABLE_APP_MICROPYTHON
static uint8_t binding_is_storage_operation(uint32_t operation)
{
    return operation >= MICROPYTHON_BINDING_OP_SD_BEGIN &&
           operation <= MICROPYTHON_BINDING_OP_CAMERA_SAVE_STEP;
}

static micropython_binding_result_t binding_storage_result(script_sd_result_t result)
{
    switch(result)
    {
    case SCRIPT_SD_OK:
    case SCRIPT_SD_PENDING: return MICROPYTHON_BINDING_OK;
    case SCRIPT_SD_INVALID_NAME: return MICROPYTHON_BINDING_ERROR_SD_NAME;
    case SCRIPT_SD_EXISTS: return MICROPYTHON_BINDING_ERROR_SD_EXISTS;
    case SCRIPT_SD_NO_MEDIA: return MICROPYTHON_BINDING_ERROR_SD_NO_MEDIA;
    case SCRIPT_SD_FULL: return MICROPYTHON_BINDING_ERROR_SD_FULL;
    case SCRIPT_SD_BUSY: return MICROPYTHON_BINDING_ERROR_BUSY;
    case SCRIPT_SD_STALE_FRAME: return MICROPYTHON_BINDING_ERROR_NOT_ACTIVE;
    case SCRIPT_SD_TIMEOUT: return MICROPYTHON_BINDING_ERROR_TIMEOUT;
    default: return MICROPYTHON_BINDING_ERROR_SD_IO;
    }
}

static micropython_binding_result_t binding_storage_execute(
    micropython_binding_control_t *control, uint32_t lease)
{
    const hk_app_t *app = hk_menu_active_app();
    if(hk_screen_get() == SCREEN_APP && (!app || strcmp(app->id, "micropython") != 0))
        return MICROPYTHON_BINDING_ERROR_BUSY;
    activity_note();
    script_sd_result_t result;
    uint8_t *data = (uint8_t *)control->data;
    switch(control->operation)
    {
    case MICROPYTHON_BINDING_OP_SD_BEGIN:
        result = script_sd_begin(&g_storage_owner, (const char *)data, control->input_length, 0U);
        break;
    case MICROPYTHON_BINDING_OP_SD_WRITE:
    {
        size_t accepted;
        result = script_sd_write_until(&g_storage_owner, data, control->input_length, &accepted,
                                        (hk_deadline_t){control->deadline_us});
        control->data[0] = (uint8_t)accepted;
        control->data[1] = (uint8_t)(accepted >> 8U);
        control->output_length = 2U;
        return binding_storage_result(result);
    }
    case MICROPYTHON_BINDING_OP_SD_FINISH:
        result = script_sd_finish_until(&g_storage_owner, (hk_deadline_t){control->deadline_us});
        break;
    case MICROPYTHON_BINDING_OP_SD_CANCEL:
        script_sd_abort(&g_storage_owner);
        return MICROPYTHON_BINDING_OK;
#if HK_ENABLE_CAMERA_FEATURE
    case MICROPYTHON_BINDING_OP_CAMERA_SAVE_BEGIN:
        result = camera_data_save_begin(&g_camera_owner, lease, (const char *)data,
                                         control->input_length);
        break;
    case MICROPYTHON_BINDING_OP_CAMERA_SAVE_STEP:
        result = camera_data_save_step_until(&g_camera_owner, (hk_deadline_t){control->deadline_us});
        break;
#endif
    default:
        (void)lease;
        return MICROPYTHON_BINDING_ERROR_UNAVAILABLE;
    }
    control->data[0] = result == SCRIPT_SD_OK;
    control->output_length = 1U;
    return binding_storage_result(result);
}
#endif

#if HK_ENABLE_CAMERA_FEATURE
static micropython_binding_result_t binding_camera_result(hk_result_t result)
{
    if(result == HK_PENDING)
        return MICROPYTHON_BINDING_OK;
    if(result == HK_ERR_STALE_HANDLE || result == HK_ERR_INVALID_STATE)
        return MICROPYTHON_BINDING_ERROR_NOT_ACTIVE;
    if(result == HK_ERR_FEATURE_UNAVAILABLE)
        return MICROPYTHON_BINDING_ERROR_UNAVAILABLE;
    if(result == HK_ERR_VERSION_INCOMPATIBLE)
        return MICROPYTHON_BINDING_ERROR_MODEL_FORMAT;
    return binding_external_result(result);
}

static hk_result_t binding_camera_present(const uint32_t arguments[6],
                                         const hk_color_rect_t *box)
{
    if(arguments[5] > UINT16_MAX)
        return HK_ERR_INVALID_ARGUMENT;
    hk_result_t result = camera_client_present(&g_camera_owner, arguments[0], box,
                                               (uint16_t)arguments[5]);
    if(result == HK_OK || result == HK_ERR_IO)
        g_camera_presented = 1U;
    return result;
}

static micropython_binding_result_t binding_camera_execute(
    micropython_binding_control_t *control, const uint32_t arguments[6])
{
    uint32_t output[5];
    size_t output_size = 0U;
    hk_result_t result;

    switch(control->operation)
    {
    case MICROPYTHON_BINDING_OP_CAMERA_OPEN:
    {
        const hk_app_t *app = hk_menu_active_app();
        if(g_display_batch_started ||
           (hk_screen_get() == SCREEN_APP && (!app || strcmp(app->id, "micropython") != 0)))
            return MICROPYTHON_BINDING_ERROR_BUSY;
        activity_note();
        result = camera_client_open(&g_camera_owner);
        break;
    }
    case MICROPYTHON_BINDING_OP_CAMERA_CLOSE:
        micropython_capability_bridge_release_camera();
        return MICROPYTHON_BINDING_OK;
    case MICROPYTHON_BINDING_OP_CAMERA_FRAME:
    {
        camera_preview_frame_t frame;
        result = camera_client_acquire(&g_camera_owner, &frame);
        if(result == HK_OK)
        {
            output[0] = frame.lease_id;
            output[1] = frame.rotate ? frame.height : frame.width;
            output[2] = frame.rotate ? frame.width : frame.height;
            output[3] = frame.sequence;
            output_size = 4U * sizeof(uint32_t);
            activity_note();
        }
        break;
    }
    case MICROPYTHON_BINDING_OP_CAMERA_RELEASE:
        result = camera_data_save_holds(&g_camera_owner, arguments[0]) ? HK_ERR_BUSY :
            camera_client_release(&g_camera_owner, arguments[0]);
        break;
    case MICROPYTHON_BINDING_OP_CAMERA_MODEL_OPEN:
    {
        char package[AI_MODEL_PACKAGE_NAME_MAX + 1U];
        size_t length = control->input_length;
        if(length >= sizeof(package) || arguments[0] > UINT8_MAX)
            return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
        for(size_t i = 0U; i < length; i++)
        {
            package[i] = (char)control->data[i];
            if(!package[i])
                return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
        }
        package[length] = '\0';
        activity_note();
        result = camera_vision_open_step(&g_camera_owner, (vision_source_t)arguments[0], package);
        if(result == HK_OK)
        {
            control->data[0] = 1U;
            control->output_length = 1U;
        }
        return binding_camera_result(result);
    }
    case MICROPYTHON_BINDING_OP_CAMERA_MODEL_CLOSE:
        camera_vision_close(&g_camera_owner);
        return MICROPYTHON_BINDING_OK;
    case MICROPYTHON_BINDING_OP_CAMERA_DETECT_SUBMIT:
    {
        /* The inference spans several RPCs, so its outer bound is the run deadline. */
        micropython_runtime_status_t run;
        micropython_runtime_get_status(&run);
        const hk_deadline_t deadline = {run.run_id == control->run_id && run.deadline_us ?
                                        run.deadline_us : UINT64_MAX};
        result = camera_vision_submit_until(&g_camera_owner, arguments[0], deadline);
        break;
    }
    case MICROPYTHON_BINDING_OP_CAMERA_DETECT_POLL:
    {
        vision_result_snapshot_t snapshot;
        result = camera_vision_poll_until(&g_camera_owner, &snapshot, (hk_deadline_t){control->deadline_us});
        if(result == HK_OK)
        {
            const uint8_t *bytes = (const uint8_t *)&snapshot;
            for(size_t i = 0U; i < sizeof(snapshot); i++)
                control->data[i] = bytes[i];
            control->output_length = sizeof(snapshot);
        }
        return binding_camera_result(result);
    }
    case MICROPYTHON_BINDING_OP_CAMERA_CODE_FRAME:
    {
        camera_code_frame_t frame;
        uint8_t *qr_image;
        if(control->input_length != sizeof(qr_image))
            return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
        uint8_t *address_bytes = (uint8_t *)&qr_image;
        for(size_t i = 0U; i < sizeof(qr_image); i++)
            address_bytes[i] = control->data[i];
        result = camera_code_stage(&g_camera_owner, arguments[0],
            (vision_source_t)arguments[1], (uint8_t)arguments[2], qr_image, &frame);
        if(result == HK_OK)
        {
            const uint8_t *bytes = (const uint8_t *)&frame;
            for(size_t i = 0U; i < sizeof(frame); i++)
                control->data[i] = bytes[i];
            control->output_length = sizeof(frame);
        }
        return binding_camera_result(result);
    }
    default:
    {
        for(uint8_t i = 1U; i <= 4U; i++)
        {
            if(arguments[i] > UINT16_MAX)
                return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
        }
        const hk_color_rect_t rect = {
            arguments[1], arguments[2], arguments[3], arguments[4],
        };
        const hk_color_rect_t *region =
            rect.x || rect.y || rect.width || rect.height ? &rect : NULL;
        if(control->operation == MICROPYTHON_BINDING_OP_CAMERA_PRESENT)
        {
            result = binding_camera_present(arguments, region);
            break;
        }
        if(control->input_length != 6U)
            return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
        const hk_color_threshold_t threshold = {
            control->data[0], control->data[1], control->data[2],
            control->data[3], control->data[4], control->data[5],
        };
        hk_color_blob_t blob;
        result = camera_client_find_color(
            &g_camera_owner, arguments[0], region, &threshold, arguments[5], &blob);
        if(result == HK_OK && blob.pixels)
        {
            output[0] = blob.bounds.x;
            output[1] = blob.bounds.y;
            output[2] = blob.bounds.width;
            output[3] = blob.bounds.height;
            output[4] = blob.pixels;
            output_size = sizeof(output);
        }
        break;
    }
    }

    const uint8_t *bytes = (const uint8_t *)output;
    for(size_t i = 0U; i < output_size; i++)
        control->data[i] = bytes[i];
    control->output_length = output_size;
    return binding_camera_result(result);
}
#endif

#if HK_ENABLE_AUDIO_FEATURE
static micropython_binding_result_t binding_audio_result(hk_result_t result)
{
    if(result == HK_ERR_FEATURE_UNAVAILABLE)
        return MICROPYTHON_BINDING_ERROR_UNAVAILABLE;
    return binding_external_result(result);
}

static void binding_audio_progress(micropython_binding_control_t *control)
{
    uint32_t ticket = g_audio_ticket;
    if(g_audio_interruption == MICROPYTHON_BINDING_OK)
        g_audio_interruption = binding_request_status(control, ticket, g_audio_run_id);
    uint8_t cancelled = g_audio_interruption != MICROPYTHON_BINDING_OK;
    hk_result_t result = cancelled ?
        audio_service_cancel_until(HK_AUDIO_OWNER_PYTHON, (hk_deadline_t){control->deadline_us}) :
        audio_service_poll(HK_AUDIO_OWNER_PYTHON);

    if(result == HK_PENDING)
        return;
    if(result == HK_OK && control->operation == MICROPYTHON_BINDING_OP_AUDIO_RECORD)
        control->output_length = control->arguments[0];
    g_audio_ticket = 0U;
    binding_complete_request(control, ticket, cancelled ? g_audio_interruption : binding_audio_result(result), cancelled);
}
#endif

#if HK_ENABLE_APP_KIBBLE_LM
static micropython_binding_result_t binding_kibble_execute(
    micropython_binding_control_t *control, uint32_t seed)
{
    switch(control->operation)
    {
    case MICROPYTHON_BINDING_OP_KIBBLE_OPEN:
    {
        const hk_app_t *app = hk_menu_active_app();
        if(hk_screen_get() == SCREEN_APP && (!app || strcmp(app->id, "micropython") != 0))
            return MICROPYTHON_BINDING_ERROR_BUSY;
        const char *status;
        hk_result_t result = kibble_session_open_step(&g_kibble_owner, &status);
        if(result == HK_PENDING)
            return MICROPYTHON_BINDING_OK;
        if(result == HK_OK)
        {
            control->data[0] = 1U;
            control->output_length = 1U;
        }
        else if(result == HK_ERR_IO)
        {
            size_t length = strlen(status) + 1U;
            if(length <= MICROPYTHON_BINDING_KIBBLE_STATUS_BYTES)
            {
                for(size_t i = 0U; i < length; ++i)
                    control->data[i] = (uint8_t)status[i];
                control->output_length = (uint32_t)length;
            }
        }
        return binding_external_result(result);
    }
    case MICROPYTHON_BINDING_OP_KIBBLE_START:
    {
        char prompt[HK_KIBBLE_PROMPT_MAX + 1U];
        size_t length = control->input_length;
        if(!length || length >= sizeof(prompt))
            return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
        for(size_t i = 0U; i < length; ++i)
        {
            uint8_t ch = control->data[i];
            if(ch < 32U || ch > 126U)
                return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
            prompt[i] = (char)ch;
        }
        prompt[length] = '\0';
        return binding_external_result(kibble_session_start(&g_kibble_owner, prompt, seed));
    }
    case MICROPYTHON_BINDING_OP_KIBBLE_POLL:
    {
        hk_kibble_token_t token;
        hk_result_t result = kibble_session_poll(&g_kibble_owner, &token);
        if(result == HK_PENDING)
            return MICROPYTHON_BINDING_OK;
        if(result == HK_OK)
        {
            const uint8_t *bytes = (const uint8_t *)&token;
            for(size_t i = 0U; i < sizeof(token); ++i)
                control->data[i] = bytes[i];
            control->output_length = sizeof(token);
        }
        return binding_external_result(result);
    }
    case MICROPYTHON_BINDING_OP_KIBBLE_CLOSE:
        micropython_capability_bridge_release_kibble();
        return MICROPYTHON_BINDING_OK;
    default:
        return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
    }
}
#endif

static void binding_cancel_owned_operation(uint32_t operation)
{
    (void)operation;
#if HK_ENABLE_APP_MICROPYTHON
    if(binding_is_storage_operation(operation))
        micropython_capability_bridge_release_storage();
#endif
#if HK_ENABLE_APP_KIBBLE_LM
    if(operation >= MICROPYTHON_BINDING_OP_KIBBLE_OPEN &&
       operation <= MICROPYTHON_BINDING_OP_KIBBLE_CLOSE)
        micropython_capability_bridge_release_kibble();
#endif
}

static micropython_binding_result_t binding_execute(
    micropython_binding_control_t *control,
    uint32_t ticket, uint32_t run_id)
{
    uint32_t op = control->operation;
    uint32_t a[6];
    uint32_t input_length = control->input_length;

    for(uint8_t i = 0U; i < 6U; i++)
        a[i] = control->arguments[i];
    control->output_length = 0U;
    if(input_length > binding_input_limit(op))
        return MICROPYTHON_BINDING_ERROR_LIMIT;
    const micropython_binding_result_t interruption = binding_request_status(control, ticket, run_id);
    if(interruption != MICROPYTHON_BINDING_OK)
        return interruption;

#if HK_ENABLE_APP_MICROPYTHON
    if(binding_is_storage_operation(op))
        return binding_storage_execute(control, a[0]);
#endif

    switch(op)
    {
    case MICROPYTHON_BINDING_OP_KIBBLE_OPEN:
    case MICROPYTHON_BINDING_OP_KIBBLE_START:
    case MICROPYTHON_BINDING_OP_KIBBLE_POLL:
    case MICROPYTHON_BINDING_OP_KIBBLE_CLOSE:
#if HK_ENABLE_APP_KIBBLE_LM
        return binding_kibble_execute(control, a[0]);
#else
        return MICROPYTHON_BINDING_ERROR_UNAVAILABLE;
#endif
    case MICROPYTHON_BINDING_OP_CAMERA_OPEN:
    case MICROPYTHON_BINDING_OP_CAMERA_CLOSE:
    case MICROPYTHON_BINDING_OP_CAMERA_FRAME:
    case MICROPYTHON_BINDING_OP_CAMERA_RELEASE:
    case MICROPYTHON_BINDING_OP_CAMERA_FIND_COLOR:
    case MICROPYTHON_BINDING_OP_CAMERA_PRESENT:
    case MICROPYTHON_BINDING_OP_CAMERA_MODEL_OPEN:
    case MICROPYTHON_BINDING_OP_CAMERA_MODEL_CLOSE:
    case MICROPYTHON_BINDING_OP_CAMERA_DETECT_SUBMIT:
    case MICROPYTHON_BINDING_OP_CAMERA_DETECT_POLL:
    case MICROPYTHON_BINDING_OP_CAMERA_CODE_FRAME:
#if HK_ENABLE_CAMERA_FEATURE
        return binding_camera_execute(control, a);
#else
        return MICROPYTHON_BINDING_ERROR_UNAVAILABLE;
#endif
    case MICROPYTHON_BINDING_OP_VISION_RESULTS:
    {
        vision_result_snapshot_t snapshot;
        hk_vision_read(&snapshot);
        const uint8_t *bytes = (const uint8_t *)&snapshot;
        for(size_t i = 0U; i < sizeof(snapshot); i++)
            control->data[i] = bytes[i];
        control->output_length = sizeof(snapshot);
        return MICROPYTHON_BINDING_OK;
    }
    case MICROPYTHON_BINDING_OP_ACCELEROMETER_AVAILABLE:
        control->data[0] = hk_accelerometer_service() != NULL;
        control->output_length = 1U;
        return MICROPYTHON_BINDING_OK;
    case MICROPYTHON_BINDING_OP_ACCELEROMETER_READ:
    {
        hk_acceleration_t sample;
        hk_result_t result = hk_accelerometer_read(hk_accelerometer_service(), &sample);
        if(result == HK_ERR_CAPABILITY_ABSENT)
            return MICROPYTHON_BINDING_ERROR_UNAVAILABLE;
        if(result == HK_PENDING)
            return MICROPYTHON_BINDING_OK;
        if(result != HK_OK)
            return MICROPYTHON_BINDING_ERROR_IO;
        const int16_t axes[] = {sample.x_mg, sample.y_mg, sample.z_mg};
        const uint8_t *bytes = (const uint8_t *)axes;
        for(size_t i = 0U; i < sizeof(axes); i++)
            control->data[i] = bytes[i];
        control->output_length = sizeof(axes);
        return MICROPYTHON_BINDING_OK;
    }
    case MICROPYTHON_BINDING_OP_AUDIO_AVAILABLE:
#if HK_ENABLE_AUDIO_FEATURE
        control->data[0] = audio_service_available();
#else
        control->data[0] = 0U;
#endif
        control->output_length = 1U;
        return MICROPYTHON_BINDING_OK;
    case MICROPYTHON_BINDING_OP_AUDIO_PLAY:
    case MICROPYTHON_BINDING_OP_AUDIO_RECORD:
#if HK_ENABLE_AUDIO_FEATURE
    {
        uint8_t playback = op == MICROPYTHON_BINDING_OP_AUDIO_PLAY;
        hk_result_t result = audio_service_begin(
            HK_AUDIO_OWNER_PYTHON,
            playback ? HK_AUDIO_PLAY : HK_AUDIO_RECORD,
            control->data, playback ? input_length : a[0]);
        if(result == HK_PENDING)
        {
            g_audio_ticket = ticket;
            g_audio_run_id = run_id;
            g_audio_interruption = MICROPYTHON_BINDING_OK;
            return MICROPYTHON_BINDING_ERROR_BUSY;
        }
        return binding_audio_result(result);
    }
#else
        return MICROPYTHON_BINDING_ERROR_UNAVAILABLE;
#endif
    case MICROPYTHON_BINDING_OP_BUTTONS:
    {
#if defined(MICROPYTHON_BINDING_TESTING)
        uint32_t buttons = hk_input_state();
#else
        uint32_t buttons = 0U;
        if(binding_input_state(&buttons) != HK_OK)
            return MICROPYTHON_BINDING_ERROR_IO;
#endif
        control->data[0] = (uint8_t)buttons;
        control->data[1] = (uint8_t)(buttons >> 8);
        control->data[2] = (uint8_t)(buttons >> 16);
        control->data[3] = (uint8_t)(buttons >> 24);
        control->output_length = 4U;
        return MICROPYTHON_BINDING_OK;
    }
    case MICROPYTHON_BINDING_OP_DISPLAY_CLEAR:
    {
        hk_result_t result;

        if(!g_display_owned || g_display_run_id != run_id ||
           a[0] > 0xFFFFU)
            return MICROPYTHON_BINDING_ERROR_NOT_ACTIVE;
        result = binding_display_transaction_begin(ticket, run_id);
        if(result != HK_OK)
            return binding_display_result(result);
        /* clear() starts a fresh staged frame.  The currently presented
         * overlay remains visible until an explicit successful present(). */
        uint16_t color = (uint16_t)a[0];
        result = hk_display_overlay_replace(&g_display, &color);
        return binding_display_result(result);
    }
    case MICROPYTHON_BINDING_OP_DISPLAY_TEXT:
    {
        hk_display_info_t info;
        hk_display_rect_t bounds;
        hk_result_t result;
        uint32_t width;

        if(!g_display_owned || g_display_run_id != run_id)
            return MICROPYTHON_BINDING_ERROR_NOT_ACTIVE;
        if(a[2] > UINT16_MAX || a[3] > UINT16_MAX)
            return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
        result = binding_display_info(&info);
        if(result != HK_OK)
            return binding_display_result(result);
        if(a[0] >= info.width || a[1] >= info.height)
            return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
        result = binding_display_transaction_begin(ticket, run_id);
        if(result != HK_OK)
            return binding_display_result(result);
        width = (uint32_t)binding_display_glyph_count(
                    (const uint8_t *)control->data, input_length) *
                HACKYLENS_FONT_W;
        if(width > info.width - a[0])
            width = info.width - a[0];
        bounds = (hk_display_rect_t){
            (int32_t)a[0], (int32_t)a[1], width,
            HACKYLENS_FONT_H,
        };
        result = hk_display_fill_rect(
            &g_display, &bounds, (uint16_t)a[3]);
        if(result == HK_OK)
            result = hk_display_text(
                &g_display, &bounds,
                (const char *)control->data, input_length,
                (uint16_t)a[2]);
        return binding_display_result(result);
    }
    case MICROPYTHON_BINDING_OP_DISPLAY_RECT:
    {
        hk_display_info_t info;
        hk_display_rect_t rect;
        hk_result_t result;

        if(!g_display_owned || g_display_run_id != run_id)
            return MICROPYTHON_BINDING_ERROR_NOT_ACTIVE;
        if(!a[2] || !a[3] || a[2] > UINT16_MAX || a[3] > UINT16_MAX || a[4] > UINT16_MAX)
            return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
        result = binding_display_info(&info);
        if(result != HK_OK)
            return binding_display_result(result);
        if(a[0] >= info.width || a[1] >= info.height)
            return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
        result = binding_display_transaction_begin(ticket, run_id);
        if(result != HK_OK)
            return binding_display_result(result);
        rect = (hk_display_rect_t){
            (int32_t)a[0], (int32_t)a[1], a[2], a[3],
        };
        result = a[5] ?
            hk_display_fill_rect(
                &g_display, &rect, (uint16_t)a[4]) :
            hk_display_stroke_rect(
                &g_display, &rect, (uint16_t)a[4]);
        return binding_display_result(result);
    }
    case MICROPYTHON_BINDING_OP_DISPLAY_SIZE:
    {
        hk_display_info_t info;
        hk_result_t result;

        if(!g_display_owned || g_display_run_id != run_id)
            return MICROPYTHON_BINDING_ERROR_NOT_ACTIVE;
        result = binding_display_info(&info);
        if(result != HK_OK)
            return binding_display_result(result);
        control->data[0] = (uint8_t)info.width;
        control->data[1] = (uint8_t)(info.width >> 8);
        control->data[2] = (uint8_t)info.height;
        control->data[3] = (uint8_t)(info.height >> 8);
        control->output_length = 4U;
        return MICROPYTHON_BINDING_OK;
    }
    case MICROPYTHON_BINDING_OP_DISPLAY_RECTS:
    {
        hk_display_info_t info;
        hk_result_t result;
        if(!g_display_owned || g_display_run_id != run_id)
            return MICROPYTHON_BINDING_ERROR_NOT_ACTIVE;
        if(input_length % MICROPYTHON_BINDING_RECT_BYTES != 0U)
            return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
        result = binding_display_info(&info);
        if(result == HK_OK)
            result = binding_display_records(control->data, input_length, &info, 1U);
        if(result != HK_OK)
            return binding_display_result(result);
        result = binding_display_transaction_begin(ticket, run_id);
        if(result == HK_OK)
            result = binding_display_records(control->data, input_length, &info, 0U);
        return binding_display_result(result);
    }
    case MICROPYTHON_BINDING_OP_DISPLAY_FRAME:
    {
        hk_display_info_t info;
        hk_result_t result;

        if(!g_display_owned || g_display_run_id != run_id)
            return MICROPYTHON_BINDING_ERROR_NOT_ACTIVE;
        if(a[0] > 0xffffU ||
           input_length % MICROPYTHON_BINDING_RECT_BYTES != 0U)
            return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
        result = binding_display_info(&info);
        if(result == HK_OK)
            result = binding_display_records(control->data, input_length, &info, 1U);
        if(result != HK_OK)
            return binding_display_result(result);
        const micropython_binding_result_t interrupted = binding_request_status(control, ticket, run_id);
        if(interrupted != MICROPYTHON_BINDING_OK)
            return interrupted;
        result = binding_display_begin();
        if(result != HK_OK)
            return binding_display_result(result);
        uint16_t color = (uint16_t)a[0];
        result = hk_display_overlay_replace(&g_display, &color);
        if(result == HK_OK)
            result = binding_display_records(control->data, input_length, &info, 0U);
        if(result != HK_OK)
        {
            (void)hk_display_overlay_replace(&g_display, NULL);
            return binding_display_result(result);
        }
        return binding_display_result(binding_display_commit(control, ticket, run_id));
    }
    case MICROPYTHON_BINDING_OP_DISPLAY_PRESENT:
    {
        if(!g_display_owned || g_display_run_id != run_id)
            return MICROPYTHON_BINDING_ERROR_NOT_ACTIVE;
        return binding_display_result(binding_display_commit(control, ticket, run_id));
    }
    case MICROPYTHON_BINDING_OP_LED:
    {
        binding_display_cancel_context_t cancel_context = {
            control, ticket, run_id,
        };
        hk_cancel_t cancel = {
            binding_lights_cancelled, &cancel_context,
        };
        hk_result_t result;
        uint8_t already_owned =
            (g_lights_owned & HK_LIGHTS_CHANNEL_ILLUMINATION) != 0U;

        if(a[0] > 100U)
            return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
        result = binding_claim_light(
            HK_LIGHTS_CHANNEL_ILLUMINATION, &g_illumination_lights);
        if(result == HK_OK)
            result = hk_lights_set_level(
                &g_illumination_lights,
                HK_LIGHTS_CHANNEL_ILLUMINATION, (uint16_t)a[0] * 10U,
                HK_DEADLINE_IMMEDIATE, &cancel);
        if(result != HK_OK && !already_owned &&
           g_illumination_lights.service)
        {
            (void)hk_lights_retire(&g_illumination_lights, HK_DEADLINE_IMMEDIATE);
            g_lights_owned &= ~HK_LIGHTS_CHANNEL_ILLUMINATION;
            settings_lights_restore(HK_LIGHTS_CHANNEL_ILLUMINATION);
        }
        return binding_lights_result(result);
    }
    case MICROPYTHON_BINDING_OP_RGB:
    {
        binding_display_cancel_context_t cancel_context = {
            control, ticket, run_id,
        };
        hk_cancel_t cancel = {
            binding_lights_cancelled, &cancel_context,
        };
        hk_result_t result;
        uint8_t already_owned =
            (g_lights_owned & HK_LIGHTS_CHANNEL_RGB) != 0U;

        if(a[0] > 255U || a[1] > 255U || a[2] > 255U)
            return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
        result = binding_claim_light(
            HK_LIGHTS_CHANNEL_RGB, &g_rgb_lights);
        if(result == HK_OK)
            result = hk_lights_set_rgb(
                &g_rgb_lights,
                binding_rgb_level(a[0]), binding_rgb_level(a[1]),
                binding_rgb_level(a[2]), HK_DEADLINE_IMMEDIATE, &cancel);
        if(result != HK_OK && !already_owned &&
           g_rgb_lights.service)
        {
            (void)hk_lights_retire(&g_rgb_lights, HK_DEADLINE_IMMEDIATE);
            g_lights_owned &= ~HK_LIGHTS_CHANNEL_RGB;
            settings_lights_restore(HK_LIGHTS_CHANNEL_RGB);
        }
        return binding_lights_result(result);
    }
    case MICROPYTHON_BINDING_OP_UART_INIT:
        if(a[0] < 1200U || a[0] > 2000000U)
            return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
        return binding_external_result(binding_select_uart(a[0]));
    case MICROPYTHON_BINDING_OP_UART_WRITE:
        /* UART writes are started and advanced incrementally by the service
         * tick so the core-0 main loop never waits for TX FIFO space. */
        return MICROPYTHON_BINDING_ERROR_BUSY;
    case MICROPYTHON_BINDING_OP_UART_READ:
    {
        hk_buffer_view_t rx;
        uint32_t received = 0U;
        hk_result_t result;

        uint32_t capacity = a[0];
        if(capacity > MICROPYTHON_BINDING_DATA_MAX)
            return MICROPYTHON_BINDING_ERROR_LIMIT;
        result = binding_select_uart(g_uart_baud);
        rx = (hk_buffer_view_t){
            (void *)control->data, capacity, 0U, HK_BUFFER_ACCESS_WRITABLE,
        };
        if(result == HK_OK)
            result = hk_external_link_uart_read(
                &g_external, &rx, &received);
        control->output_length = received;
        return binding_external_result(result);
    }
    case MICROPYTHON_BINDING_OP_I2C_WRITE:
    case MICROPYTHON_BINDING_OP_I2C_READ:
        return MICROPYTHON_BINDING_ERROR_BUSY;
    default:
        return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
    }
}

static void binding_external_operation_reset(void)
{
    memset(&g_external_operation, 0, sizeof(g_external_operation));
}

static micropython_binding_result_t binding_external_operation_start(
    micropython_binding_control_t *control, uint32_t ticket, uint32_t run_id)
{
    hk_external_link_i2c_transfer_t transfer = {
        sizeof(hk_external_link_i2c_transfer_t),
        HK_EXTERNAL_LINK_I2C_TRANSFER_VERSION,
        0U, 0U,
        {NULL, 0U, 0U, HK_BUFFER_ACCESS_READABLE},
        {NULL, 0U, 0U, HK_BUFFER_ACCESS_WRITABLE},
        0U,
    };
    hk_buffer_view_t tx = {
        (void *)control->data, control->input_length, 0U,
        HK_BUFFER_ACCESS_READABLE,
    };
    const hk_deadline_t deadline = {control->deadline_us};
    hk_result_t result;
    uint32_t binding_operation = control->operation;
    uint32_t address = control->arguments[0];

    if(binding_operation == MICROPYTHON_BINDING_OP_UART_WRITE)
    {
        if(control->input_length == 0U)
            return MICROPYTHON_BINDING_OK;
        result = binding_select_uart(g_uart_baud);
        if(result == HK_OK)
            result = hk_external_link_uart_write_begin(
                &g_external, &tx, deadline, NULL,
                &g_external_operation.operation);
    }
    else
    {
        uint32_t read_size = binding_operation ==
            MICROPYTHON_BINDING_OP_I2C_READ ? control->arguments[1] : 0U;

        if(address == 0U || address > 0x7fU ||
           read_size > MICROPYTHON_BINDING_DATA_MAX)
            return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
        if(control->input_length == 0U && read_size == 0U)
            return MICROPYTHON_BINDING_OK;
        hk_deadline_t wire_deadline;
        if(binding_deadline_after(MICROPYTHON_BINDING_I2C_TIMEOUT_US, &wire_deadline) != HK_OK)
            return MICROPYTHON_BINDING_ERROR_IO;
        if(deadline.at_us < wire_deadline.at_us)
            wire_deadline = deadline;
        result = binding_select_i2c();
        transfer.address = (uint16_t)address;
        transfer.tx = tx;
        transfer.rx = (hk_buffer_view_t){
            (void *)control->data, read_size, 0U,
            HK_BUFFER_ACCESS_WRITABLE,
        };
        if(result == HK_OK)
            result = hk_external_link_i2c_transfer_begin(
                &g_external, &transfer, wire_deadline, NULL,
                &g_external_operation.operation);
    }
    if(result != HK_PENDING)
        return binding_external_result(result);
    g_external_operation.ticket = ticket;
    g_external_operation.run_id = run_id;
    g_external_operation.binding_operation = binding_operation;
    g_external_operation.active = 1U;
    return MICROPYTHON_BINDING_ERROR_BUSY;
}

static void binding_external_operation_progress(
    micropython_binding_control_t *control)
{
    hk_external_link_op_progress_t progress;
    uint32_t ticket = g_external_operation.ticket;
    hk_result_t result = HK_PENDING;

    if(!g_external_operation.active)
        return;
    micropython_binding_result_t interruption = g_external_operation.interruption;
    if(interruption == MICROPYTHON_BINDING_OK)
        interruption = binding_request_status(control, ticket, g_external_operation.run_id);
    uint32_t reported_bytes = 0U;
    /* Drain current I2C progress within the original request deadline. */
    while(interruption == MICROPYTHON_BINDING_OK)
    {
        result = hk_external_link_poll(
            &g_external, &g_external_operation.operation, &progress);
        if(result != HK_PENDING || g_external_operation.binding_operation == MICROPYTHON_BINDING_OP_UART_WRITE)
            break;
        uint32_t completed_bytes = progress.tx_completed_bytes + progress.rx_completed_bytes;
        if(completed_bytes <= reported_bytes)
            break;
        reported_bytes = completed_bytes;
        interruption = binding_request_status(control, ticket, g_external_operation.run_id);
    }
    uint8_t cancelled = interruption != MICROPYTHON_BINDING_OK;
    if(cancelled)
    {
        /* A provider can defer retirement. Subsequent ticks only cancel. */
        g_external_operation.interruption = interruption;
        result = hk_external_link_cancel(&g_external, &g_external_operation.operation, &progress);
    }
    if(result == HK_PENDING)
        return;
    if(result == HK_OK &&
       g_external_operation.binding_operation ==
           MICROPYTHON_BINDING_OP_I2C_READ)
        control->output_length = progress.rx_completed_bytes;
    binding_external_operation_reset();
    binding_complete_request(control, ticket, cancelled ? interruption : binding_external_result(result), cancelled);
}

static void binding_external_operation_cancel(void)
{
    hk_external_link_op_progress_t progress;

    if(g_external_operation.active && g_external_owned)
    {
        (void)hk_external_link_cancel(
            &g_external,
            &g_external_operation.operation, &progress);
    }
    binding_external_operation_reset();
}

void micropython_capability_bridge_prepare(uint32_t run_id)
{
    micropython_binding_control_t *control = micropython_binding_transport_control();
    hk_result_t display_result = HK_ERR_STALE_HANDLE;

    control->run_active = 0U;
    control->run_id = run_id;
    control->request_ticket = 0U;
    control->accepted_ticket = 0U;
    control->cancel_ticket = 0U;
    control->cancel_ack_ticket = 0U;
    control->complete_ticket = 0U;
    control->operation = 0U;
    control->input_length = 0U;
    control->output_length = 0U;
    control->result = MICROPYTHON_BINDING_OK;
    control->deadline_us = 0U;
    g_external_owned = 0U;
    g_external = (hk_external_link_t){0};
    g_lights_owned = 0U;
    g_external_mode = BINDING_EXTERNAL_NONE;
    g_uart_baud = 115200U;
    binding_external_operation_reset();
    binding_display_stage_reset(run_id);
    display_result = hk_display_open(
        hk_display_service(), HK_DISPLAY_PLANE_OVERLAY, &g_display);
    if(display_result != HK_OK && g_display.service)
        (void)hk_display_retire(&g_display, HK_DEADLINE_IMMEDIATE);
    g_display_owned = display_result == HK_OK;
    micropython_binding_transport_fence();
    control->run_active = 1U;
}

void micropython_capability_bridge_tick(void)
{
    micropython_binding_control_t *control = micropython_binding_transport_control();
    uint32_t ticket;
    uint32_t run_id;
    micropython_binding_result_t result;
    uint8_t cancelled;

    if(!control->run_active)
        return;
#if HK_ENABLE_CAMERA_FEATURE
    if(camera_client_is_open(&g_camera_owner) && !micropython_runtime_run_cancelled(control->run_id))
        camera_client_tick(&g_camera_owner);
#endif
#if HK_ENABLE_AUDIO_FEATURE
    if(g_audio_ticket)
    {
        binding_audio_progress(control);
        return;
    }
#endif
    if(g_external_operation.active)
    {
        binding_external_operation_progress(control);
        return;
    }
    ticket = control->request_ticket;
    if(ticket == control->complete_ticket)
        return;
    micropython_binding_transport_fence();
    run_id = control->run_id;
    micropython_binding_result_t interruption = binding_request_status(control, ticket, run_id);
    if(interruption != MICROPYTHON_BINDING_OK)
    {
        binding_cancel_owned_operation(control->operation);
        binding_complete_request(control, ticket, interruption, 1U);
        return;
    }
#if HK_LIGHTS_ABLATION
    hk_lights_pressure_row_t *pressure = probe_light_admission(control, run_id, ticket);
    uint64_t pressure_dispatch_start = pressure ? binding_now_us() : 0U;
#endif
    control->accepted_ticket = ticket;
    micropython_binding_transport_fence();
    if(control->input_length > binding_input_limit(control->operation))
    {
        binding_complete_request(control, ticket,
                                 MICROPYTHON_BINDING_ERROR_LIMIT, 0U);
        return;
    }
    if(control->operation == MICROPYTHON_BINDING_OP_UART_WRITE ||
       control->operation == MICROPYTHON_BINDING_OP_I2C_WRITE ||
       control->operation == MICROPYTHON_BINDING_OP_I2C_READ)
    {
        result = binding_external_operation_start(control, ticket, run_id);
        if(g_external_operation.active)
        {
            binding_external_operation_progress(control);
            return;
        }
        binding_complete_request(control, ticket, result, 0U);
        return;
    }
    result = binding_execute(control, ticket, run_id);
#if HK_ENABLE_AUDIO_FEATURE
    if(g_audio_ticket)
        return;
#endif
    interruption = binding_request_status(control, ticket, run_id);
    cancelled = interruption != MICROPYTHON_BINDING_OK;
    binding_display_transaction_finish(
        ticket, run_id,
        (uint8_t)(cancelled || result != MICROPYTHON_BINDING_OK));
    if(cancelled)
    {
        binding_cancel_owned_operation(control->operation);
        if(result == MICROPYTHON_BINDING_OK || result == MICROPYTHON_BINDING_ERROR_TIMEOUT)
            result = interruption;
    }
#if HK_LIGHTS_ABLATION
    if(pressure)
    {
        pressure->completed_result = result;
        pressure->dispatch_us = binding_now_us() - pressure_dispatch_start;
    }
#endif
    binding_complete_request(control, ticket, result, cancelled);
}

hk_result_t micropython_capability_bridge_cleanup(void)
{
    micropython_binding_control_t *control = micropython_binding_transport_control();

    hk_deadline_t deadline = {UINT64_MAX};
    hk_result_t first = binding_deadline_after(MICROPYTHON_BINDING_RPC_TIMEOUT_US, &deadline);
    hk_result_t result;
    if(first != HK_OK)
        deadline.at_us = UINT64_MAX;
    control->run_active = 0U;
    micropython_binding_transport_fence();
    micropython_capability_bridge_release_storage();
    micropython_capability_bridge_release_camera();
    micropython_capability_bridge_release_kibble();
#if HK_ENABLE_AUDIO_FEATURE
    hk_deadline_t audio_deadline = deadline;
    if(g_audio_ticket && control->deadline_us < audio_deadline.at_us)
        audio_deadline.at_us = control->deadline_us;
    result = audio_service_cancel_until(HK_AUDIO_OWNER_PYTHON, audio_deadline);
    if(first == HK_OK) first = result;
    g_audio_ticket = 0U;
#endif
    if(control->request_ticket != control->complete_ticket)
    {
        uint32_t ticket = control->request_ticket;
        control->cancel_ticket = ticket;
        binding_external_operation_cancel();
        binding_complete_request(control, ticket,
                                 MICROPYTHON_BINDING_ERROR_NOT_ACTIVE, 1U);
    }
    else
        binding_external_operation_cancel();
    if(g_external_owned)
    {
        result = hk_external_link_retire(
            &g_external, deadline);
        if(first == HK_OK) first = result;
        g_external_owned = 0U;
        external_link_service_restore(&g_external);
    }
    result = hk_lights_retire(&g_illumination_lights, deadline);
    if(first == HK_OK) first = result;
    result = hk_lights_retire(&g_rgb_lights, deadline);
    if(first == HK_OK) first = result;
    settings_lights_restore(g_lights_owned);
    if(g_display_owned)
    {
        result = hk_display_retire(&g_display, deadline);
        if(first == HK_OK) first = result;
        g_display_owned = 0U;
    }
    g_lights_owned = 0U;
    if(!g_external_owned) g_external_mode = BINDING_EXTERNAL_NONE;
    binding_display_stage_reset(0U);
    return first;
}

micropython_binding_result_t micropython_binding_call(
    micropython_binding_op_t operation, const uint32_t arguments[6],
    const uint8_t *input, size_t input_length,
    uint8_t *output, size_t output_capacity, size_t *output_length)
{
    micropython_binding_control_t *control = micropython_binding_transport_control();
    uint32_t ticket;
    hk_deadline_t deadline;
    micropython_binding_result_t result;
    uint32_t produced;

    if(output_length)
        *output_length = 0U;
#if !HK_ENABLE_AUDIO_FEATURE
    if(operation == MICROPYTHON_BINDING_OP_AUDIO_PLAY ||
       operation == MICROPYTHON_BINDING_OP_AUDIO_RECORD)
        return MICROPYTHON_BINDING_ERROR_UNAVAILABLE;
#endif
    if((input_length && !input) || input_length > binding_input_limit(operation) ||
       (output_capacity && !output) || !output_length)
        return MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT;
    if(!control->run_active)
        return MICROPYTHON_BINDING_ERROR_NOT_ACTIVE;
    if(control->request_ticket != control->complete_ticket)
        return MICROPYTHON_BINDING_ERROR_BUSY;
    if(binding_deadline_after(binding_rpc_timeout_us(operation, input_length), &deadline) != HK_OK)
        return MICROPYTHON_BINDING_ERROR_IO;

    /* Publish the earliest limit so the service core and every provider
     * use the same budget even when the run expires inside an operation. */
    micropython_runtime_status_t run;
    micropython_runtime_get_status(&run);
    if(run.run_id == control->run_id && run.deadline_us && run.deadline_us < deadline.at_us)
        deadline.at_us = run.deadline_us;

    ticket = control->request_ticket + 1U;
    if(ticket == 0U)
        ticket = 1U;
    control->operation = (uint32_t)operation;
    for(uint8_t i = 0U; i < 6U; i++)
        control->arguments[i] = arguments ? arguments[i] : 0U;
    control->input_length = (uint32_t)input_length;
    control->output_length = 0U;
    control->result = MICROPYTHON_BINDING_ERROR_BUSY;
    control->accepted_ticket = 0U;
    control->cancel_ticket = 0U;
    control->cancel_ack_ticket = 0U;
    control->deadline_us = deadline.at_us;
    for(size_t i = 0U; i < input_length; i++)
        control->data[i] = input[i];
    micropython_binding_transport_fence();
    control->request_ticket = ticket;

    while(control->complete_ticket != ticket)
    {
        if(micropython_runtime_interrupt_pending())
        {
            binding_cancel_and_wait(control, ticket);
            /* Re-check and raise only after core 0 has acknowledged that it
             * will never touch this request context again. */
            micropython_runtime_vm_hook();
            return MICROPYTHON_BINDING_ERROR_NOT_ACTIVE;
        }
        uint64_t now;
        const hk_result_t clock_result = hk_time_now_us(hk_time_service(), &now);
        if(clock_result != HK_OK || now >= deadline.at_us)
        {
            binding_cancel_and_wait(control, ticket);
            if(clock_result == HK_OK && micropython_runtime_interrupt_pending())
            {
                micropython_runtime_vm_hook();
                return MICROPYTHON_BINDING_ERROR_NOT_ACTIVE;
            }
            return clock_result == HK_OK ? MICROPYTHON_BINDING_ERROR_TIMEOUT : MICROPYTHON_BINDING_ERROR_IO;
        }
        binding_sleep_ms(1U);
    }
    micropython_binding_transport_fence();
    if(control->cancel_ack_ticket == ticket && micropython_runtime_interrupt_pending())
    {
        micropython_runtime_vm_hook();
        return MICROPYTHON_BINDING_ERROR_NOT_ACTIVE;
    }
    result = (micropython_binding_result_t)control->result;
    produced = control->output_length;
    if(produced > output_capacity)
        return MICROPYTHON_BINDING_ERROR_LIMIT;
    for(uint32_t i = 0U; i < produced; i++)
        output[i] = control->data[i];
    *output_length = produced;
    return result;
}

const char *micropython_binding_result_name(
    micropython_binding_result_t result)
{
    switch(result)
    {
    case MICROPYTHON_BINDING_OK: return "ok";
    case MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT: return "invalid-argument";
    case MICROPYTHON_BINDING_ERROR_NOT_ACTIVE: return "not-active";
    case MICROPYTHON_BINDING_ERROR_BUSY: return "busy";
    case MICROPYTHON_BINDING_ERROR_TIMEOUT: return "timeout";
    case MICROPYTHON_BINDING_ERROR_IO: return "io";
    case MICROPYTHON_BINDING_ERROR_LIMIT: return "limit";
    case MICROPYTHON_BINDING_ERROR_UNAVAILABLE: return "unavailable";
    case MICROPYTHON_BINDING_ERROR_MODEL_FORMAT: return "model-format";
    case MICROPYTHON_BINDING_ERROR_SD_NAME: return "sd-name";
    case MICROPYTHON_BINDING_ERROR_SD_EXISTS: return "sd-exists";
    case MICROPYTHON_BINDING_ERROR_SD_NO_MEDIA: return "sd-no-media";
    case MICROPYTHON_BINDING_ERROR_SD_FULL: return "sd-full";
    case MICROPYTHON_BINDING_ERROR_SD_IO: return "sd-io";
    default: return "unknown";
    }
}

#if defined(MICROPYTHON_BINDING_TESTING)
uint8_t micropython_capability_bridge_test_cancel_acknowledged(void)
{
    micropython_binding_control_t *control = micropython_binding_transport_control();
    uint32_t ticket = control->request_ticket;

    return ticket != 0U && control->cancel_ack_ticket == ticket &&
           control->complete_ticket == ticket &&
           !g_external_operation.active;
}

uint8_t micropython_capability_bridge_test_request_pending(void)
{
    micropython_binding_control_t *control = micropython_binding_transport_control();

    return control->request_ticket != control->complete_ticket &&
           g_external_operation.active;
}
#endif
