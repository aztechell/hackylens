/* Observe the physical channel around the production DMA stop routine. */
#include <stdio.h>

static struct
{
    unsigned count;
    hk_deadline_t deadline;
    uint64_t before_us;
    uint64_t after_us;
    hk_result_t result;
    uint8_t idle_after;
} q03_audio_dma;

uint8_t q03_audio_dma_active(void)
{
    return !dmac_is_idle(AUDIO_DMA);
}

static hk_result_t audio_stop_dma(hk_deadline_t deadline)
{
    const uint8_t active = q03_audio_dma_active();
    const uint64_t before = hal_time_us();
    const hk_result_t result = q03_original_audio_stop_dma(deadline);
    if(active)
    {
        q03_audio_dma.count++;
        q03_audio_dma.deadline = deadline;
        q03_audio_dma.before_us = before;
        q03_audio_dma.after_us = hal_time_us();
        q03_audio_dma.result = result;
        q03_audio_dma.idle_after = dmac_is_idle(AUDIO_DMA);
    }
    return result;
}

void q03_audio_dma_observe(void)
{
    printf("Q03AUDIODMA %u %llu %llu %llu %d %u\r\n", q03_audio_dma.count,
           (unsigned long long)q03_audio_dma.deadline.at_us,
           (unsigned long long)q03_audio_dma.before_us, (unsigned long long)q03_audio_dma.after_us,
           (int)q03_audio_dma.result, (unsigned)q03_audio_dma.idle_after);
}
