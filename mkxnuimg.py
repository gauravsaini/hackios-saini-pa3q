#!/usr/bin/env python3
"""
Pack a device's UEFI (with the hook that starts the XNU loader) and an optional payload
into an Android boot image.

  kernel = gzip(BootShim + UEFI FD + ["XNUP" container]) + DTB

The boot shim copies the FD to its base and the payload to PAYLOAD_BASE.

The UEFI pieces are taken from a Mu-Silicium tree built here (Mu-Silicium/, see uefi/README.md)
or, for standalone redwood only, from prebuilt/uefi/.

usage: mkxnuimg.py [--device DEVICE] [-p payload.bin] [-o out.img] [--mode RELEASE|DEBUG]

Another device (common/devices/<name>.conf, read by common/build.sh) sets these in the environment:
  UEFI_TARGET   Mu-Silicium device name (default redwood)    UEFI_FD, DTB   files to use instead
  FD_BASE, FD_SIZE, PAYLOAD_BASE                              addresses from its UEFI port's memory map
"""
import argparse, gzip, os, subprocess, sys

HERE = os.path.dirname(os.path.abspath(__file__))
MU = os.path.join(HERE, 'Mu-Silicium')
PREBUILT = os.path.join(HERE, 'prebuilt', 'uefi')
PAYLOAD_MAX = 0x04000000
REDWOOD_DEFAULTS = {
    'FD_BASE': 0x9FD00000,
    'FD_SIZE': 0x200000,
    'PAYLOAD_BASE': 0xF0000000,
}

ap = argparse.ArgumentParser()
ap.add_argument('--device', default=None)
ap.add_argument('-p', '--payload')
ap.add_argument('-o', '--output', default=None)
ap.add_argument('--mode', default='RELEASE')
args = ap.parse_args()

if args.device is not None and not args.device.strip():
    sys.exit("mkxnuimg.py: error: --device must not be empty")

env_device = os.environ.get('DEVICE', '').strip()
env_xl_device = os.environ.get('XL_DEVICE', '').strip()
device = (args.device if args.device is not None else (env_device or env_xl_device)).strip()
uefi_target = os.environ.get('UEFI_TARGET', '').strip()
conflict_err = None
if args.device is None and env_device and env_xl_device and env_device != env_xl_device:
    conflict_err = f"conflicting DEVICE={env_device!r} and XL_DEVICE={env_xl_device!r}"
    TARGET = device
elif device and uefi_target and device != uefi_target:
    conflict_err = f"conflicting --device={device!r} and UEFI_TARGET={uefi_target!r}"
    TARGET = device
else:
    TARGET = uefi_target or device or 'redwood'

if device == 'qemu-virt' or TARGET == 'qemu-virt' or os.environ.get('KIND', '').strip() == 'qemu':
    sys.exit("mkxnuimg.py: error: 'qemu-virt' does not use an Android UEFI boot image")

if args.output is None:
    args.output = os.path.join(HERE, f'xnu-{TARGET}.img')

is_redwood_implicit = (TARGET == 'redwood' and device in ('', 'redwood'))

errors = [conflict_err] if conflict_err else []


def resolve_addr(name):
    present = name in os.environ
    raw = os.environ.get(name, '').strip()
    if raw:
        try:
            val = int(raw, 0)
        except ValueError:
            errors.append(f"{name}={raw!r} is not a valid integer address")
            return None
        if val <= 0:
            errors.append(f"{name}={raw!r} ({val:#x}) must be > 0")
            return None
        return val
    if is_redwood_implicit and not present:
        return REDWOOD_DEFAULTS[name]
    errors.append(f"{name} is unset/empty (verified SM8750/device address required; refusing redwood fallback)")
    return None


FD_BASE = resolve_addr('FD_BASE')
FD_SIZE = resolve_addr('FD_SIZE')
PAYLOAD_BASE = resolve_addr('PAYLOAD_BASE')

uefi_fd_env = os.environ.get('UEFI_FD', '').strip()
dtb_env = os.environ.get('DTB', '').strip()

mu_fd = os.path.join(MU, f'Build/{TARGET}Pkg/{args.mode}_CLANGPDB/FV/SILICIUM_UEFI.fd')
fd_path = uefi_fd_env or mu_fd
have_mu_shim = os.path.isdir(os.path.join(MU, 'BootShim'))

use_prebuilt_redwood = (
    is_redwood_implicit
    and not (os.path.isfile(fd_path) and have_mu_shim)
)

if use_prebuilt_redwood:
    parts = {
        'shim': os.path.join(PREBUILT, 'BootShim.bin'),
        'fd': uefi_fd_env or os.path.join(PREBUILT, 'SILICIUM_UEFI.fd'),
        'dtb': dtb_env or os.path.join(PREBUILT, 'redwood.dtb'),
        'ramdisk': os.path.join(PREBUILT, 'ramdisk'),
        'mkbootimg': os.path.join(PREBUILT, 'mkbootimg.py'),
    }
    for label, path in parts.items():
        if not os.path.isfile(path):
            errors.append(f"missing {label}: {path}")
else:
    if not have_mu_shim:
        errors.append(f"missing Mu-Silicium/BootShim ({os.path.join(MU, 'BootShim')})")
    if not os.path.isfile(fd_path):
        errors.append(f"missing UEFI_FD / SILICIUM_UEFI.fd: {fd_path}")
    dtb_path = dtb_env or os.path.join(MU, f'Resources/DTBs/{TARGET}.dtb')
    if not os.path.isfile(dtb_path):
        errors.append(f"missing DTB: {dtb_path}")
    ramdisk_path = os.path.join(MU, 'Resources/ramdisk')
    mkbootimg_path = os.path.join(MU, 'Resources/Scripts/mkbootimg.py')
    if not os.path.isfile(ramdisk_path):
        errors.append(f"missing ramdisk: {ramdisk_path}")
    if not os.path.isfile(mkbootimg_path):
        errors.append(f"missing mkbootimg.py: {mkbootimg_path}")
    parts = {
        'shim': os.path.join(MU, 'BootShim', 'BootShim.bin'),
        'fd': fd_path,
        'dtb': dtb_path,
        'ramdisk': ramdisk_path,
        'mkbootimg': mkbootimg_path,
    }

if args.payload and not os.path.isfile(args.payload):
    errors.append(f"missing payload: {args.payload}")

if os.path.isfile(parts['fd']) and FD_SIZE is not None:
    actual_fd_size = os.path.getsize(parts['fd'])
    if actual_fd_size != FD_SIZE:
        errors.append(f"{parts['fd']} size {actual_fd_size:#x} != FD_SIZE {FD_SIZE:#x}")

if errors:
    sys.exit(f"mkxnuimg.py: error: cannot package boot image for '{TARGET}':\n  - " + "\n  - ".join(errors))

if not use_prebuilt_redwood:
    shim_dir = os.path.join(MU, 'BootShim')
    for f in ('BootShim.elf', 'BootShim.bin'):
        try:
            os.unlink(os.path.join(shim_dir, f))
        except FileNotFoundError:
            pass
    subprocess.check_call(
        ['make', 'REQUIRES_KERNEL_HEADER=1', f'FD_BASE={FD_BASE:#x}', f'FD_SIZE={FD_SIZE:#x}',
         f'CFLAGS=--target=aarch64-linux-gnu -DPAYLOAD_BASE={PAYLOAD_BASE:#x}'],
        cwd=shim_dir, stdout=subprocess.DEVNULL,
    )

with open(parts['shim'], 'rb') as f:
    shim = f.read()
with open(parts['fd'], 'rb') as f:
    fd = f.read()
if len(fd) != FD_SIZE:
    sys.exit(f"mkxnuimg.py: error: {parts['fd']} size {len(fd):#x} != FD_SIZE {FD_SIZE:#x}")

blob = shim + fd
if args.payload:
    with open(args.payload, 'rb') as f:
        data = f.read()
    # the payload file is a complete "XNUP" container (see xnuloader/mkpayload.py)
    if data[:4] != b'XNUP' or len(data) > PAYLOAD_MAX - 0x1000:
        sys.exit('mkxnuimg.py: error: bad or oversized payload')
    blob += data
    blob += b'\0' * (-len(blob) % 16)
    print(f'payload: {len(data)} bytes, bytesum={sum(data) & 0xffffffff:08x}')

with open(parts['dtb'], 'rb') as f:
    dtb = f.read()
kernel = args.output + '.kernel~'
with open(kernel, 'wb') as f:
    f.write(gzip.compress(blob, 6) + dtb)
try:
    subprocess.check_call(
        [sys.executable, parts['mkbootimg'], '--kernel', kernel, '--ramdisk', parts['ramdisk'],
         '--header_version', '1', '-o', args.output]
    )
finally:
    if os.path.exists(kernel):
        os.unlink(kernel)
print(f'{args.output}: {os.path.getsize(args.output)} bytes (shim {len(shim)}, uncompressed {len(blob)})')
