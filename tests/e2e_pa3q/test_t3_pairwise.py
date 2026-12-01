#!/usr/bin/env python3
"""Tier 3: 10 Pairwise Cross-Feature Integration Tests covering all F1..F9 pairs."""

from __future__ import annotations

import os
import re
import struct
import tomllib

from harness import (
    IsolatedWorkspace,
    RunContext,
    SkipTest,
    TARGET_REMOTE_URL,
    TestCase,
    adb_disconnected_env,
    adb_live_pa3q,
    c_compile_and_run,
    c_syntax_check,
    env_with_lld,
    git_status_porcelain,
    make_synthetic_dtb,
    normalize_hex,
    parse_xnup,
    run_cmd,
    source_device_conf,
    verify_pe32_efi,
)
from test_f1_adb_capture import _get_live_capture
from test_f5_uefi_pa3qpkg import (
    EDK2_SHIM_HEADER,
    PA3Q_EPHEMERAL_MEMMAP_DEFINES,
    _parse_memory_map_declarations,
    _parse_memory_map_entries,
    verify_pa3q_devicebuild_prebuild,
)
from test_f6_packaging_safety import _prepare_mkxnuimg_ws
from test_f7_xnu_gating import (
    _extract_c_function,
    _strip_c_comments,
    _verify_redwood_ufs_pa3q_guards,
)


def t3_01_f1_f2_capture_matches_live_probe(ctx: RunContext) -> tuple[bool, str]:
    ok_adb, msg_adb, props = adb_live_pa3q()
    if not ok_adb:
        return False, f"Live ADB unavailable: {msg_adb}"
    ok_cap, msg_cap, blob = _get_live_capture(ctx)
    if not ok_cap:
        return False, msg_cap

    probe_res = run_cmd(
        [
            "adb",
            "-s",
            props["serial"],
            "shell",
            "ls -d /sys/devices/system/cpu/cpu[0-7] | wc -l; "
            "cat /sys/devices/system/cpu/cpu0/regs/identification/midr_el1; "
            "cat /sys/devices/system/cpu/cpu7/regs/identification/midr_el1",
        ]
    )
    if probe_res.returncode != 0:
        return False, f"live probe failed: {probe_res.combined}"
    lines = [ln.strip() for ln in probe_res.stdout.splitlines() if ln.strip()]
    if len(lines) < 3 or lines[0] != "8":
        return False, f"unexpected CPU probe output: {probe_res.stdout}"
    midr0 = lines[1].lower().replace("0x00000000", "0x")
    midr7 = lines[2].lower().replace("0x00000000", "0x")
    low = blob.lower()
    if props["model"].lower() not in low or midr0.removeprefix("0x") not in low or midr7.removeprefix("0x") not in low:
        return False, f"F1 capture disagrees with F2 live probe ({midr0}, {midr7})"
    return True, "F1 capture and F2 live device probe agree on SM-S938B, 8 CPUs, and Oryon MIDRs"


def t3_02_f1_f3_live_device_matches_pa3q_conf(ctx: RunContext) -> tuple[bool, str]:
    ok_adb, msg_adb, props = adb_live_pa3q()
    if not ok_adb:
        return False, f"Live ADB unavailable: {msg_adb}"
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    if not conf.is_file():
        return False, f"Missing M1 artifact: {conf}"
    res, env_vars = source_device_conf(ctx.repo_root, "pa3q")
    if res.returncode != 0:
        return False, f"load_device pa3q failed: {res.combined}"

    disp = run_cmd(["adb", "-s", props["serial"], "shell", "wm size && ls /dev/block/by-name/boot_a"])
    if disp.returncode != 0 or "1440x3120" not in disp.stdout or "boot_a" not in disp.stdout:
        return False, f"live ADB display/slot check failed: {disp.combined}"
    if (
        env_vars.get("FB_WIDTH") != "1440"
        or env_vars.get("FB_HEIGHT") != "3120"
        or env_vars.get("CORES") != "8"
        or normalize_hex(env_vars.get("SMALL_CORES", "")) != 0x3F
        or env_vars.get("BOOT_PARTITION") != "boot_a"
    ):
        return False, f"pa3q.conf diverges from live device hardware: {env_vars}"
    return True, "F1 live hardware (1440x3120, 8 cores, 6+2 Oryon, boot_a) matches F3 pa3q.conf"


def t3_03_f3_f4_common_build_produces_matching_pa3q_efi(ctx: RunContext) -> tuple[bool, str]:
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    if not conf.is_file():
        return False, f"Missing M1 artifact: {conf}"
    loader_c = (ctx.repo_root / "xnuloader/loader.c").read_text(encoding="utf-8", errors="replace")
    if "LOADER_TARGET_PA3Q" not in loader_c:
        return False, "Missing M2 artifact: LOADER_TARGET_PA3Q in xnuloader/loader.c"

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t3_34_") as ws:
        ws.copy_rel("common")
        ws.copy_rel("xnuloader")
        (ws.path / "xnuloader/loader.efi").unlink(missing_ok=True)
        (ws.path / "xnuloader/loader.obj").unlink(missing_ok=True)
        env = env_with_lld()
        for var in ("PAYLOAD_BASE", "LOADER_TARGET", "UEFI_TARGET", "DEVICE", "XL_DEVICE", "KIND", "LLD_LINK"):
            env.pop(var, None)
        env["SKIP"] = "kernel images boot"
        res = run_cmd(["bash", str(ws.path / "common/build.sh"), "pa3q"], cwd=ws.path, env=env)
        if res.returncode != 0:
            return False, f"common/build.sh pa3q failed: {res.combined}"
        efi_path = ws.path / "xnuloader/loader.efi"
        ok_efi, msg_efi = verify_pe32_efi(efi_path)
        if not ok_efi:
            return False, msg_efi
        if b"pa3q" not in efi_path.read_bytes():
            return False, (
                "common/build.sh pa3q built loader.efi without pa3q platform bytes "
                "(LOADER_TARGET_PA3Q / platform_pa3q not compiled into loader.efi)"
            )
    return True, f"F3 common/build.sh pa3q chained cleanly into F4 xnuloader PE32+ EFI ({msg_efi})"


def t3_04_f4_f5_memory_map_and_loader_image_base_consistent(ctx: RunContext) -> tuple[bool, str]:
    pkg = ctx.repo_root / "uefi/files/Platforms/Samsung/pa3qPkg"
    toml_path = ctx.repo_root / "uefi/files/Resources/Configs/pa3q.toml"
    memmap_c = pkg / "Library/MemoryMapLib/MemoryMapLib.c"
    configmap_c = pkg / "Library/ConfigurationMapLib/ConfigurationMapLib.c"
    fdf_path = pkg / "pa3q.fdf"
    devbuild_path = pkg / "DeviceBuild.py"
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    build_sh = ctx.repo_root / "xnuloader/build.sh"
    loader_c_path = ctx.repo_root / "xnuloader/loader.c"
    for p in (toml_path, memmap_c, configmap_c, fdf_path, devbuild_path, conf, build_sh, loader_c_path):
        if not p.is_file():
            return False, f"Missing artifact: {p}"

    build_sh_text = build_sh.read_text(encoding="utf-8", errors="replace")
    m_base = re.search(r"/base:(0x[0-9a-fA-F]+)", build_sh_text)
    if not m_base:
        return False, "xnuloader/build.sh missing lld-link /base:0x... ImageBase"
    loader_base = int(m_base.group(1), 16)
    if loader_base != 0xA1000000:
        return False, f"unexpected xnuloader/build.sh ImageBase: {hex(loader_base)} (expected 0xa1000000)"

    loader_c_text = loader_c_path.read_text(encoding="utf-8", errors="replace")
    m_payload_guard = re.search(
        r"#ifdef\s+LOADER_TARGET_PA3Q\s+#define\s+PAYLOAD_BASE\s+0ULL\b",
        loader_c_text,
    )
    if not m_payload_guard:
        return False, "xnuloader/loader.c under #ifdef LOADER_TARGET_PA3Q must define PAYLOAD_BASE 0ULL"

    raw_toml = toml_path.read_text(encoding="utf-8")
    try:
        toml_data = tomllib.loads(raw_toml)
    except tomllib.TOMLDecodeError as exc:
        return False, f"pa3q.toml invalid TOML: {exc}"
    active_toml_lines = [
        ln.strip().lower()
        for ln in raw_toml.splitlines()
        if ln.strip() and not ln.strip().startswith("#")
    ]
    for forbidden in ("0x9fc00000", "0x9fd00000", "0xf0000000"):
        if any(forbidden in ln for ln in active_toml_lines):
            return False, f"pa3q.toml contains active SM8250 literal {forbidden}"

    res, env_vars = source_device_conf(ctx.repo_root, "pa3q")
    if res.returncode != 0:
        return False, f"load_device pa3q failed: {res.combined}"
    raw_fd_base = env_vars.get("FD_BASE", "").strip()
    raw_fd_size = env_vars.get("FD_SIZE", "").strip()
    if bool(raw_fd_base) != bool(raw_fd_size):
        return False, f"pa3q.conf has partial FD bounds: FD_BASE={raw_fd_base!r}, FD_SIZE={raw_fd_size!r}"
    forbidden_sm8250 = {0x9FC00000, 0x9FD00000, 0xF0000000}
    for key in ("FD_BASE", "FD_SIZE", "PAYLOAD_BASE"):
        val_str = env_vars.get(key, "").strip()
        if val_str:
            val_int = normalize_hex(val_str)
            if val_int is None or val_int <= 0:
                return False, f"pa3q.conf invalid {key}={val_str!r}"
            if val_int in forbidden_sm8250:
                return False, f"pa3q.conf uses forbidden SM8250 literal {key}={hex(val_int)}"

    memmap_text = memmap_c.read_text(encoding="utf-8", errors="replace")
    decls = _parse_memory_map_declarations(memmap_text)
    if len(decls) < 18:
        return False, f"MemoryMapLib.c expected >= 18 declarations, got {len(decls)}"
    fd_decls = [d for d in decls if d[0] == "UEFI FD"]
    payload_decls = [d for d in decls if d[0] == "XNU Payload"]
    if len(fd_decls) != 1 or len(payload_decls) != 1:
        return False, f"MemoryMapLib.c expected single 'UEFI FD' & 'XNU Payload', got {fd_decls}, {payload_decls}"
    for name, base_expr, _size_expr, _mtype in decls:
        b = normalize_hex(base_expr)
        if b is not None:
            if b in forbidden_sm8250:
                return False, f"MemoryMapLib.c uses forbidden SM8250 base {hex(b)} for {name!r}"
            if b == loader_base:
                return False, f"MemoryMapLib.c base {hex(b)} for {name!r} equals loader_base"

    loader_end = loader_base + 0x10000
    entries = _parse_memory_map_entries(memmap_text)
    for name, base, size, mtype in entries:
        if mtype == "Reserv" and base < loader_end and loader_base < base + size:
            return False, f"xnuloader ImageBase [{hex(loader_base)}..{hex(loader_end)}) overlaps numeric Reserv region {name} [{hex(base)}..{hex(base + size)})"

    _fd_name, mem_fd_base_expr, mem_fd_size_expr, _mem_fd_type = fd_decls[0]
    _pl_name, mem_pl_base_expr, mem_pl_size_expr, _mem_pl_type = payload_decls[0]

    ephemeral_defines = list(PA3Q_EPHEMERAL_MEMMAP_DEFINES)
    if "uefi_fd" in toml_data:
        fd_base = toml_data["uefi_fd"].get("base")
        fd_size = toml_data["uefi_fd"].get("size")
        if (
            isinstance(fd_base, bool)
            or isinstance(fd_size, bool)
            or not isinstance(fd_base, int)
            or not isinstance(fd_size, int)
            or fd_base <= 0
            or fd_size <= 0
        ):
            return False, f"pa3q.toml [uefi_fd] invalid base/size: {toml_data['uefi_fd']}"
        if fd_base in forbidden_sm8250 or fd_size in forbidden_sm8250:
            return False, f"pa3q.toml [uefi_fd] uses forbidden SM8250 value: {toml_data['uefi_fd']}"
        if fd_base < loader_end and loader_base < fd_base + fd_size:
            return False, f"xnuloader ImageBase [{hex(loader_base)}..{hex(loader_end)}) overlaps [uefi_fd] [{hex(fd_base)}..{hex(fd_base + fd_size)})"
        if raw_fd_base and raw_fd_size:
            if normalize_hex(raw_fd_base) != fd_base or normalize_hex(raw_fd_size) != fd_size:
                return False, f"pa3q.conf FD ({raw_fd_base}, {raw_fd_size}) != pa3q.toml ({hex(fd_base)}, {hex(fd_size)})"
        numeric_ok = any(n == "UEFI FD" and b == fd_base and s == fd_size for n, b, s, _m in entries)
        symbolic_ok = (
            "#ifndef PA3Q_MEMMAP_VERIFIED" in memmap_text
            and mem_fd_base_expr == "PA3Q_FD_BASE"
            and mem_fd_size_expr == "PA3Q_FD_SIZE"
        )
        if not (numeric_ok or symbolic_ok):
            return False, f"MemoryMapLib.c 'UEFI FD' ({mem_fd_base_expr}, {mem_fd_size_expr}) inconsistent with pa3q.toml ({hex(fd_base)}, {hex(fd_size)})"
        ephemeral_defines = [
            d for d in ephemeral_defines if not d.startswith("PA3Q_FD_BASE=") and not d.startswith("PA3Q_FD_SIZE=")
        ] + [f"PA3Q_FD_BASE={hex(fd_base)}", f"PA3Q_FD_SIZE={hex(fd_size)}"]
    else:
        if "#[uefi_fd]" not in raw_toml or "UNVERIFIED" not in raw_toml or "uefiplat.cfg" not in raw_toml:
            return False, "pa3q.toml omits [uefi_fd] without #[uefi_fd] / UNVERIFIED / uefiplat.cfg boundary markers"
        if raw_fd_base or raw_fd_size:
            return False, f"pa3q.conf defines FD_BASE/FD_SIZE ({raw_fd_base!r}, {raw_fd_size!r}) while pa3q.toml omits [uefi_fd]"
        if mem_fd_base_expr != "PA3Q_FD_BASE" or mem_fd_size_expr != "PA3Q_FD_SIZE":
            return False, f"MemoryMapLib.c 'UEFI FD' must use (PA3Q_FD_BASE, PA3Q_FD_SIZE), got ({mem_fd_base_expr!r}, {mem_fd_size_expr!r})"
        if mem_pl_base_expr != "PA3Q_PAYLOAD_BASE" or mem_pl_size_expr != "PA3Q_PAYLOAD_SIZE":
            return False, f"MemoryMapLib.c 'XNU Payload' must use (PA3Q_PAYLOAD_BASE, PA3Q_PAYLOAD_SIZE), got ({mem_pl_base_expr!r}, {mem_pl_size_expr!r})"
        fdf_text = fdf_path.read_text(encoding="utf-8", errors="replace")
        for macro in ("$(FD_BASE)", "$(FD_SIZE)", "$(FD_BLOCKS)"):
            if macro not in fdf_text:
                return False, f"pa3q.fdf missing parameterized FD macro {macro}"

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t3_45_") as ws:
        inc_dir = ws.path / "inc"
        (inc_dir / "Library").mkdir(parents=True)
        (inc_dir / "Library/MemoryMapLib.h").write_text(EDK2_SHIM_HEADER, encoding="utf-8")
        (inc_dir / "Library/ConfigurationMapLib.h").write_text("", encoding="utf-8")

        ok_dev, msg_dev = verify_pa3q_devicebuild_prebuild(devbuild_path, ws)
        if not ok_dev:
            return False, msg_dev

        if "uefi_fd" not in toml_data:
            unguarded_mem = c_syntax_check([memmap_c], include_dirs=[inc_dir], cflags=["-Wall", "-Wextra"])
            if unguarded_mem.returncode == 0 or "UNVERIFIED SM8750 memory map" not in unguarded_mem.combined:
                return False, f"MemoryMapLib.c failed PA3Q_MEMMAP_VERIFIED guard: {unguarded_mem.combined}"
            unguarded_cfg = c_syntax_check([configmap_c], include_dirs=[inc_dir], cflags=["-Wall", "-Wextra"])
            if unguarded_cfg.returncode == 0 or "UNVERIFIED SM8750 configuration map" not in unguarded_cfg.combined:
                return False, f"ConfigurationMapLib.c failed PA3Q_CONFIGMAP_VERIFIED guard: {unguarded_cfg.combined}"

        probe_c = """\
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include "MemoryMapLib.c"

int main(void) {
  EFI_MEMORY_REGION_DESCRIPTOR *desc = NULL;
  UINT8 count = 0;
  GetMemoryMap(&desc, &count);
  if (desc == NULL || count == 0) {
    fprintf(stderr, "empty GetMemoryMap result\\n");
    return 1;
  }
  for (UINT8 i = 0; i < count; i++) {
    if (desc[i].Address == 0 || desc[i].Length == 0) {
      fprintf(stderr, "zero region at %s\\n", desc[i].Name ? desc[i].Name : "<null>");
      return 2;
    }
    int is_protected = (desc[i].MemoryType == Reserv) || (desc[i].Name && strcmp(desc[i].Name, "UEFI FD") == 0);
    uint64_t reg_start = desc[i].Address;
    uint64_t reg_end = reg_start + desc[i].Length;
    uint64_t ldr_start = LOADER_IMAGE_BASE;
    uint64_t ldr_end = LOADER_IMAGE_BASE + 0x10000ULL;
    if (is_protected && reg_start < ldr_end && ldr_start < reg_end) {
      fprintf(stderr, "loader [0x%llx..0x%llx) overlaps %s [0x%llx..0x%llx)\\n",
              (unsigned long long)ldr_start,
              (unsigned long long)ldr_end,
              desc[i].Name ? desc[i].Name : "<null>",
              (unsigned long long)reg_start,
              (unsigned long long)reg_end);
      return 3;
    }
  }
  return 0;
}
"""
        ok, comp, run_res = c_compile_and_run(
            probe_c,
            ws.path,
            include_dirs=[inc_dir, memmap_c.parent],
            defines=[*ephemeral_defines, f"LOADER_IMAGE_BASE={hex(loader_base)}ULL"],
            cflags=["-Werror"],
        )
        if comp.returncode != 0:
            return False, f"MemoryMapLib.c probe compile failed: {comp.combined}"
        if not ok or run_res is None:
            return False, f"MemoryMapLib.c GetMemoryMap() loader_base collision probe failed: {run_res.combined if run_res else 'no run'}"

    return True, "F4 loader ImageBase & F5 MemoryMapLib/ConfigurationMapLib/pa3q.toml layout and guards are mutually consistent"


def t3_05_f4_f6_pa3q_efi_to_xnup_to_android_img(ctx: RunContext) -> tuple[bool, str]:
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    if not conf.is_file():
        return False, f"Missing M1 artifact: {conf}"
    loader_c = (ctx.repo_root / "xnuloader/loader.c").read_text(encoding="utf-8", errors="replace")
    if "LOADER_TARGET_PA3Q" not in loader_c:
        return False, "Missing M2 artifact: LOADER_TARGET_PA3Q"

    res, env_vars = source_device_conf(ctx.repo_root, "pa3q")
    if res.returncode != 0:
        return False, f"load_device pa3q failed: {res.combined}"
    forbidden_sm8250 = {0x9FC00000, 0x9FD00000, 0xF0000000}
    raw_fd_base = normalize_hex(env_vars.get("FD_BASE", ""))
    raw_fd_size = normalize_hex(env_vars.get("FD_SIZE", ""))
    raw_payload_base = normalize_hex(env_vars.get("PAYLOAD_BASE", ""))
    if raw_fd_base in forbidden_sm8250 or raw_payload_base in forbidden_sm8250:
        return False, f"pa3q.conf uses forbidden SM8250 address: FD_BASE={raw_fd_base}, PAYLOAD_BASE={raw_payload_base}"
    fd_base = raw_fd_base or 0xA0000000
    fd_size = raw_fd_size or 0x300000
    payload_base = raw_payload_base or 0xB0000000

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t3_46_") as ws:
        _pre, fd, dtb = _prepare_mkxnuimg_ws(ws, fd_size)
        (ws.path / "xnuloader/loader.efi").unlink(missing_ok=True)
        (ws.path / "xnuloader/loader.obj").unlink(missing_ok=True)
        ws.copy_rel("common")
        ws.copy_rel("xl")
        ws.copy_rel("tools/darwin-write.py")

        build_env = env_with_lld()
        for var in ("PAYLOAD_BASE", "LOADER_TARGET", "UEFI_TARGET", "DEVICE", "XL_DEVICE", "KIND", "LLD_LINK"):
            build_env.pop(var, None)
        build_env["LOADER_TARGET"] = "PA3Q"
        b_res = run_cmd(
            ["bash", str(ws.path / "xnuloader/build.sh")],
            cwd=ws.path / "xnuloader",
            env=build_env,
        )
        if b_res.returncode != 0:
            return False, f"PA3Q loader build failed: {b_res.combined}"
        efi_path = ws.path / "xnuloader/loader.efi"
        ok_efi, msg_efi = verify_pe32_efi(efi_path)
        if not ok_efi:
            return False, msg_efi
        if b"pa3q" not in efi_path.read_bytes():
            return False, "PA3Q loader.efi missing 'pa3q' platform bytes"

        payload = ws.path / "pa3q.xnup"
        p_res = run_cmd(
            [
                "python3",
                str(ws.path / "xnuloader/mkpayload.py"),
                "-o",
                str(payload),
                f"loader.efi={efi_path}",
                "--usb",
            ]
        )
        if p_res.returncode != 0:
            return False, f"mkpayload.py failed: {p_res.combined}"
        ok_x, msg_x, entries = parse_xnup(payload.read_bytes())
        if not ok_x:
            return False, msg_x
        if "loader.efi" not in entries or entries.get("usb") != b"1\x00":
            return False, f"XNUP missing expected loader.efi/usb entries: {list(entries.keys())}"

        out_img = ws.path / "pa3q.img"
        mk_env = os.environ.copy()
        for var in ("DEVICE", "XL_DEVICE", "KIND", "UEFI_FD", "DTB"):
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
            [
                "python3",
                str(ws.path / "mkxnuimg.py"),
                "-p",
                str(payload),
                "-o",
                str(out_img),
            ],
            cwd=ws.path,
            env=mk_env,
        )
        if mk.returncode != 0 or not out_img.is_file():
            return False, f"mkxnuimg.py pipeline failed: {mk.combined}"
        raw_img = out_img.read_bytes()
        if len(raw_img) < 16:
            return False, f"mkxnuimg.py output truncated ({len(raw_img)} bytes)"
        magic, kernel_size, _kaddr = struct.unpack_from("<8sII", raw_img, 0)
        if magic != b"ANDROID!" or kernel_size <= 0 or "payload:" not in mk.stdout:
            return False, f"mkxnuimg.py output invalid (magic={magic!r}, kernel_size={kernel_size}): {mk.combined}"

        # F4+F6 cross-feature safety: even with PA3Q loader.efi built, xl/darwin-write.py refuse Odin/sda38 paths
        xl_env = adb_disconnected_env()
        for var in ("DEVICE", "KIND"):
            xl_env.pop(var, None)
        xl_env["XL_DEVICE"] = "pa3q"

        xl_enter = run_cmd(["bash", str(ws.path / "xl"), "enter"], cwd=ws.path, env=xl_env, timeout=15)
        if xl_enter.returncode == 0 or "odin" not in xl_enter.combined.lower() or "pa3q" not in xl_enter.combined.lower():
            return False, f"XL_DEVICE=pa3q xl enter failed to refuse Odin device (rc={xl_enter.returncode}): {xl_enter.combined}"

        xl_logdump = run_cmd(["bash", str(ws.path / "xl"), "logdump"], cwd=ws.path, env=xl_env, timeout=15)
        if xl_logdump.returncode == 0 or "logfs" not in xl_logdump.combined.lower() or "pa3q" not in xl_logdump.combined.lower():
            return False, f"XL_DEVICE=pa3q xl logdump failed to refuse logfs device (rc={xl_logdump.returncode}): {xl_logdump.combined}"

        dw_res = run_cmd(["python3", str(ws.path / "tools/darwin-write.py"), "check"], cwd=ws.path, env=xl_env, timeout=15)
        if dw_res.returncode != 2 or "pa3q" not in dw_res.combined.lower() or "sda38" not in dw_res.combined.lower():
            return False, f"darwin-write.py check failed to refuse pa3q sda38 (rc={dw_res.returncode}): {dw_res.combined}"

    return True, "F4 PA3Q loader.efi -> XNUP -> F6 mkxnuimg.py ANDROID! image & xl/darwin-write.py safety chain succeeded"


def t3_06_f3_f6_pa3q_conf_drives_packaging_and_xl_safety(ctx: RunContext) -> tuple[bool, str]:
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    if not conf.is_file():
        return False, f"Missing M1 artifact: {conf}"
    res, env_vars = source_device_conf(ctx.repo_root, "pa3q")
    if res.returncode != 0:
        return False, f"load_device pa3q failed: {res.combined}"

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t3_36_") as ws:
        ws.copy_rel("common")
        ws.copy_rel("mkxnuimg.py")
        ws.copy_rel("xl")
        # Driving mkxnuimg.py with pa3q.conf env (without UEFI_FD/DTB) must fail rather than falling back to redwood
        mk_env = os.environ.copy()
        for var in ("KIND", "DEVICE", "XL_DEVICE", "UEFI_FD", "DTB"):
            mk_env.pop(var, None)
        mk_env.update(env_vars)
        out_img = ws.path / "x.img"
        mk = run_cmd(["python3", str(ws.path / "mkxnuimg.py"), "-o", str(out_img)], cwd=ws.path, env=mk_env)
        if mk.returncode == 0 or out_img.exists() or "cannot package boot image for 'pa3q'" not in mk.combined.lower():
            return False, f"mkxnuimg.py failed to refuse pa3q packaging cleanly (rc={mk.returncode}, exists={out_img.exists()}): {mk.combined}"

        xl_env = adb_disconnected_env()
        for var in ("DEVICE", "KIND"):
            xl_env.pop(var, None)
        xl_env["XL_DEVICE"] = "pa3q"
        xl_res = run_cmd(["bash", str(ws.path / "xl"), "--help"], cwd=ws.path, env=xl_env)
        if xl_res.returncode != 0:
            return False, f"XL_DEVICE=pa3q ./xl --help failed: {xl_res.combined}"
        xl_auto = run_cmd(["bash", str(ws.path / "xl"), "install-autoboot"], cwd=ws.path, env=xl_env, timeout=15)
        if xl_auto.returncode == 0 or "odin" not in xl_auto.combined.lower() or "pa3q" not in xl_auto.combined.lower():
            return False, f"XL_DEVICE=pa3q ./xl install-autoboot failed to refuse Odin device (rc={xl_auto.returncode}): {xl_auto.combined}"
        xl_log = run_cmd(["bash", str(ws.path / "xl"), "logdump"], cwd=ws.path, env=xl_env, timeout=15)
        if xl_log.returncode == 0 or "logfs" not in xl_log.combined.lower() or "pa3q" not in xl_log.combined.lower():
            return False, f"XL_DEVICE=pa3q ./xl logdump failed to refuse logfs device (rc={xl_log.returncode}): {xl_log.combined}"
    return True, "F3 pa3q.conf consistently drives F6 mkxnuimg.py refusal & xl profile/Odin safety"


def t3_07_f4_f7_loader_and_xnu_agree_on_pa3q_and_ufs_safety(ctx: RunContext) -> tuple[bool, str]:
    loader_c = (ctx.repo_root / "xnuloader/loader.c").read_text(encoding="utf-8", errors="replace")
    input_c = (ctx.repo_root / "xnu/files/bsd/dev/redwood_input.c").read_text(encoding="utf-8", errors="replace")
    ufs_c = (ctx.repo_root / "xnu/files/bsd/dev/redwood_ufs.c").read_text(encoding="utf-8", errors="replace")
    if "platform_pa3q" not in loader_c or "pa3q" not in input_c or "pa3q" not in ufs_c:
        return False, "Missing M2/M3 pa3q definitions across loader.c, redwood_input.c, and redwood_ufs.c"

    ok_ufs, msg_ufs = _verify_redwood_ufs_pa3q_guards(ufs_c)
    if not ok_ufs:
        return False, msg_ufs

    fn_exact = _extract_c_function(input_c, "redwood_platform_exact")
    fn_is = _extract_c_function(input_c, "redwood_platform_is")
    fn_place = _extract_c_function(ufs_c, "ufs_darwin_place")
    if not fn_exact or not fn_is or not fn_place:
        return False, "failed to extract XNU platform functions"

    # Extract platform_pa3q fields from loader.c and pass .name as DT /arm-io device_type to compiled XNU C code!
    m = re.search(r"static const struct platform platform_pa3q\s*=\s*\{(.*?)\};", loader_c, re.S)
    if not m:
        return False, "platform_pa3q struct not found in loader.c"
    plat_body = m.group(1)
    name_m = re.search(r'\.name\s*=\s*"([^"]+)"', plat_body)
    if not name_m or name_m.group(1) != "pa3q":
        return False, 'platform_pa3q in loader.c does not declare .name = "pa3q"'
    if (
        not re.search(r"\.darwin_first\s*=\s*0\b", plat_body)
        or not re.search(r"\.darwin_last\s*=\s*0\b", plat_body)
        or not re.search(r"\.log_partition\s*=\s*NULL\b", plat_body)
    ):
        return False, f"platform_pa3q missing zero darwin / NULL log_partition safety fields: {plat_body}"
    dt_name = name_m.group(1)

    c_code = f"""\
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef void *DTEntry;
#define kSuccess 0
static const char *g_dt = "{dt_name}";
static int SecureDTLookupEntry(void *p, const char *path, DTEntry *e) {{ (void)p; (void)path; *e = (void*)1; return kSuccess; }}
static int SecureDTGetProperty(DTEntry e, const char *prop, void const **v, unsigned int *s) {{ (void)e; (void)prop; *v = g_dt; *s = (unsigned int)strlen(g_dt) + 1; return kSuccess; }}
static uint64_t ufs_darwin_first = 0, ufs_darwin_blocks = 0;
{fn_exact}
{fn_is}
{fn_place}
int main(void) {{
  ufs_darwin_first = 28904448ULL;
  ufs_darwin_blocks = 33554427ULL;
  ufs_darwin_place();
  return (redwood_platform_exact("pa3q") && !redwood_platform_is("y2q") && ufs_darwin_first == 0 && ufs_darwin_blocks == 0) ? 0 : 1;
}}
"""
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t3_47_") as ws:
        ok, comp, _ = c_compile_and_run(c_code, ws.path)
        if comp.returncode != 0 or not ok:
            return False, f"F4-F7 agreement harness failed: {comp.combined}"
    return True, "F4 platform_pa3q and F7 XNU platform/UFS gating agree on 'pa3q' & zero-write safety"


def t3_08_f5_f7_uefi_panel_and_xnu_framebuffer_safety(ctx: RunContext) -> tuple[bool, str]:
    dsc = ctx.repo_root / "uefi/files/Platforms/Samsung/pa3qPkg/pa3q.dsc"
    fb_cpp = ctx.repo_root / "xnu/files/iokit/Kernel/MiniIOMobileFramebuffer.cpp"
    if not dsc.is_file():
        return False, f"Missing M2 artifact: {dsc}"
    if not fb_cpp.is_file():
        return False, f"Missing M3 artifact: {fb_cpp}"
    res, env_vars = source_device_conf(ctx.repo_root, "pa3q")
    if res.returncode != 0:
        return False, f"load_device pa3q failed: {res.combined}"
    if env_vars.get("FB_WIDTH") != "1440" or env_vars.get("FB_HEIGHT") != "3120":
        return False, f"pa3q.conf unexpected FB dimensions: {env_vars.get('FB_WIDTH')}x{env_vars.get('FB_HEIGHT')}"

    dsc_txt = dsc.read_text(encoding="utf-8", errors="replace")
    fb_txt = fb_cpp.read_text(encoding="utf-8", errors="replace")
    for pcd in ("PcdFrameBufferWidth|1440", "PcdFrameBufferHeight|3120", "PcdFrameBufferColorDepth|32"):
        if pcd not in dsc_txt:
            return False, f"pa3q.dsc missing framebuffer PCD {pcd}"
    if "pa3q" not in fb_txt:
        return False, "MiniIOMobileFramebuffer.cpp missing pa3q documentation/gating"
    m_panel = re.search(r"panelInit\s*\([^)]*\)\s*\{.*", fb_txt, re.S)
    if not m_panel:
        return False, "MiniIOMobileFramebuffer.cpp missing panelInit()"
    panel_body = _strip_c_comments(m_panel.group(0))
    gate_idx = panel_body.find('!redwood_platform_is("y2q")')
    map_idx = panel_body.find("ml_io_map(MDSS_BASE")
    if gate_idx < 0 or map_idx < 0 or gate_idx >= map_idx:
        return False, "MiniIOMobileFramebuffer.cpp panelInit() missing !redwood_platform_is(\"y2q\") gate before ml_io_map(MDSS_BASE, ...)"
    return True, "F5 1440x3120x32 UEFI panel config aligns with pa3q.conf and F7 MiniIOMobileFramebuffer MDSS safety gating"


def t3_09_f7_f8_xnu_apfs_header_and_docs_consistency(ctx: RunContext) -> tuple[bool, str]:
    doc = ctx.repo_root / "docs/PA3Q.md"
    if not doc.is_file():
        return False, f"Missing artifact: {doc}"
    apfs_h = ctx.repo_root / "xnu/files/bsd/miscfs/apfs/apfs_format.h"
    if not apfs_h.is_file():
        return False, f"Missing {apfs_h}"
    res = run_cmd(["bash", str(ctx.repo_root / "tools/apfs/run-tests.sh")], cwd=ctx.repo_root, timeout=60)
    if res.returncode != 0:
        return False, f"tools/apfs/run-tests.sh failed: {res.combined}"
    if "119 field offsets" not in res.stdout or "stream_fetch: 9 cases, 0 failed" not in res.stdout:
        return False, f"tools/apfs/run-tests.sh missing expected APFS test pass lines: {res.stdout}"
    low = doc.read_text(encoding="utf-8", errors="replace").lower()
    if "iphoneos16.5.sdk" not in low or "apfs" not in low:
        return False, "docs/PA3Q.md does not document SDK boundary and APFS verification"
    return True, "F7 apfs_format.h passes F8 run-tests.sh and aligns with docs/PA3Q.md"


def t3_10_f8_f9_docs_timeline_and_git_release_consistency(ctx: RunContext) -> tuple[bool, str]:
    for rel in ("docs/PA3Q.md", "TIMELINE.md"):
        if not (ctx.repo_root / rel).is_file():
            return False, f"Missing release artifact: {rel}"
    tl_text = (ctx.repo_root / "TIMELINE.md").read_text(encoding="utf-8", errors="replace")
    chunks = re.split(r"(?=^## UPDATED ON\s*:)", tl_text, flags=re.M)
    entries = [c.strip() for c in chunks if re.match(r"^## UPDATED ON\s*:\s*\d{4}-\d{2}-\d{2}\b", c.strip())]
    if not entries:
        return False, "TIMELINE.md missing '## UPDATED ON : YYYY-MM-DD' entries"
    over = [len(e.splitlines()) for e in entries if len(e.splitlines()) > 30]
    if over:
        return False, f"TIMELINE.md entry exceeds 30-line limit: {over}"
    status = git_status_porcelain(ctx.repo_root)
    if status:
        return False, f"repo has uncommitted changes: {status[:6]}"
    rem = run_cmd(["git", "-C", str(ctx.repo_root), "remote", "-v"])
    if "gauravsaini/hackios-saini" not in rem.stdout.lower():
        return False, f"target remote gauravsaini/hackios-saini not configured: {rem.stdout}"
    if not ctx.verify_remote:
        raise SkipTest("Remote SHA check skipped by --no-verify-remote")
    head_res = run_cmd(["git", "-C", str(ctx.repo_root), "rev-parse", "HEAD"])
    if head_res.returncode != 0 or not head_res.stdout.strip():
        return False, f"git rev-parse HEAD failed: {head_res.combined}"
    local_head_sha = head_res.stdout.strip()
    ls_res = run_cmd(
        ["git", "ls-remote", f"{TARGET_REMOTE_URL}.git", "refs/heads/main"],
        timeout=30,
    )
    if ls_res.returncode != 0 or not ls_res.stdout.strip():
        return False, f"git ls-remote {TARGET_REMOTE_URL}.git refs/heads/main failed: {ls_res.combined}"
    remote_head_sha = ls_res.stdout.split()[0].strip()
    if local_head_sha != remote_head_sha:
        return False, f"local HEAD ({local_head_sha}) != remote refs/heads/main ({remote_head_sha})"
    return True, f"F8 docs/TIMELINE.md and F9 clean git/remote main ({local_head_sha[:12]}) are release-consistent"


TESTS: list[TestCase] = [
    TestCase("T3_01", 3, "F1+F2", "live ADB capture matches live /data/local/tmp probe", t3_01_f1_f2_capture_matches_live_probe),
    TestCase("T3_02", 3, "F1+F3", "live device hardware matches common/devices/pa3q.conf", t3_02_f1_f3_live_device_matches_pa3q_conf),
    TestCase("T3_03", 3, "F3+F4", "common/build.sh pa3q drives LOADER_TARGET=PA3Q PE32+ EFI", t3_03_f3_f4_common_build_produces_matching_pa3q_efi),
    TestCase("T3_04", 3, "F4+F5", "loader ImageBase, pa3q.toml & MemoryMapLib.c layout consistent", t3_04_f4_f5_memory_map_and_loader_image_base_consistent),
    TestCase("T3_05", 3, "F4+F6", "PA3Q loader.efi -> mkpayload.py XNUP -> mkxnuimg.py ANDROID! image", t3_05_f4_f6_pa3q_efi_to_xnup_to_android_img),
    TestCase("T3_06", 3, "F3+F6", "pa3q.conf drives mkxnuimg.py refusal & xl profile loading", t3_06_f3_f6_pa3q_conf_drives_packaging_and_xl_safety),
    TestCase("T3_07", 3, "F4+F7", "loader platform_pa3q & XNU redwood_input/ufs agree on safety", t3_07_f4_f7_loader_and_xnu_agree_on_pa3q_and_ufs_safety),
    TestCase("T3_08", 3, "F5+F7", "pa3q.dsc 1440x3120 panel & MiniIOMobileFramebuffer MDSS safety", t3_08_f5_f7_uefi_panel_and_xnu_framebuffer_safety),
    TestCase("T3_09", 3, "F7+F8", "XNU apfs_format.h + APFS run-tests.sh + docs/PA3Q.md agree", t3_09_f7_f8_xnu_apfs_header_and_docs_consistency),
    TestCase("T3_10", 3, "F8+F9", "docs/PA3Q.md, TIMELINE.md & clean git/remote release consistency", t3_10_f8_f9_docs_timeline_and_git_release_consistency),
]
