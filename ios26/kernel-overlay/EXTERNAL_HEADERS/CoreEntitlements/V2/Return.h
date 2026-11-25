#ifndef CORE_ENTITLEMENTS_V2_RETURN_H
#define CORE_ENTITLEMENTS_V2_RETURN_H

#include <stdint.h>

typedef uint32_t CEReturn_t;

enum {
    kCEReturnSuccess = 0,
    kCEReturnError = 1,
    kCEReturnV1NotEligibleForAcceleration = 2,
};

#endif /* CORE_ENTITLEMENTS_V2_RETURN_H */
