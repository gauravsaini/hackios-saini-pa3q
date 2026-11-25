/*
 * File server for the running iOS root, over USB Ethernet: TCP
 * 192.168.7.2:2223 (on the Mac: 127.0.0.1:2223 through FlameBridge,
 * tools/flame-files.py). One request per connection, a header line then
 * data:
 *
 *   PUT <path> <mode-octal> <size>\n<size bytes>  -> "OK <size>\n"  (root:wheel)
 *   GET <path>\n                                  -> "OK <size>\n<bytes>"
 *   READ <path> <offset> <len>\n                  -> "OK <len>\n<bytes>"  (decimal; for
 *                                                    devices, e.g. /dev/pmem at a PA)
 *   MKDIR <path> <mode-octal>\n                   -> "OK\n"
 *   LINK <target> <path>\n                        -> "OK\n"  (symlink)
 *   RM <path>\n                                   -> "OK\n"
 *   CHMOD <path> <mode-octal>\n                   -> "OK\n"
 *
 * Errors: "ERR <errno>\n". Paths have no spaces. Started with the USB
 * gadget (sweet_usb.c) when the interface comes up.
 */
#if defined(ARM64_BOARD_CONFIG_SWEET)
#include <sys/param.h>
#include <sys/systm.h>
#include <sys/errno.h>
#include <sys/fcntl.h>
#include <sys/vnode.h>
#include <sys/vnode_internal.h>
#include <sys/kernel.h>
#include <sys/kauth.h>
#include <sys/kpi_socket.h>
#include <sys/socket.h>
#include <sys/uio.h>
#include <netinet/in.h>
#include <kern/kalloc.h>
#include <kern/thread.h>
#include <kern/sched_prim.h>
#include <libkern/libkern.h>
#include <sweet_diag.h>

extern uint32_t sweet_log_copy(uint64_t *pos, char *out, uint32_t max);
extern uint64_t sweet_log_position(void);
extern void sweet_usb_run_cmd(const char *cmd, size_t len, bool from_udp);
struct sync_args;
extern int sync(proc_t p, struct sync_args *uap, int32_t *retval);

extern int sweet_vfs_mkdir(const char *path, int mode);
extern int sweet_vfs_symlink(const char *target, const char *link);
extern int sweet_vfs_unlink(const char *path);
extern kern_return_t thread_terminate(thread_t);
void sweet_files_start(void);

#define SF_BUF  (64 * 1024)

static char *sf_buf;
static int sf_chan;

static void
sf_sleep_ms(int ms)
{
	(void)tsleep(&sf_chan, PZERO, "sweetfiles", MAX(1, ms * hz / 1000));
}

static unsigned long long
sf_dec(const char *p)
{
	unsigned long long v = 0;
	while (*p == ' ') {
		p++;
	}
	while (*p >= '0' && *p <= '9') {
		v = v * 10 + (unsigned)(*p++ - '0');
	}
	return v;
}

static int
sf_recv(socket_t so, void *buf, size_t len, size_t *got, int flags)
{
	struct iovec iov = { .iov_base = buf, .iov_len = len };
	struct msghdr msg = { .msg_iov = &iov, .msg_iovlen = 1 };
	return sock_receive(so, &msg, flags, got);
}

static int
sf_recv_all(socket_t so, void *buf, size_t len)
{
	size_t off = 0;
	while (off < len) {
		size_t got = 0;
		int err = sf_recv(so, (char *)buf + off, len - off, &got, MSG_WAITALL);
		if (err) {
			return err;
		}
		if (got == 0) {
			return ECONNRESET;
		}
		off += got;
	}
	return 0;
}

static int
sf_send(socket_t so, const void *buf, size_t len)
{
	size_t off = 0;
	while (off < len) {
		struct iovec iov = { .iov_base = (char *)buf + off, .iov_len = len - off };
		struct msghdr msg = { .msg_iov = &iov, .msg_iovlen = 1 };
		size_t sent = 0;
		int err = sock_send(so, &msg, 0, &sent);
		if (err) {
			return err;
		}
		off += sent;
	}
	return 0;
}

static void
sf_reply(socket_t so, int err, uint64_t n, bool with_n)
{
	char line[48];
	int len = err ? snprintf(line, sizeof(line), "ERR %d\n", err) :
	    with_n ? snprintf(line, sizeof(line), "OK %llu\n", n) : snprintf(line, sizeof(line), "OK\n");
	(void)sf_send(so, line, (size_t)len);
}

/* Header line: up to '\n', read byte by byte so data after it stays queued. */
static int
sf_line(socket_t so, char *line, size_t max)
{
	size_t n = 0;
	while (n + 1 < max) {
		size_t got = 0;
		int err = sf_recv(so, line + n, 1, &got, MSG_WAITALL);
		if (err || got == 0) {
			return err ? err : ECONNRESET;
		}
		if (line[n] == '\n') {
			break;
		}
		n++;
	}
	line[n] = 0;
	return 0;
}

static int
sf_setattr(const char *path, int mode, bool owner)
{
	vfs_context_t ctx = vfs_context_kernel();
	vnode_t vp = NULLVP;
	int err = vnode_lookup(path, 0, &vp, ctx);
	if (err) {
		return err;
	}
	struct vnode_attr va;
	VATTR_INIT(&va);
	VATTR_SET(&va, va_mode, mode & 07777);
	if (owner) {
		VATTR_SET(&va, va_uid, 0);
		VATTR_SET(&va, va_gid, 0);
	}
	err = vnode_setattr(vp, &va, ctx);
	vnode_put(vp);
	return err;
}

static int
sf_put(socket_t so, const char *path, int mode, uint64_t size)
{
	vfs_context_t ctx = vfs_context_kernel();
	vnode_t vp = NULLVP;
	int err = vnode_open(path, O_CREAT | O_TRUNC | FWRITE, mode & 07777, 0, &vp, ctx);
	if (!err) {
		/* O_TRUNC through vnode_open does not shorten an existing file here: a smaller file kept the old tail */
		err = vnode_setsize(vp, 0, 0, ctx);
	}
	uint64_t off = 0;
	while (off < size) {
		size_t chunk = (size_t)MIN((uint64_t)SF_BUF, size - off);
		int rerr = sf_recv_all(so, sf_buf, chunk);
		if (rerr) {
			err = err ? err : rerr;
			break;
		}
		if (!err) {
			int resid = 0;
			err = vn_rdwr(UIO_WRITE, vp, sf_buf, (int)chunk, (off_t)off, UIO_SYSSPACE, IO_UNIT,
			    vfs_context_ucred(ctx), &resid, vfs_context_proc(ctx));
			if (!err && resid) {
				err = EIO;
			}
		}
		off += chunk;
	}
	if (vp != NULLVP) {
		vnode_close(vp, FWRITE, ctx);
	}
	if (!err) {
		err = sf_setattr(path, mode, true);
	}
	return err;
}

static int
sf_get(socket_t so, const char *path)
{
	vfs_context_t ctx = vfs_context_kernel();
	vnode_t vp = NULLVP;
	off_t size = 0;
	int err = vnode_open(path, FREAD, 0, 0, &vp, ctx);
	if (!err) {
		err = vnode_size(vp, &size, ctx);
	}
	if (err) {
		if (vp != NULLVP) {
			vnode_close(vp, FREAD, ctx);
		}
		sf_reply(so, err, 0, false);
		return err;
	}
	sf_reply(so, 0, (uint64_t)size, true);
	for (off_t off = 0; off < size && !err;) {
		int chunk = (int)MIN((off_t)SF_BUF, size - off), resid = 0;
		err = vn_rdwr(UIO_READ, vp, sf_buf, chunk, off, UIO_SYSSPACE, IO_UNIT,
		    vfs_context_ucred(ctx), &resid, vfs_context_proc(ctx));
		if (!err) {
			err = sf_send(so, sf_buf, (size_t)(chunk - resid));
		}
		off += chunk;
	}
	vnode_close(vp, FREAD, ctx);
	return err;
}

/* Range read: works on character devices (vnode_size is 0 there). */
static int
sf_read(socket_t so, const char *path, uint64_t off, uint64_t len)
{
	vfs_context_t ctx = vfs_context_kernel();
	vnode_t vp = NULLVP;
	int err = vnode_open(path, FREAD, 0, 0, &vp, ctx);
	if (err) {
		sf_reply(so, err, 0, false);
		return err;
	}
	/* Read the first chunk before replying, so a bad offset gives ERR. */
	int chunk = (int)MIN((uint64_t)SF_BUF, len), resid = 0;
	err = vn_rdwr(UIO_READ, vp, sf_buf, chunk, (off_t)off, UIO_SYSSPACE, IO_UNIT,
	    vfs_context_ucred(ctx), &resid, vfs_context_proc(ctx));
	if (err || resid) {
		vnode_close(vp, FREAD, ctx);
		sf_reply(so, err ? err : EIO, 0, false);
		return err ? err : EIO;
	}
	sf_reply(so, 0, len, true);
	for (uint64_t done = 0;;) {
		err = sf_send(so, sf_buf, (size_t)chunk);
		done += (uint64_t)chunk;
		if (err || done >= len) {
			break;
		}
		chunk = (int)MIN((uint64_t)SF_BUF, len - done);
		err = vn_rdwr(UIO_READ, vp, sf_buf, chunk, (off_t)(off + done), UIO_SYSSPACE, IO_UNIT,
		    vfs_context_ucred(ctx), &resid, vfs_context_proc(ctx));
		if (err || resid) {
			err = err ? err : EIO;
			break;          /* short stream: the client sees a closed socket */
		}
	}
	vnode_close(vp, FREAD, ctx);
	return err;
}

#define SF_DIAG_CAP     32768u
#define SF_KLOG_MAX     262144u

static void
sf_diag(socket_t so)
{
	char *buf = kalloc_data(SF_DIAG_CAP, Z_WAITOK);
	if (buf == NULL) {
		sf_reply(so, ENOMEM, 0, false);
		return;
	}
	size_t len = sweet_diag_format_json(buf, SF_DIAG_CAP);
	sf_reply(so, 0, (uint64_t)len, true);
	if (len > 0) {
		(void)sf_send(so, buf, len);
	}
	kfree_data(buf, SF_DIAG_CAP);
}

static void
sf_klog(socket_t so, uint64_t pos, uint64_t max_len)
{
	if (max_len == 0 || max_len > SF_KLOG_MAX) {
		max_len = SF_KLOG_MAX;
	}
	uint64_t log_total = sweet_log_position();
	if (pos >= log_total) {
		char hdr[64];
		int hlen = snprintf(hdr, sizeof(hdr), "OK %llu 0\n", (unsigned long long)log_total);
		(void)sf_send(so, hdr, (size_t)hlen);
		return;
	}
	uint32_t cap = (uint32_t)max_len;
	char *buf = kalloc_data(cap, Z_WAITOK);
	if (buf == NULL) {
		sf_reply(so, ENOMEM, 0, false);
		return;
	}
	uint64_t cursor = pos;
	uint32_t got = sweet_log_copy(&cursor, buf, cap);
	char hdr[64];
	int hlen = snprintf(hdr, sizeof(hdr), "OK %llu %u\n", (unsigned long long)cursor, got);
	if (sf_send(so, hdr, (size_t)hlen) == 0 && got > 0) {
		(void)sf_send(so, buf, got);
	}
	kfree_data(buf, cap);
}

static void
sf_cmd(socket_t so, const char *cmd)
{
	while (*cmd == ' ') {
		cmd++;
	}
	size_t clen = strlen(cmd);
	if (clen == 0) {
		sf_reply(so, EINVAL, 0, false);
		return;
	}
	if (strncmp(cmd, "reboot", 6) == 0 && (cmd[6] == '\0' || cmd[6] == ' ')) {
		int32_t rv = 0;
		(void)sync(kernproc, NULL, &rv);
		const char *msg = "SWEET CMD: synced; rebooting via PSCI SYSTEM_RESET\n";
		size_t mlen = strlen(msg);
		sf_reply(so, 0, (uint64_t)mlen, true);
		(void)sf_send(so, msg, mlen);
		(void)sock_shutdown(so, SHUT_WR);
		sf_sleep_ms(800);
		printf("SWEET CMD: rebooting (PSCI SYSTEM_RESET)\n");
		sf_sleep_ms(300);
		register uint64_t x0 __asm__("x0") = 0x84000009ULL;
		__asm__ volatile ("smc #0" : "+r"(x0) : : "x1", "x2", "x3", "memory");
		return;
	}
	uint64_t p0 = sweet_log_position();
	sweet_usb_run_cmd(cmd, clen, false);
	uint32_t cap = 16384u;
	char *out = kalloc_data(cap, Z_WAITOK);
	if (out == NULL) {
		sf_reply(so, ENOMEM, 0, false);
		return;
	}
	uint32_t got = sweet_log_copy(&p0, out, cap);
	sf_reply(so, 0, (uint64_t)got, true);
	if (got > 0) {
		(void)sf_send(so, out, got);
	}
	kfree_data(out, cap);
}

static void
sf_handle(socket_t so)
{
	static char line[1100];
	char a[512], b[512];
	unsigned long long n = 0;
	int err = sf_line(so, line, sizeof(line));
	if (err) {
		return;
	}
	a[0] = b[0] = 0;
	if (!strcmp(line, "DIAG")) {
		sf_diag(so);
		return;
	}
	if (!strncmp(line, "KLOG", 4) && (line[4] == '\0' || line[4] == ' ')) {
		char *p = line + 4;
		unsigned long long off = 0, mx = 65536ULL;
		if (*p == ' ') {
			off = strtoul(p + 1, &p, 10);
			mx = sf_dec(p);
		}
		sf_klog(so, (uint64_t)off, (uint64_t)mx);
		return;
	}
	if (!strncmp(line, "CMD ", 4)) {
		sf_cmd(so, line + 4);
		return;
	}
	if (!strncmp(line, "PUT ", 4)) {
		unsigned mode = 0644;
		char *p = line + 4, *sp = strchr(p, ' ');
		if (!sp || (size_t)(sp - p) >= sizeof(a)) {
			sf_reply(so, EINVAL, 0, false);
			return;
		}
		memcpy(a, p, (size_t)(sp - p));
		a[sp - p] = 0;
		mode = (unsigned)strtoul(sp + 1, &p, 8);
		n = sf_dec(p);
		err = sf_put(so, a, (int)mode, n);
		printf("SWEET FILES: PUT %s %o %llu -> %d\n", a, mode, n, err);
		sf_reply(so, err, n, true);
		return;
	}
	if (!strncmp(line, "GET ", 4)) {
		err = sf_get(so, line + 4);
		printf("SWEET FILES: GET %s -> %d\n", line + 4, err);
		return;
	}
	if (!strncmp(line, "READ ", 5)) {
		char *p = line + 5, *sp = strchr(p, ' ');
		if (!sp || (size_t)(sp - p) >= sizeof(a)) {
			sf_reply(so, EINVAL, 0, false);
			return;
		}
		memcpy(a, p, (size_t)(sp - p));
		a[sp - p] = 0;
		unsigned long long off = strtoul(sp + 1, &p, 10);   /* 64-bit long */
		n = sf_dec(p);
		err = sf_read(so, a, off, n);
		printf("SWEET FILES: READ %s %llu %llu -> %d\n", a, off, n, err);
		return;
	}
	char *sp = strchr(line, ' ');
	if (!sp) {
		sf_reply(so, EINVAL, 0, false);
		return;
	}
	*sp = 0;
	char *arg1 = sp + 1, *arg2 = strchr(arg1, ' ');
	if (arg2) {
		*arg2++ = 0;
	}
	if (!strcmp(line, "MKDIR")) {
		err = sweet_vfs_mkdir(arg1, arg2 ? (int)strtoul(arg2, NULL, 8) : 0755);
		if (err == EEXIST) {
			err = 0;
		}
	} else if (!strcmp(line, "LINK") && arg2) {
		err = sweet_vfs_symlink(arg1, arg2);
	} else if (!strcmp(line, "RM")) {
		err = sweet_vfs_unlink(arg1);
	} else if (!strcmp(line, "CHMOD") && arg2) {
		err = sf_setattr(arg1, (int)strtoul(arg2, NULL, 8), false);
	} else {
		err = EINVAL;
	}
	printf("SWEET FILES: %s %s %s -> %d\n", line, arg1, arg2 ? arg2 : "", err);
	sf_reply(so, err, 0, false);
}

static void
sf_thread(void *arg __unused, wait_result_t wr __unused)
{
	socket_t ls = NULL;
	struct sockaddr_in me;
	int one = 1;

	sf_buf = kalloc_data(SF_BUF, Z_WAITOK);
	for (;;) {
		if (sock_socket(PF_INET, SOCK_STREAM, IPPROTO_TCP, NULL, NULL, &ls) == 0) {
			(void)sock_setsockopt(ls, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
			bzero(&me, sizeof(me));
			me.sin_len = sizeof(me);
			me.sin_family = AF_INET;
			me.sin_port = htons(2223);
			me.sin_addr.s_addr = htonl(INADDR_ANY);
			if (sock_bind(ls, (struct sockaddr *)&me) == 0 && sock_listen(ls, 4) == 0) {
				break;
			}
			sock_close(ls);
		}
		ls = NULL;
		sf_sleep_ms(1000);
	}
	printf("SWEET FILES: listening on tcp 2223\n");
	for (;;) {
		socket_t c = NULL;
		if (sock_accept(ls, NULL, 0, 0, NULL, NULL, &c) != 0 || c == NULL) {
			sf_sleep_ms(100);
			continue;
		}
		sf_handle(c);
		sock_close(c);
	}
}

void
sweet_files_start(void)
{
	static uint32_t sf_started;
	if (__atomic_exchange_n(&sf_started, 1u, __ATOMIC_ACQ_REL) != 0u) {
		return;
	}
	thread_t thread;
	if (kernel_thread_start(sf_thread, NULL, &thread) == KERN_SUCCESS) {
		thread_deallocate(thread);
	}
}
#endif /* ARM64_BOARD_CONFIG_SWEET */
