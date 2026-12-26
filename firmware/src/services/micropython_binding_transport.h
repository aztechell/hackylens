#ifndef MICROPYTHON_BINDING_TRANSPORT_H
#define MICROPYTHON_BINDING_TRANSPORT_H

#include <stdint.h>

#include "../adapters/micropython/micropython_capability_bridge.h"

#if defined(MICROPYTHON_BINDING_TESTING)
#include "micropython_binding_test_platform.h"
#else
#include "hk_config.h"
#endif

#if HK_ENABLE_AUDIO_FEATURE
#include "audio_service.h"
#define MICROPYTHON_BINDING_MAILBOX_BYTES HK_AUDIO_PCM_MAX_BYTES
#else
#define MICROPYTHON_BINDING_MAILBOX_BYTES MICROPYTHON_BINDING_RECTS_BYTES
#endif

typedef struct __attribute__((aligned(64)))
{
    volatile uint32_t run_active;
    volatile uint32_t run_id;
    volatile uint32_t request_ticket;
    volatile uint32_t accepted_ticket;
    volatile uint32_t cancel_ticket;
    volatile uint32_t cancel_ack_ticket;
    volatile uint32_t complete_ticket;
    volatile uint32_t operation;
    volatile uint32_t arguments[6];
    volatile uint32_t input_length;
    volatile uint32_t output_length;
    volatile uint32_t result;
    /* Publish the absolute operation deadline before the request ticket. */
    volatile uint64_t deadline_us;
    volatile uint8_t data[MICROPYTHON_BINDING_MAILBOX_BYTES];
} micropython_binding_control_t;

micropython_binding_control_t *micropython_binding_transport_control(void);
void micropython_binding_transport_fence(void);

#endif
