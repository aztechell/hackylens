#ifndef HK_CONFORMANCE_SCOPE_TRACE_H
#define HK_CONFORMANCE_SCOPE_TRACE_H

#include "app_runtime_host_support.h"

void scope_trace_arm(uint8_t hold_link);
void scope_trace_arm_partial_prepare(void);
hk_result_t scope_trace_prepare(hk_app_runtime_t *runtime, hk_result_t result);
void scope_trace_fail_light(void);
void scope_trace_observe_retirement(void (*observer)(const char *capability));
void scope_trace_deadline(uint64_t budget, hk_deadline_t deadline, hk_result_t result);
void scope_trace_claim(const hk_app_context_t *ctx);
void scope_trace_probe(const hk_app_context_t *ctx, const char *phase);
void scope_trace_reuse(const hk_app_runtime_t *runtime, const uint8_t *state, size_t size);

#endif
