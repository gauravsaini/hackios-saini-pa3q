# Shared by common/*.sh: find the workspace and load a device profile.
#   . "$(dirname "$(readlink -f "$0")")/lib.sh"; load_device "$1"
ROOT=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)
cd "$ROOT" || exit 1

die() { echo "${0##*/}: $*" >&2; exit 1; }

file_size() {
	stat -c %s "$1" 2>/dev/null || stat -f %z "$1"
}

host_nproc() {
	nproc 2>/dev/null || sysctl -n hw.ncpu 2>/dev/null || echo 4
}

find_lld_link() {
	local p dir
	if [ -n "${LLD_LINK:-}" ]; then
		if [ -x "$LLD_LINK" ] && [ ! -d "$LLD_LINK" ]; then
			dir=$(dirname "$LLD_LINK")
			case ":$PATH:" in *":$dir:"*) ;; *) PATH="$dir:$PATH" ;; esac
			export PATH LLD_LINK
			echo "$LLD_LINK"
			return 0
		fi
		echo "${0##*/}: explicit LLD_LINK='$LLD_LINK' is not executable" >&2
		return 1
	fi
	if command -v lld-link >/dev/null 2>&1; then
		p=$(command -v lld-link)
		export LLD_LINK="$p"
		echo "$p"
		return 0
	fi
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
			dir=$(dirname "$p")
			PATH="$dir:$PATH"
			export PATH LLD_LINK="$p"
			echo "$p"
			return 0
		fi
	done
	return 1
}

# load_device <name>: common/devices/<name>.conf sets the variables documented in _template.conf
load_device() {
	local name=${1:-${DEVICE:-}}
	[ -n "$name" ] || die "which device? $(ls common/devices | sed -n 's/\.conf$//p' | grep -v '^_' | tr '\n' ' ')"
	local conf=common/devices/$name.conf
	[ -f "$conf" ] || die "no profile $conf (common/new-device.sh $name makes one)"
	# Reset optional profile variables so values from a previous profile or parent env do not leak.
	NAME= DEVICE_NAME= DEVICE_DESC= KIND= SOC=
	BOOT_VIA=fastboot AB_SLOTS=false BOOT_PARTITION=boot BOOT_IMG=
	UEFI_TARGET= LOADER_TARGET= UEFI_FD= DTB_FILE= DTB=
	FD_BASE= FD_SIZE= PAYLOAD_BASE=
	FB_BASE= FB_WIDTH= FB_HEIGHT= CORES= SMALL_CORES= WIFI_ATH11K=
	BOOTARGS= DEFAULT_SECS= USERLAND_VARS= FIRMWARE= AUTOBOOT_ARGS=
	SMP=
	# shellcheck disable=SC1090
	. "$conf"
	DEVICE=$name
	DEVICE_NAME=${DEVICE_NAME:-$name}
	LOADER_TARGET=${LOADER_TARGET:-$UEFI_TARGET}
	export DEVICE DEVICE_NAME KIND BOOT_VIA AB_SLOTS BOOT_PARTITION UEFI_TARGET LOADER_TARGET
	echo "${0##*/}: device $DEVICE -- $NAME ($KIND)"
}

have_userland() {
	[ -d .userland.git ] || [ -f userland/build.sh ] || die "the userland is not here: run common/setup.sh"
}
