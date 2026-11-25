/*
 * Built-in IOSurface for SWEET.
 *
 * Apple's IOSurface kext is closed. IOSurface.framework (iOS 16.7) finds
 * IOServiceNameMatching("IOCoreSurfaceRoot"), opens it with type 0 and
 * talks to the user client below:
 *
 *   sel 13  limits: struct out 0x18, u16 at +0x16 must be 1 (ABI version),
 *           +0 offset alignment mask, +4 bytes-per-row alignment mask
 *   sel 0   create: scalar [parent id], struct in = serialized property
 *           dictionary (binary or XML), struct out = lock result (0xa68)
 *   sel 4   lookup by id: scalar [id], struct out = lock result
 *   sel 34  lookup by mach port: scalar [port name], struct out = lock result
 *   sel 35  create mach port: scalars [id, options], scalar out [port name]
 *   traps   0/1 use count +/- (id, category), 2 lock / 3 unlock
 *           (id, options, &seed), 4/5 release (id)
 *
 * The lock result tells the library where the surface lives in the
 * caller's address space: +0 pixels, +8 shared state page (registry id,
 * seed at +0xc), +0x10 timestamps, then id, sizes and geometry (layout in
 * sweet_surface_fill_result). Every surface is wired kernel memory mapped
 * into each task that creates or looks it up; mappings are counted per
 * client and dropped on release or close.
 *
 * Values, notifications, accelerators and shared events are accepted and
 * ignored (logged once per selector).
 */
#include "SweetSurface.h"

#if defined(SWEET)
#include <IOKit/IOService.h>
#include <IOKit/IOUserClient.h>
#include <IOKit/IOKitKeys.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/system.h>
#include <libkern/c++/OSArray.h>
#include <libkern/c++/OSDictionary.h>
#include <libkern/c++/OSNumber.h>
#include <libkern/c++/OSUnserialize.h>
#include <sys/proc.h>

enum {
	kSweetSurfaceCreate             = 0,
	kSweetSurfaceLookup             = 4,
	kSweetSurfaceSetYCbCrMatrix     = 5,
	kSweetSurfaceWrapClientImage    = 6,
	kSweetSurfaceWrapClientMemory   = 7,
	kSweetSurfaceLimits             = 13,
	kSweetSurfaceSetBulkAttachments = 27,
	kSweetSurfaceLookupFromPort     = 34,
	kSweetSurfaceCreatePort         = 35,
};

enum {
	kSweetSurfaceTrapIncrementUse   = 0,
	kSweetSurfaceTrapDecrementUse   = 1,
	kSweetSurfaceTrapLock           = 2,
	kSweetSurfaceTrapUnlock         = 3,
	kSweetSurfaceTrapRelease        = 4,
	kSweetSurfaceTrapReleaseFailed  = 5,
};

#define SWEET_SURFACE_RESULT_SIZE_16    0xa68u
#define SWEET_SURFACE_RESULT_SIZE_26    0xc68u
#define SWEET_SURFACE_MAX_ID            4096
#define SWEET_SURFACE_MAX_DIM           16384
#define SWEET_SURFACE_MAX_ALLOC         (256u << 20)
#define SWEET_SURFACE_MAX_PROPS         (64u << 10)
#define SWEET_SURFACE_ROW_ALIGN         64
#define SWEET_SURFACE_TIMESTAMPS        0x800   /* offset in the state page */
#define SWEET_SURFACE_STATE_SEED        0xc     /* u32 in the state page */
#define SWEET_SURFACE_STATE_YCBCR_26    0x2c    /* u32 YCbCr matrix in iOS 26 state page */
#define SWEET_SURFACE_STATE_BULK_16     0x30    /* 112-byte bulk attachments (iOS 16) */
#define SWEET_SURFACE_STATE_BULK_26     0x34    /* 132-byte bulk attachments (iOS 26) */
#define SWEET_SURFACE_BULK_SIZE_16      112u
#define SWEET_SURFACE_BULK_IN_SIZE_16   0x88u   /* 112B data + u64 size + u64 mask + u32 id */
#define SWEET_SURFACE_BULK_SIZE_26      0x84u   /* 132B data in iOS 26 */
#define SWEET_SURFACE_BULK_IN_SIZE_26   0xa0u   /* 132B data + pad + u64 size + u64 mask + u32 id */
#define SWEET_SURFACE_MAX_EXT           4096u
#define kIOSurfaceLockReadOnly          0x1

static IOLock       *sweet_surface_lock;
static SweetSurface *sweet_surface_table[SWEET_SURFACE_MAX_ID];
static uint32_t      sweet_surface_users[SWEET_SURFACE_MAX_ID];
static uint32_t      sweet_surface_next_id = 1;
static uint32_t      sweet_surface_creates_logged;
static uint64_t      sweet_surface_wired;       /* bytes of buffer surfaces */
#define SWEET_SURFACE_WIRED_MAX         (1536ull << 20)

OSDefineMetaClassAndStructors(SweetSurface, OSObject);

void
SweetSurface::free()
{
	if (OSDynamicCast(IOBufferMemoryDescriptor, memory) != NULL) {
		OSAddAtomic64(-(SInt64)allocSize, (volatile SInt64 *)&sweet_surface_wired);
	}
	OSSafeReleaseNULL(kernelMap);
	OSSafeReleaseNULL(memory);
	OSSafeReleaseNULL(state);
	OSObject::free();
}

uintptr_t
SweetSurface::kernelAddress()
{
	IOBufferMemoryDescriptor *buffer = OSDynamicCast(IOBufferMemoryDescriptor, memory);
	if (buffer != NULL) {
		return (uintptr_t)buffer->getBytesNoCopy();
	}
	IOLockLock(sweet_surface_lock);
	if (kernelMap == NULL && memory != NULL) {
		kernelMap = memory->map(kIOMapWriteCombineCache);
	}
	IOLockUnlock(sweet_surface_lock);
	return kernelMap != NULL ? (uintptr_t)kernelMap->getVirtualAddress() : 0;
}

static uint32_t *
sweet_surface_seed(SweetSurface *s)
{
	return (uint32_t *)((uint8_t *)s->state->getBytesNoCopy() + SWEET_SURFACE_STATE_SEED);
}

/*
 * Give the surface an id and a table slot; the table holds one retain and a
 * user count (creators, client mappings, kernel holders). Lock held.
 */
static bool
sweet_surface_insert_locked(SweetSurface *s)
{
	for (uint32_t n = 0; n < SWEET_SURFACE_MAX_ID - 1; n++) {
		uint32_t id = sweet_surface_next_id;
		sweet_surface_next_id = id + 1 < SWEET_SURFACE_MAX_ID ? id + 1 : 1;
		if (sweet_surface_table[id] == NULL) {
			s->id = id;
			s->retain();
			sweet_surface_table[id] = s;
			sweet_surface_users[id] = 1;
			*(uint64_t *)s->state->getBytesNoCopy() = id;   /* registry id */
			return true;
		}
	}
	return false;
}

/* Add a user to a surface that may have left the table (port lookups). */
static bool
sweet_surface_get(SweetSurface *s)
{
	bool ok = true;
	IOLockLock(sweet_surface_lock);
	if (sweet_surface_table[s->id] == s) {
		sweet_surface_users[s->id]++;
	} else if (sweet_surface_table[s->id] == NULL) {
		s->retain();
		sweet_surface_table[s->id] = s;
		sweet_surface_users[s->id] = 1;
	} else {
		ok = false;
	}
	IOLockUnlock(sweet_surface_lock);
	return ok;
}

/* Drop a user; the last one removes the surface from the table. */
static void
sweet_surface_put(SweetSurface *s)
{
	bool drop = false;
	IOLockLock(sweet_surface_lock);
	if (sweet_surface_table[s->id] == s && --sweet_surface_users[s->id] == 0) {
		sweet_surface_table[s->id] = NULL;
		drop = true;
	}
	IOLockUnlock(sweet_surface_lock);
	if (drop) {
		s->release();
	}
}

SweetSurface *
sweet_surface_copy(uint32_t id)
{
	SweetSurface *s = NULL;
	if (id == 0 || id >= SWEET_SURFACE_MAX_ID || sweet_surface_lock == NULL) {
		return NULL;
	}
	IOLockLock(sweet_surface_lock);
	s = sweet_surface_table[id];
	if (s != NULL) {
		s->retain();
	}
	IOLockUnlock(sweet_surface_lock);
	return s;
}

/* The table lock; the framebuffer may publish a surface before the root starts. */
static void
sweet_surface_init_lock(void)
{
	if (sweet_surface_lock == NULL) {
		IOLock *lock = IOLockAlloc();
		if (!OSCompareAndSwapPtr(NULL, lock, &sweet_surface_lock)) {
			IOLockFree(lock);
		}
	}
}

static SweetSurface *
sweet_surface_alloc(void)
{
	sweet_surface_init_lock();
	SweetSurface *s = OSTypeAlloc(SweetSurface);
	if (s == NULL || !s->init()) {
		OSSafeReleaseNULL(s);
		return NULL;
	}
	s->state = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task,
	    kIODirectionInOut | kIOMemoryKernelUserShared, page_size, page_size);
	if (s->state == NULL) {
		s->release();
		return NULL;
	}
	bzero(s->state->getBytesNoCopy(), page_size);
	s->fCpuDirty = 1u;
	return s;
}

static bool
sweet_surface_publish(SweetSurface *s)
{
	bool ok;
	IOLockLock(sweet_surface_lock);
	ok = sweet_surface_insert_locked(s);
	IOLockUnlock(sweet_surface_lock);
	return ok;
}

SweetSurface *
sweet_surface_create_physical(uint64_t phys, uint32_t width, uint32_t height,
    uint32_t bytesPerRow, uint32_t pixelFormat)
{
	SweetSurface *s = sweet_surface_alloc();
	if (s == NULL) {
		return NULL;
	}
	s->width = width;
	s->height = height;
	s->bytesPerRow = bytesPerRow;
	s->bytesPerElement = 4;
	s->elementWidth = s->elementHeight = 1;
	s->pixelFormat = pixelFormat;
	s->allocSize = (uint32_t)round_page(bytesPerRow * height);
	s->memory = IOMemoryDescriptor::withPhysicalAddress(phys, s->allocSize, kIODirectionInOut);
	s->mapCache = kIOMapWriteCombineCache;
	if (s->memory == NULL || !sweet_surface_publish(s)) {
		s->release();
		return NULL;
	}
	return s;
}

SweetSurface *
sweet_surface_create_buffer(uint32_t width, uint32_t height,
    uint32_t bytesPerRow, uint32_t pixelFormat)
{
 uint64_t bytes = (uint64_t)bytesPerRow * height;
 if (!width || !height || bytesPerRow < (uint64_t)width * 4 || bytes > SWEET_SURFACE_MAX_ALLOC) return NULL;
 SweetSurface *s = sweet_surface_alloc();
 if (!s) return NULL;
 s->width=width; s->height=height; s->bytesPerRow=bytesPerRow;
 s->bytesPerElement=4; s->elementWidth=s->elementHeight=1;
 s->pixelFormat=pixelFormat; s->allocSize=(uint32_t)round_page(bytes);
 IOBufferMemoryDescriptor *mem = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task,
     kIODirectionInOut | kIOMemoryKernelUserShared, s->allocSize, page_size);
 s->memory=mem; s->mapCache=kIOMapDefaultCache;
 if (mem) OSAddAtomic64(s->allocSize, (volatile SInt64 *)&sweet_surface_wired);
 if (mem) bzero(mem->getBytesNoCopy(), s->allocSize);
 if (!mem || !sweet_surface_publish(s)) { s->release(); return NULL; }
 return s;
}

mach_port_name_t
sweet_surface_port_in_task(SweetSurface *s, task_t task)
{
	mach_port_name_t name = 0;
	IOUserClient::copyPortNameForObjectInTask(task, s, &name);
	return name;
}

static uint32_t
sweet_dict_u32(OSDictionary *dict, const char *key, uint32_t def)
{
	OSNumber *n = OSDynamicCast(OSNumber, dict->getObject(key));
	return n != NULL ? n->unsigned32BitValue() : def;
}

static uint32_t
sweet_div_up(uint32_t a, uint32_t b)
{
	return b > 1 ? (a + b - 1) / b : a;
}

static uint32_t
sweet_row_bytes(uint32_t width, uint32_t ew, uint32_t bpe)
{
	uint64_t row = (uint64_t)sweet_div_up(width, ew) * bpe;
	return (uint32_t)((row + SWEET_SURFACE_ROW_ALIGN - 1) & ~(uint64_t)(SWEET_SURFACE_ROW_ALIGN - 1));
}

/* Geometry from the creation properties (IOSurface.h keys). */
static IOReturn
sweet_surface_layout(SweetSurface *s, OSDictionary *props)
{
	uint64_t end;

	s->width = sweet_dict_u32(props, "IOSurfaceWidth", 0);
	s->height = sweet_dict_u32(props, "IOSurfaceHeight", 0);
	s->bytesPerElement = (uint16_t)sweet_dict_u32(props, "IOSurfaceBytesPerElement", 4);
	s->elementWidth = (uint8_t)sweet_dict_u32(props, "IOSurfaceElementWidth", 1);
	s->elementHeight = (uint8_t)sweet_dict_u32(props, "IOSurfaceElementHeight", 1);
	s->pixelFormat = sweet_dict_u32(props, "IOSurfacePixelFormat", 0);
	/*
	 * (from HackiOS) 10-bit formats a wide-gamut iPhone asks for ('w30r', 'l10r', 'w30R' and
	 * 'b3a8' with its separate alpha plane): neither these surfaces nor the software renderer
	 * draw them, and the panel is 8-bit sRGB. Made as one-plane BGRA, which the client reads back.
	 */
	bool one_plane = false;
	/*
	 * flame: only for WebKit's content process, which draws its tiles with CoreGraphics on the CPU and
	 * reads the format back (its 'w30r' tiles stayed white otherwise). Clients that render the 10-bit
	 * format they asked for (CA's software renderer in chronod, Metal in widget extensions such as
	 * NewsToday2) write it into the BGRA surface: white widgets, garbled colours. Boot-arg
	 * sweetsurf10=0 never remaps, =2 always does.
	 */
	static int remap10 = -1;
	if (remap10 < 0) {
		uint32_t v = 1;
		PE_parse_boot_argn("sweetsurf10", &v, sizeof(v));
		remap10 = (int)v;
	}
	char who[32] = "";
	proc_selfname(who, sizeof(who));
	bool remap = remap10 == 2 || (remap10 == 1 && strcmp(who, "com.apple.WebKit.WebContent") == 0);
	if (!remap) {
	} else if (s->pixelFormat == 0x77333072u || s->pixelFormat == 0x6C313072u || s->pixelFormat == 0x77333052u) {
		s->pixelFormat = 0x42475241u;           /* BGRA */
	} else if (s->pixelFormat == 0x62336138u) {
		s->pixelFormat = 0x42475241u;
		one_plane = true;
	}
	uint32_t topExtL = sweet_dict_u32(props, "IOSurfaceExtendedPixelsOnLeft", 0);
	uint32_t topExtR = sweet_dict_u32(props, "IOSurfaceExtendedPixelsOnRight", 0);
	uint32_t topExtT = sweet_dict_u32(props, "IOSurfaceExtendedPixelsOnTop", 0);
	uint32_t topExtB = sweet_dict_u32(props, "IOSurfaceExtendedPixelsOnBottom", 0);
	s->cacheMode = sweet_dict_u32(props, "IOSurfaceCacheMode", 0);
	s->offset = sweet_dict_u32(props, "IOSurfaceOffset", 0);
	if (s->width > SWEET_SURFACE_MAX_DIM || s->height > SWEET_SURFACE_MAX_DIM ||
	    topExtL > SWEET_SURFACE_MAX_EXT || topExtR > SWEET_SURFACE_MAX_EXT ||
	    topExtT > SWEET_SURFACE_MAX_EXT || topExtB > SWEET_SURFACE_MAX_EXT ||
	    s->bytesPerElement > 64 || s->elementWidth == 0 || s->elementHeight == 0) {
		return kIOReturnBadArgument;
	}
	uint32_t effTopW = s->width + topExtL + topExtR;
	uint32_t effTopH = s->height + topExtT + topExtB;
	s->bytesPerRow = sweet_dict_u32(props, "IOSurfaceBytesPerRow",
	    sweet_row_bytes(effTopW, s->elementWidth, s->bytesPerElement));
	if (s->bytesPerRow < (uint64_t)sweet_div_up(s->width, s->elementWidth) * s->bytesPerElement) {
		return kIOReturnBadArgument;
	}
	end = (uint64_t)s->offset + (uint64_t)s->bytesPerRow * sweet_div_up(effTopH, s->elementHeight);
	s->planes[0].extLeft = topExtL;
	s->planes[0].extRight = topExtR;
	s->planes[0].extTop = topExtT;
	s->planes[0].extBottom = topExtB;

	OSArray *planes = one_plane ? NULL : OSDynamicCast(OSArray, props->getObject("IOSurfacePlaneInfo"));
	s->planeCount = 0;
	if (planes != NULL) {
		uint64_t next = s->offset;
		if (planes->getCount() > SWEET_SURFACE_MAX_PLANES) {
			return kIOReturnBadArgument;
		}
		for (unsigned int i = 0; i < planes->getCount(); i++) {
			OSDictionary *pd = OSDynamicCast(OSDictionary, planes->getObject(i));
			struct sweet_surface_plane *p = &s->planes[i];
			if (pd == NULL) {
				return kIOReturnBadArgument;
			}
			p->width = sweet_dict_u32(pd, "IOSurfacePlaneWidth", s->width);
			p->height = sweet_dict_u32(pd, "IOSurfacePlaneHeight", s->height);
			p->extLeft = sweet_dict_u32(pd, "IOSurfacePlaneExtendedPixelsOnLeft", topExtL);
			p->extRight = sweet_dict_u32(pd, "IOSurfacePlaneExtendedPixelsOnRight", topExtR);
			p->extTop = sweet_dict_u32(pd, "IOSurfacePlaneExtendedPixelsOnTop", topExtT);
			p->extBottom = sweet_dict_u32(pd, "IOSurfacePlaneExtendedPixelsOnBottom", topExtB);
			p->bytesPerElement = (uint16_t)sweet_dict_u32(pd, "IOSurfacePlaneBytesPerElement", 1);
			p->elementWidth = (uint8_t)sweet_dict_u32(pd, "IOSurfacePlaneElementWidth", 1);
			p->elementHeight = (uint8_t)sweet_dict_u32(pd, "IOSurfacePlaneElementHeight", 1);
			if (p->width > SWEET_SURFACE_MAX_DIM || p->height > SWEET_SURFACE_MAX_DIM ||
			    p->extLeft > SWEET_SURFACE_MAX_EXT || p->extRight > SWEET_SURFACE_MAX_EXT ||
			    p->extTop > SWEET_SURFACE_MAX_EXT || p->extBottom > SWEET_SURFACE_MAX_EXT ||
			    p->bytesPerElement > 64 || p->elementWidth == 0 || p->elementHeight == 0) {
				return kIOReturnBadArgument;
			}
			uint32_t effW = p->width + p->extLeft + p->extRight;
			uint32_t effH = p->height + p->extTop + p->extBottom;
			p->bytesPerRow = sweet_dict_u32(pd, "IOSurfacePlaneBytesPerRow",
			    sweet_row_bytes(effW, p->elementWidth, p->bytesPerElement));
			if (p->bytesPerRow < (uint64_t)sweet_div_up(p->width, p->elementWidth) * p->bytesPerElement) {
				return kIOReturnBadArgument;
			}
			p->offset = sweet_dict_u32(pd, "IOSurfacePlaneOffset", (uint32_t)next);
			uint64_t minSize = (uint64_t)p->bytesPerRow * sweet_div_up(effH, p->elementHeight);
			uint64_t reqSize = sweet_dict_u32(pd, "IOSurfacePlaneSize", (uint32_t)minSize);
			if (reqSize < minSize) {
				reqSize = minSize;
			}
			if (reqSize > SWEET_SURFACE_MAX_ALLOC) {
				return kIOReturnNoMemory;
			}
			p->size = (uint32_t)reqSize;
			/* Leave a guard slack page between kernel-placed planes for codec macroblock overhang. */
			next = round_page((uint64_t)p->offset + p->size) + page_size;
			if ((uint64_t)p->offset + p->size > end) {
				end = (uint64_t)p->offset + p->size;
			}
		}
		s->planeCount = planes->getCount();
		/*
		 * Planar surfaces whose creator gave no top-level geometry: report the sum over
		 * the planes (b3a8 = BGRA + A8: 5 bytes per pixel), as Core Animation checks
		 * IOSurfaceGetBytesPerRow against the format's full pixel size ("unexpected
		 * bytes-per-row value of 4544, expected at least 5625": Safari pages stayed blank).
		 * The allocation comes from the planes alone.
		 */
		if (props->getObject("IOSurfaceBytesPerRow") == NULL && s->planeCount > 1) {
			uint32_t bpr = 0, bpe = 0;
			end = s->offset;
			for (uint32_t i = 0; i < s->planeCount; i++) {
				const struct sweet_surface_plane *p = &s->planes[i];
				bpr += (uint32_t)((uint64_t)p->bytesPerRow * s->width / (p->width ? p->width : 1));
				bpe += p->bytesPerElement;
				if ((uint64_t)p->offset + p->size > end) {
					end = (uint64_t)p->offset + p->size;
				}
			}
			s->bytesPerRow = bpr;
			if (props->getObject("IOSurfaceBytesPerElement") == NULL && bpe <= 64) {
				s->bytesPerElement = (uint16_t)bpe;
			}
		}
	}

	uint64_t alloc = sweet_dict_u32(props, "IOSurfaceAllocSize", 0);
	if (alloc < end) {
		alloc = end;
	}
	/* Keep one writable zeroed slack page past nominal plane end so macroblock
	 * software decoders (H264SW.videocodec) never fault into ref->state (+0x40). */
	alloc = round_page(alloc) + page_size;
	if (alloc == 0 || alloc > SWEET_SURFACE_MAX_ALLOC) {
		return kIOReturnNoMemory;
	}
	s->allocSize = (uint32_t)alloc;
	return kIOReturnSuccess;
}

/* Per-client mapping of one surface. */
class SweetSurfaceRef : public OSObject {
	OSDeclareDefaultStructors(SweetSurfaceRef);

public:
	SweetSurface *surface;
	IOMemoryMap  *data;
	IOMemoryMap  *state;
	uint32_t      count;

	bool init() APPLE_KEXT_OVERRIDE { return OSObject::init(); }
	void free() APPLE_KEXT_OVERRIDE;
};

OSDefineMetaClassAndStructors(SweetSurfaceRef, OSObject);

void
SweetSurfaceRef::free()
{
	OSSafeReleaseNULL(data);
	OSSafeReleaseNULL(state);
	if (surface != NULL) {
		sweet_surface_put(surface);
		surface->release();
		surface = NULL;
	}
	OSObject::free();
}

class IOCoreSurfaceRoot : public IOService {
	OSDeclareDefaultStructors(IOCoreSurfaceRoot);

public:
	bool start(IOService *provider) APPLE_KEXT_OVERRIDE;
};

OSDefineMetaClassAndStructors(IOCoreSurfaceRoot, IOService);

bool
IOCoreSurfaceRoot::start(IOService *provider)
{
	if (!IOService::start(provider)) {
		return false;
	}
	sweet_surface_init_lock();
	setProperty(kIOUserClientClassKey, "IOSurfaceRootUserClient");
	registerService();
	IOLog("SWEET SURF: IOCoreSurfaceRoot registered\n");
	return true;
}

class IOSurfaceRootUserClient : public IOUserClient {
	OSDeclareDefaultStructors(IOSurfaceRootUserClient);

	task_t   fTask;
	IOLock  *fLock;
	OSArray *fRefs;

	SweetSurfaceRef *findRef(uint32_t id, unsigned int *index);
	IOReturn addRef(SweetSurface *s, SweetSurfaceRef **refOut, bool *existing);
	IOReturn returnSurface(SweetSurface *s, IOExternalMethodArguments *args);
	IOReturn create(IOExternalMethodArguments *args);

public:
	bool initWithTask(task_t owningTask, void *securityID, UInt32 type) APPLE_KEXT_OVERRIDE;
	void free() APPLE_KEXT_OVERRIDE;
	IOReturn clientClose(void) APPLE_KEXT_OVERRIDE;
	IOReturn externalMethod(uint32_t selector, IOExternalMethodArguments *args,
	    IOExternalMethodDispatch *dispatch, OSObject *target,
	    void *reference) APPLE_KEXT_OVERRIDE;
	IOExternalTrap *getTargetAndTrapForIndex(IOService **targetP, UInt32 index) APPLE_KEXT_OVERRIDE;

	IOReturn trapUseCount(void *id, void *category, void *, void *, void *, void *);
	IOReturn trapLock(void *id, void *options, void *seedOut, void *, void *, void *);
	IOReturn trapUnlock(void *id, void *options, void *seedOut, void *, void *, void *);
	IOReturn trapRelease(void *id, void *, void *, void *, void *, void *);
};

OSDefineMetaClassAndStructors(IOSurfaceRootUserClient, IOUserClient);

static uint64_t sweet_surf_sel_logged;  /* externalMethod selectors already logged (< 64) */
static uint64_t sweet_surf_trap_logged; /* traps already logged (< 64) */

static void
sweet_surf_log_once(const char *what, uint32_t n)
{
	uint64_t *maskp = (what[0] == 't') ? &sweet_surf_trap_logged : &sweet_surf_sel_logged;
	if (n >= 64 || (*maskp & (1ULL << n))) {
		return;
	}
	*maskp |= 1ULL << n;
	char name[32];
	proc_selfname(name, sizeof(name));
	IOLog("SWEET SURF: %s %s %u\n", name, what, n);
}

bool
IOSurfaceRootUserClient::initWithTask(task_t owningTask, void *securityID, UInt32 type)
{
	if (!IOUserClient::initWithTask(owningTask, securityID, type)) {
		return false;
	}
	fTask = owningTask;
	fLock = IOLockAlloc();
	fRefs = OSArray::withCapacity(16);
	return fLock != NULL && fRefs != NULL;
}

void
IOSurfaceRootUserClient::free()
{
	OSSafeReleaseNULL(fRefs);
	if (fLock != NULL) {
		IOLockFree(fLock);
		fLock = NULL;
	}
	IOUserClient::free();
}

IOReturn
IOSurfaceRootUserClient::clientClose(void)
{
	IOLockLock(fLock);
	fRefs->flushCollection();
	IOLockUnlock(fLock);
	terminate();
	return kIOReturnSuccess;
}

/* Lock held. */
SweetSurfaceRef *
IOSurfaceRootUserClient::findRef(uint32_t id, unsigned int *index)
{
	for (unsigned int i = 0; i < fRefs->getCount(); i++) {
		SweetSurfaceRef *ref = (SweetSurfaceRef *)fRefs->getObject(i);
		if (ref->surface->id == id) {
			if (index != NULL) {
				*index = i;
			}
			return ref;
		}
	}
	return NULL;
}

/*
 * Count one more create/lookup of s by this client, mapping it into the
 * task the first time. Takes over the caller's user count on s.
 *
 * A lookup of a surface this client already has maps nothing and counts
 * nothing (*existing): IOSurface.framework then gets base address -1 in the
 * lock result and reuses its cached IOSurfaceClient. Counting it instead
 * made the framework build a second client for the same id; releasing that
 * one (traps 4 + 5) unmapped the memory under the first (backboardd
 * snapshot crash in CGDataProviderCreateWithData).
 */
IOReturn
IOSurfaceRootUserClient::addRef(SweetSurface *s, SweetSurfaceRef **refOut, bool *existing)
{
	*existing = false;
	IOLockLock(fLock);
	SweetSurfaceRef *ref = findRef(s->id, NULL);
	if (ref != NULL && ref->surface == s) {
		IOLockUnlock(fLock);
		sweet_surface_put(s);
		*refOut = ref;
		*existing = true;
		return kIOReturnSuccess;
	}
	IOLockUnlock(fLock);

	ref = OSTypeAlloc(SweetSurfaceRef);
	if (ref == NULL || !ref->init()) {
		OSSafeReleaseNULL(ref);
		sweet_surface_put(s);
		return kIOReturnNoMemory;
	}
	s->retain();
	ref->surface = s;
	ref->count = 1;
	ref->data = s->memory->createMappingInTask(fTask, 0, kIOMapAnywhere | s->mapCache);
	ref->state = s->state->createMappingInTask(fTask, 0, kIOMapAnywhere | kIOMapReadOnly);
	if (ref->data == NULL || ref->state == NULL) {
		ref->release();
		return kIOReturnVMError;
	}
	IOLockLock(fLock);
	SweetSurfaceRef *raced = findRef(s->id, NULL);
	if (raced != NULL && raced->surface == s) {
		/* Another thread mapped it meanwhile: count there, drop ours. */
		raced->count++;
		IOLockUnlock(fLock);
		ref->release();
		*refOut = raced;
		return kIOReturnSuccess;
	}
	fRefs->setObject(ref);
	IOLockUnlock(fLock);
	ref->release();         /* fRefs holds it */
	*refOut = ref;
	return kIOReturnSuccess;
}

static void
put32(uint8_t *p, uint32_t off, uint32_t v)
{
	memcpy(p + off, &v, 4);
}

static void
put64(uint8_t *p, uint32_t off, uint64_t v)
{
	memcpy(p + off, &v, 8);
}

static uint32_t
sweet_struct_out_cap(const IOExternalMethodArguments *args)
{
	if (args->structureOutputDescriptor != NULL) {
		IOByteCount len = args->structureOutputDescriptor->getLength();
		return len > 0xffffffffULL ? 0xffffffffU : (uint32_t)len;
	}
	return args->structureOutput != NULL ? args->structureOutputSize : 0;
}

/* Legacy iOS 16 lock result (0xa68 bytes, copied to IOSurfaceClient + 0x68; also used by tools). */
static void
sweet_surface_fill_result_16(SweetSurface *s, SweetSurfaceRef *ref, uint8_t *out)
{
	bzero(out, SWEET_SURFACE_RESULT_SIZE_16);
	put64(out, 0x00, ref->data->getAddress());
	put64(out, 0x08, ref->state->getAddress());
	put64(out, 0x10, ref->state->getAddress() + SWEET_SURFACE_TIMESTAMPS);
	put32(out, 0x18, s->id);
	put32(out, 0x1c, s->allocSize);
	put32(out, 0x20, s->width);
	put32(out, 0x24, s->height);
	put32(out, 0x28, s->bytesPerRow);
	put32(out, 0x2c, s->offset);
	put32(out, 0x30, s->pixelFormat);
	put32(out, 0x34, s->allocSize);
	put32(out, 0x38, s->planeCount);
	memcpy(out + 0x40, &s->bytesPerElement, 2);
	out[0x42] = s->elementWidth;
	out[0x43] = s->elementHeight;
	put32(out, 0x44, s->cacheMode);
	put32(out, 0x50, s->parentID);
	put32(out, 0x54, 1);
	if (s->planeCount == 0) {
		uint8_t *p0 = out + 0x68;
		put32(p0, 0x70, s->planes[0].extRight);
		put32(p0, 0x74, s->planes[0].extBottom);
		put32(p0, 0x78, s->planes[0].extLeft);
		put32(p0, 0x7c, s->planes[0].extTop);
	}
	for (uint32_t i = 0; i < s->planeCount; i++) {
		uint8_t *p = out + 0x68 + i * 0x80;
		const struct sweet_surface_plane *pl = &s->planes[i];
		put32(p, 0x00, pl->width);
		put32(p, 0x04, pl->height);
		put32(p, 0x08, pl->bytesPerRow);
		put32(p, 0x0c, pl->offset);
		put32(p, 0x14, pl->size);
		memcpy(p + 0x18, &pl->bytesPerElement, 2);
		p[0x1a] = pl->elementWidth;
		p[0x1b] = pl->elementHeight;
		put32(p, 0x70, pl->extRight);
		put32(p, 0x74, pl->extBottom);
		put32(p, 0x78, pl->extLeft);
		put32(p, 0x7c, pl->extTop);
	}
}

/* iOS 26 IOSurface.framework lock result (0xc68 bytes, copied to IOSurfaceClient + 0x70). */
static void
sweet_surface_fill_result_26(SweetSurface *s, SweetSurfaceRef *ref, uint8_t *out)
{
	bzero(out, SWEET_SURFACE_RESULT_SIZE_26);
	put64(out, 0x00, ref->data->getAddress());
	put64(out, 0x08, ref->state->getAddress());
	put64(out, 0x10, ref->state->getAddress() + SWEET_SURFACE_TIMESTAMPS);
	put32(out, 0x18, s->id);
	put64(out, 0x20, s->allocSize);
	put64(out, 0x28, s->width);
	put64(out, 0x30, s->height);
	put64(out, 0x38, s->bytesPerRow);
	put64(out, 0x40, s->offset);
	put32(out, 0x48, s->pixelFormat);
	put64(out, 0x50, s->allocSize);
	put32(out, 0x58, s->planeCount);
	memcpy(out + 0x60, &s->bytesPerElement, 2);
	out[0x62] = s->elementWidth;
	out[0x63] = s->elementHeight;
	put32(out, 0x64, s->cacheMode);
	put32(out, 0x70, s->parentID);
	put32(out, 0x74, 1);
	if (s->planeCount == 0) {
		uint8_t *p0 = out + 0x88;
		put32(p0, 0x88, s->planes[0].extRight);
		put32(p0, 0x8c, s->planes[0].extBottom);
		put32(p0, 0x90, s->planes[0].extLeft);
		put32(p0, 0x94, s->planes[0].extTop);
	}
	for (uint32_t i = 0; i < s->planeCount; i++) {
		uint8_t *p = out + 0x88 + i * 0x98;
		const struct sweet_surface_plane *pl = &s->planes[i];
		put64(p, 0x00, pl->width);
		put64(p, 0x08, pl->height);
		put64(p, 0x18, pl->offset);
		put64(p, 0x20, pl->bytesPerRow);
		put64(p, 0x28, pl->size);
		memcpy(p + 0x30, &pl->bytesPerElement, 2);
		p[0x32] = pl->elementWidth;
		p[0x33] = pl->elementHeight;
		put32(p, 0x88, pl->extRight);
		put32(p, 0x8c, pl->extBottom);
		put32(p, 0x90, pl->extLeft);
		put32(p, 0x94, pl->extTop);
	}
}

static IOReturn
sweet_struct_out(IOExternalMethodArguments *args, const void *buf, uint32_t len)
{
	if (args->structureOutputDescriptor != NULL) {
		if (len > args->structureOutputDescriptor->getLength()) {
			return kIOReturnNoSpace;
		}
		args->structureOutputDescriptor->writeBytes(0, buf, len);
		args->structureOutputDescriptorSize = len;
		return kIOReturnSuccess;
	}
	if (args->structureOutput == NULL || len > args->structureOutputSize) {
		return kIOReturnNoSpace;
	}
	memcpy(args->structureOutput, buf, len);
	args->structureOutputSize = len;
	return kIOReturnSuccess;
}

/* Map s for this client and answer with its lock result. Takes s's user count. */
IOReturn
IOSurfaceRootUserClient::returnSurface(SweetSurface *s, IOExternalMethodArguments *args)
{
	uint32_t outCap = sweet_struct_out_cap(args);
	bool is26 = (outCap >= SWEET_SURFACE_RESULT_SIZE_26);
	uint32_t resLen = is26 ? SWEET_SURFACE_RESULT_SIZE_26 : SWEET_SURFACE_RESULT_SIZE_16;
	SweetSurfaceRef *ref = NULL;
	bool existing = false;
	IOReturn ret = addRef(s, &ref, &existing);
	if (ret != kIOReturnSuccess) {
		return ret;
	}
	uint8_t *out = (uint8_t *)IOMallocZeroData(resLen);
	if (out == NULL) {
		ret = kIOReturnNoMemory;
	} else {
		if (is26) {
			sweet_surface_fill_result_26(s, ref, out);
		} else {
			sweet_surface_fill_result_16(s, ref, out);
		}
		if (existing) {
			put64(out, 0x00, ~0ULL);        /* "already yours": use the cached client */
		}
		ret = sweet_struct_out(args, out, resLen);
		IOFreeData(out, resLen);
	}
	if (ret != kIOReturnSuccess && !existing) {
		/* The caller never learns the id: undo this create/lookup. */
		trapRelease((void *)(uintptr_t)s->id, NULL, NULL, NULL, NULL, NULL);
	}
	return ret;
}

IOReturn
IOSurfaceRootUserClient::create(IOExternalMethodArguments *args)
{
	const char *buf = (const char *)args->structureInput;
	uint32_t len = args->structureInputSize;
	char *copy = NULL;
	IOReturn ret;

	if (args->structureInputDescriptor != NULL) {
		len = (uint32_t)args->structureInputDescriptor->getLength();
		if (len == 0 || len > SWEET_SURFACE_MAX_PROPS) {
			return kIOReturnBadArgument;
		}
		copy = (char *)IOMallocData(len);
		if (copy == NULL) {
			return kIOReturnNoMemory;
		}
		args->structureInputDescriptor->readBytes(0, copy, len);
		buf = copy;
	}
	OSObject *obj = (buf != NULL && len > 0) ? OSUnserializeXML(buf, len) : NULL;
	if (copy != NULL) {
		IOFreeData(copy, len);
	}
	OSDictionary *props = OSDynamicCast(OSDictionary, obj);
	if (props == NULL) {
		OSSafeReleaseNULL(obj);
		IOLog("SWEET SURF: create: bad property dictionary (%u bytes)\n", len);
		return kIOReturnBadArgument;
	}

	SweetSurface *s = sweet_surface_alloc();
	if (s == NULL) {
		props->release();
		return kIOReturnNoMemory;
	}
	s->parentID = args->scalarInputCount > 0 ? (uint32_t)args->scalarInput[0] : 0;
	ret = sweet_surface_layout(s, props);
	if (ret == kIOReturnSuccess) {
		IOBufferMemoryDescriptor *mem = NULL;
		if ((uint64_t)OSAddAtomic64(s->allocSize, (volatile SInt64 *)&sweet_surface_wired) +
		    s->allocSize <= SWEET_SURFACE_WIRED_MAX) {
			mem = IOBufferMemoryDescriptor::inTaskWithOptions(kernel_task,
			    kIODirectionInOut | kIOMemoryKernelUserShared, s->allocSize, page_size);
		}
		if (mem == NULL) {
			OSAddAtomic64(-(SInt64)s->allocSize, (volatile SInt64 *)&sweet_surface_wired);
			ret = kIOReturnNoMemory;
		} else {
			bzero(mem->getBytesNoCopy(), s->allocSize);
			s->memory = mem;
			s->mapCache = kIOMapDefaultCache;
			if (!sweet_surface_publish(s)) {
				ret = kIOReturnNoResources;
			}
		}
	}
	if (ret != kIOReturnSuccess || sweet_surface_creates_logged < 64) {
		char name[32];
		proc_selfname(name, sizeof(name));
		sweet_surface_creates_logged++;
		IOLog("SWEET SURF: %s create id %u %ux%u fmt 0x%x bpe %u bpr %u planes %u size %u keys %u -> 0x%x\n",
		    name, s->id, s->width, s->height, s->pixelFormat, s->bytesPerElement,
		    s->bytesPerRow, s->planeCount, s->allocSize, props->getCount(), ret);
	}
	props->release();
	if (ret != kIOReturnSuccess) {
		s->release();
		return ret;
	}
	ret = returnSurface(s, args);   /* takes the creator's user count */
	s->release();
	return ret;
}

IOReturn
IOSurfaceRootUserClient::externalMethod(uint32_t selector, IOExternalMethodArguments *args,
    __unused IOExternalMethodDispatch *dispatch, __unused OSObject *target,
    __unused void *reference)
{
	uint64_t arg0 = args->scalarInputCount > 0 ? args->scalarInput[0] : 0;

	switch (selector) {
	case kSweetSurfaceLimits: {
		uint32_t outCap = sweet_struct_out_cap(args);
		sweet_surf_log_once("sel", selector);
		if (outCap >= 0x28) {
			uint8_t limits26[0x28] = { 0 };
			put32(limits26, 0x00, SWEET_SURFACE_ROW_ALIGN - 1);
			put32(limits26, 0x04, SWEET_SURFACE_ROW_ALIGN - 1);
			limits26[0x22] = 1;
			return sweet_struct_out(args, limits26, sizeof(limits26));
		}
		uint8_t limits16[0x18] = { 0 };
		put32(limits16, 0x00, SWEET_SURFACE_ROW_ALIGN - 1);
		put32(limits16, 0x04, SWEET_SURFACE_ROW_ALIGN - 1);
		limits16[0x16] = 1;
		return sweet_struct_out(args, limits16, sizeof(limits16));
	}
	case kSweetSurfaceWrapClientImage:
	case kSweetSurfaceWrapClientMemory:
		sweet_surf_log_once("sel", selector);
		return kIOReturnUnsupported;
	case kSweetSurfaceCreate:
		return create(args);
	case kSweetSurfaceLookup: {
		SweetSurface *s = sweet_surface_copy((uint32_t)arg0);
		IOReturn ret = kIOReturnNotFound;
		if (s != NULL) {
			ret = sweet_surface_get(s) ? returnSurface(s, args) : kIOReturnNotFound;
			s->release();
		}
		sweet_surf_log_once("sel", selector);
		return ret;
	}
	case kSweetSurfaceLookupFromPort: {
		OSObject *obj = NULL;
		IOReturn ret = IOUserClient::copyObjectForPortNameInTask(fTask, (mach_port_name_t)arg0, &obj);
		SweetSurface *s = OSDynamicCast(SweetSurface, obj);
		if (ret == kIOReturnSuccess) {
			ret = (s != NULL && sweet_surface_get(s)) ? returnSurface(s, args) : kIOReturnBadArgument;
		}
		OSSafeReleaseNULL(obj);
		sweet_surf_log_once("sel", selector);
		return ret;
	}
	case kSweetSurfaceSetYCbCrMatrix: {
		if (args->scalarInputCount < 2) {
			return kIOReturnBadArgument;
		}
		SweetSurface *s = sweet_surface_copy((uint32_t)arg0);
		if (s == NULL) {
			return kIOReturnNotFound;
		}
		uint32_t matrix = (uint32_t)args->scalarInput[1];
		IOLockLock(sweet_surface_lock);
		put32((uint8_t *)s->state->getBytesNoCopy(), SWEET_SURFACE_STATE_YCBCR_26, matrix);
		__asm__ volatile("dmb ish" ::: "memory");
		IOLockUnlock(sweet_surface_lock);
		s->release();
		sweet_surf_log_once("sel", selector);
		return kIOReturnSuccess;
	}
	case kSweetSurfaceSetBulkAttachments: {
		uint8_t inBuf[SWEET_SURFACE_BULK_IN_SIZE_26];
		uint32_t inLen = 0;
		if (args->structureInputDescriptor != NULL) {
			IOByteCount dlen = args->structureInputDescriptor->getLength();
			if (dlen >= SWEET_SURFACE_BULK_IN_SIZE_26) {
				inLen = SWEET_SURFACE_BULK_IN_SIZE_26;
			} else if (dlen >= SWEET_SURFACE_BULK_IN_SIZE_16) {
				inLen = SWEET_SURFACE_BULK_IN_SIZE_16;
			} else {
				return kIOReturnBadArgument;
			}
			args->structureInputDescriptor->readBytes(0, inBuf, inLen);
		} else if (args->structureInput != NULL && args->structureInputSize >= SWEET_SURFACE_BULK_IN_SIZE_26) {
			inLen = SWEET_SURFACE_BULK_IN_SIZE_26;
			memcpy(inBuf, args->structureInput, inLen);
		} else if (args->structureInput != NULL && args->structureInputSize >= SWEET_SURFACE_BULK_IN_SIZE_16) {
			inLen = SWEET_SURFACE_BULK_IN_SIZE_16;
			memcpy(inBuf, args->structureInput, inLen);
		} else {
			return kIOReturnBadArgument;
		}
		bool is26 = (inLen >= SWEET_SURFACE_BULK_IN_SIZE_26);
		uint64_t bulkSize = 0, mask = 0;
		uint32_t surfID = 0;
		if (is26) {
			memcpy(&bulkSize, inBuf + 0x88, 8);
			memcpy(&mask, inBuf + 0x90, 8);
			memcpy(&surfID, inBuf + 0x98, 4);
			if (bulkSize > SWEET_SURFACE_BULK_SIZE_26) {
				return kIOReturnBadArgument;
			}
		} else {
			memcpy(&bulkSize, inBuf + 0x70, 8);
			memcpy(&mask, inBuf + 0x78, 8);
			memcpy(&surfID, inBuf + 0x80, 4);
			if (bulkSize > SWEET_SURFACE_BULK_SIZE_16) {
				return kIOReturnBadArgument;
			}
		}
		SweetSurface *s = sweet_surface_copy(surfID);
		if (s == NULL) {
			return kIOReturnNotFound;
		}
		struct bulk_field { uint8_t off, len; };
		static const struct bulk_field fields16[15] = {
			{  0, 32 }, { 32, 16 }, { 48,  8 },
			{ 56,  1 }, { 57,  1 }, { 58,  1 }, { 59,  1 },
			{ 60,  1 }, { 61,  1 }, { 62,  1 }, { 63,  1 },
			{ 64, 24 }, { 88,  4 }, { 92,  8 }, { 100, 12 },
		};
		static const struct bulk_field fields26[22] = {
			{ 0x00, 32 }, { 0x20, 16 }, { 0x30,  8 },
			{ 0x38,  1 }, { 0x39,  1 }, { 0x3a,  1 }, { 0x3b,  1 },
			{ 0x3c,  1 }, { 0x3d,  1 }, { 0x3e,  1 }, { 0x3f,  1 },
			{ 0x40, 24 }, { 0x58,  4 }, { 0x5c,  8 }, { 0x64,  1 },
			{ 0x68,  8 }, { 0x70,  4 }, { 0x65,  1 }, { 0x66,  1 },
			{ 0x74, 12 }, { 0x80,  2 }, { 0x82,  2 },
		};
		const struct bulk_field *fields = is26 ? fields26 : fields16;
		unsigned nfields = is26 ? 22u : 15u;
		uint8_t *dst = (uint8_t *)s->state->getBytesNoCopy() +
		    (is26 ? SWEET_SURFACE_STATE_BULK_26 : SWEET_SURFACE_STATE_BULK_16);
		IOLockLock(sweet_surface_lock);
		for (unsigned bit = 0; bit < nfields; bit++) {
			if (!(mask & (1ULL << bit)) || fields[bit].off >= bulkSize) {
				continue;
			}
			size_t avail = (size_t)bulkSize - fields[bit].off;
			size_t n = fields[bit].len < avail ? fields[bit].len : avail;
			memcpy(dst + fields[bit].off, inBuf + fields[bit].off, n);
		}
		__asm__ volatile("dmb ish" ::: "memory");
		IOLockUnlock(sweet_surface_lock);
		s->release();
		sweet_surf_log_once("sel", selector);
		return kIOReturnSuccess;
	}
	case kSweetSurfaceCreatePort: {
		SweetSurface *s = sweet_surface_copy((uint32_t)arg0);
		if (s == NULL || args->scalarOutputCount < 1) {
			OSSafeReleaseNULL(s);
			return kIOReturnNotFound;
		}
		args->scalarOutput[0] = sweet_surface_port_in_task(s, fTask);
		args->scalarOutputCount = 1;
		s->release();
		sweet_surf_log_once("sel", selector);
		return kIOReturnSuccess;
	}
	default:
		/* Values, notifications, ownership, timestamps...: accept and ignore. */
		for (uint32_t i = 0; i < args->scalarOutputCount; i++) {
			args->scalarOutput[i] = 0;
		}
		if (args->structureOutput != NULL) {
			bzero(args->structureOutput, args->structureOutputSize);
		}
		sweet_surf_log_once("sel", selector);
		return kIOReturnSuccess;
	}
}

IOReturn
IOSurfaceRootUserClient::trapUseCount(__unused void *id, __unused void *category,
    void *, void *, void *, void *)
{
	return kIOReturnSuccess;
}

static IOReturn
sweet_surface_seed_out(SweetSurface *s, void *seedOut, bool bump)
{
	uint32_t seed = bump ? OSIncrementAtomic((volatile SInt32 *)sweet_surface_seed(s)) + 1 :
	    *sweet_surface_seed(s);
	if (seedOut != NULL && copyout(&seed, (user_addr_t)seedOut, sizeof(seed)) != 0) {
		return kIOReturnBadArgument;
	}
	return kIOReturnSuccess;
}

/* Retained surface this client created or looked up, or NULL. */
static SweetSurface *
sweet_surface_held(IOLock *lock, OSArray *refs, uint32_t id)
{
	SweetSurface *s = NULL;
	IOLockLock(lock);
	for (unsigned int i = 0; i < refs->getCount(); i++) {
		SweetSurfaceRef *ref = (SweetSurfaceRef *)refs->getObject(i);
		if (ref->surface->id == id) {
			s = ref->surface;
			s->retain();
			break;
		}
	}
	IOLockUnlock(lock);
	return s;
}

IOReturn
IOSurfaceRootUserClient::trapLock(void *id, void *options, void *seedOut,
    void *, void *, void *)
{
	SweetSurface *s = sweet_surface_held(fLock, fRefs, (uint32_t)(uintptr_t)id);
	if (s == NULL) {
		return kIOReturnNotFound;
	}
	if (!((uintptr_t)options & kIOSurfaceLockReadOnly)) {
		__atomic_add_fetch(&s->fCpuWriteLocks, 1, __ATOMIC_ACQ_REL);
		s->markCpuDirty();
	}
	IOReturn ret = sweet_surface_seed_out(s, seedOut, false);
	s->release();
	return ret;
}

IOReturn
IOSurfaceRootUserClient::trapUnlock(void *id, void *options, void *seedOut,
    void *, void *, void *)
{
	SweetSurface *s = sweet_surface_held(fLock, fRefs, (uint32_t)(uintptr_t)id);
	if (s == NULL) {
		return kIOReturnNotFound;
	}
	bool writable = !((uintptr_t)options & kIOSurfaceLockReadOnly);
	if (writable) {
		s->markCpuDirty();
		SInt32 cur = __atomic_load_n(&s->fCpuWriteLocks, __ATOMIC_RELAXED);
		while (cur > 0 && !__atomic_compare_exchange_n(&s->fCpuWriteLocks, &cur,
		    cur - 1, true, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED)) {
		}
	}
	IOReturn ret = sweet_surface_seed_out(s, seedOut, writable);
	s->release();
	return ret;
}

IOReturn
IOSurfaceRootUserClient::trapRelease(void *id, void *, void *, void *, void *, void *)
{
	unsigned int index;
	IOLockLock(fLock);
	SweetSurfaceRef *ref = findRef((uint32_t)(uintptr_t)id, &index);
	if (ref != NULL && --ref->count == 0) {
		fRefs->removeObject(index);     /* unmaps and drops the user count */
	}
	IOLockUnlock(fLock);
	return ref != NULL ? kIOReturnSuccess : kIOReturnNotFound;
}

static IOExternalTrap sweet_surface_traps[] = {
	[kSweetSurfaceTrapIncrementUse]  = { NULL, (IOTrap) & IOSurfaceRootUserClient::trapUseCount },
	[kSweetSurfaceTrapDecrementUse]  = { NULL, (IOTrap) & IOSurfaceRootUserClient::trapUseCount },
	[kSweetSurfaceTrapLock]          = { NULL, (IOTrap) & IOSurfaceRootUserClient::trapLock },
	[kSweetSurfaceTrapUnlock]        = { NULL, (IOTrap) & IOSurfaceRootUserClient::trapUnlock },
	[kSweetSurfaceTrapRelease]       = { NULL, (IOTrap) & IOSurfaceRootUserClient::trapRelease },
	[kSweetSurfaceTrapReleaseFailed] = { NULL, (IOTrap) & IOSurfaceRootUserClient::trapRelease },
	[6]                              = { NULL, (IOTrap) & IOSurfaceRootUserClient::trapUseCount },
	[7]                              = { NULL, (IOTrap) & IOSurfaceRootUserClient::trapUseCount },
	[8]                              = { NULL, (IOTrap) & IOSurfaceRootUserClient::trapUseCount },
	[9]                              = { NULL, (IOTrap) & IOSurfaceRootUserClient::trapUseCount },
	[10]                             = { NULL, (IOTrap) & IOSurfaceRootUserClient::trapUseCount },
	[11]                             = { NULL, (IOTrap) & IOSurfaceRootUserClient::trapUseCount },
	[12]                             = { NULL, (IOTrap) & IOSurfaceRootUserClient::trapUseCount },
	[13]                             = { NULL, (IOTrap) & IOSurfaceRootUserClient::trapUseCount },
	[14]                             = { NULL, (IOTrap) & IOSurfaceRootUserClient::trapUseCount },
	[15]                             = { NULL, (IOTrap) & IOSurfaceRootUserClient::trapUseCount },
};

IOExternalTrap *
IOSurfaceRootUserClient::getTargetAndTrapForIndex(IOService **targetP, UInt32 index)
{
	if (index >= sizeof(sweet_surface_traps) / sizeof(sweet_surface_traps[0])) {
		sweet_surf_log_once("trap", index);
		return NULL;
	}
	sweet_surf_log_once("trap", index);
	*targetP = this;
	return &sweet_surface_traps[index];
}
#endif /* SWEET */
