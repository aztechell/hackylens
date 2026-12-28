#include <assert.h>
#include <stdio.h>
#include <string.h>

#include <hackylens/capability/time.h>

#include "file_browser_state.h"
#include "file_dir.h"
#include "file_dir_scan.h"
#include "fat32_allocation.h"
#include "hk_binary.h"
#include "internal/fat32_state_private.h"
#include "sd_card.h"

static uint8_t disk[4][512];
static uint8_t scratch[512];
static uint8_t fail_fat_read;
static uint8_t allow_writes;
static unsigned writes;
static unsigned browser_reads;
static unsigned browser_read_limit;
static uint8_t fake_sparse;
static uint64_t clock_us;
static uint64_t read_cost_us;
static uint64_t expected_deadline;
static unsigned timed_directory_reads;
static unsigned timed_fat_reads;
static int fail_write_lba = -1;
static fat32_geometry_t geometry = {
    .fat_begin = 0U, .data_begin = 1U, .cluster_count = 2U, .sectors_per_cluster = 1U,
};

const fat32_geometry_t *fat32_geometry(void) { return &geometry; }
uint8_t *fat32_sector_scratch(void) { return scratch; }
uint8_t fat32_sectors_per_cluster(void) { return geometry.sectors_per_cluster; }
void fat32_set_alloc_hint(uint32_t cluster) { geometry.alloc_hint = cluster; }
void fat32_usage_invalidate(void) {}
void fat32_usage_note_entry(uint32_t cluster, uint32_t old_value, uint32_t new_value)
{
    (void)cluster;
    (void)old_value;
    (void)new_value;
}

const hk_time_t *hk_time_service(void) { return NULL; }

hk_result_t hk_time_now_us(const hk_time_t *time, uint64_t *value)
{
    (void)time;
    *value = clock_us;
    return HK_OK;
}

hk_result_t hk_time_deadline_after_us(
    const hk_time_t *time, uint64_t duration_us, hk_deadline_t *deadline)
{
    (void)time;
    deadline->at_us = clock_us + duration_us;
    return HK_OK;
}

uint8_t sd_card_read_block(uint32_t lba, uint8_t *dst)
{
    browser_reads++;
    clock_us += read_cost_us;
    /* Stop the simulated card eventually if the browser fails to bound its work. */
    if(browser_read_limit && browser_reads > browser_read_limit)
        return 0U;
    if(fake_sparse)
    {
        if(lba < geometry.data_begin)
        {
            for(unsigned index = 0; index < 128U; ++index)
                wr32(dst + index * 4U, lba * 128U + index + 1U);
        }
        else
            memset(dst, 0xe5, 512U);
        return 1U;
    }
    assert(lba < 4U);
    if(!lba && fail_fat_read)
        return 0U;
    memcpy(dst, disk[lba], sizeof(disk[0]));
    return 1U;
}

uint8_t sd_card_read_block_until(uint32_t lba, uint8_t *dst, uint64_t deadline_us)
{
    if(expected_deadline)
    {
        assert(deadline_us == expected_deadline);
        if(lba == geometry.fat_begin)
            timed_fat_reads++;
        else
            timed_directory_reads++;
    }
    return clock_us < deadline_us && sd_card_read_block(lba, dst);
}

uint8_t sd_card_write_block(uint32_t lba, const uint8_t *src)
{
    assert(lba < 4U && allow_writes && "directory scan must not write");
    if((int)lba == fail_write_lba)
    {
        fail_write_lba = -1;
        return 0U;
    }
    memcpy(disk[lba], src, sizeof(disk[0]));
    writes++;
    return 1U;
}

static uint8_t *fat_entry(unsigned copy, uint32_t cluster)
{
    return disk[copy * 2U + cluster / 128U] + (cluster % 128U) * 4U;
}

static void test_cancelled_search(void)
{
    fat_cluster_search_t search = {0};
    uint32_t cluster = 0U;
    geometry = (fat32_geometry_t){
        .fat_count = 2U, .sectors_per_fat = 2U, .cluster_count = 254U, .alloc_hint = 2U,
    };
    memset(disk, 0, sizeof(disk));
    for(uint32_t i = 2U; i < 128U; ++i)
        wr32(fat_entry(0U, i), 0x0fffffffU);

    fail_fat_read = 1U;
    assert(fat_find_free_step(&search, &cluster) == HK_ERR_IO);
    assert(geometry.alloc_hint == 2U && search.remaining == 254U);
    fail_fat_read = 0U;
    assert(fat_find_free_step(&search, &cluster) == HK_PENDING);
    assert(geometry.alloc_hint == 128U && search.remaining == 128U);
    /* The first writer goes away. Only the RAM hint survives. */
    search = (fat_cluster_search_t){0};
    assert(fat_find_free_step(&search, &cluster) == HK_OK && cluster == 128U);

    memset(disk, 0xff, sizeof(disk));
    geometry.alloc_hint = 250U;
    search = (fat_cluster_search_t){0};
    assert(fat_find_free_step(&search, &cluster) == HK_PENDING);
    assert(geometry.alloc_hint == 2U && search.remaining == 248U);
    /* An intervening writer supplied its own hint. */
    geometry.alloc_hint = 241U;
    assert(fat_find_free_step(&search, &cluster) == HK_PENDING);
    assert(geometry.alloc_hint == 241U);
    assert(fat_find_free_step(&search, &cluster) == HK_ERR_LIMIT);
    assert(search.remaining == 0U && geometry.alloc_hint == 241U);
    wr32(fat_entry(0U, 2U), 0U);
    search = (fat_cluster_search_t){0};
    assert(fat_find_free_step(&search, &cluster) == HK_PENDING);
    search = (fat_cluster_search_t){0};
    assert(fat_find_free_step(&search, &cluster) == HK_OK && cluster == 2U);
    assert(!writes);
}

static void test_allocation(void)
{
    uint32_t first;
    geometry = (fat32_geometry_t){
        .fat_count = 2U, .sectors_per_fat = 2U, .cluster_count = 254U, .alloc_hint = 120U,
    };
    memset(disk, 0, sizeof(disk));
    allow_writes = 1U;
    for(unsigned copy = 0U; copy < 2U; copy++)
        wr32(fat_entry(copy, 127U), 0xa0000000U);
    assert(fat_alloc_chain(16U, &first) && first == 120U);
    assert(writes == 4U && geometry.alloc_hint == 136U);
    for(unsigned copy = 0U; copy < 2U; copy++)
    {
        for(uint32_t cluster = 120U; cluster < 135U; cluster++)
            assert((rd32(fat_entry(copy, cluster)) & 0x0fffffffU) == cluster + 1U);
        assert(rd32(fat_entry(copy, 127U)) == 0xa0000080U);
        assert(rd32(fat_entry(copy, 135U)) >= 0x0ffffff8U);
        assert(!rd32(fat_entry(copy, 119U)) && !rd32(fat_entry(copy, 136U)));
        wr32(fat_entry(copy, 137U), 0x0fffffffU);
    }
    assert(fat_alloc_chain(2U, &first) && first == 136U);
    assert(rd32(fat_entry(0U, 136U)) == 138U);
    assert(rd32(fat_entry(1U, 137U)) == 0x0fffffffU);

    fail_write_lba = 3;
    assert(!fat_alloc_chain(2U, &first));
    for(unsigned copy = 0U; copy < 2U; copy++)
        assert(!rd32(fat_entry(copy, 139U)) && !rd32(fat_entry(copy, 140U)));
}

static uint8_t visit(const fat_file_entry_t *entry, const uint8_t short_name[11], void *context)
{
    assert(strcmp(entry->name, "REC00001.WAV") == 0);
    assert(memcmp(short_name, "REC00001WAV", 11U) == 0);
    ++*(unsigned *)context;
    return 0U;
}

static void test_browser(void)
{
    unsigned cycle_reads;
    unsigned capped_reads;
    unsigned expired_reads;
    uint8_t cycle_ok;
    uint8_t capped_ok;
    uint8_t expired_ok;
    uint8_t fat_error_ok;
    unsigned retained;

    expected_deadline = clock_us + 500000U;
    assert(files_load_dir(2U) && files_count() == 1U);
    assert(strcmp(files_entry_at(0U)->name, "REC00001.WAV") == 0);
    assert(files_entry_at(0U)->dir_ordinal == 16U);
    assert(timed_directory_reads == 2U && timed_fat_reads == 1U);
    printf("files_deadline value=%llu directory=%u fat=%u\n",
           (unsigned long long)expected_deadline, timed_directory_reads, timed_fat_reads);
    expected_deadline = 0U;

    memset(disk[1], 0xe5, sizeof(disk[1]));
    memcpy(disk[1], "FIRST   WAV", 11U);
    disk[1][11] = 0U;
    fail_fat_read = 1U;
    fat_error_ok = files_load_dir(2U);
    retained = files_count();
    fail_fat_read = 0U;

    browser_reads = 0U;
    browser_read_limit = 8U;
    memset(disk[1], 0xe5, sizeof(disk[1]));
    wr32(disk[0] + 8U, 2U);
    cycle_ok = files_load_dir(2U);
    cycle_reads = browser_reads;

    geometry.data_begin = 16U;
    geometry.cluster_count = 512U;
    fake_sparse = 1U;
    browser_read_limit = 160U;
    browser_reads = 0U;
    capped_ok = files_load_dir(2U);
    capped_reads = browser_reads;

    browser_reads = 0U;
    read_cost_us = 250000U;
    expired_ok = files_load_dir(2U);
    expired_reads = browser_reads;
    fake_sparse = 0U;
    browser_read_limit = 0U;
    read_cost_us = 0U;

    printf("browser cycle=%u/%u cap=%u/%u deadline=%u/%u fat=%u/%u\n",
           cycle_ok, cycle_reads, capped_ok, capped_reads,
           expired_ok, expired_reads, fat_error_ok, retained);
    fflush(stdout);
    assert(!cycle_ok && cycle_reads == 2U);
    assert(!capped_ok && capped_reads == 128U);
    assert(!expired_ok && expired_reads == 2U);
    assert(!fat_error_ok && retained == 0U);
}

int main(void)
{
    unsigned visits = 0;
    memset(disk[1], 0xe5, sizeof(disk[1]));
    memcpy(disk[2], "REC00001WAV", 11U);
    wr32(disk[0] + 8U, 3U);
    assert(file_dir_scan(2U, visit, &visits) && visits == 1U);
    test_browser();
    geometry = (fat32_geometry_t){
        .fat_begin = 0U, .data_begin = 1U, .cluster_count = 2U, .sectors_per_cluster = 1U,
    };
    memset(disk[1], 0xe5, sizeof(disk[1]));

    fail_fat_read = 1U;
    visits = 0U;
    assert(!file_dir_scan(2U, visit, &visits) && visits == 0U);
    fail_fat_read = 0U;

    wr32(disk[0] + 8U, 4U);
    assert(!file_dir_scan(2U, NULL, NULL));
    wr32(disk[0] + 8U, 2U);
    assert(!file_dir_scan(2U, NULL, NULL));
    wr32(disk[0] + 8U, 0x0fffffffU);
    assert(file_dir_scan(2U, visit, &visits) && visits == 0U);
    test_cancelled_search();
    test_allocation();
    return 0;
}
