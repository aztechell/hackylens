#include <assert.h>

#include "../firmware/src/services/ai_model_runtime.c"

static uint64_t now_us;
static uint8_t hardware_busy;
static uint8_t unload_allowed;
static unsigned stop_calls;
static unsigned unload_calls;
static unsigned frees;
static hal_kpu_stop_result_t stop_outcome;
static uint8_t model[32];
static const ai_model_descriptor_t descriptor = {
    .id = "test", .model_path = "model", .max_model_bytes = sizeof(model),
    .input = {.bytes = 1U, .rank = 1U, .shape = {1U}},
    .output_count = 1U, .outputs = {{.bytes = 1U, .rank = 1U, .shape = {1U}}},
    .kmodel = {.output_count = 1U, .input_bytes = 1U},
};

uint64_t hal_time_us(void) { return now_us; }
uint8_t hal_kpu_is_busy(void) { return hardware_busy; }
uint8_t hal_kpu_slot_busy(uint8_t slot) { return hardware_busy && slot == 0U; }
uint8_t hal_kpu_is_loaded(uint8_t slot) { return slot == 0U; }

hal_kpu_stop_result_t hal_kpu_stop_and_reset(uint8_t slot)
{
    assert(hal_kpu_slot_busy(slot));
    stop_calls++;
    if(stop_outcome == HAL_KPU_STOP_OK)
        hardware_busy = 0U;
    return stop_outcome;
}

uint8_t hal_kpu_model_unload(uint8_t slot)
{
    unload_calls++;
    return unload_allowed && !hal_kpu_slot_busy(slot);
}

void ai_model_storage_free(uint8_t *buffer)
{
    assert(buffer == model && !hardware_busy);
    frees++;
}

hal_kpu_load_result_t hal_kpu_model_load(uint8_t slot, const uint8_t *bytes, uint32_t size,
                                         const ai_model_kmodel_contract_t *contract, uint32_t *input_bytes)
{
    (void)slot; (void)bytes; (void)size; (void)contract; (void)input_bytes;
    return HAL_KPU_LOAD_FAILED;
}

int hal_kpu_run(uint8_t slot, const uint8_t *input, hal_kpu_done_callback_t callback, void *context)
{
    (void)slot; (void)input; (void)callback; (void)context;
    return -1;
}

int hal_kpu_get_output(uint8_t slot, uint32_t index, const uint8_t **output, size_t *bytes)
{
    (void)slot; (void)index; (void)output; (void)bytes;
    return -1;
}

ai_model_storage_result_t ai_model_storage_load(const char *directory_path, const char *model_path,
                                                uint32_t max_bytes, uint32_t alignment, uint32_t scratch_bytes,
                                                const ai_model_workspace_t *workspace, uint8_t **buffer,
                                                uint32_t *size, uint32_t *crc32, ai_model_reader_t *reader)
{
    (void)directory_path; (void)model_path; (void)max_bytes; (void)alignment; (void)scratch_bytes;
    (void)workspace; (void)buffer; (void)size; (void)crc32; (void)reader;
    return AI_MODEL_STORAGE_READ;
}

ai_model_storage_result_t ai_model_storage_read_step(ai_model_reader_t *reader, uint8_t *buffer,
                                                      uint32_t size, uint32_t *crc32)
{
    (void)reader; (void)buffer; (void)size; (void)crc32;
    return AI_MODEL_STORAGE_READ;
}

ai_model_storage_result_t ai_model_storage_load_manifest(const char *path, ai_model_manifest_t *manifest)
{
    (void)path; (void)manifest;
    return AI_MODEL_STORAGE_READ;
}

ai_model_storage_result_t ai_model_storage_validate_labels(const char *path, uint16_t count)
{
    (void)path; (void)count;
    return AI_MODEL_STORAGE_READ;
}

static void start_running(ai_model_runtime_t *runtime)
{
    *runtime = (ai_model_runtime_t){.state = AI_MODEL_STATE_RUNNING, .model = model, .descriptor = &descriptor};
    g_models[0] = runtime;
    g_model_count = 1U;
    hardware_busy = 1U;
    unload_allowed = 1U;
    now_us = 1U;
    stop_calls = unload_calls = frees = 0U;
}

int main(void)
{
    ai_model_runtime_t runtime;

    start_running(&runtime);
    stop_outcome = HAL_KPU_STOP_FAILED;
    ai_model_runtime_limit_unload(&runtime, 42U);
    ai_model_runtime_request_unload(&runtime);
    now_us = 35U;
    ai_model_runtime_request_unload(&runtime);
    ai_model_runtime_tick(&runtime);
    assert(runtime.state == AI_MODEL_STATE_UNLOAD_PENDING);
    assert(runtime.unload_requested_us == 1U && runtime.unload_deadline_us == 42U);
    assert(stop_calls == 0U && unload_calls == 0U && frees == 0U);

    now_us = 42U;
    ai_model_runtime_tick(&runtime);
    assert(runtime.state == AI_MODEL_STATE_FAULT && runtime.result == AI_MODEL_RESULT_STOP);
    assert(ai_model_runtime_load(&runtime, &descriptor) == AI_MODEL_RESULT_STOP);
    assert(ai_model_runtime_load(&runtime, NULL) == AI_MODEL_RESULT_DESCRIPTOR);
    ai_model_runtime_request_unload(&runtime);
    ai_model_runtime_tick(&runtime);
    assert(runtime.result == AI_MODEL_RESULT_STOP && runtime.model == model);
    assert(stop_calls == 1U && unload_calls == 0U && frees == 0U);

    hardware_busy = 0U;
    ai_model_runtime_request_unload(&runtime);
    assert(runtime.state == AI_MODEL_STATE_UNLOADED && runtime.result == AI_MODEL_RESULT_STOP);
    assert(frees == 1U && g_models[0] == NULL && g_model_count == 0U);

    start_running(&runtime);
    stop_outcome = HAL_KPU_STOP_OK;
    unload_allowed = 0U;
    ai_model_runtime_limit_unload(&runtime, 42U);
    ai_model_runtime_request_unload(&runtime);
    now_us = 42U;
    ai_model_runtime_tick(&runtime);
    ai_model_runtime_tick(&runtime);
    assert(runtime.state == AI_MODEL_STATE_FAULT && runtime.result == AI_MODEL_RESULT_STOP);
    assert(stop_calls == 1U && unload_calls == 1U && frees == 0U);

    unload_allowed = 1U;
    ai_model_runtime_request_unload(&runtime);
    assert(runtime.state == AI_MODEL_STATE_UNLOADED && frees == 1U);

    start_running(&runtime);
    stop_outcome = HAL_KPU_STOP_FAILED;
    ai_model_runtime_limit_unload(&runtime, 100U);
    ai_model_runtime_request_unload(&runtime);
    ai_model_runtime_limit_unload(&runtime, 0U);
    ai_model_runtime_limit_unload(&runtime, 100U);
    ai_model_runtime_tick(&runtime);
    assert(runtime.state == AI_MODEL_STATE_FAULT && runtime.result == AI_MODEL_RESULT_STOP);
    assert(stop_calls == 1U && unload_calls == 0U && frees == 0U);

    start_running(&runtime);
    now_us = UINT64_MAX;
    ai_model_runtime_request_unload(&runtime);
    ai_model_runtime_tick(&runtime);
    assert(runtime.state == AI_MODEL_STATE_FAULT && runtime.result == AI_MODEL_RESULT_STOP);
    assert(stop_calls == 0U && unload_calls == 0U && frees == 0U);
    assert(runtime.model == model && g_models[0] == &runtime && hardware_busy);
    return 0;
}
