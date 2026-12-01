#include <Library/ConfigurationMapLib.h>

/*
 * Samsung Galaxy S25 Ultra (pa3q, SM-S938B) — Qualcomm SM8750 (sun).
 * Verified hardware facts from logs/pa3q-inspect/:
 *   NumCpus / NumActiveCores / MaxCoreCnt = 8 (6x Oryon + 2x Oryon Prime)
 *   SharedIMEMBase region = 0x14680000 (14680000.qcom,msm-imem; exact cookie offset unverified)
 *   EUD region = 0x088E0000 (88e0000.qcom,msm-eud; exact enable register offset unverified)
 * Remaining SM8750 uefiplat.cfg parameters require extracted xbl_a (sdb1) + uefi_a (sdd21).
 */

#ifndef PA3Q_CONFIGMAP_VERIFIED
#error "UNVERIFIED SM8750 configuration map: uefiplat.cfg offsets require extracted xbl_a/uefi_a"
#endif

STATIC
EFI_CONFIGURATION_ENTRY_DESCRIPTOR
gConfigurationDescriptor[] = {
  {"NumCpus", 8},
  {"NumActiveCores", 8},
  {"MaxCoreCnt", 8},
  {"SharedIMEMBaseAddr", PA3Q_SHARED_IMEM_BASE_ADDR},
  {"EUDEnableAddr", PA3Q_EUD_ENABLE_ADDR},
  {"DloadCookieAddr", PA3Q_DLOAD_COOKIE_ADDR},
  {"DloadCookieValue", PA3Q_DLOAD_COOKIE_VALUE},
  {"EnableUfsIOC", 1},
  {"EnableMultiThreading", 1},
  {"EarlyInitCoreCnt", 1}
};

VOID
GetConfigurationMap (
  OUT EFI_CONFIGURATION_ENTRY_DESCRIPTOR **ConfigurationDescriptor,
  OUT UINT8                               *ConfigurationDescriptorCount)
{
  // Pass Data
  *ConfigurationDescriptor      = gConfigurationDescriptor;
  *ConfigurationDescriptorCount = ARRAY_SIZE (gConfigurationDescriptor);
}
