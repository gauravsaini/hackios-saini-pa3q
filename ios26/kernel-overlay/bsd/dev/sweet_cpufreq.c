/*
 * flame / RMX1931 (SM8150 / SM8150-AC) CPU frequency: the OSM hardware DCVS
 * keeps a frequency table per cluster and takes a desired table index per
 * cluster; voltage (CPR) and thermal limits (LMh) stay in hardware.
 *
 * Boot-arg flamecpufreq:
 *   0       leave ABL boot clocks untouched
 *   1       all-core max turbo (1785 / 2419 / 2956 MHz; high voltage/heat)
 *   2       static voltage-knee sweet spot (1632 / 1805 / 2016 MHz)
 *   3       (default) dynamic touch + frame-rate OSM governor:
 *             - Active / Touch / Boot (<45s): 1785 / 2419 / 2841 MHz
 *             - Screen-On Idle:               1382 / 1708 / 1900 MHz
 *             - Screen-Off Sleep:              576 /  710 /  825 MHz
 *   N > 3   static highest entry at or below N MHz across all clusters
 */
#if defined(ARM64_BOARD_CONFIG_SWEET)
#include <sys/param.h>
#include <sys/systm.h>
#include <kern/clock.h>
#include <kern/locks.h>
#include <kern/thread_call.h>
#include <machine/machine_routines.h>
#include <pexpert/pexpert.h>
#include <sweet_diag.h>

extern vm_offset_t ml_io_map(vm_offset_t, vm_size_t);
extern bool sweet_fb_is_blanked(void);
void sweet_cpufreq_init(void);

#define OSM_FREQ_REG            0x110u          /* + 32 * index */
#define OSM_ROW                 32u
#define OSM_ROWS                40u
#define OSM_DESIRED             0x920u          /* + 4 * core in cluster; core 0 drives the policy */
#define OSM_XO_KHZ              19200u
#define OSM_CLUSTERS            3u
#define OSM_GOV_TICK_MS         250u
#define OSM_BOOT_BOOST_NS       (45ULL * NSEC_PER_SEC)
#define OSM_TOUCH_BOOST_NS      (3000ULL * NSEC_PER_MSEC)

enum {
	OSM_TIER_SLEEP  = 0,
	OSM_TIER_IDLE   = 1,
	OSM_TIER_ACTIVE = 2,
	OSM_TIERS       = 3,
};

static const struct {
	const char *name;
	uint32_t pa;
	unsigned sweet_mhz;
	unsigned tier_cap_mhz[OSM_TIERS];       /* SLEEP, IDLE, ACTIVE */
} osm_clusters[OSM_CLUSTERS] = {
	{"pwrcl (A55 x4)",     0x18323000u, 1632u, { 576u, 1383u, 1786u}},
	{"perfcl (A76 x3)",    0x18325800u, 1805u, { 711u, 1709u, 2420u}},
	{"perfpcl (A76 prime)",0x18327800u, 2016u, { 826u, 1901u, 2842u}},
};

static vm_offset_t osm_base[OSM_CLUSTERS];
static unsigned osm_tier_idx[OSM_CLUSTERS][OSM_TIERS];
static unsigned osm_tier_mhz[OSM_CLUSTERS][OSM_TIERS];
static volatile int osm_cur_tier = OSM_TIER_ACTIVE;
static volatile bool osm_dyn_ready = false;
static uint64_t osm_boot_abs;
static _Atomic uint64_t osm_boost_abs;
static _Atomic uint64_t osm_swaps;
static uint64_t osm_last_swaps;
static thread_call_t osm_gov_call;
static LCK_GRP_DECLARE(osm_lock_grp, "sweet-cpufreq");
static LCK_SPIN_DECLARE(osm_lock, &osm_lock_grp);

static uint32_t
osm_rd(vm_offset_t base, uint32_t off)
{
	uint32_t v = *(volatile uint32_t *)(base + off);
	__asm__ volatile("dmb oshld" ::: "memory");
	return v;
}

static inline void
osm_wr_desired(unsigned c, unsigned idx, unsigned mhz)
{
	vm_offset_t base = osm_base[c];
	if (!base) {
		return;
	}
	__asm__ volatile("dmb oshst" ::: "memory");
	*(volatile uint32_t *)(base + OSM_DESIRED) = idx;
	__asm__ volatile("dsb osh" ::: "memory");
	sweet_cpufreq_record(c, mhz);
}

static void
osm_apply_tier(int tier)
{
	if (tier < 0 || tier >= OSM_TIERS) {
		return;
	}
	lck_spin_lock(&osm_lock);
	if (tier < OSM_TIER_ACTIVE) {
		uint64_t boost = __c11_atomic_load(&osm_boost_abs, __ATOMIC_RELAXED);
		uint64_t now = mach_absolute_time(), age_ns = UINT64_MAX;
		if (boost != 0 && now >= boost) {
			absolutetime_to_nanoseconds(now - boost, &age_ns);
		}
		if (age_ns < OSM_TOUCH_BOOST_NS) {
			tier = OSM_TIER_ACTIVE;
		}
	}
	if (tier != osm_cur_tier) {
		osm_cur_tier = tier;
		for (unsigned c = 0; c < OSM_CLUSTERS; ++c) {
			osm_wr_desired(c, osm_tier_idx[c][tier], osm_tier_mhz[c][tier]);
		}
	}
	lck_spin_unlock(&osm_lock);
}

void
sweet_cpufreq_boost(void)
{
	if (!osm_dyn_ready) {
		return;
	}
	__c11_atomic_store(&osm_boost_abs, mach_absolute_time(), __ATOMIC_RELAXED);
	if (osm_cur_tier != OSM_TIER_ACTIVE) {
		osm_apply_tier(OSM_TIER_ACTIVE);
	}
}

void
sweet_cpufreq_note_swap(void)
{
	__c11_atomic_fetch_add(&osm_swaps, 1u, __ATOMIC_RELAXED);
	if (osm_dyn_ready && osm_cur_tier == OSM_TIER_SLEEP) {
		osm_apply_tier(OSM_TIER_IDLE);
	}
}

static void
osm_gov_tick(__unused thread_call_param_t p0, __unused thread_call_param_t p1)
{
	uint64_t now = mach_absolute_time();
	uint64_t boot_ns = 0, touch_ns = UINT64_MAX;
	if (now >= osm_boot_abs) {
		absolutetime_to_nanoseconds(now - osm_boot_abs, &boot_ns);
	}
	uint64_t boost = __c11_atomic_load(&osm_boost_abs, __ATOMIC_RELAXED);
	if (boost != 0 && now >= boost) {
		absolutetime_to_nanoseconds(now - boost, &touch_ns);
	}
	uint64_t swaps = __c11_atomic_load(&osm_swaps, __ATOMIC_RELAXED);
	uint64_t delta_swaps = swaps - osm_last_swaps;
	osm_last_swaps = swaps;

	int want_tier;
	if (boot_ns < OSM_BOOT_BOOST_NS || touch_ns < OSM_TOUCH_BOOST_NS || delta_swaps >= 2u) {
		want_tier = OSM_TIER_ACTIVE;
	} else if (sweet_fb_is_blanked()) {
		want_tier = OSM_TIER_SLEEP;
	} else {
		want_tier = OSM_TIER_IDLE;
	}
	osm_apply_tier(want_tier);

	uint64_t deadline = 0;
	clock_interval_to_deadline(OSM_GOV_TICK_MS, NSEC_PER_MSEC, &deadline);
	thread_call_enter_delayed(osm_gov_call, deadline);
}

void
sweet_cpufreq_init(void)
{
	unsigned want = 3;
	(void)PE_parse_boot_argn("flamecpufreq", &want, sizeof(want));
	osm_boot_abs = mach_absolute_time();
	unsigned mapped = 0;

	for (unsigned c = 0; c < OSM_CLUSTERS; ++c) {
		vm_offset_t base = ml_io_map(osm_clusters[c].pa, 0x1000);
		if (!base) {
			printf("SWEET CPUFREQ: %s: map failed\n", osm_clusters[c].name);
			continue;
		}
		osm_base[c] = base;
		unsigned cap_mhz = (want == 2) ? osm_clusters[c].sweet_mhz :
		    (want == 3) ? osm_clusters[c].tier_cap_mhz[OSM_TIER_ACTIVE] :
		    ((want > 3) ? want : 0u);
		uint32_t cur = osm_rd(base, OSM_DESIRED);
		unsigned best = cur, best_khz = 0, prev_khz = 0, n = 0;
		unsigned t_idx[OSM_TIERS] = { cur, cur, cur };
		unsigned t_khz[OSM_TIERS] = { 0, 0, 0 };
		char line[256];
		unsigned len = 0;
		for (unsigned i = 0; i < OSM_ROWS; ++i) {
			uint32_t data = osm_rd(base, OSM_FREQ_REG + i * OSM_ROW);
			unsigned src = data >> 30, lval = data & 0xffu, cores = (data >> 16) & 7u;
			unsigned khz = src ? OSM_XO_KHZ * lval : 300000u;
			if (i > 0 && khz == prev_khz) {
				break;
			}
			prev_khz = khz;
			n = i + 1;
			if (len < sizeof(line) - 16) {
				len += snprintf(line + len, sizeof(line) - len, " %u%s", khz / 1000,
				    cores == 1 ? "*" : "");
			}
			/* Cluster 2 (perfpcl) is a physical 1-core cluster; its top OPPs all report cores==1. */
			if (cores == 1 && c != 2u) {
				continue;
			}
			for (unsigned t = 0; t < OSM_TIERS; ++t) {
				if (khz / 1000 <= osm_clusters[c].tier_cap_mhz[t] && khz > t_khz[t]) {
					t_khz[t] = khz;
					t_idx[t] = i;
				}
			}
			if (cap_mhz > 0 && khz / 1000 > cap_mhz) {
				continue;
			}
			if (khz > best_khz) {
				best_khz = khz;
				best = i;
			}
		}
		for (unsigned t = 0; t < OSM_TIERS; ++t) {
			osm_tier_idx[c][t] = t_khz[t] ? t_idx[t] : best;
			osm_tier_mhz[c][t] = (t_khz[t] ? t_khz[t] : best_khz) / 1000;
		}
		printf("SWEET CPUFREQ: %s table (MHz, *=1-core boost):%s\n", osm_clusters[c].name, line);
		if (want == 0 || best_khz == 0 || best >= n) {
			printf("SWEET CPUFREQ: %s index %u kept\n", osm_clusters[c].name, cur);
			continue;
		}
		osm_wr_desired(c, best, best_khz / 1000);
		mapped++;
		printf("SWEET CPUFREQ: %s index %u -> %u (%u MHz), reads back %u (sleep=%u idle=%u active=%u MHz)\n",
		    osm_clusters[c].name, cur, best, best_khz / 1000, osm_rd(base, OSM_DESIRED),
		    osm_tier_mhz[c][OSM_TIER_SLEEP], osm_tier_mhz[c][OSM_TIER_IDLE], osm_tier_mhz[c][OSM_TIER_ACTIVE]);
	}

	if (want == 3 && mapped > 0) {
		osm_gov_call = thread_call_allocate(osm_gov_tick, NULL);
		if (osm_gov_call != NULL) {
			osm_cur_tier = OSM_TIER_ACTIVE;
			osm_dyn_ready = true;
			uint64_t deadline = 0;
			clock_interval_to_deadline(OSM_GOV_TICK_MS, NSEC_PER_MSEC, &deadline);
			thread_call_enter_delayed(osm_gov_call, deadline);
			printf("SWEET CPUFREQ: dynamic OSM governor active (tick=%u ms)\n", OSM_GOV_TICK_MS);
		}
	}
}
#endif /* ARM64_BOARD_CONFIG_SWEET */
