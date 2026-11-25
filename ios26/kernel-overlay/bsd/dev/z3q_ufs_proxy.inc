/* S20 z3q: UEFI block proxy (writes require explicit bounded loader offer). No UFS controller/PHY register writes.
 * Wire layout matches xnuloader block protocol version 3. */
#define BLOCK_MAX_PARTS 160
#define BLOCK_MAGIC 0x4b434f4c42574452ULL
#define BLOCK_VERSION 3
struct loader_block_part {
	char name[36];
	uint32_t block_size;
	uint64_t blocks;
	uint64_t start_lba;            /* where it begins on its unit, in the unit's blocks */
	uint16_t unit;                 /* the unit it is on, its number among the units; 0xffff: not known */
	uint8_t lun;                   /* a unit's logical unit number as its device path says; 0xff: it does not */
	uint8_t flags;                 /* BLOCK_PART_UNIT */
	uint32_t reserved;
};

struct loader_block {
	uint64_t magic;
	uint32_t version, size;
	uint32_t parts, buffer_size;
	uint64_t buffer_pa;
	/*
	 * Which partition the loader will take writes for this run (its index plus one; 0: none) and
	 * from which of its blocks. They sit in what was padding, so the page is the size and the
	 * version it was and one phone goes on being shared: a loader built before writes existed
	 * leaves them zero, which is no write, and a kernel built before them leaves ask.op zero,
	 * which is a read.
	 */
	uint32_t write_part_plus_one;
	uint32_t write_reserved;
	uint64_t write_first;
	struct {
		volatile uint32_t request;
		uint32_t part;
		uint64_t lba, count;
		uint32_t op;                   /* BLOCK_OP_READ, BLOCK_OP_WRITE */
		uint32_t reserved;
	} ask __attribute__((aligned(128)));
	struct {
		volatile uint32_t answered;
		uint32_t reserved;
		int64_t status;
		uint64_t served, failed, bytes, ticks;
	} answer __attribute__((aligned(128)));
	struct loader_block_part part[BLOCK_MAX_PARTS] __attribute__((aligned(128)));
	/* the loader's offer of an area for this kernel's own transfer request list, and UEFI's list */
	struct {
		uint64_t hc_pa;
		uint64_t area_pa;
		uint32_t area_size, ucd_offset, ucd_size, slots;
		uint32_t uefi_utrlba, uefi_utrlbau;
	} native __attribute__((aligned(128)));
	struct {
		volatile uint32_t take_back;   /* the loader's: it takes the controller back, send nothing more */
	} loader_native __attribute__((aligned(128)));
	struct {
		volatile uint32_t list_in;     /* this kernel's: its list is in */
		uint32_t switched_in, switched_out;
		volatile uint32_t cnr_at_switch;       /* UTRLCNR when its list went in (for the loader's take-back) */
	} kernel_native __attribute__((aligned(128)));
};

_Static_assert(__builtin_offsetof(struct loader_block, ask) == 128, "mailbox ABI");
_Static_assert(__builtin_offsetof(struct loader_block, answer) == 256, "answer ABI");
_Static_assert(__builtin_offsetof(struct loader_block, part) == 384, "partition ABI");
static volatile struct loader_block *z3q_mailbox;
static const uint8_t *z3q_shared_buffer;
static uint32_t z3q_part, z3q_seq;
static bool z3q_proxy_dead;
extern vm_offset_t ml_io_map_unmappable(vm_offset_t, vm_size_t, uint32_t);
extern void IOSleep(unsigned int milliseconds);
extern void FlushPoC_DcacheRegion(vm_offset_t va, size_t length);
static int
z3q_proxy_io(uint64_t lba, uint32_t count, bool write)
{
    if (z3q_proxy_dead || !count || count > BOUNCE_SIZE / UFS_BLOCK ||
        lba >= su.nblocks || count > su.nblocks - lba ||
        (uint64_t)count * UFS_BLOCK > z3q_mailbox->buffer_size) return EIO;
    if (write && (!su.writable || lba >= z3q_mailbox->write_reserved ||
        count > z3q_mailbox->write_reserved - lba)) return EROFS;
    size_t bytes = (size_t)count * UFS_BLOCK;
    if (write) {
        memcpy((void *)z3q_shared_buffer, (const void *)(su.dma + DMA_BOUNCE), bytes);
        FlushPoC_DcacheRegion((vm_offset_t)z3q_shared_buffer, bytes);
    }
    uint32_t seq = ++z3q_seq;
    z3q_mailbox->ask.part = z3q_part;
    z3q_mailbox->ask.lba = lba;
    z3q_mailbox->ask.count = count;
    z3q_mailbox->ask.op = write ? 1 : 0;
    __asm__ volatile("dmb sy" ::: "memory");
    z3q_mailbox->ask.request = seq;
    __asm__ volatile("dmb sy" ::: "memory");
    uint64_t started = mach_absolute_time(), ns;
    while (z3q_mailbox->answer.answered != seq) {
        absolutetime_to_nanoseconds(mach_absolute_time() - started, &ns);
        if (ns > 20ull * NSEC_PER_SEC) { z3q_proxy_dead = true; return ETIMEDOUT; }
        if (ns < 2ull * NSEC_PER_MSEC) __builtin_arm_yield(); else IOSleep(1);
    }
    __asm__ volatile("dmb sy" ::: "memory");
    if (z3q_mailbox->answer.status != 0) return EIO;
    if (write) return 0; /* Loader verified readback before acknowledging. */
    FlushPoC_DcacheRegion((vm_offset_t)z3q_shared_buffer, bytes);
    memcpy((void *)(su.dma + DMA_BOUNCE), z3q_shared_buffer, bytes);
    return 0;
}
