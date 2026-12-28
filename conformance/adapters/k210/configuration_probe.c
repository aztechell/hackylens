/* Included only in the staged diagnostic. The USERFS payload contains fixture data. */
#include <stdio.h>

#include "../core/hk_binary.h"
#include "../core/hk_menu.h"
#include "../services/settings_app_data.h"
#include "../services/settings_payload_codec.h"
#include "../services/settings_service.h"
#include "../storage/userfs.h"

extern void q03_config_optical_trial(void);

static void q03_config_menu(void)
{
    hk_menu_item_t items[HK_MENU_ORDER_CAPACITY];
    uint8_t count = hk_menu_get_items(items);
    for(uint8_t i = 0; i < count; ++i)
    {
        if(items[i].app)
            printf("Q03CITEM 1 %s\r\n", items[i].app->id);
        else if(items[i].shortcut)
            printf("Q03CITEM 2 %s\r\n", items[i].shortcut);
    }
    printf("Q03CMENU %u\r\n", count);
}

static const char *q03_config_id(hk_autostart_id_t id)
{
    const hk_app_t *app = hk_app_for_autostart_id(id);
    return app ? app->id : "-";
}

static userfs_result_t q03_config_save(const char *name)
{
    uint32_t size;
    if(userfs_stat(name, &size) != USERFS_ERROR_NOT_FOUND)
        return USERFS_ERROR_EXISTS;
    const hk_app_t *pong = hk_app_for_id("pong");
    const hk_app_t *tag = hk_app_for_id("apriltag");
    if(!pong || !tag)
        return USERFS_ERROR_NOT_FOUND;

    settings_snapshot_t snapshot = {0};
    snapshot.autostart_id = pong->autostart_id;
    hk_menu_item_t items[HK_MENU_ORDER_CAPACITY];
    const uint8_t count = hk_menu_get_items(items);
    uint8_t used = 2;
    snapshot.menu_order.keys[0] = (hk_menu_order_key_t){HK_MENU_ORDER_APP, "pong"};
    snapshot.menu_order.keys[1] = (hk_menu_order_key_t){HK_MENU_ORDER_APP, "apriltag"};
    for(uint8_t i = 0; i < count; ++i)
    {
        if(items[i].app == pong || items[i].app == tag)
            continue;
        const char *id = items[i].app ? items[i].app->id : items[i].shortcut;
        if(!id || used == HK_MENU_ORDER_CAPACITY || strlen(id) >= HK_MENU_ORDER_NAME_SIZE)
            return USERFS_ERROR_SIZE;
        hk_menu_order_key_t *key = &snapshot.menu_order.keys[used++];
        key->kind = items[i].app ? HK_MENU_ORDER_APP : HK_MENU_ORDER_SHORTCUT;
        strcpy(key->name, id);
    }

    const settings_payload_t payload = settings_payload_encode(&snapshot);
    const uint8_t *data = (const uint8_t *)&payload;
    uint32_t upload_id;
    userfs_result_t result = userfs_upload_begin(name, sizeof(payload), crc32_update(0, data, sizeof(payload)), &upload_id);
    if(result != USERFS_OK)
        return result;
    for(size_t offset = 0; offset < sizeof(payload) && result == USERFS_OK; offset += USERFS_UPLOAD_CHUNK_MAX)
    {
        size_t length = sizeof(payload) - offset;
        if(length > USERFS_UPLOAD_CHUNK_MAX)
            length = USERFS_UPLOAD_CHUNK_MAX;
        result = userfs_upload_write(upload_id, offset, data + offset, length);
    }
    if(result == USERFS_OK)
        result = userfs_upload_commit(upload_id);
    if(result != USERFS_OK)
        (void)userfs_upload_abort(upload_id);
    return result;
}

static userfs_result_t q03_config_load(const char *name)
{
    uint32_t size;
    settings_payload_t payload;
    size_t received = 0;
    userfs_result_t result = userfs_stat(name, &size);
    if(result != USERFS_OK)
        return result;
    if(size != sizeof(payload))
        return USERFS_ERROR_SIZE;
    result = userfs_read(name, 0, (uint8_t *)&payload, sizeof(payload), &received);
    if(result != USERFS_OK)
        return result;
    if(received != sizeof(payload))
        return USERFS_ERROR_SIZE;
    settings_snapshot_t decoded;
    settings_payload_decode(&payload, &decoded);
    /* Exercise the live menu and registry using the decoded fixture in RAM. */
    settings_set_menu_order(&decoded.menu_order);
    settings_set_autostart_id(decoded.autostart_id);
    printf("Q03CPAYLOAD %u\r\n", (unsigned)received);
    return USERFS_OK;
}

static uint8_t q03_config_probe(const char *command)
{
    if(strcmp(command, "Q03CMENU") == 0)
        q03_config_menu();
    else if(strcmp(command, "Q03CSTATE") == 0)
    {
        hk_autostart_id_t id = settings_autostart_id();
        printf("Q03CSTATE %u %u %s %s\r\n", id, hk_app_autostart_id_is_persistable(id),
               q03_config_id(id), q03_config_id(5));
    }
    else if(strncmp(command, "Q03CSAVE q03cfg_", 16) == 0)
        printf("Q03CSAVE %d\r\n", q03_config_save(command + 9));
    else if(strncmp(command, "Q03CLOAD q03cfg_", 16) == 0)
        printf("Q03CLOAD %d\r\n", q03_config_load(command + 9));
    else if(strcmp(command, "Q03COPT") == 0)
        q03_config_optical_trial();
    else
        return 0U;
    return 1U;
}
