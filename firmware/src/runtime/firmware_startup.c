#include "firmware_startup.h"

#include <stdio.h>
#include "hk_config.h"

#include "../../../platforms/k210/startup/platform_bootstrap.h"

#include "../controllers/boot_controller.h"
#include "../controllers/autostart_controller.h"
#include "../controllers/sd_event_controller.h"
#include "../controllers/auto_sleep_controller.h"
#include "app_runtime_integration.h"
#include "../core/hk_app_registry.h"
#include "../core/hk_menu_runtime.h"
#include "../core/hk_screen.h"
#include "../services/settings_lights.h"
#include "../services/debug_console_service.h"
#if HK_ENABLE_CAMERA_FEATURE
#include "../services/camera_session.h"
#if HK_ENABLE_APP_MICROPYTHON
#include "../services/hmpy_session.h"
#endif
#endif
#include "../services/external_link_service.h"
#include "../services/settings_app_data.h"
#include "../services/settings_persistence.h"
#include "../services/settings_service.h"
#include "../storage/file_mount.h"
#include "../ui/hk_ui.h"
#include "../ui/display_binding.h"
#if HK_ENABLE_APP_MICROPYTHON
#include "../services/micropython_program.h"
#include "../storage/userfs.h"

static uint8_t firmware_open_python_shortcut(const char *name, const hk_input_snapshot_t *input)
{
    micropython_program_set_launch_name(name);
    uint8_t opened = shell_open_app(hk_app_for_id("micropython"), input);
    micropython_program_set_launch_name(NULL);
    return opened;
}
#endif

static void firmware_wake_from_sleep(void)
{
    if(!sleep_session_active())
        return;
    screen_brightness_apply();
    illum_led_apply();
    rgb_led_apply();
    printf("[SLEEP] wake\r\n");
    shell_show_menu();
}

static uint8_t firmware_app_enter(
    const hk_app_t *app,
    const hk_input_snapshot_t *input)
{
    hk_result_t result;

    /* Display BASE is exclusive. Menu UI holds it; v2 apps must take it. */
    if(app != NULL)
    {
#if HK_ENABLE_CAMERA_FEATURE
        if(app->requires_camera && !camera_service_native_entry_available())
        {
            printf("[APP] open %s failed result=%d\r\n", app->title, (int)HK_ERR_BUSY);
            return 0U;
        }
#endif
        result = hk_ui_display_release();
        if(result != HK_OK)
        {
            printf("[DISPLAY] release failed result=%d\r\n", (int)result);
            return 0U;
        }
#if HK_ENABLE_CAMERA_FEATURE && HK_ENABLE_APP_MICROPYTHON
        if(app->requires_camera)
            hmpy_session_stop_camera();
#endif
    }
    result = app_runtime_integration_open(app, input);
    if(result != HK_OK)
    {
        printf("[APP] open %s failed result=%d\r\n",
               app && app->title ? app->title : "?", (int)result);
        if(app != NULL)
        {
            hk_ui_display_unbind();
            (void)hk_ui_display_prepare();
        }
        return 0U;
    }
    return 1U;
}

static void firmware_app_exit(
    const hk_app_t *app,
    hk_app_stop_reason_t reason)
{
    (void)app;
    (void)app_runtime_integration_close(reason);
    hk_ui_display_unbind();
    if(hk_ui_display_prepare() != HK_OK)
        printf("[DISPLAY] restore failed\r\n");
}

static uint8_t firmware_app_media_event(hk_sd_event_t event)
{
    static uint32_t generation;
    hk_app_media_kind_t kind;

    generation++;
    if(event == HK_SD_EVENT_INSERTED)
        kind = HK_APP_MEDIA_INSERTED;
    else if(event == HK_SD_EVENT_REMOVED)
        kind = HK_APP_MEDIA_REMOVED;
    else if(event == HK_SD_EVENT_MOUNTED)
        kind = HK_APP_MEDIA_MOUNTED;
    else
        kind = HK_APP_MEDIA_ERROR;
    return (uint8_t)(
        app_runtime_integration_media(kind, generation) == HK_OK);
}

static uint8_t firmware_save_menu_order(const hk_menu_order_t *order)
{
    if(!settings_set_menu_order(order))
        return 0U;
    settings_mark_dirty(1U);
    return 1U;
}

void firmware_startup(void)
{
#if HK_ENABLE_APP_MICROPYTHON
    _Static_assert(USERFS_PIN_MAX <= HK_MENU_SHORTCUT_CAPACITY &&
                   USERFS_NAME_MAX < HK_MENU_ORDER_NAME_SIZE,
                   "Launcher order storage must fit every script shortcut");
#endif
    static const hk_menu_owner_hooks_t owner_hooks = {
        .enter = firmware_app_enter,
        .exit = firmware_app_exit,
        .read_order = settings_menu_order,
        .write_order = firmware_save_menu_order,
#if HK_ENABLE_APP_MICROPYTHON
        .shortcut_count = userfs_pin_count,
        .shortcut_name = userfs_pin_name,
        .open_shortcut = firmware_open_python_shortcut,
#endif
    };

    menu_owner_hooks_set(&owner_hooks);
    sd_event_controller_set_app_hook(firmware_app_media_event);
    debug_console_init();
    hk_screen_set_wake_handler(firmware_wake_from_sleep);
    platform_bootstrap_init_clocks();
    {
        hk_result_t result = app_runtime_integration_initialize();
        if(result != HK_OK)
            printf("[APP] runtime initialization failed result=%d\r\n",
                   (int)result);
    }
    settings_storage_init();
    platform_bootstrap_init_hardware();
    if(hk_ui_display_prepare() != HK_OK)
        printf("[DISPLAY] capability initialization failed\r\n");
    external_link_service_init(settings_external_link_transport());
    screen_brightness_apply();
    illum_led_apply();
    rgb_led_apply();
    boot_controller_startup();
    boot_controller_show_boot_screen();
    topbar_set_sd_mounted(file_mount_if_needed());
#if HK_ENABLE_APP_MICROPYTHON
    (void)userfs_mount();
#endif
    autostart_controller_start();
    debug_console_start_rx();
}
