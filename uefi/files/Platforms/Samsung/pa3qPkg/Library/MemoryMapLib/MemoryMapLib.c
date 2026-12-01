#include <Library/MemoryMapLib.h>

/*
 * Samsung Galaxy S25 Ultra (pa3q, SM-S938B) — Qualcomm SM8750 (sun / Pakala).
 *
 * Verified reserved-memory base addresses from logs/pa3q-inspect/reserved-memory.txt
 * (and docs/PA3Q.md):
 *   gunyah_hyp_region@80000000
 *   cpucp_pdp_region@81200000
 *   xbl_dtlog_region@81a00000
 *   aop_image_region@81c00000
 *   aop_cmd_db_region@81c60000
 *   aop_tme_uefi_merged_region@81c80000
 *   smem_region@81d00000
 *   pdp_ns_shared_region@81f00000
 *   cpucp_scandump_region@82000000
 *   pvm_fw_region@824a0000
 *   global_sync_region@82600000
 *   tz_stat_region@82700000
 *   qdss_apps_region@82800000
 *   mpss_region@8ba00000
 *   gpu_microcode_region@9b09a000
 *   cdsp_region@9d200000
 *   sec_xbl_ramdump@A7D00000
 *   xbl_ramdump_region@b8000000
 *   reg_dump_region@D7000000
 *   tz_merged_region@d8000000
 *   trust_ui_vm_dump@0xf37ff000
 *   trust_ui_vm_region@f3800000
 *   llcc_lpi_region@ff800000
 *   splash_region (base/size unverified; /sys/firmware/fdt blocked by EACCES(13))
 *   non_secure_display_region (base/size unverified)
 *
 * Verified SoC MMIO bases from logs/pa3q-inspect/soc-mmio.txt:
 *   0x00100000 (clock-controller), 0x01d84000 (ufshc), 0x088e0000 (qcom,msm-eud),
 *   0x0a600000 (ssusb), 0x0ae00000 (qcom,mdss_mdp), 0x0b220000 (interrupt-controller),
 *   0x0c42d000 (qcom,spmi), 0x0f000000 (pinctrl), 0x14680000 (qcom,msm-imem),
 *   0x15000000 (apps-smmu), 0x16800000 (timer).
 *
 * NOTE: SM8250 addresses MUST NOT be reused. In particular, trust_ui_vm_region@f3800000
 * sits inside the old payload/panic-log window, and exact region sizes, UEFI FD, and
 * XNU Payload require extracting uefiplat.cfg from xbl_a (sdb1) + uefi_a (sdd21) and pa3q.dtb.
 */

#ifndef PA3Q_MEMMAP_VERIFIED
#error "UNVERIFIED SM8750 memory map: region sizes, UEFI FD, and PAYLOAD_BASE require xbl_a/uefi_a uefiplat.cfg and pa3q.dtb (never reuse SM8250 values)"
#endif

STATIC
EFI_MEMORY_REGION_DESCRIPTOR
gMemoryDescriptor[] = {
  // Name, Address, Length, HobOption, ResourceType, ResourceAttribute, MemoryType, ArmAttribute
  // Verified SM8750 reserved-memory bases (sizes supplied by verified PA3Q_* macros once uefiplat.cfg + DTB are extracted)
  {"Gunyah HYP",         0x80000000, PA3Q_GUNYAH_HYP_SIZE, AddMem, SYS_MEM, SYS_MEM_CAP, Reserv, WRITE_BACK_XN},
  {"XBL DTLog",          0x81A00000, PA3Q_XBL_DTLOG_SIZE,  AddMem, MEM_RES, UNCACHEABLE, Reserv, UNCACHED_UNBUFFERED_XN},
  {"AOP Image",          0x81C00000, PA3Q_AOP_IMG_SIZE,    AddMem, MEM_RES, UNCACHEABLE, Reserv, UNCACHED_UNBUFFERED_XN},
  {"AOP CMD DB",         0x81C60000, PA3Q_AOP_CMDDB_SIZE,  AddMem, MEM_RES, UNCACHEABLE, Reserv, UNCACHED_UNBUFFERED_XN},
  {"AOP TME UEFI",       0x81C80000, PA3Q_AOP_TME_SIZE,    AddMem, MEM_RES, UNCACHEABLE, Reserv, UNCACHED_UNBUFFERED_XN},
  {"SMEM",               0x81D00000, PA3Q_SMEM_SIZE,       AddMem, MEM_RES, UNCACHEABLE, Reserv, UNCACHED_UNBUFFERED_XN},
  {"Trust UI VM Dump",   0xF37FF000, PA3Q_TUIVM_DUMP_SIZE, AddMem, MEM_RES, UNCACHEABLE, Reserv, UNCACHED_UNBUFFERED_XN},
  {"Trust UI VM",        0xF3800000, PA3Q_TUIVM_SIZE,      AddMem, MEM_RES, UNCACHEABLE, Reserv, UNCACHED_UNBUFFERED_XN},
  {"UEFI FD",            PA3Q_FD_BASE, PA3Q_FD_SIZE,       AddMem, SYS_MEM, SYS_MEM_CAP, BsData, WRITE_BACK},
  {"XNU Payload",        PA3Q_PAYLOAD_BASE, PA3Q_PAYLOAD_SIZE, AddMem, SYS_MEM, SYS_MEM_CAP, Reserv, WRITE_BACK_XN},

  // Verified SM8750 MMIO bases (logs/pa3q-inspect/soc-mmio.txt)
  {"IMEM Base",          0x14680000, PA3Q_IMEM_SIZE,       NoHob,  MMAP_IO, INITIALIZED, Conv,   NS_DEVICE},
  {"UFS HC",             0x01D84000, PA3Q_UFSHC_SIZE,      AddDev, MMAP_IO, UNCACHEABLE, MmIO,   NS_DEVICE},
  {"EUD",                0x088E0000, PA3Q_EUD_SIZE,        AddDev, MMAP_IO, UNCACHEABLE, MmIO,   NS_DEVICE},
  {"SSUSB",              0x0A600000, PA3Q_SSUSB_SIZE,      AddDev, MMAP_IO, UNCACHEABLE, MmIO,   NS_DEVICE},
  {"MDSS MDP",           0x0AE00000, PA3Q_MDSS_SIZE,       AddDev, MMAP_IO, UNCACHEABLE, MmIO,   NS_DEVICE},
  {"GICv3",              0x0B220000, PA3Q_GIC_SIZE,        AddDev, MMAP_IO, UNCACHEABLE, MmIO,   NS_DEVICE},
  {"SPMI",               0x0C42D000, PA3Q_SPMI_SIZE,       AddDev, MMAP_IO, UNCACHEABLE, MmIO,   NS_DEVICE},
  {"TLMM",               0x0F000000, PA3Q_TLMM_SIZE,       AddDev, MMAP_IO, UNCACHEABLE, MmIO,   NS_DEVICE},
  {"APPS SMMU",          0x15000000, PA3Q_SMMU_SIZE,       AddDev, MMAP_IO, UNCACHEABLE, MmIO,   NS_DEVICE},
  {"QTimer",             0x16800000, PA3Q_TIMER_SIZE,      AddDev, MMAP_IO, UNCACHEABLE, MmIO,   NS_DEVICE}
};

VOID
GetMemoryMap (
  OUT EFI_MEMORY_REGION_DESCRIPTOR **MemoryDescriptor,
  OUT UINT8                         *MemoryDescriptorCount)
{
  // Pass Data
  *MemoryDescriptor      = gMemoryDescriptor;
  *MemoryDescriptorCount = ARRAY_SIZE (gMemoryDescriptor);
}
