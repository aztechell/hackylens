#include "internal/fat32_state_private.h"

#include <stddef.h>

#include <stdio.h>
#include <string.h>

#include "../config/sd_config.h"
#include "fat32_volume.h"
#include "sd_card.h"

#include "../drivers/sd_spi.h"
#include "hal_time.h"

static void sd_deselect(void)
{
    sd_spi_cs_high();
    sd_spi_xfer(0xFF);
}

static uint8_t sd_wait_window_open(uint64_t start, uint64_t deadline)
{
    uint64_t now = hal_time_us();
    return now >= start && now < deadline;
}

static uint64_t sd_phase_deadline(uint64_t start, uint64_t duration, uint64_t deadline)
{
    if(start >= deadline || deadline - start <= duration)
        return deadline;
    return start + duration;
}

static uint8_t sd_block_deadline(uint64_t *deadline)
{
    uint64_t now = hal_time_us();
    if(now >= UINT64_MAX - SD_BLOCK_TRANSFER_TIMEOUT_US)
        return 0U;
    *deadline = now + SD_BLOCK_TRANSFER_TIMEOUT_US;
    return 1U;
}

static uint8_t sd_wait_ready(uint64_t operation_deadline)
{
    uint64_t start = hal_time_us();
    uint64_t deadline = sd_phase_deadline(start, SD_WRITE_TIMEOUT_US, operation_deadline);

    for(uint32_t i = 0U; i < SD_READY_MAX_POLLS && sd_wait_window_open(start, deadline); i++)
    {
        int reply = sd_spi_xfer_until(0xFF, deadline);
        if(reply == 0xFF)
            return 1U;
        if(reply < 0)
            break;
    }
    return 0U;
}

static uint8_t sd_command(uint8_t cmd, uint32_t arg, uint8_t crc, uint8_t *extra,
                          uint8_t extra_len, uint8_t release, uint64_t deadline)
{
    uint8_t r1 = 0xFF;
    const uint8_t packet[] = {
        (uint8_t)(0x40U | cmd), (uint8_t)(arg >> 24), (uint8_t)(arg >> 16),
        (uint8_t)(arg >> 8), (uint8_t)arg, crc,
    };

    if(hal_time_us() >= deadline)
        return r1;
    sd_spi_cs_low();
    if(sd_spi_xfer_until(0xFF, deadline) < 0 || (cmd != 0 && !sd_wait_ready(deadline)))
        goto done;
    for(size_t i = 0; i < sizeof(packet); i++)
        if(sd_spi_xfer_until(packet[i], deadline) < 0)
            goto done;

    for(uint16_t i = 0; i < SD_CMD_TIMEOUT; i++)
    {
        int reply = sd_spi_xfer_until(0xFF, deadline);
        if(reply < 0)
            goto done;
        if(!(reply & 0x80U))
        {
            r1 = (uint8_t)reply;
            break;
        }
    }

    if(r1 != 0xFF && extra)
    {
        for(uint8_t i = 0; i < extra_len; i++)
        {
            int reply = sd_spi_xfer_until(0xFF, deadline);
            if(reply < 0)
            {
                r1 = 0xFF;
                break;
            }
            extra[i] = (uint8_t)reply;
        }
    }

done:
    if(release || r1 != 0U)
        sd_deselect();
    return r1;
}

static uint8_t sd_read_block_once(uint32_t lba, uint8_t *dst, uint64_t operation_deadline)
{
    uint32_t arg = fat32_card_is_sdhc() ? lba : lba * SD_BLOCK_SIZE;
    uint8_t r1 = sd_command(17, arg, 0x01, NULL, 0, 0, operation_deadline);

    if(r1 != 0x00)
        return 0U;

    uint64_t start = hal_time_us();
    uint64_t token_deadline = sd_phase_deadline(start, SD_READ_TIMEOUT_US, operation_deadline);
    for(uint32_t i = 0U; i < SD_READ_TOKEN_MAX_POLLS && sd_wait_window_open(start, token_deadline); i++)
    {
        int token = sd_spi_xfer_until(0xFF, token_deadline);
        if(token == 0xFE)
        {
            uint64_t payload_start = hal_time_us();
            uint64_t deadline = sd_phase_deadline(payload_start, SD_BLOCK_TRANSFER_TIMEOUT_US,
                                                 operation_deadline);
            uint8_t result = payload_start < deadline &&
                sd_spi_read_bytes(dst, SD_BLOCK_SIZE, deadline) &&
                sd_spi_xfer_until(0xFF, operation_deadline) >= 0 &&
                sd_spi_xfer_until(0xFF, operation_deadline) >= 0 &&
                hal_time_us() < operation_deadline;
            sd_deselect();
            return result;
        }
        if(token < 0 || (token && token < 0x10))
            break;
    }

    sd_deselect();
    return 0;
}

static uint8_t sd_retry_bus(uint64_t deadline)
{
    if(hal_time_us() >= deadline)
        return 0U;
    sd_spi_cs_high();
    sd_spi_config(SD_RUN_CLK_HZ / 2U);
    for(uint8_t i = 0U; i < 8U; i++)
        if(sd_spi_xfer_until(0xFF, deadline) < 0)
            return 0U;
    return 1U;
}

uint8_t sd_card_read_block(uint32_t lba, uint8_t *dst)
{
    return sd_card_read_block_until(lba, dst, UINT64_MAX);
}

uint8_t sd_card_read_block_until(uint32_t lba, uint8_t *dst, uint64_t deadline)
{
    if(sd_read_block_once(lba, dst, deadline))
        return 1U;
    if(hal_time_us() >= deadline)
        return 0U;
    uint8_t result = sd_retry_bus(deadline) && sd_read_block_once(lba, dst, deadline);
    sd_spi_config(SD_RUN_CLK_HZ);
    return result;
}

static uint8_t sd_write_payload(uint8_t token, const uint8_t *src)
{
    uint64_t deadline;
    if(sd_spi_xfer(0xFF) < 0 || sd_spi_xfer(token) < 0 ||
       !sd_block_deadline(&deadline) || !sd_spi_write_bytes(src, SD_BLOCK_SIZE, deadline) ||
       sd_spi_xfer(0xFF) < 0 || sd_spi_xfer(0xFF) < 0)
        return 0xffU;

    for(uint8_t i = 0; i < 64; i++)
    {
        int response = sd_spi_xfer(0xFF);
        if(response < 0)
            break;
        if(response != 0xffU)
            return (uint8_t)response;
    }
    return 0xffU;
}

static uint8_t sd_write_block_checked(uint32_t lba, const uint8_t *src, uint8_t verify)
{
    uint32_t arg = fat32_card_is_sdhc() ? lba : lba * SD_BLOCK_SIZE;
    uint8_t r1 = sd_command(24, arg, 0x01, NULL, 0, 0, UINT64_MAX);
    uint8_t response;

    if(r1 != 0x00)
    {
        printf("[SD] CMD24 command failed lba=%u r1=0x%02X\r\n", lba, r1);
        return 0;
    }

    response = sd_write_payload(0xfeU, src);
    if((response & 0x1FU) != 0x05)
    {
        sd_deselect();
        printf("[SD] CMD24 data reject lba=%u resp=0x%02X\r\n", lba, response);
        return 0;
    }

    if(sd_wait_ready(UINT64_MAX))
    {
        sd_deselect();
        if(!verify)
            return 1;
        uint8_t *verify_sector = fat32_verify_scratch();
        if(!sd_read_block_once(lba, verify_sector, UINT64_MAX))
        {
            printf("[SD] CMD24 verify read failed lba=%u\r\n", lba);
            return 0;
        }
        if(memcmp(src, verify_sector, SD_BLOCK_SIZE) != 0)
        {
            printf("[SD] CMD24 verify mismatch lba=%u\r\n", lba);
            return 0;
        }
        return 1;
    }

    sd_deselect();
    printf("[SD] CMD24 busy timeout lba=%u\r\n", lba);
    return 0;
}

static uint8_t sd_write_block(uint32_t lba, const uint8_t *src, uint8_t verify)
{
    if(sd_write_block_checked(lba, src, verify))
        return 1U;
    uint8_t result = sd_retry_bus(UINT64_MAX) && sd_write_block_checked(lba, src, verify);
    sd_spi_config(SD_RUN_CLK_HZ);
    return result;
}

uint8_t sd_card_write_block(uint32_t lba, const uint8_t *src)
{
    return sd_write_block(lba, src, 1U);
}

uint8_t sd_card_write_block_fast(uint32_t lba, const uint8_t *src)
{
    return sd_write_block(lba, src, 0U);
}

uint8_t sd_card_write_run(uint32_t lba, uint16_t count,
                          sd_block_source_t source, void *context)
{
    if(!source || !count || lba > UINT32_MAX - (count - 1U))
        return 0U;

    if(count > 1U)
    {
        uint32_t arg = fat32_card_is_sdhc() ? lba : lba * SD_BLOCK_SIZE;
        uint8_t response = sd_command(25U, arg, 0x01U, NULL, 0U, 0U, UINT64_MAX);
        if(response == 0U)
        {
            uint16_t written = 0U;
            while(written < count && sd_wait_ready(UINT64_MAX))
            {
                const uint8_t *data = source(context, written);
                if(!data || (sd_write_payload(0xfcU, data) & 0x1fU) != 0x05U)
                    break;
                written++;
            }
            uint8_t ready = sd_wait_ready(UINT64_MAX);
            /* SPI Stop Tran token for CMD25. */
            ready = ready && sd_spi_xfer(0xfdU) >= 0 &&
                sd_spi_xfer(0xffU) >= 0 && sd_wait_ready(UINT64_MAX);
            sd_deselect();
            if(written == count && ready)
                return 1U;
            printf("[SD] CMD25 incomplete lba=%u blocks=%u/%u\r\n", lba, written, count);
            return 0U;
        }
        if(response != 0x04U) /* Fall back only on an explicit illegal-command response. */
            return 0U;
    }

    for(uint16_t index = 0U; index < count; index++)
    {
        const uint8_t *data = source(context, index);
        if(!data || !sd_card_write_block_fast(lba + index, data))
            return 0U;
    }
    return 1U;
}

uint8_t sd_card_init(void)
{
    uint8_t r1;
    uint8_t r7[4] = {0};
    uint8_t ocr[4] = {0};
    uint8_t v2_card = 0;

    fat32_card_reset_state();
    sd_spi_board_init(SD_INIT_CLK_HZ);

    for(uint8_t i = 0; i < 12; i++)
        if(sd_spi_xfer(0xFF) < 0)
            return 0U;

    r1 = sd_command(0, 0, 0x95, NULL, 0, 1, UINT64_MAX);
    if(r1 != 0x01)
    {
        if(!fat32_probe_silent())
            printf("[SD] CMD0 failed r1=0x%02X\r\n", r1);
        return 0;
    }

    r1 = sd_command(8, 0x000001AAUL, 0x87, r7, sizeof(r7), 1, UINT64_MAX);
    if(r1 == 0x01 && r7[2] == 0x01 && r7[3] == 0xAA)
        v2_card = 1;

    for(uint16_t i = 0; i < 1000; i++)
    {
        (void)sd_command(55, 0, 0x01, NULL, 0, 1, UINT64_MAX);
        r1 = sd_command(41, v2_card ? 0x40000000UL : 0, 0x01, NULL, 0, 1, UINT64_MAX);
        if(r1 == 0x00)
            break;
        hal_sleep_ms(1);
    }
    if(r1 != 0x00)
    {
        if(!fat32_probe_silent())
            printf("[SD] ACMD41 failed r1=0x%02X\r\n", r1);
        return 0;
    }

    r1 = sd_command(58, 0, 0x01, ocr, sizeof(ocr), 1, UINT64_MAX);
    if(r1 == 0xFFU)
        return 0U;
    if(r1 == 0x00 && (ocr[0] & 0x40U))
        fat32_card_set_sdhc(1);
    if(!fat32_card_is_sdhc() &&
       sd_command(16, SD_BLOCK_SIZE, 0x01, NULL, 0, 1, UINT64_MAX) == 0xFFU)
        return 0U;

    sd_spi_config(SD_RUN_CLK_HZ);
    fat32_card_set_present(1);
    printf("[SD] card init ok type=%s\r\n", fat32_card_is_sdhc() ? "SDHC" : "SDSC");
    return 1;
}
