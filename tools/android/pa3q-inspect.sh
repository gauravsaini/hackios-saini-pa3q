#!/usr/bin/env bash
set -euo pipefail

SCRIPT_PATH=$(readlink -f "$0")
SCRIPT_DIR=$(cd "$(dirname "$SCRIPT_PATH")" && pwd)
ROOT=$(cd "$SCRIPT_DIR/../.." && pwd)

SERIAL="${ANDROID_SERIAL:-}"
OUT_DIR="$ROOT/logs/pa3q-inspect"
PROBE_MODE="auto"   # auto | shell | none
FORCE=0

usage() {
	cat <<'EOF'
Usage: tools/android/pa3q-inspect.sh [-s SERIAL] [-o OUTDIR] [--shell-probe] [--no-probe] [--force]

Read-only inspection and /data/local/tmp verification probe for Samsung Galaxy S25 Ultra (pa3q).
Never flashes, reboots, or modifies device system state, and cleans up all temporary files.

Options:
  -s SERIAL       ADB target serial (overrides ANDROID_SERIAL and auto-detection)
  -o OUTDIR       Output directory (default: logs/pa3q-inspect)
  --shell-probe   Force POSIX sh fallback probe instead of compiling/running pa3q-probe.c
  --no-probe      Skip /data/local/tmp probe execution
  --force         Proceed even if ro.product.device != pa3q
  -h, --help      Show this help
EOF
}

die() {
	echo "pa3q-inspect: $*" >&2
	exit 1
}

while [ $# -gt 0 ]; do
	case "$1" in
		-s)
			[ $# -ge 2 ] || die "-s requires a serial argument"
			SERIAL=$2
			shift 2
			;;
		-o)
			[ $# -ge 2 ] || die "-o requires an output directory"
			OUT_DIR=$2
			shift 2
			;;
		--shell-probe)
			PROBE_MODE="shell"
			shift
			;;
		--no-probe)
			PROBE_MODE="none"
			shift
			;;
		--force)
			FORCE=1
			shift
			;;
		-h|--help)
			usage
			exit 0
			;;
		*)
			die "unknown option: $1 (try --help)"
			;;
	esac
done

ADB=$(command -v adb || true)
[ -n "$ADB" ] || die "adb not found in PATH"

resolve_serial() {
	if [ -n "$SERIAL" ]; then
		return 0
	fi
	local lines count pa3q_lines pa3q_count
	lines=$("$ADB" devices -l | awk 'NR>1 && $2=="device" {print}')
	count=$(printf '%s\n' "$lines" | awk 'NF{c++} END{print c+0}')
	if [ "$count" -eq 0 ]; then
		"$ADB" devices -l >&2
		die "no connected adb device in 'device' state (check USB/wireless TLS ADB authorization)"
	elif [ "$count" -eq 1 ]; then
		SERIAL=$(printf '%s\n' "$lines" | awk 'NF{print $1; exit}')
	else
		pa3q_lines=$(printf '%s\n' "$lines" | awk '/device:pa3q/ || /model:SM_S938B/ {print}')
		pa3q_count=$(printf '%s\n' "$pa3q_lines" | awk 'NF{c++} END{print c+0}')
		if [ "$pa3q_count" -eq 1 ]; then
			SERIAL=$(printf '%s\n' "$pa3q_lines" | awk 'NF{print $1; exit}')
		else
			printf '%s\n' "$lines" >&2
			die "multiple adb devices connected; pass -s SERIAL or set ANDROID_SERIAL"
		fi
	fi
}

find_clang() {
	command -v clang || true
}

find_ld_lld() {
	local cand
	cand=$(command -v ld.lld || true)
	if [ -n "$cand" ] && [ -x "$cand" ]; then
		echo "$cand"
		return 0
	fi
	for cand in \
		/opt/homebrew/opt/lld@21/bin/ld.lld \
		/opt/homebrew/opt/lld*/bin/ld.lld \
		/opt/homebrew/opt/llvm*/bin/ld.lld \
		/usr/local/opt/lld*/bin/ld.lld; do
		if [ -x "$cand" ]; then
			echo "$cand"
			return 0
		fi
	done
	return 1
}

resolve_serial

STATE=$("$ADB" -s "$SERIAL" get-state 2>/dev/null | tr -d '\r' || true)
[ "$STATE" = "device" ] || die "device '$SERIAL' state is '$STATE' (expected 'device')"

DEV_PRODUCT=$("$ADB" -s "$SERIAL" shell getprop ro.product.device 2>/dev/null | tr -d '\r' || true)
if [ "$DEV_PRODUCT" != "pa3q" ] && [ "$FORCE" -ne 1 ]; then
	die "connected device '$SERIAL' reports ro.product.device='$DEV_PRODUCT' (expected 'pa3q'; pass --force to override)"
fi

mkdir -p "$OUT_DIR"
TMP_DIR=$(mktemp -d)
REMOTE_PROBE="/data/local/tmp/.pa3q-probe.$$"
REMOTE_SH_PROBE="/data/local/tmp/.pa3q-sh-probe.$$"

cleanup() {
	rm -rf "$TMP_DIR"
	if [ -n "${SERIAL:-}" ] && [ -n "${ADB:-}" ]; then
		"$ADB" -s "$SERIAL" shell "rm -f '$REMOTE_PROBE' '$REMOTE_SH_PROBE'" >/dev/null 2>&1 || true
	fi
}
trap cleanup EXIT

echo "pa3q-inspect: target=$SERIAL (ro.product.device=$DEV_PRODUCT) -> $OUT_DIR"

# Batched read-only hardware/firmware/partition/config capture
"$ADB" -s "$SERIAL" shell 'sh -s' <<'PHONE' | tr -d '\r' > "$TMP_DIR/capture.raw"
set +e

sec_begin() {
	printf '@@PA3Q_BEGIN:%s@@\n' "$1"
}

sec_end() {
	printf '@@PA3Q_END:%s@@\n' "$1"
}

sec_begin "device-props.txt"
printf '# identity & shell context\n'
id
uname -a
printf 'getenforce=%s\n' "$(getenforce 2>&1)"
printf 'which_su=%s\n' "$(which su 2>&1 || echo 'not_found')"
printf 'getconf PAGESIZE=%s\n' "$(getconf PAGESIZE 2>&1)"
printf '\n# curated properties\n'
for p in \
	ro.product.device ro.product.model ro.product.name ro.product.brand ro.product.manufacturer \
	ro.product.board ro.board.platform ro.hardware ro.hardware.egl ro.hardware.vulkan \
	ro.soc.manufacturer ro.soc.model ro.boot.bootdevice \
	ro.build.version.release ro.build.version.sdk ro.build.version.sdk_full ro.build.version.oneui \
	ro.build.version.security_patch \
	ro.build.display.id ro.build.fingerprint ro.vendor.build.fingerprint \
	ro.bootloader ro.baseband ro.build.PDA ro.build.changelist \
	ro.boot.flash.locked ro.boot.verifiedbootstate ro.boot.vbmeta.device_state \
	ro.boot.vbmeta.avb_version ro.boot.vbmeta.device ro.boot.vbmeta.digest \
	ro.boot.vbmeta.hash_alg ro.boot.vbmeta.size ro.boot.veritymode ro.boot.veritymode.managed \
	ro.boot.warranty_bit ro.boot.kg.bit ro.boot.kg.ap knox.kg.state persist.sys.knox.userinfo \
	ro.boot.slot_suffix ro.build.ab_update ro.product.ab_ota_partitions \
	ro.crypto.state sys.oem_unlock_allowed ro.debuggable ro.secure \
	ro.boot.em.did ro.boot.revision ro.boot.hypervisor.protected_vm.supported \
	ro.product.cpu.abi ro.product.cpu.abilist \
	ro.product.cpu.pagesize.max ro.product.build.no_bionic_page_size_macro \
	vendor.display.lcd_density \
	persist.vendor.qcom.bluetooth.soc ro.media.xml_variant.codecs; do
	printf '%s=%s\n' "$p" "$(getprop "$p")"
done
printf '\n# settings (read-only)\n'
for s in oem_unlock_allowed development_settings_enabled adb_enabled adb_wifi_enabled; do
	printf 'global.%s=%s\n' "$s" "$(settings get global "$s" 2>&1)"
done
pm_u0_out=$(pm list packages --user 0 -3 2>&1)
printf 'pm_user0_thirdparty_count=%s\n' "$(printf '%s\n' "$pm_u0_out" | grep -c '^package:' || true)"
if printf '%s\n' "$pm_u0_out" | grep -qiE 'Exception|Error:'; then
	printf 'pm_user0_error=%s\n' "$(printf '%s\n' "$pm_u0_out" | grep -iE 'Exception|Error:' | head -n 1)"
fi
sec_end "device-props.txt"

sec_begin "partitions.txt"
printf '# /dev/block/by-name symlinks\n'
for link in /dev/block/by-name/*; do
	[ -e "$link" ] || [ -L "$link" ] || continue
	printf '%s -> %s\n' "${link##*/}" "$(readlink "$link" 2>&1)"
done | sort
printf '\n# /proc/partitions\n'
cat /proc/partitions 2>&1
sec_end "partitions.txt"

sec_begin "cpu.txt"
printf '# sysfs cpu0..7 summary\n'
for c in /sys/devices/system/cpu/cpu[0-7]; do
	n=${c##*/}
	midr=$(cat "$c/regs/identification/midr_el1" 2>&1)
	rev=$(cat "$c/regs/identification/revidr_el1" 2>&1)
	cap=$(cat "$c/cpu_capacity" 2>&1)
	clus=$(cat "$c/topology/cluster_id" 2>&1)
	core=$(cat "$c/topology/core_id" 2>&1)
	pkg=$(cat "$c/topology/physical_package_id" 2>&1)
	fmin=$(cat "$c/cpufreq/cpuinfo_min_freq" 2>&1)
	fmax=$(cat "$c/cpufreq/cpuinfo_max_freq" 2>&1)
	printf '%s midr=%s revidr=%s cap=%s cluster=%s core=%s pkg=%s freq_khz=%s..%s\n' \
		"$n" "$midr" "$rev" "$cap" "$clus" "$core" "$pkg" "$fmin" "$fmax"
done
printf '\n# /proc/cpuinfo\n'
cat /proc/cpuinfo 2>&1
sec_end "cpu.txt"

sec_begin "kernel-config.txt"
zcat /proc/config.gz 2>&1
sec_end "kernel-config.txt"

sec_begin "cmdline.txt"
cat /proc/cmdline 2>&1
printf '\n'
sec_end "cmdline.txt"

sec_begin "reserved-memory.txt"
ls -1 /proc/device-tree/reserved-memory 2>&1 | sort
sec_end "reserved-memory.txt"

sec_begin "soc-mmio.txt"
ls -1 /sys/devices/platform/soc 2>&1 | sort
printf '\n# spmi pmics\n'
ls -1 /sys/devices/platform/soc/c42d000.qcom,spmi 2>&1 | sort
printf '\n# tsp sysfs\n'
ls -l /sys/class/sec/tsp/input 2>&1
cat /sys/class/sec/tsp/hw_param 2>&1
printf '\n'
sec_end "soc-mmio.txt"

sec_begin "fstab.qcom"
cat /vendor/etc/fstab.qcom 2>&1
sec_end "fstab.qcom"

sec_begin "display.txt"
wm size 2>&1
wm density 2>&1
printf '\n# dumpsys SurfaceFlinger (filtered)\n'
dumpsys SurfaceFlinger 2>&1 | grep -E 'Display |resolution=|VSYNC|dpi|color|PA3_' | head -n 80
printf '\n# dumpsys display (filtered)\n'
dumpsys display 2>&1 | grep -E 'DisplayDeviceInfo|mBaseDisplayInfo|DisplayModeRecord|supportedModes|activeMode|PA3_' | head -n 40
sec_end "display.txt"

sec_begin "firmware-manifest.txt"
printf '# /vendor/firmware manifest (metadata + sha256 only; binary blobs are NEVER copied)\n'
LC_ALL=C ls -ln /vendor/firmware 2>&1
printf '\n# key subsystem firmware sha256sum\n'
for f in \
	/vendor/firmware/gen80000_aqe.fw \
	/vendor/firmware/gen80000_gmu.bin \
	/vendor/firmware/gen80000_sqe.fw \
	/vendor/firmware/gen80000_zap.mbn \
	/vendor/firmware/tsp_synaptics/s3916t_pa3.bin \
	/vendor/firmware/PA3_S6E3HAF_AMB686HX01.dat \
	/vendor/firmware/max77775-fw.bin \
	/vendor/firmware/kiwi/*; do
	if [ -f "$f" ] && [ -r "$f" ]; then
		sha256sum "$f" 2>&1
	elif [ -e "$f" ]; then
		printf 'UNREADABLE %s\n' "$f"
	fi
done | sort -k2
printf '\n# /vendor/firmware_mnt permission boundary\n'
LC_ALL=C ls -ld /vendor/firmware_mnt 2>&1 || true
LC_ALL=C ls -ld /vendor/firmware_mnt/image 2>&1 || true
sec_end "firmware-manifest.txt"

sec_begin "runtime-volatile.txt"
printf 'serial=%s\n' "$(getprop ro.serialno)"
printf '\n# /proc/meminfo (top 25)\n'
head -n 25 /proc/meminfo 2>&1
printf '\n# /proc/interrupts\n'
cat /proc/interrupts 2>&1
sec_end "runtime-volatile.txt"
PHONE

# Split captured sections into OUT_DIR files
awk -v out="$OUT_DIR" '
	/^@@PA3Q_BEGIN:.*@@$/ {
		name = $0
		sub(/^@@PA3Q_BEGIN:/, "", name)
		sub(/@@$/, "", name)
		file = out "/" name
		active = 1
		printf "" > file
		next
	}
	/^@@PA3Q_END:.*@@$/ {
		if (active) close(file)
		active = 0
		next
	}
	active { print > file }
' "$TMP_DIR/capture.raw"

# Prepend host UTC capture timestamp to runtime-volatile.txt
CAPTURED_UTC=$(date -u +%Y-%m-%dT%H:%M:%SZ)
if [ -f "$OUT_DIR/runtime-volatile.txt" ]; then
	{
		printf 'captured_utc=%s\n' "$CAPTURED_UTC"
		printf 'adb_target=%s\n' "$SERIAL"
		cat "$OUT_DIR/runtime-volatile.txt"
	} > "$TMP_DIR/runtime-volatile.txt"
	mv "$TMP_DIR/runtime-volatile.txt" "$OUT_DIR/runtime-volatile.txt"
fi

# Verify all 11 capture files exist and are non-empty
for req in \
	device-props.txt partitions.txt cpu.txt kernel-config.txt cmdline.txt \
	reserved-memory.txt soc-mmio.txt fstab.qcom display.txt \
	firmware-manifest.txt runtime-volatile.txt; do
	[ -s "$OUT_DIR/$req" ] || die "captured file '$OUT_DIR/$req' is missing or empty"
done

run_shell_probe() {
	local reason=$1
	local probe_rc=0
	echo "pa3q-inspect: running POSIX shell probe on /data/local/tmp ($reason)"
	set +e
	"$ADB" -s "$SERIAL" shell "sh -s '$REMOTE_SH_PROBE' '$reason'" <<'SHELL_PROBE' | tr -d '\r' > "$OUT_DIR/probe.txt"
set +e
SH_PROBE="$1"
REASON="$2"
trap 'rm -f "$SH_PROBE"' EXIT
ok=1

classify_err() {
	case "$1" in
		*"Permission denied"*) printf 'BLOCKED(Permission_denied)' ;;
		*"Operation not permitted"*) printf 'BLOCKED(Operation_not_permitted)' ;;
		*"No such file"*) printf 'ENOENT' ;;
		*) printf 'ERR' ;;
	esac
}

printf 'probe_mode=shell reason=%s\n' "$REASON"
uid=$(id -u 2>/dev/null || echo ERR)
if [ -z "$uid" ] || [ "$uid" = "ERR" ]; then
	printf 'probe_exec=ERR uid=ERR\n'
	ok=0
else
	printf 'probe_exec=ok uid=%s\n' "$uid"
fi

tmp_out=""
if cat > "$SH_PROBE" <<'INNER'
#!/system/bin/sh
echo "tmp_exec=ok"
INNER
then
	chmod 755 "$SH_PROBE" 2>/dev/null || ok=0
	tmp_out=$("$SH_PROBE" 2>&1) || ok=0
else
	ok=0
fi
rm -f "$SH_PROBE"
if [ "$tmp_out" = "tmp_exec=ok" ]; then
	printf 'tmp_exec=ok\n'
else
	printf 'tmp_exec=err\n'
	ok=0
fi

u_sys=$(uname -s 2>/dev/null || echo ERR)
u_mach=$(uname -m 2>/dev/null || echo ERR)
u_rel=$(uname -r 2>/dev/null || echo ERR)
printf 'uname sysname=%s machine=%s release=%s\n' "$u_sys" "$u_mach" "$u_rel"
if [ "$u_mach" != "aarch64" ]; then
	ok=0
fi

for c in 0 1 2 3 4 5 6 7; do
	p="/sys/devices/system/cpu/cpu$c"
	m=$(cat "$p/regs/identification/midr_el1" 2>/dev/null || echo ERR)
	cap=$(cat "$p/cpu_capacity" 2>/dev/null || echo ERR)
	cl=$(cat "$p/topology/cluster_id" 2>/dev/null || echo ERR)
	if [ -n "$m" ] && [ "$m" != "ERR" ] && \
	   [ -n "$cap" ] && [ "$cap" != "ERR" ] && \
	   [ -n "$cl" ] && [ "$cl" != "ERR" ]; then
		cpu_st="OK"
	else
		cpu_st="ERR"
		ok=0
	fi
	printf 'cpu%s midr_el1=%s cpu_capacity=%s cluster_id=%s status=%s\n' \
		"$c" "${m:-ERR}" "${cap:-ERR}" "${cl:-ERR}" "$cpu_st"
done

for path in \
	/proc/config.gz \
	/vendor/etc/fstab.qcom \
	/vendor/firmware/gen80000_sqe.fw \
	/vendor/firmware/tsp_synaptics/s3916t_pa3.bin; do
	if err=$(head -c 4 "$path" 2>&1 >/dev/null); then
		bytes=$(head -c 4 "$path" 2>/dev/null | wc -c | tr -d ' ')
		if [ "${bytes:-0}" -gt 0 ]; then
			printf 'perm_boundary path=%s status=OK\n' "$path"
		else
			printf 'perm_boundary path=%s status=ERR_EMPTY\n' "$path"
			ok=0
		fi
	else
		printf 'perm_boundary path=%s status=%s\n' "$path" "$(classify_err "$err")"
		ok=0
	fi
done

if err=$(ls -1 /proc/device-tree/reserved-memory 2>&1 >/dev/null); then
	printf 'perm_boundary path=/proc/device-tree/reserved-memory status=OK\n'
else
	printf 'perm_boundary path=/proc/device-tree/reserved-memory status=%s\n' "$(classify_err "$err")"
	ok=0
fi

for path in /sys/firmware/fdt /proc/iomem /dev/block/by-name/boot_a; do
	if err=$(head -c 4 "$path" 2>&1 >/dev/null); then
		printf 'perm_boundary path=%s status=OK\n' "$path"
	else
		printf 'perm_boundary path=%s status=%s\n' "$path" "$(classify_err "$err")"
	fi
done

if err=$(dmesg 2>&1 >/dev/null); then
	printf 'perm_boundary path=dmesg status=OK\n'
else
	printf 'perm_boundary path=dmesg status=%s\n' "$(classify_err "$err")"
fi

if [ "$ok" -eq 1 ]; then
	printf 'probe_result=PASS\n'
	exit 0
else
	printf 'probe_result=FAIL\n'
	exit 1
fi
SHELL_PROBE
	probe_rc=$?
	set -e
	"$ADB" -s "$SERIAL" shell "rm -f '$REMOTE_SH_PROBE'" >/dev/null 2>&1 || true
	[ "$probe_rc" -eq 0 ] || die "POSIX shell probe exited with $probe_rc (see $OUT_DIR/probe.txt)"
	grep -q '^probe_result=PASS$' "$OUT_DIR/probe.txt" || die "POSIX shell probe did not report probe_result=PASS (see $OUT_DIR/probe.txt)"
	echo "pa3q-inspect: POSIX shell probe passed (rc=0) -> $OUT_DIR/probe.txt"
}

if [ "$PROBE_MODE" = "none" ]; then
	echo "pa3q-inspect: skipping /data/local/tmp probe (--no-probe)"
elif [ "$PROBE_MODE" = "shell" ]; then
	run_shell_probe "requested --shell-probe"
else
	CLANG=$(find_clang)
	LD_LLD=$(find_ld_lld || true)
	if [ -n "$CLANG" ] && [ -n "$LD_LLD" ] && [ -f "$SCRIPT_DIR/pa3q-probe.c" ]; then
		echo "pa3q-inspect: compiling pa3q-probe.c with $CLANG + $LD_LLD"
		"$CLANG" --target=aarch64-linux-gnu -ffreestanding -fno-builtin -fno-stack-protector \
			-nostdlib -static "--ld-path=$LD_LLD" -O1 -Wall -Wextra -Wl,-e,_start \
			-o "$TMP_DIR/pa3q-probe" "$SCRIPT_DIR/pa3q-probe.c"
		"$ADB" -s "$SERIAL" push "$TMP_DIR/pa3q-probe" "$REMOTE_PROBE" >/dev/null
		"$ADB" -s "$SERIAL" shell "chmod 755 '$REMOTE_PROBE'"
		set +e
		"$ADB" -s "$SERIAL" shell "'$REMOTE_PROBE'" | tr -d '\r' > "$OUT_DIR/probe.txt"
		PROBE_RC=$?
		set -e
		"$ADB" -s "$SERIAL" shell "rm -f '$REMOTE_PROBE'" >/dev/null 2>&1 || true
		[ "$PROBE_RC" -eq 0 ] || die "pa3q-probe exited with $PROBE_RC (see $OUT_DIR/probe.txt)"
		grep -q '^probe_result=PASS$' "$OUT_DIR/probe.txt" || die "pa3q-probe did not report probe_result=PASS (see $OUT_DIR/probe.txt)"
		echo "pa3q-inspect: ELF probe passed (rc=0) -> $OUT_DIR/probe.txt"
	else
		run_shell_probe "clang or ld.lld unavailable"
	fi
fi

echo "pa3q-inspect: capture complete ($OUT_DIR)"
ls -1 "$OUT_DIR"
