/* Use only the pool's allocation API. No sensor, DMA, codecs or models run. */
#include "../services/frame_pool.h"
#include "../services/frame_workspace.h"
#include "../services/media_workspace.h"
#include "../services/hmpy_codec.h"
#include "../config/camera_config.h"
#include <stdio.h>

#define Q9_FRAME_BYTES (CAMERA_MAX_FRAME_PIXELS * 2U)
static frame_workspace_borrow_t q9_borrow, q9_old;
static media_workspace_t *q9_image;
static ai_model_workspace_t q9_model;
static uint8_t *q9_slots[2];
static unsigned q9_layout, q9_capacity;
static int q9_owner, q9_other;

static unsigned q9_crc(const void *ptr, unsigned n)
{
    return ptr ? hmpy_crc32((const uint8_t *)ptr,n) : 0U;
}

static void q9_contents(void)
{
    printf("Q9 CRC %u %u %u %u %u %u\r\n", q9_layout,
           q9_crc(q9_borrow.data,q9_borrow.size),q9_crc(q9_image,sizeof(media_workspace_t)),
           q9_crc(q9_slots[0],q9_capacity),q9_crc(q9_slots[1],q9_capacity),
           q9_crc(q9_model.data,q9_model.bytes));
}

static void q9_scratch(void)
{
    if(q9_layout || frame_pool_camera_frame_bytes()) return;
    q9_layout = 1U;
    frame_workspace_borrow_t spare = FRAME_WORKSPACE_BORROW_NONE;
    unsigned over = frame_workspace_borrow(Q9_FRAME_BYTES+1U,&spare);
    unsigned ok = frame_workspace_borrow(Q9_FRAME_BYTES,&q9_borrow);
    if(!ok || !q9_borrow.data || q9_borrow.size != Q9_FRAME_BYTES) return;
    memset(q9_borrow.data,0x51,q9_borrow.size);
    unsigned stale = frame_workspace_release(&q9_old);
    q9_old = q9_borrow;
    unsigned second = frame_workspace_borrow(1U,&spare);
    unsigned camera = frame_pool_camera_reserve(2U);
    ai_model_workspace_t blocked = media_model_workspace_claim(&q9_other);
    q9_image = media_workspace_claim(&q9_owner);
    if(!q9_image) return;
    memset(q9_image,0x62,sizeof(*q9_image));
    media_workspace_release(&q9_other);
    unsigned again = media_workspace_claim(&q9_other)!=NULL;
    printf("Q9 SCR %u %u %u %u %u %u %u %u %u %u %u %u\r\n",over,ok,q9_borrow.size,
           q9_borrow.generation,(unsigned)((uintptr_t)q9_borrow.data % FRAME_POOL_ALIGNMENT),
           stale,second,camera,blocked.bytes,(unsigned)sizeof(*q9_image),
           (unsigned)((uintptr_t)q9_image-(uintptr_t)q9_borrow.data),again);
    q9_contents();
}

static void q9_capture(unsigned small)
{
    if(q9_layout || frame_pool_camera_frame_bytes()) return;
    q9_layout = small ? 2U : 3U;
    q9_capacity = small ? MEDIA_MODEL_CAMERA_BYTES / 2U : Q9_FRAME_BYTES;
    unsigned over = frame_pool_camera_reserve(Q9_FRAME_BYTES+1U);
    if(small)
        q9_model = media_model_workspace_claim(&q9_owner);
    unsigned overlap = small ? frame_pool_camera_reserve(q9_capacity+1U) : 0U;
    unsigned success = frame_pool_camera_reserve(q9_capacity);
    if(!success) return;
    for(unsigned i=0;i<2;++i)
    {
        q9_slots[i] = (uint8_t *)frame_pool_camera_slot(i);
        if(!q9_slots[i]) return;
        memset(q9_slots[i],0x73+i,q9_capacity);
    }
    if(q9_model.data) memset(q9_model.data,0x85,q9_model.bytes);
    media_workspace_release(&q9_other);
    ai_model_workspace_t extra = media_model_workspace_claim(&q9_other);
    unsigned png = media_workspace_claim(&q9_other)!=NULL;
    unsigned other = frame_pool_camera_reserve(2U);
    frame_workspace_borrow_t spare = FRAME_WORKSPACE_BORROW_NONE;
    unsigned conflict = frame_workspace_borrow(1U,&spare);
    printf("Q9 CAM %u %u %u %u %u %u %u %u %u %u %u %u %u %u %u\r\n",
           q9_layout,over,overlap,success,frame_pool_camera_frame_bytes(),
           (unsigned)((uintptr_t)q9_slots[0] % FRAME_POOL_ALIGNMENT),
           (unsigned)((uintptr_t)q9_slots[1]-(uintptr_t)q9_slots[0]),frame_pool_camera_slot(2U)!=NULL,
           q9_model.bytes,q9_model.data ? (unsigned)((uintptr_t)q9_model.data-(uintptr_t)q9_slots[0]):0U,
           extra.bytes,png,other,conflict,(unsigned)FRAME_POOL_ALIGNMENT);
    q9_contents();
}

static void q9_release(void)
{
    q9_contents();
    unsigned released = 0, repeat = 0, layout = q9_layout;
    if(q9_layout == 1U)
    {
        media_workspace_release(&q9_owner);
        q9_image = NULL;
        released = frame_workspace_release(&q9_borrow);
        repeat = frame_workspace_release(&q9_borrow);
    }
    else if(q9_layout)
    {
        frame_pool_camera_release();
        q9_slots[0] = q9_slots[1] = NULL;
        q9_capacity = 0U;
        if(q9_model.data) media_workspace_release(&q9_owner);
        q9_model = (ai_model_workspace_t){0};
    }
    printf("Q9 FREE %u %u %u %u %u %u %u\r\n",layout,released,repeat,q9_borrow.size,
           frame_pool_camera_frame_bytes(),frame_pool_camera_slot(0U)!=NULL,frame_pool_camera_slot(1U)!=NULL);
    q9_layout = 0U;
}
