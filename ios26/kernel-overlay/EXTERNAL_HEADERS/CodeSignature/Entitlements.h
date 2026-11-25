/* Standalone SWEET compatibility constants, as supplied by dxb's
 * patches/15.0/entitlements.patch at bd88697145b2d8008bbed951fef99795308262f0.
 * These names are used by kern_exec.c and necp_client.c. */
#ifndef SWEET_CODESIGNATURE_ENTITLEMENTS_H
#define SWEET_CODESIGNATURE_ENTITLEMENTS_H
#define kCSWebBrowserNetworkEntitlement "com.apple.developer.web-browser-engine.networking"
#define kCSWebBrowserWebContentEntitlement "com.apple.developer.web-browser-engine.webcontent"
#define kCSWebBrowserGPUEntitlement "com.apple.developer.web-browser-engine.rendering"
#define kCSWebBrowserHostEntitlement "com.apple.developer.web-browser-engine.host"
#endif
