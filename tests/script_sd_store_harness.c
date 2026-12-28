#include <assert.h>
#include <stdio.h>
#include <string.h>
#include <hackylens/capability/time.h>

#include "../firmware/src/config/fat32_config.h"
#include "../firmware/src/core/hk_binary.h"
#include "../firmware/src/services/camera_photo_encode.h"
#include "../firmware/src/services/camera_data_save.h"
#include "../firmware/src/services/camera_client.h"
#include "../firmware/src/services/resource_cleanup.h"
#include "../firmware/src/services/script_sd_store.h"
#include "../firmware/src/storage/fat32_file.h"
#include "../firmware/src/storage/fat32_allocation.h"
#include "../firmware/src/storage/fat32_volume.h"
#include "../firmware/src/storage/file_path.h"
#include "../firmware/src/storage/internal/fat32_state_private.h"
#include "../firmware/src/storage/sd_card.h"

#define SECTOR_BYTES 512U
#define FAT_SECTOR 1U
#define DATA_SECTOR 2U
#define CLUSTERS 20U

static uint8_t disk[DATA_SECTOR + 4U * CLUSTERS][SECTOR_BYTES];
static uint8_t replacement[sizeof(disk)];
static uint8_t fail_data_write;
static uint8_t fail_fat_read;
static uint8_t fail_fat_write;
static uint16_t last_run_count;
static uint64_t now_us;
static uint64_t last_read_deadline;
static uint64_t last_data_deadline;
static uint64_t last_directory_deadline;
static uint8_t expire_directory_read;
static uint8_t expire_data_write;
static uint64_t expire_fat_read;
static const fat32_mount_info_t geometry = {
    .fat_begin = FAT_SECTOR, .data_begin = DATA_SECTOR, .root_cluster = 2U,
    .sectors_per_fat = 1U, .total_sectors = DATA_SECTOR + CLUSTERS,
    .cluster_count = CLUSTERS, .sectors_per_cluster = 1U, .fat_count = 1U,
};

const hk_time_t *hk_time_service(void) { return NULL; }
hk_result_t hk_time_now_us(const hk_time_t *handle, uint64_t *value)
{
    (void)handle;
    *value = now_us;
    return HK_OK;
}

uint8_t sd_card_read_block(uint32_t lba, uint8_t *data)
{
    assert(lba < sizeof(disk) / SECTOR_BYTES);
    if(!hk_fat_mounted() || (lba == FAT_SECTOR && fail_fat_read))
        return 0U;
    if(lba == FAT_SECTOR && expire_fat_read)
        now_us = expire_fat_read;
    memcpy(data, disk[lba], SECTOR_BYTES);
    return 1U;
}

uint8_t sd_card_read_block_until(uint32_t lba, uint8_t *data, uint64_t deadline_us)
{
    if(deadline_us != UINT64_MAX)
    {
        last_read_deadline = deadline_us;
        if(expire_directory_read && lba >= DATA_SECTOR)
            now_us = deadline_us;
        if(now_us >= deadline_us)
            return 0U;
    }
    return sd_card_read_block(lba, data);
}

uint8_t sd_card_write_block(uint32_t lba, const uint8_t *data)
{
    assert(lba < sizeof(disk) / SECTOR_BYTES);
    if(!hk_fat_mounted() || (lba == FAT_SECTOR && fail_fat_write))
        return 0U;
    memcpy(disk[lba], data, SECTOR_BYTES);
    return 1U;
}

uint8_t sd_card_write_block_fast(uint32_t lba, const uint8_t *data)
{
    return fail_data_write ? 0U : sd_card_write_block(lba, data);
}

hk_result_t sd_card_write_block_until(uint32_t lba, const uint8_t *data,
                                      uint8_t verify, uint64_t deadline_us)
{
    if(deadline_us != UINT64_MAX)
    {
        if(verify)
            last_directory_deadline = deadline_us;
        else
        {
            last_data_deadline = deadline_us;
            if(expire_data_write)
                now_us = deadline_us;
        }
        if(now_us >= deadline_us)
            return HK_ERR_DEADLINE_EXCEEDED;
    }
    uint8_t written = verify ? sd_card_write_block(lba, data) : sd_card_write_block_fast(lba, data);
    return written ? HK_OK : HK_ERR_IO;
}

static uint8_t expire_second_sector;
hk_result_t sd_card_write_run_until(uint32_t lba, uint16_t count,
                                    sd_block_source_t source, void *context, uint64_t deadline)
{
    last_run_count = count;
    for(uint16_t i = 0U; i < count; i++)
    {
        if(i == 1U && expire_second_sector)
            now_us = deadline;
        hk_result_t result = sd_card_write_block_until(lba + i, source(context, i), 0U, deadline);
        if(result != HK_OK)
            return result;
    }
    return HK_OK;
}

uint8_t file_mount_if_needed(void) { return hk_fat_mounted(); }

static void mount_blank(void)
{
    memset(disk, 0, sizeof(disk));
    wr32(disk[FAT_SECTOR] + 2U * 4U, FAT32_EOC);
    fat32_set_mounted(&geometry);
}

static void test_volume_usage(void)
{
    fat32_mount_info_t two_sectors = geometry;
    two_sectors.sectors_per_fat = 2U;
    two_sectors.data_begin = FAT_SECTOR + 2U;
    two_sectors.cluster_count = 129U;
    two_sectors.sectors_per_cluster = 64U;
    two_sectors.total_sectors = two_sectors.data_begin + 129U * 64U;
    memset(disk, 0, sizeof(disk));
    wr32(disk[FAT_SECTOR], FAT32_EOC); /* Reserved entries are outside capacity. */
    wr32(disk[FAT_SECTOR] + 8U, FAT32_EOC);
    wr32(disk[FAT_SECTOR] + 12U, 0xa0000000U); /* Only the low 28 bits count. */
    wr32(disk[FAT_SECTOR + 1U] + 12U, FAT32_EOC); /* Past the last cluster. */
    fat32_set_mounted(&two_sectors);
    fat32_usage_t usage = fat32_usage();
    assert(usage.status == FAT32_USAGE_SCANNING && usage.total_bytes == 129U * 32768U);
    assert(fat32_usage_scan_step());
    assert(fat32_usage().progress == 97U && fat32_usage().used_bytes == 0U);
    assert(fat_write_entry(3U, FAT32_EOC)); /* Already counted sector. */
    assert(fat_write_entry(128U, FAT32_EOC)); /* Sector still to scan. */
    fail_fat_read = 1U;
    assert(!fat32_usage_scan_step() && fat32_usage().status == FAT32_USAGE_READY);
    fail_fat_read = 0U;
    assert(fat32_usage().used_bytes == 3U * 32768U);
    assert(fat_write_entry(128U, 0U) && fat32_usage().used_bytes == 2U * 32768U);
    uint32_t first = 0U;
    assert(fat_alloc_chain(4U, &first) && fat32_usage().used_bytes == 6U * 32768U);
    assert(fat_free_chain(first) && fat32_usage().used_bytes == 2U * 32768U);

    fail_fat_write = 1U;
    assert(!fat_write_entry(3U, 0U) && fat32_usage().status == FAT32_USAGE_SCANNING);
    fail_fat_write = 0U;
    fail_fat_read = 1U;
    assert(!fat32_usage_scan_step() && fat32_usage().status == FAT32_USAGE_ERROR);
    fail_fat_read = 0U;
    fat32_usage_retry();
    assert(fat32_usage_scan_step());
    assert(!fat32_usage_scan_step() && fat32_usage().used_bytes == 2U * 32768U);
    fat32_mark_removed();
    assert(fat32_usage().status == FAT32_USAGE_UNAVAILABLE);
    mount_blank();
    assert(!fat32_usage_scan_step());
    assert(fat32_usage().used_bytes == SECTOR_BYTES);
}

static const char s_owner;
static const char s_other_owner;

static script_sd_result_t begin(const char *name, uint8_t bmp)
{
    for(unsigned retry = 0; retry < 10U; retry++)
    {
        script_sd_result_t result = script_sd_begin(&s_owner, name, strlen(name), bmp);
        if(result != SCRIPT_SD_PENDING)
            return result;
    }
    assert(0 && "directory preparation did not finish");
    return SCRIPT_SD_IO;
}

static script_sd_result_t write_all(const uint8_t *data, size_t size)
{
    for(unsigned retry = 0; retry < 100U && size; retry++)
    {
        size_t accepted;
        size_t count = size < 193U ? size : 193U;
        script_sd_result_t result = script_sd_write(&s_owner, data, count, &accepted);
        assert(accepted <= count);
        if(result != SCRIPT_SD_OK && result != SCRIPT_SD_PENDING)
            return result;
        data += accepted;
        size -= accepted;
    }
    assert(!size);
    return SCRIPT_SD_OK;
}

static void finish(void)
{
    script_sd_result_t result;
    do
        result = script_sd_finish(&s_owner);
    while(result == SCRIPT_SD_PENDING);
    assert(result == SCRIPT_SD_OK);
}

static uint8_t allocated(void)
{
    uint8_t count = 0U;
    for(uint32_t cluster = 2U; cluster < CLUSTERS + 2U; cluster++)
        count += rd32(disk[FAT_SECTOR] + cluster * 4U) != 0U;
    return count;
}

hk_result_t camera_client_get(const void *owner, uint32_t lease_id, camera_preview_frame_t *frame)
{
    static uint16_t pixels[16U * 16U];
    assert(owner == &s_owner && lease_id == 42U);
    *frame = (camera_preview_frame_t){.pixels = pixels, .width = 16U, .height = 16U};
    return HK_OK;
}

static void test_camera_deadlines(void)
{
    const char name[] = "LIMIT.BMP";
    fat_file_entry_t entry;
    const uint8_t baseline = allocated();
    for(unsigned trial = 0U; trial < 3U; trial++)
    {
        script_sd_result_t result;
        do
            result = camera_data_save_begin(&s_owner, 42U, name, sizeof(name) - 1U);
        while(result == SCRIPT_SD_PENDING);
        assert(result == SCRIPT_SD_OK && camera_data_save_holds(&s_owner, 42U));
        expire_second_sector = trial == 0U;
        last_directory_deadline = 0U;
        uint64_t deadline = now_us + 100U;
        result = camera_data_save_step_until(&s_owner, (hk_deadline_t){deadline});
        assert(last_read_deadline == deadline);
        assert(last_run_count == 2U && last_data_deadline == deadline);
        if(trial != 0U)
        {
            assert(result == SCRIPT_SD_PENDING);
            deadline += 50U;
            expire_directory_read = trial == 1U;
            result = camera_data_save_step_until(&s_owner, (hk_deadline_t){deadline});
            assert(last_read_deadline == deadline);
            expire_directory_read = 0U;
        }
        assert(!camera_data_save_holds(&s_owner, 42U));
        if(trial < 2U)
        {
            assert(result == SCRIPT_SD_TIMEOUT && !last_directory_deadline);
            resource_cleanup_poll();
            assert(allocated() == baseline);
            assert(file_path_find("/PYDATA/LIMIT.BMP", &entry) == FILE_PATH_NOT_FOUND);
        }
        else
        {
            assert(result == SCRIPT_SD_OK && last_directory_deadline == deadline);
            assert(file_path_find("/PYDATA/LIMIT.BMP", &entry) == FILE_PATH_OK && entry.size == 822U);
        }
        assert(file_path_find("/PYDATA/LIMIT.TMP", &entry) == FILE_PATH_NOT_FOUND);
    }
}

static void test_write_deadline(const uint8_t *data)
{
    fat_file_entry_t entry;
    size_t accepted;
    uint8_t baseline = allocated();

    assert(begin("LATE.BIN", 0U) == SCRIPT_SD_OK);
    assert(script_sd_write_until(&s_owner, data, 1U, &accepted, (hk_deadline_t){0U}) == SCRIPT_SD_TIMEOUT);
    assert(!accepted && !last_data_deadline);
    resource_cleanup_poll();
    assert(file_path_find("/PYDATA/LATE.TMP", &entry) == FILE_PATH_NOT_FOUND);
    assert(allocated() == baseline);

    assert(begin("LATE.BIN", 0U) == SCRIPT_SD_OK);
    expire_fat_read = 10U;
    assert(script_sd_write_until(&s_owner, data, SECTOR_BYTES, &accepted, (hk_deadline_t){10U}) == SCRIPT_SD_TIMEOUT);
    assert(!accepted && !last_data_deadline && allocated() == baseline);
    expire_fat_read = 0U;
    resource_cleanup_poll();

    assert(begin("LATE.BIN", 0U) == SCRIPT_SD_OK);
    expire_data_write = 1U;
    assert(script_sd_write_until(&s_owner, data, SECTOR_BYTES, &accepted, (hk_deadline_t){20U}) == SCRIPT_SD_TIMEOUT);
    assert(!accepted && last_data_deadline == 20U);
    expire_data_write = 0U;
    resource_cleanup_poll();
    assert(file_path_find("/PYDATA/LATE.TMP", &entry) == FILE_PATH_NOT_FOUND);
    assert(allocated() == baseline);

    assert(begin("LATE.BIN", 0U) == SCRIPT_SD_OK);
    assert(script_sd_write_until(&s_owner, data, 1U, &accepted, (hk_deadline_t){30U}) == SCRIPT_SD_OK);
    assert(accepted == 1U && last_data_deadline == 20U);
    expire_directory_read = 1U;
    assert(script_sd_finish_until(&s_owner, (hk_deadline_t){40U}) == SCRIPT_SD_TIMEOUT);
    assert(last_data_deadline == 40U && last_read_deadline == 40U && !last_directory_deadline);
    expire_directory_read = 0U;
    resource_cleanup_poll();
    assert(file_path_find("/PYDATA/LATE.TMP", &entry) == FILE_PATH_NOT_FOUND);
    assert(file_path_find("/PYDATA/LATE.BIN", &entry) == FILE_PATH_NOT_FOUND);
    assert(allocated() == baseline);
    assert(file_path_find("/PYDATA/DATA.BIN", &entry) == FILE_PATH_OK);

    assert(begin("ONTIME.BIN", 0U) == SCRIPT_SD_OK);
    assert(script_sd_write_until(&s_owner, data, SECTOR_BYTES, &accepted, (hk_deadline_t){50U}) == SCRIPT_SD_OK);
    assert(accepted == SECTOR_BYTES && last_data_deadline == 50U);
    assert(script_sd_finish_until(&s_owner, (hk_deadline_t){60U}) == SCRIPT_SD_OK);
    assert(last_read_deadline == 60U && last_directory_deadline == 60U);
    assert(file_path_find("/PYDATA/ONTIME.BIN", &entry) == FILE_PATH_OK && entry.size == SECTOR_BYTES);
}

static uint16_t photo_pixel(void *context, uint32_t x, uint32_t y)
{
    const uint16_t *pixels = context;
    return pixels[y * 3U + x];
}

static const uint8_t *source_sector(void *context, uint16_t index)
{
    const uint8_t *data = context;
    return data + (uint32_t)index * SECTOR_BYTES;
}

int main(void)
{
    fat_file_entry_t entry;
    uint8_t payload[1407];
    uint8_t readback[sizeof(payload)];
    for(size_t i = 0; i < sizeof(payload); i++)
        payload[i] = (uint8_t)(i * 29U);

    assert(begin("DATA.BIN", 0U) == SCRIPT_SD_NO_MEDIA);
    mount_blank();
    const char *invalid[] = {"../A.BIN", "/A.BIN", "A\\B.BIN", "A..BIN", "A.TMP", "LONGNAME9.BIN"};
    for(size_t i = 0; i < sizeof(invalid) / sizeof(invalid[0]); i++)
        assert(begin(invalid[i], 0U) == SCRIPT_SD_INVALID_NAME);
    assert(script_sd_begin(&s_owner, "A\0.BIN", 6U, 0U) == SCRIPT_SD_INVALID_NAME);
    assert(begin("BAD.RAW", 1U) == SCRIPT_SD_INVALID_NAME);
    assert(allocated() == 1U);

    assert(begin("data.bin", 0U) == SCRIPT_SD_OK);
    assert(script_sd_begin(&s_other_owner, "OTHER.BIN", 9U, 0U) == SCRIPT_SD_BUSY);
    size_t other_written = 5U;
    assert(script_sd_write(&s_other_owner, payload, 10U, &other_written) == SCRIPT_SD_BUSY);
    assert(other_written == 0U && script_sd_finish(&s_other_owner) == SCRIPT_SD_BUSY);
    script_sd_abort(&s_other_owner);
    assert(write_all(payload, sizeof(payload)) == SCRIPT_SD_OK);
    assert(file_path_find("/PYDATA/DATA.BIN", &entry) == FILE_PATH_NOT_FOUND);
    assert(file_path_find("/PYDATA/DATA.TMP", &entry) == FILE_PATH_OK);
    finish();
    assert(file_path_find("/PYDATA/DATA.TMP", &entry) == FILE_PATH_NOT_FOUND);
    assert(file_path_find("/PYDATA/DATA.BIN", &entry) == FILE_PATH_OK);
    assert(entry.size == sizeof(payload));
    assert(fat_file_read_at(&entry, 0U, readback, sizeof(readback)));
    assert(memcmp(readback, payload, sizeof(payload)) == 0);
    assert(begin("DATA.BIN", 0U) == SCRIPT_SD_EXISTS);
    assert(file_path_find("/DATA.BIN", &entry) == FILE_PATH_NOT_FOUND);

    assert(begin("EMPTY.X", 0U) == SCRIPT_SD_OK);
    finish();
    assert(file_path_find("/PYDATA/EMPTY.X", &entry) == FILE_PATH_OK);
    assert(entry.size == 0U && entry.cluster == 0U);

    uint16_t pixels[] = {0xf800, 0x07e0, 0x001f, 0xffff, 0x0000, 0xffe0};
    photo_source_t source = {PHOTO_FORMAT_BMP24, 3U, 2U, photo_pixel, pixels};
    photo_encoder_t encoder;
    uint32_t size = photo_encode_begin(&encoder, &source);
    assert(size == 78U && begin("CAM.BMP", 1U) == SCRIPT_SD_OK);
    for(uint32_t offset = 0U; offset < size; offset += 13U)
    {
        uint8_t bytes[13];
        uint16_t count = size - offset < sizeof(bytes) ? size - offset : sizeof(bytes);
        photo_encode_fill_file_bytes(&encoder, offset, bytes, count);
        assert(write_all(bytes, count) == SCRIPT_SD_OK);
    }
    finish();
    assert(file_path_find("/PYDATA/CAM.BMP", &entry) == FILE_PATH_OK);
    assert(entry.size == size && fat_file_read_at(&entry, 0U, readback, size));
    assert(memcmp(readback, "BM", 2U) == 0 && rd32(readback + 2U) == size);
    assert(rd32(readback + 18U) == 3U && rd32(readback + 22U) == 2U);
    assert(memcmp(readback + 54U, "\xff\xff\xff\0\0\0\0\xff\xff\0\0\0", 12U) == 0);
    assert(memcmp(readback + 66U, "\0\0\xff\0\xff\0\xff\0\0\0\0\0", 12U) == 0);

    test_write_deadline(payload);
    uint8_t baseline = allocated();
    assert(begin("STOP.BIN", 0U) == SCRIPT_SD_OK);
    assert(write_all(payload, sizeof(payload)) == SCRIPT_SD_OK);
    script_sd_abort(&s_owner);
    resource_cleanup_poll();
    assert(file_path_find("/PYDATA/STOP.TMP", &entry) == FILE_PATH_NOT_FOUND);
    assert(file_path_find("/PYDATA/STOP.BIN", &entry) == FILE_PATH_NOT_FOUND);
    for(unsigned i = 0U; i < 4U; i++)
        resource_cleanup_poll();
    assert(allocated() == baseline);
    assert(begin("STOP.BIN", 0U) == SCRIPT_SD_OK);
    fail_data_write = 1U;
    assert(write_all(payload, sizeof(payload)) == SCRIPT_SD_IO);
    fail_data_write = 0U;
    resource_cleanup_poll();
    assert(file_path_find("/PYDATA/STOP.BIN", &entry) == FILE_PATH_NOT_FOUND);
    assert(allocated() == baseline);

    for(uint32_t cluster = 2U; cluster < CLUSTERS + 2U; cluster++)
        if(rd32(disk[FAT_SECTOR] + cluster * 4U) == 0U)
            wr32(disk[FAT_SECTOR] + cluster * 4U, FAT32_EOC);
    assert(begin("FULL.BIN", 0U) == SCRIPT_SD_OK);
    assert(write_all(payload, sizeof(payload)) == SCRIPT_SD_FULL);
    resource_cleanup_poll();
    assert(file_path_find("/PYDATA/FULL.TMP", &entry) == FILE_PATH_NOT_FOUND);

    mount_blank();
    assert(begin("CARD.BIN", 0U) == SCRIPT_SD_OK);
    assert(write_all(payload, sizeof(payload)) == SCRIPT_SD_OK);
    fat32_mark_removed();
    mount_blank();
    memcpy(replacement, disk, sizeof(disk));
    assert(script_sd_finish(&s_owner) == SCRIPT_SD_NO_MEDIA);
    resource_cleanup_poll();
    assert(memcmp(replacement, disk, sizeof(disk)) == 0);

    fat32_mount_info_t larger_clusters = geometry;
    larger_clusters.sectors_per_cluster = 4U;
    larger_clusters.total_sectors = DATA_SECTOR + 4U * CLUSTERS;
    fat32_set_mounted(&larger_clusters);
    uint8_t padded[3U * SECTOR_BYTES] = {0};
    memcpy(padded, payload, sizeof(payload));
    assert(begin("RUN.BIN", 0U) == SCRIPT_SD_OK);
    size_t accepted;
    assert(script_sd_write_run(&s_owner, sizeof(payload), source_sector, padded, &accepted) == SCRIPT_SD_OK);
    assert(last_run_count == 3U && accepted == sizeof(payload));
    finish();
    assert(file_path_find("/PYDATA/RUN.BIN", &entry) == FILE_PATH_OK);
    assert(entry.size == sizeof(payload) && fat_file_read_at(&entry, 0U, readback, entry.size));
    assert(memcmp(readback, payload, sizeof(payload)) == 0);
    test_camera_deadlines();
    test_volume_usage();
    puts("SCRIPT_SD_STORE_OK");
    return 0;
}
