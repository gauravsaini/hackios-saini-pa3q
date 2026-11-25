/*
 * Built-in AMFI interface for SWEET.
 *
 * On Apple platforms AppleMobileFileIntegrity registers this interface and
 * provides entitlements through the closed CoreEntitlements library. SWEET
 * has neither, and code signing reaches it on every exec (ubc_cs_blob_add).
 *
 * Entitlements: when a code signature is added, its XML entitlements blob
 * (already checked against the code directory) is parsed into a
 * SweetEntitlements object (iokit/Kernel/arm/SweetEntitlements.cpp), set as
 * the blob's csb_entitlements, and every query is answered from it. DER-only
 * signatures get none. Code signature and page hash validation stay with the
 * kernel. Trust caches remain unavailable (no Image4), so the TrustCache
 * interface is left at version 0.
 *
 * Platform binaries: AMFI marks binaries whose cdhash is in a trust cache
 * as platform binaries from its vnode_check_signature MAC hook. Without
 * trust caches, the SWEET policy below marks every binary on the root
 * filesystem instead (the iOS system binaries are ad-hoc signed and are
 * platform binaries only through the static trust cache).
 *
 * Interfaces no kernel path uses on SWEET (they serve other Apple kexts)
 * panic with a clear message instead of being NULL.
 */
#if defined(ARM64_BOARD_CONFIG_SWEET)
#include <kern/debug.h>
#include <kern/kalloc.h>
#include <kern/locks.h>
#include <kern/startup.h>
#include <kern/task.h>
#include <libkern/amfi/amfi.h>
#include <mach/kern_return.h>
#include <mach/vm_param.h>
#include <sys/codesign.h>
#include <sys/kauth.h>
#include <sys/mount.h>
#include <sys/priv.h>
#include <sys/proc.h>
#include <sys/proc_internal.h>
#include <sys/systm.h>
#include <sys/ubc_internal.h>
#include <sys/vnode.h>
#include <vm/vm_kern_xnu.h>
#include <vm/vm_map_xnu.h>
#include <security/mac_policy.h>
#include <sweet_diag.h>

/* iokit/Kernel/arm/SweetEntitlements.cpp */
void *sweet_entitlements_create(const CS_GenericBlob *blob, size_t blob_len);
void *sweet_entitlements_copy_dict(const void *ent);
bool sweet_entitlements_copy_xml(const void *ent, CS_GenericBlob **out);
bool sweet_entitlements_bool(const void *ent, const char *name);
bool sweet_entitlements_string(const void *ent, const char *name, const char *value);
void *sweet_entitlements_copy_object(const void *ent, const char *name);
unsigned int sweet_entitlements_count(const void *ent);
extern void osobject_release(void *object);

/* boot-arg sweet_amfi_debug=1: log the entitlements attached to each signature. */
static TUNABLE(uint32_t, sweet_amfi_debug, "sweet_amfi_debug", 0);

/* The entitlements object of a process's main binary, or NULL. */
static void *
sweet_proc_entitlements(proc_t proc)
{
	struct cs_blob *blob = csproc_get_blob(proc);
	return blob != NULL ? csblob_os_entitlements_get(blob) : NULL;
}

static void
sweet_amfi_entitlements_invalidate(__unused void *os_entitlements)
{
	/* Queries already require a valid signature (csblob_get_entitlements). */
}

static void *
sweet_amfi_entitlements_as_dict(void *os_entitlements)
{
	return sweet_entitlements_copy_dict(os_entitlements);
}

static CEError_t
sweet_amfi_entitlements_query(__unused void *os_entitlements,
    __unused uint8_t cdhash[CS_CDHASH_LEN], __unused CEQuery_t query,
    __unused size_t query_length)
{
	panic("SWEET AMFI: CoreEntitlements queries are not implemented");
}

static bool
sweet_amfi_entitlements_get_transmuted(__unused void *os_entitlements,
    __unused const CS_GenericBlob **blob)
{
	return false;
}

static bool
sweet_amfi_entitlements_get_xml(void *os_entitlements, CS_GenericBlob **blob)
{
	return sweet_entitlements_copy_xml(os_entitlements, blob);
}

static bool
sweet_amfi_get_legacy_profile_exemptions(__unused const uint8_t **profile,
    __unused size_t *profile_length)
{
	return false;
}

static bool
sweet_amfi_get_udid(__unused const uint8_t **udid, __unused size_t *udid_length)
{
	return false;
}

static void *
sweet_amfi_query_context_to_object(__unused CEQueryContext_t ctx)
{
	panic("SWEET AMFI: CoreEntitlements query contexts are not implemented");
}

static kern_return_t
sweet_amfi_adjust_context(__unused void *os_entitlements,
    __unused struct cs_blob *code_signing_blob, const CEContext_t *ce_ctx)
{
	/* SWEET has no code signing monitor; entitlements are attached via MAC hook. */
	return ce_ctx != NULL ? KERN_NOT_SUPPORTED : KERN_SUCCESS;
}

static bool
sweet_amfi_has_mte_soft_mode(__unused const proc_t proc)
{
	return false;
}

static bool
sweet_amfi_has_mte_blob_false(__unused struct cs_blob *cs_blob)
{
	return false;
}

static kern_return_t
sweet_amfi_adjust_with_monitor(__unused void *os_entitlements,
    __unused const CEQueryContext_t ce_ctx, __unused const void *monitor_sig_obj,
    __unused const char *identity, __unused const uint32_t code_signing_flags)
{
	/* SWEET has no code signing monitor. */
	return KERN_NOT_SUPPORTED;
}

/*
 * Attach the parsed XML entitlements to a code signature being added. This
 * must happen in the vnode_check_signature MAC hook, like AMFI does: later,
 * converting a 4K-page signature to multilevel hashes drops the XML blob.
 * Nothing is granted when the blob is missing, unreadable or does not match
 * its code directory hash.
 */
static void
sweet_amfi_attach_entitlements(struct cs_blob *code_signing_blob)
{
	void *xml = NULL;
	size_t xml_len = 0;

	if (csblob_get_entitlements(code_signing_blob, &xml, &xml_len) != 0) {
		printf("SWEET AMFI: %s: entitlements do not match the code directory, granting none\n",
		    csblob_get_identity(code_signing_blob));
		return;
	}
	if (xml == NULL) {
		return;                 /* no XML entitlements */
	}
	void *ent = sweet_entitlements_create(xml, xml_len);
	if (ent == NULL) {
		printf("SWEET AMFI: %s: unreadable entitlements (%zu bytes), granting none\n",
		    csblob_get_identity(code_signing_blob), xml_len);
		return;
	}
	if (sweet_amfi_debug) {
		/* The test keys only exist in tools/mkinit.py test signatures. */
		printf("SWEET AMFI: %s: %u entitlements (test: bool %d string %d array %d)\n",
		    csblob_get_identity(code_signing_blob), sweet_entitlements_count(ent),
		    sweet_entitlements_bool(ent, "com.apple.private.sweet.test-bool"),
		    sweet_entitlements_string(ent, "com.apple.private.sweet.test-string", "hello"),
		    sweet_entitlements_string(ent, "com.apple.private.sweet.test-array", "two"));
	}
	csblob_os_entitlements_set(code_signing_blob, ent);    /* takes a reference */
	osobject_release(ent);
}

static kern_return_t
sweet_amfi_adjust_without_monitor(__unused void *os_entitlements,
    __unused struct cs_blob *code_signing_blob)
{
	/* Entitlements were attached in sweet_amfi_vnode_check_signature. */
	return KERN_SUCCESS;
}

static kern_return_t
sweet_amfi_query_boolean(const void *os_entitlements, const char *entitlement_name)
{
	return sweet_entitlements_bool(os_entitlements, entitlement_name) ? KERN_SUCCESS : KERN_DENIED;
}

static kern_return_t
sweet_amfi_query_boolean_with_proc(const proc_t proc, const char *entitlement_name)
{
	return sweet_amfi_query_boolean(sweet_proc_entitlements(proc), entitlement_name);
}

static kern_return_t
sweet_amfi_query_string(const void *os_entitlements,
    const char *entitlement_name, const char *entitlement_value)
{
	return sweet_entitlements_string(os_entitlements, entitlement_name, entitlement_value) ?
	       KERN_SUCCESS : KERN_DENIED;
}

static kern_return_t
sweet_amfi_query_string_with_proc(const proc_t proc,
    const char *entitlement_name, const char *entitlement_value)
{
	return sweet_amfi_query_string(sweet_proc_entitlements(proc), entitlement_name,
	           entitlement_value);
}

static kern_return_t
sweet_amfi_copy_object(const void *os_entitlements,
    const char *entitlement_name, void **entitlement_object)
{
	void *obj = sweet_entitlements_copy_object(os_entitlements, entitlement_name);
	if (entitlement_object) {
		*entitlement_object = obj;
	} else if (obj) {
		osobject_release(obj);
	}
	return obj ? KERN_SUCCESS : KERN_NOT_FOUND;
}

static kern_return_t
sweet_amfi_copy_object_with_proc(const proc_t proc,
    const char *entitlement_name, void **entitlement_object)
{
	return sweet_amfi_copy_object(sweet_proc_entitlements(proc), entitlement_name,
	           entitlement_object);
}

static const amfi_t sweet_amfi = {
	.OSEntitlements_invalidate = sweet_amfi_entitlements_invalidate,
	.OSEntitlements_asdict = sweet_amfi_entitlements_as_dict,
	.OSEntitlements_query = sweet_amfi_entitlements_query,
	.OSEntitlements_get_transmuted = sweet_amfi_entitlements_get_transmuted,
	.OSEntitlements_get_xml = sweet_amfi_entitlements_get_xml,
	/* CoreEntitlements is only used by the PMAP_CS code signing monitor. */
	.get_legacy_profile_exemptions = sweet_amfi_get_legacy_profile_exemptions,
	.get_udid = sweet_amfi_get_udid,
	.query_context_to_object = sweet_amfi_query_context_to_object,
	/* .TrustCache stays version 0: trust caches are unavailable without Image4. */
	.OSEntitlements = {
		.version = OSENTITLEMENTS_INTERFACE_VERSION,
		.adjustContext = sweet_amfi_adjust_context,
		.adjustContextWithMonitor = sweet_amfi_adjust_with_monitor,
		.adjustContextWithoutMonitor = sweet_amfi_adjust_without_monitor,
		.queryEntitlementBoolean = sweet_amfi_query_boolean,
		.queryEntitlementBooleanWithProc = sweet_amfi_query_boolean_with_proc,
		.queryEntitlementString = sweet_amfi_query_string,
		.queryEntitlementStringWithProc = sweet_amfi_query_string_with_proc,
		.copyEntitlementAsOSObject = sweet_amfi_copy_object,
		.copyEntitlementAsOSObjectWithProc = sweet_amfi_copy_object_with_proc,
	},
	.has_mte_soft_mode = sweet_amfi_has_mte_soft_mode,
	.has_mte_opt_out = sweet_amfi_has_mte_blob_false,
	.has_mte_inheritance_opt_out = sweet_amfi_has_mte_blob_false,
	.has_mte_data_tagging_opt_out = sweet_amfi_has_mte_blob_false,
	.has_mte_alias_restriction_opt_in = sweet_amfi_has_mte_blob_false,
};

static const CEKernelAPI_t sweet_ce_v2_api = {
	.version = 1,
};

__startup_func
static void
sweet_amfi_register(void)
{
	amfi_core_entitlements_register(&sweet_ce_v2_api);
	amfi_interface_register(&sweet_amfi);
	printf("SWEET AMFI: built-in interface registered (XML entitlements)\n");
}
STARTUP(EARLY_BOOT, STARTUP_RANK_MIDDLE, sweet_amfi_register);

/*
 * The signature reached this hook validated, so mark it CS_SIGNED like AMFI
 * does: exec copies the flag to the process, and csproc_get_blob() (csops
 * status, cdhash, platform and entitlement queries by process) ignores
 * processes without it. Every signed binary on the root filesystem is a
 * platform binary. New signatures (ubc_cs_blob_add passes its writable copy;
 * revalidation passes the read-only blob itself) get their entitlements here.
 */
static int
sweet_amfi_vnode_check_signature(struct vnode *vp, __unused struct label *label,
    __unused cpu_type_t cpu_type, struct cs_blob *cs_blob,
    unsigned int *cs_flags, __unused unsigned int *signer_type,
    __unused int flags, __unused unsigned int platform,
    __unused char **fatal_failure_desc, __unused size_t *fatal_failure_desc_len)
{
	mount_t mp = vnode_mount(vp);
	*cs_flags |= CS_SIGNED;
	if (mp != NULL && (vfs_flags(mp) & MNT_ROOTFS)) {
		*cs_flags |= CS_PLATFORM_BINARY;
	}
	if (cs_blob != cs_blob->csb_ro_addr && cs_blob->csb_entitlements == NULL) {
		sweet_amfi_attach_entitlements(cs_blob);
	}
	return 0;
}

/*
 * Policy "Sandbox": libsystem_sandbox calls __mac_syscall("Sandbox", op,
 * arg). Without a policy of that name every call fails with ENOPOLICY and
 * launchd reports mach lookups as "error = 159: Sandbox restriction"
 * (backboardd cannot reach mobilegestalt or iohideventsystem; tccd:
 * "profile not found"). SWEET runs without a sandbox: operations succeed
 * (checks allow, profile init is accepted); the few that must return
 * data (container paths, extension tokens) fail with ENOENT. The first
 * use of each operation number is logged.
 */
static uint64_t sweet_sandbox_seen[5];

/*
 * iOS 26 libsystem_sandbox reads results back from user memory, so some
 * operations must write outputs instead of only returning a status:
 *   0x05 extension issue: args[4] is a 0x3ff0-byte token buffer. Write the
 *        token "invalid", which sandbox_extension_consume() accepts without
 *        a syscall. containermanagerd issues a token with every container
 *        path, and ENOENT here failed every container lookup.
 *   0x06 extension consume: args[2] -> int64 handle 0.
 *   0x1c: args[2] -> int64 0 (the caller returns it, -1 on error).
 *   0x43 container expected: args[0], args[1] -> uint64 0 (not expected).
 *        An error aborts every process in _container_init().
 *   0x4d: args[1] -> uint8 0 (the caller does not initialise it).
 */
static int
sweet_sandbox_put(user_addr_t arg, unsigned idx, const void *val, size_t len)
{
	uint64_t ptr = 0;
	if (arg == USER_ADDR_NULL) {
		return EINVAL;
	}
	int error = copyin(arg + idx * sizeof(uint64_t), &ptr, sizeof(ptr));
	if (error || ptr == 0) {
		return error;
	}
	return copyout(val, (user_addr_t)ptr, len);
}

#define SWEET_SANDBOX_CONTAINER_VAR     "CFFIXED_USER_HOME="

static int
sweet_sandbox_container_path(user_addr_t arg)
{
	struct {
		int64_t     pid;
		uint64_t    pidversion;
		user_addr_t buffer;
		user_size_t size;
		uint64_t    check_pidversion;
	} args;
	const size_t prefix_len = sizeof(SWEET_SANDBOX_CONTAINER_VAR) - 1;
	proc_t p;
	task_t task;
	vm_map_t map;
	vm_map_copy_t copy = NULL;
	vm_offset_t strings = 0;
	vm_size_t strings_size;
	user_addr_t user_stack;
	size_t argslen, len;
	const char *s, *end;
	int error;
	bool found = false;

	error = copyin(arg, &args, sizeof(args));
	if (error) {
		return error;
	}
	p = proc_find((int)args.pid);
	if (p == PROC_NULL) {
		return ESRCH;
	}
	if (args.check_pidversion && (uint64_t)proc_pidversion(p) != args.pidversion) {
		proc_rele(p);
		return ESRCH;
	}
	user_stack = p->user_stack;
	argslen = (size_t)p->p_argslen;
	task = proc_task(p);
	if (user_stack == 0 || argslen == 0 || argslen > (256u * 1024u) || task == TASK_NULL) {
		proc_rele(p);
		return ENOENT;
	}
	task_reference(task);
	proc_rele(p);
	map = get_task_map_reference(task);
	task_deallocate(task);
	if (map == VM_MAP_NULL) {
		return ENOENT;
	}
	strings_size = vm_map_round_page(argslen, vm_map_page_mask(map));
	if (kmem_alloc(kernel_map, &strings, strings_size, KMA_DATA | KMA_ZERO, VM_KERN_MEMORY_BSD) != KERN_SUCCESS) {
		vm_map_deallocate(map);
		return ENOMEM;
	}
	if (vm_map_copyin(map, (vm_map_address_t)(user_stack - strings_size), strings_size, FALSE, &copy) != KERN_SUCCESS) {
		copy = NULL;
	}
	vm_map_deallocate(map);
	if (copy == NULL || vm_map_copy_overwrite(kernel_map, strings, copy, strings_size, FALSE) != KERN_SUCCESS) {
		if (copy != NULL) {
			vm_map_copy_discard(copy);
		}
		kmem_free(kernel_map, strings, strings_size);
		return ENOENT;
	}
	end = (const char *)(strings + strings_size);
	for (s = end - argslen; s < end; s += len + 1) {
		len = strnlen(s, (size_t)(end - s));
		if (len > prefix_len && s + len < end && strncmp(s, SWEET_SANDBOX_CONTAINER_VAR, prefix_len) == 0) {
			s += prefix_len;
			len -= prefix_len;
			error = len < (size_t)args.size ? copyout(s, args.buffer, len + 1) : ENAMETOOLONG;
			found = true;
			break;
		}
	}
	kmem_free(kernel_map, strings, strings_size);
	return found ? error : ENOENT;
}

/*
 * Sandbox user-state store for libsandbox.1.dylib (used by containermanagerd
 * & containermanagerd_system on iOS 26 for container class sentinels):
 *   op 15 (_sandbox_user_state_item_buffer_send): arg = { u64 buf, u64 len }
 *   op 16 (_sandbox_user_state_iterate_items):    arg = { u64 mode, u64 uid, u64 buf, u64 cap, u64 out_len_ptr }
 */
#define SWEET_SB_USER_STATE_SLOTS       16
#define SWEET_SB_USER_STATE_MAX_BYTES   (256 * 1024)

struct sweet_sb_user_state_slot {
	bool     used;
	uid_t    uid;
	uint8_t *data;
	size_t   len;
	size_t   cap;
};

static LCK_GRP_DECLARE(sweet_sb_state_grp, "sweet_sb_state");
static LCK_MTX_DECLARE(sweet_sb_state_mtx, &sweet_sb_state_grp);
static struct sweet_sb_user_state_slot sweet_sb_slots[SWEET_SB_USER_STATE_SLOTS];

static int
sweet_sandbox_user_state_send(struct proc *p, user_addr_t arg)
{
	struct {
		uint64_t buf_ptr;
		uint64_t buf_len;
	} in;
	int error = copyin(arg, &in, sizeof(in));
	if (error) {
		return error;
	}
	if (in.buf_ptr == 0 || in.buf_len < 8 || (in.buf_len & 7) != 0 ||
	    in.buf_len > SWEET_SB_USER_STATE_MAX_BYTES) {
		return EINVAL;
	}
	size_t klen = (size_t)in.buf_len;
	uint8_t *kbuf = kalloc_data(klen, Z_WAITOK | Z_ZERO);
	if (kbuf == NULL) {
		return ENOMEM;
	}
	error = copyin((user_addr_t)in.buf_ptr, kbuf, klen);
	if (error) {
		kfree_data(kbuf, klen);
		return error;
	}
	size_t payload = klen;
	while (payload >= 8) {
		uint64_t tail = 0;
		memcpy(&tail, kbuf + payload - 8, 8);
		if (tail != 0) {
			break;
		}
		payload -= 8;
	}
	if (payload == 0) {
		kfree_data(kbuf, klen);
		return 0;
	}
	uid_t uid = kauth_cred_getuid(kauth_cred_get());
	(void)p;
	uint16_t wtype = 0, wtag = 0;
	memcpy(&wtype, kbuf, 2);
	memcpy(&wtag, kbuf + 2, 2);
	if (wtype == 1 && wtag == 0) {
		memcpy(&uid, kbuf + 4, 4);
	}

	lck_mtx_lock(&sweet_sb_state_mtx);
	struct sweet_sb_user_state_slot *slot = NULL;
	for (int i = 0; i < SWEET_SB_USER_STATE_SLOTS; i++) {
		if (sweet_sb_slots[i].used && sweet_sb_slots[i].uid == uid) {
			slot = &sweet_sb_slots[i];
			break;
		}
	}
	if (slot == NULL) {
		for (int i = 0; i < SWEET_SB_USER_STATE_SLOTS; i++) {
			if (!sweet_sb_slots[i].used) {
				slot = &sweet_sb_slots[i];
				slot->used = true;
				slot->uid = uid;
				break;
			}
		}
	}
	if (slot == NULL || slot->len + payload > SWEET_SB_USER_STATE_MAX_BYTES) {
		lck_mtx_unlock(&sweet_sb_state_mtx);
		kfree_data(kbuf, klen);
		return ENOMEM;
	}
	if (slot->len + payload > slot->cap) {
		size_t new_cap = slot->cap ? slot->cap * 2 : 4096;
		while (new_cap < slot->len + payload) {
			new_cap *= 2;
		}
		uint8_t *new_data = kalloc_data(new_cap, Z_WAITOK | Z_ZERO);
		if (new_data == NULL) {
			lck_mtx_unlock(&sweet_sb_state_mtx);
			kfree_data(kbuf, klen);
			return ENOMEM;
		}
		if (slot->data != NULL) {
			memcpy(new_data, slot->data, slot->len);
			kfree_data(slot->data, slot->cap);
		}
		slot->data = new_data;
		slot->cap = new_cap;
	}
	memcpy(slot->data + slot->len, kbuf, payload);
	slot->len += payload;
	lck_mtx_unlock(&sweet_sb_state_mtx);
	kfree_data(kbuf, klen);
	return 0;
}

static int
sweet_sandbox_user_state_iterate(user_addr_t arg)
{
	struct {
		uint64_t mode;
		uint64_t uid;
		uint64_t buf_ptr;
		uint64_t buf_cap;
		uint64_t out_len_ptr;
	} in;
	int error = copyin(arg, &in, sizeof(in));
	if (error) {
		return error;
	}

	lck_mtx_lock(&sweet_sb_state_mtx);
	size_t payload = 0;
	for (int i = 0; i < SWEET_SB_USER_STATE_SLOTS; i++) {
		if (!sweet_sb_slots[i].used) {
			continue;
		}
		if (in.mode != 2 || sweet_sb_slots[i].uid == (uid_t)in.uid) {
			payload += sweet_sb_slots[i].len;
		}
	}
	size_t total_out = payload + 8;
	uint8_t *snap = NULL;
	if (in.buf_ptr != 0 && in.buf_cap >= total_out) {
		snap = kalloc_data(total_out, Z_WAITOK | Z_ZERO);
		if (snap == NULL) {
			lck_mtx_unlock(&sweet_sb_state_mtx);
			return ENOMEM;
		}
		size_t off = 0;
		for (int i = 0; i < SWEET_SB_USER_STATE_SLOTS; i++) {
			if (!sweet_sb_slots[i].used) {
				continue;
			}
			if (in.mode != 2 || sweet_sb_slots[i].uid == (uid_t)in.uid) {
				memcpy(snap + off, sweet_sb_slots[i].data, sweet_sb_slots[i].len);
				off += sweet_sb_slots[i].len;
			}
		}
	}
	lck_mtx_unlock(&sweet_sb_state_mtx);

	uint64_t out_u64 = (uint64_t)total_out;
	if (in.out_len_ptr != 0) {
		error = copyout(&out_u64, (user_addr_t)in.out_len_ptr, sizeof(out_u64));
		if (error) {
			if (snap != NULL) {
				kfree_data(snap, total_out);
			}
			return error;
		}
	}
	if (snap == NULL) {
		return ENAMETOOLONG;
	}
	error = copyout(snap, (user_addr_t)in.buf_ptr, total_out);
	kfree_data(snap, total_out);
	return error;
}

static int
sweet_sandbox_syscall(struct proc *p, int call, user_addr_t arg)
{
	if (call >= 0 && call < 320 && !(sweet_sandbox_seen[call / 64] & (1ULL << (call % 64)))) {
		sweet_sandbox_seen[call / 64] |= 1ULL << (call % 64);
		char name[32];
		proc_name(proc_pid(p), name, sizeof(name));
		printf("SWEET Sandbox: %s op %d\n", name, call);
	}
	static const char invalid_token[] = "invalid";
	const uint64_t zero64 = 0;
	const uint8_t zero8 = 0;
	int error;

	switch (call) {
	case 4:         /* container path (audit token / pid) */
		return sweet_sandbox_container_path(arg);
	case 5:         /* extension issue */
		return sweet_sandbox_put(arg, 4, invalid_token, sizeof(invalid_token));
	case 6:         /* extension consume */
		(void)sweet_sandbox_put(arg, 2, &zero64, sizeof(zero64));
		return 0;
	case 15:        /* _sandbox_user_state_item_buffer_send */
		return sweet_sandbox_user_state_send(p, arg);
	case 16:        /* _sandbox_user_state_iterate_items */
		return sweet_sandbox_user_state_iterate(arg);
	case 0x1c:
		return sweet_sandbox_put(arg, 2, &zero64, sizeof(zero64));
	case 0x43:      /* container expected */
		error = sweet_sandbox_put(arg, 0, &zero64, sizeof(zero64));
		if (!error) {
			error = sweet_sandbox_put(arg, 1, &zero64, sizeof(zero64));
		}
		return error;
	case 0x4d:
		return sweet_sandbox_put(arg, 1, &zero8, sizeof(zero8));
	default:
		return 0;
	}
}

/*
 * Policy "AMFI" syscalls. dyld asks amfi_check_dyld_policy_self (call 0x5a,
 * arg = { u64 input flags, user pointer to u64 output flags }) what the
 * process may do; on error it gets 0 = nothing, and with nothing every
 * @rpath/@executable_path/@loader_path load fails ("security policy does not
 * allow @ path expansion"): any app with embedded frameworks. Grant @ paths
 * always, and DYLD_* variables, fallback paths, interposing, failed
 * insertions and LC_DYLD_ENVIRONMENT unless the process is restricted
 * (__RESTRICT segment) or FairPlay encrypted, like a development device.
 * Other calls fail with ENOPOLICY as before the policy had this name.
 */
#define SWEET_AMFI_DYLD_POLICY_SELF             0x5a
#define SWEET_AMFI_DYLD_POLICY_PID              0x5b    /* same {input, output} head, then a pid */
#define SWEET_AMFI_CDHASH_IN_TRUSTCACHE         0x5f
#define SWEET_AMFI_QUERY_BOOTARG_STATE          0x60
#define SWEET_AMFI_LAUNCH_CONSTRAINT_MATCHES    0x66
#define SWEET_AMFI_DYLD_IN_RESTRICTED           (1ULL << 1)
#define SWEET_AMFI_DYLD_IN_ENCRYPTED            (1ULL << 2)
#define SWEET_AMFI_DYLD_AT_PATH                 (1ULL << 0)
#define SWEET_AMFI_DYLD_ALLOW_ALL               0xffULL
#define SWEET_AMFI_BOOTARG_NOT_ENFORCING        0x86ULL

static uint64_t sweet_amfi_seen[2];

static int
sweet_amfi_syscall(struct proc *p, int call, user_addr_t arg)
{
	if (call >= 0 && call < 128 && !(sweet_amfi_seen[call / 64] & (1ULL << (call % 64)))) {
		sweet_amfi_seen[call / 64] |= 1ULL << (call % 64);
		char name[32];
		proc_name(proc_pid(p), name, sizeof(name));
		printf("SWEET AMFI: %s syscall %d\n", name, call);
	}
	switch (call) {
	case SWEET_AMFI_DYLD_POLICY_SELF:
	case SWEET_AMFI_DYLD_POLICY_PID:
	{
		struct {
			uint64_t input;
			uint64_t output;
		} args;
		int error = copyin(arg, &args, sizeof(args));
		if (error) {
			return error;
		}
		uint64_t out = SWEET_AMFI_DYLD_AT_PATH;
		if (!(args.input & SWEET_AMFI_DYLD_IN_ENCRYPTED)) {
			out = SWEET_AMFI_DYLD_ALLOW_ALL;
		}
		return copyout(&out, (user_addr_t)args.output, sizeof(out));
	}
	case SWEET_AMFI_CDHASH_IN_TRUSTCACHE:
	{
		if (arg == USER_ADDR_NULL) {
			return EINVAL;
		}
		uint64_t trusted = 1;
		return copyout(&trusted, arg + 0x18, sizeof(trusted));
	}
	case SWEET_AMFI_QUERY_BOOTARG_STATE:
	{
		if (arg == USER_ADDR_NULL) {
			return EINVAL;
		}
		uint64_t state = SWEET_AMFI_BOOTARG_NOT_ENFORCING;
		return copyout(&state, arg, sizeof(state));
	}
	case SWEET_AMFI_LAUNCH_CONSTRAINT_MATCHES:
	{
		struct {
			uint8_t  proc_token[32];
			uint64_t lwcr_buf;
			uint64_t lwcr_len;
			uint64_t result_ptr;
			uint64_t result_len;
		} args;
		int error = copyin(arg, &args, sizeof(args));
		if (error) {
			return error;
		}
		if (args.result_ptr != 0 && args.result_len >= sizeof(int32_t)) {
			int32_t match_ok = 0;   /* AICMR_MATCH */
			error = copyout(&match_ok, (user_addr_t)args.result_ptr, sizeof(match_ok));
			if (error) {
				return error;
			}
		}
		return 0;
	}
	default:
		return ENOPOLICY;
	}
}

static const struct mac_policy_ops sweet_amfi_mac_ops = {
	.mpo_vnode_check_signature = sweet_amfi_vnode_check_signature,
	.mpo_policy_syscall = sweet_amfi_syscall,
};

/*
 * Privileges for non-root processes come from MAC policies (priv_check_cred
 * -> mac_priv_grant); on iOS Sandbox/AMFI grant them. Without a grant UIKit
 * apps die in CoreAnimation setup: work_interval_create(CA_CLIENT) needs
 * PRIV_WORK_INTERVAL ("Failed to create work interval", SpringBoard).
 * Grant that one; log the first denial of each other privilege per process.
 */
#define SWEET_PRIV_LOG_MAX      64
static struct {
	int  priv;
	char name[20];
} sweet_priv_logged[SWEET_PRIV_LOG_MAX];
static int sweet_priv_logged_count;

static const struct {
	int priv;
	const char *entitlement;
} sweet_sandbox_privileges[] = {
	{ PRIV_PROC_UUID_POLICY, "com.apple.private.kernel.uuid-policy" },
	{ PRIV_GLOBAL_PROC_INFO, "com.apple.private.kernel.global-proc-info" },
	{ PRIV_SYSTEM_OVERRIDE, "com.apple.private.kernel.system-override" },
	{ PRIV_HW_DEBUG_DATA, "com.apple.private.kernel.hw-debug-data" },
	{ PRIV_SELECTIVE_FORCED_IDLE, "com.apple.private.kernel.selective-forced-idle" },
	{ PRIV_DARKBOOT, "com.apple.private.kernel.darkboot" },
	{ PRIV_AUDIO_LATENCY, "com.apple.private.kernel.audio_latency" },
	{ PRIV_KTRACE_BACKGROUND, "com.apple.private.kernel.ktrace-background" },
	{ PRIV_SETPRIORITY_DARWIN_ROLE, "com.apple.private.kernel.setpriority-darwin-role" },
	{ PRIV_PACKAGE_EXTENSIONS, "com.apple.private.kernel.set-package-extensions" },
	{ PRIV_TRIM_ACTIVE_FILE, "com.apple.private.apfs.trim-active-file" },
	{ PRIV_PROC_CPUMON_OVERRIDE, "com.apple.private.kernel.override-cpumon" },
	{ PRIV_VM_PRESSURE, "vm-pressure-level" },
	{ PRIV_VM_JETSAM, "com.apple.private.kernel.jetsam" },
	{ PRIV_NET_PRIVILEGED_TRAFFIC_CLASS, "com.apple.private.network.privileged-traffic-class" },
	{ PRIV_NET_PRIVILEGED_SOCKET_DELEGATE, "com.apple.private.network.socket-delegate" },
	{ PRIV_NET_INTERFACE_CONTROL, "com.apple.private.network.interface-control" },
	{ PRIV_NET_PRIVILEGED_NETWORK_STATISTICS, "com.apple.private.network.statistics" },
	{ PRIV_NET_PRIVILEGED_NECP_POLICIES, "com.apple.private.necp.policies" },
	{ PRIV_NET_RESTRICTED_AWDL, "com.apple.private.network.awdl.restricted" },
	{ PRIV_NET_QOSMARKING_POLICY_OVERRIDE, "com.apple.private.network.qos-marking-policy-override" },
	{ PRIV_NET_RESTRICTED_MULTIPATH_EXTENDED, "com.apple.developer.networking.multipath_extended" },
	{ PRIV_NET_RESTRICTED_ROUTE_NC_READ, "com.apple.developer.networking.route_nc_read" },
	{ PRIV_NET_VALIDATED_RESOLVER, "com.apple.private.validated-resolver" },
	{ PRIV_NET_CUSTOM_PROTOCOL, "com.apple.developer.networking.custom-protocol" },
	{ PRIV_NET_PRIVILEGED_NECP_DROP_ALL_BYPASS, "com.apple.private.necp.drop_all_bypass" },
	{ PRIV_NET_PRIVILEGED_IPSEC_WAKE_PACKET, "com.apple.private.network.ipsec-wake-packet" },
	{ PRIV_NETINET_RESERVEDPORT, "com.apple.private.network.reserved-port" },
	{ PRIV_NETINET_TCP_KA_OFFLOAD, "com.apple.developer.networking.tcp_ka_offload" },
	{ PRIV_SKYWALK_REGISTER_USER_PIPE, "com.apple.private.skywalk.register-user-pipe" },
	{ PRIV_SKYWALK_REGISTER_KERNEL_PIPE, "com.apple.private.skywalk.register-kernel-pipe" },
	{ PRIV_SKYWALK_REGISTER_NET_IF, "com.apple.private.skywalk.register-net-if" },
	{ PRIV_SKYWALK_REGISTER_FLOW_SWITCH, "com.apple.private.skywalk.register-flow-switch" },
	{ PRIV_SKYWALK_OBSERVE_ALL, "com.apple.private.skywalk.observe-all" },
	{ PRIV_SKYWALK_OBSERVE_STATS, "com.apple.private.skywalk.observe-stats" },
	{ PRIV_VFS_OPEN_BY_ID, "com.apple.private.vfs.open-by-id" },
	{ PRIV_VFS_MOVE_DATA_EXTENTS, "com.apple.private.vfs.move-data-extents" },
	{ PRIV_VFS_SNAPSHOT, "com.apple.private.vfs.snapshot" },
	{ PRIV_VFS_DATALESS_RESOLVER, "com.apple.private.vfs.dataless-resolver" },
	{ PRIV_VFS_SETSIZE, "com.apple.private.vfs.setsize" },
};
static TUNABLE(uint32_t, sweet_privs_by_entitlement, "privs", 1);

static int
sweet_sandbox_priv_grant(kauth_cred_t cred, int priv)
{
	if (priv == PRIV_WORK_INTERVAL) {
		return 0;
	}
	if (sweet_privs_by_entitlement && cred == kauth_cred_get()) {
		proc_t cur = current_proc();
		if (cur != PROC_NULL) {
			if (priv == PRIV_GLOBAL_PROC_INFO) {
				const void *ent = sweet_proc_entitlements(cur);
				if (sweet_entitlements_bool(ent, "com.apple.private.kernel.global-proc-info") ||
				    sweet_entitlements_bool(ent, "com.apple.security.exception.process-info") ||
				    sweet_entitlements_bool(ent, "com.apple.private.AudioSession.PID") ||
				    csproc_get_platform_binary(cur)) {
					return 0;
				}
			}
			for (unsigned i = 0; i < sizeof(sweet_sandbox_privileges) / sizeof(sweet_sandbox_privileges[0]); i++) {
				if (sweet_sandbox_privileges[i].priv == priv &&
				    sweet_amfi_query_boolean_with_proc(cur, sweet_sandbox_privileges[i].entitlement) == KERN_SUCCESS) {
					return 0;
				}
			}
		}
	}
	char name[20];
	proc_selfname(name, sizeof(name));
	for (int i = 0; i < sweet_priv_logged_count; i++) {
		if (sweet_priv_logged[i].priv == priv &&
		    strncmp(sweet_priv_logged[i].name, name, sizeof(name)) == 0) {
			return EPERM;
		}
	}
	if (sweet_priv_logged_count < SWEET_PRIV_LOG_MAX) {
		sweet_priv_logged[sweet_priv_logged_count].priv = priv;
		strlcpy(sweet_priv_logged[sweet_priv_logged_count].name, name, sizeof(name));
		sweet_priv_logged_count++;
		printf("SWEET Sandbox: %s privilege %d denied\n", name, priv);
	}
	return EPERM;
}

uint32_t
sweet_amfi_priv_diag(struct sweet_diag_priv *out, uint32_t max_entries, uint32_t *out_total)
{
	uint32_t priv_total = (uint32_t)(sweet_priv_logged_count > 0 ? sweet_priv_logged_count : 0);
	if (out_total != NULL) {
		*out_total = priv_total;
	}
	if (out == NULL || max_entries == 0) {
		return 0;
	}
	uint32_t n = priv_total < max_entries ? priv_total : max_entries;
	for (uint32_t i = 0; i < n; i++) {
		out[i].priv = sweet_priv_logged[i].priv;
		strlcpy(out[i].name, sweet_priv_logged[i].name, sizeof(out[i].name));
	}
	return n;
}

static const struct mac_policy_ops sweet_sandbox_mac_ops = {
	.mpo_policy_syscall = sweet_sandbox_syscall,
	.mpo_priv_grant = sweet_sandbox_priv_grant,
};

static struct mac_policy_conf sweet_sandbox_mac_conf = {
	.mpc_name = "Sandbox",
	.mpc_fullname = "SWEET permissive sandbox stand-in",
	.mpc_ops = &sweet_sandbox_mac_ops,
};

static mac_policy_handle_t sweet_sandbox_mac_handle;

static struct mac_policy_conf sweet_amfi_mac_conf = {
	.mpc_name = "AMFI",     /* __mac_syscall("AMFI", ...) finds it by this name */
	.mpc_fullname = "SWEET built-in Mobile File Integrity",
	.mpc_ops = &sweet_amfi_mac_ops,
};

static mac_policy_handle_t sweet_amfi_mac_handle;

/* Called from bsd_init once MAC policies can register, before any exec. */
void sweet_amfi_policy_register(void);

void
sweet_amfi_policy_register(void)
{
	int error = mac_policy_register(&sweet_amfi_mac_conf, &sweet_amfi_mac_handle, NULL);
	printf("SWEET AMFI: platform binary policy %s (%d)\n",
	    error ? "NOT registered" : "registered", error);
	error = mac_policy_register(&sweet_sandbox_mac_conf, &sweet_sandbox_mac_handle, NULL);
	printf("SWEET Sandbox: permissive policy %s (%d)\n",
	    error ? "NOT registered" : "registered", error);
}
#endif /* ARM64_BOARD_CONFIG_SWEET */
