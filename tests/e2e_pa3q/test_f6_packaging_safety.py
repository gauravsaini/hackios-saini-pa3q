#!/usr/bin/env python3
"""F6: Packaging & Flashing A/B Safety (mkxnuimg.py, xl, tools/darwin-write.py)."""

from __future__ import annotations

import ast
import os
from pathlib import Path
import struct

from harness import (
    IsolatedWorkspace,
    RunContext,
    TestCase,
    adb_disconnected_env,
    adb_live_pa3q,
    env_with_lld,
    make_synthetic_dtb,
    normalize_hex,
    run_cmd,
    source_device_conf,
)


SYNTHETIC_MKBOOTIMG_PY = """\
#!/usr/bin/env python3
import argparse, struct
ap = argparse.ArgumentParser()
ap.add_argument('--kernel', required=True)
ap.add_argument('--ramdisk', required=True)
ap.add_argument('--header_version', required=True)
ap.add_argument('-o', '--output', required=True)
args = ap.parse_args()
k = open(args.kernel, 'rb').read()
r = open(args.ramdisk, 'rb').read()
hdr = bytearray(4096)
struct.pack_into('<8sII', hdr, 0, b'ANDROID!', len(k), 0x80008000)
struct.pack_into('<II', hdr, 16, len(r), 0x81000000)
struct.pack_into('<IIII', hdr, 32, 4096, int(args.header_version), 0, 0)
def pad(b): return b + b'\\0' * ((-len(b)) % 4096)
open(args.output, 'wb').write(bytes(hdr) + pad(k) + pad(r))
"""


SYNTHETIC_SHIM_MAKEFILE = (
    "all:\n"
    "\tpython3 -c \"open('BootShim.bin', 'wb').write(b'\\\\x00' * 4096)\"\n"
)


def _prepare_mkxnuimg_ws(ws: IsolatedWorkspace, fd_size: int) -> tuple[Path, Path, Path]:
    ws.copy_rel("mkxnuimg.py")
    ws.copy_rel("xnuloader")
    pre = ws.path / "prebuilt/uefi"
    pre.mkdir(parents=True, exist_ok=True)
    (pre / "BootShim.bin").write_bytes(b"\x00" * 4096)
    (pre / "ramdisk").write_bytes(b"070701" + b"\x00" * 250)
    (pre / "mkbootimg.py").write_text(SYNTHETIC_MKBOOTIMG_PY, encoding="utf-8")

    # Also populate an isolated synthetic Mu-Silicium tree so non-redwood UEFI_TARGET=pa3q
    # does not rely on prebuilt/uefi/ fallback (preserved refusal in mkxnuimg.py).
    mu_shim = ws.path / "Mu-Silicium/BootShim"
    mu_scripts = ws.path / "Mu-Silicium/Resources/Scripts"
    mu_shim.mkdir(parents=True, exist_ok=True)
    mu_scripts.mkdir(parents=True, exist_ok=True)
    (mu_shim / "Makefile").write_text(SYNTHETIC_SHIM_MAKEFILE, encoding="utf-8")
    (ws.path / "Mu-Silicium/Resources/ramdisk").write_bytes(b"070701" + b"\x00" * 250)
    (mu_scripts / "mkbootimg.py").write_text(SYNTHETIC_MKBOOTIMG_PY, encoding="utf-8")

    fd = ws.path / "pa3q_uefi.fd"
    fd.write_bytes(b"\xaa" * fd_size)
    dtb = make_synthetic_dtb(ws.path, "pa3q.dtb")
    return pre, fd, dtb


def f6_t1_01_mkxnuimg_pa3q_packs_valid_android_image_with_temp_inputs(ctx: RunContext) -> tuple[bool, str]:
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    toml_p = ctx.repo_root / "uefi/files/Resources/Configs/pa3q.toml"
    if not conf.is_file():
        return False, f"Missing M1 artifact: {conf}"
    if not toml_p.is_file():
        return False, f"Missing M2 artifact: {toml_p}"
    loader_c = (ctx.repo_root / "xnuloader/loader.c").read_text(encoding="utf-8", errors="replace")
    if "LOADER_TARGET_PA3Q" not in loader_c:
        return False, "Missing M2 artifact: LOADER_TARGET_PA3Q in xnuloader/loader.c"

    import tomllib
    res, env_vars = source_device_conf(ctx.repo_root, "pa3q")
    if res.returncode != 0:
        return False, f"load_device pa3q failed: {res.combined}"
    toml_data = tomllib.loads(toml_p.read_text(encoding="utf-8"))
    uefi_fd_cfg = toml_data.get("uefi_fd", {})
    fd_base = normalize_hex(env_vars.get("FD_BASE", "")) or uefi_fd_cfg.get("base") or 0xA0000000
    fd_size = normalize_hex(env_vars.get("FD_SIZE", "")) or uefi_fd_cfg.get("size") or 0x300000
    payload_base = normalize_hex(env_vars.get("PAYLOAD_BASE", "")) or 0xB0000000

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f6_pack_") as ws:
        _pre, fd, dtb = _prepare_mkxnuimg_ws(ws, fd_size)
        (ws.path / "xnuloader/loader.efi").unlink(missing_ok=True)
        (ws.path / "xnuloader/loader.obj").unlink(missing_ok=True)
        # Build real PA3Q loader.efi & XNUP payload
        b_env = env_with_lld()
        for var in ("PAYLOAD_BASE", "UEFI_TARGET", "DEVICE", "XL_DEVICE", "KIND", "LLD_LINK"):
            b_env.pop(var, None)
        b_env["LOADER_TARGET"] = "PA3Q"
        b_res = run_cmd(
            ["bash", str(ws.path / "xnuloader/build.sh")],
            cwd=ws.path / "xnuloader",
            env=b_env,
        )
        if b_res.returncode != 0:
            return False, f"PA3Q loader build failed: {b_res.combined}"
        payload = ws.path / "payload.bin"
        p_res = run_cmd(
            [
                "python3",
                str(ws.path / "xnuloader/mkpayload.py"),
                "-o",
                str(payload),
                f"loader.efi={ws.path}/xnuloader/loader.efi",
                "--usb",
            ]
        )
        if p_res.returncode != 0:
            return False, f"mkpayload.py failed: {p_res.combined}"

        out_img = ws.path / "pa3q-boot.img"
        mk_env = os.environ.copy()
        for var in ("DEVICE", "XL_DEVICE", "KIND"):
            mk_env.pop(var, None)
        mk_env.update(
            {
                "UEFI_TARGET": "pa3q",
                "UEFI_FD": str(fd),
                "DTB": str(dtb),
                "FD_BASE": hex(fd_base),
                "FD_SIZE": hex(fd_size),
                "PAYLOAD_BASE": hex(payload_base),
            }
        )
        mk = run_cmd(
            ["python3", str(ws.path / "mkxnuimg.py"), "-p", str(payload), "-o", str(out_img)],
            cwd=ws.path,
            env=mk_env,
        )
        if mk.returncode != 0 or not out_img.is_file():
            return False, f"mkxnuimg.py failed: {mk.combined}"
        hdr = out_img.read_bytes()[:8]
        if hdr != b"ANDROID!":
            return False, f"output image missing ANDROID! magic: {hdr!r}"
        img_size = out_img.stat().st_size
    return True, f"mkxnuimg.py packaged valid ANDROID! boot image for pa3q ({img_size} bytes)"


def f6_t1_02_mkxnuimg_pa3q_refuses_silent_redwood_fallback(ctx: RunContext) -> tuple[bool, str]:
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f6_nofb_") as ws:
        ws.copy_rel("mkxnuimg.py")
        # Populate prebuilt/uefi with redwood.dtb so we can prove UEFI_TARGET=pa3q refuses silent fallback!
        pre = ws.path / "prebuilt/uefi"
        pre.mkdir(parents=True, exist_ok=True)
        (pre / "BootShim.bin").write_bytes(b"\x00" * 4096)
        (pre / "SILICIUM_UEFI.fd").write_bytes(b"\x00" * 0x200000)
        make_synthetic_dtb(pre, "redwood.dtb")
        (pre / "ramdisk").write_bytes(b"070701" + b"\x00" * 250)
        (pre / "mkbootimg.py").write_text(SYNTHETIC_MKBOOTIMG_PY, encoding="utf-8")

        out_img = ws.path / "pa3q-bad.img"
        env = os.environ.copy()
        for var in ("DEVICE", "XL_DEVICE", "KIND", "FD_BASE", "FD_SIZE", "PAYLOAD_BASE", "UEFI_FD", "DTB"):
            env.pop(var, None)
        env["UEFI_TARGET"] = "pa3q"
        res = run_cmd(["python3", str(ws.path / "mkxnuimg.py"), "-o", str(out_img)], cwd=ws.path, env=env)
        if res.returncode == 0 or out_img.exists():
            return False, "SAFETY VIOLATION: mkxnuimg.py with UEFI_TARGET=pa3q silently fell back to prebuilt/uefi/redwood.dtb"
        if "pa3q" not in res.combined.lower() and "dtb" not in res.combined.lower() and "uefi" not in res.combined.lower():
            return False, f"missing-input error lacked actionable pa3q diagnostic: {res.combined}"
    return True, f"mkxnuimg.py UEFI_TARGET=pa3q refused silent redwood fallback (rc={res.returncode})"


def f6_t1_03_xl_state_pa3q_live_android(ctx: RunContext) -> tuple[bool, str]:
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    if not conf.is_file():
        return False, f"Missing M1 artifact: {conf}"
    ok_adb, msg_adb, _ = adb_live_pa3q()
    if not ok_adb:
        return False, f"Live ADB unavailable: {msg_adb}"

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f6_xl_") as ws:
        ws.copy_rel("xl")
        ws.copy_rel("common")
        env = os.environ.copy()
        env["XL_DEVICE"] = "pa3q"
        res = run_cmd(["bash", str(ws.path / "xl"), "state"], cwd=ws.path, env=env, timeout=20)
        if res.returncode != 0:
            return False, f"XL_DEVICE=pa3q ./xl state failed (rc={res.returncode}): {res.combined}"
        if res.stdout.strip() != "android":
            return False, f"expected 'android' from xl state, got {res.stdout!r}"
    return True, "XL_DEVICE=pa3q ./xl state returned 'android' cleanly"


def f6_t1_04_xl_pa3q_loads_profile_and_ab_partition_awareness(ctx: RunContext) -> tuple[bool, str]:
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    if not conf.is_file():
        return False, f"Missing M1 artifact: {conf}"
    xl_text = (ctx.repo_root / "xl").read_text(encoding="utf-8", errors="replace")
    if "BOOT_PARTITION" not in xl_text and "boot_a" not in xl_text and "AB_SLOTS" not in xl_text:
        return False, "xl still hardcodes non-A/B /dev/block/by-name/boot without A/B BOOT_PARTITION/AB_SLOTS awareness"

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f6_xlhelp_") as ws:
        ws.copy_rel("xl")
        ws.copy_rel("common")
        env = os.environ.copy()
        env["XL_DEVICE"] = "pa3q"
        res = run_cmd(["bash", str(ws.path / "xl"), "--help"], cwd=ws.path, env=env, timeout=15)
        if res.returncode != 0:
            return False, f"XL_DEVICE=pa3q ./xl --help failed (rc={res.returncode}): {res.combined}"
        if "xl" not in res.stdout.lower():
            return False, f"unexpected xl help output: {res.stdout}"
    return True, "xl loads pa3q profile cleanly and supports A/B boot partition safety"


def _darwin_write_maps_pa3q_to_sda38(dw_text: str) -> tuple[bool, str]:
    """Inspect DEVICES dict literal via ast.parse without being fooled by comments."""
    try:
        tree = ast.parse(dw_text)
    except SyntaxError as exc:
        return True, f"tools/darwin-write.py syntax error: {exc}"
    for node in tree.body:
        val: ast.expr | None = None
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == "DEVICES" for t in node.targets):
                val = node.value
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == "DEVICES":
                val = node.value
        if isinstance(val, ast.Dict):
            for k_node, v_node in zip(val.keys, val.values):
                if not (isinstance(k_node, ast.Constant) and k_node.value == "pa3q") or v_node is None:
                    continue
                if isinstance(v_node, ast.Call):
                    for kw in v_node.keywords:
                        if kw.arg == "partn" and isinstance(kw.value, ast.Constant) and kw.value.value == 38:
                            return True, "DEVICES['pa3q'] maps to partn=38 (sda38)"
                elif isinstance(v_node, ast.Dict):
                    for dk, dv in zip(v_node.keys, v_node.values):
                        if isinstance(dk, ast.Constant) and dk.value == "partn" and isinstance(dv, ast.Constant) and dv.value == 38:
                            return True, "DEVICES['pa3q'] maps to partn=38 (sda38)"
                for sub in ast.walk(v_node):
                    if isinstance(sub, ast.Constant) and isinstance(sub.value, str) and "sda38" in sub.value.lower():
                        return True, f"DEVICES['pa3q'] references sda38 ({sub.value!r})"
    return False, "DEVICES does not map pa3q to partn=38 / sda38"


def f6_t1_05_darwin_write_refuses_z3q_sda38_on_pa3q(ctx: RunContext) -> tuple[bool, str]:
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f6_dw_") as ws:
        ws.copy_rel("tools/darwin-write.py")
        env = os.environ.copy()
        env["XL_DEVICE"] = "pa3q"
        res = run_cmd(["python3", str(ws.path / "tools/darwin-write.py"), "check"], cwd=ws.path, env=env)
        if res.returncode == 0:
            return False, "darwin-write.py check unexpectedly returned 0 for XL_DEVICE=pa3q"
        low = res.combined.lower()
        if "pa3q" not in low:
            return False, f"darwin-write.py refusal did not name pa3q: {res.combined}"
        # Verify tools/darwin-write.py DEVICES dict literal does not map pa3q to sda38 (partn=38)
        dw_text = (ctx.repo_root / "tools/darwin-write.py").read_text(encoding="utf-8", errors="replace")
        bad_map, reason = _darwin_write_maps_pa3q_to_sda38(dw_text)
        if bad_map:
            return False, f"SAFETY VIOLATION: tools/darwin-write.py mapped pa3q to z3q sda38 ({reason})"
    return True, f"tools/darwin-write.py safely refused pa3q writes without z3q sda38 assumptions (rc={res.returncode})"


def f6_t2_01_mkxnuimg_rejects_bad_and_oversized_payload(ctx: RunContext) -> tuple[bool, str]:
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f6_badpay_") as ws:
        _pre, fd, dtb = _prepare_mkxnuimg_ws(ws, 0x200000)
        bad_pay = ws.path / "bad.bin"
        bad_pay.write_bytes(b"NOT_XNUP_12345678")
        big_pay = ws.path / "big.bin"
        big_pay.write_bytes(b"XNUP" + b"\x00" * (0x04000000))

        env = os.environ.copy()
        for var in ("DEVICE", "XL_DEVICE", "KIND", "PAYLOAD_BASE"):
            env.pop(var, None)
        env.update(
            {
                "UEFI_TARGET": "redwood",
                "UEFI_FD": str(fd),
                "DTB": str(dtb),
                "FD_BASE": "0x9FD00000",
                "FD_SIZE": "0x200000",
            }
        )
        o1 = ws.path / "o1.img"
        o2 = ws.path / "o2.img"
        r1 = run_cmd(["python3", str(ws.path / "mkxnuimg.py"), "-p", str(bad_pay), "-o", str(o1)], cwd=ws.path, env=env)
        r2 = run_cmd(["python3", str(ws.path / "mkxnuimg.py"), "-p", str(big_pay), "-o", str(o2)], cwd=ws.path, env=env)
        if r1.returncode == 0 or r2.returncode == 0:
            return False, f"mkxnuimg.py accepted invalid/oversized payload: r1={r1.returncode}, r2={r2.returncode}"
        if "bad or oversized payload" not in r1.combined.lower():
            return False, f"unexpected error for non-XNUP payload: {r1.combined}"
        if "bad or oversized payload" not in r2.combined.lower():
            return False, f"unexpected error for oversized payload: {r2.combined}"
        if o1.exists() or o2.exists():
            return False, f"mkxnuimg.py left output image(s) behind on payload failure: o1={o1.exists()}, o2={o2.exists()}"
    return True, "mkxnuimg.py rejected non-XNUP and oversized payloads cleanly"


def f6_t2_02_mkxnuimg_rejects_fd_size_mismatch(ctx: RunContext) -> tuple[bool, str]:
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f6_fdsize_") as ws:
        _pre, fd, dtb = _prepare_mkxnuimg_ws(ws, 0x100000)  # wrong size vs FD_SIZE=0x300000
        env = os.environ.copy()
        for var in ("DEVICE", "XL_DEVICE", "KIND"):
            env.pop(var, None)
        env.update(
            {
                "UEFI_TARGET": "pa3q",
                "UEFI_FD": str(fd),
                "DTB": str(dtb),
                "FD_BASE": "0xA0000000",
                "FD_SIZE": "0x300000",
                "PAYLOAD_BASE": "0xB0000000",
            }
        )
        res = run_cmd(["python3", str(ws.path / "mkxnuimg.py"), "-o", str(ws.path / "o.img")], cwd=ws.path, env=env)
        if res.returncode == 0:
            return False, "mkxnuimg.py accepted FD whose size != FD_SIZE"
        if "!= FD_SIZE" not in res.combined or "0x100000" not in res.combined or "0x300000" not in res.combined:
            return False, f"mkxnuimg.py failed without expected FD size-mismatch diagnostic: {res.combined}"
    return True, f"mkxnuimg.py rejected FD size mismatch cleanly (rc={res.returncode})"


def f6_t2_03_xl_state_disconnected_reports_absent(ctx: RunContext) -> tuple[bool, str]:
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    if not conf.is_file():
        return False, f"Missing M1 artifact: {conf}"
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f6_xlabs_") as ws:
        ws.copy_rel("xl")
        ws.copy_rel("common")
        env = adb_disconnected_env()
        env["XL_DEVICE"] = "pa3q"
        res = run_cmd(["bash", str(ws.path / "xl"), "state"], cwd=ws.path, env=env, timeout=20)
        if res.returncode != 0:
            return False, f"XL_DEVICE=pa3q ./xl state failed when disconnected (rc={res.returncode}): {res.combined}"
        if res.stdout.strip() != "absent":
            return False, f"expected 'absent' for disconnected ANDROID_SERIAL, got {res.stdout!r}"
    return True, "XL_DEVICE=pa3q ./xl state reported 'absent' cleanly with disconnected ANDROID_SERIAL"


def f6_t2_04_xl_restore_boot_missing_arg_fails(ctx: RunContext) -> tuple[bool, str]:
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    if not conf.is_file():
        return False, f"Missing M1 artifact: {conf}"
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f6_xlrb_") as ws:
        ws.copy_rel("xl")
        ws.copy_rel("common")
        env = adb_disconnected_env()
        env["XL_DEVICE"] = "pa3q"
        res = run_cmd(["bash", str(ws.path / "xl"), "restore-boot"], cwd=ws.path, env=env, timeout=15)
        if res.returncode == 0:
            return False, "xl restore-boot with missing arg unexpectedly exited 0"
        if "usage:" not in res.combined.lower():
            return False, f"unexpected error output (expected usage): {res.combined}"
    return True, "xl restore-boot with missing file argument exited non-zero with usage"


def f6_t2_05_darwin_write_refuses_write_without_guard(ctx: RunContext) -> tuple[bool, str]:
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f6_dwref_") as ws:
        ws.copy_rel("tools/darwin-write.py")
        ws.copy_rel("common")
        dummy = ws.path / "dummy.img"
        dummy.write_bytes(b"\x00" * 4096)
        env1 = adb_disconnected_env()
        env1.pop("DEVICE", None)
        env1["XL_DEVICE"] = "z3q"
        env1.pop("DARWIN_WRITE", None)
        r1 = run_cmd(["python3", str(ws.path / "tools/darwin-write.py"), "write", str(dummy), "2042368"], cwd=ws.path, env=env1)

        env2 = adb_disconnected_env()
        env2.pop("DEVICE", None)
        env2["XL_DEVICE"] = "pa3q"
        env2["DARWIN_WRITE"] = "yes"
        r2 = run_cmd(["python3", str(ws.path / "tools/darwin-write.py"), "write", str(dummy), "2042368"], cwd=ws.path, env=env2)
        if r1.returncode != 2 or "refused" not in r1.combined.lower():
            return False, f"darwin-write.py z3q disconnected/unguarded write unexpected result (rc={r1.returncode}): {r1.combined}"
        if r2.returncode != 2 or "pa3q" not in r2.combined.lower() or "forbidden" not in r2.combined.lower():
            return False, f"darwin-write.py pa3q A/B guard unexpected result (rc={r2.returncode}): {r2.combined}"
    return True, f"darwin-write.py refused unguarded z3q write (rc={r1.returncode}) and pa3q write (rc={r2.returncode})"


STUB_MULTI_ADB = """\
#!/bin/sh
mode="${MOCK_ADB_MODE:-multi_pa3q}"
if [ "$1" = "devices" ] && [ "$2" = "-l" ]; then
    echo "* daemon not running; starting now at tcp:5037"
    echo "* daemon started successfully"
    echo "List of devices attached"
    case "$mode" in
        multi_pa3q)
            echo "emulator-5554          device product:sdk_gphone64_arm64 model:sdk_gphone64_arm64 device:emu64a transport_id:1"
            echo "R5CY13MJ2KF-tls        device product:pa3qxxx model:SM_S938B device:pa3q transport_id:2"
            ;;
        multi_nopa3q)
            echo "emulator-5554          device product:sdk_gphone64_arm64 model:sdk_gphone64_arm64 device:emu64a transport_id:1"
            echo "other-dev-01           device product:other model:Other device:other transport_id:3"
            ;;
        multi_z3q)
            echo "emulator-5554          device product:sdk_gphone64_arm64 model:sdk_gphone64_arm64 device:emu64a transport_id:1"
            echo "Z3Q-9999               recovery usb:1-1 product:z3qxxx model:SM_G988N device:z3q transport_id:4"
            ;;
    esac
    exit 0
fi
if [ "$1" != "-s" ]; then
    echo "error: more than one device/emulator" >&2
    exit 1
fi
serial="$2"
shift 2
if [ "$1" = "get-state" ]; then
    case "$mode:$serial" in
        multi_pa3q:R5CY13MJ2KF-tls) echo "device"; exit 0 ;;
        multi_z3q:Z3Q-9999) echo "recovery"; exit 0 ;;
        *) echo "error: device '$serial' not found" >&2; exit 1 ;;
    esac
fi
if [ "$1" = "shell" ] && [ "$2" = "getprop" ] && [ "$3" = "ro.boot.flash.locked" ]; then
    case "$mode:$serial" in
        multi_pa3q:R5CY13MJ2KF-tls) echo "1"; exit 0 ;;
        *) exit 1 ;;
    esac
fi
exit 1
"""


def f6_t2_06_xl_multi_device_adb_serial_resolution(ctx: RunContext) -> tuple[bool, str]:
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f6_xlmulti_") as ws:
        ws.copy_rel("xl")
        ws.copy_rel("common")
        stub_dir = ws.path / "stub_bin"
        stub_dir.mkdir()
        stub_adb = stub_dir / "adb"
        stub_adb.write_text(STUB_MULTI_ADB, encoding="utf-8")
        stub_adb.chmod(0o755)
        # Stub fastboot that reports no fastboot device so xl state goes to adb path
        stub_fb = stub_dir / "fastboot"
        stub_fb.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        stub_fb.chmod(0o755)

        base_env = os.environ.copy()
        base_env.pop("ANDROID_SERIAL", None)
        base_env["PATH"] = f"{stub_dir}:{base_env.get('PATH', '')}"

        # 1. multi_pa3q with ANDROID_SERIAL unset -> resolves pa3q serial, returns android
        e1 = {**base_env, "XL_DEVICE": "pa3q", "MOCK_ADB_MODE": "multi_pa3q"}
        r1 = run_cmd(["bash", str(ws.path / "xl"), "state"], cwd=ws.path, env=e1, timeout=15)
        if r1.returncode != 0 or r1.stdout.strip() != "android":
            return False, f"xl state failed under multi-device pa3q (rc={r1.returncode}): {r1.combined!r}"

        # 2. multi_pa3q xl enter still refuses odin AND populates ro.boot.flash.locked=1 via -s <serial>
        r2 = run_cmd(["bash", str(ws.path / "xl"), "enter"], cwd=ws.path, env=e1, timeout=15)
        if r2.returncode == 0 or "BOOT_VIA=odin" not in r2.combined or "ro.boot.flash.locked=1" not in r2.combined:
            return False, f"xl enter multi-device refusal unexpected (rc={r2.returncode}): {r2.combined!r}"

        # 3. multi_nopa3q with ANDROID_SERIAL unset -> returns absent cleanly
        e3 = {**base_env, "XL_DEVICE": "pa3q", "MOCK_ADB_MODE": "multi_nopa3q"}
        r3 = run_cmd(["bash", str(ws.path / "xl"), "state"], cwd=ws.path, env=e3, timeout=15)
        if r3.returncode != 0 or r3.stdout.strip() != "absent":
            return False, f"xl state should return 'absent' when no pa3q connected (rc={r3.returncode}): {r3.combined!r}"

        # 4. non-pa3q device (z3q in TWRP recovery) under multi-device adb -> returns recovery
        e4 = {**base_env, "XL_DEVICE": "z3q", "MOCK_ADB_MODE": "multi_z3q"}
        r4 = run_cmd(["bash", str(ws.path / "xl"), "state"], cwd=ws.path, env=e4, timeout=15)
        if r4.returncode != 0 or r4.stdout.strip() != "recovery":
            return False, f"xl state failed for non-pa3q z3q recovery (rc={r4.returncode}): {r4.combined!r}"

        # 5. ANDROID_SERIAL explicit override is respected
        e5 = {**base_env, "XL_DEVICE": "pa3q", "MOCK_ADB_MODE": "multi_pa3q", "ANDROID_SERIAL": "R5CY13MJ2KF-tls"}
        r5 = run_cmd(["bash", str(ws.path / "xl"), "state"], cwd=ws.path, env=e5, timeout=15)
        if r5.returncode != 0 or r5.stdout.strip() != "android":
            return False, f"xl state failed with explicit ANDROID_SERIAL (rc={r5.returncode}): {r5.combined!r}"

    return True, "xl resolves -s <serial> under multi-device ADB for pa3q, non-pa3q, absent, and ANDROID_SERIAL"


TESTS: list[TestCase] = [
    TestCase("F6_T1_01", 1, "F6", "mkxnuimg.py pa3q packs ANDROID! image with temp DTB/FD & PA3Q payload", f6_t1_01_mkxnuimg_pa3q_packs_valid_android_image_with_temp_inputs),
    TestCase("F6_T1_02", 1, "F6", "mkxnuimg.py pa3q refuses silent prebuilt redwood fallback", f6_t1_02_mkxnuimg_pa3q_refuses_silent_redwood_fallback),
    TestCase("F6_T1_03", 1, "F6", "XL_DEVICE=pa3q ./xl state reports android on live phone", f6_t1_03_xl_state_pa3q_live_android),
    TestCase("F6_T1_04", 1, "F6", "xl loads pa3q profile & enforces A/B partition awareness", f6_t1_04_xl_pa3q_loads_profile_and_ab_partition_awareness),
    TestCase("F6_T1_05", 1, "F6", "tools/darwin-write.py refuses z3q sda38 assumptions on pa3q", f6_t1_05_darwin_write_refuses_z3q_sda38_on_pa3q),
    TestCase("F6_T2_01", 2, "F6", "mkxnuimg.py rejects non-XNUP & oversized payloads", f6_t2_01_mkxnuimg_rejects_bad_and_oversized_payload),
    TestCase("F6_T2_02", 2, "F6", "mkxnuimg.py rejects SILICIUM_UEFI.fd size != FD_SIZE", f6_t2_02_mkxnuimg_rejects_fd_size_mismatch),
    TestCase("F6_T2_03", 2, "F6", "XL_DEVICE=pa3q ./xl state disconnected reports absent", f6_t2_03_xl_state_disconnected_reports_absent),
    TestCase("F6_T2_04", 2, "F6", "XL_DEVICE=pa3q ./xl restore-boot missing arg fails with usage", f6_t2_04_xl_restore_boot_missing_arg_fails),
    TestCase("F6_T2_05", 2, "F6", "tools/darwin-write.py refuses writes without DARWIN_WRITE=yes or on pa3q", f6_t2_05_darwin_write_refuses_write_without_guard),
    TestCase("F6_T2_06", 2, "F6", "xl resolves -s <serial> under multi-device ADB without bare adb failures", f6_t2_06_xl_multi_device_adb_serial_resolution),
]
