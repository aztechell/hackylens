#include "sd_spi.h"

#include "board_config.h"

#include "../internal/hk_board_port.h"
#include "hal_gpio.h"
#include "hal_spi.h"

void sd_spi_cs_high(void)
{
    hal_gpiohs_write(GPIOHS_SD_CS, 1);
}

void sd_spi_cs_low(void)
{
    hal_gpiohs_write(GPIOHS_SD_CS, 0);
}

void sd_spi_config(uint32_t hz)
{
    hal_spi_fifo_config(SD_SPI, hz, SD_SPI_CS);
}

int sd_spi_xfer(uint8_t out)
{
    return sd_spi_xfer_until(out, UINT64_MAX);
}

int sd_spi_xfer_until(uint8_t out, uint64_t deadline_us)
{
    uint8_t received;
    return hal_spi_fifo_xfer_u8_until(SD_SPI, out, &received, deadline_us) ? received : -1;
}

uint8_t sd_spi_read_bytes(uint8_t *data, size_t size, uint64_t deadline_us)
{
    return hal_spi_fifo_read_bytes(SD_SPI, data, size, deadline_us);
}

uint8_t sd_spi_write_bytes(const uint8_t *data, size_t size, uint64_t deadline_us)
{
    return hal_spi_fifo_write_bytes(SD_SPI, data, size, deadline_us);
}

void sd_spi_board_init(uint32_t init_hz)
{
    hk_board_ops.sd_prepare();
    sd_spi_cs_high();
    sd_spi_config(init_hz);
}
