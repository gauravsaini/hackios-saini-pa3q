##
#  Copyright (c) 2011 - 2022, ARM Limited. All rights reserved.
#  Copyright (c) 2014, Linaro Limited. All rights reserved.
#  Copyright (c) 2015 - 2020, Intel Corporation. All rights reserved.
#  Copyright (c) 2018, Bingxing Wang. All rights reserved.
#  Copyright (c) Microsoft Corporation.
#
#  SPDX-License-Identifier: BSD-2-Clause-Patent
##

################################################################################
#
# Defines Section - statements that will be processed to create a Makefile.
#
################################################################################
[Defines]
  PLATFORM_NAME                  = pa3q
  PLATFORM_GUID                  = 8F773EB0-D168-460C-AB89-9ACFCFCF095D
  PLATFORM_VERSION               = 0.1
  DSC_SPECIFICATION              = 0x00010005
  OUTPUT_DIRECTORY               = Build/pa3qPkg
  SUPPORTED_ARCHITECTURES        = AARCH64
  BUILD_TARGETS                  = RELEASE|DEBUG
  SKUID_IDENTIFIER               = DEFAULT
  FLASH_DEFINITION               = pa3qPkg/pa3q.fdf
  USE_CUSTOM_DISPLAY_DRIVER      = 0

  # SM8750 (Snapdragon 8 Elite / sun / Pakala)
  SOC_TYPE                       = 0

# UNVERIFIED/MISSING UPSTREAM SILICON PACKAGE:
# SM8750 requires PakalaPkg/PakalaPkg.dsc.inc (NOT SM8250 KonaPkg).
!include PakalaPkg/PakalaPkg.dsc.inc

[PcdsFixedAtBuild]
  #
  # DDR Memory (gunyah_hyp_region@80000000 in logs/pa3q-inspect/reserved-memory.txt)
  #
  gArmTokenSpaceGuid.PcdSystemMemoryBase|0x80000000

  #
  # UEFI Stack
  # UNVERIFIED: exact SM8750 stack base requires uefiplat.cfg from xbl_a (sdb1) / uefi_a (sdd21).
  #
  gArmPlatformTokenSpaceGuid.PcdCPUCoresStackBase|0x00000000
  gArmPlatformTokenSpaceGuid.PcdCPUCorePrimaryStackSize|0x40000

  #
  # SMBIOS
  #
  gSiliciumPkgTokenSpaceGuid.PcdSmbiosSystemManufacturer|"Samsung"
  gSiliciumPkgTokenSpaceGuid.PcdSmbiosSystemRetailModel|"pa3q"
  gSiliciumPkgTokenSpaceGuid.PcdSmbiosSystemModel|"Galaxy S25 Ultra"
  gSiliciumPkgTokenSpaceGuid.PcdSmbiosSystemRetailSku|"Galaxy_S25_Ultra_pa3q"
  gSiliciumPkgTokenSpaceGuid.PcdSmbiosSystemBoardModel|"Galaxy S25 Ultra"

  #
  # Simple Frame Buffer (verified via adb wm size / dumpsys display: PA3_S6E3HAF_AMB686HX01)
  #
  gSiliciumPkgTokenSpaceGuid.PcdFrameBufferWidth|1440
  gSiliciumPkgTokenSpaceGuid.PcdFrameBufferHeight|3120
  gSiliciumPkgTokenSpaceGuid.PcdFrameBufferColorDepth|32

  #
  # Platform PEI
  #
  gQcomPkgTokenSpaceGuid.PcdPlatformType|"LA"

[LibraryClasses]
  #
  # Memory Libraries
  #
  MemoryMapLib|pa3qPkg/Library/MemoryMapLib/MemoryMapLib.inf

  #
  # QCOM Libraries
  #
  ConfigurationMapLib|pa3qPkg/Library/ConfigurationMapLib/ConfigurationMapLib.inf

[Components]
  #
  # ACPI Tables
  #
  #pa3q/AcpiTables.inf
