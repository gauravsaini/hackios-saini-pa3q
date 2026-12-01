#!/bin/bash
# Build the small tools that are run on the phone under Android (adb's root shell): static arm64
# Linux binaries with no C library, so nothing beyond clang and lld is needed.
set -e
cd "$(dirname "$0")"

find_ld_lld() {
	local cand
	if [ -n "${LD_LLD:-}" ] && [ -x "$LD_LLD" ]; then
		echo "$LD_LLD"
		return 0
	fi
	cand=$(command -v ld.lld || true)
	if [ -n "$cand" ] && [ -x "$cand" ]; then
		echo "$cand"
		return 0
	fi
	for cand in \
		/opt/homebrew/opt/lld@21/bin/ld.lld \
		/opt/homebrew/opt/lld/bin/ld.lld \
		/opt/homebrew/opt/lld@*/bin/ld.lld \
		/opt/homebrew/opt/llvm*/bin/ld.lld \
		/usr/local/opt/lld@21/bin/ld.lld \
		/usr/local/opt/lld/bin/ld.lld \
		/usr/local/opt/lld@*/bin/ld.lld \
		/usr/local/opt/llvm*/bin/ld.lld; do
		if [ -x "$cand" ]; then
			echo "$cand"
			return 0
		fi
	done
	return 1
}

CLANG=${CLANG:-$(command -v clang || true)}
[ -n "$CLANG" ] || { echo "build.sh: clang not found in PATH" >&2; exit 1; }
LD_LLD=$(find_ld_lld || true)
[ -n "$LD_LLD" ] || { echo "build.sh: ld.lld not found (install lld; on macOS: brew install lld@21)" >&2; exit 1; }

"$CLANG" --target=aarch64-linux-gnu -ffreestanding -fno-builtin -fno-stack-protector -nostdlib -static \
	"--ld-path=$LD_LLD" -O1 -Wall -Wl,-e,_start -o f2fs-resize f2fs-resize.c
ls -la f2fs-resize
