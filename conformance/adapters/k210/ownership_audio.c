/* Inserted after the original Cube Audio service. All grants and refusals
 * come from the production service. The probe never changes its owner. */
#include <stdio.h>
extern unsigned q10_audio_active(void);
extern uint32_t q10_dma_signature(void);
extern unsigned q10_audio_changes;

unsigned q10_audio_owner(void)
{
    return (unsigned)s_owner;
}

static struct {
    unsigned count, held, contender, returned, live_before, live_after;
    int result, poll, cancel, files;
    uint32_t first, last;
    unsigned writes;
} q10_audio;

hk_result_t audio_service_begin(hk_audio_owner_t owner, hk_audio_direction_t direction,
                                volatile uint8_t *pcm, size_t size)
{
    if(!s_owner || s_owner == owner)
        return q10_original_begin(owner, direction, pcm, size);
    ++q10_audio.count;
    q10_audio.held = s_owner;
    q10_audio.contender = owner;
    q10_audio.live_before = q10_audio_active();
    q10_audio.first = q10_dma_signature();
    const unsigned changes = q10_audio_changes;
    hk_result_t result = q10_original_begin(owner, direction, pcm, size);
    q10_audio.result = result;
    q10_audio.poll = audio_service_poll(owner);
    q10_audio.cancel = audio_service_cancel(owner);
    q10_audio.files = audio_stream_begin(HK_AUDIO_OWNER_FILES, HK_AUDIO_PLAY);
    q10_audio.returned = s_owner;
    q10_audio.last = q10_dma_signature();
    q10_audio.live_after = q10_audio_active();
    q10_audio.writes = q10_audio_changes - changes;
    return result;
}

void q10_audio_report(void)
{
    printf("Q10AUDIO %u %u %u %u %u %u %d %d %d %d %u %u %u %u %u\r\n",
           q10_audio.count, q10_audio.held, q10_audio.contender, q10_audio.returned,
           q10_audio.live_before, q10_audio.live_after, q10_audio.result, q10_audio.poll,
           q10_audio.cancel, q10_audio.files, q10_audio.first, q10_audio.last, q10_audio.writes,
           (unsigned)s_owner, q10_audio_active());
}
