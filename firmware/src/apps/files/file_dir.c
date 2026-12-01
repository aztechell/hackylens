#include "file_dir.h"

#include <hackylens/capability/time.h>

#include "../../storage/file_dir_scan.h"
#include "file_browser_state.h"
#include "files_config.h"

typedef struct
{
    const hk_time_t *time;
    hk_deadline_t deadline;
    unsigned reads_left;
} files_dir_scan_t;

static uint8_t before_read(void *opaque)
{
    files_dir_scan_t *scan = opaque;
    uint64_t now;

    if(!scan->reads_left || hk_time_now_us(scan->time, &now) != HK_OK ||
       now >= scan->deadline.at_us)
        return 0U;
    scan->reads_left--;
    return 1U;
}

static uint8_t add_entry(const fat_file_entry_t *entry, const uint8_t short_name[11],
                         void *opaque)
{
    (void)short_name;
    (void)opaque;
    if(entry->name[0])
        files_append_entry(entry->name, entry->attr, entry->cluster, entry->size,
                           entry->modified, entry->dir_ordinal, entry->lfn_count);
    return files_count() >= FILES_MAX_ENTRIES;
}

uint8_t files_load_dir(uint32_t cluster)
{
    files_dir_scan_t scan = {
        .time = hk_time_service(), .reads_left = FILES_DIR_SCAN_MAX_READS,
    };

    files_reset_list();
    if(hk_time_deadline_after_us(scan.time, FILES_DIR_SCAN_BUDGET_US, &scan.deadline) != HK_OK)
        return 0U;
    if(!file_dir_scan_guarded(cluster, scan.deadline.at_us, add_entry, before_read, &scan))
    {
        files_reset_list();
        return 0U;
    }
    files_sort_newest_first();
    return 1U;
}
