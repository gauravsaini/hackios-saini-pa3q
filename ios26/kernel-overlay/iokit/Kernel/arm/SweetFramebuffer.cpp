/*
 * Built-in IOMobileFramebuffer for SWEET: the ABL's continuous-splash
 * framebuffer (1080x2400 a8r8g8b8 in RAM, the panel scans it out by
 * itself) as the main display, driven by CoreAnimation's CPU renderer.
 *
 * IOMobileFramebuffer.framework (iOS 16.7) counts /arm-io children with
 * device_type "display-subsystem", waits for that many services matching
 * IOServiceMatching("IOMobileFramebuffer"), opens each with type 0 and
 * reads canvas-width/canvas-height from the service's provider. The class
 * here (AppleCLCD, an IOMobileFramebuffer) matches the /arm-io/disp0 nub.
 *
 * User client selectors used by CoreAnimation:
 *   3  GetLayerDefaultSurface [layer, ?] -> [IOSurface port name]
 *   4  SwapBegin -> [swap id]
 *   5  SwapEnd, struct 0x46c: +0x50 swap id, +0x54 IOSurface id per layer
 *      (4 layers), +0x64 rect a / +0xc4 rect b per layer (int x,y,w,h),
 *      +0x104 enabled layer mask
 *   6  SwapWait, 7 GetID, 8 GetDisplaySize -> [w, h],
 *   12 RequestPowerChange [state]: 0 = display off (backboardd, power
 *      button / auto-lock), else on. Off fades the panel out over a few
 *      vsyncs (halving each pixel) and keeps it black until on again;
 *      the panel itself stays powered (AMOLED black pixels are off).
 *   18 IsMainDisplay,
 *   28 GetDotPitch, 72 Enable/DisableNotifications [func, refcon, type, 0]
 * Everything else is accepted and logged once.
 *
 * SwapEnd copies the enabled layers' surfaces into the panel memory (no
 * scaling, CPU copy). Vsync (notification type 5) is a 60 Hz timer that
 * sends (count, mach_absolute_time, period) as 32-bit halves to clients that
 * enabled it, through the port they registered (IOConnectSetNotificationPort).
 *
 * The panel memory itself is published as an IOSurface and returned as the
 * default framebuffer surface. The kernel text console keeps drawing over
 * the GUI by default: boot-arg sweetfb_noconsole=1 stops drawing it from
 * the first swap on (it still reaches the persistent log; panics draw).
 */
#include "SweetSurface.h"
#include "SweetDisplayMask.h"
#include <sweet_diag.h>

extern "C" int sweet_console_muted;     /* osfmk/console/serial_console.c */

/* bsd/dev/sweet_gpu.c: the Adreno 640's 2D engine scales each frame onto the panel (boot-arg sweetgpu=1). */
extern "C" {
bool sweet_gpu_ready(void);
int sweet_gpu_wait_scanout(void);
bool z3q_gpu_board(void);
int sweet_gpu_surface_slot(uint64_t key);
int sweet_gpu_map_surface(uint64_t key, const uint64_t *pages, uint32_t npages, uint32_t page_size);
int sweet_gpu_present(int slot, uintptr_t kva, uint32_t offset, uint32_t w, uint32_t h, uint32_t pitch,
	uint32_t fb_pitch, uint32_t corner_radius, uint32_t *out_dx, uint32_t *out_dy,
	uint32_t *out_dw, uint32_t *out_dh);
void sweet_gpu_panel_stride(uint32_t stride);
extern int sweet_display_fit_x, sweet_display_fit_y, sweet_display_fit_w, sweet_display_fit_h;
extern volatile uint32_t sweet_backlight_alpha;
}
#define SWEET_FB_GPU_ROWBYTES           4352    /* the 2D engine writes 64-byte multiples */

#if defined(SWEET)
#include <IOKit/IOService.h>
#include <IOKit/IOUserClient.h>
#include <IOKit/IOKitKeys.h>
#include <IOKit/IOLib.h>
#include <IOKit/IOLocks.h>
#include <IOKit/IOWorkLoop.h>
#include <IOKit/IOTimerEventSource.h>
#include <IOKit/system.h>
#include <libkern/c++/OSContainers.h>
#include <pexpert/pexpert.h>
#include <kern/clock.h>
#include <sys/proc.h>

enum {
	kSweetFBGetLayerDefaultSurface  = 3,
	kSweetFBSwapBegin               = 4,
	kSweetFBSwapEnd                 = 5,
	kSweetFBSwapWait                = 6,
	kSweetFBGetID                   = 7,
	kSweetFBGetDisplaySize          = 8,
	kSweetFBRequestPowerChange      = 12,
	kSweetFBIsMainDisplay           = 18,
	kSweetFBGetDotPitch             = 28,
	kSweetFBNotifications           = 72,
};

#define SWEET_FB_SWAP_REC_SIZE          0x46c
#define SWEET_FB_SWAP_REC_SIZE_26       0x588   /* iOS 26 SwapEnd record (+0x48 layer shift) */
#define SWEET_FB_SWAP_OFF_26            0x48
#define SWEET_FB_LAYERS                 4
#define SWEET_FB_NOTIFY_TYPES           8
#define SWEET_FB_NOTIFY_VSYNC           5
#define SWEET_FB_VSYNC_US               16667
#define SWEET_FB_DOT_PITCH              458     /* ppi, as the iPhone X panel */
/*
 * The iOS userland picks status bar / home-screen metrics from /product
 * artwork-device-subtype (2436 = D421AP Split1125) while IOMobileFramebuffer
 * presents a full 20:9 1125x2499 (375x833 points @3x) canvas that scales onto
 * the 1080x2400 panel edge-to-edge with zero black bars.
 * Boot-arg sweetfb_native=1 presents the real panel size instead.
 */
#define SWEET_FB_LOGICAL_W              1125
#define SWEET_FB_LOGICAL_H              2499
#define SWEET_FB_FORMAT_BGRA            0x42475241

class IOMobileFramebuffer : public IOService {
	OSDeclareDefaultStructors(IOMobileFramebuffer);
};

OSDefineMetaClassAndStructors(IOMobileFramebuffer, IOService);

class IOMobileFramebufferUserClient;

class AppleCLCD : public IOMobileFramebuffer {
	OSDeclareDefaultStructors(AppleCLCD);

	IOWorkLoop         *fWorkLoop;
	IOTimerEventSource *fVsync;
	uint64_t            fVsyncCount;
	uint64_t            fNextVsync;     /* absolute deadline of the next tick */
	uint64_t            fVsyncAbs;      /* tick period in absolute time units */
	uint64_t            fStatSwaps, fStatPresents, fStatPresentAbs;

	static void vsyncFired(OSObject *owner, IOTimerEventSource *sender);

public:
	uint64_t      fPhys;
	uint32_t      fWidth, fHeight, fRowBytes;
	uint32_t      fLogicalW, fLogicalH;     /* size reported to userland */
	int32_t       fOffX, fOffY;             /* logical origin of the panel */
	uint32_t      fCornerRadius;    /* panel pixels; boot-arg sweetfb_corner_radius */
	uint32_t      fCornerExt;       /* rows/columns a corner covers */
	uint8_t      *fCornerCov;       /* fCornerExt^2 coverage, top-left corner (CPU copy) */
	uintptr_t     fPixels;          /* kernel mapping of the panel memory */
	IOMemoryMap  *fMap;
	SweetSurface *fSurface;         /* default rendering target */
	SweetSurface *fScanout;         /* physical panel, never exported on z3q */
	bool fStaging;
	IOLock       *fLock;		/* swaps and client list */
	IOLock       *fPresentLock;	/* serializes direct SwapEnd present with timer/backlight */
	OSArray      *fClients;
	uint32_t      fSwapID;
	bool          fConsolePaused;
	uint8_t       fPending[SWEET_FB_SWAP_REC_SIZE];	/* latest swap, not yet shown */
	uint8_t       fLastRec[SWEET_FB_SWAP_REC_SIZE];	/* latest swap overall (wake / backlight redraw) */
	bool          fHasSwap;
	bool          fDirty;
	bool          fDirectPresent;	/* queue async GPU present directly on SwapEnd */
	bool          fForceCPU;	/* runtime debug override: force CPU copyRow path */
	bool          fLastPresentGPU;	/* true if most recent present() completed on GPU */
	uint64_t      fLastSwapAbs;
	uint64_t      fSwapRingAbs[128];
	uint32_t      fSwapRingIdx;
	uint32_t      fLast5sFpsX10;
	uint64_t      fLast5sSwaps, fLast5sPresents, fLast5sAvgUs;
	uint64_t      fTotalPresents, fGpuPresents, fCpuPresents;
	uint32_t      fLastSurfId, fLastSurfW, fLastSurfH, fLastSurfBpr, fLastSurfFmt;
	uint32_t      fLastLayerMask;
	uint32_t      fFlushTicks;	/* vsync ticks between panel copies */
	bool          fPowerOff;	/* RequestPowerChange(0) */
	bool          fGPU;		/* panel switched to the GPU's stride; frames scaled to fit */
	uint32_t      fFadeStep;	/* fade-out steps done while off */

	void fillDiag(struct sweet_diag_display *out);
	int  setPresentMode(const char *mode);

	bool start(IOService *provider) APPLE_KEXT_OVERRIDE;
	void addClient(IOMobileFramebufferUserClient *client);
	void removeClient(IOMobileFramebufferUserClient *client);
	void swap(const uint8_t *rec);
	void refreshBrightness(void);
	void present(const uint8_t *rec);
	bool presentGPU(const uint8_t *rec);
	void copyRow(uint32_t x, uint32_t y, const uint32_t *src, uint32_t n);
};

static AppleCLCD *gMainFB;

OSDefineMetaClassAndStructors(AppleCLCD, IOMobileFramebuffer);

class IOMobileFramebufferUserClient : public IOUserClient {
	OSDeclareDefaultStructors(IOMobileFramebufferUserClient);

public:
	AppleCLCD          *fFB;
	task_t              fTask;
	mach_port_t         fPort;
	io_user_reference_t fFunc[SWEET_FB_NOTIFY_TYPES];
	io_user_reference_t fRefcon[SWEET_FB_NOTIFY_TYPES];

	bool initWithTask(task_t owningTask, void *securityID, UInt32 type) APPLE_KEXT_OVERRIDE;
	bool start(IOService *provider) APPLE_KEXT_OVERRIDE;
	IOReturn clientClose(void) APPLE_KEXT_OVERRIDE;
	IOReturn registerNotificationPort(mach_port_t port, UInt32 type,
	    io_user_reference_t refCon) APPLE_KEXT_OVERRIDE;
	IOReturn externalMethod(uint32_t selector, IOExternalMethodArguments *args,
	    IOExternalMethodDispatch *dispatch, OSObject *target,
	    void *reference) APPLE_KEXT_OVERRIDE;
	void notify(uint32_t type, const uint64_t *values, uint32_t count);
};

OSDefineMetaClassAndStructors(IOMobileFramebufferUserClient, IOUserClient);

bool
AppleCLCD::start(IOService *provider)
{
	PE_Video video;

	if (!IOService::start(provider)) {
		return false;
	}
	PE_current_console(&video);
	fPhys = video.v_baseAddr;
	fWidth = (uint32_t)video.v_width;
	fHeight = (uint32_t)video.v_height;
	fRowBytes = (uint32_t)video.v_rowBytes;
	if (fPhys == 0 || fWidth == 0 || fHeight == 0 || fRowBytes < fWidth * 4) {
		IOLog("SWEET FB: no boot framebuffer\n");
		return false;
	}
	int native = 0;
	PE_parse_boot_argn("sweetfb_native", &native, sizeof(native));
	fLogicalW = fWidth;
	fLogicalH = fHeight;
	if (!native && fWidth <= SWEET_FB_LOGICAL_W && fHeight <= SWEET_FB_LOGICAL_H) {
		fLogicalW = SWEET_FB_LOGICAL_W;
		fLogicalH = SWEET_FB_LOGICAL_H;
	}
	/* IOMobileFramebuffer reads the canvas from its device-tree provider.
	 * Publish the actual selected canvas before userland can open us; the
	 * z3q UEFI loader's display nub does not carry these properties yet. */
	provider->setProperty("canvas-width", &fLogicalW, sizeof(fLogicalW));
	provider->setProperty("canvas-height", &fLogicalH, sizeof(fLogicalH));
	IOLog("SWEET FB: provider canvas %ux%u\n", fLogicalW, fLogicalH);
	fOffX = (int32_t)(fLogicalW - fWidth) / 2;
	fOffY = (int32_t)(fLogicalH - fHeight) / 2;
	fCornerRadius = SWEET_DISPLAY_CORNER_DEFAULT;
	PE_parse_boot_argn("sweetfb_corner_radius", &fCornerRadius, sizeof(fCornerRadius));
	if (fCornerRadius > SWEET_DISPLAY_CORNER_MAX) {
		fCornerRadius = SWEET_DISPLAY_CORNER_MAX;
	}
	fCornerExt = fCornerRadius ? sweet_display_corner_extent(fCornerRadius) : 0;
	if (2 * fCornerExt >= fWidth || 2 * fCornerExt >= fHeight) {
		fCornerExt = 0;
	}
	fCornerCov = fCornerExt ? (uint8_t *)IOMalloc((vm_size_t)fCornerExt * fCornerExt) : NULL;
	if (fCornerCov != NULL) {
		uint32_t seg = 0;
		for (uint32_t cy = 0; cy < fCornerExt; cy++) {
			sweet_display_corner_row(fCornerRadius, fCornerExt, cy, &seg, fCornerCov + cy * fCornerExt);
		}
	} else {
		fCornerExt = 0;
	}
	fLock = IOLockAlloc();
	fPresentLock = IOLockAlloc();
	fClients = OSArray::withCapacity(4);
	int direct = 1;
	PE_parse_boot_argn("sweetfb_direct", &direct, sizeof(direct));
	fDirectPresent = (direct != 0);
	/* With the GPU (sweetgpu=1) the panel later switches to 4352-byte rows: map that much. */
	int gpu = 0;
	PE_parse_boot_argn("sweetgpu", &gpu, sizeof(gpu));
	uint32_t mapRowBytes = gpu && fRowBytes < SWEET_FB_GPU_ROWBYTES ? SWEET_FB_GPU_ROWBYTES : fRowBytes;
 fScanout = sweet_surface_create_physical(fPhys, fWidth, fHeight, mapRowBytes, SWEET_FB_FORMAT_BGRA);
 fPixels = fScanout != NULL ? fScanout->kernelAddress() : 0;
 uint32_t staging = 1;
 PE_parse_boot_argn("z3q_fb_staging", &staging, sizeof(staging));
 fStaging = z3q_gpu_board() && staging;
 fSurface = fStaging ? sweet_surface_create_buffer(fWidth, fHeight,
     (fRowBytes + 255u) & ~255u, SWEET_FB_FORMAT_BGRA) : fScanout;
 if (fStaging) IOLog("Z3Q FB: default target is offscreen; live scanout kept private\n");
	fWorkLoop = IOWorkLoop::workLoop();
	if (fLock == NULL || fPresentLock == NULL || fClients == NULL || fPixels == 0 || fSurface == NULL || fWorkLoop == NULL) {
		IOLog("SWEET FB: setup failed\n");
		OSSafeReleaseNULL(fSurface);    /* stays published: also held by the table */
		OSSafeReleaseNULL(fWorkLoop);
		return false;
	}
	fVsync = IOTimerEventSource::timerEventSource(this, &AppleCLCD::vsyncFired);
	if (fVsync == NULL || fWorkLoop->addEventSource(fVsync) != kIOReturnSuccess) {
		IOLog("SWEET FB: no vsync timer\n");
		return false;
	}
	uint32_t hz = 60;
	PE_parse_boot_argn("sweetfb_hz", &hz, sizeof(hz));
	fFlushTicks = (hz == 0 || hz >= 60) ? 1 : 60 / hz;
	fVsync->setTimeoutUS(SWEET_FB_VSYNC_US);

	setProperty(kIOUserClientClassKey, "IOMobileFramebufferUserClient");
	setProperty("external", false);
	setProperty("DisplayPipePlaneBaseAlignment", 64ULL, 32);
	gMainFB = this;
	registerService();
	IOLog("SWEET FB: AppleCLCD %ux%u stride %u at 0x%llx, default surface %u, presented as %ux%u (direct=%d)\n",
	    fWidth, fHeight, fRowBytes, fPhys, fSurface->id, fLogicalW, fLogicalH, fDirectPresent ? 1 : 0);
	return true;
}

static uint64_t sweet_fb_swap_count;

void
AppleCLCD::vsyncFired(OSObject *owner, IOTimerEventSource *sender)
{
	AppleCLCD *fb = (AppleCLCD *)owner;
	uint64_t now = mach_absolute_time();
	uint64_t count = ++fb->fVsyncCount;
	/*
	 * Fixed-rate ticks: re-arm from the previous deadline before any work.
	 * Re-arming 16.7 ms after the panel copy made "60 Hz" vsync run at
	 * ~40 Hz with jitter, and backboardd paces its frames on it.
	 */
	if (fb->fVsyncAbs == 0) {
		nanoseconds_to_absolutetime(SWEET_FB_VSYNC_US * 1000ULL, &fb->fVsyncAbs);
		fb->fNextVsync = now;
	}
	fb->fNextVsync += fb->fVsyncAbs;
	if (fb->fNextVsync <= now) {
		fb->fNextVsync = now + fb->fVsyncAbs;
	}
	sender->wakeAtTime(fb->fNextVsync);
	if ((count % 300) == 0) {
		/* Every 5 s: frames backboardd swapped, frames copied to the panel. */
		IOLockLock(fb->fLock);
		uint64_t swaps = sweet_fb_swap_count - fb->fStatSwaps;
		uint64_t presents = fb->fStatPresents, pabs = fb->fStatPresentAbs;
		fb->fStatSwaps = sweet_fb_swap_count;
		fb->fStatPresents = 0;
		fb->fStatPresentAbs = 0;
		uint64_t ns = 0;
		absolutetime_to_nanoseconds(pabs, &ns);
		uint64_t avg_us = presents ? ns / 1000 / presents : 0;
		fb->fLast5sSwaps = swaps;
		fb->fLast5sPresents = presents;
		fb->fLast5sAvgUs = avg_us;
		fb->fLast5sFpsX10 = (uint32_t)(swaps * 2ULL);
		IOLockUnlock(fb->fLock);
		if (swaps || presents) {
			IOLog("SWEET FB: 5s: %llu swaps (%llu.%llu fps), %llu panel copies, avg copy %llu us\n",
			    swaps, swaps / 5, (swaps * 2) % 10, presents, avg_us);
		}
	}
	/*
	 * CA::WindowServer::IOMFBServer::vsync_callback(fb, a1, a2, a3, refcon): a1 only goes to kdebug, a2 is
	 * the vsync's host time and a2 + a3 the next one (a3 = the refresh period, also CA's CVTimeStamp
	 * videoRefreshPeriod). a3 was 0: CA saw every frame's deadline as already past.
	 */
	uint64_t period = fb->fVsyncAbs;
	uint64_t values[6] = {
		(uint32_t)count, (uint32_t)(count >> 32),
		(uint32_t)now, (uint32_t)(now >> 32),
		(uint32_t)period, (uint32_t)(period >> 32),
	};

	IOLockLock(fb->fLock);
	for (unsigned int i = 0; i < fb->fClients->getCount(); i++) {
		IOMobileFramebufferUserClient *client =
		    (IOMobileFramebufferUserClient *)fb->fClients->getObject(i);
		client->notify(SWEET_FB_NOTIFY_VSYNC, values, 6);
	}
	if (fb->fPowerOff) {
		/* Fade out: halve every channel each vsync, then black, then idle. */
		uint32_t step = fb->fFadeStep;
		if (step <= 6) {
			fb->fFadeStep = step + 1;
		}
		IOLockUnlock(fb->fLock);
		if (step <= 6) {
			for (uint32_t y = 0; y < fb->fHeight; y++) {
				volatile uint32_t *row = (volatile uint32_t *)(fb->fPixels + (uint64_t)y * fb->fRowBytes);
				for (uint32_t x = 0; x < fb->fWidth; x++) {
					row[x] = step < 6 ? (row[x] >> 1) & 0x7f7f7f7f : 0;
				}
			}
		}
		return;
	}
	bool flush = fb->fDirty && (count % fb->fFlushTicks) == 0;
	uint8_t *rec = NULL;
	if (flush) {
		rec = (uint8_t *)IOMallocData(SWEET_FB_SWAP_REC_SIZE);
		if (rec != NULL) {
			memcpy(rec, fb->fPending, SWEET_FB_SWAP_REC_SIZE);
			fb->fDirty = false;
		}
	}
	IOLockUnlock(fb->fLock);
	if (rec != NULL) {
		IOLockLock(fb->fPresentLock);
		uint64_t t0 = mach_absolute_time();
		fb->present(rec);
		uint64_t dt = mach_absolute_time() - t0;
		IOLockUnlock(fb->fPresentLock);
		IOLockLock(fb->fLock);
		fb->fStatPresentAbs += dt;
		fb->fStatPresents++;
		fb->fTotalPresents++;
		IOLockUnlock(fb->fLock);
		IOFreeData(rec, SWEET_FB_SWAP_REC_SIZE);
	}
}

void
AppleCLCD::addClient(IOMobileFramebufferUserClient *client)
{
	IOLockLock(fLock);
	fClients->setObject(client);
	IOLockUnlock(fLock);
}

void
AppleCLCD::removeClient(IOMobileFramebufferUserClient *client)
{
	IOLockLock(fLock);
	unsigned int i = fClients->getNextIndexOfObject(client, 0);
	if (i != (unsigned int)-1) {
		fClients->removeObject(i);
	}
	IOLockUnlock(fLock);
}

static uint32_t
get32(const uint8_t *p, uint32_t off)
{
	uint32_t v;
	memcpy(&v, p + off, 4);
	return v;
}

static uint32_t sweet_fb_swaps_logged;

/* Copy each enabled layer's surface into the panel memory (no scaling). */
/*
 * A swap only records the frame: copying 10 MB into the panel on every
 * swap (backboardd presents at 60 Hz) took the whole CPU. The vsync timer
 * shows the latest frame every fFlushTicks ticks (boot-arg sweetfb_hz,
 * default 10 Hz).
 */
void
AppleCLCD::swap(const uint8_t *rec)
{
	bool direct = false;
	uint64_t now = mach_absolute_time();
	IOLockLock(fLock);
	memcpy(fLastRec, rec, SWEET_FB_SWAP_REC_SIZE);
	fHasSwap = true;
	fLastSwapAbs = now;
	fSwapRingAbs[fSwapRingIdx & 127u] = now;
	fSwapRingIdx++;
	if (fDirectPresent && !fForceCPU && fFlushTicks == 1 && !fPowerOff && sweet_gpu_ready()) {
		fDirty = false;
		direct = true;
	} else {
		memcpy(fPending, rec, SWEET_FB_SWAP_REC_SIZE);
		fDirty = true;
	}
	IOLockUnlock(fLock);
	if (direct) {
		IOLockLock(fPresentLock);
		uint64_t t0 = mach_absolute_time();
		present(rec);
		uint64_t dt = mach_absolute_time() - t0;
		IOLockUnlock(fPresentLock);
		IOLockLock(fLock);
		fStatPresentAbs += dt;
		fStatPresents++;
		fTotalPresents++;
		IOLockUnlock(fLock);
	}
	if ((++sweet_fb_swap_count % 1000) == 0) {
		IOLog("SWEET FB: %llu swaps\n", sweet_fb_swap_count);
	}
}

void
AppleCLCD::refreshBrightness(void)
{
	uint8_t rec[SWEET_FB_SWAP_REC_SIZE];
	bool direct = false;
	uint64_t now = mach_absolute_time();
	IOLockLock(fLock);
	if (fHasSwap && !fPowerOff) {
		uint64_t minGap = fVsyncAbs ? (fVsyncAbs * 3) / 4 : 0;
		if (!fForceCPU && sweet_gpu_ready()) {
			if (now - fLastSwapAbs >= minGap) {
				fLastSwapAbs = now;
				memcpy(rec, fLastRec, sizeof(rec));
				direct = true;
			}
		} else {
			memcpy(fPending, fLastRec, sizeof(fPending));
			fDirty = true;
		}
	}
	IOLockUnlock(fLock);
	if (direct) {
		IOLockLock(fPresentLock);
		uint64_t t0 = mach_absolute_time();
		present(rec);
		uint64_t dt = mach_absolute_time() - t0;
		IOLockUnlock(fPresentLock);
		IOLockLock(fLock);
		fStatPresentAbs += dt;
		fStatPresents++;
		fTotalPresents++;
		IOLockUnlock(fLock);
	}
}

static uint32_t sweet_fb_gpu_why_logged;
static uint64_t sweet_fb_gpu_fallback_count;
static const char *sweet_fb_last_fallback = "none";

/* Why presentGPU fell back to the CPU copy, logged once per reason. */
static bool
gpu_fallback(uint32_t why, const char *what)
{
	sweet_fb_gpu_fallback_count++;
	sweet_fb_last_fallback = what;
	if (!(sweet_fb_gpu_why_logged & (1u << why))) {
		sweet_fb_gpu_why_logged |= 1u << why;
		IOLog("SWEET FB: GPU present not used: %s\n", what);
	}
	return false;
}

/*
 * One row of the CPU copy, n pixels to panel (x, y): rows in the corner bands
 * are darkened on the way (the GPU path has its own mattes), so the panel
 * never shows the corners unmasked.
 */
void
AppleCLCD::copyRow(uint32_t x, uint32_t y, const uint32_t *src, uint32_t n)
{
	uint32_t *dst = (uint32_t *)(fPixels + (uint64_t)y * fRowBytes) + x;
	uint32_t e = fCornerExt;
	const uint8_t *cov = NULL;

	if (y < e) {
		cov = fCornerCov + (size_t)y * e;
	} else if (y >= fHeight - e) {
		cov = fCornerCov + (size_t)(fHeight - 1 - y) * e;
	}
	uint32_t dim = sweet_backlight_alpha;
	uint32_t bscale = dim >= 240 ? 15u : (255u - dim);
	if (cov == NULL) {
		if (bscale >= 255u) {
			memcpy(dst, src, (size_t)n * 4);
		} else {
			for (uint32_t i = 0; i < n; i++) {
				dst[i] = sweet_display_dim(src[i], bscale);
			}
		}
		return;
	}
	/* [x, l): left corner, [l, r): plain, [r, end): right corner. */
	uint32_t end = x + n, l = e < end ? e : end, r = fWidth - e;
	l = l < x ? x : l;
	r = r < l ? l : (r > end ? end : r);
	for (uint32_t px = x; px < l; px++) {
		uint32_t c = (cov[px] * bscale) / 255u;
		dst[px - x] = c >= 255u ? src[px - x] : sweet_display_dim(src[px - x], c);
	}
	if (bscale >= 255u) {
		memcpy(&dst[l - x], &src[l - x], (size_t)(r - l) * 4);
	} else {
		for (uint32_t px = l; px < r; px++) {
			dst[px - x] = sweet_display_dim(src[px - x], bscale);
		}
	}
	for (uint32_t px = r; px < end; px++) {
		uint32_t c = (cov[fWidth - 1 - px] * bscale) / 255u;
		dst[px - x] = c >= 255u ? src[px - x] : sweet_display_dim(src[px - x], c);
	}
}

/*
 * One full-frame BGRA layer (what backboardd swaps): the GPU scales the whole
 * iOS frame (1125x2436) to fit the panel (1053x2280 at x 13), instead of the
 * CPU copying its centre (cropping the status bar and home indicator). The
 * first time, the panel switches to the GPU's row stride and is cleared, so
 * the bars stay black. False: use the CPU copy.
 */
bool
AppleCLCD::presentGPU(const uint8_t *rec)
{
	/* S20 keeps its existing scanout. Metal renders; CPU copies the surface.
	 * Return before prepare(), so software scanout does not leak wire counts. */
	if (z3q_gpu_board()) return false;
	uint32_t mask = get32(rec, 0x104), layer = 0;
	if (mask == 0 || (mask & (mask - 1))) {
		return gpu_fallback(0, "not exactly one layer");
	}
	while (!(mask & (1u << layer))) {
		layer++;
	}
	if (layer >= SWEET_FB_LAYERS) {
		return gpu_fallback(1, "layer out of range");
	}
	uint32_t id = get32(rec, 0x54 + 4 * layer);
	SweetSurface *s = id ? sweet_surface_copy(id) : NULL;
	if (s == NULL || s == fSurface || s->memory == NULL) {
		OSSafeReleaseNULL(s);
		return gpu_fallback(2, "no surface (or the panel's own)");
	}
	fLastSurfId = id;
	fLastSurfW = s->width;
	fLastSurfH = s->height;
	fLastSurfBpr = s->bytesPerRow;
	fLastSurfFmt = s->pixelFormat;
	fLastLayerMask = mask;
	if (s->pixelFormat != SWEET_FB_FORMAT_BGRA || s->elementWidth != 1 || s->elementHeight != 1 ||
	    (s->bytesPerRow & 63) || s->width == 0 || s->height == 0 ||
	    (uint64_t)s->offset + (uint64_t)s->bytesPerRow * s->height > s->memory->getLength()) {
		s->release();
		return gpu_fallback(3, "surface format/size/pitch");
	}
	uint64_t key = ((uint64_t)id << 48) ^ (uint64_t)(uintptr_t)s->memory;
	int slot = sweet_gpu_surface_slot(key);
	if (slot < 0) {
		/* Wire the pages for the GPU (left wired: surfaces live as long as backboardd). */
		if (s->memory->prepare() != kIOReturnSuccess) {
			s->release();
			return gpu_fallback(4, "prepare() failed");
		}
		static uint64_t pages[1024];
		uint64_t len = s->memory->getLength();
		uint32_t n = 0;
		bool ok = len <= sizeof(pages) / sizeof(pages[0]) * PAGE_SIZE;
		for (uint64_t off = 0; ok && off < len; off += PAGE_SIZE) {
			IOByteCount seg = 0;
			addr64_t pa = s->memory->getPhysicalSegment(off, &seg, kIOMemoryMapperNone);
			ok = pa != 0 && (pa & PAGE_MASK) == 0;
			pages[n++] = pa;
		}
		if (!ok) {
			s->release();
			return gpu_fallback(5, "surface pages not page-aligned physical memory");
		}
		slot = sweet_gpu_map_surface(key, pages, n, PAGE_SIZE);
	}
	if (slot < 0) {
		s->release();
		return gpu_fallback(6, "GPU mapping failed");
	}
	if (!fGPU) {
		IOLockLock(fLock);
		sweet_gpu_panel_stride(SWEET_FB_GPU_ROWBYTES);
		fRowBytes = SWEET_FB_GPU_ROWBYTES;
		bzero((void *)fPixels, (size_t)fRowBytes * fHeight);
		fGPU = true;
		IOLockUnlock(fLock);
		IOLog("SWEET FB: frames now scaled to fit by the GPU (panel stride %u)\n", fRowBytes);
	}
	static int always_clean = -1;
	if (always_clean < 0) {
		uint32_t v = 0;
		PE_parse_boot_argn("sweetfb_alwaysclean", &v, sizeof(v));
		always_clean = (int)(v != 0);
	}
	bool dirty = always_clean || s->takeCpuDirty();
	uintptr_t kva = dirty ? s->kernelAddress() : 0;
	uint32_t dx = 0, dy = 0, dw = 0, dh = 0;
	int rc = sweet_gpu_present(slot, kva, s->offset, s->width, s->height, s->bytesPerRow,
	    fRowBytes, fCornerRadius, &dx, &dy, &dw, &dh);
	if (rc && dirty) {
		s->markCpuDirty();
	}
	s->release();
	if (rc) {
		return gpu_fallback(7, "GPU blit failed");
	}
	sweet_display_fit_x = (int)dx;
	sweet_display_fit_y = (int)dy;
	sweet_display_fit_w = (int)dw;
	sweet_display_fit_h = (int)dh;
	return true;
}

void
AppleCLCD::present(const uint8_t *rec)
{
	uint32_t mask = get32(rec, 0x104);


	if (!fConsolePaused) {
		int quiet = 0;
		fConsolePaused = true;
		if (PE_parse_boot_argn("sweetfb_noconsole", &quiet, sizeof(quiet)) && quiet != 0) {
			/* Not PE_initialize_console(kPEDisableScreen): its console switch
			 * writes the read-only-late cons_ops_index and panics. */
			sweet_console_muted = 1;
		}
	}

	if (!fForceCPU && sweet_gpu_ready() && presentGPU(rec)) {
		fLastPresentGPU = true;
		fGpuPresents++;
		return;
	}
	if (fForceCPU) {
		sweet_fb_last_fallback = "forced CPU via fbmode";
	} else if (!sweet_gpu_ready()) {
		sweet_fb_last_fallback = "GPU not ready";
	}
 /* z3q uses CPU scanout: SwapEnd must wait for its GPU render target. */
 if (z3q_gpu_board() && sweet_gpu_ready()) {
  uint32_t sync = 1;
  PE_parse_boot_argn("z3q_present_sync", &sync, sizeof(sync));
  if (sync && sweet_gpu_wait_scanout() != 0) {
   static unsigned missed;
   if (missed++ < 4) IOLog("Z3Q FB: unfinished GPU frame skipped\n");
   return;
  }
 }
	fLastPresentGPU = false;
	fCpuPresents++;
	fLastLayerMask = mask;
	if (sweet_display_fit_w) {
		sweet_display_fit_w = 0;        /* touch back to the crop mapping */
		sweet_display_fit_x = sweet_display_fit_y = sweet_display_fit_h = 0;
		bzero((void *)fPixels, (size_t)fRowBytes * fHeight);
	}

	for (uint32_t layer = 0; layer < SWEET_FB_LAYERS; layer++) {
		uint32_t id = get32(rec, 0x54 + 4 * layer);
		const uint8_t *a = rec + 0x64 + 16 * layer;
		const uint8_t *b = rec + 0xc4 + 16 * layer;
		int32_t sx = (int32_t)get32(a, 0), sy = (int32_t)get32(a, 4);
		int32_t dx = (int32_t)get32(b, 0), dy = (int32_t)get32(b, 4);
		int32_t w = (int32_t)get32(b, 8), h = (int32_t)get32(b, 12);

		if (!(mask & (1u << layer)) || id == 0) {
			continue;
		}
		SweetSurface *s = sweet_surface_copy(id);
		if (sweet_fb_swaps_logged < 16) {
			sweet_fb_swaps_logged++;
			IOLog("SWEET FB: swap %u layer %u surface %u %ux%u fmt 0x%x bpr %u a %d,%d %ux%u b %d,%d %dx%d\n",
			    get32(rec, 0x50), layer, id, s ? s->width : 0, s ? s->height : 0,
			    s ? s->pixelFormat : 0, s ? s->bytesPerRow : 0, sx, sy, get32(a, 8),
			    get32(a, 12), dx, dy, w, h);
		}
		if (s == NULL || (s == fSurface && !fStaging)) {
			OSSafeReleaseNULL(s);
			continue;
		}
		fLastSurfId = id;
		fLastSurfW = s->width;
		fLastSurfH = s->height;
		fLastSurfBpr = s->bytesPerRow;
		fLastSurfFmt = s->pixelFormat;
		uintptr_t src = s->kernelAddress();
		uint32_t bpe = s->bytesPerElement ? s->bytesPerElement : 4;
		if (w <= 0 || h <= 0) {
			w = (int32_t)s->width;
			h = (int32_t)s->height;
		}
		if (sx < 0 || sy < 0) {
			sx = sy = 0;
		}
		if (dx < 0 || dy < 0) {
			dx = dy = 0;
		}
		/* Logical (presented) display coordinates -> panel coordinates. */
		dx -= fOffX;
		dy -= fOffY;
		if (dx < 0) {
			sx -= dx;
			w += dx;
			dx = 0;
		}
		if (dy < 0) {
			sy -= dy;
			h += dy;
			dy = 0;
		}
		if (w > (int32_t)s->width - sx) {
			w = (int32_t)s->width - sx;
		}
		if (h > (int32_t)s->height - sy) {
			h = (int32_t)s->height - sy;
		}
		if (w > (int32_t)fWidth - dx) {
			w = (int32_t)fWidth - dx;
		}
		if (h > (int32_t)fHeight - dy) {
			h = (int32_t)fHeight - dy;
		}
		uint64_t last = (uint64_t)s->offset + (uint64_t)(sy + h - 1) * s->bytesPerRow +
		    (uint64_t)(sx + w) * 4;
		if (w <= 0 || h <= 0 || s->elementWidth != 1 || s->elementHeight != 1 ||
		    s->memory == NULL || last > s->memory->getLength()) {
			src = 0;
		}
		if (src != 0 && bpe == 4) {
			for (int32_t y = 0; y < h; y++) {
				copyRow((uint32_t)dx, (uint32_t)(dy + y),
				    (const uint32_t *)(src + s->offset + (uint64_t)(sy + y) * s->bytesPerRow + (uint64_t)sx * 4),
				    (uint32_t)w);
			}
		}
		s->release();
	}
}

bool
IOMobileFramebufferUserClient::initWithTask(task_t owningTask, void *securityID, UInt32 type)
{
	if (!IOUserClient::initWithTask(owningTask, securityID, type)) {
		return false;
	}
	fTask = owningTask;
	return true;
}

bool
IOMobileFramebufferUserClient::start(IOService *provider)
{
	fFB = OSDynamicCast(AppleCLCD, provider);
	if (fFB == NULL || !IOUserClient::start(provider)) {
		return false;
	}
	fFB->addClient(this);
	return true;
}

IOReturn
IOMobileFramebufferUserClient::clientClose(void)
{
	if (fFB != NULL) {
		fFB->removeClient(this);
		IOLockLock(fFB->fLock);
		mach_port_t old = fPort;
		fPort = MACH_PORT_NULL;
		IOLockUnlock(fFB->fLock);
		if (old != MACH_PORT_NULL) {
			releaseNotificationPort(old);
		}
	}
	terminate();
	return kIOReturnSuccess;
}

IOReturn
IOMobileFramebufferUserClient::registerNotificationPort(mach_port_t port, __unused UInt32 type,
    __unused io_user_reference_t refCon)
{
	mach_port_t old;
	IOLockLock(fFB->fLock);
	old = fPort;
	fPort = port;
	IOLockUnlock(fFB->fLock);
	if (old != MACH_PORT_NULL) {
		releaseNotificationPort(old);
	}
	return kIOReturnSuccess;
}

/* Called with the framebuffer lock held. */
void
IOMobileFramebufferUserClient::notify(uint32_t type, const uint64_t *values, uint32_t count)
{
	OSAsyncReference64 ref;

	if (type >= SWEET_FB_NOTIFY_TYPES || fFunc[type] == 0 || fPort == MACH_PORT_NULL) {
		return;
	}
	bzero(ref, sizeof(ref));
	setAsyncReference64(ref, fPort, (mach_vm_address_t)fFunc[type], fRefcon[type], fTask);
	sendAsyncResult64WithOptions(ref, kIOReturnSuccess, (io_user_reference_t *)values, count,
	    kIOUserNotifyOptionCanDrop);
}

static uint64_t sweet_fb_logged[2];     /* selectors already logged (< 128) */

IOReturn
IOMobileFramebufferUserClient::externalMethod(uint32_t selector, IOExternalMethodArguments *args,
    __unused IOExternalMethodDispatch *dispatch, __unused OSObject *target,
    __unused void *reference)
{
	IOReturn ret = kIOReturnSuccess;
	uint64_t out[2] = { 0, 0 };
	uint32_t outCount = 0;

	switch (selector) {
	case kSweetFBGetLayerDefaultSurface:
		out[0] = sweet_surface_port_in_task(fFB->fSurface, fTask);
		outCount = 1;
		break;
	case kSweetFBSwapBegin:
		sweet_cpufreq_note_swap();
		IOLockLock(fFB->fLock);
		out[0] = ++fFB->fSwapID;
		IOLockUnlock(fFB->fLock);
		outCount = 1;
		break;
	case kSweetFBSwapEnd: {
		uint8_t rec[SWEET_FB_SWAP_REC_SIZE];
		if (args->structureInputDescriptor != NULL ||
		    args->structureInputSize < SWEET_FB_SWAP_REC_SIZE) {
			ret = kIOReturnBadArgument;
			break;
		}
		const uint8_t *in = (const uint8_t *)args->structureInput;
		if (args->structureInputSize >= SWEET_FB_SWAP_REC_SIZE_26) {
			bzero(rec, sizeof(rec));
			memcpy(rec, in, 0x50);
			memcpy(rec + 0x50, in + 0x50 + SWEET_FB_SWAP_OFF_26,
			    SWEET_FB_SWAP_REC_SIZE - 0x50 - SWEET_FB_SWAP_OFF_26);
		} else {
			memcpy(rec, in, sizeof(rec));
		}
		fFB->swap(rec);
		break;
	}
	case kSweetFBGetID:
		out[0] = 0;
		outCount = 1;
		break;
	case kSweetFBGetDisplaySize:
		out[0] = fFB->fLogicalW;
		out[1] = fFB->fLogicalH;
		outCount = 2;
		break;
	case kSweetFBIsMainDisplay:
		out[0] = 1;
		outCount = 1;
		break;
	case kSweetFBGetDotPitch:
		out[0] = SWEET_FB_DOT_PITCH;
		outCount = 1;
		break;
	case kSweetFBNotifications:
		if (args->scalarInputCount >= 3 && args->scalarInput[2] < SWEET_FB_NOTIFY_TYPES) {
			uint32_t type = (uint32_t)args->scalarInput[2];
			IOLockLock(fFB->fLock);
			fFunc[type] = args->scalarInput[0];
			fRefcon[type] = args->scalarInput[1];
			IOLockUnlock(fFB->fLock);
			char name[32];
			proc_selfname(name, sizeof(name));
			IOLog("SWEET FB: %s notifications type %u %s\n", name, type,
			    args->scalarInput[0] ? "on" : "off");
		}
		break;
	case kSweetFBRequestPowerChange:
		if (args->scalarInputCount >= 1) {
			bool off = args->scalarInput[0] == 0;
			IOLockLock(fFB->fLock);
			if (off != fFB->fPowerOff) {
				fFB->fPowerOff = off;
				fFB->fFadeStep = 0;
				if (!off && fFB->fHasSwap) {
					memcpy(fFB->fPending, fFB->fLastRec, SWEET_FB_SWAP_REC_SIZE);
				}
				fFB->fDirty = true;	/* on: redraw the latest frame */
			}
			IOLockUnlock(fFB->fLock);
			IOLog("SWEET FB: display %s\n", off ? "off" : "on");
		}
		break;
	case kSweetFBSwapWait:
	default:
		break;
	}

	for (uint32_t i = 0; i < args->scalarOutputCount; i++) {
		args->scalarOutput[i] = i < outCount ? out[i] : 0;
	}
	if (args->structureOutputDescriptor == NULL && args->structureOutput != NULL) {
		bzero(args->structureOutput, args->structureOutputSize);
	}
	if (selector >= 128 || !(sweet_fb_logged[selector >> 6] & (1ULL << (selector & 63)))) {
		if (selector < 128) {
			sweet_fb_logged[selector >> 6] |= 1ULL << (selector & 63);
		}
		char name[32];
		proc_selfname(name, sizeof(name));
		IOLog("SWEET FB: %s sel %u in %u/%u out %u/%u -> 0x%x\n", name, selector,
		    args->scalarInputCount, args->structureInputSize,
		    args->scalarOutputCount, args->structureOutputSize, ret);
	}
	return ret;
}

/*
 * AppleARMBacklight matching IODeviceTree:/backlight for CoreBrightness / BacklightServices.
 * Converts linear Q16.16 brightness-nits (D22AP user max = 625 nits = 40960000) into an sRGB
 * gamma-2.0 perceptual scale via integer square root, driving tear-free Adreno 640 2D dimming.
 */
class AppleARMBacklight : public IOService {
	OSDeclareDefaultStructors(AppleARMBacklight);

	IOLock  *fLock;
	uint32_t fMillinits;
	uint32_t fRawLevel;
	uint32_t fLogCount;

	static OSDictionary *makeRange(uint32_t mn, uint32_t mx, uint32_t val);
	void publishDisplayParams(void);
	void applyNitsQ16(uint32_t rawQ16);

public:
	bool start(IOService *provider) APPLE_KEXT_OVERRIDE;
	IOReturn setProperties(OSObject *properties) APPLE_KEXT_OVERRIDE;
	void fillDiag(struct sweet_diag_display *out);
	void setPercent(uint32_t pct);
};

static AppleARMBacklight *gMainBacklight;

OSDefineMetaClassAndStructors(AppleARMBacklight, IOService);

static uint32_t
sweet_isqrt32(uint32_t n)
{
	uint32_t res = 0;
	uint32_t bit = 1u << 30;
	while (bit > n) {
		bit >>= 2;
	}
	while (bit != 0) {
		if (n >= res + bit) {
			n -= res + bit;
			res = (res >> 1) + bit;
		} else {
			res >>= 1;
		}
		bit >>= 2;
	}
	return res;
}

OSDictionary *
AppleARMBacklight::makeRange(uint32_t mn, uint32_t mx, uint32_t val)
{
	OSDictionary *d = OSDictionary::withCapacity(3);
	if (d == NULL) {
		return NULL;
	}
	OSNumber *nMin = OSNumber::withNumber((uint64_t)mn, 32);
	OSNumber *nMax = OSNumber::withNumber((uint64_t)mx, 32);
	OSNumber *nVal = OSNumber::withNumber((uint64_t)val, 32);
	if (nMin != NULL) {
		d->setObject("min", nMin);
		nMin->release();
	}
	if (nMax != NULL) {
		d->setObject("max", nMax);
		nMax->release();
	}
	if (nVal != NULL) {
		d->setObject("value", nVal);
		nVal->release();
	}
	return d;
}

void
AppleARMBacklight::publishDisplayParams(void)
{
	OSDictionary *params = OSDictionary::withCapacity(3);
	if (params == NULL) {
		return;
	}
	OSDictionary *dBri = makeRange(6, 2047, fRawLevel);
	OSDictionary *dNits = makeRange(2000, 625000, fMillinits);
	OSDictionary *dAmps = makeRange(0, 100000, 25000);
	if (dBri != NULL) {
		params->setObject("brightness", dBri);
		dBri->release();
	}
	if (dNits != NULL) {
		params->setObject("BrightnessMilliNits", dNits);
		dNits->release();
	}
	if (dAmps != NULL) {
		params->setObject("BrightnessMicroAmps", dAmps);
		dAmps->release();
	}
	setProperty("IODisplayParameters", params);
	params->release();
}

void
AppleARMBacklight::applyNitsQ16(uint32_t rawQ16)
{
	const uint64_t maxQ16 = 625ULL * 65536ULL;
	uint64_t clamped = rawQ16 > maxQ16 ? maxQ16 : (uint64_t)rawQ16;
	uint32_t ratioQ16 = (uint32_t)((clamped * 65536ULL) / maxQ16);
	uint32_t scale256 = sweet_isqrt32(ratioQ16);	/* 0..256 perceptual sRGB scale */
	if (rawQ16 > 0 && scale256 < 20) {
		scale256 = 20;				/* ~8% minimum readable floor */
	}
	uint32_t alpha;
	if (rawQ16 == 0) {
		alpha = 255;	/* True AMOLED 0-nit black (0xff000000) on lock/sleep */
		fMillinits = 0;
		fRawLevel = 0;
	} else {
		alpha = scale256 >= 256 ? 0 : (256u - scale256);
		if (alpha > 236) {
			alpha = 236;
		}
		fMillinits = (uint32_t)((clamped * 1000ULL) >> 16);
		if (fMillinits < 2000) {
			fMillinits = 2000;
		}
		fRawLevel = (uint32_t)(6u + ((uint64_t)scale256 * 2041ULL) / 256ULL);
		if (fRawLevel > 2047) {
			fRawLevel = 2047;
		}
	}
	uint32_t prev = sweet_backlight_alpha;
	sweet_backlight_alpha = alpha;
	setProperty("brightness-nits", (uint64_t)rawQ16, 32);
	publishDisplayParams();
	if (fLogCount < 8) {
		fLogCount++;
		IOLog("SWEET BL: nits_q16=%u (%u mNits) -> sRGB %u/256 dim_alpha=%u\n",
		    rawQ16, fMillinits, scale256, alpha);
	}
	if (alpha != prev && gMainFB != NULL) {
		gMainFB->refreshBrightness();
	}
}

bool
AppleARMBacklight::start(IOService *provider)
{
	if (!IOService::start(provider)) {
		return false;
	}
	fLock = IOLockAlloc();
	if (fLock == NULL) {
		return false;
	}
	fMillinits = 625000;
	fRawLevel = 2047;
	fLogCount = 0;
	sweet_backlight_alpha = 0;
	setProperty("backlight-control", kOSBooleanTrue);
	setProperty("BuiltIn", kOSBooleanTrue);
	setProperty("brightness-nits", (uint64_t)(625ULL * 65536ULL), 32);
	publishDisplayParams();
	gMainBacklight = this;
	registerService();
	IOLog("SWEET BL: AppleARMBacklight registered on /backlight (max 625 nits)\n");
	return true;
}

static bool
sweet_extract_u32(OSObject *obj, uint32_t *out)
{
	OSNumber *num = OSDynamicCast(OSNumber, obj);
	if (num != NULL) {
		*out = num->unsigned32BitValue();
		return true;
	}
	OSDictionary *d = OSDynamicCast(OSDictionary, obj);
	if (d != NULL) {
		OSNumber *v = OSDynamicCast(OSNumber, d->getObject("value"));
		if (v != NULL) {
			*out = v->unsigned32BitValue();
			return true;
		}
	}
	return false;
}

IOReturn
AppleARMBacklight::setProperties(OSObject *properties)
{
	OSDictionary *dict = OSDynamicCast(OSDictionary, properties);
	if (dict == NULL) {
		return kIOReturnBadArgument;
	}
	IOLockLock(fLock);
	uint32_t v = 0;
	if (sweet_extract_u32(dict->getObject("brightness-nits"), &v)) {
		applyNitsQ16(v);
	} else if (sweet_extract_u32(dict->getObject("BrightnessMilliNits"), &v)) {
		applyNitsQ16((uint32_t)(((uint64_t)v << 16) / 1000ULL));
	} else if (sweet_extract_u32(dict->getObject("brightness"), &v)) {
		uint32_t lvl = v > 2047 ? 2047 : v;
		uint64_t lin = ((uint64_t)lvl * (uint64_t)lvl * 625ULL * 65536ULL) / (2047ULL * 2047ULL);
		applyNitsQ16((uint32_t)lin);
	} else {
		OSDictionary *dp = OSDynamicCast(OSDictionary, dict->getObject("IODisplayParameters"));
		if (dp != NULL) {
			if (sweet_extract_u32(dp->getObject("BrightnessMilliNits"), &v)) {
				applyNitsQ16((uint32_t)(((uint64_t)v << 16) / 1000ULL));
			} else if (sweet_extract_u32(dp->getObject("brightness"), &v)) {
				uint32_t lvl = v > 2047 ? 2047 : v;
				uint64_t lin = ((uint64_t)lvl * (uint64_t)lvl * 625ULL * 65536ULL) / (2047ULL * 2047ULL);
				applyNitsQ16((uint32_t)lin);
			}
		}
	}
	IOLockUnlock(fLock);
	return kIOReturnSuccess;
}
void
AppleARMBacklight::fillDiag(struct sweet_diag_display *out)
{
	IOLockLock(fLock);
	out->backlight_registered = true;
	out->millinits = fMillinits;
	out->raw_level = fRawLevel;
	out->dim_alpha = sweet_backlight_alpha;
	IOLockUnlock(fLock);
}

void
AppleARMBacklight::setPercent(uint32_t pct)
{
	if (pct > 100) {
		pct = 100;
	}
	uint64_t lin = ((uint64_t)pct * (uint64_t)pct * 625ULL * 65536ULL) / 10000ULL;
	IOLockLock(fLock);
	applyNitsQ16((uint32_t)lin);
	IOLockUnlock(fLock);
}

void
AppleCLCD::fillDiag(struct sweet_diag_display *out)
{
	uint64_t now = mach_absolute_time();
	uint64_t one_sec_abs = 0;
	nanoseconds_to_absolutetime(1000000000ULL, &one_sec_abs);

	IOLockLock(fLock);
	out->registered = true;
	out->power_on = !fPowerOff;
	out->direct_present = fDirectPresent;
	out->force_cpu = fForceCPU;
	out->gpu_ever = fGPU;
	out->last_present_gpu = fLastPresentGPU;
	out->panel_pa = fPhys;
	out->panel_w = fWidth;
	out->panel_h = fHeight;
	out->panel_stride = fRowBytes;
	out->logical_w = fLogicalW;
	out->logical_h = fLogicalH;
	out->fit_x = sweet_display_fit_x;
	out->fit_y = sweet_display_fit_y;
	out->fit_w = sweet_display_fit_w;
	out->fit_h = sweet_display_fit_h;
	out->corner_radius = fCornerRadius;
	out->corner_ext = fCornerExt;
	out->vsync_hz = fFlushTicks ? (uint32_t)(60u / fFlushTicks) : 60u;
	out->vsync_count = fVsyncCount;
	out->swaps_total = sweet_fb_swap_count;
	out->presents_total = fTotalPresents;
	out->gpu_presents = fGpuPresents;
	out->cpu_presents = fCpuPresents;
	out->fps_5s_x10 = fLast5sFpsX10;
	out->last_5s_swaps = fLast5sSwaps;
	out->last_5s_presents = fLast5sPresents;
	out->avg_present_us = fLast5sAvgUs;
	out->clients_count = fClients != NULL ? fClients->getCount() : 0;
	out->last_surf_id = fLastSurfId;
	out->last_surf_w = fLastSurfW;
	out->last_surf_h = fLastSurfH;
	out->last_surf_bpr = fLastSurfBpr;
	out->last_surf_fmt = fLastSurfFmt;
	out->last_layer_mask = fLastLayerMask;
	if (fHasSwap && now >= fLastSwapAbs) {
		uint64_t age_ns = 0;
		absolutetime_to_nanoseconds(now - fLastSwapAbs, &age_ns);
		out->last_swap_age_ms = age_ns / 1000000ULL;
	}
	uint32_t count_1s = 0;
	uint32_t lim = fSwapRingIdx < 128u ? fSwapRingIdx : 128u;
	for (uint32_t i = 0; i < lim; i++) {
		uint64_t ts = fSwapRingAbs[i];
		if (ts != 0 && now >= ts && (now - ts) <= one_sec_abs) {
			count_1s++;
		}
	}
	out->fps_1s_x10 = count_1s * 10u;
	out->gpu_fallback_mask = sweet_fb_gpu_why_logged;
	out->gpu_fallback_count = sweet_fb_gpu_fallback_count;
	strlcpy(out->last_fallback_reason, sweet_fb_last_fallback, sizeof(out->last_fallback_reason));
	out->dim_alpha = sweet_backlight_alpha;
	IOLockUnlock(fLock);
}

int
AppleCLCD::setPresentMode(const char *mode)
{
	if (mode == NULL) {
		return -1;
	}
	IOLockLock(fLock);
	if (!strncmp(mode, "direct", 6)) {
		fDirectPresent = true;
		fForceCPU = false;
	} else if (!strncmp(mode, "vsync", 5)) {
		fDirectPresent = false;
		fForceCPU = false;
	} else if (!strncmp(mode, "cpu", 3)) {
		fForceCPU = true;
	} else if (!strncmp(mode, "gpu", 3)) {
		fForceCPU = false;
	} else {
		IOLockUnlock(fLock);
		return -1;
	}
	if (fHasSwap && !fPowerOff) {
		memcpy(fPending, fLastRec, SWEET_FB_SWAP_REC_SIZE);
		fDirty = true;
	}
	IOLockUnlock(fLock);
	return 0;
}

extern "C" void
sweet_fb_diag_snapshot(struct sweet_diag_display *out)
{
	if (out == NULL) {
		return;
	}
	if (gMainFB != NULL) {
		gMainFB->fillDiag(out);
	}
	if (gMainBacklight != NULL) {
		gMainBacklight->fillDiag(out);
	}
}

extern "C" int
sweet_fb_set_mode(const char *mode)
{
	return gMainFB != NULL ? gMainFB->setPresentMode(mode) : -1;
}

extern "C" int
sweet_backlight_set_pct(uint32_t pct)
{
	if (gMainBacklight == NULL) {
		return -1;
	}
	gMainBacklight->setPercent(pct);
	return 0;
}

extern "C" bool
sweet_fb_is_blanked(void)
{
	return (gMainFB != NULL && gMainFB->fPowerOff) || sweet_backlight_alpha >= 255u;
}
#endif /* SWEET */
