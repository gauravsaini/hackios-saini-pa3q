# Samsung Galaxy S25 Ultra (pa3q, SM-S938B)

Target device profile and hardware inspection record for the Qualcomm Snapdragon 8 Elite (`SM8750` / `sun`) port of HackiOS/XNU (Stage-1 early-boot & platform bring-up on iOS 16.5 `xnu-8796.121.2`).

The connected unit (`SM-S938B`, codename `pa3q`, `ro.product.name=pa3qxxx`) is **bootloader-locked** (`ro.boot.flash.locked=1`, `verifiedbootstate=green`, `vbmeta.device_state=locked`, `warranty_bit=0`) and **non-rooted** (`uid=2000(shell)`, SELinux `Enforcing`, `su` absent). All hardware facts below were captured non-destructively via `tools/android/pa3q-inspect.sh` and the freestanding static ARM64 probe `tools/android/pa3q-probe.c` running in `/data/local/tmp` under `u:r:shell:s0`.

---

## 1. Live ADB Device & ELF Probe Capture (Verbatim Facts)

### 1.1 Device, SoC, Firmware & Lock State (`logs/pa3q-inspect/device-props.txt`)

```text
uid=2000(shell) gid=2000(shell) ... context=u:r:shell:s0
Linux localhost 6.6.127-android15-8-p87b1ce1-abogkiS938BXXUDDZJB-4k #1 SMP PREEMPT Mon Oct 19 08:36:50 UTC 2026 aarch64 Toybox
getenforce=Enforcing
which_su=not_found

ro.product.device=pa3q
ro.product.model=SM-S938B
ro.product.name=pa3qxxx
ro.product.board=sun
ro.board.platform=sun
ro.soc.manufacturer=QTI
ro.soc.model=SM8750
ro.boot.bootdevice=1d84000.ufshc
ro.build.version.release=17
ro.build.version.sdk=37
ro.build.version.sdk_full=37.0
ro.build.version.oneui=90000
ro.product.cpu.pagesize.max=16384
ro.product.build.no_bionic_page_size_macro=true
getconf PAGESIZE=4096
ro.build.display.id=CP2A.260605.016.S938BXXUDDZJB
ro.build.fingerprint=samsung/pa3qxxx/pa3q:17/CP2A.260605.016/S938BXXUDDZJB_OXMDDZJB:user/release-keys
ro.vendor.build.fingerprint=samsung/pa3qxxx/pa3q:15/AP3A.240905.015.A2/S938BXXUDDZJB:user/release-keys
ro.bootloader=S938BXXUDDZJB
ro.build.PDA=S938BXXUDDZJB
ro.boot.flash.locked=1
ro.boot.verifiedbootstate=green
ro.boot.vbmeta.device_state=locked
ro.boot.vbmeta.avb_version=1.2
ro.boot.veritymode=enforcing
ro.boot.warranty_bit=0
ro.boot.kg.bit=0
knox.kg.state=Completed
sys.oem_unlock_allowed=
global.oem_unlock_allowed=null
ro.boot.slot_suffix=_a
ro.build.ab_update=true
ro.product.ab_ota_partitions=init_boot,product,pvmfw,system,system_ext,vbmeta_system
ro.boot.hypervisor.protected_vm.supported=true
ro.crypto.state=encrypted
```

### 1.2 Freestanding `/data/local/tmp` ELF Probe (`logs/pa3q-inspect/probe.txt`)

`tools/android/pa3q-probe.c` compiles with `clang --target=aarch64-linux-gnu -nostdlib -static` (`lld@21` `ld.lld`) to a 7,360-byte zero-libc ELF, executes from `/data/local/tmp`, and verifies ABI, timer frequency, RAM, CPU topology, and syscall permission boundaries:

```text
probe_exec=ok uid=2000 euid=2000
auxv pagesz=4096 hwcap=0x00000000ffbfffff hwcap2=0x00000000003b6181
arch cntfrq_hz=19200000 mrs_midr=0x00000000514f0014
uname sysname=Linux machine=aarch64 release=6.6.127-android15-8-p87b1ce1-abogkiS938BXXUDDZJB-4k
sysinfo totalram_bytes=11652816896 mem_unit=1
cpu0 midr_el1=0x00000000514f0014 cpu_capacity=765 cluster_id=0 status=OK
cpu1 midr_el1=0x00000000514f0014 cpu_capacity=765 cluster_id=0 status=OK
cpu2 midr_el1=0x00000000514f0014 cpu_capacity=765 cluster_id=0 status=OK
cpu3 midr_el1=0x00000000514f0014 cpu_capacity=765 cluster_id=0 status=OK
cpu4 midr_el1=0x00000000514f0014 cpu_capacity=765 cluster_id=0 status=OK
cpu5 midr_el1=0x00000000514f0014 cpu_capacity=765 cluster_id=0 status=OK
cpu6 midr_el1=0x00000000513f0014 cpu_capacity=1024 cluster_id=1 status=OK
cpu7 midr_el1=0x00000000513f0014 cpu_capacity=1024 cluster_id=1 status=OK
perm_boundary path=/proc/config.gz status=OK read_bytes=16 magic=1f8b
perm_boundary path=/vendor/etc/fstab.qcom status=OK read_bytes=16
perm_boundary path=/vendor/firmware/gen80000_sqe.fw status=OK read_bytes=16
perm_boundary path=/vendor/firmware/tsp_synaptics/s3916t_pa3.bin status=OK read_bytes=16
perm_boundary path=/proc/device-tree/reserved-memory status=OK
perm_boundary path=/sys/firmware/fdt status=EACCES(13)
perm_boundary path=/proc/iomem status=EACCES(13)
perm_boundary path=/dev/block/by-name/boot_a status=EACCES(13)
perm_boundary path=syslog(10) status=EACCES(13)
probe_result=PASS
```

### 1.3 CPU, Memory, Kernel Config, Cmdline & Subsystems

- **CPU Topology (`cpu.txt`)**: 8 Qualcomm Oryon cores (`BogoMIPS: 38.40` -> 19.2 MHz `CNTFRQ_EL0`):
  - `cpu0..5`: `MIDR_EL1=0x00000000514f0014` (`0x51` QCOM, variant `0x4`, part `0x001`, rev `4`), `cpu_capacity=765`, `cluster_id=0`, `384000..3532800` kHz (`SMALL_CORES=0x3f`).
  - `cpu6..7`: `MIDR_EL1=0x00000000513f0014` (`0x51` QCOM, variant `0x3`, part `0x001`, rev `4`), `cpu_capacity=1024`, `cluster_id=1`, `1017600..4473600` kHz.
- **Memory (`runtime-volatile.txt`, `probe.txt`)**: `MemTotal: 11379704 kB` (`sysinfo.totalram_bytes=11652816896`, ~10.85 GiB usable / 12 GB LPDDR5x SKU).
- **Kernel Config (`kernel-config.txt`, `/proc/config.gz`)**:
  `CONFIG_ARCH_QCOM=y`, `CONFIG_ARM64_4K_PAGES=y` (`# CONFIG_ARM64_16K_PAGES is not set`), `CONFIG_ARM64_VA_BITS=39`, `CONFIG_PGTABLE_LEVELS=3`, `CONFIG_ARM_GIC_V3=y`, `CONFIG_GUNYAH=y`, `CONFIG_KVM=y`, `CONFIG_PCIE_QCOM=y`, `CONFIG_SERIAL_QCOM_GENI=y`, `CONFIG_SCSI_UFSHCD=y`, `CONFIG_SCSI_UFSHCD_PLATFORM=y`, `CONFIG_SCSI_UFS_CRYPTO=y` (`# CONFIG_SCSI_UFS_QCOM is not set`; runtime `/sys/module/ufs_qcom` loaded via vendor DLKM).
- **Cmdline (`cmdline.txt`)**:
  `kvm-arm.mode=protected`, `kswapd_cpumask=0x3f`, `kcompactd_cpumask=0x3f`, `msm_drm.dsi_display0=PA3_S6E3HAF_AMB686HX01: msm_drm.lcd_id=025846`, `pci-msm-drv.pcie_sm_regs=0x1D07000,0x1040,0x1048,0x3000,0x1`, `firmware_class.path=/vendor/firmware_mnt/image`.
- **Display (`display.txt`)**: `Physical size: 1440x3120`, `Physical density: 600` (`vendor.display.lcd_density=560`), `dpi=501.04x501.57`, modes `1440x3120` / `1080x2340` / `720x1560` at `{120, 80, 60, 48, 30, 24, 10} Hz`, `ColorMode::DISPLAY_P3`.
- **A/B Storage & Partitions (`partitions.txt`, `fstab.qcom`)**:
  - UFS host controller `1d84000.ufshc` across `sda` (`499,675,136` KB), `sdb` (`8,192` KB), `sdc` (`8,192` KB), `sdd` (`143,360` KB).
  - Key A/B symlinks: `boot_a -> sda26` (`98,752` KB), `boot_b -> sda48` (`98,752` KB), `init_boot_a -> sda27` (`8,192` KB), `vendor_boot_a -> sda28` (`131,072` KB), `uefi_a -> sdd21` (`5,120` KB), `uefi_b -> sdd47` (`5,120` KB), `xbl_a -> sdb1` (`4,096` KB), `xbl_b -> sdc1` (`4,096` KB), `vbmeta_a -> sda37`, `pvmfw_a -> sda30`, `super -> sda31`, `userdata -> sda59` (`474,974,172` KB, `fileencryption=aes-256-xts:aes-256-cts:v2+inlinecrypt_optimized+wrappedkey_v0`, `metadata_encryption=aes-256-xts:wrappedkey_v0`), `logfs -> sda43` (`63,488` KB; no `logdump`).
- **Reserved Memory & SoC MMIO (`reserved-memory.txt`, `soc-mmio.txt`, `runtime-volatile.txt`)**:
  - `reserved-memory` exposes 74 named child region directories (79 total DT entries including 5 DT properties: `#address-cells`, `#size-cells`, `name`, `phandle`, `ranges`), including `gunyah_hyp_region@80000000`, `xbl_dtlog_region@81a00000`, `aop_image_region@81c00000`, `aop_cmd_db_region@81c60000`, `aop_tme_uefi_merged_region@81c80000`, `smem_region@81d00000`, `pvm_fw_region@824a0000`, `gpu_microcode_region@9b09a000`, `sec_xbl_ramdump@A7D00000`, `xbl_ramdump_region@b8000000`, `reg_dump_region@D7000000`, `tz_merged_region@d8000000`, `trust_ui_vm_dump@0xf37ff000`, `trust_ui_vm_region@f3800000`, `llcc_lpi_region@ff800000`, `splash_region`, `non_secure_display_region`.
  - `sysfs` MMIO bases: `b220000.interrupt-controller` (GICv3), `16800000.timer`, `1680b000.qcom,gh-qtimer`, `1d84000.ufshc`, `1d80000.ufsphy_mem`, `3d00000.qcom,kgsl-3d0`, `3d37000.qcom,gmu`, `3da0000.kgsl-smmu`, `ae00000.qcom,mdss_mdp`, `ae94000.qcom,mdss_dsi_ctrl0`, `1c00000.pcie`, `c42d000.qcom,spmi` (`pmk8550@0`, `pm8550@1`, `pm8550ve@{3,5,6,8}`, `pm8550vs@9`, `pmr735d@a`), `ac0000.qcom,qupv3_1_geni_se` (`a90000.spi` Synaptics `SY060012L1`), `16430000.qcom,cpucp`, `15000000.apps-smmu`, `b0000000.qcom,cnss-kiwi`.
  - `/proc/interrupts` confirms `GICv3 27 Level arch_timer`, `GICv3 38 Level arch_mem_timer`, `GICv3 32 Edge apps_wdog_bark`, `GICv3 992/993 Edge gunyah_rm_tx/rx`, `GICv3 994 Edge qcom-scm`.

---

## 2. Device Permission & Extractability Boundary Matrix

| Resource / Operation | `uid=2000` (`u:r:shell:s0`) Status | Verified Evidence | Repository / Port Rule |
|---|---|---|---|
| `getprop`, `wm`, `dumpsys display/SurfaceFlinger` | Readable | `pa3q-inspect.sh` | Captured to gitignored `logs/pa3q-inspect/` |
| `/proc/config.gz`, `/proc/cmdline`, `/proc/partitions`, `/proc/interrupts` | Readable | `pa3q-probe` (`magic=1f8b`) | Safe to inspect & document |
| `/sys/devices/system/cpu/cpu[0-7]/*`, `/sys/devices/platform/soc/` | Readable | `pa3q-probe` (`status=OK`) | Confirms `6+2` Oryon & MMIO directory bases |
| `/proc/device-tree/reserved-memory/` (dir names) | Readable (`O_DIRECTORY`) | `pa3q-probe` (`status=OK`) | Exposes region names/bases (property sizes blocked) |
| `/vendor/etc/fstab.qcom` | Readable | `pa3q-probe` (`status=OK`) | Confirms A/B + encryption layout |
| `/vendor/firmware/*` (`gen80000_*`, `s3916t_pa3.bin`, `kiwi/*`, `max77775-fw.bin`) | Readable (`sha256sum` OK) | `firmware-manifest.txt` | **NEVER commit proprietary `/vendor/firmware/*` blobs to git** |
| `/data/local/tmp` ELF execution | Writable & executable | `pa3q-probe` (`rc=0`) | Temporary probes only; clean up on exit |
| `/sys/firmware/fdt` | **Blocked (`EACCES(13)`)** | `pa3q-probe` | Exact GICD/GICR, `splash_region` base, DDR ranges remain unverified |
| `/proc/iomem`, `syslog(10)` / `dmesg` | **Blocked (`EACCES(13)`)** | `pa3q-probe` | Cannot read kernel physical memory map or dmesg |
| `/dev/block/by-name/{boot_a,uefi_a,xbl_a,sda*}` | **Blocked (`EACCES(13)`)** | `pa3q-probe` | Cannot dump stock `boot_a`/`uefi_a`/`xbl_a` or raw GPT |
| `/vendor/firmware_mnt/image` | **Blocked (`Permission denied`)** | `firmware-manifest.txt` | `dr-xr-x--- root:system` |
| Bootloader unlock / Odin flash (`boot_a` / `uefi_a`) | **Blocked (`flash.locked=1`)** | `device-props.txt` | No flashing, wiping, or rebooting permitted |

---

## 3. `SM8250 (z3q)` vs `SM8750 (pa3q)` Hardware-to-XNU Mapping

| Subsystem | `z3q` (`SM-G988N`, SM8250) | `pa3q` (`SM-S938B`, SM8750) | XNU / Port Impact |
|---|---|---|---|
| **SoC & CPUs** | `SM8250` Kryo 585 (4x A55 + 3x A77 + 1x A77 Prime; `0x41d05`/`0x41d0d`) | `SM8750` (`sun`): 6x Oryon `0x514f0014` (`cap=765`, `cluster=0`) + 2x Oryon Prime `0x513f0014` (`cap=1024`, `cluster=1`) | `CORES=8`, `SMALL_CORES=0x3f` (6 small + 2 prime, not 4+4); `core_shift=8` provisional |
| **Memory & `reserved-memory`** | `FD_BASE=0x9FC00000`, `FD_SIZE=0x300000`, `PAYLOAD_BASE=0xF0000000` | `11,379,704 kB` (`11.65 GB` / `10.85 GiB`); `gunyah_hyp_region@80000000`, `aop_tme_uefi_merged_region@81c80000`, `smem_region@81d00000`, `trust_ui_vm_region@f3800000`, `llcc_lpi_region@ff800000` | **Do NOT reuse `0xF0000000`** (`trust_ui_vm_region@f3800000` nearby); `FD_BASE`/`FD_SIZE`/`PAYLOAD_BASE` left empty/unverified until `uefi_a`/`xbl_a` + DTB are extracted |
| **Hypervisor / EL2** | Standard EL2 boot (no Gunyah pVM) | `CONFIG_GUNYAH=y`, `kvm-arm.mode=protected`, `ro.boot.hypervisor.protected_vm.supported=true` | Gunyah hypervisor owns `0x80000000` (`gunyah_hyp_region`) |
| **GICv3 & Timer** | `gic_dist=0x17A00000`, `gic_redist=0x17A60000`, 19.2 MHz QTimer | `b220000.interrupt-controller`, `16800000.timer`, `1680b000.qcom,gh-qtimer`, `CNTFRQ_EL0=19200000` Hz | Exact `GICD`/`GICR` offsets need `pa3q.dtb`; `loader.c` must guard `gic_dist == 0` before `gic_dist - io_base` |
| **Boot / Partitions** | Non-A/B `boot`, `logdump`, TWRP (`BOOT_VIA=twrp`), `darwin` on `sda38` (`28904448..62458874`) | A/B `_a`/`_b` (`boot_a -> sda26`, `vendor_boot_a -> sda28`, `uefi_a -> sdd21`, `xbl_a -> sdb1`), `logfs -> sda43` (no `logdump`), `BOOT_VIA=odin` | Refuse `z3q` `sda38` LBA (`darwin_first=0, darwin_last=0`); A/B-aware packaging (`BOOT_PARTITION="boot_a"`) |
| **UEFI** | `z3qPkg` (`xbl.img` DXEs) | `pa3qPkg` (`xbl_a` + `uefi_a` separate partitions) | Requires Mu-Silicium `pa3qPkg` + extracted `xbl_a`/`uefi_a` DXEs |
| **Display** | `1440x3200` `S6E3HAB`, `FB_BASE=0x9C000000` | `1440x3120` `PA3_S6E3HAF_AMB686HX01`, `ae00000.qcom,mdss_mdp`, `splash_region` | Stage-1 target `1440x3120`; `fb_base=0` until UEFI GOP or DTB `splash_region` is read |
| **Touch** | `sec_ts` over I2C `0x994000` addr `0x48` | Synaptics `S3916T` (`SY060012L1`) over SPI `a90000.spi` (`ac0000.qcom,qupv3_1_geni_se`), fw `tsp_synaptics/s3916t_pa3.bin` | Deferred past Stage-1 (`BOOTARGS="cpus=8"`) |
| **GPU** | Adreno 650 (`a650_*`) | Adreno 830 (`3d00000.qcom,kgsl-3d0`, `3d37000.qcom,gmu`, `gen80000_{sqe.fw,aqe.fw,gmu.bin,zap.mbn}`) | Deferred past Stage-1 (`USERLAND_VARS="GL="`) |
| **Wi-Fi** | BCM4375 (`brcmfmac`) | Qualcomm `kiwi` (`b0000000.qcom,cnss-kiwi`, `1c00000.pcie`, `kiwi/*`), `WIFI_ATH11K=0` | Deferred past Stage-1 |
| **PMIC / CPUFreq** | `PM8150` / `MAX77705` | `PMK8550`/`PM8550`/`PM8550VE`/`PM8550VS`/`PMR735D` (`c42d000.qcom,spmi`), `MAX77775` (`max77775-fw.bin`), `16430000.qcom,cpucp` | Requires `pa3q`-specific PMIC/CPUCP bring-up later |

---

## 4. Base Snapshot Selection Rationale

**Selected base snapshot: iOS 16.5 (`xnu-8796.121.2`)** (`common/`, `xnuloader/`, `uefi/`, `xnu/`, `ios165/`, `userland/`, `xl`, `mkxnuimg.py`).

Why iOS 16.5 was chosen over `ios26/` (`xnu-12377.121.6`):
1. **Complete build & packaging pipeline**: iOS 16.5 has full end-to-end scripts (`common/bootstrap.sh`, `common/build.sh`, `ios165/fetch.sh`, `userland/build.sh`, `xnuloader/build.sh`, `mkxnuimg.py`, `xl`). `ios26/` is source-only: it lacks a rootfs/system image builder, lacks `xl`/UEFI packaging, and still hardcodes `z3q` (`sda38`, Adreno 650).
2. **Host toolchain feasibility**: `ios26/` depends on `Xcode.app` (`iphoneos` SDK) and an unvalidated `darwin-xnu-build` path, whereas iOS 16.5's `xnuloader` (`loader.efi`) builds directly with host `clang` + `lld-link` (`lld@21`) and cleanly isolates missing Apple SDK/IPSW inputs behind explicit checks.

---

## 5. Exact Missing External Inputs Boundary

Milestone 1 and subsequent build targets (`pa3q`) can be verified cleanly up to two external boundaries:

### 5.1 Missing Apple / Host Build Inputs
- `~/theos` (`iPhoneOS16.5.sdk`, `~/theos/toolchain/linux/iphone/bin/ld`) and `Xcode.app` (`iphoneos` SDK) — required for XNU and iOS userland binaries.
- Running Linux ARM64 Docker daemon & `7z` (23+) — required by `common/bootstrap.sh` / `xnu-build.sh` / `ios165/fetch.sh`.
- `xnu-src`, `xnu-deps/` fetched dependencies, `ios165/` IPSW/rootfs/`dyld_shared_cache`, `Mu-Silicium/`, and `prebuilt/{mach.*,loader.efi,uefi/}`.

### 5.2 Missing Target / Vendor Inputs (Blocked by `ro.boot.flash.locked=1`)
- `uefi/files/Resources/DTBs/pa3q.dtb` (`/sys/firmware/fdt` is `root:root` `0400`, `EACCES(13)` for `shell`; `boot_a`/`vendor_boot_a` raw partitions also return `EACCES(13)`).
- `uefi/files/Binaries/pa3q/` (`xbl_a` / `uefi_a` DXE binaries) and `uefiplat.cfg` memory map — needed to populate `UEFI_FD`, `FD_BASE`, `FD_SIZE`, `PAYLOAD_BASE`, `FB_BASE`, `gic_dist`, `gic_redist`, and `io_base`/`io_size` in `common/devices/pa3q.conf` and `common/devices/pa3q.platform.c`.
- Raw GPT (`sda`/`sdd` headers) and bootloader unlock (`flash.locked=0`) — required before carving a `darwin` partition or flashing/booting `out/pa3q-boot.img`.

---

## 6. Reproducing the Inspection & Probe

```sh
# Full capture + freestanding ELF probe in /data/local/tmp (writes to gitignored logs/pa3q-inspect/)
tools/android/pa3q-inspect.sh

# POSIX sh fallback probe (when clang/ld.lld are unavailable)
tools/android/pa3q-inspect.sh --shell-probe
```

---

## 7. Reproducible Verification & M1–M4 Build Boundary

All host-verifiable components for `pa3q` (`SM-S938B`) run reproducibly up to the exact missing external Apple/vendor input boundary without fabricating SM8750 physical addresses or weakening safety guards:

1. **APFS Host Verification (`bash tools/apfs/run-tests.sh`)**:
   - Exits `0` with zero compiler warnings (`checked 119 field offsets and 19 structure sizes against apfs_format.h`, `read_stream hole handling: 9 cases, 0 failed`, `stream_fetch: 9 cases, 0 failed`).
   - Steps 2–7 explicitly report `skipped:` when `ios165/rootfs.dmg` or an unpacked APFS image is absent (e.g. `bash tools/apfs/run-tests.sh /nonexistent/pa3q_image_0000.apfs` exits `0`).
2. **UEFI Loader (`LOADER_TARGET=PA3Q bash xnuloader/build.sh`)**:
   - Builds `xnuloader/loader.efi` (`7,680` bytes, PE32+ AArch64 EFI application, `ImageBase=0xa1000000`) cleanly using `clang` + Homebrew `lld@21` (`lld-link`), and fails fast if an explicit `LLD_LINK` override is not executable.
3. **`pa3qPkg` Fail-Closed Compile & Bootstrap Checks**:
   - `clang -fsyntax-only` on `uefi/files/Platforms/Samsung/pa3qPkg/Library/MemoryMapLib/MemoryMapLib.c` (without `-DPA3Q_MEMMAP_VERIFIED`) exits `1` with `#error "UNVERIFIED SM8750 memory map: region sizes, UEFI FD, and PAYLOAD_BASE require xbl_a/uefi_a uefiplat.cfg and pa3q.dtb (never reuse SM8250 values)"`.
   - `clang -fsyntax-only` on `uefi/files/Platforms/Samsung/pa3qPkg/Library/ConfigurationMapLib/ConfigurationMapLib.c` (without `-DPA3Q_CONFIGMAP_VERIFIED`) exits `1` with `#error "UNVERIFIED SM8750 configuration map: uefiplat.cfg offsets require extracted xbl_a/uefi_a"`.
   - `SKIP="setup ios xnu deps firmware build" bash common/bootstrap.sh pa3q` exits `1`, halting on missing `uefi/files/Binaries/pa3q (xbl_a/uefi_a DXEs)` and `uefi/files/Resources/DTBs/pa3q.dtb`.
4. **Common Device Build (`bash common/build.sh pa3q`)**:
   - Builds `xnuloader/loader.efi` (`LOADER_TARGET=PA3Q`) and halts cleanly (`rc=1`) at the missing external inputs (`missing ~/theos/sdks/iPhoneOS16.5.sdk` and `no iOS files yet: run ios165/fetch.sh first`), refusing any `z3q` fallback.
5. **A/B Packaging & `sda38` Refusal Checks**:
   - `python3 mkxnuimg.py --device pa3q` exits `1` (`cannot package boot image for 'pa3q'`), listing unset/empty `FD_BASE`, `FD_SIZE`, `PAYLOAD_BASE` (refusing redwood fallback) and missing `Mu-Silicium/BootShim`, `SILICIUM_UEFI.fd`, `pa3q.dtb`, `ramdisk`, and `mkbootimg.py`; zero/negative `FD_BASE`/`FD_SIZE`/`PAYLOAD_BASE` (`<= 0`), empty `--device ""`, and symmetric target conflicts (`--device z3q` with `UEFI_TARGET=pa3q`, `--device redwood` with `UEFI_TARGET=pa3q`, `--device pa3q` with `UEFI_TARGET=z3q`) also exit `1` cleanly.
   - `XL_DEVICE=pa3q ANDROID_SERIAL=NONEXISTENT_PA3Q_0000 bash ./xl enter` exits `1` (`xl: refusing 'enter' for pa3q (BOOT_VIA=odin, A/B slot boot_a): Odin/Download mode has no fastboot boot`).
   - `XL_DEVICE=pa3q python3 tools/darwin-write.py check` exits `2` (`darwin-write: REFUSED check: pa3q has NO verified darwin partition (A/B device: boot_a, logfs); reusing z3q/y2q sda38 (LBA 28904448..62458874) is STRICTLY FORBIDDEN`), and `python3 tools/darwin-write.py --device z3q check` against live `pa3q` exits `2` (`connected adb device is 'pa3q' (SM-S938B): pa3q has NO darwin partition and reusing z3q sda38 is STRICTLY FORBIDDEN`).
6. **XNU Build Input Check (`./xnu-build.sh --check`)**:
   - Exits `1` listing the exact 8 missing external inputs: `xnu-src/.../MakeInc.def`, `~/theos/sdks/iPhoneOS16.5.sdk`, `~/theos/toolchain/linux/iphone/bin/ld`, `xnu-deps/sdk/iPhoneOS16.5.xnu.sdk`, `libfirehose_kernel.a`, `libpthread_kext.a`, `xnu-deps/host/bin/ld64`, and `xnu-deps/host/bin/migcom`.
7. **E2E Verification Suite (`tests/e2e_pa3q/run.sh`)**:
   - `bash tests/e2e_pa3q/run.sh --self-check` passes (`SELF-CHECK: PASS (124 tests registered)`: `48` Tier 1 + `48` Tier 2 + `10` Tier 3 + `5` Tier 4 + `13` Tier 5, `py_compile`, `IsolatedWorkspace`, negative `adb` probe).
   - `bash tests/e2e_pa3q/run.sh --verify-remote` passes `124/124` (`total=124 passed=124 failed=0 errors=0 skipped=0`, `repo_polluted=False`), exercising serial-targeted `adb -s <serial>` ELF/`--shell-probe` capture on `SM-S938B` (including One UI 9 / page-size / Knox `--user 0`) and `xl` multi-device serial selection, `tools/android/build.sh` (`f2fs-resize` static ARM64 ELF, `-o`/`OUT`/fail-fast `LD_LLD`, non-destructive execution + zero `logcat -b crash`), `common/setup.sh` (`find_lld_link` + `--no-pager`), `pa3q.conf`, `xnuloader` PA3Q preprocessor/C guards (including `return 0;` in both `run_kernel()` `gic_dist==0` guards and fail-fast `LLD_LINK`), `pa3qPkg` (`PA3Q_MEMMAP_VERIFIED` / `PA3Q_CONFIGMAP_VERIFIED` / `#[uefi_fd]` / isolated 6-input `PlatformPreBuild`), `mkxnuimg.py` (`<=0` address & empty `--device ""` rejection) / `xl` / `darwin-write.py` A/B & `sda38` safety, XNU `pa3q` platform/UFS/FB gating, `tools/apfs/{run-tests.sh,build-tool.sh}`, `TIMELINE.md`, and `gauravsaini/hackios-saini` git remote parity.
