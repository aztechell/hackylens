#include <assert.h>
#include <stddef.h>
#include <string.h>
#include <hackylens/capability/time.h>

#define RECORDER_OWNER 2U
#define CODEC_ADDRESS 0x10U
#define AUDIO_DMA 3U
#define AUDIO_I2S 0U
#define AUDIO_IRQ 30U
#define AUDIO_IDLE 0U

typedef struct hk_app_context hk_app_context_t;
typedef union
{
    uint64_t data;
    struct { unsigned ch4_abort : 1, ch4_abort_we : 1; } dmac_chen;
} dmac_chen_u_t;

static struct
{
    uint8_t state, speaker_enabled, codec_ready;
    void *pcm;
} s_audio;
static struct { uint8_t active, irq_registered; } s_stream;
static struct
{
    uint64_t chen;
    struct { uint64_t intsignal_en; } channel[4];
} dma_registers, *dmac = &dma_registers;
static struct i2s_registers { uint32_t cer, ier; } audio_registers, *i2s[] = {&audio_registers};
static uint64_t now, dma_done_at, expected_deadline;
static unsigned frozen, read_count, player_closes, recording_closes, codec_writes;
static unsigned disable_calls, irq_steps, playback;

static uint64_t hal_time_us(void)
{
    ++read_count;
    return frozen ? now : now++;
}

static uint8_t dmac_is_idle(unsigned channel)
{
    assert(channel == AUDIO_DMA);
    return now >= dma_done_at;
}

static void dmac_channel_disable(unsigned channel)
{
    assert(channel == AUDIO_DMA && dma_registers.chen == 3U);
    ++disable_calls;
}

static void plic_irq_disable(unsigned irq) { assert(irq == AUDIO_IRQ); ++irq_steps; }
static void plic_irq_unregister(unsigned irq) { assert(irq == AUDIO_IRQ); ++irq_steps; }
static uint8_t speaker_disable(void) { assert(0); return 0U; }

static hk_result_t hal_onboard_i2c_write_until(uint8_t address, uint8_t reg, uint8_t value,
                                              hk_deadline_t deadline)
{
    assert(address == CODEC_ADDRESS && value == 0x20U);
    assert(deadline.at_us == expected_deadline);
    assert(reg == (codec_writes == 0U ? 0x36U : 0x1eU));
    ++codec_writes;
    return now < deadline.at_us ? HK_OK : HK_ERR_DEADLINE_EXCEEDED;
}

static hk_result_t validate_recorder(const hk_app_context_t *ctx) { (void)ctx; return HK_OK; }
static hk_result_t hk_app_context_time(const hk_app_context_t *ctx, const hk_time_t **time)
{
    (void)ctx;
    *time = NULL;
    return HK_OK;
}
hk_result_t hk_time_now_us(const hk_time_t *time, uint64_t *value)
{
    (void)time;
    *value = now;
    return HK_OK;
}

hk_result_t hal_audio_cancel_until(hk_deadline_t deadline);
static hk_result_t audio_player_close_until(unsigned owner, hk_deadline_t deadline)
{
    assert(owner == RECORDER_OWNER && deadline.at_us == expected_deadline);
    ++player_closes;
    return playback ? hal_audio_cancel_until(deadline) : HK_OK;
}

static hk_result_t audio_recording_discard_until(hk_deadline_t deadline)
{
    assert(deadline.at_us == expected_deadline);
    ++recording_closes;
    return playback ? HK_OK : hal_audio_cancel_until(deadline);
}

#include "recorder_retirement_under_test.h"

static void check_stop(uint64_t deadline, uint64_t ready_at, unsigned freeze, unsigned play,
                       hk_result_t expected)
{
    expected_deadline = deadline;
    now = 100000U;
    dma_done_at = ready_at;
    frozen = freeze;
    playback = play;
    read_count = player_closes = recording_closes = codec_writes = disable_calls = irq_steps = 0U;
    s_stream.active = s_stream.irq_registered = 1U;
    s_audio.state = s_audio.codec_ready = 1U;
    s_audio.speaker_enabled = play;
    s_audio.pcm = &s_audio;
    audio_registers = (struct i2s_registers){1U, 1U};
    memset(&dma_registers, 0, sizeof(dma_registers));
    dma_registers.channel[AUDIO_DMA].intsignal_en = 1U;

    assert(hk_recorder_retire(NULL, (hk_deadline_t){deadline}) == expected);
    assert(player_closes == 1U && recording_closes == 1U && irq_steps == 2U);
    assert(!s_audio.state && !s_audio.pcm && !s_stream.active && !s_stream.irq_registered);
    assert(audio_registers.cer == (now < dma_done_at));
    assert(audio_registers.ier == (now < dma_done_at));
    assert(!dma_registers.channel[AUDIO_DMA].intsignal_en);
    assert(codec_writes == (play ? 2U : 0U));
    assert(disable_calls == (ready_at > 100000U));
    if(!frozen)
        assert(read_count <= AUDIO_DMA_STOP_US + 1U);
    if(frozen)
        assert(now == 100000U && read_count <= AUDIO_DMA_STOP_POLL_LIMIT + 1U);
}

int main(void)
{
    check_stop(100050U, 100000U, 0U, 0U, HK_OK);
    check_stop(100050U, 100025U, 0U, 1U, HK_OK);
    check_stop(100050U, 101000U, 0U, 1U, HK_ERR_DEADLINE_EXCEEDED);
    check_stop(99999U, 100850U, 0U, 0U, HK_ERR_DEADLINE_EXCEEDED);
    check_stop(99999U, UINT64_MAX, 0U, 0U, HK_ERR_DEADLINE_EXCEEDED);
    check_stop(200000U, UINT64_MAX, 0U, 0U, HK_ERR_IO);
    check_stop(200000U, UINT64_MAX, 1U, 1U, HK_ERR_IO);
    return 0;
}
