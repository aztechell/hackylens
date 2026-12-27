/* Included in the staged debug controller of the laboratory image. */
#include <stdio.h>

#include "../storage/userfs.h"

static uint8_t launcher_probe(const char *command)
{
    if(strcmp(command, "Q03MENU") == 0)
    {
        hk_menu_item_t items[HK_MENU_ORDER_CAPACITY];
        const uint8_t used = hk_menu_get_items(items);
        for(uint8_t i = 0U; i < userfs_pin_count(); ++i)
            printf("Q03STORED %s\r\n", userfs_pin_name(i));
        for(uint8_t i = 0U; i < used; ++i)
        {
            if(items[i].app)
                printf("Q03APP %s\r\n", items[i].app->id);
            else if(items[i].shortcut)
                printf("Q03VISIBLE %s\r\n", items[i].shortcut);
        }
        printf("Q03MENU END %u %u %u\r\n", used, USERFS_PIN_MAX, HK_MENU_ORDER_CAPACITY);
    }
    else if(strcmp(command, "Q03RELOAD") == 0)
    {
        const userfs_result_t unmount = userfs_unmount();
        const userfs_result_t mount = unmount == USERFS_OK ? userfs_mount() : unmount;
        printf("Q03RELOAD %u %u\r\n", unmount, mount);
    }
    else if(strncmp(command, "Q03PIN q03_", 11U) == 0)
    {
        const userfs_result_t status = userfs_set_pinned(command + 7U, 1U);
        printf("Q03PIN %s %u\r\n", command + 7U, status);
    }
    else if(strncmp(command, "Q03OPEN q03_", 12U) == 0)
    {
        const uint8_t result = shell_open_shortcut(command + 8U, NULL);
        printf("Q03OPEN %s %u\r\n", command + 8U, result);
    }
    else
        return 0U;
    return 1U;
}
