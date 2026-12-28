/* Provide the intact test package when the Cube cannot mount the physical SD. */
#include "userfs.h"

enum { Q03_MODEL_CLUSTER = UINT32_MAX, Q03_MANIFEST_CLUSTER = UINT32_MAX - 1U,
       Q03_LABELS_CLUSTER = UINT32_MAX - 2U };

static uint8_t q03_model_source_present(void)
{
    uint32_t size;
    return userfs_stat(q03_model_manifest, &size) == USERFS_OK && size == AI_MANIFEST_BYTES;
}

static file_path_result_t q03_model_find(const char *path, fat_file_entry_t *entry)
{
    if(!q03_model_source_present())
        return file_path_find(path, entry);

    *entry = (fat_file_entry_t){0};
    if(strcmp(path, "/hackylens.kmodels/object20") == 0)
    {
        entry->attr = FAT_ATTR_DIR;
        return FILE_PATH_OK;
    }
    if(strcmp(path, "/hackylens.kmodels/object20/model.kmodel") == 0)
    {
        entry->cluster = Q03_MODEL_CLUSTER;
        entry->size = Q03_MODEL_BYTES;
        return FILE_PATH_OK;
    }

    const char *name;
    if(strcmp(path, "/hackylens.kmodels/object20/manifest.hkai") == 0)
    {
        entry->cluster = Q03_MANIFEST_CLUSTER;
        name = q03_model_manifest;
    }
    else if(strcmp(path, "/hackylens.kmodels/object20/labels.txt") == 0)
    {
        entry->cluster = Q03_LABELS_CLUSTER;
        name = q03_model_labels;
    }
    else
        return FILE_PATH_NOT_FOUND;
    return userfs_stat(name, &entry->size) == USERFS_OK ? FILE_PATH_OK : FILE_PATH_IO;
}

static uint8_t q03_model_userfs_read(const char *name, uint32_t offset, uint8_t *dst, uint32_t len)
{
    size_t read = 0U;
    return userfs_read(name, offset, dst, len, &read) == USERFS_OK && read == len;
}

static uint8_t q03_model_read(const fat_file_entry_t *entry, uint32_t offset, uint8_t *dst, uint32_t len)
{
    if(entry->cluster == Q03_MANIFEST_CLUSTER || entry->cluster == Q03_LABELS_CLUSTER)
        return q03_model_userfs_read(entry->cluster == Q03_MANIFEST_CLUSTER ? q03_model_manifest : q03_model_labels,
                                    offset, dst, len);
    if(entry->cluster != Q03_MODEL_CLUSTER)
        return fat_file_read_at(entry, offset, dst, len);
    if(offset > Q03_MODEL_BYTES || len > Q03_MODEL_BYTES - offset)
        return 0U;
    while(len)
    {
        uint32_t part = offset / Q03_MODEL_CHUNK;
        uint32_t part_offset = offset % Q03_MODEL_CHUNK;
        uint32_t chunk = Q03_MODEL_CHUNK - part_offset;
        if(chunk > len)
            chunk = len;
        if(!q03_model_userfs_read(q03_model_parts[part], part_offset, dst, chunk))
            return 0U;
        offset += chunk;
        dst += chunk;
        len -= chunk;
    }
    return 1U;
}

static uint8_t q03_model_stream_open(fat_stream_t *stream, const fat_file_entry_t *entry, uint32_t offset)
{
    if(entry->cluster != Q03_MODEL_CLUSTER)
        return fat_stream_open(stream, entry, offset);
    printf("Q03MODELUSERFS %lu\r\n", (unsigned long)entry->size);
    return 1U;
}

#define file_path_find q03_model_find
#define fat_file_read_at q03_model_read
#define fat_stream_open q03_model_stream_open
