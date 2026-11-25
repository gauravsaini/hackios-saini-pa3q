/*
 * Copyright (c) 2016 Apple Computer, Inc. All rights reserved.
 *
 * @APPLE_OSREFERENCE_LICENSE_HEADER_START@
 *
 * This file contains Original Code and/or Modifications of Original Code
 * as defined in and that are subject to the Apple Public Source License
 * Version 2.0 (the 'License'). You may not use this file except in
 * compliance with the License. The rights granted to you under the License
 * may not be used to create, or enable the creation or redistribution of,
 * unlawful or unlicensed copies of an Apple operating system, or to
 * circumvent, violate, or enable the circumvention or violation of, any
 * terms of an Apple operating system software license agreement.
 *
 * Please obtain a copy of the License at
 * http://www.opensource.apple.com/apsl/ and read it before using this file.
 *
 * The Original Code and all software distributed under the License are
 * distributed on an 'AS IS' basis, WITHOUT WARRANTY OF ANY KIND, EITHER
 * EXPRESS OR IMPLIED, AND APPLE HEREBY DISCLAIMS ALL SUCH WARRANTIES,
 * INCLUDING WITHOUT LIMITATION, ANY WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE, QUIET ENJOYMENT OR NON-INFRINGEMENT.
 * Please see the License for the specific language governing rights and
 * limitations under the License.
 *
 * @APPLE_OSREFERENCE_LICENSE_HEADER_END@
 */

#include <libkern/crypto/crypto_internal.h>
#include <corecrypto/ccrng.h>
#include <libkern/crypto/rand.h>
#if defined(ARM64_BOARD_CONFIG_SWEET)
#include <kern/assert.h>
#include <string.h>

extern uint64_t early_random(void); /* osfmk/prng/prng_random.c */

/*
 * No corecrypto kext is loaded on SWEET. VM/allocator callers (such as
 * vm_map_store) require a lock-free per-CPU generator seeded during EARLY_BOOT
 * from early_random().
 *
 * SplitMix64: Sebastiano Vigna, 2015, public-domain reference:
 * https://prng.di.unimi.it/splitmix64.c
 */
struct sweet_kmem_rng {
	uint64_t state;
};

static uint64_t
sweet_kmem_random64(struct sweet_kmem_rng *rng)
{
	uint64_t value = (rng->state += 0x9e3779b97f4a7c15ULL);
	value = (value ^ (value >> 30)) * 0xbf58476d1ce4e5b9ULL;
	value = (value ^ (value >> 27)) * 0x94d049bb133111ebULL;
	return value ^ (value >> 31);
}

static uint64_t
sweet_kmem_uniform(struct sweet_kmem_rng *rng, uint64_t bound)
{
	assert(bound != 0);
	/* Reject the incomplete residue interval to avoid modulo bias. */
	const uint64_t threshold = -bound % bound;
	uint64_t value;
	do {
		value = sweet_kmem_random64(rng);
	} while (value < threshold);
	return value % bound;
}
#endif /* ARM64_BOARD_CONFIG_SWEET */

int
cc_rand_generate(void *out, size_t outlen)
{
	struct ccrng_state *rng_state = NULL;
	int error = -1;

	if (g_crypto_funcs) {
		rng_state = g_crypto_funcs->ccrng_fn(&error);
		if (rng_state != NULL) {
			error = ccrng_generate(rng_state, outlen, out);
		}
	}

	return error;
}

int
random_buf(void *buf, size_t buflen)
{
	return cc_rand_generate(buf, buflen);
}

void
crypto_random_generate(
	crypto_random_ctx_t ctx,
	void *random,
	size_t random_size)
{
#if defined(ARM64_BOARD_CONFIG_SWEET)
	if (g_crypto_funcs == NULL) {
		uint8_t *dst = (uint8_t *)random;
		while (random_size > 0) {
			uint64_t word = sweet_kmem_random64((struct sweet_kmem_rng *)ctx);
			size_t chunk = random_size < sizeof(word) ? random_size : sizeof(word);
			memcpy(dst, &word, chunk);
			dst += chunk;
			random_size -= chunk;
		}
		return;
	}
#endif
	g_crypto_funcs->random_generate_fn(ctx, random, random_size);
}

void
crypto_random_uniform(
	crypto_random_ctx_t ctx,
	uint64_t bound,
	uint64_t *random)
{
#if defined(ARM64_BOARD_CONFIG_SWEET)
	if (g_crypto_funcs == NULL) {
		*random = sweet_kmem_uniform((struct sweet_kmem_rng *)ctx, bound);
		return;
	}
#endif
	g_crypto_funcs->random_uniform_fn(ctx, bound, random);
}

size_t
crypto_random_kmem_ctx_size(void)
{
#if defined(ARM64_BOARD_CONFIG_SWEET)
	if (g_crypto_funcs == NULL) {
		return sizeof(struct sweet_kmem_rng);
	}
#endif
	return g_crypto_funcs->random_kmem_ctx_size_fn();
}

void
crypto_random_kmem_init(
	crypto_random_ctx_t ctx)
{
#if defined(ARM64_BOARD_CONFIG_SWEET)
	if (g_crypto_funcs == NULL) {
		((struct sweet_kmem_rng *)ctx)->state = early_random();
		return;
	}
#endif
	g_crypto_funcs->random_kmem_init_fn(ctx);
}
