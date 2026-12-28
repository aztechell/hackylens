/* Diagnostic UART commands. All workspace tests stay in RAM. */
#include "../services/micropython_runtime.h"
#include "../services/micropython_binding_transport.h"
#include "../services/core1_executor.h"
#include "../runtime/app_runtime_integration.h"
#include "../capabilities/input_state.h"
#include "../storage/userfs.h"

extern void q9_rpc_print(void);
unsigned q9_state_bytes, q9_generation, q9_starts, q9_stops;
static uint8_t q9_payload[HMPY_MAX_PAYLOAD_SIZE+1U], q9_packet[HMPY_MAX_WIRE_FRAME];
static hmpy_stream_decoder_t q9_decoder;
static char q9_out[4096], q9_stream[4096];

static void q9_native(unsigned invalid)
{
    const hk_app_t *app = hk_app_for_id("buttons");
    if(!app || !app->entry) return;
    hk_app_t over = *app;
    over.limits.state_bytes = app->entry->state_capacity_bytes+1U;
    int result = invalid ? app_runtime_integration_open(&over,NULL) : 0;
    const uint8_t *storage = app->entry->state_storage;
    unsigned used = 0U;
    for(unsigned i=0;i<app->entry->state_capacity_bytes;++i)
        used += storage[i] != 0;
    printf("Q9 NAT %d %u %u %u %u %u %u %u %u %u %u %u\r\n",result,app->limits.state_bytes,
           app->entry->state_capacity_bytes,over.limits.state_bytes,app_runtime_integration_active()==app,
           q9_starts,q9_stops,q9_generation,q9_state_bytes,used,
           (unsigned)((uintptr_t)storage%app->limits.state_alignment),(unsigned)(uintptr_t)storage);
}

static void q9_codec(void)
{
    for(unsigned i=0;i<sizeof(q9_payload);++i) q9_payload[i]=(uint8_t)(3U+17U*i);
    hmpy_stream_decoder_init(&q9_decoder);
    for(unsigned i=0;i<3U;++i)
    {
        size_t wire = 0;
        hmpy_frame_t frame = {0};
        unsigned count = HMPY_MAX_PAYLOAD_SIZE + (i==1U);
        unsigned enc = hmpy_frame_encode(HMPY_MSG_PING,0,100U+i,q9_payload,count,q9_packet,sizeof(q9_packet),&wire);
        unsigned decoded = 0;
        for(size_t j=0; j<wire && j<sizeof(q9_packet); ++j)
            decoded = hmpy_stream_decoder_feed(&q9_decoder,q9_packet[j],&frame);
        printf("Q9 WIRE %u %u %u %u %u %u %u %u %u\r\n",i,count,enc,(unsigned)wire,decoded,frame.request_id,
               frame.payload_length,q9_crc(frame.payload,frame.payload_length),q9_decoder.error_count);
    }
    uint32_t id = 0;
    unsigned rev = userfs_revision();
    int large = userfs_upload_begin("q9_over.py",USERFS_FILE_MAX+1U,0U,&id);
    printf("Q9 LIMIT %d %u %u %u %u %u\r\n",large,id,(unsigned)USERFS_FILE_MAX,
           (unsigned)USERFS_NAME_MAX,(unsigned)USERFS_UPLOAD_CHUNK_MAX,userfs_revision()==rev);
}

static void q9_input(void)
{
    hk_input_state_t state;
    hk_input_cursor_t slow={0},exact={0};
    hk_input_event_t event={0};
    hk_input_state_reset(&state);
    unsigned t=0U;
    int first=hk_input_state_sample(&state,t,0U);
    int a=hk_input_state_open_cursor(&state,&slow);
    int b=hk_input_state_open_cursor(&state,&exact);
    printf("Q9 INPUT %d %d %d %u\r\n",first,a,b,(unsigned)HK_INPUT_EVENT_CAPACITY);
    for(unsigned i=1;i<=HK_INPUT_EVENT_CAPACITY+2U;++i)
    {
        unsigned bits = (i&1U) ? HK_INPUT_BUTTON_LEFT : 0U;
        t+=100000U;
        int s0=hk_input_state_sample(&state,t,bits);
        t+=100000U;
        int s1=hk_input_state_sample(&state,t,bits);
        if(s0 || s1) printf("Q9 SAMPLE %d %d\r\n",s0,s1);
        if(i==HK_INPUT_EVENT_CAPACITY)
        {
            for(unsigned j=0;j<HK_INPUT_EVENT_CAPACITY;++j)
            {
                int rc=hk_input_state_next_event(&state,&exact,&event);
                printf("Q9 KEY %d %u %u %u\r\n",rc,(unsigned)event.sequence,(unsigned)event.state,event.dropped);
            }
        }
        if(i>HK_INPUT_EVENT_CAPACITY)
        {
            int rc=hk_input_state_next_event(&state,&slow,&event);
            printf("Q9 LAG %d %u %u %u\r\n",rc,(unsigned)event.sequence,(unsigned)event.state,event.dropped);
        }
    }
}

static void q9_read(void)
{
    micropython_runtime_status_t s;
    micropython_runtime_get_status(&s);
    unsigned idle = core1_executor_idle();
    const micropython_binding_control_t *control=micropython_binding_transport_control();
    printf("Q9 STATUS %u %u %u %u %u %u %u %llu %llu %llu %u\r\n",
           s.run_id,(unsigned)s.state,(unsigned)s.exit_reason,s.output_pending,s.output_dropped,s.source_bytes,idle,
           (unsigned long long)s.started_us,(unsigned long long)s.heartbeat_us,(unsigned long long)s.deadline_us,
           (unsigned)control->run_active);
    if(!idle || control->run_active || (s.state>=1U && s.state<=3U)) return;
    uint32_t cursor=0,lost=0;
    size_t n=micropython_runtime_read_output_since(&cursor,q9_out,sizeof(q9_out),&lost);
    size_t drained=micropython_runtime_read_output(q9_stream,sizeof(q9_stream));
    micropython_runtime_get_status(&s);
    printf("Q9 OUT %u %u %u %u %u %u %u\r\n",(unsigned)n,cursor,lost,q9_crc(q9_out,n),
           (unsigned)drained,q9_crc(q9_stream,drained),s.output_pending);
    if(n<256U)
    {
        printf("Q9 TEXT ");
        for(size_t i=0;i<n;i++) printf("%02x",(unsigned)(uint8_t)q9_out[i]);
        printf(".\r\n");
    }
    q9_rpc_print();
    q9_native(0U);
}

static uint8_t q9_command(const char *cmd)
{
    if(strncmp(cmd,"Q9 ",3U)) return 0U;
    const char *verb=cmd+3U;
    const char *src=NULL;
    if(!strcmp(verb,"INVALID")) q9_native(1U);
    else if(!strcmp(verb,"NATIVE")) q9_native(0U);
    else if(!strcmp(verb,"IO")) { q9_codec(); q9_input(); }
    else if(!strcmp(verb,"SCR")) q9_scratch();
    else if(!strcmp(verb,"MODEL")) q9_capture(1U);
    else if(!strcmp(verb,"FULL")) q9_capture(0U);
    else if(!strcmp(verb,"FREE")) q9_release();
    else if(!strcmp(verb,"READ")) q9_read();
    Q9_SCRIPT_CASES
    if(src)
    {
        unsigned ok=micropython_runtime_start(src,strlen(src),7000U);
        printf("Q9 RUN %u %u\r\n",ok,(unsigned)strlen(src));
    }
    printf("Q9 END %s\r\n",verb);
    return 1U;
}
