/*
 * Realme X2 Pro (RMX1931 / samurai, SM8150-AC) rear flashlight driver
 * (/dev/hakios-torch for Control Center & AVFlashlight via libsweet_media.dylib).
 *
 * Hardware facts (from RMX1931 live FDT /soc/qcom,spmi@c440000/qcom,pm8150l@5/
 * qcom,leds@d300 and leds-qpnp-flash-v2.c):
 *   - Peripheral: PM8150L SID 5, base 0xd300 (PPID 0x5d3), qpnp-flash-led-v2
 *   - Channel 0:  led:torch_0 (qcom,id=0, ires-ua=12500, max-current=200 mA)
 *                 + led:switch_0 (led-mask=0x1). Capped here at 125 mA and
 *                 at most 30 s continuous on-time per activation.
 *   - Thermal:    PM8150L temp-alarm (SID 4, 0x2400) + RMX1931 battery temp
 *                 cutoff (>= 45.0 C) + VPH droop / fault status checks every 100 ms.
 *
 * Strictly whitelisted SPMI writes ONLY to PPID 0x5d3 regs:
 *   0x40 SAFETY_TMR(0), 0x43 TGR_CURRENT(0), 0x46 MOD_CTRL,
 *   0x47 IRES, 0x49 STROBE_CTRL(0), 0x4c EN_LED_CTRL.
 *
 * Boot-args:
 *   rmxtorch=0       disable driver
 *   rmxtorch=3       serve /dev/hakios-torch (default)
 *   rmxtorch_max_s=N max continuous seconds (default 30, 1..120)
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
#include <kern/locks.h>
#include <kern/thread.h>
#include <kern/sched_prim.h>
#include <machine/machine_routines.h>
#include <pexpert/pexpert.h>
#include <libkern/libkern.h>
#include <sweet_diag.h>
#include "sweet_spmi.h"
#include "rmx1931_battery.h"

#include "sweet_spmi.h"
extern vm_offset_t ml_io_map(vm_offset_t, vm_size_t);
extern kern_return_t thread_terminate(thread_t);
void rmx1931_torch_init(void);

#define TORCH_SPMI_CORE   0x0c440000u
#define TORCH_SPMI_CHNLS  0x0c600000u
#define TORCH_SPMI_OBS    0x0e600000u
#define TORCH_SPMI_CNFG   0x0c40a000u

#define TORCH_SID         5u
#define TORCH_BASE        0xd300u
#define TORCH_PPID        ((TORCH_SID << 8) | (TORCH_BASE >> 8)) /* 0x5d3 */

#define FLASH_REG_TYPE          0x04u   /* 0x18 */
#define FLASH_REG_SUBTYPE       0x05u   /* >= 0x04 on flash-led-v2 */
#define FLASH_REG_STATUS1       0x08u
#define FLASH_REG_STATUS2       0x09u   /* bit 4 VPH droop, [2:0] thermal */
#define FLASH_REG_INT_RT_STS    0x10u   /* bit 0 fault */
#define FLASH_REG_SAFETY_TMR0   0x40u   /* 0x13 = safety timer disabled (torch) */
#define FLASH_REG_TGR_CURRENT0  0x43u   /* [6:0] current code */
#define FLASH_REG_MOD_CTRL      0x46u   /* bit 7 module enable */
#define FLASH_REG_IRES          0x47u   /* [1:0] LED1 resolution: 0=12.5mA, 3=5.0mA */
#define FLASH_REG_STROBE_CTRL0  0x49u   /* [2:0] 0 = SW strobe */
#define FLASH_REG_EN_LED_CTRL   0x4cu   /* bit 0 LED1 enable */

#define TORCH_MAX_MA            125u    /* conservative continuous torch cap */
#define TORCH_DEFAULT_MAX_SECS  30u

static LCK_GRP_DECLARE(rmx_torch_grp, "rmx-torch");
static LCK_MTX_DECLARE(rmx_torch_lock, &rmx_torch_grp);

static vm_offset_t tr_core, tr_cnfg, tr_obs, tr_ch;
static uint16_t tr_apid = 0xffffu;
static bool tr_started, tr_broken;
static volatile uint32_t tr_wanted;     /* 0..1000 */
static uint32_t tr_shown;
static uint32_t tr_max_secs = TORCH_DEFAULT_MAX_SECS;
static int tr_sleep_chan;
static int sys_torch_level = 0;

SYSCTL_DECL(_kern_rmx1931);
SYSCTL_INT(_kern_rmx1931, OID_AUTO, torch_level, CTLFLAG_RD | CTLFLAG_LOCKED,
    &sys_torch_level, 0, "Current RMX1931 flashlight level (0..1000)");

static uint32_t
tr_rd32(vm_offset_t base, uint32_t off)
{
	uint32_t v = *(volatile uint32_t *)(base + off);
	__asm__ volatile("dmb oshld" ::: "memory");
	return v;
}

static void
tr_wr32(vm_offset_t base, uint32_t off, uint32_t val)
{
	__asm__ volatile("dmb oshst" ::: "memory");
	*(volatile uint32_t *)(base + off) = val;
	__asm__ volatile("dsb osh" ::: "memory");
}

static void
tr_wait_ms(unsigned ms)
{
	uint64_t deadline;
	clock_interval_to_deadline(ms, NSEC_PER_MSEC, &deadline);
	(void)assert_wait_deadline(&tr_sleep_chan, THREAD_UNINT, deadline);
	thread_block(THREAD_CONTINUE_NULL);
}

static uint64_t
tr_now_ms(void)
{
	uint64_t ns = 0;
	absolutetime_to_nanoseconds(mach_absolute_time(), &ns);
	return ns / NSEC_PER_MSEC;
}

static bool
tr_reg_read(uint8_t reg, uint8_t *out)
{
	if (tr_apid == 0xffffu || !tr_obs) {
		return false;
	}
	uint32_t off = 0x80u * (uint32_t)tr_apid;
	bool intrs = sweet_spmi_bus_acquire();
	tr_wr32(tr_obs, off, (1u << 27) | ((uint32_t)reg << 4));
	for (unsigned i = 0; i < 1000; ++i) {
		uint32_t st = tr_rd32(tr_obs, off + 0x08u);
		if (st & 1u) {
			if (st & 0x0eu) {
				sweet_spmi_bus_release(intrs);
				return false;
			}
			*out = (uint8_t)tr_rd32(tr_obs, off + 0x18u);
			sweet_spmi_bus_release(intrs);
			return true;
		}
		delay(1);
	}
	sweet_spmi_bus_release(intrs);
	return false;
}

static bool
tr_reg_writable(uint8_t reg)
{
	return reg == FLASH_REG_SAFETY_TMR0 || reg == FLASH_REG_TGR_CURRENT0 ||
	       reg == FLASH_REG_MOD_CTRL || reg == FLASH_REG_IRES ||
	       reg == FLASH_REG_STROBE_CTRL0 || reg == FLASH_REG_EN_LED_CTRL;
}

static bool
tr_reg_write(uint8_t reg, uint8_t val)
{
	if (tr_broken || !tr_ch || tr_apid == 0xffffu || !tr_reg_writable(reg)) {
		tr_broken = true;
		return false;
	}
	/* Re-verify APID still maps to PPID 0x5d3 before every write. */
	if (((tr_rd32(tr_core, 0x900u + 4u * (uint32_t)tr_apid) >> 8) & 0xfffu) != TORCH_PPID) {
		tr_broken = true;
		return false;
	}
	bool ok = false;
	lck_mtx_lock(&rmx_torch_lock);
	bool intrs = sweet_spmi_bus_acquire();
	tr_wr32(tr_ch, 0x10u, val);
	tr_wr32(tr_ch, 0x00u, (0u << 27) | ((uint32_t)reg << 4));
	for (unsigned i = 0; i < 1000; ++i) {
		uint32_t st = tr_rd32(tr_ch, 0x08u);
		if (st & 1u) {
			ok = (st & 0x0eu) == 0;
			break;
		}
		delay(1);
	}
	sweet_spmi_bus_release(intrs);
	lck_mtx_unlock(&rmx_torch_lock);
	if (!ok) {
		tr_broken = true;
		return false;
	}
	uint8_t rb = 0xff;
	if (!tr_reg_read(reg, &rb) || rb != val) {
		printf("RMX TORCH: verify mismatch reg=%#x wrote=%#x read=%#x\n", reg, val, rb);
		tr_broken = true;
		return false;
	}
	return true;
}

static bool
tr_reg_mask(uint8_t reg, uint8_t mask, uint8_t val)
{
	uint8_t cur = 0;
	if (!tr_reg_read(reg, &cur)) {
		return false;
	}
	uint8_t next = (uint8_t)((cur & ~mask) | (val & mask));
	return next == cur ? true : tr_reg_write(reg, next);
}

static bool
tr_hw_off(void)
{
	bool a = tr_reg_mask(FLASH_REG_EN_LED_CTRL, 0x01u, 0x00u);
	bool b = tr_reg_mask(FLASH_REG_TGR_CURRENT0, 0x7fu, 0x00u);
	bool c = tr_reg_write(FLASH_REG_SAFETY_TMR0, 0x13u);
	bool d = tr_reg_write(FLASH_REG_MOD_CTRL, 0x00u);
	return a && b && c && d;
}

static bool
tr_hw_on(uint32_t level_1000)
{
	if (level_1000 == 0) {
		return tr_hw_off();
	}
	if (level_1000 > 1000u) {
		level_1000 = 1000u;
	}
	/* Scale 1..1000 -> 13..125 mA; apply PM8150L_IRES_WA (5 mA step) for <= 20 mA. */
	uint32_t ma = (TORCH_MAX_MA * level_1000 + 999u) / 1000u;
	if (ma < 10u) {
		ma = 10u;
	}
	uint8_t ires_bits = 0x00u;      /* 12.5 mA */
	uint8_t code = 0u;
	if (ma <= 20u) {
		ires_bits = 0x03u;      /* 5.0 mA per PM8150L_IRES_WA */
		code = (uint8_t)((ma * 1000u / 5000u) - 1u);
	} else {
		uint32_t steps = (ma * 1000u) / 12500u;
		code = (uint8_t)((steps > 0 ? steps - 1u : 0u));
		if (code > 9u) {
			code = 9u;      /* 125 mA hard ceiling */
		}
	}
	if (!tr_reg_mask(FLASH_REG_STROBE_CTRL0, 0x07u, 0x00u) ||
	    !tr_reg_mask(FLASH_REG_IRES, 0x03u, ires_bits) ||
	    !tr_reg_mask(FLASH_REG_TGR_CURRENT0, 0x7fu, code) ||
	    !tr_reg_write(FLASH_REG_SAFETY_TMR0, 0x13u) ||
	    !tr_reg_write(FLASH_REG_MOD_CTRL, 0x80u) ||
	    !tr_reg_mask(FLASH_REG_EN_LED_CTRL, 0x01u, 0x01u)) {
		(void)tr_hw_off();
		return false;
	}
	return true;
}

static const char *
tr_check_trouble(void)
{
	uint8_t rt = 0, s2 = 0;
	if (!tr_reg_read(FLASH_REG_INT_RT_STS, &rt) || !tr_reg_read(FLASH_REG_STATUS2, &s2)) {
		return "flash status unreadable";
	}
	if (rt & 0x01u) {
		return "flash fault interrupt";
	}
	if (s2 & 0x17u) {
		return "VPH droop or LED thermal derate";
	}
	/* PM8150L temp-alarm (SID 4, 0x2405 subtype / 0x2408 status). */
	uint8_t t_sub = 0, t_st = 0;
	if (sweet_spmi_read(4, 0x2405u, &t_sub) == 0 &&
	    sweet_spmi_read(4, 0x2408u, &t_st) == 0) {
		unsigned stage = (t_sub == 0x08u) ? (t_st & 0x03u) : ((t_st >> 4) & 0x07u);
		if (stage > 0) {
			return "PM8150L thermal alarm stage > 0";
		}
	}
	int bat_deci_c = 250;
	if (rmx1931_battery_temperature(&bat_deci_c) && bat_deci_c >= 450) {
		return "battery temperature >= 45 C";
	}
	return NULL;
}

static int
torch_open(__unused dev_t dev, __unused int flags, __unused int devtype, __unused struct proc *p)
{
	return 0;
}

static int
torch_read(__unused dev_t dev, struct uio *uio, __unused int ioflag)
{
	if (uio_offset(uio) > 0) {
		return 0;
	}
	char line[16];
	int len = snprintf(line, sizeof(line), "%u\n", tr_shown);
	return uiomove(line, len, uio);
}

static int
torch_write(__unused dev_t dev, struct uio *uio, __unused int ioflag)
{
	char buf[16];
	user_ssize_t resid = uio_resid(uio);
	if (resid <= 0 || resid > (user_ssize_t)sizeof(buf)) {
		return EINVAL;
	}
	int len = (int)resid;
	bzero(buf, sizeof(buf));
	int err = uiomove(buf, len, uio);
	if (err) {
		return err;
	}
	uint32_t level = 0;
	/* Accept both binary uint32_t (libsweet_media.dylib) and ASCII ("0".."1000\n"). */
	bool ascii = true;
	for (int i = 0; i < len; ++i) {
		char c = buf[i];
		if (!((c >= '0' && c <= '9') || c == ' ' || c == '\n' || c == '\r')) {
			ascii = false;
			break;
		}
	}
	if (len == 4 && !ascii) {
		memcpy(&level, buf, sizeof(level));
	} else if (ascii) {
		const char *p = buf;
		while (*p == ' ') {
			p++;
		}
		if (*p < '0' || *p > '9') {
			return EINVAL;
		}
		while (*p >= '0' && *p <= '9') {
			level = level * 10u + (uint32_t)(*p++ - '0');
			if (level > 1000u) {
				level = 1000u;
			}
		}
	} else if (len == 4) {
		memcpy(&level, buf, sizeof(level));
	} else {
		return EINVAL;
	}
	if (level > 1000u) {
		level = 1000u;
	}
	tr_wanted = level;
	wakeup(&tr_sleep_chan);
	return 0;
}

static const struct cdevsw rmx_torch_cdevsw = {
	.d_open       = torch_open,
	.d_close      = torch_open,
	.d_read       = torch_read,
	.d_write      = torch_write,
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
tr_thread(void *arg __unused, wait_result_t wr __unused)
{
	uint32_t applied = 0;
	uint64_t since = 0, last_check = 0;
	bool wait_zero = false;

	while (!tr_broken) {
		uint32_t want = tr_wanted;
		uint64_t now = tr_now_ms();

		if (want == 0) {
			wait_zero = false;
		}
		if (wait_zero) {
			want = 0;
		}
		if (want != applied) {
			if (tr_hw_on(want)) {
				if (applied == 0 && want != 0) {
					since = now;
				}
				applied = want;
				tr_shown = want;
				sys_torch_level = (int)want;
				printf("RMX TORCH: level %u/1000\n", want);
			} else {
				printf("RMX TORCH: hardware write failed; disabling torch\n");
				break;
			}
		}
		if (applied != 0 && now - since >= (uint64_t)tr_max_secs * 1000ull) {
			printf("RMX TORCH: %u s safety limit reached; turning off\n", tr_max_secs);
			wait_zero = true;
			(void)tr_hw_off();
			applied = 0;
			tr_shown = 0;
			sys_torch_level = 0;
			continue;
		}
		if (applied != 0 && now - last_check >= 100ull) {
			last_check = now;
			const char *why = tr_check_trouble();
			if (why != NULL) {
				printf("RMX TORCH: emergency off (%s)\n", why);
				wait_zero = true;
				(void)tr_hw_off();
				applied = 0;
				tr_shown = 0;
				sys_torch_level = 0;
			}
		}
		tr_wait_ms(applied != 0 ? 25u : 100u);
	}
	(void)tr_hw_off();
	sys_torch_level = 0;
	(void)thread_terminate(current_thread());
	thread_block(THREAD_CONTINUE_NULL);
}

void
rmx1931_torch_init(void)
{
	uint32_t mode = 3;
	thread_t thread;

	if (tr_started) {
		return;
	}
	tr_started = true;
	(void)PE_parse_boot_argn("rmxtorch", &mode, sizeof(mode));
	if (mode == 0) {
		printf("RMX TORCH: disabled (rmxtorch=0)\n");
		return;
	}
	(void)PE_parse_boot_argn("rmxtorch_max_s", &tr_max_secs, sizeof(tr_max_secs));
	if (tr_max_secs < 1u || tr_max_secs > 120u) {
		tr_max_secs = TORCH_DEFAULT_MAX_SECS;
	}

	(void)sweet_spmi_init();
	tr_core = ml_io_map(TORCH_SPMI_CORE, 0x2000);
	tr_cnfg = ml_io_map(TORCH_SPMI_CNFG, 0x1000);
	tr_obs = ml_io_map(TORCH_SPMI_OBS, 0x10000);
	if (!tr_core || !tr_cnfg || !tr_obs) {
		printf("RMX TORCH: SPMI map failed\n");
		return;
	}
	uint32_t ver = tr_rd32(tr_core, 0);
	uint32_t napids = tr_rd32(tr_core, 4u) & 0x7ffu;
	if (ver < 0x50000000u || ver >= 0x70000000u || napids == 0 || napids > 512u) {
		return;
	}
	uint16_t found = 0xffffu;
	uint32_t owner = 7u;
	for (uint32_t i = 0; i < napids; ++i) {
		uint32_t apid_map = tr_rd32(tr_core, 0x900u + 4u * i);
		if (!apid_map || ((apid_map >> 8) & 0xfffu) != TORCH_PPID) {
			continue;
		}
		uint32_t own = tr_rd32(tr_cnfg, 0x700u + 4u * i) & 7u;
		if (found == 0xffffu || own == 0) {
			found = (uint16_t)i;
			owner = own;
		}
	}
	if (found == 0xffffu || owner != 0) {
		printf("RMX TORCH: PM8150L flash (ppid=%#x) unavailable apid=%#x owner=%u\n",
		    TORCH_PPID, found, owner);
		return;
	}
	tr_apid = found;
	uint8_t type = 0, subtype = 0;
	if (!tr_reg_read(FLASH_REG_TYPE, &type) ||
	    !tr_reg_read(FLASH_REG_SUBTYPE, &subtype) ||
	    type != 0x18u || subtype < 0x04u) {
		printf("RMX TORCH: unexpected peripheral type=%#x subtype=%#x\n", type, subtype);
		tr_apid = 0xffffu;
		return;
	}
	tr_ch = ml_io_map((vm_offset_t)(TORCH_SPMI_CHNLS + 0x10000ul * (uintptr_t)found), 0x1000);
	if (!tr_ch) {
		printf("RMX TORCH: SPMI channel map failed\n");
		return;
	}
	int major = cdevsw_add(-1, &rmx_torch_cdevsw);
	if (major < 0 || devfs_make_node(makedev(major, 0), DEVFS_CHAR, UID_ROOT,
	    GID_WHEEL, 0666, "hakios-torch") == NULL) {
		printf("RMX TORCH: failed to create /dev/hakios-torch\n");
		return;
	}
	printf("RMX TORCH: /dev/hakios-torch ready (PM8150L ppid=%#x apid=%u type=%#x sub=%#x max=%umA/%us)\n",
	    TORCH_PPID, found, type, subtype, TORCH_MAX_MA, tr_max_secs);
	if (kernel_thread_start(tr_thread, NULL, &thread) == KERN_SUCCESS) {
		thread_deallocate(thread);
	}
}

void
rmx1931_torch_diag_snapshot(struct sweet_diag_peripherals *out)
{
	if (out == NULL) {
		return;
	}
	out->torch_ready = (tr_ch != 0 && !tr_broken);
	out->torch_fault = tr_broken;
	out->torch_level = (uint32_t)sys_torch_level;
}
#endif /* ARM64_BOARD_CONFIG_SWEET */
