/* The UART fixture calls production APIs. Only the returned borrow is written. */
#include <stdio.h>
#include "board_config.h"
#include <hackylens/capability/lights.h>
#include "../services/frame_pool.h"
#include "../services/frame_workspace.h"
#include "../services/media_workspace.h"
#include "../services/hmpy_codec.h"
#include "../services/settings_lights.h"
#include "../services/camera_light.h"
#include "../capabilities/lights_provider.h"

extern void q03_pwm_snapshot(void);
extern unsigned q10_light_writes(void);
extern void q10_native_arm(unsigned mode);
extern void q10_native_report(void);
#if HK_BOARD_AUDIO_ES8374
extern void q10_audio_report(void);
#endif

static frame_workspace_borrow_t q10_held, q10_old;
static media_workspace_t *q10_png;
static unsigned q10_owner, q10_rival;

static void q10_take(unsigned seed)
{
    unsigned acquired = frame_workspace_borrow(4096U, &q10_held);
    if(acquired)
    {
        for(unsigned i = 0; i < 4096U; ++i)
            q10_held.data[i] = (uint8_t)(i * 37U + seed);
    }
    printf("Q10TAKE %u %u %u %u\r\n", seed, acquired, q10_held.generation, q10_held.size);
}

static void q10_check(void)
{
    frame_workspace_borrow_t second = FRAME_WORKSPACE_BORROW_NONE;
    const unsigned workspace = frame_workspace_borrow(1U, &second);
    const unsigned camera = frame_pool_camera_reserve(153600U);
    media_workspace_release(&q10_rival);
    const unsigned aux = media_workspace_claim(&q10_rival) != NULL;
    printf("Q10CHECK %u %u %u %u %u %u %u %u %u %u %u %u\r\n",
           q10_held.generation, q10_held.size, workspace, camera, aux,
           frame_pool_camera_frame_bytes(), second.generation, second.data != NULL,
           q10_held.data[0], q10_held.data[4095], hmpy_crc32(q10_held.data, 4096U),
           hmpy_crc32(q10_png->bytes, 4096U));
}

static void q10_lights(void)
{
    hk_lights_t mixed = {0}, rgb = {0};
    const hk_lights_service_t *service = hk_lights_service();
    int settings = hk_lights_open(service, HK_LIGHTS_CHANNEL_RGB, &rgb);
    if(settings == HK_OK)
        (void)hk_lights_close(&rgb, HK_DEADLINE_IMMEDIATE);
    settings_lights_suspend(HK_LIGHTS_CHANNEL_RGB);
    q03_pwm_snapshot();
    int conflict = hk_lights_open(service, HK_LIGHTS_CHANNEL_ILLUMINATION | HK_LIGHTS_CHANNEL_RGB, &mixed);
    int independent = hk_lights_open(service, HK_LIGHTS_CHANNEL_RGB, &rgb);
    hk_lights_t copied = rgb;
    int wrong = hk_lights_set_rgb(&copied, 11, 12, 13, HK_DEADLINE_IMMEDIATE, NULL);
    int invalid = hk_lights_close(&copied, HK_DEADLINE_IMMEDIATE);
    q03_pwm_snapshot();
    int closed = hk_lights_close(&rgb, HK_DEADLINE_IMMEDIATE);
    int stale = hk_lights_set_rgb(&rgb, 99, 99, 99, HK_DEADLINE_IMMEDIATE, NULL);
    printf("Q10LIGHT %d %d %u %u %d %d %d %d %d\r\n", settings, conflict, mixed.service != NULL,
           mixed.channels, independent, wrong, invalid, closed, stale);
    if(conflict == HK_OK)
        (void)hk_lights_close(&mixed, HK_DEADLINE_IMMEDIATE);
    settings_lights_restore(HK_LIGHTS_CHANNEL_RGB);
}

static unsigned q10_command(const char *cmd)
{
    if(!strcmp(cmd, "Q10TAKE"))
    {
        q10_take(19U);
        q10_png = media_workspace_claim(&q10_owner);
        if(q10_png)
            for(unsigned i = 0; i < 4096U; ++i)
                q10_png->bytes[i] = (uint8_t)(i * 13U + 71U);
        printf("Q10AUX %u\r\n", q10_png != NULL);
    }
    else if(!strcmp(cmd, "Q10CHECK") && q10_held.data && q10_png)
        q10_check();
    else if(!strcmp(cmd, "Q10NEXT") && q10_held.data && q10_png)
    {
        q10_old = q10_held;
        unsigned released = frame_workspace_release(&q10_held);
        q10_take(203U);
        unsigned stale = frame_workspace_release(&q10_old);
        printf("Q10NEXT %u %u %u %u\r\n", released, stale, q10_old.generation, q10_old.data != NULL);
    }
    else if(!strcmp(cmd, "Q10FREE") && q10_held.data && q10_png)
    {
        unsigned released = frame_workspace_release(&q10_held);
        media_workspace_release(&q10_owner);
        q10_png = NULL;
        unsigned camera = frame_pool_camera_reserve(153600U);
        unsigned denied = frame_workspace_borrow(1U, &q10_held);
        unsigned slots = (frame_pool_camera_slot(0U) != NULL) + (frame_pool_camera_slot(1U) != NULL);
        if(camera)
            frame_pool_camera_release();
        unsigned retry = frame_workspace_borrow(4096U, &q10_held);
        unsigned returned = frame_workspace_release(&q10_held);
        unsigned aux = media_workspace_claim(&q10_rival) != NULL;
        if(aux)
            media_workspace_release(&q10_rival);
        printf("Q10FREE %u %u %u %u %u %u %u\r\n", released, camera, slots, denied, retry, returned, aux);
    }
    else if(!strcmp(cmd, "Q10CAM"))
    {
        /* Exercise the production camera Lights path without starting a sensor. */
        const hk_lights_state_t *state = hk_lights_service()->state;
        const hk_lights_t *led = state->claimants[1], *rgb = state->claimants[2];
        const unsigned before = q10_light_writes();
        camera_light_outputs_off();
        const unsigned writes = q10_light_writes() - before;
        const unsigned same = state->claimants[1] == led && state->claimants[2] == rgb;
        const unsigned joint = state->claimants[1] && state->claimants[1] == state->claimants[2];
        const int retired = camera_light_retire(HK_DEADLINE_IMMEDIATE);
        const unsigned restored = state->claimants[1] == led && state->claimants[2] == rgb;
        printf("Q10CAM %u %u %u %d %u %u\r\n", writes, same, joint, retired,
               restored, q10_light_writes() - before);
    }
    else if(!strcmp(cmd, "Q10LIGHT"))
        q10_lights();
    else if(!strcmp(cmd, "Q10RETRY"))
    {
        hk_lights_t mixed = {0};
        settings_lights_suspend(HK_LIGHTS_CHANNEL_ILLUMINATION | HK_LIGHTS_CHANNEL_RGB);
        int opened = hk_lights_open(hk_lights_service(), HK_LIGHTS_CHANNEL_ILLUMINATION | HK_LIGHTS_CHANNEL_RGB, &mixed);
        int closed = hk_lights_close(&mixed, HK_DEADLINE_IMMEDIATE);
        settings_lights_restore(HK_LIGHTS_CHANNEL_ILLUMINATION | HK_LIGHTS_CHANNEL_RGB);
        printf("Q10RETRY %d %d\r\n", opened, closed);
    }
    else if(!strcmp(cmd, "Q10ARM1") || !strcmp(cmd, "Q10ARM2") || !strcmp(cmd, "Q10ARM3") ||
            !strcmp(cmd, "Q10ARM4"))
    {
        q10_native_arm((unsigned)(cmd[6] - '0'));
        puts("Q10ARM OK");
    }
    else if(!strcmp(cmd, "Q10NATIVE"))
        q10_native_report();
#if HK_BOARD_AUDIO_ES8374
    else if(!strcmp(cmd, "Q10AUDIO"))
        q10_audio_report();
#endif
    else
        return 0U;
    return 1U;
}
