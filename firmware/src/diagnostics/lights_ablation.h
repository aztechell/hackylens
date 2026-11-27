#ifndef HK_LIGHTS_ABLATION_H
#define HK_LIGHTS_ABLATION_H

#include <stdint.h>
#include <hackylens/capability/common.h>

uint8_t hk_lights_ablation_command(const char *command);
void hk_lights_ablation_cleanup(uint32_t run_id, uint64_t elapsed_us, hk_result_t result);

#endif
