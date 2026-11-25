/*
 * Realme X2 Pro (RMX1931 / samurai, SM8150-AC) linear resonant actuator (LRA)
 * haptic driver: Awinic AW8697 (/dev/hakios-haptic for Taptic Engine waveforms
 * via HakiosAudio.driver).
 *
 * Hardware facts (from RMX1931 live FDT /soc/i2c@0088c000/aw8697_haptic@5A
 * and aw8697.{c,h} / aw8697_reg.h):
 *   - IC:         Awinic AW8697 (REG_ID 0x00 == 0x97) at 7-bit I2C addr 0x5a
 *   - Pins:       SM8150 TLMM SOUTH tile (PA 0x03d00000, size 0x80000):
 *                   GPIO 98  = SDA (open-drain TLMM GPIO I2C)
 *                   GPIO 99  = SCL (open-drain TLMM GPIO I2C)
 *                   GPIO 116 = reset-gpio (active-high enable, low = reset)
 *                 Powered directly from VPH_PWR/VBAT + always-on 1.8V.
 *   - Actuator:   LRA_0619 (f0_pre = 170 Hz -> F_PRE = 2262 = 0x08d6),
 *                 driven in closed-loop CONT mode with automatic zero-crossing
 *                 BEMF braking (zero external firmware blobs required!).
 *
 * Safety limits:
 *   - Drive level capped strictly at Android's CONT ceiling (97 = 0x61).
 *   - Continuous activation capped at 1000 ms followed by 1000 ms cooldown.
 *   - Fault monitor on SYSINT (0x02 & 0x1e: UVL, OCD, OTS, BSTERR) puts AW8697
 *     into hardware reset (GPIO 116 low) on any fault.
 *
 * Boot-args:
 *   rmxhaptic=0   disable driver (default 1)
 */
#if defined(ARM64_BOARD_CONFIG_SWEET)
#include <sys/param.h>
#include <sys/systm.h>
#include <sys/conf.h>
#include <sys/errno.h>
#include <sys/proc.h>
#include <sys/sysctl.h>
#include <sys/uio.h>
#include <miscfs/devfs/devfs.h>
#include <kern/clock.h>
#include <kern/thread.h>
#include <kern/sched_prim.h>
#include <machine/machine_routines.h>
#include <pexpert/pexpert.h>
#include <libkern/libkern.h>
#include <sweet_diag.h>

extern vm_offset_t ml_io_map(vm_offset_t, vm_size_t);
extern kern_return_t thread_terminate(thread_t);
void rmx1931_haptic_init(void);

#define AW_SOUTH_PA     0x03d00000u
#define AW_SOUTH_SIZE   0x00080000u
#define AW_PIN_SDA      98u
#define AW_PIN_SCL      99u
#define AW_PIN_RST      116u
#define AW_GPIO_CFG(n)  ((uint32_t)(n) * 0x1000u)
#define AW_GPIO_IO(n)   (AW_GPIO_CFG(n) + 4u)
#define AW_OD_HIGH_CFG  (0x003u | (2u << 6))
#define AW_OD_LOW_CFG   (0x203u | (2u << 6))
#define AW_RST_OUT_CFG  (0x200u | (2u << 6))

#define AW_I2C_ADDR     0x5au
#define AW_CHIP_ID      0x97u

/* AW8697 registers (aw8697_reg.h) */
#define AW_REG_ID               0x00u
#define AW_REG_SYSST            0x01u
#define AW_REG_SYSINT           0x02u
#define AW_REG_SYSINTM          0x03u
#define AW_REG_SYSCTRL          0x04u   /* [3:2] play_mode (2=CONT), [0]bst_mode/work_mode (1=standby, 0=active) */
#define AW_REG_GO               0x05u   /* [0] go */
#define AW_REG_DATCTRL          0x2bu
#define AW_REG_DBGCTRL          0x2eu
#define AW_REG_BSTDBG1          0x31u
#define AW_REG_BSTDBG2          0x32u
#define AW_REG_BSTDBG3          0x33u
#define AW_REG_BSTCFG           0x34u
#define AW_REG_BST_AUTO         0x47u
#define AW_REG_CONT_CTRL        0x48u
#define AW_REG_F_PRE_H          0x49u
#define AW_REG_F_PRE_L          0x4au
#define AW_REG_TD_H             0x4bu
#define AW_REG_TD_L             0x4cu
#define AW_REG_TSET             0x4du
#define AW_REG_R_SPARE          0x5du
#define AW_REG_ZC_THRSH_H       0x72u
#define AW_REG_ZC_THRSH_L       0x73u
#define AW_REG_BEMF_VTHH_H      0x74u
#define AW_REG_BEMF_VTHH_L      0x75u
#define AW_REG_BEMF_VTHL_H      0x76u
#define AW_REG_BEMF_VTHL_L      0x77u
#define AW_REG_BEMF_NUM         0x78u
#define AW_REG_TIME_NZC         0x7au
#define AW_REG_DRV_LVL          0x7bu
#define AW_REG_DRV_LVL_OV       0x7cu

#define AW_SYSINT_FAULTS        0x1eu   /* UVLI | OCDI | OTSI | BSTERRI */
#define AW_DRV_MAX              97u     /* Android LRA_0619 CONT max */
#define AW_DRV_MIN              60u     /* 5/8 of max so soft UIKit ticks are crisp */
#define AW_SILENT_PEAK          64u
#define AW_ACTIVE_US            28000ull
#define AW_TAP_US               18000ull
#define AW_MAX_PLAY_US          1000000ull

static vm_offset_t aw_gpio;
static bool aw_started, aw_broken;
static int aw_sleep_chan;

static volatile uint64_t aw_heard_us, aw_quiet_us, aw_onset_us;
static volatile uint32_t aw_heard_peak;
static int sys_haptic_events = 0;

SYSCTL_DECL(_kern_rmx1931);
SYSCTL_INT(_kern_rmx1931, OID_AUTO, haptic_events, CTLFLAG_RD | CTLFLAG_LOCKED,
    &sys_haptic_events, 0, "Total haptic taps/vibrations played on AW8697");

static uint32_t
aw_rd32(uint32_t off)
{
	uint32_t v = *(volatile uint32_t *)(aw_gpio + off);
	__asm__ volatile("dmb oshld" ::: "memory");
	return v;
}

static void
aw_wr32(uint32_t off, uint32_t val)
{
	__asm__ volatile("dmb oshst" ::: "memory");
	*(volatile uint32_t *)(aw_gpio + off) = val;
	__asm__ volatile("dsb osh" ::: "memory");
}

static void
aw_wait_ms(unsigned ms)
{
	uint64_t deadline;
	clock_interval_to_deadline(ms, NSEC_PER_MSEC, &deadline);
	(void)assert_wait_deadline(&aw_sleep_chan, THREAD_UNINT, deadline);
	thread_block(THREAD_CONTINUE_NULL);
}

static uint64_t
aw_now_us(void)
{
	uint64_t ns = 0;
	absolutetime_to_nanoseconds(mach_absolute_time(), &ns);
	return ns / NSEC_PER_USEC;
}

static void
aw_rst_set(bool high)
{
	aw_wr32(AW_GPIO_IO(AW_PIN_RST), high ? 2u : 0u);
	aw_wr32(AW_GPIO_CFG(AW_PIN_RST), AW_RST_OUT_CFG);
}

static void
aw_sda(bool high)
{
	aw_wr32(AW_GPIO_CFG(AW_PIN_SDA), high ? AW_OD_HIGH_CFG : AW_OD_LOW_CFG);
}

static bool
aw_sda_in(void)
{
	return (aw_rd32(AW_GPIO_IO(AW_PIN_SDA)) & 1u) != 0;
}

static bool
aw_scl_high(void)
{
	aw_wr32(AW_GPIO_CFG(AW_PIN_SCL), AW_OD_HIGH_CFG);
	for (unsigned i = 0; i < 1000; ++i) {
		if (aw_rd32(AW_GPIO_IO(AW_PIN_SCL)) & 1u) {
			return true;
		}
		delay(1);
	}
	return false;
}

static void
aw_scl_low(void)
{
	aw_wr32(AW_GPIO_CFG(AW_PIN_SCL), AW_OD_LOW_CFG);
}

static void
aw_bus_init(void)
{
	aw_wr32(AW_GPIO_IO(AW_PIN_SDA), 0);
	aw_wr32(AW_GPIO_IO(AW_PIN_SCL), 0);
	aw_sda(true);
	(void)aw_scl_high();
	delay(10);
}

static bool
aw_i2c_start(void)
{
	aw_sda(true);
	if (!aw_scl_high()) {
		return false;
	}
	delay(4);
	aw_sda(false);
	delay(4);
	aw_scl_low();
	delay(4);
	return true;
}

static void
aw_i2c_stop(void)
{
	aw_sda(false);
	delay(4);
	(void)aw_scl_high();
	delay(4);
	aw_sda(true);
	delay(4);
}

static bool
aw_i2c_tx(uint8_t byte)
{
	for (int bit = 7; bit >= 0; --bit) {
		aw_sda(((byte >> bit) & 1u) != 0);
		delay(3);
		if (!aw_scl_high()) {
			return false;
		}
		delay(4);
		aw_scl_low();
		delay(2);
	}
	aw_sda(true);
	delay(3);
	if (!aw_scl_high()) {
		return false;
	}
	delay(4);
	bool ack = !aw_sda_in();
	aw_scl_low();
	delay(3);
	return ack;
}

static bool
aw_i2c_rx(uint8_t *out, bool ack)
{
	uint8_t val = 0;
	aw_sda(true);
	for (int bit = 7; bit >= 0; --bit) {
		delay(3);
		if (!aw_scl_high()) {
			return false;
		}
		delay(4);
		if (aw_sda_in()) {
			val |= (uint8_t)(1u << bit);
		}
		aw_scl_low();
		delay(2);
	}
	aw_sda(!ack);
	delay(3);
	if (!aw_scl_high()) {
		aw_sda(true);
		return false;
	}
	delay(4);
	aw_scl_low();
	aw_sda(true);
	delay(3);
	*out = val;
	return true;
}

static bool
aw_reg_read(uint8_t reg, uint8_t *out)
{
	for (unsigned attempt = 0; attempt < 3; ++attempt) {
		uint8_t val = 0;
		bool ok = aw_i2c_start() &&
		          aw_i2c_tx((uint8_t)(AW_I2C_ADDR << 1)) &&
		          aw_i2c_tx(reg) &&
		          aw_i2c_start() &&
		          aw_i2c_tx((uint8_t)((AW_I2C_ADDR << 1) | 1u)) &&
		          aw_i2c_rx(&val, false);
		aw_i2c_stop();
		delay(10);
		if (ok) {
			*out = val;
			return true;
		}
		aw_bus_init();
	}
	return false;
}

static bool
aw_reg_write(uint8_t reg, uint8_t val)
{
	if (aw_broken) {
		return false;
	}
	for (unsigned attempt = 0; attempt < 3; ++attempt) {
		bool ok = aw_i2c_start() &&
		          aw_i2c_tx((uint8_t)(AW_I2C_ADDR << 1)) &&
		          aw_i2c_tx(reg) &&
		          aw_i2c_tx(val);
		aw_i2c_stop();
		delay(10);
		if (ok) {
			return true;
		}
		aw_bus_init();
	}
	return false;
}

static bool
aw_reg_bits(uint8_t reg, uint8_t clear_mask, uint8_t set_bits)
{
	uint8_t cur = 0;
	if (!aw_reg_read(reg, &cur)) {
		return false;
	}
	return aw_reg_write(reg, (uint8_t)((cur & ~clear_mask) | set_bits));
}

static void
aw_give_up(const char *why)
{
	if (!aw_broken) {
		aw_broken = true;
		if (aw_gpio) {
			aw_rst_set(false);
		}
		printf("RMX HAPTIC: %s -> AW8697 held in reset\n", why);
	}
}

static bool
aw_standby(void)
{
	(void)aw_reg_write(AW_REG_GO, 0x00u);
	return aw_reg_bits(AW_REG_SYSCTRL, 0x01u, 0x01u);
}

/* Configure AW8697 for closed-loop 170 Hz CONT mode (from aw8697.c LRA_0619). */
static bool
aw_configure(void)
{
	uint8_t dummy = 0;
	if (!aw_reg_write(AW_REG_ID, 0xaau)) { /* soft reset */
		return false;
	}
	aw_wait_ms(3);

	if (!aw_standby()) {
		return false;
	}
	/* 24 kHz PWM, LRA_0619 analog trim, boost bypass (safe VPH drive). */
	if (!aw_reg_bits(AW_REG_DBGCTRL, (uint8_t)(3u << 5), (uint8_t)(1u << 5)) ||
	    !aw_reg_write(AW_REG_BSTDBG1, 0x30u) ||
	    !aw_reg_write(AW_REG_BSTDBG2, 0xebu) ||
	    !aw_reg_write(AW_REG_BSTDBG3, 0xd4u) ||
	    !aw_reg_write(AW_REG_TSET, 0x12u) ||
	    !aw_reg_write(AW_REG_R_SPARE, 0x68u) ||
	    !aw_reg_bits(AW_REG_BSTCFG, 0x07u, 0x07u) ||
	    !aw_reg_bits(AW_REG_BST_AUTO, 0x04u, 0x00u)) {
		return false;
	}
	/* Closed-loop 170 Hz CONT parameters (f0_pre = 170 Hz -> 2262 = 0x08d6). */
	if (!aw_reg_write(AW_REG_F_PRE_H, 0x08u) ||
	    !aw_reg_write(AW_REG_F_PRE_L, 0xd6u) ||
	    !aw_reg_bits(AW_REG_DATCTRL, 0x3fu, 0x08u) ||
	    !aw_reg_write(AW_REG_CONT_CTRL, 0x89u) || /* ZC_DETEC | CLOSE_PLAYBACK | AUTO_BRK */
	    !aw_reg_write(AW_REG_TD_H, 0x00u) ||
	    !aw_reg_write(AW_REG_TD_L, 0x9au) ||
	    !aw_reg_write(AW_REG_ZC_THRSH_H, 0x0fu) ||
	    !aw_reg_write(AW_REG_ZC_THRSH_L, 0xf1u) ||
	    !aw_reg_write(AW_REG_BEMF_VTHH_H, 0x10u) ||
	    !aw_reg_write(AW_REG_BEMF_VTHH_L, 0x08u) ||
	    !aw_reg_write(AW_REG_BEMF_VTHL_H, 0x03u) ||
	    !aw_reg_write(AW_REG_BEMF_VTHL_L, 0xf8u) ||
	    !aw_reg_bits(AW_REG_BEMF_NUM, 0x0fu, 0x03u) ||
	    !aw_reg_write(AW_REG_TIME_NZC, 0x23u) ||
	    !aw_reg_write(AW_REG_SYSINTM, 0xe1u)) {
		return false;
	}
	(void)aw_reg_read(AW_REG_SYSINT, &dummy); /* clear power-on UVLI */
	return true;
}

static uint8_t
aw_drv_for_peak(uint32_t peak)
{
	const uint32_t third = 32767u / 3u;
	if (peak >= third) {
		return AW_DRV_MAX;
	}
	return (uint8_t)(AW_DRV_MIN + (AW_DRV_MAX - AW_DRV_MIN) * peak / third);
}

static bool
aw_start_cont(uint8_t drv)
{
	if (drv > AW_DRV_MAX) {
		drv = AW_DRV_MAX;
	}
	/* CONT mode ([3:2]=2), active ([0]=0), set DRV_LVL & DRV_LVL_OV, GO=1. */
	if (!aw_reg_write(AW_REG_DRV_LVL, drv) ||
	    !aw_reg_write(AW_REG_DRV_LVL_OV, drv) ||
	    !aw_reg_bits(AW_REG_SYSCTRL, 0x0du, 0x08u) ||
	    !aw_reg_write(AW_REG_GO, 0x01u)) {
		aw_give_up("failed to start CONT vibration");
		return false;
	}
	return true;
}

static bool
aw_stop_cont(void)
{
	/* Clearing GO triggers AW8697's closed-loop AUTO_BRK zero-crossing brake. */
	if (!aw_reg_write(AW_REG_GO, 0x00u)) {
		aw_give_up("failed to clear GO");
		return false;
	}
	delay(2000);
	if (!aw_standby()) {
		aw_give_up("failed to enter standby");
		return false;
	}
	return true;
}

static bool
aw_check_health(void)
{
	uint8_t sysint = 0;
	if (!aw_reg_read(AW_REG_SYSINT, &sysint)) {
		aw_give_up("SYSINT read failed");
		return false;
	}
	if (sysint & AW_SYSINT_FAULTS) {
		printf("RMX HAPTIC: fault SYSINT=%#x\n", sysint);
		aw_give_up("AW8697 hardware fault flag");
		return false;
	}
	return true;
}

static void
aw_record_peak(uint32_t peak)
{
	uint64_t now = aw_now_us();
	if (peak <= AW_SILENT_PEAK) {
		aw_quiet_us = now;
		return;
	}
	if (aw_heard_us == 0 || aw_quiet_us > aw_heard_us || now - aw_heard_us >= AW_ACTIVE_US) {
		aw_onset_us = now;
		aw_heard_peak = 0;
	}
	aw_heard_us = now;
	if (peak > aw_heard_peak) {
		aw_heard_peak = peak;
	}
	wakeup(&aw_sleep_chan);
}

static int
haptic_open(__unused dev_t dev, __unused int flags, __unused int devtype, __unused struct proc *p)
{
	return 0;
}

static int
haptic_write(__unused dev_t dev, struct uio *uio, __unused int ioflag)
{
	int16_t samples[1024];
	int err = 0;

	/* Support short ASCII test strings ("tap\n") from SSH as well as int16 PCM. */
	if (uio_resid(uio) > 0 && uio_resid(uio) <= 8) {
		char cmd[8];
		int len = (int)uio_resid(uio);
		err = uiomove(cmd, len, uio);
		if (!err && (cmd[0] == 't' || (cmd[0] >= '1' && cmd[0] <= '9'))) {
			aw_record_peak(24000u);
			return 0;
		}
		if (!err && len >= 2) {
			int16_t s0 = 0;
			memcpy(&s0, cmd, sizeof(s0));
			uint32_t v = s0 < 0 ? (uint32_t)(-(int32_t)s0) : (uint32_t)s0;
			aw_record_peak(v);
		}
		return err;
	}

	while (uio_resid(uio) >= 2) {
		user_ssize_t bytes = uio_resid(uio);
		if (bytes > (user_ssize_t)sizeof(samples)) {
			bytes = (user_ssize_t)sizeof(samples);
		}
		bytes &= ~(user_ssize_t)1;
		err = uiomove((caddr_t)samples, (int)bytes, uio);
		if (err) {
			break;
		}
		uint32_t n = (uint32_t)(bytes / 2);
		uint32_t peak = 0;
		for (uint32_t i = 0; i < n; ++i) {
			uint32_t v = samples[i] < 0 ? (uint32_t)(-(int32_t)samples[i]) : (uint32_t)samples[i];
			if (v > peak) {
				peak = v;
			}
		}
		aw_record_peak(peak);
	}
	if (!err && uio_resid(uio) > 0) {
		uio_setresid(uio, 0);
	}
	return err;
}

static const struct cdevsw rmx_haptic_cdevsw = {
	.d_open       = haptic_open,
	.d_close      = haptic_open,
	.d_read       = eno_rdwrt,
	.d_write      = haptic_write,
	.d_ioctl      = eno_ioctl,
	.d_stop       = eno_stop,
	.d_reset      = eno_reset,
	.d_ttys       = NULL,
	.d_select     = eno_select,
	.d_mmap       = eno_mmap,
	.d_strategy   = eno_strat,
	.d_reserved_1 = eno_getc,
	.d_reserved_2 = eno_putc,
	.d_type       = 0,
};

static void
aw_thread(void *arg __unused, wait_result_t wr __unused)
{
	aw_wait_ms(1000);
	aw_gpio = ml_io_map(AW_SOUTH_PA, AW_SOUTH_SIZE);
	if (!aw_gpio) {
		printf("RMX HAPTIC: SOUTH TLMM map failed\n");
		goto out;
	}

	uint32_t orig_sda_cfg = aw_rd32(AW_GPIO_CFG(AW_PIN_SDA));
	uint32_t orig_scl_cfg = aw_rd32(AW_GPIO_CFG(AW_PIN_SCL));
	uint32_t orig_rst_cfg = aw_rd32(AW_GPIO_CFG(AW_PIN_RST));
	uint32_t orig_sda_io = aw_rd32(AW_GPIO_IO(AW_PIN_SDA));
	uint32_t orig_scl_io = aw_rd32(AW_GPIO_IO(AW_PIN_SCL));
	uint32_t orig_rst_io = aw_rd32(AW_GPIO_IO(AW_PIN_RST));

	aw_bus_init();
	aw_rst_set(false);
	aw_wait_ms(3);
	aw_rst_set(true);
	aw_wait_ms(5);

	uint8_t chip_id = 0;
	if (!aw_reg_read(AW_REG_ID, &chip_id) || chip_id != AW_CHIP_ID) {
		/* Restore firmware pin state on non-RMX1931 boards (e.g. Pixel 4). */
		aw_wr32(AW_GPIO_IO(AW_PIN_SDA), orig_sda_io);
		aw_wr32(AW_GPIO_IO(AW_PIN_SCL), orig_scl_io);
		aw_wr32(AW_GPIO_IO(AW_PIN_RST), orig_rst_io);
		aw_wr32(AW_GPIO_CFG(AW_PIN_SDA), orig_sda_cfg);
		aw_wr32(AW_GPIO_CFG(AW_PIN_SCL), orig_scl_cfg);
		aw_wr32(AW_GPIO_CFG(AW_PIN_RST), orig_rst_cfg);
		printf("RMX HAPTIC: no AW8697 at 0x5a (id=%#x); pins restored\n", chip_id);
		goto out;
	}

	if (!aw_configure()) {
		aw_give_up("AW8697 init failed");
		goto out;
	}

	int major = cdevsw_add(-1, &rmx_haptic_cdevsw);
	if (major < 0 || devfs_make_node(makedev(major, 0), DEVFS_CHAR, UID_ROOT,
	    GID_WHEEL, 0666, "hakios-haptic") == NULL) {
		aw_give_up("failed to create /dev/hakios-haptic");
		goto out;
	}
	printf("RMX HAPTIC: AW8697 ready at 0x5a (GPIO98/99 rst=GPIO116, 170 Hz closed-loop)\n");

	enum { H_IDLE, H_PLAYING, H_COOLDOWN } state = H_IDLE;
	uint64_t play_since = 0, cooldown_until = 0, last_health = 0, played_onset = 0;
	uint8_t cur_drv = 0;

	while (!aw_broken) {
		uint64_t now = aw_now_us();
		uint64_t heard = aw_heard_us, quiet = aw_quiet_us, onset = aw_onset_us;
		uint32_t peak = aw_heard_peak;
		bool active = heard != 0 && quiet <= heard && (now - heard) < AW_ACTIVE_US;

		switch (state) {
		case H_IDLE:
			if ((active || (onset > played_onset && (now - onset) < 100000ull)) && peak > AW_SILENT_PEAK) {
				uint8_t drv = aw_drv_for_peak(peak);
				if (aw_start_cont(drv)) {
					state = H_PLAYING;
					play_since = now;
					played_onset = onset;
					cur_drv = drv;
					sys_haptic_events++;
					if (sys_haptic_events <= 16) {
						printf("RMX HAPTIC: event #%d start peak=%u drv=%u\n",
						    sys_haptic_events, peak, drv);
					}
				}
			}
			break;

		case H_PLAYING: {
			uint64_t elapsed = now - play_since;
			if (elapsed >= AW_MAX_PLAY_US) {
				(void)aw_stop_cont();
				cooldown_until = now + AW_MAX_PLAY_US;
				state = H_COOLDOWN;
				printf("RMX HAPTIC: capped at 1000 ms; cooling down\n");
				break;
			}
			/* Ensure short taps run for at least AW_TAP_US (18 ms) before braking. */
			if (!active && elapsed >= AW_TAP_US) {
				(void)aw_stop_cont();
				state = H_IDLE;
				break;
			}
			if (active && peak > AW_SILENT_PEAK) {
				uint8_t drv = aw_drv_for_peak(peak);
				if (drv > cur_drv + 6u || drv + 6u < cur_drv) {
					(void)aw_reg_write(AW_REG_DRV_LVL, drv);
					cur_drv = drv;
				}
			}
			if (now - last_health >= 50000ull) {
				last_health = now;
				if (!aw_check_health()) {
					break;
				}
			}
			break;
		}

		case H_COOLDOWN:
			if (now >= cooldown_until) {
				state = H_IDLE;
			}
			break;
		}
		aw_wait_ms(state == H_PLAYING ? 4u : 12u);
	}

out:
	(void)thread_terminate(current_thread());
	thread_block(THREAD_CONTINUE_NULL);
}

void
rmx1931_haptic_init(void)
{
	int enabled = 1;
	thread_t thread;

	if (aw_started) {
		return;
	}
	aw_started = true;
	(void)PE_parse_boot_argn("rmxhaptic", &enabled, sizeof(enabled));
	if (!enabled) {
		printf("RMX HAPTIC: disabled (rmxhaptic=0)\n");
		return;
	}
	if (kernel_thread_start(aw_thread, NULL, &thread) == KERN_SUCCESS) {
		thread_deallocate(thread);
	} else {
		printf("RMX HAPTIC: kernel_thread_start failed\n");
	}
}

void
rmx1931_haptic_diag_snapshot(struct sweet_diag_peripherals *out)
{
	if (out == NULL) {
		return;
	}
	out->haptic_ready = (aw_gpio != 0 && !aw_broken);
	out->haptic_events = (uint32_t)sys_haptic_events;
	out->haptic_faults = aw_broken ? 1u : 0u;
}
#endif /* ARM64_BOARD_CONFIG_SWEET */
