/* Keep the real worker alive between terminal publication and return. */
#include <stdio.h>
static uint32_t q13_words[16] __attribute__((aligned(64)));
static volatile uint32_t *q13_gate(void)
{
    return hk_shared_buffer_uncached(q13_words);
}
void q13_hold(unsigned value)
{
    q13_gate()[0] = value;
    __sync_synchronize();
}
static void q13_wait_for_release(void)
{
    volatile uint32_t *gate = q13_gate();
    if(!gate[0])
        return;
    uint64_t start = hal_time_us();
    gate[1] = 1U;
    __sync_synchronize();
    while(gate[0] && hal_time_us()-start < 5000000ULL)
        ;
    if(gate[0])
        gate[2] = 1U;
    gate[1] = 0U;
    __sync_synchronize();
}
void q13_vm_report(void)
{
    volatile uint32_t *gate = q13_gate();
    printf("Q13 V %u %u %u %u %u\r\n", g_ticket, (unsigned)g_cleanup_pending, gate[0], gate[1], gate[2]);
}
