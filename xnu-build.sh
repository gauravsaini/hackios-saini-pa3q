#!/bin/bash
# Build XNU for redwood/pa3q/y2q/z3q/qemu-virt on Linux. Extra make args are passed through.
CHECK_ONLY=0
if [ "${1:-}" = "--check" ]; then
	CHECK_ONLY=1
	shift
fi

source "$(dirname "${BASH_SOURCE[0]}")/xnu-env.sh"

file_mtime() {
	stat -c %Y "$1" 2>/dev/null || stat -f %m "$1" 2>/dev/null || echo 0
}

is_exporthdrs=0
for arg in "$@"; do
	[ "$arg" = "exporthdrs" ] && is_exporthdrs=1
done

missing=()
[ -d "$XNU_SRC" ] && [ -f "$XNU_SRC/makedefs/MakeInc.def" ] ||
	missing+=("XNU source tree: $XNU_SRC/makedefs/MakeInc.def (run xnu/apply.sh)")
[ -d "$THEOS/sdks/iPhoneOS16.5.sdk" ] ||
	missing+=("theos iOS 16.5 SDK: $THEOS/sdks/iPhoneOS16.5.sdk (install theos SDKs)")
[ -x "$THEOS/toolchain/linux/iphone/bin/ld" ] ||
	missing+=("theos Linux cctools linker: $THEOS/toolchain/linux/iphone/bin/ld (install theos Linux toolchain)")
[ -d "$XNUDEPS/sdk/iPhoneOS16.5.xnu.sdk" ] ||
	missing+=("XNU SDK overlay: $XNUDEPS/sdk/iPhoneOS16.5.xnu.sdk (run xnu-deps/setup.sh --stage1)")
if [ "$CHECK_ONLY" -eq 1 ] || [ "$is_exporthdrs" -eq 0 ]; then
	[ -f "$XNUDEPS/sdk/iPhoneOS16.5.xnu.sdk/usr/local/lib/kernel/libfirehose_kernel.a" ] ||
		missing+=("firehose kernel lib: $XNUDEPS/sdk/iPhoneOS16.5.xnu.sdk/usr/local/lib/kernel/libfirehose_kernel.a (run xnu-deps/setup.sh --stage2)")
	[ -f "$XNUDEPS/sdk/iPhoneOS16.5.xnu.sdk/usr/local/lib/kernel/libpthread_kext.a" ] ||
		missing+=("pthread kext lib: $XNUDEPS/sdk/iPhoneOS16.5.xnu.sdk/usr/local/lib/kernel/libpthread_kext.a (run xnu-deps/setup.sh --stage2)")
fi
[ -x "$XNUDEPS/host/bin/ld64" ] ||
	missing+=("host ld64: $XNUDEPS/host/bin/ld64 (run xnu-deps/setup.sh --stage1)")
[ -x "$XNUDEPS/host/bin/migcom" ] ||
	missing+=("host migcom: $XNUDEPS/host/bin/migcom (run xnu-deps/setup.sh --stage1)")

if [ "${#missing[@]}" -gt 0 ]; then
	echo "xnu-build: missing required external build inputs:" >&2
	for item in "${missing[@]}"; do
		echo "  - $item" >&2
	done
	exit 1
fi

if [ "$CHECK_ONLY" -eq 1 ]; then
	echo "xnu-build: preflight OK (XNU_SRC=$XNU_SRC, THEOS=$THEOS, XNUDEPS=$XNUDEPS)"
	exit 0
fi

cd "$XNU_SRC" || exit 1
# The Wi-Fi drivers' objects (tools/mk-ath11k.sh, tools/mk-brcmfmac.sh) are linked into the kernel when
# they are there; make does not see them change, so the linked kernel is thrown away when they have.
LX= now=
for o in $XNUDEPS/build/ath11k/out/ath11k.o $XNUDEPS/build/brcmfmac/out/brcmfmac.o; do
	[ -f "$o" ] && { LX="$LX $o"; now="$now $o $(file_mtime "$o")"; }
done
LX=${LX# } now=${now# }
STAMP=BUILD/obj/redwood-objects
if [ -d BUILD/obj ] && [ "$(cat $STAMP 2>/dev/null)" != "$now" ]; then
	rm -f BUILD/obj/*/mach.*.unstripped
	echo "$now" > $STAMP
fi
exec make REDWOOD_OBJECTS="$LX" SDKROOT=iphoneos ARCH_CONFIGS=ARM64 MACHINE_CONFIGS=${MACHINE:-BCM2837} KERNEL_CONFIGS=DEVELOPMENT \
  ARCH_STRING_FOR_CURRENT_MACHINE_CONFIG=arm64 BUILD_WERROR=0 BUILD_LTO=0 DO_CTFMERGE=0 \
  HOST_CC="clang -include $XNUDEPS/hostinc/hostcompat.h -I$XNUDEPS/hostinc -Wno-unused-command-line-argument -Wno-error=implicit-function-declaration" HOST_FLEX=flex HOST_BISON=bison HOST_GM4=m4 CC=xnu-clang CXX=xnu-clang++ LOGCOLORS=n "$@"
