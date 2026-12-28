/* Timer callback stimuli in the Buttons application, using its normal SDK context. */
#include "board_config.h"
#include <hackylens/capability/lights.h>
#if HK_BOARD_AUDIO_ES8374
#include <hackylens/app/audio.h>
#include "../../services/micropython_runtime.h"
extern unsigned q10_audio_owner(void);
extern unsigned q10_audio_active(void);
static const uint8_t q10_silence[16000];
#endif

static unsigned q10_mode, q10_phase;
static int q10_begin, q10_finish;
extern unsigned q10_light_writes(void);

void q10_native_arm(unsigned mode)
{
    q10_mode = mode;
    q10_phase = 0;
    q10_begin = q10_finish = -99;
}

void q10_native_report(void)
{
    printf("Q10NATIVE %u %u %d %d\r\n", q10_mode, q10_phase, q10_begin, q10_finish);
}

static hk_result_t q10_tick(const hk_app_context_t *ctx)
{
    if(q10_mode == 4U && !q10_phase)
    {
        hk_lights_t *joint = NULL;
        const unsigned before = q10_light_writes();
        q10_begin = hk_app_context_lights(ctx, HK_LIGHTS_CHANNEL_ILLUMINATION | HK_LIGHTS_CHANNEL_RGB, &joint);
        q10_finish = (int)(q10_light_writes() - before);
        q10_phase = joint ? 3U : 2U;
    }
    if(q10_mode == 1U && !q10_phase)
    {
        hk_lights_t *channel = NULL;
        q10_begin = hk_app_context_lights(ctx, HK_LIGHTS_CHANNEL_ILLUMINATION, &channel);
        if(q10_begin == HK_OK)
            q10_finish = hk_lights_set_level(channel, HK_LIGHTS_CHANNEL_ILLUMINATION, 370U,
                                              HK_DEADLINE_IMMEDIATE, NULL);
        q10_phase = 2U;
    }
#if HK_BOARD_AUDIO_ES8374
    if(q10_mode == 2U && !q10_phase)
    {
        micropython_runtime_status_t status;
        micropython_runtime_get_status(&status);
        if(status.state != MICROPYTHON_RUNTIME_RUNNING)
            return HK_OK;
        q10_begin = hk_app_audio_play_begin(ctx, q10_silence, sizeof(q10_silence));
        q10_phase = 1U;
    }
    if(q10_mode == 2U && q10_phase == 1U)
    {
        q10_finish = hk_app_audio_poll(ctx);
        if(q10_finish != HK_PENDING)
        {
            q10_phase = 2U;
            return hk_app_context_request_close(ctx);
        }
    }
    if(q10_mode == 3U && !q10_phase && q10_audio_owner() && q10_audio_active())
    {
        q10_begin = hk_app_audio_play_begin(ctx, q10_silence, 128U);
        q10_finish = hk_app_audio_cancel(ctx);
        q10_phase = 2U;
        return hk_app_context_request_close(ctx);
    }
#endif
    return HK_OK;
}
