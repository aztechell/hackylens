#include "surface_private.h"

#include <string.h>

/* Native rendering is serialized by the foreground runtime. Only its current
 * callback can use the transaction, regardless of where its state is stored. */
static hk_app_runtime_surface_t *s_active_surface;
static hk_app_surface_t s_last_token;

static hk_app_runtime_surface_t *lookup_surface(hk_app_surface_t token)
{
    return token && token == s_last_token ? s_active_surface : NULL;
}

hk_result_t hk_app_surface_private_init(
    hk_app_runtime_surface_t *surface,
    uint32_t context_generation,
    const hk_display_info_t *info,
    const hk_app_surface_ops_t *ops)
{
    if(!surface || !info || !ops || !ops->invalidate || !ops->clear ||
       !ops->fill_rect || !ops->stroke_rect || !ops->text || !ops->blit ||
       context_generation == 0U ||
       info->struct_size < sizeof(*info) ||
       info->struct_version != HK_DISPLAY_INFO_VERSION)
        return HK_ERR_INVALID_ARGUMENT;
    memset(surface, 0, sizeof(*surface));
    surface->context_generation = context_generation;
    surface->info = *info;
    surface->ops = *ops;
    surface->valid = 1U;
    return HK_OK;
}

void hk_app_surface_private_invalidate(hk_app_runtime_surface_t *surface)
{
    if(!surface)
        return;
    if(s_active_surface == surface)
        hk_app_surface_private_deactivate();
    surface->valid = 0U;
    surface->ops = (hk_app_surface_ops_t){0};
}

hk_result_t hk_app_surface_private_activate(
    hk_app_runtime_surface_t *surface, uint32_t context_generation, hk_app_surface_t *token)
{
    if(s_active_surface)
        return HK_ERR_INVALID_STATE;
    if(!token)
        return HK_ERR_INVALID_ARGUMENT;
    if(!surface || !surface->valid || surface->context_generation != context_generation)
        return HK_ERR_STALE_HANDLE;
    if(s_last_token == UINT64_MAX)
        return HK_ERR_LIMIT;
    *token = ++s_last_token;
    s_active_surface = surface;
    return HK_OK;
}

void hk_app_surface_private_deactivate(void)
{
    s_active_surface = NULL;
}

hk_result_t hk_app_surface_get_info(hk_app_surface_t token, hk_display_info_t *info)
{
    if(!info)
        return HK_ERR_INVALID_ARGUMENT;
    const hk_app_runtime_surface_t *surface = lookup_surface(token);
    if(!surface)
        return HK_ERR_STALE_HANDLE;
    *info = surface->info;
    return HK_OK;
}

hk_result_t hk_app_surface_private_invalidate_region(
    hk_app_runtime_surface_t *surface, const hk_display_rect_t *region)
{
    if(!surface || !surface->valid)
        return HK_ERR_STALE_HANDLE;
    hk_result_t result = surface->ops.invalidate(surface->ops.user, region);
    if(result == HK_OK)
        surface->invalidated = 1U;
    return result;
}

hk_result_t hk_app_surface_invalidate(hk_app_surface_t token, const hk_display_rect_t *region)
{
    return hk_app_surface_private_invalidate_region(lookup_surface(token), region);
}

#define HK_APP_SURFACE_CALL(name, ...)                                      \
    do                                                                      \
    {                                                                       \
        hk_app_runtime_surface_t *surface = lookup_surface(token);          \
        if(!surface)                                                        \
            return HK_ERR_STALE_HANDLE;                                     \
        return surface->ops.name(surface->ops.user, __VA_ARGS__);            \
    } while(0)

hk_result_t hk_app_surface_clear(hk_app_surface_t token, uint16_t rgb565)
{
    HK_APP_SURFACE_CALL(clear, rgb565);
}

hk_result_t hk_app_surface_fill_rect(
    hk_app_surface_t token,
    const hk_display_rect_t *rect, uint16_t rgb565)
{
    if(!rect)
        return HK_ERR_INVALID_ARGUMENT;
    HK_APP_SURFACE_CALL(fill_rect, rect, rgb565);
}

hk_result_t hk_app_surface_stroke_rect(
    hk_app_surface_t token,
    const hk_display_rect_t *rect, uint16_t rgb565)
{
    if(!rect)
        return HK_ERR_INVALID_ARGUMENT;
    HK_APP_SURFACE_CALL(stroke_rect, rect, rgb565);
}

hk_result_t hk_app_surface_text(
    hk_app_surface_t token,
    const hk_display_rect_t *bounds, const char *utf8,
    uint32_t size_bytes, uint16_t rgb565)
{
    if(!bounds || !utf8)
        return HK_ERR_INVALID_ARGUMENT;
    HK_APP_SURFACE_CALL(text, bounds, utf8, size_bytes, rgb565);
}

hk_result_t hk_app_surface_blit(
    hk_app_surface_t token,
    const hk_display_rect_t *destination,
    const hk_buffer_view_t *pixels, uint32_t pixel_format)
{
    if(!destination || !pixels)
        return HK_ERR_INVALID_ARGUMENT;
    HK_APP_SURFACE_CALL(blit, destination, pixels, pixel_format);
}

hk_result_t hk_app_surface_lock(hk_app_surface_t token, hk_display_surface_t *pixels)
{
    if(!pixels)
        return HK_ERR_INVALID_ARGUMENT;
    hk_app_runtime_surface_t *surface = lookup_surface(token);
    if(!surface)
        return HK_ERR_STALE_HANDLE;
    if(!surface->ops.lock)
        return HK_ERR_FEATURE_UNAVAILABLE;
    return surface->ops.lock(surface->ops.user, pixels);
}

#undef HK_APP_SURFACE_CALL
