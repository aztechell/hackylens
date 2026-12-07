#include "../../../firmware/src/capabilities/external_link_provider.h"

#include <hackylens/capability/external_link.h>

#include <limits.h>
#include <stddef.h>
#include <string.h>

#include "../hal/hal_external_link.h"
#include "../hal/hal_time.h"

#define K210_EXTERNAL_MAX_BYTES 256U
#define K210_EXTERNAL_POLL_BYTES 32U
#define K210_EXTERNAL_UART_MIN_BAUD 1200U
#define K210_EXTERNAL_UART_MAX_BAUD 2000000U
#define K210_EXTERNAL_I2C_MIN_HZ 10000U
#define K210_EXTERNAL_I2C_MAX_HZ 1000000U
#define K210_EXTERNAL_OPERATION_SLOT 1U
#define K210_EXTERNAL_TARGET_EVENT_CAPACITY 2U
#define K210_EXTERNAL_TARGET_BUFFER_NONE UINT8_MAX

typedef enum
{
    K210_EXTERNAL_OP_NONE = 0,
    K210_EXTERNAL_OP_IN_FLIGHT,
    K210_EXTERNAL_OP_TERMINAL,
} k210_external_operation_state_t;

typedef struct
{
    k210_external_operation_state_t state;
    uint32_t generation;
    uint32_t kind;
    hk_deadline_t deadline;
    hk_cancel_t cancel;
    const uint8_t *tx;
    uint8_t *rx;
    uint32_t tx_size;
    uint32_t rx_size;
    uint32_t tx_done;
    uint32_t rx_done;
    uint16_t i2c_address;
    hk_result_t terminal_result;
    uint8_t controller_started;
    uint8_t terminal_observed;
} k210_external_operation_t;

typedef struct
{
    const hk_external_link_t *session;
    uint64_t mode_features;
    uint32_t mode;
    uint32_t uart_baud;
    uint32_t i2c_frequency_hz;
    uint32_t next_operation_generation;
    k210_external_operation_t operation;
    volatile uint32_t uart_rx_read;
    volatile uint32_t uart_rx_write;
    volatile uint32_t uart_rx_dropped;
    volatile uint32_t target_event_requested_bytes[2];
    volatile uint16_t target_event_received_bytes[2];
    volatile uint8_t target_event_type[2];
    volatile uint8_t target_event_buffer_slot[2];
    volatile uint8_t target_event_head;
    volatile uint8_t target_event_count;
    volatile uint8_t target_event_overflow;
    volatile uint8_t target_rx_discard;
    volatile uint16_t target_rx_size;
    uint8_t target_buffer[2][K210_EXTERNAL_MAX_BYTES];
    volatile uint16_t target_response_size[2];
    volatile uint32_t target_read_index;
    volatile uint16_t target_read_size;
    volatile uint16_t target_preload_offset;
    uint8_t target_stream_response;
    volatile uint8_t target_resume_read;
    volatile uint8_t target_preload_slot;
    volatile uint8_t target_active_slot;
    volatile uint8_t target_rx_slot;
    volatile uint8_t target_rx_active;
    volatile uint8_t target_preload_active;
    volatile uint8_t target_read_active;
    uint8_t active;
    uint8_t stop_pending;
    uint8_t uart_needs_start;
} k210_external_state_t;

static k210_external_state_t s_external;
static hk_external_link_state_t s_claim;

static uint8_t deadline_expired(hk_deadline_t deadline)
{
    return (uint8_t)(deadline.at_us != 0U &&
                     hal_time_us() >= deadline.at_us);
}

static uint8_t cancellation_requested(const hk_cancel_t *cancel)
{
    return (uint8_t)(cancel && cancel->probe &&
                     cancel->probe(cancel->context));
}

static void clear_target(k210_external_state_t *state)
{
    for(uint8_t slot = 0U;
        slot < K210_EXTERNAL_TARGET_EVENT_CAPACITY; ++slot)
    {
        state->target_event_type[slot] = HK_EXTERNAL_LINK_TARGET_EVENT_NONE;
        state->target_event_received_bytes[slot] = 0U;
        state->target_event_requested_bytes[slot] = 0U;
        state->target_event_buffer_slot[slot] =
            K210_EXTERNAL_TARGET_BUFFER_NONE;
    }
    state->target_event_head = 0U;
    state->target_event_count = 0U;
    state->target_event_overflow = 0U;
    state->target_rx_discard = 0U;
    state->target_rx_size = 0U;
    state->target_response_size[0] = 0U;
    state->target_response_size[1] = 0U;
    state->target_read_index = 0U;
    state->target_read_size = 0U;
    state->target_preload_offset = 0U;
    state->target_stream_response = 0U;
    state->target_resume_read = 0U;
    state->target_preload_slot = 0U;
    state->target_active_slot = K210_EXTERNAL_TARGET_BUFFER_NONE;
    state->target_rx_slot = K210_EXTERNAL_TARGET_BUFFER_NONE;
    state->target_rx_active = 0U;
    state->target_preload_active = 0U;
    state->target_read_active = 0U;
    memset(state->target_buffer, 0, sizeof(state->target_buffer));
}

static void reset_operation(k210_external_state_t *state)
{
    memset(&state->operation, 0, sizeof(state->operation));
}

static void clear_uart_rx(k210_external_state_t *state)
{
    state->uart_rx_read = 0U;
    state->uart_rx_write = 0U;
    state->uart_rx_dropped = 0U;
    __sync_synchronize();
}

static void uart_receive(void *context, uint8_t byte)
{
    k210_external_state_t *state = (k210_external_state_t *)context;
    uint32_t write;
    uint32_t read;

    if(!state || !state->active ||
       state->mode != HK_EXTERNAL_LINK_MODE_UART)
        return;
    write = state->uart_rx_write;
    __sync_synchronize();
    read = state->uart_rx_read;
    if((uint32_t)(write - read) >= K210_EXTERNAL_MAX_BYTES)
    {
        state->uart_rx_dropped++;
        return;
    }
    state->target_buffer[0][write & (K210_EXTERNAL_MAX_BYTES - 1U)] = byte;
    __sync_synchronize();
    state->uart_rx_write = write + 1U;
}

static hk_result_t ensure_uart_started(k210_external_state_t *state)
{
    if(state->uart_needs_start)
    {
        if(!hal_external_uart_init(state->uart_baud, uart_receive, state))
            return HK_ERR_IO;
        state->uart_needs_start = 0U;
    }
    return HK_OK;
}

static hk_result_t reset_uart(k210_external_state_t *state, uint64_t deadline_us)
{
    state->stop_pending = !hal_external_uart_stop(deadline_us);
    if(state->stop_pending)
        return HK_ERR_IO;
    clear_uart_rx(state);
    state->uart_needs_start = 1U;
    return HK_OK;
}

static hk_result_t stop_mode(k210_external_state_t *state, uint64_t deadline_us)
{
    const uint8_t uart_idle = hal_external_uart_stop(deadline_us);
    const uint8_t i2c_idle = hal_external_i2c_stop(deadline_us);
    state->stop_pending = !uart_idle || !i2c_idle;
    if(state->stop_pending)
        return HK_ERR_IO;
    clear_target(state);
    clear_uart_rx(state);
    reset_operation(state);
    state->mode = HK_EXTERNAL_LINK_MODE_UNCONFIGURED;
    return HK_OK;
}

static hk_result_t validate_owner(
    k210_external_state_t *state, const hk_external_link_t *session)
{
    if(!state || !state->active || state->session != session)
        return HK_ERR_INTERNAL;
    return HK_OK;
}

static hk_result_t validate_state(k210_external_state_t *state, const hk_external_link_t *session)
{
    hk_result_t result = validate_owner(state, session);
    return result == HK_OK && state->stop_pending ? HK_ERR_BUSY : result;
}

static hk_result_t validate_mode_feature(
    k210_external_state_t *state, uint64_t feature)
{
    if((state->mode_features & feature) == 0U)
        return HK_ERR_NOT_DECLARED;
    return HK_OK;
}

static hk_result_t set_mode(k210_external_state_t *state, uint32_t mode)
{
    if(state->operation.state == K210_EXTERNAL_OP_IN_FLIGHT)
        return HK_ERR_BUSY;
    if(state->mode != HK_EXTERNAL_LINK_MODE_UNCONFIGURED)
    {
        hk_result_t result = stop_mode(state, UINT64_MAX);
        if(result != HK_OK)
            return result;
    }
    else
    {
        clear_target(state);
        clear_uart_rx(state);
    }
    state->mode = mode;
    return HK_OK;
}

static hk_result_t k210_external_open(
    void *context, const hk_external_link_t *session, uint64_t mode_features)
{
    k210_external_state_t *state = (k210_external_state_t *)context;

    if(!state || !session || mode_features == 0U ||
       (mode_features & ~HK_EXTERNAL_LINK_FEATURES_0_1) != 0U)
        return HK_ERR_INVALID_ARGUMENT;
    if(state->active)
        return HK_ERR_BUSY;
    uint32_t next_generation = state->next_operation_generation;
    memset(state, 0, sizeof(*state));
    state->next_operation_generation = next_generation;
    state->session = session;
    state->mode_features = mode_features;
    state->active = 1U;
    return HK_OK;
}

static hk_result_t k210_external_close(
    void *context, const hk_external_link_t *session, hk_deadline_t deadline)
{
    k210_external_state_t *state = (k210_external_state_t *)context;
    hk_result_t result = validate_owner(state, session);

    if(result != HK_OK)
        return result;
    if(deadline_expired(deadline))
        return HK_ERR_DEADLINE_EXCEEDED;
    result = stop_mode(state, deadline.at_us);
    if(result != HK_OK)
        return deadline_expired(deadline) ? HK_ERR_DEADLINE_EXCEEDED : result;
    state->session = NULL;
    state->mode_features = 0U;
    state->active = 0U;
    return HK_OK;
}

static hk_result_t k210_external_info(
    void *context, const hk_external_link_t *session, hk_external_link_info_t *info)
{
    k210_external_state_t *state = (k210_external_state_t *)context;
    hk_result_t result = validate_state(state, session);

    if(result != HK_OK)
        return result;
    if(!info)
        return HK_ERR_INVALID_ARGUMENT;
    *info = (hk_external_link_info_t){
        sizeof(hk_external_link_info_t), HK_EXTERNAL_LINK_INFO_VERSION,
        HK_EXTERNAL_LINK_FEATURES_0_1,
        K210_EXTERNAL_UART_MIN_BAUD, K210_EXTERNAL_UART_MAX_BAUD,
        K210_EXTERNAL_I2C_MIN_HZ, K210_EXTERNAL_I2C_MAX_HZ,
        K210_EXTERNAL_POLL_BYTES,
        K210_EXTERNAL_MAX_BYTES, K210_EXTERNAL_MAX_BYTES,
        K210_EXTERNAL_MAX_BYTES, K210_EXTERNAL_MAX_BYTES, 0U,
    };
    return HK_OK;
}

static hk_result_t k210_external_mode(
    void *context, const hk_external_link_t *session, uint32_t *mode)
{
    k210_external_state_t *state = (k210_external_state_t *)context;
    hk_result_t result = validate_state(state, session);

    if(result != HK_OK)
        return result;
    if(!mode)
        return HK_ERR_INVALID_ARGUMENT;
    *mode = state->mode;
    return HK_OK;
}

static hk_result_t k210_external_configure_uart(
    void *context, const hk_external_link_t *session,
    const hk_external_link_uart_config_t *config)
{
    k210_external_state_t *state = (k210_external_state_t *)context;
    hk_result_t result = validate_state(state, session);

    if(result != HK_OK)
        return result;
    result = validate_mode_feature(state, HK_EXTERNAL_LINK_FEATURE_UART);
    if(result != HK_OK)
        return result;
    if(!config || config->baud < K210_EXTERNAL_UART_MIN_BAUD ||
       config->baud > K210_EXTERNAL_UART_MAX_BAUD)
        return HK_ERR_INVALID_ARGUMENT;
    result = set_mode(state, HK_EXTERNAL_LINK_MODE_UART);
    if(result != HK_OK)
        return result;
    state->uart_baud = config->baud;
    state->uart_needs_start = 1U;
    result = ensure_uart_started(state);
    if(result != HK_OK)
        state->mode = HK_EXTERNAL_LINK_MODE_UNCONFIGURED;
    return result;
}

static hk_result_t k210_external_configure_i2c_controller(
    void *context, const hk_external_link_t *session,
    const hk_external_link_i2c_controller_config_t *config)
{
    k210_external_state_t *state = (k210_external_state_t *)context;
    hk_result_t result = validate_state(state, session);

    if(result != HK_OK)
        return result;
    result = validate_mode_feature(
        state, HK_EXTERNAL_LINK_FEATURE_I2C_CONTROLLER);
    if(result != HK_OK)
        return result;
    if(!config || config->frequency_hz < K210_EXTERNAL_I2C_MIN_HZ ||
       config->frequency_hz > K210_EXTERNAL_I2C_MAX_HZ)
        return HK_ERR_INVALID_ARGUMENT;
    result = set_mode(state, HK_EXTERNAL_LINK_MODE_I2C_CONTROLLER);
    if(result == HK_OK)
        state->i2c_frequency_hz = config->frequency_hz;
    return result;
}

static hk_result_t k210_external_i2c_probe(
    void *context, const hk_external_link_t *session, uint8_t address,
    uint8_t *acknowledged)
{
    k210_external_state_t *state = (k210_external_state_t *)context;
    hk_result_t result = validate_state(state, session);
    if(result != HK_OK)
        return result;
    if(state->mode != HK_EXTERNAL_LINK_MODE_I2C_CONTROLLER)
        return HK_ERR_INVALID_STATE;
    if(state->operation.state == K210_EXTERNAL_OP_IN_FLIGHT)
        return HK_ERR_BUSY;

    switch(hal_external_i2c_probe(address))
    {
    case HAL_I2C_PROBE_ACK:  *acknowledged = 1U; return HK_OK;
    case HAL_I2C_PROBE_NACK: *acknowledged = 0U; return HK_OK;
    case HAL_I2C_PROBE_BUSY: return HK_ERR_BUSY;
    case HAL_I2C_PROBE_TIMEOUT: return HK_ERR_DEADLINE_EXCEEDED;
    default: return HK_ERR_FEATURE_UNAVAILABLE;
    }
}

static uint8_t target_event_index(uint8_t offset)
{
    return (uint8_t)((s_external.target_event_head + offset) & 1U);
}

static void target_discard_events(k210_external_state_t *state)
{
    for(uint8_t slot = 0U;
        slot < K210_EXTERNAL_TARGET_EVENT_CAPACITY; ++slot)
    {
        state->target_event_type[slot] = HK_EXTERNAL_LINK_TARGET_EVENT_NONE;
        state->target_event_received_bytes[slot] = 0U;
        state->target_event_requested_bytes[slot] = 0U;
        state->target_event_buffer_slot[slot] =
            K210_EXTERNAL_TARGET_BUFFER_NONE;
    }
    state->target_event_head = 0U;
    state->target_event_count = 0U;
}

static uint8_t target_buffer_reserved(uint8_t slot)
{
    uint8_t offset;

    if(s_external.target_rx_active && s_external.target_rx_slot == slot)
        return 1U;
    if(s_external.target_read_active && s_external.target_active_slot == slot)
        return 1U;
    if(s_external.target_preload_active &&
       s_external.target_preload_slot == slot)
        return 1U;
    for(offset = 0U; offset < s_external.target_event_count; ++offset)
    {
        uint8_t event_index = target_event_index(offset);

        if(s_external.target_event_type[event_index] ==
               HK_EXTERNAL_LINK_TARGET_EVENT_WRITE &&
           s_external.target_event_buffer_slot[event_index] == slot)
            return 1U;
    }
    return 0U;
}

static uint8_t target_find_free_buffer(void)
{
    for(uint8_t slot = 0U; slot < 2U; ++slot)
    {
        if(!target_buffer_reserved(slot))
            return slot;
    }
    return K210_EXTERNAL_TARGET_BUFFER_NONE;
}

static void target_latch_overflow(void)
{
    s_external.target_event_overflow = 1U;
}

static uint8_t target_queue_event(
    uint32_t type, uint32_t received, uint32_t requested,
    uint8_t buffer_slot)
{
    uint8_t index;

    if(s_external.target_event_overflow ||
       s_external.target_event_count >= K210_EXTERNAL_TARGET_EVENT_CAPACITY)
    {
        target_latch_overflow();
        return 0U;
    }
    index = target_event_index(s_external.target_event_count);
    s_external.target_event_type[index] = (uint8_t)type;
    s_external.target_event_received_bytes[index] = (uint16_t)received;
    s_external.target_event_requested_bytes[index] = requested;
    s_external.target_event_buffer_slot[index] = buffer_slot;
    __sync_synchronize();
    s_external.target_event_count++;
    return 1U;
}

static void target_receive(uint8_t byte)
{
    uint16_t size;

    /* A new request abandons any unread response bytes before allocating RX. */
    if(s_external.target_stream_response && !s_external.target_rx_active)
    {
        s_external.target_preload_active = 0U;
        s_external.target_resume_read = 0U;
    }
    if(s_external.target_event_overflow || s_external.target_rx_discard)
    {
        s_external.target_rx_discard = 1U;
        return;
    }
    if(!s_external.target_rx_active)
    {
        uint8_t slot = target_find_free_buffer();

        if(slot == K210_EXTERNAL_TARGET_BUFFER_NONE)
        {
            target_latch_overflow();
            s_external.target_rx_discard = 1U;
            return;
        }
        s_external.target_rx_slot = slot;
        s_external.target_rx_size = 0U;
        s_external.target_rx_active = 1U;
        memset(s_external.target_buffer[slot], 0,
               sizeof(s_external.target_buffer[slot]));
    }
    size = s_external.target_rx_size;

    if(size < K210_EXTERNAL_MAX_BYTES)
        s_external.target_buffer[s_external.target_rx_slot][size++] = byte;
    else
    {
        target_latch_overflow();
        s_external.target_rx_discard = 1U;
    }
    s_external.target_rx_size = size;
}

static uint8_t target_transmit(void)
{
    uint32_t index;
    uint8_t slot;

    if(!s_external.target_read_active)
    {
        s_external.target_active_slot = s_external.target_preload_active ?
            s_external.target_preload_slot :
            K210_EXTERNAL_TARGET_BUFFER_NONE;
        s_external.target_read_size = s_external.target_preload_active ?
            s_external.target_response_size[s_external.target_preload_slot] : 0U;
        s_external.target_read_index = s_external.target_preload_active ?
            s_external.target_preload_offset : 0U;
        s_external.target_resume_read =
            s_external.target_stream_response && s_external.target_preload_active;
        s_external.target_preload_active = 0U;
        s_external.target_read_active = 1U;
    }
    index = s_external.target_read_index++;
    slot = s_external.target_active_slot;
    if(slot != K210_EXTERNAL_TARGET_BUFFER_NONE &&
       index < s_external.target_read_size)
        return s_external.target_buffer[slot][index];
    return HK_EXTERNAL_LINK_TARGET_FILL_BYTE;
}

static void target_event(hal_external_i2c_event_t event)
{
    if(event == HAL_EXTERNAL_I2C_EVENT_START)
        return;
    if(event == HAL_EXTERNAL_I2C_EVENT_OVERFLOW)
    {
        target_latch_overflow();
        return;
    }
    if(s_external.target_read_active)
    {
        uint8_t active_slot = s_external.target_active_slot;

        if(!s_external.target_stream_response)
            (void)target_queue_event(
                HK_EXTERNAL_LINK_TARGET_EVENT_READ, 0U,
                s_external.target_read_index,
                K210_EXTERNAL_TARGET_BUFFER_NONE);
        if(s_external.target_resume_read &&
           s_external.target_read_index < s_external.target_read_size)
        {
            s_external.target_preload_slot = active_slot;
            s_external.target_preload_offset =
                (uint16_t)s_external.target_read_index;
            s_external.target_preload_active = 1U;
        }
        else if(active_slot != K210_EXTERNAL_TARGET_BUFFER_NONE)
            s_external.target_response_size[active_slot] = 0U;
        s_external.target_read_active = 0U;
        s_external.target_resume_read = 0U;
        s_external.target_read_index = 0U;
        s_external.target_read_size = 0U;
        s_external.target_active_slot = K210_EXTERNAL_TARGET_BUFFER_NONE;
    }
    else if(s_external.target_rx_active || s_external.target_rx_discard)
    {
        if(!s_external.target_rx_discard)
            (void)target_queue_event(
                HK_EXTERNAL_LINK_TARGET_EVENT_WRITE,
                s_external.target_rx_size, 0U,
                s_external.target_rx_slot);
        s_external.target_rx_active = 0U;
        s_external.target_rx_discard = 0U;
        s_external.target_rx_size = 0U;
        s_external.target_rx_slot = K210_EXTERNAL_TARGET_BUFFER_NONE;
    }
}

static const hal_external_i2c_callbacks_t s_target_callbacks = {
    .receive = target_receive,
    .transmit = target_transmit,
    .event = target_event,
};

static hk_result_t k210_external_configure_i2c_target(
    void *context, const hk_external_link_t *session,
    const hk_external_link_i2c_target_config_t *config)
{
    k210_external_state_t *state = (k210_external_state_t *)context;
    hk_result_t result = validate_state(state, session);

    if(result != HK_OK)
        return result;
    result = validate_mode_feature(state, HK_EXTERNAL_LINK_FEATURE_I2C_TARGET);
    if(result != HK_OK)
        return result;
    if(!config || config->address > UINT16_C(0x7f))
        return HK_ERR_INVALID_ARGUMENT;
    result = set_mode(state, HK_EXTERNAL_LINK_MODE_I2C_TARGET);
    if(result != HK_OK)
        return result;
    state->target_stream_response =
        (config->flags & HK_EXTERNAL_LINK_TARGET_STREAM_RESPONSE) != 0U;
    if(!hal_external_i2c_init((uint8_t)config->address, &s_target_callbacks))
    {
        state->mode = HK_EXTERNAL_LINK_MODE_UNCONFIGURED;
        return HK_ERR_IO;
    }
    return HK_OK;
}

static hk_result_t check_begin(
    k210_external_state_t *state, hk_deadline_t deadline,
    const hk_cancel_t *cancel, hk_external_link_op_t *operation)
{
    if(!operation)
        return HK_ERR_INVALID_ARGUMENT;
    *operation = HK_EXTERNAL_LINK_OP_NONE;
    if(state->operation.state == K210_EXTERNAL_OP_IN_FLIGHT ||
       (state->operation.state == K210_EXTERNAL_OP_TERMINAL &&
        !state->operation.terminal_observed))
        return HK_ERR_BUSY;
    if(state->next_operation_generation == UINT32_MAX)
        return HK_ERR_LIMIT;
    if(cancellation_requested(cancel))
        return HK_ERR_CANCELLED;
    if(deadline_expired(deadline))
        return HK_ERR_DEADLINE_EXCEEDED;
    return HK_OK;
}

static void start_operation(
    k210_external_state_t *state, uint32_t kind,
    const uint8_t *tx, uint32_t tx_size, uint8_t *rx, uint32_t rx_size,
    hk_deadline_t deadline, const hk_cancel_t *cancel,
    hk_external_link_op_t *operation)
{
    uint32_t generation = ++state->next_operation_generation;

    reset_operation(state);
    state->operation.state = K210_EXTERNAL_OP_IN_FLIGHT;
    state->operation.generation = generation;
    state->operation.kind = kind;
    state->operation.deadline = deadline;
    state->operation.tx = tx;
    state->operation.rx = rx;
    state->operation.tx_size = tx_size;
    state->operation.rx_size = rx_size;
    state->operation.terminal_result = HK_PENDING;
    if(cancel)
        state->operation.cancel = *cancel;
    operation->slot = K210_EXTERNAL_OPERATION_SLOT;
    operation->generation = generation;
}

static hk_result_t k210_external_uart_write_begin(
    void *context, const hk_external_link_t *session, const hk_buffer_view_t *tx,
    hk_deadline_t deadline, const hk_cancel_t *cancel,
    hk_external_link_op_t *operation)
{
    k210_external_state_t *state = (k210_external_state_t *)context;
    hk_result_t result = validate_state(state, session);

    if(result != HK_OK)
        return result;
    if(state->mode != HK_EXTERNAL_LINK_MODE_UART)
        return HK_ERR_INVALID_STATE;
    result = check_begin(state, deadline, cancel, operation);
    if(result != HK_OK)
        return result;
    start_operation(
        state, HK_EXTERNAL_LINK_OP_UART_WRITE,
        (const uint8_t *)tx->data, tx->size_bytes, NULL, 0U,
        deadline, cancel, operation);
    return HK_PENDING;
}

static hk_result_t k210_external_uart_read(
    void *context, const hk_external_link_t *session, hk_buffer_view_t *rx,
    uint32_t *received_bytes)
{
    k210_external_state_t *state = (k210_external_state_t *)context;
    uint32_t read;
    uint32_t write;
    uint32_t available;
    size_t capacity;
    hk_result_t result = validate_state(state, session);

    if(result != HK_OK)
        return result;
    if(state->mode != HK_EXTERNAL_LINK_MODE_UART)
        return HK_ERR_INVALID_STATE;
    *received_bytes = 0U;
    result = ensure_uart_started(state);
    if(result != HK_OK)
        return result;
    __sync_synchronize();
    if(!hal_external_uart_collect_rx() || state->uart_rx_dropped != 0U)
    {
        result = reset_uart(state, UINT64_MAX);
        if(result == HK_OK)
            result = ensure_uart_started(state);
        return result == HK_OK ? HK_ERR_OVERFLOW : result;
    }
    read = state->uart_rx_read;
    __sync_synchronize();
    write = state->uart_rx_write;
    available = write - read;
    capacity = rx->size_bytes;
    if(capacity > K210_EXTERNAL_POLL_BYTES)
        capacity = K210_EXTERNAL_POLL_BYTES;
    if(capacity > available)
        capacity = available;
    for(size_t index = 0U; index < capacity; ++index)
        ((uint8_t *)rx->data)[index] =
            state->target_buffer[0][
                (read + (uint32_t)index) &
                (K210_EXTERNAL_MAX_BYTES - 1U)];
    __sync_synchronize();
    state->uart_rx_read = read + (uint32_t)capacity;
    *received_bytes = (uint32_t)capacity;
    return HK_OK;
}

static hk_result_t k210_external_i2c_transfer_begin(
    void *context, const hk_external_link_t *session,
    const hk_external_link_i2c_transfer_t *transfer,
    hk_deadline_t deadline, const hk_cancel_t *cancel,
    hk_external_link_op_t *operation)
{
    k210_external_state_t *state = (k210_external_state_t *)context;
    hk_result_t result = validate_state(state, session);

    if(result != HK_OK)
        return result;
    if(state->mode != HK_EXTERNAL_LINK_MODE_I2C_CONTROLLER)
        return HK_ERR_INVALID_STATE;
    result = check_begin(state, deadline, cancel, operation);
    if(result != HK_OK)
        return result;
    start_operation(
        state, HK_EXTERNAL_LINK_OP_I2C_TRANSFER,
        (const uint8_t *)transfer->tx.data, transfer->tx.size_bytes,
        (uint8_t *)transfer->rx.data, transfer->rx.size_bytes,
        deadline, cancel, operation);
    state->operation.i2c_address = transfer->address;
    return HK_PENDING;
}

static uint8_t operation_valid(
    const k210_external_state_t *state,
    const hk_external_link_op_t *operation)
{
    return (uint8_t)(operation &&
                     operation->slot == K210_EXTERNAL_OPERATION_SLOT &&
                     operation->generation != 0U &&
                     operation->generation == state->operation.generation &&
                     state->operation.state != K210_EXTERNAL_OP_NONE);
}

static void fill_progress(
    const k210_external_operation_t *operation,
    hk_external_link_op_progress_t *progress)
{
    uint32_t flags = 0U;

    if(operation->rx_done != 0U)
        flags |= HK_EXTERNAL_LINK_PROGRESS_RX_PREFIX_READABLE;
    if(operation->kind == HK_EXTERNAL_LINK_OP_UART_WRITE &&
       operation->tx_done == operation->tx_size &&
       operation->state == K210_EXTERNAL_OP_IN_FLIGHT)
        flags |= HK_EXTERNAL_LINK_PROGRESS_UART_DRAINING;
    if(operation->state == K210_EXTERNAL_OP_TERMINAL)
        flags |= HK_EXTERNAL_LINK_PROGRESS_TERMINAL;
    *progress = (hk_external_link_op_progress_t){
        sizeof(hk_external_link_op_progress_t),
        HK_EXTERNAL_LINK_OP_PROGRESS_VERSION,
        operation->kind, operation->tx_done, operation->rx_done,
        flags, operation->terminal_result, 0U,
    };
}

static hk_result_t latch_terminal(
    k210_external_state_t *state, hk_result_t result)
{
    k210_external_operation_t *operation = &state->operation;

    if(operation->state == K210_EXTERNAL_OP_TERMINAL)
        return operation->terminal_result;
    if(operation->kind == HK_EXTERNAL_LINK_OP_I2C_TRANSFER)
    {
        state->stop_pending = !hal_external_i2c_stop(operation->deadline.at_us);
        if(state->stop_pending && result == HK_OK)
            result = HK_ERR_IO;
    }
    else if(result != HK_OK && state->uart_baud != 0U)
        (void)reset_uart(state, operation->deadline.at_us);
    operation->state = K210_EXTERNAL_OP_TERMINAL;
    operation->terminal_result = result;
    return result;
}

static void poll_i2c(k210_external_state_t *state)
{
    k210_external_operation_t *operation = &state->operation;
    uint32_t budget = K210_EXTERNAL_POLL_BYTES;

    if(!operation->controller_started)
    {
        if(!hal_external_i2c_controller_start(
            (uint8_t)operation->i2c_address, state->i2c_frequency_hz,
            operation->tx, operation->tx_size,
            operation->rx, operation->rx_size))
        {
            (void)latch_terminal(state, HK_ERR_IO);
            return;
        }
        operation->controller_started = 1U;
    }
    if(hal_external_i2c_controller_aborted())
    {
        (void)latch_terminal(state, HK_ERR_IO);
        return;
    }
    {
        uint32_t accepted = hal_external_i2c_controller_tx_accepted();
        uint32_t progress = accepted - operation->tx_done;

        if(progress > budget)
            progress = budget;
        operation->tx_done += progress;
        budget -= progress;
    }
    {
        uint32_t received = hal_external_i2c_controller_rx_received();
        uint32_t progress = received - operation->rx_done;

        if(progress > budget)
            progress = budget;
        operation->rx_done += progress;
        budget -= progress;
    }
    if(hal_external_i2c_controller_aborted())
    {
        (void)latch_terminal(state, HK_ERR_IO);
        return;
    }
    if(operation->tx_done == operation->tx_size &&
       operation->rx_done == operation->rx_size &&
       hal_external_i2c_controller_idle())
        (void)latch_terminal(state, HK_OK);
}

static hk_result_t k210_external_poll(
    void *context, const hk_external_link_t *session,
    const hk_external_link_op_t *operation_token,
    hk_external_link_op_progress_t *progress)
{
    k210_external_state_t *state = (k210_external_state_t *)context;
    k210_external_operation_t *operation;
    hk_result_t result = validate_owner(state, session);

    if(result != HK_OK)
        return result;
    if(!operation_valid(state, operation_token))
        return HK_ERR_STALE_HANDLE;
    operation = &state->operation;
    if(operation->state == K210_EXTERNAL_OP_TERMINAL)
    {
        fill_progress(operation, progress);
        operation->terminal_observed = 1U;
        return operation->terminal_result;
    }
    if(state->stop_pending)
        return HK_ERR_BUSY;
    if(cancellation_requested(&operation->cancel))
        result = latch_terminal(state, HK_ERR_CANCELLED);
    else if(deadline_expired(operation->deadline))
        result = latch_terminal(state, HK_ERR_DEADLINE_EXCEEDED);
    else if(operation->kind == HK_EXTERNAL_LINK_OP_UART_WRITE)
    {
        result = ensure_uart_started(state);
        if(result != HK_OK)
        {
            (void)latch_terminal(state, result);
            fill_progress(operation, progress);
            operation->terminal_observed = 1U;
            return result;
        }
        uint32_t remaining = operation->tx_size - operation->tx_done;

        if(remaining > K210_EXTERNAL_POLL_BYTES)
            remaining = K210_EXTERNAL_POLL_BYTES;
        operation->tx_done += (uint32_t)hal_external_uart_send_ready(
            operation->tx + operation->tx_done, remaining);
        if(operation->tx_done == operation->tx_size &&
           hal_external_uart_tx_idle())
            result = latch_terminal(state, HK_OK);
        else
            result = HK_PENDING;
    }
    else
    {
        poll_i2c(state);
        result = operation->state == K210_EXTERNAL_OP_TERMINAL ?
            operation->terminal_result : HK_PENDING;
    }
    if(operation->state == K210_EXTERNAL_OP_IN_FLIGHT &&
       operation->deadline.at_us == 0U)
        result = latch_terminal(state, HK_ERR_DEADLINE_EXCEEDED);
    fill_progress(operation, progress);
    if(operation->state == K210_EXTERNAL_OP_TERMINAL)
        operation->terminal_observed = 1U;
    return result;
}

static hk_result_t k210_external_cancel(
    void *context, const hk_external_link_t *session,
    const hk_external_link_op_t *operation_token,
    hk_external_link_op_progress_t *progress)
{
    k210_external_state_t *state = (k210_external_state_t *)context;
    hk_result_t result = validate_owner(state, session);

    if(result != HK_OK)
        return result;
    if(!operation_valid(state, operation_token))
        return HK_ERR_STALE_HANDLE;
    if(state->stop_pending && state->operation.state == K210_EXTERNAL_OP_IN_FLIGHT)
        return HK_ERR_BUSY;
    if(state->operation.state == K210_EXTERNAL_OP_IN_FLIGHT)
        result = latch_terminal(state, HK_ERR_CANCELLED);
    else
        result = state->operation.terminal_result;
    fill_progress(&state->operation, progress);
    state->operation.terminal_observed = 1U;
    return result;
}

static hk_result_t k210_external_target_poll(
    void *context, const hk_external_link_t *session, hk_buffer_view_t *rx,
    hk_external_link_target_event_t *event)
{
    k210_external_state_t *state = (k210_external_state_t *)context;
    uint32_t irq_state;
    uint32_t type;
    uint32_t received;
    uint8_t index;
    uint8_t buffer_slot;
    hk_result_t result = validate_state(state, session);

    if(result != HK_OK)
        return result;
    if(state->mode != HK_EXTERNAL_LINK_MODE_I2C_TARGET)
        return HK_ERR_INVALID_STATE;
    *event = (hk_external_link_target_event_t){
        sizeof(hk_external_link_target_event_t),
        HK_EXTERNAL_LINK_TARGET_EVENT_VERSION,
        HK_EXTERNAL_LINK_TARGET_EVENT_NONE, 0U, 0U, 0U,
    };
    irq_state = hal_external_i2c_target_lock();
    if(state->target_event_overflow)
    {
        target_discard_events(state);
        state->target_event_overflow = 0U;
        hal_external_i2c_target_unlock(irq_state);
        return HK_ERR_OVERFLOW;
    }
    if(state->target_event_count == 0U)
    {
        hal_external_i2c_target_unlock(irq_state);
        return HK_PENDING;
    }
    index = state->target_event_head;
    type = state->target_event_type[index];
    received = state->target_event_received_bytes[index];
    buffer_slot = state->target_event_buffer_slot[index];
    if(type == HK_EXTERNAL_LINK_TARGET_EVENT_WRITE &&
       rx->size_bytes < received)
    {
        hal_external_i2c_target_unlock(irq_state);
        return HK_ERR_LIMIT;
    }
    if(type == HK_EXTERNAL_LINK_TARGET_EVENT_WRITE && received != 0U)
        memcpy(rx->data, state->target_buffer[buffer_slot], received);
    event->type = type;
    event->received_bytes = received;
    event->requested_bytes = state->target_event_requested_bytes[index];
    state->target_event_type[index] = HK_EXTERNAL_LINK_TARGET_EVENT_NONE;
    state->target_event_received_bytes[index] = 0U;
    state->target_event_requested_bytes[index] = 0U;
    state->target_event_buffer_slot[index] = K210_EXTERNAL_TARGET_BUFFER_NONE;
    state->target_event_head = (uint8_t)((index + 1U) & 1U);
    state->target_event_count--;
    if(type == HK_EXTERNAL_LINK_TARGET_EVENT_WRITE)
        memset(state->target_buffer[buffer_slot], 0,
               sizeof(state->target_buffer[buffer_slot]));
    hal_external_i2c_target_unlock(irq_state);
    return HK_OK;
}

static hk_result_t k210_external_target_preload(
    void *context, const hk_external_link_t *session, const hk_buffer_view_t *tx)
{
    k210_external_state_t *state = (k210_external_state_t *)context;
    uint8_t slot;
    uint32_t irq_state;
    hk_result_t result = validate_state(state, session);

    if(result != HK_OK)
        return result;
    if(state->mode != HK_EXTERNAL_LINK_MODE_I2C_TARGET)
        return HK_ERR_INVALID_STATE;
    irq_state = hal_external_i2c_target_lock();
    if(tx->size_bytes == 0U)
    {
        if(state->target_preload_active)
        {
            slot = state->target_preload_slot;
            state->target_response_size[slot] = 0U;
            memset(state->target_buffer[slot], 0,
                   sizeof(state->target_buffer[slot]));
        }
        state->target_preload_active = 0U;
        state->target_resume_read = 0U;
        hal_external_i2c_target_unlock(irq_state);
        return HK_OK;
    }
    if(state->target_preload_active)
        slot = state->target_preload_slot;
    else
        slot = target_find_free_buffer();
    if(slot == K210_EXTERNAL_TARGET_BUFFER_NONE)
    {
        target_latch_overflow();
        target_discard_events(state);
        slot = target_find_free_buffer();
        if(slot == K210_EXTERNAL_TARGET_BUFFER_NONE)
        {
            hal_external_i2c_target_unlock(irq_state);
            return HK_ERR_BUSY;
        }
    }
    memset(state->target_buffer[slot], 0,
           sizeof(state->target_buffer[slot]));
    if(tx->size_bytes != 0U)
        memcpy(state->target_buffer[slot], tx->data, tx->size_bytes);
    state->target_response_size[slot] = (uint16_t)tx->size_bytes;
    state->target_preload_slot = slot;
    state->target_preload_offset = 0U;
    state->target_resume_read = 0U;
    __sync_synchronize();
    state->target_preload_active = (uint8_t)(tx->size_bytes != 0U);
    hal_external_i2c_target_unlock(irq_state);
    return HK_OK;
}

static void k210_external_retire(void *context, const hk_external_link_t *session)
{
    k210_external_state_t *state = context;
    if(state->session != session) return;
    (void)stop_mode(state, 0U);
    reset_operation(state);
    state->session = NULL;
    state->mode_features = 0U;
    state->active = 0U;
}

const hk_external_link_service_t hk_external_link_binding = {
    .state = &s_claim,
    .retire = k210_external_retire,
    .context = &s_external,
    .open = k210_external_open,
    .close = k210_external_close,
    .get_info = k210_external_info,
    .get_mode = k210_external_mode,
    .configure_uart = k210_external_configure_uart,
    .configure_i2c_controller = k210_external_configure_i2c_controller,
    .configure_i2c_target = k210_external_configure_i2c_target,
    .uart_write_begin = k210_external_uart_write_begin,
    .uart_read = k210_external_uart_read,
    .i2c_transfer_begin = k210_external_i2c_transfer_begin,
    .i2c_probe = k210_external_i2c_probe,
    .poll = k210_external_poll,
    .cancel = k210_external_cancel,
    .target_poll = k210_external_target_poll,
    .target_preload = k210_external_target_preload,
};
