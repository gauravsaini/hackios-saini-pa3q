/*
 * pa3q-probe: freestanding read-only ARM64 userspace probe for Samsung Galaxy S25 Ultra (pa3q).
 * Executed from /data/local/tmp under u:r:shell:s0 by tools/android/pa3q-inspect.sh to verify
 * kernel ABI (AT_PAGESZ, HWCAP), QTimer CNTFRQ_EL0, MIDR_EL1, sysinfo RAM, cpu0..7 sysfs
 * topology, and exact SELinux/DAC permission boundaries without libc or device modification.
 *
 * Strictly read-only: uses only O_RDONLY / O_RDONLY|O_DIRECTORY, uname, getuid, geteuid,
 * sysinfo, syslog(SYSLOG_ACTION_SIZE_BUFFER=10), and EL0 MRS reads.
 */

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef unsigned long u64;

#define AT_FDCWD (-100)
#define O_RDONLY 0
#define O_RDONLY_DIRECTORY 040000       /* O_DIRECTORY | O_RDONLY on arm64 */

#define __NR_openat 56
#define __NR_close 57
#define __NR_read 63
#define __NR_write 64
#define __NR_exit 93
#define __NR_syslog 116
#define __NR_uname 160
#define __NR_getuid 174
#define __NR_geteuid 175
#define __NR_sysinfo 179

#define SYSLOG_ACTION_SIZE_BUFFER 10

#define AT_NULL 0
#define AT_PAGESZ 6
#define AT_HWCAP 16
#define AT_HWCAP2 26

struct auxv_entry {
	u64 a_type;
	u64 a_val;
};

struct utsname_linux {
	char sysname[65];
	char nodename[65];
	char release[65];
	char version[65];
	char machine[65];
	char domainname[65];
};

struct sysinfo_linux {
	long uptime;
	u64 loads[3];
	u64 totalram;
	u64 freeram;
	u64 sharedram;
	u64 bufferram;
	u64 totalswap;
	u64 freeswap;
	u16 procs;
	u16 pad;
	u64 totalhigh;
	u64 freehigh;
	u32 mem_unit;
};

static long
sys(long n, long a, long b, long c, long d)
{
	register long x8 __asm__("x8") = n, x0 __asm__("x0") = a, x1 __asm__("x1") = b;
	register long x2 __asm__("x2") = c, x3 __asm__("x3") = d;
	__asm__ volatile ("svc 0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3) : "memory");
	return x0;
}

static void
say(const char *s)
{
	long n = 0;
	while (s[n]) {
		n++;
	}
	if (n > 0) {
		sys(__NR_write, 1, (long)s, n, 0);
	}
}

static void
say_u64(u64 v)
{
	char b[24];
	int i = 23;
	b[i] = 0;
	do {
		b[--i] = (char)('0' + (v % 10));
		v /= 10;
	} while (v);
	say(b + i);
}

static void
say_hex64(u64 v, int width)
{
	static const char hex[] = "0123456789abcdef";
	char b[19];
	int i = 18;
	b[i] = 0;
	for (int d = 0; d < 16; d++) {
		b[--i] = hex[v & 0xf];
		v >>= 4;
		if (v == 0 && (18 - i) >= width) {
			break;
		}
	}
	say("0x");
	say(b + i);
}

static void
say_hex_byte(u8 v)
{
	static const char hex[] = "0123456789abcdef";
	char b[3];
	b[0] = hex[(v >> 4) & 0xf];
	b[1] = hex[v & 0xf];
	b[2] = 0;
	say(b);
}

static void
say_errno(long err)
{
	if (err == 13) {
		say("EACCES(13)");
	} else if (err == 1) {
		say("EPERM(1)");
	} else if (err == 2) {
		say("ENOENT(2)");
	} else {
		say("ERR(");
		say_u64((u64)err);
		say(")");
	}
}

static long
read_sysfs_line(const char *path, char *buf, long cap)
{
	long fd = sys(__NR_openat, AT_FDCWD, (long)path, O_RDONLY, 0);
	if (fd < 0) {
		return fd;
	}
	long n = sys(__NR_read, fd, (long)buf, cap - 1, 0);
	sys(__NR_close, fd, 0, 0, 0);
	if (n < 0) {
		return n;
	}
	while (n > 0 && (buf[n - 1] == '\n' || buf[n - 1] == '\r' || buf[n - 1] == ' ')) {
		n--;
	}
	buf[n] = 0;
	return n;
}

static void
build_cpu_path(char *dst, int cpu, const char *suffix)
{
	const char *prefix = "/sys/devices/system/cpu/cpu";
	int i = 0;
	while (prefix[i]) {
		dst[i] = prefix[i];
		i++;
	}
	dst[i++] = (char)('0' + cpu);
	int j = 0;
	while (suffix[j]) {
		dst[i++] = suffix[j++];
	}
	dst[i] = 0;
}

static int
probe_file_read(const char *path, int is_dir, u8 *magic_out, long *read_out)
{
	long fd = sys(__NR_openat, AT_FDCWD, (long)path, is_dir ? O_RDONLY_DIRECTORY : O_RDONLY, 0);
	if (fd < 0) {
		say("perm_boundary path=");
		say(path);
		say(" status=");
		say_errno(-fd);
		say("\n");
		return (int)fd;
	}
	if (is_dir) {
		sys(__NR_close, fd, 0, 0, 0);
		say("perm_boundary path=");
		say(path);
		say(" status=OK\n");
		return 0;
	}
	u8 buf[16];
	long n = sys(__NR_read, fd, (long)buf, sizeof(buf), 0);
	sys(__NR_close, fd, 0, 0, 0);
	if (n < 0) {
		say("perm_boundary path=");
		say(path);
		say(" status=");
		say_errno(-n);
		say("\n");
		return (int)n;
	}
	if (magic_out && n >= 2) {
		magic_out[0] = buf[0];
		magic_out[1] = buf[1];
	}
	if (read_out) {
		*read_out = n;
	}
	say("perm_boundary path=");
	say(path);
	say(" status=OK read_bytes=");
	say_u64((u64)n);
	if (magic_out && n >= 2) {
		say(" magic=");
		say_hex_byte(buf[0]);
		say_hex_byte(buf[1]);
	}
	say("\n");
	return 0;
}

int
main(int argc, char **argv)
{
	int ok = 1;
	long uid = sys(__NR_getuid, 0, 0, 0, 0);
	long euid = sys(__NR_geteuid, 0, 0, 0, 0);

	say("probe_exec=ok uid=");
	say_u64((u64)uid);
	say(" euid=");
	say_u64((u64)euid);
	say("\n");

	/* Walk argv -> envp -> auxv */
	char **envp = argv + argc + 1;
	while (*envp) {
		envp++;
	}
	struct auxv_entry *auxv = (struct auxv_entry *)(envp + 1);
	u64 pagesz = 0, hwcap = 0, hwcap2 = 0;
	for (; auxv->a_type != AT_NULL; auxv++) {
		if (auxv->a_type == AT_PAGESZ) {
			pagesz = auxv->a_val;
		} else if (auxv->a_type == AT_HWCAP) {
			hwcap = auxv->a_val;
		} else if (auxv->a_type == AT_HWCAP2) {
			hwcap2 = auxv->a_val;
		}
	}
	say("auxv pagesz=");
	say_u64(pagesz);
	say(" hwcap=");
	say_hex64(hwcap, 16);
	say(" hwcap2=");
	say_hex64(hwcap2, 16);
	say("\n");
	if (pagesz != 4096) {
		ok = 0;
	}

	u64 cntfrq = 0, midr = 0;
	__asm__ volatile ("mrs %0, cntfrq_el0" : "=r"(cntfrq));
	__asm__ volatile ("mrs %0, midr_el1" : "=r"(midr));
	say("arch cntfrq_hz=");
	say_u64(cntfrq);
	say(" mrs_midr=");
	say_hex64(midr, 16);
	say("\n");
	if (cntfrq == 0) {
		ok = 0;
	}

	struct utsname_linux uts;
	for (u64 i = 0; i < sizeof(uts); i++) {
		((u8 *)&uts)[i] = 0;
	}
	if (sys(__NR_uname, (long)&uts, 0, 0, 0) == 0) {
		say("uname sysname=");
		say(uts.sysname);
		say(" machine=");
		say(uts.machine);
		say(" release=");
		say(uts.release);
		say("\n");
	} else {
		say("uname status=ERR\n");
		ok = 0;
	}

	struct sysinfo_linux si;
	for (u64 i = 0; i < sizeof(si); i++) {
		((u8 *)&si)[i] = 0;
	}
	u64 totalram_bytes = 0;
	if (sys(__NR_sysinfo, (long)&si, 0, 0, 0) == 0) {
		u64 unit = si.mem_unit ? si.mem_unit : 1;
		totalram_bytes = si.totalram * unit;
		say("sysinfo totalram_bytes=");
		say_u64(totalram_bytes);
		say(" mem_unit=");
		say_u64(si.mem_unit);
		say("\n");
	} else {
		say("sysinfo status=ERR\n");
		ok = 0;
	}
	if (totalram_bytes == 0) {
		ok = 0;
	}

	/* cpu0..7 sysfs topology & MIDR */
	for (int cpu = 0; cpu < 8; cpu++) {
		char path[128];
		char midr_s[64], cap_s[32], clus_s[32];
		build_cpu_path(path, cpu, "/regs/identification/midr_el1");
		long r1 = read_sysfs_line(path, midr_s, sizeof(midr_s));
		build_cpu_path(path, cpu, "/cpu_capacity");
		long r2 = read_sysfs_line(path, cap_s, sizeof(cap_s));
		build_cpu_path(path, cpu, "/topology/cluster_id");
		long r3 = read_sysfs_line(path, clus_s, sizeof(clus_s));

		say("cpu");
		say_u64((u64)cpu);
		if (r1 > 0 && r2 > 0 && r3 > 0) {
			say(" midr_el1=");
			say(midr_s);
			say(" cpu_capacity=");
			say(cap_s);
			say(" cluster_id=");
			say(clus_s);
			say(" status=OK\n");
		} else {
			say(" status=ERR\n");
			ok = 0;
		}
	}

	/* Expected readable paths */
	u8 gz_magic[2] = {0, 0};
	long gz_read = 0;
	if (probe_file_read("/proc/config.gz", 0, gz_magic, &gz_read) != 0 ||
	    gz_read < 2 || gz_magic[0] != 0x1f || gz_magic[1] != 0x8b) {
		ok = 0;
	}
	if (probe_file_read("/vendor/etc/fstab.qcom", 0, 0, 0) != 0) {
		ok = 0;
	}
	if (probe_file_read("/vendor/firmware/gen80000_sqe.fw", 0, 0, 0) != 0) {
		ok = 0;
	}
	if (probe_file_read("/vendor/firmware/tsp_synaptics/s3916t_pa3.bin", 0, 0, 0) != 0) {
		ok = 0;
	}
	if (probe_file_read("/proc/device-tree/reserved-memory", 1, 0, 0) != 0) {
		ok = 0;
	}

	/* Expected root-only / locked paths (record status without failing on EACCES) */
	probe_file_read("/sys/firmware/fdt", 0, 0, 0);
	probe_file_read("/proc/iomem", 0, 0, 0);
	probe_file_read("/dev/block/by-name/boot_a", 0, 0, 0);

	long klog = sys(__NR_syslog, SYSLOG_ACTION_SIZE_BUFFER, 0, 0, 0);
	say("perm_boundary path=syslog(10) status=");
	if (klog >= 0) {
		say("OK size=");
		say_u64((u64)klog);
	} else {
		say_errno(-klog);
	}
	say("\n");

	say("probe_result=");
	say(ok ? "PASS\n" : "FAIL\n");
	return ok ? 0 : 1;
}

/* Entry point: argc and argv on stack as left by Linux aarch64 kernel */
__attribute__((naked, noreturn)) void
_start(void)
{
	__asm__ volatile (
		"ldr x0, [sp]\n"
		"add x1, sp, #8\n"
		"bl main\n"
		"mov x8, #93\n"         /* __NR_exit */
		"svc 0\n");
}
