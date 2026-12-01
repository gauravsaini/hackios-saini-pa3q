/*
 * pa3q: paste into xnuloader/loader.c next to platform_redwood and add &platform_pa3q to platforms[].
 * Every value is explained in docs/PORTING.md ("The loader") and docs/PA3Q.md.
 *
 * NOTE: Connected SM-S938B is bootloader-locked (flash.locked=1) and unrooted (uid=2000),
 * so /sys/firmware/fdt and uefi_a/xbl_a cannot be read from the device. Physical constants
 * marked UNVERIFIED/PROVISIONAL MUST NOT be replaced with SM8250 (z3q) values and MUST be
 * guarded in xnuloader/loader.c before building an Apple DeviceTree (see gic_dist - io_base).
 */
static const struct platform platform_pa3q = {
	.name = "pa3q",
	.io_base = 0x00400000, .io_size = 0x3FC00000,   /* PROVISIONAL (new-device.sh default): soc-mmio.txt spans 0x100000..0x32300000 + upper 0x81210000..0xb0000000; verify full soc range in pa3q.dtb */
	.gic_dist = 0, .gic_redist = 0,                 /* UNVERIFIED: GICv3 active (/proc/interrupts); exact GICD/GICR require pa3q.dtb (/sys/firmware/fdt blocked) */
	.uart = 0,                                      /* phones: no PL011 */
	.log_other_cpu = 1,                             /* NOTE: pa3q GPT has logfs (sda43), not logdump */
	.cores = 8, .core_shift = 8,                    /* cores=8 VERIFIED (adb cpu0..7); core_shift=8 PROVISIONAL Qualcomm MPIDR Aff1 convention (verify DTB) */
	.small_cores = 0x3f,                            /* VERIFIED (adb): cpu0..5 MIDR 0x514f0014 cap=765 (cluster 0), cpu6..7 MIDR 0x513f0014 cap=1024 (cluster 1) */
	.fb_base = 0x0,                                 /* UNVERIFIED: requires UEFI GOP ("display ... at") or DTB splash_region; panel 1440x3120 PA3_S6E3HAF_AMB686HX01 */
	.darwin_first = 0, .darwin_last = 0,            /* NO darwin partition on pa3q (locked bootloader; NEVER reuse z3q sda38 LBA 28904448..62458874) */
};
