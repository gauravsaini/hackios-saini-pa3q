#!/bin/bash
# Build the XNU loader as a freestanding AArch64 UEFI application.
set -e
cd "$(dirname "$0")"

CLANG=${CLANG:-$(command -v clang || true)}
[ -n "$CLANG" ] || { echo "xnuloader/build.sh: clang not found" >&2; exit 1; }

find_lld_link() {
	if [ -n "${LLD_LINK:-}" ]; then
		if [ -x "$LLD_LINK" ] && [ ! -d "$LLD_LINK" ]; then
			echo "$LLD_LINK"
			return 0
		fi
		echo "xnuloader/build.sh: explicit LLD_LINK='$LLD_LINK' is not executable" >&2
		return 2
	fi
	if command -v lld-link >/dev/null 2>&1; then
		command -v lld-link
		return 0
	fi
	local p
	for p in \
		/opt/homebrew/opt/lld@21/bin/lld-link \
		/opt/homebrew/opt/lld/bin/lld-link \
		/usr/local/opt/lld@21/bin/lld-link \
		/usr/local/opt/lld/bin/lld-link \
		/opt/homebrew/opt/lld@*/bin/lld-link \
		/usr/local/opt/lld@*/bin/lld-link \
		/opt/homebrew/opt/llvm/bin/lld-link \
		/usr/local/opt/llvm/bin/lld-link; do
		if [ -x "$p" ]; then
			echo "$p"
			return 0
		fi
	done
	return 1
}

lld_rc=0
LLD_LINK=$(find_lld_link) || lld_rc=$?
if [ "$lld_rc" -eq 2 ]; then
	exit 1
elif [ "$lld_rc" -ne 0 ] || [ -z "$LLD_LINK" ]; then
	echo "xnuloader/build.sh: lld-link not found (on macOS: brew install lld@21; on Linux: install lld)" >&2
	exit 1
fi

TARGET_DEF=""
if [ -n "${LOADER_TARGET:-}" ]; then
	TARGET_DEF="-DLOADER_TARGET_$(printf '%s' "$LOADER_TARGET" | tr '[:lower:]-' '[:upper:]_' | tr -cd 'A-Z0-9_')"
fi

"$CLANG" --target=aarch64-unknown-windows -ffreestanding -fno-builtin -fno-stack-protector -fshort-wchar \
  -mgeneral-regs-only -O1 -Wall -Wextra -Wno-unused-parameter ${TARGET_DEF} ${PAYLOAD_BASE:+-DPAYLOAD_BASE=$PAYLOAD_BASE} \
  -c loader.c -o loader.obj
# /base: UEFI loads an image at its preferred address when that is free. The PE default (0x140000000)
# is in the middle of the phone's largest block of RAM, which XNU needs in one piece.
"$LLD_LINK" /subsystem:efi_application /entry:efi_main /nodefaultlib /base:0xA1000000 /out:loader.efi loader.obj
ls -la loader.efi
