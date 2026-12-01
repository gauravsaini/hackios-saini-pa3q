#!/bin/bash
# Build the small tools that are run on the phone under Android (adb's root shell): static arm64
# Linux binaries with no C library, so nothing beyond clang and lld is needed.
set -e

CALLER_PWD=$PWD
OUT_ARG=${OUT:-}
while [ $# -gt 0 ]; do
	case "$1" in
		-o)
			[ $# -ge 2 ] && [ -n "$2" ] || { echo "build.sh: -o requires an output path" >&2; exit 1; }
			OUT_ARG=$2
			shift 2
			;;
		-o=*)
			OUT_ARG=${1#-o=}
			[ -n "$OUT_ARG" ] || { echo "build.sh: -o requires an output path" >&2; exit 1; }
			shift
			;;
		--out=*)
			OUT_ARG=${1#--out=}
			[ -n "$OUT_ARG" ] || { echo "build.sh: --out requires an output path" >&2; exit 1; }
			shift
			;;
		-h|--help)
			echo "Usage: tools/android/build.sh [-o OUTPUT_PATH]"
			exit 0
			;;
		*)
			echo "build.sh: unknown option: $1" >&2
			exit 1
			;;
	esac
done

SCRIPT_DIR=$(cd "$(dirname "$0")" && pwd)
if [ -z "$OUT_ARG" ]; then
	OUT_PATH="$SCRIPT_DIR/f2fs-resize"
elif [ "${OUT_ARG#/}" != "$OUT_ARG" ]; then
	OUT_PATH="$OUT_ARG"
else
	OUT_PATH="$CALLER_PWD/$OUT_ARG"
fi

cd "$SCRIPT_DIR"

find_ld_lld() {
	local cand
	if [ -n "${LD_LLD:-}" ]; then
		if [ -x "$LD_LLD" ] && [ ! -d "$LD_LLD" ]; then
			echo "$LD_LLD"
			return 0
		fi
		echo "build.sh: explicit LD_LLD='$LD_LLD' is not executable" >&2
		return 2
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
lld_rc=0
LD_LLD=$(find_ld_lld) || lld_rc=$?
if [ "$lld_rc" -eq 2 ]; then
	exit 1
elif [ "$lld_rc" -ne 0 ] || [ -z "$LD_LLD" ]; then
	echo "build.sh: ld.lld not found (install lld; on macOS: brew install lld@21)" >&2
	exit 1
fi

mkdir -p "$(dirname "$OUT_PATH")"
"$CLANG" --target=aarch64-linux-gnu -ffreestanding -fno-builtin -fno-stack-protector -nostdlib -static \
	"--ld-path=$LD_LLD" -O1 -Wall -Wl,-e,_start -o "$OUT_PATH" f2fs-resize.c
ls -la "$OUT_PATH"
