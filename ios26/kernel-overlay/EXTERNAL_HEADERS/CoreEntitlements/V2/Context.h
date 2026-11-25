#ifndef CORE_ENTITLEMENTS_V2_CONTEXT_H
#define CORE_ENTITLEMENTS_V2_CONTEXT_H

#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#include <CoreEntitlements/CoreEntitlements.h>

typedef enum {
    kCEContextTypeEntitlements = 0,
    kCEContextTypeProvisioningProfile = 1,
    kCEContextTypeProvisioningProfileEntitlements = 2,
} CEContextType_t;

typedef struct _CEContext {
    void *opaque[8];
} CEContext_t;

typedef struct _CEElement {
    void *opaque[4];
} CEElement_t;

typedef CEBuffer CEBuffer_t;

#endif /* CORE_ENTITLEMENTS_V2_CONTEXT_H */
