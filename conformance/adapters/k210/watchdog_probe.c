/* Included only in the staged RAM image. Select a test boot shortcut by pin. */
#include "../storage/userfs.h"

static uint8_t q03_watchdog_probe(const char *command)
{
    if(strcmp(command, "Q03WGET") == 0)
    {
        char name[USERFS_NAME_MAX + 1U];
        int selected = -1;
        unsigned count = userfs_pin_count();
        if(userfs_get_boot_shortcut(name, sizeof(name)) == USERFS_OK)
            for(unsigned index = 0; index < count; ++index)
                if(strcmp(userfs_pin_name(index), name) == 0)
                    selected = (int)index;
        printf("Q03WGET %u %d %u\r\n", count, selected, (unsigned)settings_autostart_id());
    }
    else if(strncmp(command, "Q03WPIN ", 8U) == 0 && strncmp(command + 8U, "q03wdt_", 7U) == 0)
        printf("Q03WPIN %d\r\n", (int)userfs_set_pinned(command + 8U, 1U));
    else if(strncmp(command, "Q03WSEL ", 8U) == 0)
    {
        char *end = NULL;
        long index = strtol(command + 8U, &end, 10);
        const char *name = NULL;
        if(!end || end == command + 8U || *end || index < -1 || index >= userfs_pin_count())
        {
            puts("Q03WSEL ERROR");
            return 1U;
        }
        if(index >= 0)
            name = userfs_pin_name((uint8_t)index);
        printf("Q03WSEL %d\r\n", (int)userfs_set_boot_shortcut(name));
    }
    else
        return 0U;
    return 1U;
}
