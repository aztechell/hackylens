#include "micropython_binding_transport.h"
#include "../core/shared_buffer.h"

/* Both cores use the uncached alias. Cached globals must not share its tail. */
_Static_assert(sizeof(micropython_binding_control_t) % 64U == 0U,
               "binding control must occupy complete cache lines");
static micropython_binding_control_t g_control_storage;

micropython_binding_control_t *micropython_binding_transport_control(void)
{
    return hk_shared_buffer_uncached(&g_control_storage);
}

void micropython_binding_transport_fence(void)
{
    __sync_synchronize();
}
