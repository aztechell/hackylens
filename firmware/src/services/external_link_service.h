#ifndef HK_EXTERNAL_LINK_SERVICE_H
#define HK_EXTERNAL_LINK_SERVICE_H

#include <stddef.h>
#include <stdint.h>
#include <hackylens/capability/external_link.h>

#include "external_link_types.h"

#define EXTERNAL_LINK_I2C_ADDRESS 0x32U

void external_link_service_init(external_link_transport_t transport);
uint8_t external_link_service_has_connector_choice(void);
hk_result_t external_link_service_set_connector(external_link_connector_t connector);
hk_result_t external_link_service_set_config(external_link_transport_t transport,
                                             external_link_uart_speed_t speed);
external_link_transport_t external_link_service_transport(void);
uint32_t external_link_service_uart_baud(void);
/* Yield the connector to one foreground session. Return it after retiring
 * that same session so the default protocol can resume. */
hk_result_t external_link_service_claim(uint64_t features, hk_external_link_t *session);
void external_link_service_restore(const hk_external_link_t *session);
void external_link_service_tick(void);
uint8_t external_link_service_handle_debug_command(const char *command);
void external_link_service_format_info(char *line, size_t line_size);

#endif
