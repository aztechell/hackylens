/* Compile only for the PC. Reuse the memory-backed flash device, including
 * its erase/program rules. No serial or real flash driver is linked. */
#define main prior_userfs_test_main
#include "../../../tests/userfs_harness.c"
#undef main

static uint8_t bytes_in[USERFS_FILE_MAX+1U], bytes_out[USERFS_FILE_MAX+1U];

int main(void)
{
    char name[USERFS_NAME_MAX+1U], longer[USERFS_NAME_MAX+2U];
    memset(name,'a',sizeof(name)-1U);
    name[USERFS_NAME_MAX] = 0;
    memset(longer,'b',sizeof(longer)-1U);
    longer[USERFS_NAME_MAX+1U] = 0;
    memset(g_flash,0xff,sizeof(g_flash));
    int blank = userfs_mount();
    int format = userfs_format_explicit();
    printf("STORE %d %d %u %u %u\n",blank,format,(unsigned)USERFS_FILE_MAX,(unsigned)USERFS_NAME_MAX,
           (unsigned)USERFS_UPLOAD_CHUNK_MAX);
    for(unsigned cycle=0;cycle<2;++cycle)
    {
        for(size_t i=0;i<sizeof(bytes_in);++i) bytes_in[i]=(uint8_t)(i*13U+cycle+7U);
        uint32_t crc=crc32_update(0U,bytes_in,USERFS_FILE_MAX),id=0,other=0;
        uint32_t before=g_mutations;
        int over=userfs_upload_begin(name,USERFS_FILE_MAX+1U,crc,&id);
        int wrong=userfs_upload_begin(longer,1U,0,&id);
        printf("DENY %u %d %d %u %u\n",cycle,over,wrong,id,g_mutations-before);
        int start=userfs_upload_begin(name,USERFS_FILE_MAX,crc,&id);
        int busy=userfs_upload_begin("parallel",1U,0,&other);
        int chunk=userfs_upload_write(id,0,bytes_in,USERFS_UPLOAD_CHUNK_MAX+1U);
        int order=userfs_upload_write(id,1,bytes_in,1U);
        size_t n=0;
        int read_busy=userfs_read(name,0U,bytes_out,sizeof(bytes_out),&n);
        unsigned sent=0, calls=0;
        int result=USERFS_OK;
        while(sent<USERFS_FILE_MAX && result==USERFS_OK)
        {
            result=userfs_upload_write(id,sent,bytes_in+sent,USERFS_UPLOAD_CHUNK_MAX);
            if(result==USERFS_OK) { sent+=USERFS_UPLOAD_CHUNK_MAX; ++calls; }
        }
        int extra=userfs_upload_write(id,sent,bytes_in,1U);
        int commit=userfs_upload_commit(id);
        int stale=userfs_upload_write(id,0U,bytes_in,1U);
        printf("FILE %u %d %u %d %u %d %d %d %u %d %u %u %d %d %d\n",
               cycle,start,id,busy,other,chunk,order,read_busy,(unsigned)n,result,calls,sent,extra,commit,stale);
        int again=userfs_upload_begin(name,USERFS_FILE_MAX,crc,&other);
        int partial=userfs_upload_write(other,0U,bytes_in+1U,USERFS_UPLOAD_CHUNK_MAX);
        int abort=userfs_upload_abort(other);
        uint32_t size=0U;
        int stat=userfs_stat(name,&size);
        memset(bytes_out,0U,sizeof(bytes_out));
        int read=userfs_read(name,0U,bytes_out,sizeof(bytes_out),&n);
        printf("VERIFY %u %d %u %d %d %d %u %d %u %u %u\n",cycle,again,other,partial,abort,stat,
               size,read,(unsigned)n,crc32_update(0U,bytes_out,n),memcmp(bytes_in,bytes_out,USERFS_FILE_MAX)==0);
    }
    return 0;
}
