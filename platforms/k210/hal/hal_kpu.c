#include "hal_kpu.h"
#include "hal_time.h"

#include <string.h>

#include <stdint.h>
#include <dmac.h>
#include <kpu.h>
#include <plic.h>
#include <sysctl.h>

#define HAL_KPU_DMA_STOP_US 2000U
#define HAL_KPU_DMA_STOP_POLLS 4096U

static kpu_model_context_t g_contexts[HAL_KPU_MODEL_SLOTS];
static hal_kpu_done_callback_t g_done_callback;
static void *g_done_userdata;
static volatile uint8_t g_running_slot;
static volatile uint8_t g_quarantined;
static uint8_t g_loaded_slots;

static void hal_kpu_prepare(void)
{
    static uint8_t prepared;

    if(prepared)
        return;

    /* The K210 AI clock is derived from PLL1.  The regular firmware only
       configures PLL0 for the CPU, whereas Canaan's face_detect demo sets
       PLL1 to 400 MHz before enabling the accelerator.  Leaving PLL1 at its
       boot value starts the DMA transfer but leaves KPU calculation pending. */
    sysctl_pll_set_freq(SYSCTL_PLL1, 400000000UL);
    sysctl_clock_enable(SYSCTL_CLOCK_AI);
    prepared = 1;
}

static uint8_t hal_kpu_header_matches(const uint8_t *model, uint32_t model_size,
                                      const ai_model_kmodel_contract_t *contract)
{
    const kpu_kmodel_header_t *header;

    if(!model || !contract || model_size < sizeof(*header))
        return 0;
    header = (const kpu_kmodel_header_t *)model;
    return header->version == contract->version && header->flags == contract->flags &&
           header->arch == contract->arch && header->layers_length == contract->layers_length &&
           header->max_start_address == contract->max_start_address &&
           header->main_mem_usage == contract->main_mem_usage &&
           header->output_count == contract->output_count;
}

static uint8_t hal_kpu_input_matches(const kpu_model_context_t *context,
                                     const uint8_t *model, uint32_t model_size,
                                     uint32_t expected_bytes, uint32_t *input_bytes)
{
    const kpu_model_layer_header_t *header;
    const kpu_model_conv_layer_argument_t *conv;
    const kpu_layer_argument_t *layer;
    uint32_t offset;
    uint32_t bytes;

    if(!context->layers_length)
        return 0;
    header = context->layer_headers;
    if(header->type != KL_K210_CONV || header->body_size < sizeof(*conv))
        return 0;
    conv = (const kpu_model_conv_layer_argument_t *)context->body_start;
    offset = conv->layer_offset;
    if(offset > model_size || model_size - offset < sizeof(*layer))
        return 0;
    layer = (const kpu_layer_argument_t *)(model + offset);
    bytes = layer->kernel_calc_type_cfg.data.channel_switch_addr * 64U *
            (layer->image_channel_num.data.i_ch_num + 1U);
    if(input_bytes)
        *input_bytes = bytes;
    return bytes == expected_bytes;
}

/* nncase v0's KModel v4 header followed by one input memory range. */
static uint8_t hal_kpu_v4_matches(const uint8_t *model, uint32_t size,
                                  const ai_model_kmodel_contract_t *contract)
{
    const uint32_t *words = (const uint32_t *)model;
    if(!model || size < 72U || words[0] != UINT32_C(0x4b4d444c) ||
       words[1] != 4U || words[2] != contract->flags || words[3] != contract->arch ||
       words[5] != contract->main_mem_usage || words[6] != contract->layers_length ||
       words[7] != 1U || words[8] != contract->output_count)
        return 0U;
    const uint32_t mem_main = 1U, mem_k210_kpu = 2U;
    if(words[10] != mem_main && words[10] != mem_k210_kpu)
        return 0U;
    const uint32_t capacity = words[10] == mem_main ? words[5] : 2U * 1024U * 1024U;
    /* memory_range: memory type, uint8, offset and byte count. */
    return words[11] == 1U && words[12] <= capacity && words[13] <= capacity - words[12] &&
           words[13] == contract->input_bytes;
}

static void hal_kpu_done(void *userdata)
{
    hal_kpu_done_callback_t callback = g_done_callback;
    void *callback_userdata = g_done_userdata;

    (void)userdata;
    if(g_quarantined)
        return;
    g_running_slot = 0U;
    if(callback)
        callback(callback_userdata);
}

hal_kpu_load_result_t hal_kpu_model_load(uint8_t slot, const uint8_t *model, uint32_t model_size,
                                         const ai_model_kmodel_contract_t *contract,
                                         uint32_t *input_bytes)
{
    if(input_bytes)
        *input_bytes = 0;
    if(slot >= HAL_KPU_MODEL_SLOTS || hal_kpu_is_loaded(slot) || g_running_slot)
        return HAL_KPU_LOAD_FAILED;
    if(!contract || (contract->version == 4U ?
       !hal_kpu_v4_matches(model, model_size, contract) :
       !hal_kpu_header_matches(model, model_size, contract)))
        return HAL_KPU_LOAD_FORMAT;

    hal_kpu_prepare();
    kpu_model_context_t *context = &g_contexts[slot];
    memset(context, 0, sizeof(*context));
    if(kpu_load_kmodel(context, model) != 0)
    {
        kpu_model_free(context);
        memset(context, 0, sizeof(*context));
        return HAL_KPU_LOAD_FAILED;
    }
    g_loaded_slots |= (uint8_t)(1U << slot);
    if(contract->version == 4U)
    {
        if(input_bytes)
            *input_bytes = contract->input_bytes;
    }
    else if(!hal_kpu_input_matches(context, model, model_size, contract->input_bytes, input_bytes))
    {
        hal_kpu_model_unload(slot);
        return HAL_KPU_LOAD_FORMAT;
    }
    return HAL_KPU_LOAD_OK;
}

int hal_kpu_run(uint8_t slot, const uint8_t *input,
                hal_kpu_done_callback_t callback, void *userdata)
{
    int result;

    if(!hal_kpu_is_loaded(slot) || g_running_slot || !input)
        return -1;
    g_done_callback = callback;
    g_done_userdata = userdata;
    g_running_slot = slot + 1U;
    result = kpu_run_kmodel(&g_contexts[slot], input, DMAC_CHANNEL5, hal_kpu_done, NULL);
    if(result != 0)
    {
        g_running_slot = 0U;
        g_done_callback = NULL;
        g_done_userdata = NULL;
    }
    return result;
}

int hal_kpu_get_output(uint8_t slot, uint32_t index, const uint8_t **output, size_t *bytes)
{
    uint8_t *sdk_output;
    int result;

    if(!hal_kpu_is_loaded(slot) || hal_kpu_slot_busy(slot) || !output || !bytes)
        return -1;
    result = kpu_get_output(&g_contexts[slot], index, &sdk_output, bytes);
    if(result == 0)
        *output = sdk_output;
    return result;
}

uint8_t hal_kpu_is_busy(void) { return g_running_slot != 0U; }

uint8_t hal_kpu_slot_busy(uint8_t slot) { return g_running_slot == slot + 1U; }

uint8_t hal_kpu_is_loaded(uint8_t slot)
{
    return slot < HAL_KPU_MODEL_SLOTS && (g_loaded_slots & (1U << slot));
}

hal_kpu_stop_result_t hal_kpu_stop_and_reset(uint8_t slot)
{
    const unsigned long irq_state = clear_csr(mstatus, MSTATUS_MIE);
    hal_kpu_stop_result_t result = HAL_KPU_STOP_NOT_RUNNING;

    if(hal_kpu_slot_busy(slot))
        result = HAL_KPU_STOP_FAILED;
    if(result == HAL_KPU_STOP_FAILED && !g_quarantined)
    {
        g_quarantined = 1U;
        plic_irq_disable(IRQN_AI_INTERRUPT);
        plic_irq_disable(IRQN_DMA5_INTERRUPT);
        dmac_irq_unregister(DMAC_CHANNEL5);
        plic_irq_unregister(IRQN_AI_INTERRUPT);
        g_done_callback = NULL;
        g_done_userdata = NULL;
        if(!dmac_is_idle(DMAC_CHANNEL5))
        {
            const uint64_t channel = UINT64_C(1) << DMAC_CHANNEL5;
            dmac->chen = (channel << 32U) | (channel << 40U);
            dmac_channel_disable(DMAC_CHANNEL5);
        }
        const uint64_t start = hal_time_us();
        for(unsigned polls = 0U; polls < HAL_KPU_DMA_STOP_POLLS && !dmac_is_idle(DMAC_CHANNEL5) &&
                               hal_time_us() - start < HAL_KPU_DMA_STOP_US; ++polls)
            ;
        if(dmac_is_idle(DMAC_CHANNEL5))
        {
            dmac->channel[DMAC_CHANNEL5].intclear = UINT32_MAX;
            /* A K210 AI reset during execution on core 1 can disrupt its
               instruction fetch. Accessing the KPU after a reset can also
               stall the bus. Stop its clock only after DMA5 is idle and
               keep the slot and its buffers quarantined until reboot. */
            sysctl_clock_disable(SYSCTL_CLOCK_AI);
            __sync_synchronize();
        }
    }
    if(irq_state & MSTATUS_MIE)
        (void)set_csr(mstatus, MSTATUS_MIE);
    return result;
}

uint8_t hal_kpu_model_unload(uint8_t slot)
{
    if(slot >= HAL_KPU_MODEL_SLOTS || hal_kpu_slot_busy(slot))
        return 0;
    if(hal_kpu_is_loaded(slot))
    {
        kpu_model_free(&g_contexts[slot]);
        memset(&g_contexts[slot], 0, sizeof(g_contexts[slot]));
        g_loaded_slots &= (uint8_t)~(1U << slot);
    }
    return 1;
}
