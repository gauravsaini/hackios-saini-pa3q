#ifndef CORE_ENTITLEMENTS_V2_KERNEL_H
#define CORE_ENTITLEMENTS_V2_KERNEL_H

#include <CoreEntitlements/V2/API.h>
#include <CoreEntitlements/CoreEntitlementsPriv.h>

typedef struct coreentitlements_kernel_api {
    uint32_t version;
    CEReturn_t (*contextGetLegacyContext)(const CEContext_t *ctx, const void **legacy_ctx);
    CEReturn_t (*contextValueForKey)(const CEContext_t *ctx, const char *key, CEElement_t *out);
    CEReturn_t (*elementMatchBool)(const CEElement_t *elem, bool expected);
    CEReturn_t (*elementGetCEBuffer)(const CEElement_t *elem, CEBuffer_t *out);
    CEReturn_t (*contextInitWithTypeLegacy)(
        CERuntime_t rt,
        CEContextType_t type,
        CEContext_t *ctx,
        const uint8_t *data,
        size_t length);
    CEReturn_t (*contextCheckAcceleration)(const CEContext_t *ctx);
    CEReturn_t (*contextEvaluateAcceleration)(const CEContext_t *ctx, size_t *out_length);
    CEReturn_t (*contextAccelerate)(CEContext_t *ctx);
} CEKernelAPI_t;

#endif /* CORE_ENTITLEMENTS_V2_KERNEL_H */
