/* Appended only to the RAM diagnostic's script_sd_store.c. */
#include "../storage/file_path.h"
#include "../storage/fat32_file.h"
#include "../storage/fat32_stream.h"
#include "../storage/internal/fat32_state_private.h"
#include "camera_photo_format.h"
#include "hal_time.h"

#define QSD_BYTES (54U + QSD_WIDTH * QSD_HEIGHT * 3U)
/* The probe requires at least two 512-byte sectors per cluster. */
#define QSD_MAX_CLUSTERS ((QSD_BYTES + 1023U) / 1024U)

static struct {
    unsigned mode, payloads, commands, stops, committed, owned, cleanup, published, timed_out;
    uint32_t cluster, first_scan, last_scan, scans, gaps, generation;
    uint32_t groups, in_group, largest_group, longest_group_us;
    uint64_t group_start;
    uint64_t first, last, run, publish, fired;
    uint64_t started[4], elapsed[4];
    uint32_t chain[QSD_MAX_CLUSTERS], clusters, released, total_scans;
    unsigned writing, invalid_chain;
} sd_trial;

#define QSD_FILE "/PYDATA/Q3SDTEST.BMP"
#define QSD_TEMP "/PYDATA/Q3SDTEST.TMP"

/* Active call times only. Do not charge the intervening interpreter and
   dispatcher work to the FAT search, or the later BMP verification to saving. */
void qsd_time(unsigned phase, unsigned enter)
{
    if(!sd_trial.mode || phase >= 4U)
        return;
    uint64_t now = hal_time_us();
    if(phase == 1U)
        sd_trial.writing = enter;
    if(enter)
        sd_trial.started[phase] = now;
    else
        sd_trial.elapsed[phase] += now - sd_trial.started[phase];
}

/* Observe successful FAT sector reads. No synthetic delays, preallocation or
   changes to the allocator's state occur in this hook. */
void qsd_scan(uint32_t cluster, uint64_t deadline)
{
    if(!sd_trial.mode || s_writer.state != WRITER_OPEN || strcmp(s_writer.base, "Q3SDTEST"))
        return;
    if(deadline != sd_trial.last || !deadline)
        sd_trial.gaps++;
    sd_trial.total_scans++;
    /* SCAN and GROUPS describe the initial search. Later allocations
       legitimately revisit the same FAT sector at a different offset. */
    if(s_writer.file.first_cluster)
        return;
    if(!sd_trial.scans)
        sd_trial.first_scan = cluster;
    else if(cluster != ((sd_trial.last_scan / 128U) + 1U) * 128U)
        sd_trial.gaps++;
    sd_trial.last_scan = cluster;
    sd_trial.scans++;
    if(!sd_trial.in_group++)
        sd_trial.groups++;
    if(sd_trial.in_group > sd_trial.largest_group)
        sd_trial.largest_group = sd_trial.in_group;
    uint32_t elapsed = (uint32_t)(hal_time_us() - sd_trial.group_start);
    if(elapsed > sd_trial.longest_group_us)
        sd_trial.longest_group_us = elapsed;
}

static void qsd_wait(uint64_t until)
{
    /* Bound the stimulus even on a stalled test clock or a missing deadline. */
    uint64_t now = hal_time_us();
    if(until <= now || until - now > 2100000ULL)
        return;
    for(uint32_t n = 0; n < 50000000U && hal_time_us() < until; ++n)
        ;
}

void qsd_step(uint64_t deadline)
{
    if(!sd_trial.mode)
        return;
    if(!sd_trial.first)
        sd_trial.first = deadline;
    sd_trial.last = deadline;
    sd_trial.group_start = hal_time_us();
    sd_trial.in_group = 0U;
}

void qsd_run(uint64_t deadline)
{
    if(!sd_trial.mode)
        return;
    sd_trial.run = deadline;
    if(sd_trial.mode == 1U && deadline > 30000U)
        qsd_wait(deadline - 30000U);
}

void qsd_after_encode(unsigned index, uint64_t deadline)
{
    if(sd_trial.mode == 1U && index == 1U)
    {
        qsd_wait(deadline);
        sd_trial.fired = hal_time_us();
    }
}

void qsd_payload(void) { if(sd_trial.writing) sd_trial.payloads++; }
void qsd_cmd25(void) { if(sd_trial.mode) sd_trial.commands++; }
void qsd_stopped(uint8_t ok) { if(sd_trial.mode && ok) sd_trial.stops++; }

void qsd_directory(const uint8_t *entry, uint64_t deadline)
{
    if(!sd_trial.mode || memcmp(entry, "Q3SDTESTBMP", 11U))
        return;
    sd_trial.publish = deadline;
    if(sd_trial.mode == 2U)
    {
        qsd_wait(deadline);
        sd_trial.fired = hal_time_us();
    }
}

void qsd_cmd24(void)
{
    if(sd_trial.mode && sd_trial.publish && s_writer.state == WRITER_OPEN)
        sd_trial.committed++;
}

void qsd_observe(script_sd_result_t result)
{
    if(!sd_trial.mode || strcmp(s_writer.base, "Q3SDTEST") ||
       !str_eq_ci(s_writer.extension, "BMP"))
        return;
    if(s_writer.file.first_cluster)
        sd_trial.cluster = s_writer.file.first_cluster;
    uint32_t current = s_writer.file.cluster;
    if(current && (!sd_trial.clusters || sd_trial.chain[sd_trial.clusters - 1U] != current))
    {
        if(sd_trial.clusters == QSD_MAX_CLUSTERS)
            sd_trial.invalid_chain = 1U;
        else
            sd_trial.chain[sd_trial.clusters++] = current;
    }
    if(result == SCRIPT_SD_TIMEOUT)
        sd_trial.timed_out++;
    if(result == SCRIPT_SD_OK && s_writer.state == WRITER_IDLE && sd_trial.cluster)
        sd_trial.owned = 1U;
}

static uint8_t qsd_pattern(const fat_file_entry_t *entry)
{
    static uint8_t bytes[512U];
    uint8_t header[PHOTO_BMP_HEADER_SIZE];
    fat_stream_t stream;
    if(entry->size != QSD_BYTES || !fat_stream_open(&stream, entry, 0U) ||
       photo_make_bmp_header(header, QSD_WIDTH, QSD_HEIGHT, 3U) != sizeof(header))
        return 0U;
    for(uint32_t offset = 0U; offset < QSD_BYTES; offset += sizeof(bytes))
    {
        uint32_t count = QSD_BYTES - offset;
        if(count > sizeof(bytes))
            count = sizeof(bytes);
        if(!fat_stream_read(&stream, bytes, count))
            return 0U;
        for(uint32_t i = 0U; i < count; ++i)
        {
            uint32_t pos = offset + i;
            uint8_t expected = pos < sizeof(header) ? header[pos] : ((pos - sizeof(header)) % 3U == 2U ? 255U : 0U);
            if(bytes[i] != expected)
                return 0U;
        }
    }
    return 1U;
}

/* Only release the exact chain observed while writing this test file. */
static uint8_t qsd_chain_matches(void)
{
    uint32_t size = (uint32_t)fat32_sectors_per_cluster() * 512U;
    if(!size || sd_trial.invalid_chain || sd_trial.clusters != (QSD_BYTES + size - 1U) / size ||
       sd_trial.chain[0] != sd_trial.cluster || s_writer.file.committed != QSD_BYTES)
        return 0U;
    for(uint32_t i = 0U; i < sd_trial.clusters; ++i)
    {
        uint32_t next;
        if(!fat_read_next_cluster(sd_trial.chain[i], &next) ||
           (i + 1U == sd_trial.clusters ? next < FAT32_EOC : next != sd_trial.chain[i + 1U]))
            return 0U;
    }
    return 1U;
}

static uint8_t qsd_discard(void)
{
    for(uint32_t i = 0U; i < sd_trial.clusters; ++i)
    {
        uint32_t next;
        if(!same_media() || s_writer.file.first_cluster != sd_trial.chain[i] ||
           fat_append_discard_step(&s_writer.file) != (i + 1U == sd_trial.clusters ? HK_OK : HK_PENDING) ||
           !fat_read_next_cluster(sd_trial.chain[i], &next) || next)
            return 0U;
        sd_trial.released++;
    }
    return 1U;
}

void qsd_command(unsigned mode)
{
    fat_file_entry_t entry;
    if(mode)
    {
        if(s_writer.state != WRITER_IDLE || !file_mount_if_needed() ||
           fat32_sectors_per_cluster() < 2U ||
           file_path_find(QSD_FILE, &entry) != FILE_PATH_NOT_FOUND ||
           file_path_find(QSD_TEMP, &entry) != FILE_PATH_NOT_FOUND)
        {
            puts("Q03SD BLOCKED");
            return;
        }
        memset(&sd_trial, 0, sizeof(sd_trial));
        sd_trial.mode = mode;
        sd_trial.generation = fat32_mount_generation();
        printf("Q03SD ARMED %u %u\r\n", mode, (unsigned)fat32_sectors_per_cluster());
        return;
    }
    if(s_writer.state != WRITER_IDLE || sd_trial.generation != fat32_mount_generation())
    {
        puts("Q03SD BUSY");
        return;
    }
    uint32_t next = 0U;
    int bmp = file_path_find(QSD_FILE, &entry);
    /* Only remove a fresh entry published by this transaction, with the same
       slot owner, mount, cluster and complete test pattern. */
    if(bmp == FILE_PATH_OK && sd_trial.owned && same_media() &&
       entry.cluster == sd_trial.cluster && entry.cluster == s_writer.file.first_cluster &&
       entry.cluster >= 2U && !entry.lfn_count && s_writer.file.slot.cluster &&
       qsd_chain_matches() && qsd_pattern(&entry))
    {
        sd_trial.published = 1U;
        sd_trial.owned = 0U;
        sd_trial.cleanup = qsd_discard();
    }
    unsigned absent = file_path_find(QSD_FILE, &entry) == FILE_PATH_NOT_FOUND &&
                      file_path_find(QSD_TEMP, &entry) == FILE_PATH_NOT_FOUND;
    unsigned freed = sd_trial.cluster && fat_read_next_cluster(sd_trial.cluster, &next) && !next;
    printf("Q03SD OBS %u %lu %lu %lu %lu %lu %u %u %u %u %u %u %u %u %u SCAN %u %u %u %u %u %u %u GROUPS %u %u %u "
           "TIMES_US %lu %lu %lu %lu CHAIN %u %u %u %u\r\n",
           sd_trial.mode, (unsigned long)sd_trial.first, (unsigned long)sd_trial.last,
           (unsigned long)sd_trial.run, (unsigned long)sd_trial.publish, (unsigned long)sd_trial.fired,
           sd_trial.commands, sd_trial.payloads, sd_trial.stops, sd_trial.committed,
           sd_trial.timed_out, sd_trial.published, sd_trial.cleanup, absent, freed,
           (unsigned)sd_trial.first_scan, (unsigned)sd_trial.last_scan, (unsigned)sd_trial.scans,
           (unsigned)sd_trial.gaps, (unsigned)fat32_geometry()->alloc_hint, (unsigned)sd_trial.cluster,
           (unsigned)sd_trial.generation, (unsigned)sd_trial.groups, (unsigned)sd_trial.largest_group,
           (unsigned)sd_trial.longest_group_us,
           (unsigned long)sd_trial.elapsed[0], (unsigned long)sd_trial.elapsed[1],
           (unsigned long)sd_trial.elapsed[2], (unsigned long)sd_trial.elapsed[3],
           (unsigned)QSD_BYTES, (unsigned)sd_trial.clusters, (unsigned)sd_trial.released,
           (unsigned)sd_trial.total_scans);
}
