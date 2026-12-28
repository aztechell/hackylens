#include "fat32_append.h"

#include <string.h>
#include <hackylens/capability/time.h>

#include "../config/fat32_config.h"
#include "fat32_directory.h"
#include "fat32_volume.h"
#include "sd_card.h"

#define FAT_APPEND_RUN_SECTORS 4U
#define FAT_APPEND_SCAN_SECTORS 32U
#define FAT_APPEND_SCAN_SLICE_US 40000U

static hk_result_t deadline_status(hk_deadline_t deadline)
{
    if(deadline.at_us == UINT64_MAX)
        return HK_OK;
    uint64_t now;
    hk_result_t result = hk_time_now_us(hk_time_service(), &now);
    if(result != HK_OK)
        return result;
    return now < deadline.at_us ? HK_OK : HK_ERR_DEADLINE_EXCEEDED;
}

static hk_result_t write_entry(const fat_append_t *file, uint32_t bytes, hk_deadline_t deadline)
{
    uint8_t entry[32];
    fat_make_short_entry(entry, file->name, 0x20U, file->first_cluster, bytes);
    hk_result_t result = fat_dir_write_slots_until(&file->slot, entry, 1U, deadline);
    if(result == HK_ERR_IO && deadline_status(deadline) == HK_ERR_DEADLINE_EXCEEDED)
        return HK_ERR_DEADLINE_EXCEEDED;
    return result;
}

hk_result_t fat_append_begin(fat_append_t *file, uint32_t dir, const char *base)
{
    memset(file, 0, sizeof(*file));
    fat_make_short_name(file->name, base, "TMP");
    if(!hk_fat_mounted() || !fat_dir_find_slots(dir, 1U, &file->slot))
        return HK_ERR_IO;
    return write_entry(file, 0U, (hk_deadline_t){UINT64_MAX});
}

static hk_result_t append_cluster(fat_append_t *file, hk_deadline_t deadline)
{
    uint32_t cluster = file->next_cluster;
    file->next_cluster = 0U;
    hk_result_t result = HK_OK;
    /* A prefetch is only a hint. Another storage user may have claimed it. */
    if(!cluster || fat_next_cluster(cluster) != 0U)
    {
        result = fat_find_free_step_until(&file->search, &cluster, deadline.at_us);
    }
    hk_result_t status = deadline_status(deadline);
    if(status != HK_OK)
        return status;
    if(result != HK_OK)
        return result;
    /* Finish linking an admitted allocation so cleanup can find the cluster. */
    if(!fat_write_entry(cluster, FAT32_EOC))
        return HK_ERR_IO;
    if(file->cluster)
    {
        if(!fat_write_entry(file->cluster, cluster))
            return HK_ERR_IO;
    }
    else
    {
        file->first_cluster = cluster;
        if(write_entry(file, 0U, (hk_deadline_t){UINT64_MAX}) != HK_OK)
            return HK_ERR_IO;
    }
    file->cluster = cluster;
    file->sector_index = 0U;
    file->search = (fat_cluster_search_t){0};
    return HK_OK;
}

hk_result_t fat_append_prepare(fat_append_t *file)
{
    if(!hk_fat_mounted())
        return HK_ERR_IO;
    return file->cluster ? HK_OK : append_cluster(file, (hk_deadline_t){UINT64_MAX});
}

hk_result_t fat_append_prefetch(fat_append_t *file)
{
    if(!hk_fat_mounted())
        return HK_ERR_IO;
    if(!file->cluster || file->next_cluster)
        return HK_OK;
    return fat_find_free_step(&file->search, &file->next_cluster);
}

hk_result_t fat_append_flush(fat_append_t *file)
{
    return fat_append_flush_until(file, (hk_deadline_t){UINT64_MAX});
}

hk_result_t fat_append_flush_until(fat_append_t *file, hk_deadline_t deadline)
{
    hk_result_t result = deadline_status(deadline);
    if(result != HK_OK)
        return result;
    if(!file->buffered)
        return HK_OK;
    if(!hk_fat_mounted())
        return HK_ERR_IO;
    if(UINT32_MAX - file->committed < file->buffered)
        return HK_ERR_LIMIT;
    if(!file->cluster || file->sector_index >= fat32_sectors_per_cluster())
    {
        result = append_cluster(file, deadline);
        if(result != HK_OK)
            return result;
    }
    memset(file->sector + file->buffered, 0, SD_BLOCK_SIZE - file->buffered);
    result = sd_card_write_block_until(fat_cluster_lba(file->cluster) + file->sector_index,
                                       file->sector, 0U, deadline.at_us);
    if(result != HK_OK)
        return result;
    file->committed += file->buffered;
    file->sector_index++;
    file->buffered = 0U;
    return HK_OK;
}

hk_result_t fat_append_write(fat_append_t *file, const uint8_t *data,
                             size_t bytes, size_t *accepted)
{
    return fat_append_write_until(file, data, bytes, accepted, (hk_deadline_t){UINT64_MAX});
}

hk_result_t fat_append_write_until(fat_append_t *file, const uint8_t *data,
                                   size_t bytes, size_t *accepted, hk_deadline_t deadline)
{
    *accepted = 0U;
    hk_result_t result = deadline_status(deadline);
    if(result != HK_OK)
        return result;
    size_t take = SD_BLOCK_SIZE - file->buffered;
    if(take > bytes)
        take = bytes;
    if(take)
        memcpy(file->sector + file->buffered, data, take);
    file->buffered += (uint16_t)take;
    *accepted = take;
    return file->buffered == SD_BLOCK_SIZE ? fat_append_flush_until(file, deadline) : HK_OK;
}

hk_result_t fat_append_write_run(fat_append_t *file, uint32_t remaining,
                                 sd_block_source_t source, void *context, size_t *accepted)
{
    return fat_append_write_run_until(file, remaining, source, context, accepted,
                                      (hk_deadline_t){UINT64_MAX});
}

/* Amortize dispatch on a cold FAT. The slice limits when we may start
 * another sector. Each read still carries the original request deadline. */
static hk_result_t append_run_cluster(fat_append_t *file, hk_deadline_t deadline)
{
    if(deadline.at_us == UINT64_MAX)
        return append_cluster(file, deadline);
    uint64_t start;
    hk_result_t result = hk_time_now_us(hk_time_service(), &start);
    if(result != HK_OK)
        return result;
    uint64_t now = start;
    for(unsigned i = 0U; i < FAT_APPEND_SCAN_SECTORS; ++i)
    {
        if(now >= deadline.at_us)
            return HK_ERR_DEADLINE_EXCEEDED;
        if(now - start >= FAT_APPEND_SCAN_SLICE_US)
            break;
        result = append_cluster(file, deadline);
        if(result != HK_PENDING)
            return result;
        result = hk_time_now_us(hk_time_service(), &now);
        if(result != HK_OK)
            return result;
    }
    return HK_PENDING;
}

hk_result_t fat_append_write_run_until(fat_append_t *file, uint32_t remaining,
                                       sd_block_source_t source, void *context, size_t *accepted,
                                       hk_deadline_t deadline)
{
    *accepted = 0U;
    hk_result_t result = deadline_status(deadline);
    if(result != HK_OK)
        return result;
    if(!hk_fat_mounted() || file->buffered || !remaining || !source)
        return HK_ERR_INVALID_STATE;
    if(remaining > UINT32_MAX - file->committed)
        return HK_ERR_LIMIT;
    uint8_t sectors = fat32_sectors_per_cluster();
    if(!sectors)
        return HK_ERR_IO;
    if(!file->cluster || file->sector_index >= sectors)
    {
        result = append_run_cluster(file, deadline);
        if(result != HK_OK)
            return result;
    }
    uint16_t count = sectors - file->sector_index;
    uint32_t needed = 1U + (remaining - 1U) / SD_BLOCK_SIZE;
    if(count > needed)
        count = (uint16_t)needed;
    if(count > FAT_APPEND_RUN_SECTORS)
        count = FAT_APPEND_RUN_SECTORS;
    result = sd_card_write_run_until(fat_cluster_lba(file->cluster) + file->sector_index,
                                     count, source, context, deadline.at_us);
    if(result != HK_OK)
        return result;
    uint32_t bytes = (uint32_t)count * SD_BLOCK_SIZE;
    if(bytes > remaining)
        bytes = remaining;
    file->committed += bytes;
    file->sector_index += count;
    *accepted = bytes;
    return HK_OK;
}

hk_result_t fat_append_publish(fat_append_t *file, const char *ext,
                               const uint8_t *header, size_t header_size)
{
    return fat_append_publish_until(file, ext, header, header_size, (hk_deadline_t){UINT64_MAX});
}

hk_result_t fat_append_publish_until(fat_append_t *file, const char *ext,
                                      const uint8_t *header, size_t header_size,
                                      hk_deadline_t deadline)
{
    hk_result_t result = deadline_status(deadline);
    if(result != HK_OK)
        return result;
    if(!hk_fat_mounted() ||
       header_size > SD_BLOCK_SIZE || header_size > file->committed)
        return HK_ERR_IO;
    if(header_size)
    {
        if(!file->first_cluster || !header)
            return HK_ERR_IO;
        uint32_t lba = fat_cluster_lba(file->first_cluster);
        if(!sd_card_read_block_until(lba, file->sector, deadline.at_us))
        {
            result = deadline_status(deadline);
            return result == HK_OK ? HK_ERR_IO : result;
        }
        memcpy(file->sector, header, header_size);
        result = sd_card_write_block_until(lba, file->sector, 1U, deadline.at_us);
        if(result != HK_OK)
            return result;
    }
    memcpy(file->name + 8U, ext, 3U);
    return write_entry(file, file->committed, deadline);
}

hk_result_t fat_append_discard_empty(fat_append_t *file)
{
    if(!hk_fat_mounted() || file->committed)
        return HK_ERR_IO;
    uint8_t entry[32] = {0xe5U};
    if(!fat_dir_write_slots(&file->slot, entry, 1U))
        return HK_ERR_IO;
    if(file->first_cluster && !fat_free_chain(file->first_cluster))
        return HK_ERR_IO;
    return HK_OK;
}

hk_result_t fat_append_discard_step(fat_append_t *file)
{
    if(!hk_fat_mounted())
        return HK_ERR_IO;
    if(file->slot.cluster)
    {
        const uint8_t entry[32] = {0xe5U};
        if(!fat_dir_write_slots(&file->slot, entry, 1U))
            return HK_ERR_IO;
        file->slot.cluster = 0U;
    }
    uint32_t cluster = file->first_cluster;
    if(cluster < 2U || cluster >= FAT32_EOC)
        return HK_OK;
    uint32_t next;
    if(!fat_read_next_cluster(cluster, &next) || !fat_write_entry(cluster, 0U))
        return HK_ERR_IO;
    file->first_cluster = next;
    return next >= 2U && next < FAT32_EOC ? HK_PENDING : HK_OK;
}
