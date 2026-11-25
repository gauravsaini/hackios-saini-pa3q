/*
 * /dev/hakios-audio: non-blocking 48 kHz 16-bit stereo PCM audio sink and
 * volume ioctl endpoint for HakiosAudio.driver (CoreAudio HAL plug-in).
 *
 * Accepts real-time mixed audio writes from mediaserverd without blocking so
 * CoreAudio, AVFoundation, and AVPlayer run with a steady 48 kHz clock even
 * before ADSP/speaker amplifier playback is wired up, and logs non-silent
 * playback stretches for bring-up verification.
 *
 * Boot-args:
 *   rmxaudio=0   disable /dev/hakios-audio (default 1)
 */
#if defined(ARM64_BOARD_CONFIG_SWEET)
#include <sys/param.h>
#include <sys/systm.h>
#include <sys/conf.h>
#include <sys/errno.h>
#include <sys/ioccom.h>
#include <sys/proc.h>
#include <sys/sysctl.h>
#include <sys/uio.h>
#include <miscfs/devfs/devfs.h>
#include <kern/clock.h>
#include <kern/locks.h>
#include <kern/thread_call.h>
#include <pexpert/pexpert.h>
#include <libkern/libkern.h>
#include <sweet_diag.h>

void rmx1931_audio_init(void);

#define HAKIOS_AUDIO_RATE       48000u
#define HAKIOS_AUDIO_CHANNELS   2u
#define HAKIOS_AUDIO_FRAME      4u      /* bytes: 2x int16_t */
#define AUDIO_CHUNK_FRAMES      1024u
#define AUDIO_QUIET_MS          500u
#define AUDIO_SILENCE           8u

struct hakios_audio_volume {
	uint32_t below;         /* eighths of a dB below max */
	uint32_t muted;
};
#define HAKIOS_AUDIO_SET_VOLUME _IOW('r', 1, struct hakios_audio_volume)

static LCK_GRP_DECLARE(rmx_audio_grp, "rmx-audio");
static LCK_MTX_DECLARE(rmx_audio_lock, &rmx_audio_grp);

static uint64_t stretch_last;
static uint64_t stretch_frames, stretch_sound;
static uint64_t total_frames_ever, total_sound_ever;
static uint32_t stretch_peak, last_peak_pct;
static bool     audio_dev_ready;
static thread_call_t audio_report_call;
static bool audio_report_armed;
static int sys_audio_vol_below = 0;
static int sys_audio_muted = 0;

SYSCTL_DECL(_kern_rmx1931);
SYSCTL_INT(_kern_rmx1931, OID_AUTO, audio_volume_below_eighth_db, CTLFLAG_RD | CTLFLAG_LOCKED,
    &sys_audio_vol_below, 0, "Speaker volume attenuation in 1/8 dB steps");
SYSCTL_INT(_kern_rmx1931, OID_AUTO, audio_muted, CTLFLAG_RD | CTLFLAG_LOCKED,
    &sys_audio_muted, 0, "Speaker muted flag from CoreAudio HAL");

static void
rmx_audio_report(__unused thread_call_param_t p0, __unused thread_call_param_t p1)
{
	uint64_t frames, sound, deadline, since = 0;
	uint32_t peak;

	lck_mtx_lock(&rmx_audio_lock);
	absolutetime_to_nanoseconds(mach_absolute_time() - stretch_last, &since);
	if (since < (uint64_t)AUDIO_QUIET_MS * NSEC_PER_MSEC) {
		clock_interval_to_deadline(2u * AUDIO_QUIET_MS, NSEC_PER_MSEC, &deadline);
		thread_call_enter_delayed(audio_report_call, deadline);
		lck_mtx_unlock(&rmx_audio_lock);
		return;
	}
	frames = stretch_frames;
	sound = stretch_sound;
	peak = stretch_peak;
	stretch_frames = stretch_sound = 0;
	stretch_peak = 0;
	audio_report_armed = false;
	lck_mtx_unlock(&rmx_audio_lock);

	printf("RMX AUDIO: %llu.%02llus written, %llu.%02llus non-silent, peak %u%% (vol -%d.%ddB mute=%d)\n",
	    (unsigned long long)(frames / HAKIOS_AUDIO_RATE),
	    (unsigned long long)((frames % HAKIOS_AUDIO_RATE) * 100u / HAKIOS_AUDIO_RATE),
	    (unsigned long long)(sound / HAKIOS_AUDIO_RATE),
	    (unsigned long long)((sound % HAKIOS_AUDIO_RATE) * 100u / HAKIOS_AUDIO_RATE),
	    peak * 100u / 32768u, sys_audio_vol_below / 8, (sys_audio_vol_below % 8) * 10 / 8,
	    sys_audio_muted);
}

static int
rmx_audio_open(__unused dev_t dev, __unused int flags, __unused int devtype, __unused struct proc *p)
{
	return 0;
}

static int
rmx_audio_write(__unused dev_t dev, struct uio *uio, __unused int ioflag)
{
	int16_t buf[AUDIO_CHUNK_FRAMES * HAKIOS_AUDIO_CHANNELS];
	int err = 0;

	while (uio_resid(uio) >= (user_ssize_t)HAKIOS_AUDIO_FRAME) {
		user_ssize_t bytes = uio_resid(uio);
		if (bytes > (user_ssize_t)sizeof(buf)) {
			bytes = (user_ssize_t)sizeof(buf);
		}
		bytes -= bytes % (user_ssize_t)HAKIOS_AUDIO_FRAME;
		err = uiomove((caddr_t)buf, (int)bytes, uio);
		if (err) {
			break;
		}
		uint32_t count = (uint32_t)(bytes / (user_ssize_t)HAKIOS_AUDIO_FRAME);
		uint32_t peak = 0;
		for (uint32_t i = 0; i < count * HAKIOS_AUDIO_CHANNELS; ++i) {
			uint32_t v = buf[i] < 0 ? (uint32_t)(-(int32_t)buf[i]) : (uint32_t)buf[i];
			if (v > peak) {
				peak = v;
			}
		}
		uint64_t deadline;
		lck_mtx_lock(&rmx_audio_lock);
		stretch_last = mach_absolute_time();
		stretch_frames += count;
		total_frames_ever += count;
		if (peak > AUDIO_SILENCE) {
			stretch_sound += count;
			total_sound_ever += count;
		}
		if (peak > stretch_peak) {
			stretch_peak = peak;
		}
		last_peak_pct = (peak * 100u) / 32768u;
		if (!audio_report_armed && audio_report_call != NULL) {
			audio_report_armed = true;
			clock_interval_to_deadline(2u * AUDIO_QUIET_MS, NSEC_PER_MSEC, &deadline);
			thread_call_enter_delayed(audio_report_call, deadline);
		}
		lck_mtx_unlock(&rmx_audio_lock);
	}
	if (!err && uio_resid(uio) > 0) {
		uio_setresid(uio, 0);
	}
	return err;
}

static int
rmx_audio_ioctl(__unused dev_t dev, u_long cmd, caddr_t data, __unused int flag, __unused struct proc *p)
{
	if (cmd == HAKIOS_AUDIO_SET_VOLUME) {
		struct hakios_audio_volume v;
		memcpy(&v, data, sizeof(v));
		sys_audio_vol_below = (int)v.below;
		sys_audio_muted = v.muted ? 1 : 0;
		return 0;
	}
	return ENOTTY;
}

static const struct cdevsw rmx_audio_cdevsw = {
	.d_open       = rmx_audio_open,
	.d_close      = rmx_audio_open,
	.d_read       = eno_rdwrt,
	.d_write      = rmx_audio_write,
	.d_ioctl      = rmx_audio_ioctl,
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

void
rmx1931_audio_init(void)
{
	uint32_t on = 1;
	(void)PE_parse_boot_argn("rmxaudio", &on, sizeof(on));
	if (!on) {
		printf("RMX AUDIO: disabled (rmxaudio=0)\n");
		return;
	}
	int major = cdevsw_add(-1, &rmx_audio_cdevsw);
	if (major < 0 || devfs_make_node(makedev(major, 0), DEVFS_CHAR, UID_ROOT,
	    GID_WHEEL, 0666, "hakios-audio") == NULL) {
		printf("RMX AUDIO: failed to create /dev/hakios-audio\n");
		return;
	}
	audio_report_call = thread_call_allocate(rmx_audio_report, NULL);
	audio_dev_ready = true;
	printf("RMX AUDIO: /dev/hakios-audio ready (48 kHz stereo sink)\n");
}

void
rmx1931_audio_diag_snapshot(struct sweet_diag_peripherals *out)
{
	if (out == NULL) {
		return;
	}
	uint64_t since_ns = 0;
	lck_mtx_lock(&rmx_audio_lock);
	if (stretch_last != 0) {
		absolutetime_to_nanoseconds(mach_absolute_time() - stretch_last, &since_ns);
	}
	out->audio_ready = audio_dev_ready;
	out->audio_active = (stretch_last != 0 && since_ns < (uint64_t)AUDIO_QUIET_MS * NSEC_PER_MSEC);
	out->audio_muted = (sys_audio_muted != 0);
	out->audio_frames_total = total_frames_ever;
	out->audio_frames_sound = total_sound_ever;
	out->audio_peak_pct = last_peak_pct;
	out->audio_vol_eighth_db = sys_audio_vol_below;
	lck_mtx_unlock(&rmx_audio_lock);
}
#endif /* ARM64_BOARD_CONFIG_SWEET */
