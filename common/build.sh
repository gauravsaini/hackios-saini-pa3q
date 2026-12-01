#!/bin/bash
# Build everything a device needs, in order, skipping what cannot be built on this machine.
#
# usage: common/build.sh <device> [userland/build.sh variables...]
#   common/build.sh qemu-virt
#   common/build.sh redwood GL=1
#
#   1. kernel   xnu/apply.sh, xnu-deps/setup.sh, xnu-build.sh   -- only with theos + iPhoneOS16.5.sdk,
#                                                                  otherwise prebuilt/ is used (not on pa3q)
#   2. loader   xnuloader/build.sh                              -- only with clang + lld-link
#   3. images   userland/build.sh (REST=1 and the profile's USERLAND_VARS)
#                                                               -- needs ios165/fetch.sh to have run
#   4. boot     mkxnuimg.py -> out/<device>-boot.img             -- phones: the UEFI image
#
#   SKIP="kernel loader images boot"   leave steps out
. "$(dirname "$(readlink -f "$0")")/lib.sh"
load_device "$1"; shift
skip() { [[ " $SKIP " == *" $1 "* ]]; }
mkdir -p out
MISSING_INPUTS=()

if ! skip kernel; then
	if [ -d "${THEOS:-$HOME/theos}/sdks/iPhoneOS16.5.sdk" ] && command -v clang >/dev/null; then
		[ -d xnu-src ] || xnu/apply.sh
		[ -x xnu-deps/host/bin/ld64 ] || xnu-deps/setup.sh
		# Wi-Fi radio driver (phones with a WCN6750): fetched and built once
		[ "$WIFI_ATH11K" = 1 ] && [ ! -f xnu-deps/build/ath11k/out/ath11k.o ] && { tools/mk-ath11k.sh && tools/mk-wlfw.sh; }
		# the export check fails after the kernel is linked, on purpose (xnu/README.md): judge by the file
		touch out/.kernel-start
		./xnu-build.sh -j"$(host_nproc)" -k > out/kernel-build.log 2>&1 || true
		K=xnu-src/xnu-8796.121.2/BUILD/obj/DEVELOPMENT_ARM64_BCM2837/mach.development.bcm2837
		[ -f "$K" ] && { [ "$K" -nt out/.kernel-start ] || ! grep -q "error:" out/kernel-build.log; } &&
			echo "build: kernel $(file_size "$K") bytes" || die "kernel build failed, see out/kernel-build.log"
	elif [ "$DEVICE" != pa3q ] && [ -f prebuilt/mach.development.bcm2837 ]; then
		echo "build: no theos/iPhoneOS16.5.sdk: using prebuilt/mach.development.bcm2837"
	else
		echo "build: cannot build kernel for $DEVICE (missing ${THEOS:-$HOME/theos}/sdks/iPhoneOS16.5.sdk and no usable prebuilt/mach.development.bcm2837); continuing to loader" >&2
		MISSING_INPUTS+=("iPhoneOS16.5.sdk / $DEVICE XNU kernel")
	fi
fi

if ! skip loader; then
	find_lld_link >/dev/null 2>&1 || true
	if command -v clang >/dev/null && command -v lld-link >/dev/null; then
		LOADER_TARGET=${LOADER_TARGET:-$UEFI_TARGET} PAYLOAD_BASE="$PAYLOAD_BASE" xnuloader/build.sh || die "loader build failed"
		echo "build: loader xnuloader/loader.efi (LOADER_TARGET=${LOADER_TARGET:-$UEFI_TARGET})"
	else
		if [ "$UEFI_TARGET" = z3q ] || [ "$UEFI_TARGET" = pa3q ] || [ "$DEVICE" = pa3q ] || [ ! -f prebuilt/loader.efi ]; then
			die "the $DEVICE needs a loader built for it (clang and lld-link): prebuilt/loader.efi is missing or not built for $DEVICE"
		fi
		echo "build: no clang/lld-link: using prebuilt/loader.efi"
	fi
fi

if ! skip images; then
	have_userland
	extra_missing=""
	[ ${#MISSING_INPUTS[@]} -gt 0 ] && extra_missing=" (also missing: ${MISSING_INPUTS[*]})"
	[ -d ios165/rootfs ] || die "no iOS files yet: run ios165/fetch.sh first (it downloads them from Apple to this machine)$extra_missing"
	[ -s ios165/20F66__iPhone10,3_6/dyld_shared_cache_arm64 ] || die "no dyld shared cache: finish ios165/fetch.sh first$extra_missing"
	[ -f ios165/.done-cryptex-app ] || die "App cryptex extraction is incomplete: finish ios165/fetch.sh first$extra_missing"
	env REST=1 $USERLAND_VARS "$@" userland/build.sh || die "userland image build failed; no new boot image was packaged"
	[ -s userland/root.apfs ] && [ -s userland/system.apfs ] || die "userland build did not produce root.apfs and system.apfs"
fi

if ! skip boot && [ "$KIND" = phone ]; then
	# the UEFI with the loader inside, the way `xl enter` makes it: the loader then brings up its USB link
	L=xnuloader/loader.efi
	if [ ! -f "$L" ]; then
		if [ "$UEFI_TARGET" = z3q ] || [ "$UEFI_TARGET" = pa3q ] || [ "$DEVICE" = pa3q ] || [ ! -f prebuilt/loader.efi ]; then
			die "no $L built for $DEVICE (refusing prebuilt/loader.efi fallback)"
		fi
		L=prebuilt/loader.efi
	fi
	out=${BOOT_IMG:-out/$DEVICE-boot.img}
	python3 xnuloader/mkpayload.py -o out/usb-payload.bin "loader.efi=$L" --usb > /dev/null || die "USB payload build failed"
	(
		[ -n "$UEFI_FD" ] && export UEFI_FD || unset UEFI_FD
		[ -n "$DTB" ] && export DTB || unset DTB
		DEVICE="$DEVICE" FD_BASE="$FD_BASE" FD_SIZE="$FD_SIZE" PAYLOAD_BASE="$PAYLOAD_BASE" \
			UEFI_TARGET="$UEFI_TARGET" \
			python3 mkxnuimg.py --device "$DEVICE" -p out/usb-payload.bin -o "$out"
	) || die "boot image packaging failed"
	if [ "$BOOT_VIA" = twrp ]; then
		echo "build: $out -- loader image only; xl enter writes BOOT from TWRP"
	elif [ "$BOOT_VIA" = odin ]; then
		echo "build: $out -- Odin/Download-mode image (A/B slot ${BOOT_PARTITION:-boot_a}); unlock bootloader before flashing"
	else
		echo "build: $out -- boot it with: fastboot boot $out (or common/run.sh $DEVICE)"
	fi
fi

if [ ${#MISSING_INPUTS[@]} -gt 0 ]; then
	die "incomplete build for $DEVICE (missing: ${MISSING_INPUTS[*]})"
fi
