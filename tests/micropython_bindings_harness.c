#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <hackylens/capability/accelerometer.h>

#include "micropython_binding_test_platform.h"
#include "micropython_capability_bridge.h"
#include "micropython_binding_transport.h"
#include "micropython_runtime.h"
#include "audio_service.h"
#include <hackylens/capability/display_overlay.h>
#include "vision_result_service.h"
#ifdef HK_K210_SHARED_SCRIPT_TRACE
#include "k210_shared_script_fixture.h"
#include "lights_normative_backend.h"
#endif

#define LCD_OVERLAY_COMMAND_MAX 256U
#define LCD_OVERLAY_TEXT_MAX 1024U
#define LCD_OVERLAY_COMMAND_CLEAR 1U
#define LCD_OVERLAY_COMMAND_TEXT 2U
#define LCD_OVERLAY_COMMAND_RECT 3U
#define LCD_OVERLAY_COMMAND_FILL 4U
#define LCD_OVERLAY_PRESENT_OK HK_OK
#define LCD_OVERLAY_PRESENT_CANCELLED HK_ERR_CANCELLED

typedef struct
{
    uint8_t type;
    uint8_t filled;
    uint16_t x;
    uint16_t y;
    uint16_t width;
    uint16_t height;
    uint16_t color;
    uint16_t text_offset;
    uint16_t text_length;
} test_display_command_t;

typedef enum
{
    SCHEDULE_TICK_EACH_SLEEP = 0,
    SCHEDULE_TIMEOUT_BEFORE_TICK,
    SCHEDULE_UART_TICK_THEN_TIMEOUT,
    SCHEDULE_UART_DRAIN,
    SCHEDULE_RUN_STOP_BEFORE_DISPATCH,
    SCHEDULE_RUN_EXPIRY_BEFORE_DISPATCH,
    SCHEDULE_RPC_EXPIRY_BEFORE_DISPATCH,
    SCHEDULE_RPC_CLOCK_FAIL_BEFORE_DISPATCH,
    SCHEDULE_DELAYED_FIRST_DISPATCH,
    SCHEDULE_UART_CLOCK_FAIL_WHILE_PENDING,
} test_schedule_t;

static uint64_t g_now_us;
static uint32_t g_run_id;
static uint32_t g_sleep_calls;
static uint32_t g_interrupt_poll;
static uint32_t g_interrupt_on_poll;
static uint8_t g_run_stop_requested;
static uint64_t g_run_deadline_us;
static uint8_t g_clock_fault;
static uint32_t g_vm_hook_calls;
static uint32_t g_unwind_before_ack;
static uint32_t g_external_suspend_calls;
static uint32_t g_external_resume_calls;
static uint32_t g_illum_restore_calls;
static uint32_t g_rgb_restore_calls;
static uint32_t g_light_writes;
static uint32_t g_uart_init_calls;
static uint32_t g_overlay_acquire_calls;
static uint32_t g_overlay_begin_calls;
static uint32_t g_overlay_present_calls;
static uint32_t g_overlay_release_calls;
static uint32_t g_overlay_acquired_run_id;
static uint32_t g_overlay_released_run_id;
static uint32_t g_display_width;
static uint32_t g_display_height;
static size_t g_overlay_command_count;
static size_t g_overlay_text_length;
static test_display_command_t
    g_overlay_commands[LCD_OVERLAY_COMMAND_MAX];
static uint8_t g_overlay_text[LCD_OVERLAY_TEXT_MAX];
static hk_result_t g_overlay_edit_result;
static hk_result_t g_overlay_present_result;
static hk_result_t g_overlay_release_result;
static uint8_t g_fail_light_retire;
static uint32_t g_retired_light_mask;
static uint64_t g_light_cleanup_deadline;
static uint64_t g_display_cleanup_deadline;
static uint64_t g_external_cleanup_deadline;
static uint64_t g_external_operation_deadline;
static uint64_t g_display_operation_deadline;
static uint32_t g_external_cancel_calls;
static uint8_t g_external_cancel_pending;
static hk_result_t g_external_claim_result;
static hk_result_t g_external_retire_result;
static uint8_t g_deadline_mismatch;
static uint8_t g_cleanup_events[8];
static size_t g_cleanup_event_count;
static size_t g_uart_budget;
static uint8_t g_uart_idle;
static uint8_t g_queued_pending_observed;
static uint8_t g_uart_bytes[1024];
static size_t g_uart_length;
static test_schedule_t g_schedule;
static const uint8_t *g_external_tx;
static uint8_t *g_external_rx;
static uint32_t g_external_tx_size;
static uint32_t g_external_rx_size;
static uint32_t g_external_tx_done;
static uint32_t g_external_rx_done;
static uint32_t g_external_operation_generation;
static uint32_t g_external_operation_kind;
static uint8_t g_external_operation_active;
static uint32_t g_external_request_id;
static uint64_t g_external_requested_features;
static volatile uint8_t *g_audio_pcm;
static size_t g_audio_size;
static uint64_t g_audio_complete_at;
static uint64_t g_audio_cancel_deadline;
static hk_result_t g_acceleration_status;
static uint8_t g_accelerometer_present;

struct hk_accelerometer { uint8_t unused; };
static const hk_accelerometer_t g_accelerometer = {0};

const hk_accelerometer_t *hk_accelerometer_service(void)
{
    return g_accelerometer_present ? &g_accelerometer : NULL;
}

hk_result_t hk_accelerometer_read(const hk_accelerometer_t *sensor, hk_acceleration_t *sample)
{
    if(!sensor)
        return HK_ERR_CAPABILITY_ABSENT;
    if(g_acceleration_status == HK_OK)
        *sample = (hk_acceleration_t){-10, 250, 987};
    return g_acceleration_status;
}

static void require_true(uint8_t condition, const char *message)
{
    if(condition)
        return;
    fprintf(stderr, "FAIL: %s\n", message);
    exit(1);
}

uint8_t audio_service_available(void)
{
    return 1U;
}

hk_result_t audio_service_begin(hk_audio_owner_t owner, hk_audio_direction_t direction,
                                volatile uint8_t *pcm, size_t size)
{
    assert(owner == HK_AUDIO_OWNER_PYTHON);
    require_true(!g_audio_pcm && direction == HK_AUDIO_RECORD,
                 "audio fixture must start one recording");
    g_audio_pcm = pcm;
    g_audio_size = size;
    g_audio_complete_at = g_now_us + 540000U;
    return HK_PENDING;
}

hk_result_t audio_service_cancel_until(hk_audio_owner_t owner, hk_deadline_t deadline)
{
    assert(owner == HK_AUDIO_OWNER_PYTHON);
    if(g_audio_pcm)
        g_audio_cancel_deadline = deadline.at_us;
    g_audio_pcm = NULL;
    return HK_OK;
}

hk_result_t audio_service_poll(hk_audio_owner_t owner)
{
    assert(owner == HK_AUDIO_OWNER_PYTHON);
    require_true(g_audio_pcm != NULL, "audio must not poll a retired buffer");
    if(g_now_us < g_audio_complete_at)
        return HK_PENDING;
    for(size_t i = 0; i < g_audio_size; i++)
        g_audio_pcm[i] = (uint8_t)i;
    g_audio_pcm = NULL;
    return HK_OK;
}

static void reset_run(void)
{
    micropython_capability_bridge_cleanup();
    g_now_us = 0U;
    g_overlay_release_result = HK_OK;
    g_fail_light_retire = 0U;
    g_retired_light_mask = 0U;
    g_light_cleanup_deadline = 0U;
    g_display_cleanup_deadline = 0U;
    g_external_operation_deadline = 0U;
    g_display_operation_deadline = 0U;
    g_external_cancel_calls = 0U;
    g_external_cancel_pending = 0U;
    g_deadline_mismatch = 0U;
    g_sleep_calls = 0U;
    g_interrupt_poll = 0U;
    g_interrupt_on_poll = 0U;
    g_run_stop_requested = 0U;
    g_run_deadline_us = 0U;
    g_audio_cancel_deadline = 0U;
    g_clock_fault = 0U;
    g_vm_hook_calls = 0U;
    g_unwind_before_ack = 0U;
    g_external_suspend_calls = 0U;
    g_external_resume_calls = 0U;
    g_illum_restore_calls = 0U;
    g_rgb_restore_calls = 0U;
    g_light_writes = 0U;
    g_uart_init_calls = 0U;
    g_overlay_acquire_calls = 0U;
    g_overlay_begin_calls = 0U;
    g_overlay_present_calls = 0U;
    g_overlay_release_calls = 0U;
    g_overlay_acquired_run_id = 0U;
    g_overlay_released_run_id = 0U;
    g_display_width = 320U;
    g_display_height = 240U;
    g_overlay_command_count = 0U;
    g_overlay_text_length = 0U;
    memset(g_overlay_commands, 0, sizeof(g_overlay_commands));
    memset(g_overlay_text, 0, sizeof(g_overlay_text));
    g_overlay_edit_result = HK_OK;
    g_overlay_present_result = LCD_OVERLAY_PRESENT_OK;
    memset(g_cleanup_events, 0, sizeof(g_cleanup_events));
    g_cleanup_event_count = 0U;
    g_uart_budget = sizeof(g_uart_bytes);
    g_uart_idle = 1U;
    g_queued_pending_observed = 0U;
    g_uart_length = 0U;
    g_external_tx = NULL;
    g_external_rx = NULL;
    g_external_tx_size = 0U;
    g_external_rx_size = 0U;
    g_external_tx_done = 0U;
    g_external_rx_done = 0U;
    g_external_operation_generation = 0U;
    g_external_operation_kind = 0U;
    g_external_operation_active = 0U;
    g_external_request_id = 0U;
    g_external_requested_features = 0U;
    g_external_claim_result = HK_OK;
    g_schedule = SCHEDULE_TICK_EACH_SLEEP;
    g_run_id++;
    micropython_capability_bridge_prepare(g_run_id);
}

#ifdef HK_K210_SHARED_SCRIPT_TRACE
uint32_t hk_test_k210_script_prepare(void)
{
    reset_run();
    lights_normative_backend_set_now(g_now_us);
    return g_run_id;
}

void hk_test_k210_script_schedule(hk_test_script_schedule_t schedule)
{
    g_sleep_calls = 0;
    g_interrupt_poll = 0;
    g_schedule = schedule == HK_TEST_SCRIPT_TIMEOUT_BEFORE_DISPATCH
        ? SCHEDULE_TIMEOUT_BEFORE_TICK : SCHEDULE_TICK_EACH_SLEEP;
    g_interrupt_on_poll = schedule == HK_TEST_SCRIPT_STOP_BEFORE_DISPATCH ? 1 : 0;
}

uint32_t hk_test_k210_script_unwind_calls(void)
{
    return g_vm_hook_calls;
}

uint32_t hk_test_k210_script_unwind_before_ack(void)
{
    return g_unwind_before_ack;
}
#endif

static micropython_binding_result_t call_binding(
    micropython_binding_op_t operation, const uint32_t arguments[6],
    const uint8_t *input, size_t input_length)
{
    size_t output_length = 0U;

    return micropython_binding_call(operation, arguments,
                                    input, input_length,
                                    NULL, 0U, &output_length);
}

static micropython_binding_result_t call_binding_with_output(
    micropython_binding_op_t operation, const uint32_t arguments[6],
    const uint8_t *input, size_t input_length,
    uint8_t *output, size_t output_capacity, size_t *output_length)
{
    return micropython_binding_call(
        operation, arguments, input, input_length,
        output, output_capacity, output_length);
}

static void test_timeout_cancels_before_dispatch(void)
{
    uint32_t arguments[6] = {60U, 0U, 0U, 0U, 0U, 0U};
    micropython_binding_result_t result;

    reset_run();
    g_schedule = SCHEDULE_TIMEOUT_BEFORE_TICK;
    result = call_binding(MICROPYTHON_BINDING_OP_LED,
                          arguments, NULL, 0U);
    require_true(result == MICROPYTHON_BINDING_ERROR_TIMEOUT,
                 "RPC deadline must report timeout");
    require_true(g_light_writes == 0U,
                 "cancelled request must not dispatch a late light write");
    require_true(micropython_capability_bridge_test_cancel_acknowledged(),
                 "timeout must wait for a core-0 cancel acknowledgement");
    micropython_capability_bridge_tick();
    micropython_capability_bridge_tick();
    require_true(g_light_writes == 0U,
                 "acknowledged request must stay quiescent on later ticks");
}

static void test_stop_acknowledged_before_vm_unwind(void)
{
    static const uint8_t data[] = {'S', 'T', 'O', 'P'};
    uint32_t arguments[6] = {0U, 0U, 0U, 0U, 0U, 0U};
    micropython_binding_result_t result;
    size_t stopped_length;

    reset_run();
    g_uart_budget = 1U;
    g_interrupt_on_poll = 2U;
    result = call_binding(MICROPYTHON_BINDING_OP_UART_WRITE,
                          arguments, data, sizeof(data));
    require_true(result == MICROPYTHON_BINDING_ERROR_NOT_ACTIVE,
                 "host VM hook returns through the unreachable safety path");
    require_true(g_vm_hook_calls == 1U,
                 "pending stop must be delivered through the VM hook");
    require_true(g_unwind_before_ack == 0U,
                 "VM unwind must happen only after cancel acknowledgement");
    require_true(g_uart_length == 1U,
                 "stop fixture must interrupt an accepted UART request");
    stopped_length = g_uart_length;
    micropython_capability_bridge_tick();
    require_true(g_uart_length == stopped_length,
                 "stopped UART request must not progress after VM unwind");
}

static void test_runtime_interrupt_blocks_queued_dispatch(void)
{
    const test_schedule_t schedules[] = {SCHEDULE_RUN_STOP_BEFORE_DISPATCH, SCHEDULE_RUN_EXPIRY_BEFORE_DISPATCH};
    const uint32_t arguments[6] = {60U, 0U, 0U, 0U, 0U, 0U};

    for(size_t index = 0; index < sizeof(schedules) / sizeof(schedules[0]); index++)
    {
        reset_run();
        g_schedule = schedules[index];
        const micropython_binding_result_t result = call_binding(MICROPYTHON_BINDING_OP_LED,
                                                                arguments, NULL, 0U);
        require_true(g_light_writes == 0U, "queued request changed a light after run stop or expiry");
        require_true(result == MICROPYTHON_BINDING_ERROR_NOT_ACTIVE && g_vm_hook_calls == 1U &&
                     !g_unwind_before_ack && micropython_capability_bridge_test_cancel_acknowledged(),
                     "interrupted request must retire before the VM handles the interrupt");
    }
}

static void test_expired_or_invalid_rpc_blocks_dispatch(void)
{
    const uint32_t arguments[6] = {60U, 0U, 0U, 0U, 0U, 0U};
    reset_run();
    g_schedule = SCHEDULE_RPC_EXPIRY_BEFORE_DISPATCH;
    require_true(call_binding(MICROPYTHON_BINDING_OP_LED, arguments, NULL, 0U) ==
                 MICROPYTHON_BINDING_ERROR_TIMEOUT, "expired RPC must report timeout");
    require_true(!g_light_writes && micropython_capability_bridge_test_cancel_acknowledged(),
                 "expired RPC must be acknowledged without dispatch");

    reset_run();
    g_schedule = SCHEDULE_RPC_CLOCK_FAIL_BEFORE_DISPATCH;
    require_true(call_binding(MICROPYTHON_BINDING_OP_LED, arguments, NULL, 0U) ==
                 MICROPYTHON_BINDING_ERROR_IO, "clock failure after admission must report I/O error");
    require_true(!g_light_writes && micropython_capability_bridge_test_cancel_acknowledged(),
                 "clock failure must retire the queued call without dispatch");

    reset_run();
    g_clock_fault = 1U;
    require_true(call_binding(MICROPYTHON_BINDING_OP_LED, arguments, NULL, 0U) ==
                 MICROPYTHON_BINDING_ERROR_IO, "clock failure at admission must report I/O error");
    require_true(!g_light_writes && !g_sleep_calls, "invalid clock must prevent admission and waiting");
}

static void test_led_publishes_earliest_deadline(void)
{
    const uint32_t arguments[6] = {21U};
    const micropython_binding_control_t *control = micropython_binding_transport_control();

    reset_run();
    g_now_us = 1200U;
    g_run_deadline_us = 350000U;
    g_schedule = SCHEDULE_DELAYED_FIRST_DISPATCH;
    require_true(call_binding(MICROPYTHON_BINDING_OP_LED, arguments, NULL, 0U) == MICROPYTHON_BINDING_OK &&
                 control->deadline_us == 350000U && g_light_writes == 1U,
                 "Lights must publish the absolute run limit even after a queue delay");

    reset_run();
    g_now_us = 1200U;
    g_run_deadline_us = 7000000U;
    require_true(call_binding(MICROPYTHON_BINDING_OP_LED, arguments, NULL, 0U) == MICROPYTHON_BINDING_OK &&
                 control->deadline_us == 501200U && g_light_writes == 1U,
                 "Lights must keep its 500 ms RPC limit when the run has more time");

    reset_run();
    g_run_deadline_us = 350000U;
    g_schedule = SCHEDULE_RPC_EXPIRY_BEFORE_DISPATCH;
    require_true(call_binding(MICROPYTHON_BINDING_OP_LED, arguments, NULL, 0U) ==
                 MICROPYTHON_BINDING_ERROR_NOT_ACTIVE &&
                 control->deadline_us == 350000U && !g_light_writes &&
                 micropython_capability_bridge_test_cancel_acknowledged() &&
                 g_vm_hook_calls == 1U && !g_unwind_before_ack,
                 "Run expiry must retire the LED request before unwinding the VM");
}

static void test_provider_deadlines_include_queue_time(void)
{
    const uint8_t byte = 0x42U;
    const uint32_t i2c_address[6] = {0x50U};
    reset_run();
    g_schedule = SCHEDULE_DELAYED_FIRST_DISPATCH;
    require_true(call_binding(MICROPYTHON_BINDING_OP_UART_WRITE, NULL, &byte, 1U) == MICROPYTHON_BINDING_OK &&
                 g_external_operation_deadline == 508334U, "UART must inherit the original RPC deadline");

    reset_run();
    g_schedule = SCHEDULE_DELAYED_FIRST_DISPATCH;
    require_true(call_binding(MICROPYTHON_BINDING_OP_I2C_WRITE, i2c_address, &byte, 1U) == MICROPYTHON_BINDING_OK &&
                 g_external_operation_deadline == 500000U, "I2C must honor the earlier RPC deadline");

    reset_run();
    g_run_deadline_us = 350000U;
    require_true(call_binding(MICROPYTHON_BINDING_OP_I2C_WRITE, i2c_address, &byte, 1U) == MICROPYTHON_BINDING_OK &&
                 g_external_operation_deadline == 250000U, "I2C must retain its shorter wire deadline");

    reset_run();
    g_schedule = SCHEDULE_DELAYED_FIRST_DISPATCH;
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_PRESENT, NULL, NULL, 0U) == MICROPYTHON_BINDING_OK &&
                 g_display_operation_deadline == 500000U, "Display must inherit the original RPC deadline");

    reset_run();
    g_run_deadline_us = 120000U;
    require_true(call_binding(MICROPYTHON_BINDING_OP_UART_WRITE, NULL, &byte, 1U) == MICROPYTHON_BINDING_OK &&
                 g_external_operation_deadline == 120000U, "UART must honor an earlier run deadline");

    reset_run();
    g_run_deadline_us = 120000U;
    require_true(call_binding(MICROPYTHON_BINDING_OP_I2C_WRITE, i2c_address, &byte, 1U) == MICROPYTHON_BINDING_OK &&
                 g_external_operation_deadline == 120000U, "I2C must honor an earlier run deadline");

    reset_run();
    g_run_deadline_us = 120000U;
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_PRESENT, NULL, NULL, 0U) == MICROPYTHON_BINDING_OK &&
                 g_display_operation_deadline == 120000U, "Display must honor an earlier run deadline");
}

static void test_uart_clock_failure_keeps_retiring_the_request(void)
{
    static const uint8_t bytes[] = {'A', 'B', 'C', 'D'};
    reset_run();
    g_schedule = SCHEDULE_UART_CLOCK_FAIL_WHILE_PENDING;
    g_uart_budget = 1U;
    g_external_cancel_pending = 1U;
    require_true(call_binding(MICROPYTHON_BINDING_OP_UART_WRITE, NULL, bytes, sizeof(bytes)) ==
                 MICROPYTHON_BINDING_ERROR_IO, "retirement must preserve the originating clock error");
    require_true(g_uart_length == 1U && g_uart_bytes[0] == 'A' && g_external_cancel_calls == 2U &&
                 micropython_capability_bridge_test_cancel_acknowledged(),
                 "recovering clock must not resume an operation under retirement");
}

static void test_uart_timeout_prevents_late_completion(void)
{
    static const uint8_t first[] = {'A', 'B', 'C', 'D'};
    static const uint8_t second[] = {'X', 'Y'};
    uint32_t arguments[6] = {0U, 0U, 0U, 0U, 0U, 0U};
    micropython_binding_result_t result;
    size_t stopped_length;

    reset_run();
    g_uart_budget = 1U;
    g_schedule = SCHEDULE_UART_TICK_THEN_TIMEOUT;
    result = call_binding(MICROPYTHON_BINDING_OP_UART_WRITE,
                          arguments, first, sizeof(first));
    require_true(result == MICROPYTHON_BINDING_ERROR_TIMEOUT,
                 "in-flight UART request must time out");
    require_true(g_uart_length == 1U && g_uart_bytes[0] == 'A',
                 "UART tick must make bounded partial progress");
    require_true(micropython_capability_bridge_test_cancel_acknowledged(),
                 "in-flight UART cancel must be acknowledged");
    stopped_length = g_uart_length;
    micropython_capability_bridge_tick();
    micropython_capability_bridge_tick();
    require_true(g_uart_length == stopped_length,
                 "UART must not write after cancellation completion");

    g_schedule = SCHEDULE_TICK_EACH_SLEEP;
    g_uart_budget = sizeof(g_uart_bytes);
    g_sleep_calls = 0U;
    result = call_binding(MICROPYTHON_BINDING_OP_UART_WRITE,
                          arguments, second, sizeof(second));
    require_true(result == MICROPYTHON_BINDING_OK,
                 "acknowledged slot must be reusable");
    require_true(g_uart_length == 3U &&
                 g_uart_bytes[1] == 'X' && g_uart_bytes[2] == 'Y',
                 "next request must own an intact fresh context");
}

static void test_cleanup_is_idempotent(void)
{
    uint32_t uart_arguments[6] = {115200U, 0U, 0U, 0U, 0U, 0U};
    uint32_t led_arguments[6] = {50U, 0U, 0U, 0U, 0U, 0U};

    reset_run();
    require_true(call_binding(MICROPYTHON_BINDING_OP_UART_INIT,
                              uart_arguments, NULL, 0U) ==
                     MICROPYTHON_BINDING_OK,
                 "UART init fixture must succeed");
    require_true(call_binding(MICROPYTHON_BINDING_OP_LED,
                              led_arguments, NULL, 0U) ==
                     MICROPYTHON_BINDING_OK,
                 "LED fixture must succeed");
    micropython_capability_bridge_cleanup();
    micropython_capability_bridge_cleanup();
    require_true(g_external_suspend_calls == 1U &&
                 g_external_resume_calls == 1U,
                 "external connector lease must be restored exactly once");
    require_true(g_illum_restore_calls == 1U && g_rgb_restore_calls == 0U,
                 "only the changed light setting must be restored once");
    require_true(g_cleanup_event_count == 3U &&
                 g_cleanup_events[0] == 1U &&
                 g_cleanup_events[1] == 2U &&
                 g_cleanup_events[2] == 4U,
                 "cleanup must follow external, lights, then display order");
}

static void test_uart_completion_waits_for_transmitter_drain(void)
{
    static const uint8_t data[] = {'D', 'R', 'N'};
    uint32_t arguments[6] = {0U, 0U, 0U, 0U, 0U, 0U};

    reset_run();
    g_uart_idle = 0U;
    g_schedule = SCHEDULE_UART_DRAIN;
    require_true(call_binding(MICROPYTHON_BINDING_OP_UART_WRITE,
                              arguments, data, sizeof(data)) ==
                     MICROPYTHON_BINDING_OK,
                 "drained UART request must complete");
    require_true(g_uart_length == sizeof(data),
                 "drain fixture must queue every byte");
    require_true(g_queued_pending_observed,
                 "queue completion must remain pending until TX idle");
}

static void test_i2c_controller_binding_uses_public_provider(void)
{
    static const uint8_t prefix[MICROPYTHON_BINDING_DATA_MAX] = {
        0U, 1U, 2U, 3U, 4U, 5U, 6U, 7U, 8U, 9U,
        10U, 11U, 12U, 13U, 14U, 15U, 16U, 17U, 18U, 19U,
    };
    uint8_t output[MICROPYTHON_BINDING_DATA_MAX] = {0};
    uint32_t arguments[6] = {0x50U, sizeof(output), 0U, 0U, 0U, 0U};
    size_t output_length = 0U;

    reset_run();
    require_true(call_binding_with_output(
                     MICROPYTHON_BINDING_OP_I2C_READ,
                     arguments, prefix, sizeof(prefix),
                     output, sizeof(output), &output_length) ==
                     MICROPYTHON_BINDING_OK,
                 "I2C combined write/read fixture must succeed");
    require_true(output_length == sizeof(output),
                 "I2C read must publish the complete provider RX prefix");
    for(uint32_t index = 0U; index < sizeof(output); ++index)
        require_true(output[index] == (uint8_t)(0x80U + index),
                     "I2C binding output must come from provider progress");
    require_true(g_external_request_id == HK_CAPABILITY_ID_EXTERNAL_LINK &&
                 g_external_requested_features ==
                     (HK_EXTERNAL_LINK_FEATURE_UART |
                      HK_EXTERNAL_LINK_FEATURE_I2C_CONTROLLER),
                 "MicroPython must acquire the public external-link provider ID");
    require_true(g_external_tx_done == sizeof(prefix) &&
                 g_external_rx_done == sizeof(output),
                 "one provider operation must own the whole I2C transaction");
    require_true(g_sleep_calls == 1U,
                 "one bridge tick must drain all available I2C progress");
}

static void test_unsupported_display_and_external_operations(void)
{
    const uint32_t clear[6] = {0U};
    const uint32_t uart[6] = {115200U};
    const uint32_t invalid_uart[6] = {1199U};

    reset_run();
    g_overlay_edit_result = HK_ERR_FEATURE_UNAVAILABLE;
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_CLEAR, clear, NULL, 0U) ==
        MICROPYTHON_BINDING_ERROR_UNAVAILABLE, "unsupported overlay must report unavailable");
    g_overlay_edit_result = HK_ERR_INVALID_ARGUMENT;
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_CLEAR, clear, NULL, 0U) ==
        MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT, "invalid display request must stay invalid");
    require_true(g_overlay_command_count == 0U && g_overlay_present_calls == 0U,
                 "failed overlay edits must not stage or present commands");

    g_external_claim_result = HK_ERR_FEATURE_UNAVAILABLE;
    require_true(call_binding(MICROPYTHON_BINDING_OP_UART_INIT, uart, NULL, 0U) ==
        MICROPYTHON_BINDING_ERROR_UNAVAILABLE, "unsupported external mode must report unavailable");
    g_external_claim_result = HK_ERR_CAPABILITY_ABSENT;
    require_true(call_binding(MICROPYTHON_BINDING_OP_UART_INIT, uart, NULL, 0U) ==
        MICROPYTHON_BINDING_ERROR_UNAVAILABLE, "absent external link must report unavailable");
    require_true(call_binding(MICROPYTHON_BINDING_OP_UART_INIT, invalid_uart, NULL, 0U) ==
        MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT, "invalid UART baud must stay invalid");
    require_true(g_external_suspend_calls == 2U && g_uart_init_calls == 0U,
                 "failed or invalid UART requests must not configure the connector");
}

static void test_display_stages_until_present(void)
{
    static const uint8_t text[] = {'H', 'i'};
    uint32_t clear[6] = {0x1234U, 0U, 0U, 0U, 0U, 0U};
    uint32_t label[6] = {7U, 9U, 0xFFFFU, 0x0000U, 0U, 0U};
    uint32_t rect[6] = {11U, 13U, 17U, 19U, 0x07E0U, 1U};
    uint32_t none[6] = {0U, 0U, 0U, 0U, 0U, 0U};

    reset_run();
    require_true(g_overlay_acquire_calls == 1U &&
                 g_overlay_acquired_run_id == g_run_id,
                 "run prepare must acquire one display lease");
    require_true(g_overlay_begin_calls == 0U,
                 "run prepare must leave the shared frame workspace free for capture");
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_CLEAR,
                              clear, NULL, 0U) == MICROPYTHON_BINDING_OK,
                 "display clear must stage");
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_TEXT,
                              label, text, sizeof(text)) ==
                     MICROPYTHON_BINDING_OK,
                 "display text must stage");
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_RECT,
                              rect, NULL, 0U) == MICROPYTHON_BINDING_OK,
                 "display rectangle must stage");
    require_true(g_overlay_begin_calls == 1U && g_overlay_present_calls == 0U,
                 "staging commands must not write the panel");
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_PRESENT,
                              none, NULL, 0U) == MICROPYTHON_BINDING_OK,
                 "explicit display present must succeed");
    require_true(g_overlay_present_calls == 1U &&
                 g_overlay_command_count == 4U &&
                 g_overlay_text_length == sizeof(text),
                 "present must publish the complete staged frame");
    require_true(g_overlay_commands[0].type == LCD_OVERLAY_COMMAND_CLEAR &&
                 g_overlay_commands[0].color == 0x1234U,
                 "presented clear command must preserve its color");
    require_true(g_overlay_commands[1].type == LCD_OVERLAY_COMMAND_FILL &&
                 g_overlay_commands[2].type == LCD_OVERLAY_COMMAND_TEXT &&
                 g_overlay_commands[2].x == 7U &&
                 g_overlay_commands[2].y == 9U &&
                 !memcmp(g_overlay_text, text, sizeof(text)),
                 "text background, glyph command, and bytes must be intact");
    require_true(g_overlay_commands[3].type == LCD_OVERLAY_COMMAND_FILL &&
                 g_overlay_commands[3].width == 17U &&
                 g_overlay_commands[3].height == 19U &&
                 g_overlay_commands[3].filled,
                 "presented rectangle must preserve geometry");
}

static void test_display_cancel_preserves_stage_for_retry(void)
{
    static const uint8_t text[] = {'R', 'E', 'T', 'R', 'Y'};
    uint32_t clear[6] = {0U, 0U, 0U, 0U, 0U, 0U};
    uint32_t label[6] = {1U, 2U, 0xFFFFU, 0U, 0U, 0U};
    uint32_t none[6] = {0U, 0U, 0U, 0U, 0U, 0U};

    reset_run();
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_CLEAR,
                              clear, NULL, 0U) == MICROPYTHON_BINDING_OK &&
                 call_binding(MICROPYTHON_BINDING_OP_DISPLAY_TEXT,
                              label, text, sizeof(text)) ==
                     MICROPYTHON_BINDING_OK,
                 "display retry fixture must stage a frame");
    g_overlay_present_result = LCD_OVERLAY_PRESENT_CANCELLED;
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_PRESENT,
                              none, NULL, 0U) ==
                     MICROPYTHON_BINDING_ERROR_TIMEOUT,
                 "cancelled display transfer must report timeout");
    require_true(g_overlay_present_calls == 1U &&
                 g_overlay_command_count == 3U &&
                 !memcmp(g_overlay_text, text, sizeof(text)),
                 "cancelled present must receive an intact frame");
    g_overlay_present_result = LCD_OVERLAY_PRESENT_OK;
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_PRESENT,
                              none, NULL, 0U) == MICROPYTHON_BINDING_OK,
                 "cancelled staged frame must be retryable");
    require_true(g_overlay_present_calls == 2U &&
                 g_overlay_command_count == 3U &&
                 !memcmp(g_overlay_text, text, sizeof(text)),
                 "retry must publish the same staged frame");
}

static void test_display_uses_provider_geometry(void)
{
    static const uint8_t text[] = {'X'};
    uint32_t label[6] = {299U, 259U, 0xFFFFU, 0U};
    uint32_t rect[6] = {299U, 259U, 1U, 1U, 0xFFFFU, 1U};
    uint32_t background[6] = {0x1122U};
    uint8_t record[] = {43U, 1U, 3U, 1U, 1U, 0U, 1U, 0U, 0xFFU, 0xFFU};

    reset_run();
    g_display_width = 300U;
    g_display_height = 260U;
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_RECT,
                              rect, NULL, 0U) == MICROPYTHON_BINDING_OK,
                 "the provider's last pixel must accept a rectangle");
    rect[0] = 300U;
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_RECT,
                              rect, NULL, 0U) == MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT,
                 "a rectangle outside the provider width must fail");
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_TEXT,
                              label, text, sizeof(text)) == MICROPYTHON_BINDING_OK,
                 "text must accept an origin on the provider's last pixel");
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_RECTS,
                              NULL, record, sizeof(record)) == MICROPYTHON_BINDING_OK,
                 "packed rectangles must use the provider's geometry");
    record[0] = 44U;
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_RECTS,
                              NULL, record, sizeof(record)) == MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT &&
                 call_binding(MICROPYTHON_BINDING_OP_DISPLAY_FRAME,
                              background, record, sizeof(record)) == MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT &&
                 g_overlay_present_calls == 0U,
                 "out-of-bounds batches must preserve the staged frame");
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_PRESENT,
                              NULL, NULL, 0U) == MICROPYTHON_BINDING_OK &&
                 g_overlay_command_count == 4U && g_overlay_commands[1].width == 1U,
                 "text background must clip to the provider width");
    record[0] = 43U;
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_FRAME,
                              background, record, sizeof(record)) == MICROPYTHON_BINDING_OK &&
                 g_overlay_command_count == 2U && g_overlay_commands[1].y == 259U,
                 "a combined frame must accept the provider's last row");
}

static void test_display_rects_rolls_back_invalid_batch(void)
{
    uint32_t none[6] = {0U};
    uint8_t full[MICROPYTHON_BINDING_RECTS_BYTES];
    uint8_t records[] = {
        2U, 1U, 9U, 0U, 7U, 0U, 8U, 0U, 0xE0U, 7U,
        4U, 0U, 3U, 0U, 0U, 0U, 2U, 0U, 0xFFU, 0xFFU,
    };

    reset_run();
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_RECTS,
                              none, records, sizeof(records)) ==
                     MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT,
                 "a zero-width rectangle must fail the entire call");
    require_true(g_overlay_begin_calls == 0U,
                 "an invalid batch must leave the display workspace unclaimed");
    records[14] = 2U;
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_RECTS,
                              none, records, sizeof(records)) == MICROPYTHON_BINDING_OK &&
                 call_binding(MICROPYTHON_BINDING_OP_DISPLAY_PRESENT,
                              none, NULL, 0U) == MICROPYTHON_BINDING_OK &&
                 g_overlay_command_count == 2U &&
                 g_overlay_commands[0].x == 258U &&
                 g_overlay_commands[0].color == 0x07E0U &&
                 g_overlay_commands[1].width == 2U,
                 "a valid retry must present exactly its little-endian rectangles");

    reset_run();
    for(size_t offset = 0U; offset < sizeof(full);
        offset += MICROPYTHON_BINDING_RECT_BYTES)
        memcpy(full + offset, records, MICROPYTHON_BINDING_RECT_BYTES);
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_RECTS,
                              none, full, sizeof(full)) == MICROPYTHON_BINDING_OK &&
                 call_binding(MICROPYTHON_BINDING_OP_DISPLAY_PRESENT,
                              none, NULL, 0U) == MICROPYTHON_BINDING_OK &&
                 g_overlay_command_count == MICROPYTHON_BINDING_RECTS_MAX &&
                 g_overlay_commands[MICROPYTHON_BINDING_RECTS_MAX - 1U].color == 0x07E0U,
                 "one call must carry a complete 256-command frame");
}

static void test_combined_display_frame(void)
{
    uint32_t background[6] = {0x1122U};
    uint8_t record[] = {0, 0, 1, 0, 3, 0, 2, 0, 0x34, 0x12};
    uint8_t full[MICROPYTHON_BINDING_RECTS_BYTES];
    reset_run();
    require_true(!micropython_capability_bridge_display_presented(),
                 "a new run has not presented a display frame");
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_CLEAR,
                              background, NULL, 0U) == MICROPYTHON_BINDING_OK,
                 "stage a predecessor");
    record[4] = 0U;
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_FRAME,
                              background, record, sizeof(record)) ==
                     MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT &&
                 g_overlay_present_calls == 0U,
                 "invalid combined frame must never reach present");
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_PRESENT,
                              NULL, NULL, 0U) == MICROPYTHON_BINDING_OK &&
                 g_overlay_command_count == 1U &&
                 g_overlay_commands[0].color == 0x1122U,
                 "invalid combined frame preserves the preceding stage");
    record[4] = 3U;
    for(size_t offset = 0; offset < sizeof(full); offset += sizeof(record))
        memcpy(full + offset, record, sizeof(record));
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_FRAME,
                              background, full, sizeof(full)) ==
                     MICROPYTHON_BINDING_ERROR_INVALID_ARGUMENT,
                 "combined frame reserves one command for the background");
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_FRAME,
                              background, full, sizeof(full) - sizeof(record)) ==
                     MICROPYTHON_BINDING_OK &&
                 g_overlay_command_count == LCD_OVERLAY_COMMAND_MAX &&
                 g_overlay_commands[0].type == LCD_OVERLAY_COMMAND_CLEAR &&
                 micropython_capability_bridge_display_presented() &&
                 g_overlay_commands[1].color == 0x1234U,
                 "combined frame installs clear and all 255 rectangles");
    g_overlay_present_result = LCD_OVERLAY_PRESENT_CANCELLED;
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_FRAME,
                              background, record, sizeof(record)) ==
                     MICROPYTHON_BINDING_ERROR_TIMEOUT,
                 "combined frame propagates an interrupted present");
    g_overlay_present_result = LCD_OVERLAY_PRESENT_OK;
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_PRESENT,
                              NULL, NULL, 0U) == MICROPYTHON_BINDING_OK &&
                 g_overlay_command_count == 2U,
                 "legacy present can retry the complete combined stage");
}

static void test_display_limit_clear_recovery_and_cleanup(void)
{
    static const uint8_t text[] = {'X'};
    uint32_t rect[6] = {1U, 1U, 2U, 2U, 0xFFFFU, 0U};
    uint32_t label[6] = {1U, 1U, 0xFFFFU, 0U, 0U, 0U};
    uint32_t clear[6] = {0x0020U, 0U, 0U, 0U, 0U, 0U};
    uint32_t none[6] = {0U, 0U, 0U, 0U, 0U, 0U};

    reset_run();
    for(size_t i = 0U; i < LCD_OVERLAY_COMMAND_MAX - 1U; i++)
        require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_RECT,
                                  rect, NULL, 0U) ==
                         MICROPYTHON_BINDING_OK,
                     "atomic text fixture must fill all but one command");
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_TEXT,
                              label, text, sizeof(text)) ==
                     MICROPYTHON_BINDING_ERROR_LIMIT,
                 "two-command text append must report capacity failure");
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_PRESENT,
                              none, NULL, 0U) == MICROPYTHON_BINDING_OK &&
                 g_overlay_command_count == LCD_OVERLAY_COMMAND_MAX - 1U &&
                 g_overlay_text_length == 0U,
                 "failed text append must roll back its background command");

    reset_run();
    for(size_t i = 0U; i < LCD_OVERLAY_COMMAND_MAX; i++)
        require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_RECT,
                                  rect, NULL, 0U) ==
                         MICROPYTHON_BINDING_OK,
                     "bounded display command buffer must accept its limit");
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_RECT,
                              rect, NULL, 0U) ==
                     MICROPYTHON_BINDING_ERROR_LIMIT,
                 "display command overflow must be explicit");
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_PRESENT,
                              none, NULL, 0U) == MICROPYTHON_BINDING_OK &&
                 g_overlay_present_calls == 1U &&
                 g_overlay_command_count == LCD_OVERLAY_COMMAND_MAX,
                 "failed append must leave the valid bounded frame presentable");
    require_true(call_binding(MICROPYTHON_BINDING_OP_DISPLAY_CLEAR,
                              clear, NULL, 0U) == MICROPYTHON_BINDING_OK &&
                 call_binding(MICROPYTHON_BINDING_OP_DISPLAY_PRESENT,
                              none, NULL, 0U) == MICROPYTHON_BINDING_OK,
                 "clear must recover from staging overflow");
    require_true(g_overlay_present_calls == 2U &&
                 g_overlay_command_count == 1U &&
                 g_overlay_commands[0].type == LCD_OVERLAY_COMMAND_CLEAR,
                 "recovered frame must contain only the new clear command");
    micropython_capability_bridge_cleanup();
    micropython_capability_bridge_cleanup();
    require_true(g_overlay_release_calls == 1U &&
                 g_overlay_released_run_id == g_run_id,
                 "display lease must be released exactly once for its run");
}

static void test_cleanup_failure_attempts_remaining_channels(void)
{
    uint32_t led[6] = {50U};
    uint32_t rgb[6] = {50U, 10U, 20U};
    reset_run();
    require_true(call_binding(MICROPYTHON_BINDING_OP_LED, led, NULL, 0U) == MICROPYTHON_BINDING_OK,
        "LED session opens");
    require_true(call_binding(MICROPYTHON_BINDING_OP_RGB, rgb, NULL, 0U) == MICROPYTHON_BINDING_OK,
        "RGB session opens");
    uint32_t uart[6] = {115200U};
    require_true(call_binding(MICROPYTHON_BINDING_OP_UART_INIT, uart, NULL, 0U) == MICROPYTHON_BINDING_OK,
        "External Link session opens");
    g_external_retire_result = HK_ERR_DEADLINE_EXCEEDED;
    g_fail_light_retire = 1U;
    require_true(micropython_capability_bridge_cleanup() == HK_ERR_DEADLINE_EXCEEDED,
        "first cleanup error is returned");
    require_true(g_retired_light_mask == (HK_LIGHTS_CHANNEL_ILLUMINATION | HK_LIGHTS_CHANNEL_RGB) &&
        g_overlay_release_calls == 1U, "failure cannot skip remaining cleanup");
    require_true(!g_deadline_mismatch && g_light_cleanup_deadline != 0U &&
        g_light_cleanup_deadline == g_display_cleanup_deadline &&
        g_external_cleanup_deadline == g_display_cleanup_deadline,
        "external link, lights and display share the original cleanup deadline");
    g_fail_light_retire = 0U;
    g_external_retire_result = HK_OK;
}
static void test_failed_display_retire_invalidates_once(void)
{
    reset_run();
    g_overlay_release_result = HK_ERR_DEADLINE_EXCEEDED;
    require_true(micropython_capability_bridge_cleanup() == HK_ERR_DEADLINE_EXCEEDED,
        "failed display close reported");
    require_true(g_overlay_release_calls == 1U, "retirement attempted once");
    g_overlay_release_result = HK_OK;
    require_true(micropython_capability_bridge_cleanup() == HK_OK && g_overlay_release_calls == 1U,
        "retired display is not released again");
    micropython_capability_bridge_prepare(g_run_id + 1U);
    require_true(g_overlay_acquire_calls == 2U, "next run opens a fresh session");
}

static void test_audio_record_and_stop(void)
{
    uint8_t samples[HK_AUDIO_PCM_MAX_BYTES];
    uint32_t arguments[6] = {sizeof(samples)};
    size_t length = 0U;

    reset_run();
    require_true(micropython_binding_call(
        MICROPYTHON_BINDING_OP_AUDIO_RECORD, arguments, NULL, 0U,
        samples, sizeof(samples), &length) == MICROPYTHON_BINDING_OK,
        "full audio buffer must complete after the ordinary RPC deadline");
    require_true(length == sizeof(samples) && !g_audio_pcm,
                 "audio must return the full buffer and retire it");
    for(size_t i = 0; i < length; i++)
        require_true(samples[i] == (uint8_t)i,
                     "audio must copy all recorded bytes to the caller");

    reset_run();
    g_interrupt_on_poll = 2U;
    g_run_deadline_us = 125000U;
    samples[0] = 42U;
    require_true(micropython_binding_call(
        MICROPYTHON_BINDING_OP_AUDIO_RECORD, arguments, NULL, 0U,
        samples, sizeof(samples), &length) == MICROPYTHON_BINDING_ERROR_NOT_ACTIVE,
        "STOP must cancel a pending audio request");
    require_true(!g_audio_pcm && !g_unwind_before_ack && g_vm_hook_calls == 1U &&
                 length == 0U && samples[0] == 42U,
                 "STOP must retire audio before the VM unwinds");
    require_true(g_audio_cancel_deadline == g_run_deadline_us,
                 "audio cancellation must preserve the earlier run deadline");

    reset_run();
    g_run_deadline_us = 125000U;
    require_true(micropython_binding_call(
        MICROPYTHON_BINDING_OP_AUDIO_RECORD, arguments, NULL, 0U,
        samples, sizeof(samples), &length) == MICROPYTHON_BINDING_ERROR_NOT_ACTIVE,
        "run expiry must cancel a pending audio request");
    require_true(!g_audio_pcm && g_audio_cancel_deadline == g_run_deadline_us && length == 0U,
                 "expired audio must retire with the original run deadline and no result bytes");
}

static void test_accelerometer_binding(void)
{
    uint8_t available;
    int16_t axes[3];
    size_t length;
    reset_run();
    g_accelerometer_present = 1U;
    require_true(micropython_binding_call(MICROPYTHON_BINDING_OP_ACCELEROMETER_AVAILABLE,
        NULL, NULL, 0U, &available, sizeof(available), &length) == MICROPYTHON_BINDING_OK &&
        length == 1U && available, "accelerometer capability availability");

    g_acceleration_status = HK_PENDING;
    require_true(micropython_binding_call(MICROPYTHON_BINDING_OP_ACCELEROMETER_READ,
        NULL, NULL, 0U, (uint8_t *)axes, sizeof(axes), &length) == MICROPYTHON_BINDING_OK &&
        length == 0U, "accelerometer startup returns no sample");
    g_acceleration_status = HK_OK;
    require_true(micropython_binding_call(MICROPYTHON_BINDING_OP_ACCELEROMETER_READ,
        NULL, NULL, 0U, (uint8_t *)axes, sizeof(axes), &length) == MICROPYTHON_BINDING_OK &&
        length == sizeof(axes) && axes[0] == -10 && axes[1] == 250 && axes[2] == 987,
        "accelerometer preserves signed milli-g and axis order");
    g_accelerometer_present = 0U;
    require_true(micropython_binding_call(MICROPYTHON_BINDING_OP_ACCELEROMETER_READ,
        NULL, NULL, 0U, (uint8_t *)axes, sizeof(axes), &length) ==
        MICROPYTHON_BINDING_ERROR_UNAVAILABLE, "absent accelerometer is unavailable");
}

static vision_result_snapshot_t read_vision_through_bridge(void)
{
    vision_result_snapshot_t snapshot;
    size_t length;
    require_true(micropython_binding_call(MICROPYTHON_BINDING_OP_VISION_RESULTS,
        NULL, NULL, 0U, (uint8_t *)&snapshot, sizeof(snapshot), &length) ==
        MICROPYTHON_BINDING_OK && length == sizeof(snapshot),
        "vision RPC copies a complete snapshot");
    return snapshot;
}

static void test_vision_binding(void)
{
    reset_run();
    vision_result_snapshot_t empty = read_vision_through_bridge();
    require_true(empty.source == VISION_SOURCE_NONE && empty.count == 0U &&
                 empty.qr_length == 0U, "no producer gives an empty snapshot");

    const vision_result_item_t block = {
        .kind = VISION_ITEM_BLOCK, .x0 = 12U, .y0 = 34U, .x1 = 210U, .y1 = 180U,
    };
    uint8_t payload[VISION_RESULT_MAX_QR_BYTES];
    for(size_t i = 0U; i < sizeof(payload); i++)
        payload[i] = (uint8_t)i;
    vision_result_publish_qr(640U, 480U, &block, payload, sizeof(payload));
    vision_result_clear(VISION_SOURCE_FACE);

    vision_result_snapshot_t native;
    hk_vision_read(&native);
    vision_result_snapshot_t bridge = read_vision_through_bridge();
    require_true(bridge.frame_id == native.frame_id && bridge.frame_id == empty.frame_id + 1U &&
                 bridge.source == native.source && bridge.source == VISION_SOURCE_QR &&
                 bridge.count == native.count && bridge.count == 1U &&
                 bridge.width == native.width && bridge.width == 640U &&
                 bridge.height == native.height && bridge.height == 480U &&
                 memcmp(bridge.items, native.items, sizeof(bridge.items)) == 0 &&
                 bridge.items[0].x0 == block.x0 &&
                 bridge.qr_length == native.qr_length && bridge.qr_length == sizeof(payload) &&
                 memcmp(bridge.qr_payload, native.qr_payload, sizeof(payload)) == 0 &&
                 memcmp(bridge.qr_payload, payload, sizeof(payload)) == 0,
                 "native reader and Python RPC see the same geometry and binary QR bytes");
    require_true(read_vision_through_bridge().frame_id == bridge.frame_id,
                 "reading does not consume a publication");

    const vision_result_item_t items[VISION_RESULT_MAX_ITEMS + 1U] = {
        { .kind = VISION_ITEM_BLOCK, .id = 587U, .flags = 2U, .confidence = 820U },
    };
    vision_result_publish(VISION_SOURCE_APRILTAG, 320U, 240U, items, VISION_RESULT_MAX_ITEMS + 1U);
    bridge = read_vision_through_bridge();
    require_true(bridge.source == VISION_SOURCE_APRILTAG && bridge.count == VISION_RESULT_MAX_ITEMS &&
                 bridge.qr_length == 0U && bridge.qr_payload[42] == 0U &&
                 bridge.items[0].id == 587U && bridge.items[0].flags == 2U &&
                 bridge.items[0].confidence == 820U, "new producer replaces QR data and caps results");
    vision_result_clear(VISION_SOURCE_APRILTAG);
    empty = read_vision_through_bridge();
    require_true(empty.frame_id == bridge.frame_id + 1U && empty.source == VISION_SOURCE_NONE &&
                 empty.count == 0U && empty.items[0].id == 0U && empty.width == 0U &&
                 empty.height == 0U, "producer exit clears its result");
}

int main(int argc, char **argv)
{
#ifdef HK_K210_SHARED_SCRIPT_TRACE
    if(argc > 1)
        return hk_test_k210_script_trace(argc, argv);
#else
    (void)argc;
    (void)argv;
#endif
    test_timeout_cancels_before_dispatch();
    test_stop_acknowledged_before_vm_unwind();
    test_runtime_interrupt_blocks_queued_dispatch();
    test_expired_or_invalid_rpc_blocks_dispatch();
    test_led_publishes_earliest_deadline();
    test_provider_deadlines_include_queue_time();
    test_uart_clock_failure_keeps_retiring_the_request();
    test_uart_timeout_prevents_late_completion();
    test_cleanup_is_idempotent();
    test_uart_completion_waits_for_transmitter_drain();
    test_i2c_controller_binding_uses_public_provider();
    test_unsupported_display_and_external_operations();
    test_display_stages_until_present();
    test_display_cancel_preserves_stage_for_retry();
    test_display_uses_provider_geometry();
    test_display_rects_rolls_back_invalid_batch();
    test_combined_display_frame();
    test_display_limit_clear_recovery_and_cleanup();
    micropython_capability_bridge_cleanup();
    test_cleanup_failure_attempts_remaining_channels();
    test_failed_display_retire_invalidates_once();
    test_audio_record_and_stop();
    test_accelerometer_binding();
    test_vision_binding();
    puts("MICROPYTHON_BINDINGS_OK cases=22");
    return 0;
}

hk_result_t external_link_service_claim(uint64_t features, hk_external_link_t *session)
{
    g_external_suspend_calls++;
    if(g_external_claim_result != HK_OK)
        return g_external_claim_result;
    return hk_external_link_open(hk_external_link_service(), features, session);
}

void external_link_service_restore(const hk_external_link_t *session)
{
    assert(session && !session->service);
    g_external_resume_calls++;
    g_cleanup_events[g_cleanup_event_count++] = 1U;
}
void settings_lights_suspend(uint32_t channels)
{
    (void)channels;
}
void settings_lights_restore(uint32_t channels)
{
    if(channels & HK_LIGHTS_CHANNEL_ILLUMINATION)
    {
        g_illum_restore_calls++;
        g_cleanup_events[g_cleanup_event_count++] = 2U;
    }
    if(channels & HK_LIGHTS_CHANNEL_RGB)
    {
        g_rgb_restore_calls++;
        g_cleanup_events[g_cleanup_event_count++] = 3U;
    }
}
uint32_t hk_input_state(void) { return 0x0aU; }

struct hk_display_service { uint8_t unused; };
static const hk_display_service_t s_display_binding = {0};
const hk_display_service_t *hk_display_service(void) { return &s_display_binding; }
hk_result_t hk_display_get_info(const hk_display_t *handle, hk_display_info_t *info)
{
    if(!handle || !info)
        return HK_ERR_INVALID_ARGUMENT;
    *info = (hk_display_info_t){.width = g_display_width, .height = g_display_height};
    return HK_OK;
}
hk_result_t hk_display_open(const hk_display_service_t *service,
    uint32_t plane, hk_display_t *handle)
{
    if(!service || !handle || plane != HK_DISPLAY_PLANE_OVERLAY)
        return HK_ERR_INVALID_ARGUMENT;
    g_overlay_acquire_calls++;
    g_overlay_acquired_run_id = g_run_id;
    *handle = (hk_display_t){service, plane};
    return HK_OK;
}
hk_result_t hk_display_retire(hk_display_t *handle, hk_deadline_t deadline)
{
    g_display_cleanup_deadline = deadline.at_us;
    g_overlay_release_calls++;
    g_overlay_released_run_id = g_run_id;
    g_cleanup_events[g_cleanup_event_count++] = 4U;
    if(handle) *handle = (hk_display_t){0};
    return g_overlay_release_result;
}

hk_result_t hk_display_begin_batch(
    const hk_display_t *handle)
{
    (void)handle;
    g_overlay_begin_calls++;
    g_overlay_command_count = 0U;
    g_overlay_text_length = 0U;
    return HK_OK;
}

static hk_result_t display_append(
    uint8_t type, const hk_display_rect_t *rect, uint16_t color,
    const char *text, uint32_t text_bytes, uint8_t filled)
{
    test_display_command_t *command;

    if(g_overlay_command_count >= LCD_OVERLAY_COMMAND_MAX ||
       text_bytes > LCD_OVERLAY_TEXT_MAX - g_overlay_text_length)
        return HK_ERR_LIMIT;
    command = &g_overlay_commands[g_overlay_command_count++];
    *command = (test_display_command_t){
        type, filled, rect ? (uint16_t)rect->x : 0U,
        rect ? (uint16_t)rect->y : 0U,
        rect ? (uint16_t)rect->width : 320U,
        rect ? (uint16_t)rect->height : 240U,
        color, (uint16_t)g_overlay_text_length, (uint16_t)text_bytes,
    };
    if(text_bytes)
    {
        memcpy(g_overlay_text + g_overlay_text_length, text, text_bytes);
        g_overlay_text_length += text_bytes;
    }
    return HK_OK;
}

hk_result_t hk_display_clear(
    const hk_display_t *handle, uint16_t color)
{
    (void)handle;
    return display_append(
        LCD_OVERLAY_COMMAND_CLEAR, NULL, color, NULL, 0U, 1U);
}

hk_result_t hk_display_fill_rect(
    const hk_display_t *handle,
    const hk_display_rect_t *rect, uint16_t color)
{
    (void)handle;
    return display_append(
        LCD_OVERLAY_COMMAND_FILL, rect, color, NULL, 0U, 1U);
}

hk_result_t hk_display_stroke_rect(
    const hk_display_t *handle,
    const hk_display_rect_t *rect, uint16_t color)
{
    (void)handle;
    return display_append(
        LCD_OVERLAY_COMMAND_RECT, rect, color, NULL, 0U, 0U);
}

hk_result_t hk_display_text(
    const hk_display_t *handle,
    const hk_display_rect_t *bounds, const char *utf8,
    uint32_t size_bytes, uint16_t color)
{
    (void)handle;
    return display_append(
        LCD_OVERLAY_COMMAND_TEXT, bounds, color,
        utf8, size_bytes, 0U);
}

hk_result_t hk_display_overlay_present(
    const hk_display_t *handle,
    hk_deadline_t deadline, const hk_cancel_t *cancel, uint8_t *has_commands)
{
    (void)handle;
    g_display_operation_deadline = deadline.at_us;
    if(cancel && cancel->probe && cancel->probe(cancel->context))
        return HK_ERR_CANCELLED;
    g_overlay_present_calls++;
    if(g_overlay_present_result == HK_OK)
        *has_commands = g_overlay_command_count != 0U;
    return g_overlay_present_result;
}

static size_t g_edit_commands, g_edit_text;
static test_display_command_t g_edit_first;

hk_result_t hk_display_overlay_edit_begin(const hk_display_t *handle)
{
    (void)handle;
    if(g_overlay_edit_result != HK_OK)
        return g_overlay_edit_result;
    g_edit_commands = g_overlay_command_count;
    g_edit_text = g_overlay_text_length;
    g_edit_first = g_overlay_commands[0];
    return HK_OK;
}

hk_result_t hk_display_overlay_edit_finish(const hk_display_t *handle, uint8_t rollback)
{
    (void)handle;
    if(rollback)
    {
        g_overlay_commands[0] = g_edit_first;
        g_overlay_command_count = g_edit_commands;
        g_overlay_text_length = g_edit_text;
    }
    return HK_OK;
}

hk_result_t hk_display_overlay_replace(const hk_display_t *handle, const uint16_t *color)
{
    g_overlay_command_count = 0U;
    g_overlay_text_length = 0U;
    return color ? hk_display_clear(handle, *color) : HK_OK;
}

#ifndef HK_K210_SHARED_SCRIPT_TRACE
struct hk_lights_service { uint8_t unused; };
static const hk_lights_service_t s_lights_binding = {0};
const hk_lights_service_t *hk_lights_service(void) { return &s_lights_binding; }
hk_result_t hk_lights_open(const hk_lights_service_t *service, uint32_t channels, hk_lights_t *handle)
{
    if(!handle || !service || channels == 0U) return HK_ERR_INVALID_ARGUMENT;
    *handle = (hk_lights_t){service, channels};
    return HK_OK;
}
hk_result_t hk_lights_close(hk_lights_t *handle, hk_deadline_t deadline)
{
    (void)deadline;
    if(!handle) return HK_ERR_INVALID_ARGUMENT;
    *handle = (hk_lights_t){0};
    return HK_OK;
}
hk_result_t hk_lights_retire(hk_lights_t *handle, hk_deadline_t deadline)
{
    uint32_t channels = handle->channels;
    if(channels) {
        if(g_light_cleanup_deadline && g_light_cleanup_deadline != deadline.at_us)
            g_deadline_mismatch = 1U;
        g_light_cleanup_deadline = deadline.at_us;
        g_retired_light_mask |= channels;
    }
    hk_result_t result = hk_lights_close(handle, deadline);
    return channels == HK_LIGHTS_CHANNEL_ILLUMINATION && g_fail_light_retire ? HK_ERR_IO : result;
}

hk_result_t hk_lights_set_level(
    const hk_lights_t *handle, uint32_t channel,
    uint16_t level, hk_deadline_t deadline, const hk_cancel_t *cancel)
{
    (void)handle;
    (void)channel;
    (void)level;
    (void)deadline;
    if(cancel && cancel->probe && cancel->probe(cancel->context))
        return HK_ERR_CANCELLED;
    g_light_writes++;
    return HK_OK;
}

hk_result_t hk_lights_set_rgb(
    const hk_lights_t *handle, uint16_t red,
    uint16_t green, uint16_t blue, hk_deadline_t deadline,
    const hk_cancel_t *cancel)
{
    (void)handle;
    (void)red;
    (void)green;
    (void)blue;
    (void)deadline;
    if(cancel && cancel->probe && cancel->probe(cancel->context))
        return HK_ERR_CANCELLED;
    g_light_writes++;
    return HK_OK;
}
#endif

struct hk_external_link_service { uint8_t unused; };
static const hk_external_link_service_t s_external_binding = {0};
const hk_external_link_service_t *hk_external_link_service(void) { return &s_external_binding; }
hk_result_t hk_external_link_open(
    const hk_external_link_service_t *service,
    uint64_t mode_features, hk_external_link_t *handle)
{
    if(!service || !handle)
        return HK_ERR_INVALID_ARGUMENT;
    g_external_request_id = HK_CAPABILITY_ID_EXTERNAL_LINK;
    g_external_requested_features = mode_features;
    *handle = (hk_external_link_t){service, mode_features};
    return HK_OK;
}

hk_result_t hk_external_link_retire(
    hk_external_link_t *handle, hk_deadline_t deadline)
{
    g_external_cleanup_deadline = deadline.at_us;
    if(!handle)
        return HK_ERR_INVALID_ARGUMENT;
    g_external_operation_active = 0U;
    *handle = (hk_external_link_t){0};
    return g_external_retire_result;
}

hk_result_t hk_external_link_configure_uart(
    const hk_external_link_t *handle,
    const hk_external_link_uart_config_t *config)
{
    if(!handle || !config)
        return HK_ERR_INVALID_ARGUMENT;
    g_uart_init_calls++;
    return HK_OK;
}

hk_result_t hk_external_link_configure_i2c_controller(
    const hk_external_link_t *handle,
    const hk_external_link_i2c_controller_config_t *config)
{
    return handle && config ? HK_OK : HK_ERR_INVALID_ARGUMENT;
}

hk_result_t hk_external_link_uart_write_begin(
    const hk_external_link_t *handle,
    const hk_buffer_view_t *tx, hk_deadline_t deadline,
    const hk_cancel_t *cancel, hk_external_link_op_t *operation)
{
    g_external_operation_deadline = deadline.at_us;
    (void)cancel;
    if(!handle || !tx || !operation)
        return HK_ERR_INVALID_ARGUMENT;
    g_external_tx = (const uint8_t *)tx->data;
    g_external_rx = NULL;
    g_external_tx_size = tx->size_bytes;
    g_external_rx_size = 0U;
    g_external_tx_done = 0U;
    g_external_rx_done = 0U;
    g_external_operation_kind = HK_EXTERNAL_LINK_OP_UART_WRITE;
    g_external_operation_active = 1U;
    operation->slot = 1U;
    operation->generation = ++g_external_operation_generation;
    return HK_PENDING;
}

hk_result_t hk_external_link_uart_read(
    const hk_external_link_t *handle,
    hk_buffer_view_t *rx, uint32_t *received_bytes)
{
    (void)handle;
    (void)rx;
    *received_bytes = 0U;
    return HK_OK;
}

hk_result_t hk_external_link_i2c_transfer_begin(
    const hk_external_link_t *handle,
    const hk_external_link_i2c_transfer_t *transfer,
    hk_deadline_t deadline, const hk_cancel_t *cancel,
    hk_external_link_op_t *operation)
{
    (void)handle;
    g_external_operation_deadline = deadline.at_us;
    (void)cancel;
    if(!transfer || !operation)
        return HK_ERR_INVALID_ARGUMENT;
    g_external_tx = (const uint8_t *)transfer->tx.data;
    g_external_rx = (uint8_t *)transfer->rx.data;
    g_external_tx_size = transfer->tx.size_bytes;
    g_external_rx_size = transfer->rx.size_bytes;
    g_external_tx_done = 0U;
    g_external_rx_done = 0U;
    g_external_operation_kind = HK_EXTERNAL_LINK_OP_I2C_TRANSFER;
    g_external_operation_active = 1U;
    operation->slot = 1U;
    operation->generation = ++g_external_operation_generation;
    return HK_PENDING;
}

static void external_progress(hk_external_link_op_progress_t *progress)
{
    uint32_t flags = g_external_operation_active ? 0U :
        HK_EXTERNAL_LINK_PROGRESS_TERMINAL;

    *progress = (hk_external_link_op_progress_t){
        sizeof(*progress), HK_EXTERNAL_LINK_OP_PROGRESS_VERSION,
        g_external_operation_kind, g_external_tx_done, g_external_rx_done,
        flags, g_external_operation_active ? HK_PENDING : HK_OK, 0U,
    };
}

hk_result_t hk_external_link_poll(
    const hk_external_link_t *handle,
    const hk_external_link_op_t *operation,
    hk_external_link_op_progress_t *progress)
{
    uint32_t budget = 32U;

    (void)handle;
    (void)operation;
    if(!g_external_operation_active)
    {
        external_progress(progress);
        return HK_OK;
    }
    if(g_external_operation_kind == HK_EXTERNAL_LINK_OP_UART_WRITE)
    {
        uint32_t count = g_external_tx_size - g_external_tx_done;

        if(count > budget)
            count = budget;
        if(count > g_uart_budget)
            count = (uint32_t)g_uart_budget;
        if(count > sizeof(g_uart_bytes) - g_uart_length)
            count = (uint32_t)(sizeof(g_uart_bytes) - g_uart_length);
        memcpy(g_uart_bytes + g_uart_length,
               g_external_tx + g_external_tx_done, count);
        g_uart_length += count;
        g_external_tx_done += count;
        if(g_external_tx_done == g_external_tx_size && g_uart_idle)
            g_external_operation_active = 0U;
    }
    else
    {
        uint32_t count = g_external_tx_size - g_external_tx_done;

        if(count > budget)
            count = budget;
        g_external_tx_done += count;
        budget -= count;
        count = g_external_rx_size - g_external_rx_done;
        if(count > budget)
            count = budget;
        for(uint32_t index = 0U; index < count; index++)
            g_external_rx[g_external_rx_done + index] =
                (uint8_t)(0x80U + g_external_rx_done + index);
        g_external_rx_done += count;
        if(g_external_tx_done == g_external_tx_size &&
           g_external_rx_done == g_external_rx_size)
            g_external_operation_active = 0U;
    }
    external_progress(progress);
    return g_external_operation_active ? HK_PENDING : HK_OK;
}

hk_result_t hk_external_link_cancel(
    const hk_external_link_t *handle,
    const hk_external_link_op_t *operation,
    hk_external_link_op_progress_t *progress)
{
    (void)handle;
    (void)operation;
    g_external_cancel_calls++;
    if(g_external_cancel_pending)
    {
        g_external_cancel_pending = 0U;
        external_progress(progress);
        return HK_PENDING;
    }
    g_external_operation_active = 0U;
    external_progress(progress);
    progress->terminal_result = HK_ERR_CANCELLED;
    return HK_ERR_CANCELLED;
}

struct hk_time { uint8_t binding; };
static const hk_time_t s_time = {1U};
const hk_time_t *hk_time_service(void) { return &s_time; }

hk_result_t hk_time_now_us(
    const hk_time_t *handle, uint64_t *value)
{
    (void)handle;
    if(g_clock_fault)
        return HK_ERR_INTERNAL;
    *value = g_now_us;
    return HK_OK;
}

hk_result_t hk_time_deadline_after_us(
    const hk_time_t *handle,
    uint64_t duration_us, hk_deadline_t *deadline)
{
    (void)handle;
    if(g_clock_fault)
        return HK_ERR_INTERNAL;
    deadline->at_us = g_now_us + duration_us;
    return HK_OK;
}

static void test_sleep_ms(uint32_t duration_ms)
{
    g_sleep_calls++;
#ifdef HK_K210_SHARED_SCRIPT_TRACE
    lights_normative_backend_set_now(g_now_us);
    hk_test_k210_script_before_dispatch();
#endif
    if(g_sleep_calls == 1U && g_schedule == SCHEDULE_RUN_STOP_BEFORE_DISPATCH)
        g_run_stop_requested = 1U;
    if(g_sleep_calls == 1U && g_schedule == SCHEDULE_RUN_EXPIRY_BEFORE_DISPATCH)
        g_run_deadline_us = ++g_now_us;
    if(g_sleep_calls == 1U && g_schedule == SCHEDULE_RPC_EXPIRY_BEFORE_DISPATCH)
        g_now_us += 500000ULL;
    if(g_sleep_calls == 1U && g_schedule == SCHEDULE_RPC_CLOCK_FAIL_BEFORE_DISPATCH)
        g_clock_fault = 1U;
    if(g_sleep_calls == 1U && g_schedule == SCHEDULE_DELAYED_FIRST_DISPATCH)
        g_now_us += 300000ULL;
    if(g_sleep_calls == 1U && g_schedule == SCHEDULE_UART_CLOCK_FAIL_WHILE_PENDING)
    {
        micropython_capability_bridge_tick();
        g_clock_fault = 1U;
        micropython_capability_bridge_tick();
        g_clock_fault = 0U;
        micropython_capability_bridge_tick();
        return;
    }
    if(g_schedule == SCHEDULE_TIMEOUT_BEFORE_TICK && g_sleep_calls == 1U)
    {
        g_now_us += 600000ULL;
        return;
    }
    if(g_schedule == SCHEDULE_UART_TICK_THEN_TIMEOUT && g_sleep_calls == 1U)
    {
        micropython_capability_bridge_tick();
        g_now_us += 4000000ULL;
        micropython_capability_bridge_tick();
        return;
    }
    if(g_schedule == SCHEDULE_UART_DRAIN)
    {
        if(g_sleep_calls == 1U)
        {
            micropython_capability_bridge_tick();
            if(g_uart_length != 0U &&
               micropython_capability_bridge_test_request_pending())
                g_queued_pending_observed = 1U;
        }
        else
        {
            g_uart_idle = 1U;
            micropython_capability_bridge_tick();
        }
        g_now_us += (uint64_t)duration_ms * 1000ULL;
        return;
    }
    micropython_capability_bridge_tick();
    g_now_us += (uint64_t)duration_ms * 1000ULL;
}

hk_result_t hk_time_sleep_until(
    const hk_time_t *handle,
    hk_deadline_t wake_target, hk_deadline_t operation_deadline,
    const hk_cancel_t *cancel)
{
    uint64_t remaining;

    (void)handle;
    (void)operation_deadline;
    if(cancel && cancel->probe && cancel->probe(cancel->context))
        return HK_ERR_CANCELLED;
    remaining = wake_target.at_us > g_now_us ?
        wake_target.at_us - g_now_us : 0U;
    test_sleep_ms((uint32_t)((remaining + 999U) / 1000U));
    return HK_OK;
}

uint8_t micropython_runtime_run_cancelled(uint32_t run_id)
{
    return run_id != g_run_id || g_run_stop_requested || (g_run_deadline_us && g_now_us >= g_run_deadline_us);
}

void micropython_runtime_get_status(micropython_runtime_status_t *status)
{
    *status = (micropython_runtime_status_t){.run_id = g_run_id, .deadline_us = g_run_deadline_us};
}

uint8_t micropython_runtime_interrupt_pending(void)
{
    g_interrupt_poll++;
    return micropython_runtime_run_cancelled(g_run_id) ||
           (g_interrupt_on_poll && g_interrupt_poll >= g_interrupt_on_poll);
}

void micropython_runtime_vm_hook(void)
{
    g_vm_hook_calls++;
    if(!micropython_capability_bridge_test_cancel_acknowledged())
        g_unwind_before_ack++;
}
