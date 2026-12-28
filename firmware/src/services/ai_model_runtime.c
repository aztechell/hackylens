#include "ai_model_runtime.h"

#include <stdio.h>
#include <string.h>

#include "hal_kpu.h"
#include "hal_time.h"
#include "../storage/ai_model_storage.h"

#define AI_MODEL_DEFAULT_UNLOAD_TIMEOUT_US 2000000ULL
#define AI_MODEL_DMA_ALIGNMENT 256U

static ai_model_runtime_t *g_models[HAL_KPU_MODEL_SLOTS];
static uint8_t g_model_count;
static ai_model_runtime_t *g_loading_model;
static ai_model_reader_t g_model_reader;

static uint8_t owns_slot(const ai_model_runtime_t *runtime)
{
    return runtime && runtime->slot < HAL_KPU_MODEL_SLOTS &&
           g_models[runtime->slot] == runtime;
}

static uint32_t element_size(ai_model_element_t element)
{
    return element == AI_MODEL_ELEMENT_F32 ? 4U : 1U;
}

static uint8_t tensor_valid(const ai_model_tensor_t *tensor)
{
    uint32_t elements = 1U;

    if(!tensor || !tensor->bytes || !tensor->rank ||
       tensor->rank > AI_MODEL_MAX_TENSOR_DIMS ||
       tensor->element > AI_MODEL_ELEMENT_F32 ||
       tensor->layout > AI_MODEL_LAYOUT_FLAT)
        return 0U;
    for(uint8_t i = 0U; i < tensor->rank; i++)
    {
        if(!tensor->shape[i] || elements > UINT32_MAX / tensor->shape[i])
            return 0U;
        elements *= tensor->shape[i];
    }
    return elements <= UINT32_MAX / element_size(tensor->element) &&
           elements * element_size(tensor->element) <= tensor->bytes;
}

static uint8_t descriptor_valid(const ai_model_descriptor_t *descriptor)
{
    if(!descriptor || !descriptor->id || !descriptor->id[0] ||
       !descriptor->model_path || !descriptor->model_path[0] ||
       descriptor->max_model_bytes < 28U ||
       !descriptor->output_count || descriptor->output_count > AI_MODEL_MAX_OUTPUTS ||
       descriptor->kmodel.output_count != descriptor->output_count ||
       descriptor->kmodel.input_bytes != descriptor->input.bytes ||
       (descriptor->kmodel.version == 4U && !descriptor->expected_model_crc32) ||
       descriptor->postprocess > AI_MODEL_POSTPROCESS_EMBEDDING ||
       !tensor_valid(&descriptor->input))
        return 0U;
    for(uint8_t i = 0U; i < descriptor->output_count; i++)
        if(!tensor_valid(&descriptor->outputs[i]))
            return 0U;
    return !descriptor->manifest_required ||
           (descriptor->manifest_path && descriptor->manifest_path[0]);
}

static uint8_t contract_equal(const ai_model_kmodel_contract_t *left,
                              const ai_model_kmodel_contract_t *right)
{
    return left->version == right->version && left->flags == right->flags &&
           left->arch == right->arch && left->layers_length == right->layers_length &&
           left->max_start_address == right->max_start_address &&
           left->main_mem_usage == right->main_mem_usage &&
           left->output_count == right->output_count &&
           left->input_bytes == right->input_bytes;
}

uint8_t ai_model_package_name_valid(const char *name)
{
    if(!name || !name[0])
        return 0U;
    for(size_t i = 0U; name[i]; i++)
    {
        char c = name[i];
        if(i >= AI_MODEL_PACKAGE_NAME_MAX ||
           !((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-' || c == '_'))
            return 0U;
    }
    return 1U;
}

uint8_t ai_model_package_describe(ai_model_package_t *package,
                                  const ai_model_descriptor_t *detector,
                                  const char *name)
{
    if(!package || !detector || !ai_model_package_name_valid(name))
        return 0U;
    snprintf(package->directory, sizeof(package->directory), "/hackylens.kmodels/%s", name);
    snprintf(package->model, sizeof(package->model), "/hackylens.kmodels/%s/model.kmodel", name);
    snprintf(package->manifest, sizeof(package->manifest), "/hackylens.kmodels/%s/manifest.hkai", name);
    snprintf(package->labels, sizeof(package->labels), "/hackylens.kmodels/%s/labels.txt", name);
    package->descriptor = *detector;
    package->descriptor.directory_path = package->directory;
    package->descriptor.model_path = package->model;
    package->descriptor.manifest_path = package->manifest;
    package->descriptor.labels_path = package->labels;
    package->descriptor.manifest_required = 1U;
    package->descriptor.expected_model_crc32 = 0U;
    return 1U;
}

static const char *file_name(const char *path)
{
    if(!path)
        return "";
    const char *slash = strrchr(path, '/');
    return slash ? slash + 1 : path;
}

static uint8_t manifest_matches(const ai_model_descriptor_t *descriptor,
                                const ai_model_manifest_t *manifest,
                                uint32_t model_size, uint32_t model_crc32)
{
    if(strcmp(descriptor->id, manifest->id) != 0 ||
       strcmp(file_name(descriptor->model_path), manifest->model_file) != 0 ||
       strcmp(file_name(descriptor->labels_path), manifest->labels_file) != 0 ||
       manifest->model_size != model_size || manifest->model_crc32 != model_crc32 ||
       (descriptor->expected_model_crc32 &&
        descriptor->expected_model_crc32 != model_crc32) ||
       !contract_equal(&descriptor->kmodel, &manifest->kmodel) ||
       manifest->input_rank != descriptor->input.rank ||
       manifest->input_element != descriptor->input.element ||
       manifest->input_layout != descriptor->input.layout ||
       manifest->normalization != descriptor->normalization.kind ||
       manifest->postprocess != descriptor->postprocess ||
       manifest->output_count != descriptor->output_count ||
       manifest->label_count != descriptor->label_count)
        return 0U;
    for(uint8_t i = 0U; i < descriptor->input.rank; i++)
        if(manifest->input_shape[i] != descriptor->input.shape[i])
            return 0U;
    for(uint8_t i = 0U; i < descriptor->output_count; i++)
        if(manifest->output_bytes[i] != descriptor->outputs[i].bytes)
            return 0U;
    return 1U;
}

static ai_model_result_t storage_result(ai_model_storage_result_t result)
{
    switch(result)
    {
        case AI_MODEL_STORAGE_OK: return AI_MODEL_RESULT_OK;
        case AI_MODEL_STORAGE_NO_SD: return AI_MODEL_RESULT_NO_SD;
        case AI_MODEL_STORAGE_DIRECTORY: return AI_MODEL_RESULT_DIRECTORY;
        case AI_MODEL_STORAGE_FILE: return AI_MODEL_RESULT_FILE;
        case AI_MODEL_STORAGE_SIZE: return AI_MODEL_RESULT_SIZE;
        case AI_MODEL_STORAGE_ALLOC: return AI_MODEL_RESULT_ALLOC;
        case AI_MODEL_STORAGE_READ: return AI_MODEL_RESULT_READ;
        case AI_MODEL_STORAGE_MANIFEST: return AI_MODEL_RESULT_MANIFEST;
        default: return AI_MODEL_RESULT_READ;
    }
}

static void clear_loaded_fields(ai_model_runtime_t *runtime)
{
    runtime->descriptor = NULL;
    runtime->model = NULL;
    runtime->scratch = NULL;
    runtime->borrowed_model = 0U;
    runtime->model_size = 0U;
    runtime->model_crc32 = 0U;
    runtime->input_dma_bytes = 0U;
    runtime->run_count = 0U;
    runtime->last_inference_us = 0U;
    runtime->started_us = 0U;
    runtime->unload_requested_us = 0U;
    runtime->unload_deadline_us = 0U;
    runtime->has_unload_deadline = 0U;
    runtime->completion_pending = 0U;
    runtime->state = AI_MODEL_STATE_UNLOADED;
}

static uint8_t release_resources(ai_model_runtime_t *runtime)
{
    if(!owns_slot(runtime) || !hal_kpu_model_unload(runtime->slot))
        return 0U;
    if(runtime->model && !runtime->borrowed_model)
        ai_model_storage_free(runtime->model);
    if(g_loading_model == runtime)
        g_loading_model = NULL;
    g_models[runtime->slot] = NULL;
    g_model_count--;
    clear_loaded_fields(runtime);
    return 1U;
}

static ai_model_result_t fail_load(ai_model_runtime_t *runtime, ai_model_result_t result)
{
    runtime->result = result;
    if(runtime->model && !runtime->borrowed_model)
        ai_model_storage_free(runtime->model);
    g_models[runtime->slot] = NULL;
    g_model_count--;
    clear_loaded_fields(runtime);
    runtime->result = result;
    return result;
}

static void inference_done(void *userdata)
{
    ai_model_runtime_t *runtime = (ai_model_runtime_t *)userdata;

    if(!runtime)
        return;
    runtime->last_inference_us = (uint32_t)(hal_time_us() - runtime->started_us);
    if(runtime->state == AI_MODEL_STATE_RUNNING)
    {
        runtime->completion_pending = 1U;
        runtime->state = AI_MODEL_STATE_READY;
    }
}

void ai_model_runtime_init(ai_model_runtime_t *runtime)
{
    if(!runtime)
        return;
    memset(runtime, 0, sizeof(*runtime));
    runtime->state = AI_MODEL_STATE_UNLOADED;
    runtime->result = AI_MODEL_RESULT_OK;
}

static ai_model_result_t finish_model_load(ai_model_runtime_t *runtime)
{
    const ai_model_descriptor_t *descriptor = runtime->descriptor;
    ai_model_storage_result_t storage;
    ai_model_manifest_t manifest;
    hal_kpu_load_result_t load_result;
    const uint8_t *output;
    size_t output_bytes;
    uint8_t slot = runtime->slot;

    if(descriptor->expected_model_crc32 &&
       runtime->model_crc32 != descriptor->expected_model_crc32)
        return fail_load(runtime, AI_MODEL_RESULT_FORMAT);
    if(descriptor->scratch_bytes)
    {
        uint32_t rounded = (runtime->model_size + AI_MODEL_DMA_ALIGNMENT - 1U) &
                           ~(AI_MODEL_DMA_ALIGNMENT - 1U);
        runtime->scratch = runtime->model + rounded;
    }

    if(descriptor->manifest_path && descriptor->manifest_path[0])
    {
        storage = ai_model_storage_load_manifest(descriptor->manifest_path, &manifest);
        if(storage != AI_MODEL_STORAGE_OK)
        {
            if(descriptor->manifest_required || storage != AI_MODEL_STORAGE_FILE)
            {
                printf("[AI] load stage=manifest path=%s storage=%u\r\n",
                       descriptor->manifest_path, (unsigned)storage);
                return fail_load(runtime, storage_result(storage));
            }
        }
        else if(!manifest_matches(descriptor, &manifest, runtime->model_size,
                                  runtime->model_crc32))
            return fail_load(runtime, AI_MODEL_RESULT_MANIFEST);
    }
    if(descriptor->labels_path && descriptor->labels_path[0])
    {
        storage = ai_model_storage_validate_labels(descriptor->labels_path,
                                                   descriptor->label_count);
        if(storage != AI_MODEL_STORAGE_OK)
        {
            printf("[AI] load stage=labels path=%s storage=%u\r\n",
                   descriptor->labels_path, (unsigned)storage);
            return fail_load(runtime, storage_result(storage));
        }
    }

    load_result = hal_kpu_model_load(slot, runtime->model, runtime->model_size,
                                     &descriptor->kmodel, &runtime->input_dma_bytes);
    if(load_result != HAL_KPU_LOAD_OK)
        return fail_load(runtime, load_result == HAL_KPU_LOAD_FORMAT ?
                         AI_MODEL_RESULT_FORMAT : AI_MODEL_RESULT_KPU);
    for(uint8_t i = 0U; i < descriptor->output_count; i++)
    {
        if(hal_kpu_get_output(slot, i, &output, &output_bytes) != 0 ||
           output_bytes != descriptor->outputs[i].bytes)
        {
            hal_kpu_model_unload(slot);
            return fail_load(runtime, AI_MODEL_RESULT_OUTPUT);
        }
    }

    runtime->unload_deadline_us = 0U;
    runtime->has_unload_deadline = 0U;
    runtime->state = AI_MODEL_STATE_READY;
    runtime->result = AI_MODEL_RESULT_OK;
    return runtime->result;
}

static ai_model_result_t begin_model_load(ai_model_runtime_t *runtime,
                                          const ai_model_descriptor_t *descriptor,
                                          const ai_model_runtime_t *primary,
                                          const ai_model_workspace_t *workspace,
                                          ai_model_reader_t *reader)
{
    uint8_t slot = primary ? 1U : 0U;
    if(!runtime)
        return AI_MODEL_RESULT_DESCRIPTOR;
    if(!descriptor_valid(descriptor))
        return AI_MODEL_RESULT_DESCRIPTOR;
    ai_model_runtime_tick(runtime);
    if(runtime->state == AI_MODEL_STATE_FAULT)
        return runtime->result;
    if(primary)
        while(slot < HAL_KPU_MODEL_SLOTS && g_models[slot])
            slot++;
    if(runtime->state != AI_MODEL_STATE_UNLOADED || hal_kpu_is_busy() ||
       slot == HAL_KPU_MODEL_SLOTS || g_loading_model ||
       (primary ? (g_models[0] != primary || primary->state != AI_MODEL_STATE_READY) :
                  g_model_count != 0U))
        return AI_MODEL_RESULT_BUSY;

    runtime->state = AI_MODEL_STATE_LOADING;
    runtime->descriptor = descriptor;
    runtime->slot = slot;
    runtime->borrowed_model = workspace != NULL;
    g_models[slot] = runtime;
    g_model_count++;
    ai_model_storage_result_t storage = ai_model_storage_load(
        descriptor->directory_path, descriptor->model_path,
        descriptor->max_model_bytes, AI_MODEL_DMA_ALIGNMENT,
        descriptor->scratch_bytes, workspace,
        &runtime->model, &runtime->model_size, &runtime->model_crc32, reader);
    if(storage == AI_MODEL_STORAGE_PENDING)
    {
        g_loading_model = runtime;
        return runtime->result = AI_MODEL_RESULT_PENDING;
    }
    if(storage != AI_MODEL_STORAGE_OK)
    {
        printf("[AI] load stage=model path=%s storage=%u\r\n",
               descriptor->model_path, (unsigned)storage);
        return fail_load(runtime, storage_result(storage));
    }
    return finish_model_load(runtime);
}

ai_model_result_t ai_model_runtime_load_related(ai_model_runtime_t *runtime,
                                                const ai_model_descriptor_t *descriptor,
                                                const ai_model_runtime_t *primary,
                                                const ai_model_workspace_t *workspace)
{
    return begin_model_load(runtime, descriptor, primary, workspace, NULL);
}

ai_model_result_t ai_model_runtime_load_related_step(ai_model_runtime_t *runtime,
                                                     const ai_model_descriptor_t *descriptor,
                                                     const ai_model_runtime_t *primary,
                                                     const ai_model_workspace_t *workspace)
{
    if(!g_loading_model || g_loading_model != runtime)
        return begin_model_load(runtime, descriptor, primary, workspace, &g_model_reader);
    ai_model_storage_result_t storage = ai_model_storage_read_step(
        &g_model_reader, runtime->model, runtime->model_size, &runtime->model_crc32);
    if(storage == AI_MODEL_STORAGE_PENDING)
        return AI_MODEL_RESULT_PENDING;
    g_loading_model = NULL;
    if(storage != AI_MODEL_STORAGE_OK)
        return fail_load(runtime, storage_result(storage));
    return finish_model_load(runtime);
}

ai_model_result_t ai_model_runtime_load(ai_model_runtime_t *runtime,
                                        const ai_model_descriptor_t *descriptor)
{
    return ai_model_runtime_load_related(runtime, descriptor, NULL, NULL);
}

uint8_t ai_model_runtime_run(ai_model_runtime_t *runtime, const uint8_t *input)
{
    if(!owns_slot(runtime) || runtime->state != AI_MODEL_STATE_READY ||
       !input || hal_kpu_is_busy())
        return 0U;
    runtime->completion_pending = 0U;
    runtime->started_us = hal_time_us();
    runtime->state = AI_MODEL_STATE_RUNNING;
    if(hal_kpu_run(runtime->slot, input, inference_done, runtime) != 0)
    {
        runtime->state = AI_MODEL_STATE_READY;
        runtime->result = AI_MODEL_RESULT_RUN;
        return 0U;
    }
    runtime->run_count++;
    return 1U;
}

uint8_t ai_model_runtime_take_completion(ai_model_runtime_t *runtime)
{
    if(!runtime || !runtime->completion_pending)
        return 0U;
    runtime->completion_pending = 0U;
    return 1U;
}

int ai_model_runtime_get_output(ai_model_runtime_t *runtime, uint32_t index,
                                const uint8_t **output, size_t *bytes)
{
    if(!owns_slot(runtime) || runtime->state != AI_MODEL_STATE_READY ||
       !runtime->descriptor || index >= runtime->descriptor->output_count)
        return -1;
    return hal_kpu_get_output(runtime->slot, index, output, bytes);
}

void ai_model_runtime_request_unload(ai_model_runtime_t *runtime)
{
    if(!owns_slot(runtime) || runtime->state == AI_MODEL_STATE_UNLOAD_PENDING)
        return;
    if(runtime->state == AI_MODEL_STATE_FAULT)
    {
        /* A late completion may make an explicit retirement retry safe. */
        if(!hal_kpu_slot_busy(runtime->slot))
            (void)release_resources(runtime);
        return;
    }
    runtime->completion_pending = 0U;
    if(runtime->state == AI_MODEL_STATE_RUNNING)
    {
        runtime->state = AI_MODEL_STATE_UNLOAD_PENDING;
        runtime->unload_requested_us = hal_time_us();
        return;
    }
    if(!release_resources(runtime))
    {
        runtime->state = AI_MODEL_STATE_FAULT;
        runtime->result = AI_MODEL_RESULT_KPU;
    }
}

void ai_model_runtime_limit_unload(ai_model_runtime_t *runtime, uint64_t deadline_us)
{
    if(deadline_us == UINT64_MAX)
        deadline_us = 0U;
    if(runtime && (!runtime->has_unload_deadline || deadline_us < runtime->unload_deadline_us))
    {
        runtime->unload_deadline_us = deadline_us;
        runtime->has_unload_deadline = 1U;
    }
}

void ai_model_runtime_tick(ai_model_runtime_t *runtime)
{
    if(!runtime || runtime->state != AI_MODEL_STATE_UNLOAD_PENDING)
        return;
    if(!hal_kpu_slot_busy(runtime->slot))
    {
        if(release_resources(runtime))
            return;
    }
    else
    {
        const uint64_t timeout = runtime->descriptor && runtime->descriptor->unload_timeout_us ?
                                 runtime->descriptor->unload_timeout_us : AI_MODEL_DEFAULT_UNLOAD_TIMEOUT_US;
        const uint64_t now = hal_time_us();
        /* A reset uses the time source for its safety waits. Keep the model
           quarantined if we cannot establish a valid retirement clock. */
        if(now != UINT64_MAX && now >= runtime->unload_requested_us)
        {
            if(now - runtime->unload_requested_us < timeout &&
               (!runtime->has_unload_deadline || now < runtime->unload_deadline_us))
                return;
            hal_kpu_stop_result_t stop_result = hal_kpu_stop_and_reset(runtime->slot);
            if((stop_result == HAL_KPU_STOP_OK || stop_result == HAL_KPU_STOP_NOT_RUNNING) &&
               release_resources(runtime))
                return;
        }
    }
    runtime->state = AI_MODEL_STATE_FAULT;
    runtime->result = AI_MODEL_RESULT_STOP;
}

uint8_t ai_model_runtime_loaded(const ai_model_runtime_t *runtime)
{
    return owns_slot(runtime) && hal_kpu_is_loaded(runtime->slot) &&
           (runtime->state == AI_MODEL_STATE_READY ||
            runtime->state == AI_MODEL_STATE_RUNNING);
}

uint8_t ai_model_runtime_busy(const ai_model_runtime_t *runtime)
{
    return runtime && (runtime->state == AI_MODEL_STATE_RUNNING ||
                       runtime->state == AI_MODEL_STATE_UNLOAD_PENDING);
}

const char *ai_model_runtime_state_label(ai_model_state_t state)
{
    static const char *const labels[] =
        {"UNLOADED", "LOADING", "READY", "RUNNING", "UNLOAD_PENDING", "FAULT"};
    return state <= AI_MODEL_STATE_FAULT ? labels[state] : "INVALID";
}

const char *ai_model_runtime_result_label(ai_model_result_t result)
{
    static const char *const labels[] = {
        "NONE", "NO SD", "MODEL DIR", "MODEL FILE", "MODEL SIZE", "MODEL ALLOC",
        "MODEL READ", "MANIFEST", "DESCRIPTOR", "MODEL FORMAT", "MODEL OUTPUT",
        "KPU BUSY", "MODEL LOAD", "KPU RUN", "KPU STOP", "MODEL READING"
    };
    return result <= AI_MODEL_RESULT_PENDING ? labels[result] : "MODEL ERROR";
}
