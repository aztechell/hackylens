#include <assert.h>
#include <stdint.h>
#include <stdio.h>

#include "../firmware/src/config/sd_config.h"
#include "../firmware/src/drivers/sd_spi.h"
#include "../firmware/src/storage/sd_card.h"

static uint64_t now_us;
static uint64_t command_us;
static uint32_t speed;
static uint32_t token_delay;
static uint32_t position;
static uint32_t payload_left;
static unsigned attempts;
static uint8_t selected;
static uint8_t retry_only;
static uint8_t removed;
static uint8_t writing;
static uint8_t write_timeout;
static uint8_t hold_write_busy;
static uint8_t frozen_wait;
static unsigned wait_polls;
static unsigned total_wait_polls;
static unsigned rescue_polls;
static uint8_t fail_ready_transport;
static unsigned started_commands;
static unsigned configured_speeds;
static uint8_t keep_busy;
static uint64_t operation_limit;
static uint64_t payload_deadline;
static unsigned write_payloads;
static unsigned stop_tokens;
static unsigned supplied;
static uint8_t reject_multi;
static uint8_t expire_on_stop;
static uint8_t verify_sector[SD_BLOCK_SIZE];

uint64_t hal_time_us(void) { return now_us; }
void hal_sleep_ms(uint32_t ms) { now_us += ms * 1000U; }
uint8_t fat32_card_is_sdhc(void) { return 1U; }
void fat32_card_reset_state(void) {}
void fat32_card_set_sdhc(uint8_t value) { (void)value; }
void fat32_card_set_present(uint8_t value) { (void)value; }
uint8_t fat32_probe_silent(void) { return 1U; }
uint8_t *fat32_verify_scratch(void) { return verify_sector; }

void sd_spi_cs_high(void) { selected = 0U; }
void sd_spi_config(uint32_t hz) { assert(!selected); speed = hz; configured_speeds++; }
void sd_spi_board_init(uint32_t hz) { sd_spi_config(hz); }

void sd_spi_cs_low(void)
{
    assert(speed == (attempts && !reject_multi ? SD_RUN_CLK_HZ / 2U : SD_RUN_CLK_HZ));
    selected = 1U;
    position = payload_left = wait_polls = 0U;
    attempts++;
    command_us = now_us;
}

int sd_spi_xfer(uint8_t out)
{
    if(!frozen_wait)
        now_us += 3U;
    if(!selected || removed)
        return 0xffU;
    uint32_t step = position++;
    if(keep_busy && step >= 1U)
        return 0;
    if(fail_ready_transport && step == 1U)
        return -1;
    if((frozen_wait == 1U && step >= 1U) ||
       (frozen_wait == 2U && step >= 9U))
    {
        total_wait_polls++;
        /* Let the old implementation stop eventually so the oracle can report it. */
        if(++wait_polls == rescue_polls)
            now_us += SD_WRITE_TIMEOUT_US;
        return frozen_wait == 1U ? 0U : 0xffU;
    }
    if(step == 2U)
    {
        assert(out == (0x40U | (writing == 2U ? 25U : writing ? 24U : 17U)));
        started_commands++;
    }
    if(step < 8U)
        return 0xffU;
    if(step == 8U && writing == 2U && reject_multi)
    {
        writing = 1U;
        return 0x04U;
    }
    if(step == 8U)
        return 0U;
    if(writing == 2U)
    {
        if(out == 0xfdU)
        {
            assert(!stop_tokens);
            stop_tokens++;
            if(expire_on_stop)
                now_us = operation_limit;
            return 0xffU;
        }
        if(stop_tokens)
        {
            assert(out == 0xffU);
            return 0xffU;
        }
        if(step == 11U || step == 17U)
            assert(out == 0xfcU);
        if(step == 14U || step == 20U)
            return 0x05U;
        if(step == 22U)
            assert(out == 0xfdU);
        return 0xffU;
    }
    if(writing)
    {
        if(step == 10U)
            assert(out == 0xfeU);
        if(step == 13U)
            return 0x05U;
        if(hold_write_busy && step >= 14U)
            return 0U;
        return 0xffU;
    }
    if(payload_left)
    {
        payload_left--;
        return 0xa5U;
    }
    if(now_us - command_us < token_delay || (retry_only && attempts == 1U))
        return 0xffU;
    payload_left = SD_BLOCK_SIZE + 2U;
    return 0xfeU;
}

int sd_spi_xfer_until(uint8_t out, uint64_t deadline_us)
{
    if(operation_limit && deadline_us > operation_limit)
    {
        assert(writing == 2U && (now_us >= operation_limit || write_payloads == 2U));
        assert(out == 0xfdU || out == 0xffU);
        assert(deadline_us - now_us <= SD_WRITE_TIMEOUT_US);
    }
    if(now_us >= deadline_us)
        return -1;
    return sd_spi_xfer(out);
}

uint8_t sd_spi_read_bytes(uint8_t *data, size_t size, uint64_t deadline_us)
{
    assert(!operation_limit || deadline_us <= operation_limit);
    payload_deadline = deadline_us;
    for(size_t i = 0U; i < size; i++)
    {
        if(now_us >= deadline_us)
            return 0U;
        int reply = sd_spi_xfer(0xffU);
        if(reply < 0)
            return 0U;
        data[i] = (uint8_t)reply;
    }
    return 1U;
}

uint8_t sd_spi_write_bytes(const uint8_t *data, size_t size, uint64_t deadline_us)
{
    assert(selected && size == SD_BLOCK_SIZE);
    assert(writing == 2U ? (position == 12U || position == 18U) : position == 11U);
    uint64_t local = now_us + SD_BLOCK_TRANSFER_TIMEOUT_US;
    assert(deadline_us == (operation_limit && operation_limit < local ? operation_limit : local));
    payload_deadline = deadline_us;
    for(size_t i = 0U; i < size; i++)
        assert(data[i] == (uint8_t)i);
    write_payloads++;
    if((write_timeout && attempts == 1U) || deadline_us - now_us <= 1024U)
    {
        now_us = deadline_us;
        return 0U;
    }
    now_us += 1024U;
    return 1U;
}

static const uint8_t *write_source(void *context, uint16_t index)
{
    assert(index == write_payloads);
    return context;
}

static const uint8_t *expire_second_sector(void *context, uint16_t index)
{
    assert(index == supplied);
    supplied++;
    if(index == 1U)
        now_us = operation_limit;
    return context;
}

static void reset(void)
{
    assert(!selected);
    now_us = 0U;
    attempts = 0U;
    speed = SD_RUN_CLK_HZ;
    token_delay = 9000U;
    retry_only = removed = 0U;
    writing = write_timeout = hold_write_busy = 0U;
    write_payloads = 0U;
    stop_tokens = supplied = reject_multi = expire_on_stop = 0U;
    frozen_wait = 0U;
    total_wait_polls = rescue_polls = 0U;
    fail_ready_transport = 0U;
    started_commands = 0U;
    configured_speeds = keep_busy = 0U;
    operation_limit = payload_deadline = 0U;
}

static void test_deadline(uint8_t *sector)
{
    reset();
    assert(!sd_card_read_block_until(42U, sector, 0U));
    assert(!attempts && !configured_speeds && !selected);

    reset();
    keep_busy = 1U;
    operation_limit = 10U;
    assert(!sd_card_read_block_until(42U, sector, operation_limit));
    assert(attempts == 1U && !started_commands && !configured_speeds && !selected);

    reset();
    retry_only = 1U;
    token_delay = 0U;
    operation_limit = 5000U;
    assert(!sd_card_read_block_until(42U, sector, operation_limit));
    assert(attempts == 1U && !configured_speeds && !selected && now_us <= operation_limit + 5U);
    printf("sd_deadline short=%llu attempts=%u elapsed=%llu\n",
           (unsigned long long)operation_limit, attempts, (unsigned long long)now_us);

    reset();
    retry_only = 1U;
    token_delay = 0U;
    operation_limit = 100040U;
    assert(!sd_card_read_block_until(42U, sector, operation_limit));
    assert(attempts == 1U && configured_speeds == 2U && !selected && speed == SD_RUN_CLK_HZ);

    reset();
    retry_only = 1U;
    token_delay = 0U;
    operation_limit = 105000U;
    assert(sd_card_read_block_until(42U, sector, operation_limit));
    assert(attempts == 2U && payload_deadline == operation_limit && !selected &&
           speed == SD_RUN_CLK_HZ);
    printf("sd_deadline retry=%llu attempts=%u payload_deadline=%llu\n",
           (unsigned long long)operation_limit, attempts, (unsigned long long)payload_deadline);

    reset();
    token_delay = 0U;
    operation_limit = 1000U;
    assert(!sd_card_read_block_until(42U, sector, operation_limit));
    assert(attempts == 1U && payload_deadline == operation_limit && !configured_speeds && !selected);

    reset();
    token_delay = 0U;
    operation_limit = 1569U;
    assert(!sd_card_read_block_until(42U, sector, operation_limit));
    /* Command and token consume ten bytes, followed by the payload and the first CRC byte. */
    assert(position == 10U + SD_BLOCK_SIZE + 1U && !configured_speeds && !selected);
    puts("SD_DEADLINE_OK expired ready token retry-recovery payload crc");
}

static void test_write_deadline(const uint8_t *sector)
{
    reset();
    writing = 1U;
    now_us = operation_limit = 10U;
    assert(sd_card_write_block_until(42U, sector, 0U, operation_limit) == HK_ERR_DEADLINE_EXCEEDED);
    assert(!attempts && !configured_speeds && !selected);

    reset();
    writing = 1U;
    operation_limit = 30U;
    assert(sd_card_write_block_until(42U, sector, 0U, operation_limit) == HK_ERR_DEADLINE_EXCEEDED);
    assert(started_commands == 1U && !write_payloads && !configured_speeds && !selected);

    reset();
    writing = 1U;
    operation_limit = 1000U;
    assert(sd_card_write_block_until(42U, sector, 0U, operation_limit) == HK_ERR_DEADLINE_EXCEEDED);
    assert(write_payloads == 1U && payload_deadline == operation_limit && !configured_speeds && !selected);

    reset();
    writing = hold_write_busy = 1U;
    operation_limit = 1100U;
    assert(sd_card_write_block_until(42U, sector, 0U, operation_limit) == HK_ERR_DEADLINE_EXCEEDED);
    assert(write_payloads == 1U && position > 14U && !configured_speeds && !selected);

    reset();
    writing = 1U;
    operation_limit = 1070U;
    assert(sd_card_write_block_until(42U, sector, 1U, operation_limit) == HK_ERR_DEADLINE_EXCEEDED);
    assert(started_commands == 1U && position == 15U && !configured_speeds && !selected);

    reset();
    writing = 1U;
    operation_limit = 2000U;
    assert(sd_card_write_block_until(42U, sector, 0U, operation_limit) == HK_OK);
    assert(write_payloads == 1U && payload_deadline == operation_limit && !configured_speeds && !selected);
}

int main(void)
{
    uint8_t sector[SD_BLOCK_SIZE];
    reset();
    assert(sd_card_read_block(42U, sector) && attempts == 1U);
    for(unsigned i = 0U; i < sizeof(sector); i++)
        assert(sector[i] == 0xa5U);

    reset();
    retry_only = 1U;
    assert(sd_card_read_block(42U, sector) && attempts == 2U);
    assert(now_us >= SD_READ_TIMEOUT_US && speed == SD_RUN_CLK_HZ);

    reset();
    token_delay = 2U * SD_READ_TIMEOUT_US;
    assert(!sd_card_read_block(42U, sector) && attempts == 2U);
    assert(now_us < 2U * SD_READ_TIMEOUT_US + 1000U);

    reset();
    removed = 1U;
    assert(!sd_card_read_block(42U, sector) && attempts == 2U);
    assert(now_us < 5000U);

    reset();
    frozen_wait = 1U;
    rescue_polls = 150000U;
    uint8_t ready_result = sd_card_read_block(42U, sector);
    unsigned ready_polls = total_wait_polls;
    assert(!selected && speed == SD_RUN_CLK_HZ);

    reset();
    frozen_wait = 2U;
    rescue_polls = 80000U;
    uint8_t token_result = sd_card_read_block(42U, sector);
    unsigned token_polls = total_wait_polls;
    assert(!selected && speed == SD_RUN_CLK_HZ);
    printf("frozen_sd ready=%u/%u token=%u/%u\n", ready_result, ready_polls, token_result, token_polls);
    fflush(stdout);
    assert(!ready_result && ready_polls == 262144U);
    assert(!token_result && token_polls == 131072U);

    reset();
    fail_ready_transport = 1U;
    assert(!sd_card_read_block(42U, sector));
    assert(attempts == 2U && started_commands == 0U && !selected && speed == SD_RUN_CLK_HZ);
    printf("sd_transport rejected_before_command=%u attempts=%u\n", !started_commands, attempts);

    test_deadline(sector);

    for(unsigned i = 0U; i < sizeof(sector); i++)
        sector[i] = (uint8_t)i;
    test_write_deadline(sector);
    reset();
    writing = 1U;
    assert(sd_card_write_block_fast(42U, sector));
    assert(write_payloads == 1U && attempts == 1U && !selected);

    reset();
    writing = write_timeout = 1U;
    assert(sd_card_write_block_fast(42U, sector));
    assert(write_payloads == 2U && attempts == 2U && !selected && speed == SD_RUN_CLK_HZ);

    reset();
    writing = 2U;
    assert(sd_card_write_run(42U, 2U, write_source, sector));
    assert(write_payloads == 2U && attempts == 1U && position == 25U && !selected && stop_tokens == 1U);

    reset();
    assert(sd_card_write_run_until(42U, 2U, expire_second_sector, sector, 0U) == HK_ERR_DEADLINE_EXCEEDED);
    assert(!attempts && !supplied && !selected);
    assert(sd_card_write_run_until(UINT32_MAX, 2U, write_source, sector, 10000U) == HK_ERR_INVALID_ARGUMENT);
    assert(!attempts && !selected);

    for(uint8_t fallback = 0U; fallback < 2U; ++fallback)
    {
        reset();
        writing = 2U;
        reject_multi = fallback;
        operation_limit = 10000U;
        assert(sd_card_write_run_until(42U, 2U, expire_second_sector, sector, operation_limit)
               == HK_ERR_DEADLINE_EXCEEDED);
        assert(supplied == 2U && write_payloads == 1U && payload_deadline == operation_limit);
        assert(!selected && !configured_speeds && attempts == 1U + fallback);
        assert(stop_tokens == 1U - fallback);
    }
    reset();
    writing = 2U;
    operation_limit = 10000U;
    assert(sd_card_write_run_until(42U, 2U, write_source, sector, operation_limit) == HK_OK);
    assert(payload_deadline == operation_limit && stop_tokens == 1U && write_payloads == 2U && !selected);

    reset();
    writing = 2U;
    expire_on_stop = 1U;
    operation_limit = 10000U;
    assert(sd_card_write_run_until(42U, 2U, write_source, sector, operation_limit)
           == HK_ERR_DEADLINE_EXCEEDED);
    assert(stop_tokens == 1U && write_payloads == 2U && !selected && attempts == 1U);
    return 0;
}
