#ifndef FILE_DIR_SCAN_H
#define FILE_DIR_SCAN_H

#include <stdint.h>

#include "fat_file_entry.h"

typedef enum {
    FILE_DIR_SCAN_ERROR = 0,
    FILE_DIR_SCAN_FOUND,
    FILE_DIR_SCAN_NOT_FOUND
} file_dir_scan_result_t;

typedef uint8_t (*file_dir_index_parser_t)(const char *name, uint32_t *index_out);
typedef uint8_t (*file_dir_visitor_t)(const fat_file_entry_t *entry,
                                     const uint8_t short_name[11], void *context);
typedef uint8_t (*file_dir_read_guard_t)(void *context);

uint8_t file_dir_scan(uint32_t directory_cluster, file_dir_visitor_t visitor,
                      void *context);
/* Each block uses the same deadline. A guard rejection fails the scan. */
uint8_t file_dir_scan_guarded(uint32_t directory_cluster, uint64_t deadline_us,
                              file_dir_visitor_t visitor,
                              file_dir_read_guard_t before_read, void *context);
file_dir_scan_result_t file_dir_find_directory(uint32_t parent_cluster, const char *long_name, const char *short_name, uint32_t *cluster_out);
uint8_t file_dir_find_max_file_index(uint32_t dir_cluster, file_dir_index_parser_t parser, uint32_t *max_index_out);

#endif
