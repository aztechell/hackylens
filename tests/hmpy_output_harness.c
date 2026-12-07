#include <assert.h>
#include <stdint.h>
#include <string.h>

#include "debug_console_service.h"
#include "hmpy_codec.h"
#include "micropython_runtime.h"

static struct { uint32_t output_cursor, diagnostic_cursor; } g_session;
static uint8_t g_payload[HMPY_MAX_PAYLOAD_SIZE];
static const uint8_t retained[] = {0xa5U, 0U, 0xbbU};
static uint32_t loss;
static unsigned notifications;
static unsigned frames;
static uint8_t stream;

void micropython_runtime_get_status(micropython_runtime_status_t *status)
{
    *status = (micropython_runtime_status_t){.run_id = 42U};
}

static size_t read_since(uint32_t *cursor, void *output, size_t capacity, uint32_t *lost)
{
    assert(capacity >= sizeof(retained));
    memcpy(output, retained, sizeof(retained));
    *lost = loss;
    *cursor += loss + sizeof(retained);
    return sizeof(retained);
}

size_t micropython_runtime_read_output_since(uint32_t *cursor, char *output, size_t capacity, uint32_t *lost)
{
    return read_since(cursor, output, capacity, lost);
}

size_t debug_console_read_diagnostics_since(uint32_t *cursor, uint8_t *output, size_t capacity, uint32_t *lost)
{
    return read_since(cursor, output, capacity, lost);
}

static uint8_t hmpy_send(uint8_t type, uint16_t flags, uint32_t request_id, const uint8_t *payload, uint32_t length)
{
    assert(flags == 0U && request_id == 0U);
    if(type == HMPY_MSG_DROPPED)
    {
        assert(length == 9U && payload[0] == stream && payload[1] == 42U);
        assert(payload[5] == (uint8_t)loss && payload[6] == (uint8_t)(loss >> 8));
        assert(!frames && ++notifications == 1U);
    }
    else
    {
        assert(type == (stream == 1U ? HMPY_MSG_STDOUT : HMPY_MSG_STDERR));
        assert(length == 8U + sizeof(retained) && payload[0] == 42U);
        assert(payload[4] == (uint8_t)loss && payload[5] == (uint8_t)(loss >> 8));
        assert(memcmp(payload + 8U, retained, sizeof(retained)) == 0);
        assert(notifications == (loss != 0U) && ++frames == 1U);
    }
    return 1U;
}

#include "hmpy_output_under_test.h"

int main(void)
{
    for(unsigned trial = 0; trial < 2U; ++trial)
    {
        loss = trial ? 4109U : 0U;
        for(stream = 1U; stream <= 2U; ++stream)
        {
            g_session.output_cursor = 0U;
            g_session.diagnostic_cursor = 0U;
            frames = notifications = 0U;
            if(stream == 1U)
                hmpy_pump_runtime_output();
            else
                hmpy_pump_diagnostics();
            assert(frames == 1U);
        }
    }
    return 0;
}
