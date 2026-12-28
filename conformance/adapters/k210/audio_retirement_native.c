/* Cause a normal native app close with one active playback buffer. */
#include <hackylens/app/audio.h>

extern uint8_t q03_audio_dma_active(void);

static uint8_t q03_audio_phase;
static hk_deadline_t q03_audio_app_deadline;
static const uint8_t q03_audio_pcm[16000];

void q03_audio_arm(void)
{
    q03_audio_phase = 1U;
    q03_audio_app_deadline.at_us = 0U;
}

void q03_audio_native_observe(void)
{
    printf("Q03AUDIONATIVE %u %llu\r\n", (unsigned)q03_audio_phase,
           (unsigned long long)q03_audio_app_deadline.at_us);
}

static hk_result_t q03_audio_event(const hk_app_context_t *ctx)
{
    if(q03_audio_phase == 1U)
    {
        const hk_result_t result = hk_app_audio_play_begin(ctx, q03_audio_pcm, sizeof(q03_audio_pcm));
        if(result != HK_PENDING)
            return result;
        q03_audio_phase = 2U;
    }
    if(q03_audio_phase == 2U)
    {
        const hk_result_t result = hk_app_audio_poll(ctx);
        if(result != HK_PENDING)
            return result;
        if(q03_audio_dma_active())
        {
            q03_audio_phase = 3U;
            return hk_app_context_request_close(ctx);
        }
    }
    return HK_OK;
}
