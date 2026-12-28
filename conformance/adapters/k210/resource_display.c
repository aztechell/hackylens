/* Test the K210 adapter against the same host transport used by PN-03. */
#define main display_contract_main
#include "k210_display_harness.c"
#undef main

unsigned g_test_lock_depth, g_test_lock_calls, g_test_unlock_calls, g_test_lock_violations;
uint8_t hal_time_wait_us(uint64_t duration_us)
{
    s_now_us += duration_us;
    return 1U;
}

int main(void)
{
    fixture_reset();
    hk_display_t base={0};
    hk_display_info_t info={0};
    int opened=hk_display_open(hk_display_service(),HK_DISPLAY_PLANE_BASE,&base);
    int query=hk_display_get_info(&base,&info);
    printf("DISPLAY %d %d %u %u %u %u %u %u %u\n",opened,query,info.width,info.height,
           (unsigned)info.maximum_commands,(unsigned)info.maximum_text_bytes,
           (unsigned)info.maximum_dirty_rects,(unsigned)info.maximum_borrowed_views,info.transfer_slice_bytes);
    for(unsigned cycle=0;cycle<2U;++cycle)
    {
        hk_display_surface_t full={0},extra={0};
        int acquire=hk_display_surface_acquire(&base,&full);
        if(!full.pixels.data) return 2;
        uint8_t *data=full.pixels.data;
        data[0]=(uint8_t)(0x71U+cycle);
        int rival=hk_display_surface_acquire(&base,&extra);
        printf("VIEW %u %d %u %u %d %u %u\n",cycle,acquire,full.width,full.height,rival,
               extra.pixels.data!=NULL,(unsigned)data[0]);
        for(unsigned i=0;i<9;++i)
        {
            hk_display_rect_t dot={(int32_t)(4U*i),0,1U,1U};
            int mark=hk_display_mark_dirty(&base,&dot);
            printf("DIRTY %u %u %d %u\n",cycle,i,mark,(unsigned)data[0]);
        }
        int abort=hk_display_abort(&base);
        printf("ABORT %d %u %u %u\n",abort,s_begin_calls,s_write_calls,s_end_calls);
    }
    printf("CLOSE %d\n",hk_display_close(&base,HK_DEADLINE_IMMEDIATE));
    return 0;
}
