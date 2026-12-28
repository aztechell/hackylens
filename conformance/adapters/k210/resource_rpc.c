/* Instrument the existing RPC producer. Hold off dispatch until the producer
 * cancels, so no PCM or drawing reaches a device in this part of the test. */
#include "../../services/hmpy_codec.h"
#include "../../core/shared_buffer.h"
#include <stdio.h>
typedef struct
{
    unsigned armed, invalid, ticket_before, bytes, ticket, crc0, rival, crc1, ticket_after;
    unsigned result, accepted, ack, complete, stack, heap, run;
} q9_rpc_t;
static q9_rpc_t q9_storage __attribute__((aligned(64)));
static volatile q9_rpc_t *q9_rpc(void)
{
    return hk_shared_buffer_uncached(&q9_storage);
}

void q9_worker_begin(unsigned run, unsigned stack, unsigned heap)
{
    *q9_rpc() = (q9_rpc_t){.run=run,.stack=stack,.heap=heap};
    micropython_binding_transport_fence();
}

void q9_worker_fill(void)
{
    static uint8_t input[MICROPYTHON_BINDING_MAILBOX_BYTES+1U];
    volatile q9_rpc_t *p = q9_rpc();
    const micropython_binding_control_t *c = micropython_binding_transport_control();
#if HK_ENABLE_AUDIO_FEATURE
    const micropython_binding_op_t op = MICROPYTHON_BINDING_OP_AUDIO_PLAY;
#else
    const micropython_binding_op_t op = MICROPYTHON_BINDING_OP_DISPLAY_RECTS;
#endif
    for(unsigned i=0; i<sizeof(input); ++i) input[i] = (uint8_t)(11U+i*31U);
    size_t output = 0;
    p->armed = 1U;
    micropython_binding_transport_fence();
    p->invalid = micropython_binding_call(op, NULL, input, sizeof(input), NULL, 0U, &output);
    p->ticket_before = c->request_ticket;
    p->result = micropython_binding_call(op, NULL, input, sizeof(input)-1U, NULL, 0U, &output);
    p->accepted = c->accepted_ticket;
    p->ack = c->cancel_ack_ticket;
    p->complete = c->complete_ticket;
    p->armed = 0U;
    micropython_binding_transport_fence();
}

static void q9_compete(micropython_binding_control_t *c, uint32_t ticket)
{
    volatile q9_rpc_t *p = q9_rpc();
    size_t out = 0;
    if(!p->armed) return;
    p->bytes = c->input_length;
    p->ticket = ticket;
    if(p->bytes <= sizeof(c->data))
        p->crc0 = hmpy_crc32((const uint8_t *)c->data, p->bytes);
    p->rival = micropython_binding_call(MICROPYTHON_BINDING_OP_BUTTONS, NULL, NULL, 0U, NULL, 0U, &out);
    p->ticket_after = c->request_ticket;
    if(p->bytes <= sizeof(c->data))
        p->crc1 = hmpy_crc32((const uint8_t *)c->data, p->bytes);
    binding_cancel_and_wait(c, ticket);
}

void q9_rpc_print(void)
{
    const volatile q9_rpc_t *p = q9_rpc();
    const micropython_binding_control_t *c = micropython_binding_transport_control();
    printf("Q9 RPC %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u\r\n",
           p->run,p->stack,p->heap,p->armed,p->invalid,p->ticket_before,p->bytes,p->ticket,p->crc0,
           p->rival,p->crc1,p->ticket_after,p->result,p->accepted,p->ack,p->complete,
           c->request_ticket,c->complete_ticket,(unsigned)g_display_owned,c->run_active,(unsigned)sizeof(c->data));
}
