#!/usr/bin/env python3
"""Tier 5: Adversarial White-Box Hardening & Boundary Verification Tests."""

from __future__ import annotations

import os
from pathlib import Path
import re

from harness import (
    CLANG_BIN,
    IsolatedWorkspace,
    RunContext,
    TestCase,
    adb_disconnected_env,
    adb_live_pa3q,
    c_compile_and_run,
    c_syntax_check,
    run_cmd,
)
from test_f6_packaging_safety import _prepare_mkxnuimg_ws
from test_f7_xnu_gating import _extract_c_function


def t5_01_mkxnuimg_symmetric_device_uefi_target_conflict(ctx: RunContext) -> tuple[bool, str]:
    """Verify mkxnuimg.py rejects ANY mismatch between --device/DEVICE/XL_DEVICE and UEFI_TARGET."""
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t5_mkimg_") as ws:
        _pre, fd, dtb = _prepare_mkxnuimg_ws(ws, 0x300000)

        cases = [
            (["--device", "z3q"], {"UEFI_TARGET": "pa3q"}, "z3q vs UEFI_TARGET=pa3q"),
            (["--device", "redwood"], {"UEFI_TARGET": "pa3q"}, "redwood vs UEFI_TARGET=pa3q"),
            (["--device", "pa3q"], {"UEFI_TARGET": "z3q"}, "pa3q vs UEFI_TARGET=z3q"),
            ([], {"DEVICE": "z3q", "UEFI_TARGET": "pa3q"}, "env DEVICE=z3q vs UEFI_TARGET=pa3q"),
            ([], {"XL_DEVICE": "z3q", "UEFI_TARGET": "pa3q"}, "env XL_DEVICE=z3q vs UEFI_TARGET=pa3q"),
            ([], {"DEVICE": "pa3q", "XL_DEVICE": "z3q"}, "env DEVICE=pa3q vs XL_DEVICE=z3q"),
        ]
        for idx, (cli_args, extra_env, label) in enumerate(cases):
            out_img = ws.path / f"conflict_{idx}.img"
            env = os.environ.copy()
            for k in ("DEVICE", "XL_DEVICE", "UEFI_TARGET", "KIND"):
                env.pop(k, None)
            env.update(
                {
                    "UEFI_FD": str(fd),
                    "DTB": str(dtb),
                    "FD_BASE": "0xA0000000",
                    "FD_SIZE": "0x300000",
                    "PAYLOAD_BASE": "0xB0000000",
                }
            )
            env.update(extra_env)
            res = run_cmd(
                ["python3", "-B", str(ws.path / "mkxnuimg.py"), *cli_args, "-o", str(out_img)],
                cwd=ws.path,
                env=env,
            )
            if res.returncode == 0 or out_img.exists():
                return False, f"mkxnuimg.py allowed conflicting target ({label}): rc={res.returncode}"
            if "conflicting" not in res.combined.lower():
                return False, f"mkxnuimg.py conflict ({label}) lacked diagnostic: {res.combined}"

        # Positive control: matching --device pa3q + UEFI_TARGET=pa3q with valid synthetic inputs packs cleanly
        ok_img = ws.path / "matched_pa3q.img"
        ok_env = os.environ.copy()
        for k in ("DEVICE", "XL_DEVICE", "UEFI_TARGET", "KIND"):
            ok_env.pop(k, None)
        ok_env.update(
            {
                "UEFI_TARGET": "pa3q",
                "UEFI_FD": str(fd),
                "DTB": str(dtb),
                "FD_BASE": "0xA0000000",
                "FD_SIZE": "0x300000",
                "PAYLOAD_BASE": "0xB0000000",
            }
        )
        ok_res = run_cmd(
            ["python3", "-B", str(ws.path / "mkxnuimg.py"), "--device", "pa3q", "-o", str(ok_img)],
            cwd=ws.path,
            env=ok_env,
        )
        if ok_res.returncode != 0 or not ok_img.is_file() or ok_img.read_bytes()[:8] != b"ANDROID!":
            return False, f"mkxnuimg.py matched --device pa3q + UEFI_TARGET=pa3q failed: {ok_res.combined}"
    return True, "mkxnuimg.py symmetrically rejects all --device/DEVICE/XL_DEVICE vs UEFI_TARGET conflicts"


def _extract_c_fn_any_ret(src_text: str, func_name: str) -> str | None:
    """Extract a C function definition with 1- or 2-line return type by matching braces."""
    pat = re.compile(
        rf"(?:^|\n)(?:static\s+(?:const\s+)?[A-Za-z_][A-Za-z0-9_*\s]*\n)?[^\n;{{}}]*\b{re.escape(func_name)}\s*\([^)]*\)\s*\{{",
        re.S,
    )
    m = pat.search(src_text)
    if not m:
        return None
    start = m.start()
    if src_text[start] == "\n":
        start += 1
    idx = m.end() - 1
    depth = 0
    for i in range(idx, len(src_text)):
        ch = src_text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return src_text[start : i + 1]
    return None


def t5_02_xnuloader_pa3q_preprocessor_and_c_guards(ctx: RunContext) -> tuple[bool, str]:
    """Verify xnuloader/loader.c PA3Q preprocessor macros and compiled C refusal guards."""
    loader_c_path = ctx.repo_root / "xnuloader/loader.c"
    loader_c = loader_c_path.read_text(encoding="utf-8", errors="replace")

    pp = run_cmd(
        [
            str(CLANG_BIN),
            "--target=aarch64-unknown-windows",
            "-E",
            "-DLOADER_TARGET_PA3Q",
            str(loader_c_path),
        ]
    )
    if pp.returncode != 0:
        return False, f"clang -E -DLOADER_TARGET_PA3Q failed: {pp.combined}"

    m_pp_parse = re.search(r"parse_payload\s*\([^)]*\)\s*\{.*?\}", pp.stdout, re.S)
    if not m_pp_parse or "0ULL" not in m_pp_parse.group(0):
        return False, "preprocessed parse_payload() under -DLOADER_TARGET_PA3Q does not expand PAYLOAD_BASE to 0ULL"

    m_pp_plat = re.search(r"platform_pa3q\s*=\s*\{(.*?)\};", pp.stdout, re.S)
    if not m_pp_plat:
        return False, "preprocessed output missing platform_pa3q"
    pp_plat_body = m_pp_plat.group(1)
    if not re.search(r"\.log_partition\s*=\s*(?:\(\(\s*void\s*\*\s*\)\s*0\)|(?:NULL|0)\b)", pp_plat_body):
        return False, f"platform_pa3q.log_partition not NULL in preprocessor output: {pp_plat_body}"

    # Extract exact functions & structs from xnuloader/loader.c for compiled behavioral verification
    m_hdr = re.search(r"(#ifndef PAYLOAD_BASE.*?#define PANIC_LOG_BASE[^\n]*)", loader_c, re.S)
    m_plat_def = re.search(r"(struct platform\s*\{.*?\};)", loader_c, re.S)
    m_pa3q_def = re.search(r"(static const struct platform platform_pa3q\s*=\s*\{.*?\};)", loader_c, re.S)
    m_block_defs = re.search(r"(#define BLOCK_MAGIC.*?#define BLOCK_DARWIN_TYPE[^\n]*)", loader_c, re.S)
    m_part_struct = re.search(r"(struct loader_block_part\s*\{.*?\};)", loader_c, re.S)
    m_pi_struct = re.search(r"(struct payload_info\s*\{.*?\};)", loader_c, re.S)
    m_gic_guard = re.search(
        r"(if\s*\(\s*PLAT->io_base\s*==\s*0\s*\|\|.*?PLAT->gic_dist\s*==\s*0.*?\)\s*\{)",
        loader_c,
        re.S,
    )
    fn_log_name = _extract_c_fn_any_ret(loader_c, "log_partition_name")
    fn_find_log = _extract_c_fn_any_ret(loader_c, "find_log_partition")
    fn_parse = _extract_c_function(loader_c, "parse_payload")
    fn_darwin = _extract_c_function(loader_c, "block_is_darwin")
    if not all([m_hdr, m_plat_def, m_pa3q_def, m_block_defs, m_part_struct, m_pi_struct, m_gic_guard,
                fn_log_name, fn_find_log, fn_parse, fn_darwin]):
        missing_parts = [
            name for name, val in (
                ("m_hdr", m_hdr), ("m_plat_def", m_plat_def),
                ("m_pa3q_def", m_pa3q_def), ("m_block_defs", m_block_defs), ("m_part_struct", m_part_struct),
                ("m_pi_struct", m_pi_struct), ("m_gic_guard", m_gic_guard), ("fn_log_name", fn_log_name),
                ("fn_find_log", fn_find_log), ("fn_parse", fn_parse), ("fn_darwin", fn_darwin),
            ) if not val
        ]
        return False, f"failed to extract guard functions/structs from xnuloader/loader.c: {missing_parts}"

    idx_guard = loader_c.find(m_gic_guard.group(0))
    idx_sub = loader_c.find("plat->gic_dist - plat->io_base")
    if idx_guard < 0 or idx_sub < 0 or idx_guard >= idx_sub:
        return False, "run_kernel() gic_dist == 0 guard does not precede gic_dist - io_base"

    c_code = f"""\
#include <stdio.h>
#include <string.h>
#include "efi.h"

static int g_locate_called = 0;
static char g_last_msg[256];
static efi_status EFIAPI stub_locate_handle_buffer(int t, const efi_guid *g, void *k, uint64_t *c, efi_handle **b) {{
  (void)t; (void)g; (void)k; (void)c; (void)b;
  g_locate_called = 1;
  return EFI_ERROR_BIT | 1;
}}
static efi_status EFIAPI stub_handle_protocol(efi_handle h, const efi_guid *g, void **i) {{
  (void)h; (void)g; (void)i;
  return EFI_ERROR_BIT | 1;
}}
static efi_boot_services g_bs = {{
  .locate_handle_buffer = stub_locate_handle_buffer,
  .handle_protocol = stub_handle_protocol,
}};
static efi_boot_services *BS = &g_bs;
static void print(const char *fmt, ...) {{
  (void)fmt;
  snprintf(g_last_msg, sizeof(g_last_msg), "%s", fmt);
}}
static int str_eq(const char *a, const char *b) {{ return strcmp(a, b) == 0; }}
static uint64_t parse_number(const char *c, unsigned base) {{ (void)c; (void)base; return 0; }}

{m_hdr.group(1)}
{m_plat_def.group(1)}
{m_pa3q_def.group(1)}
static const struct platform *PLAT = &platform_pa3q;
{m_block_defs.group(1)}
{m_part_struct.group(1)}
{m_pi_struct.group(1)}
{fn_log_name}
{fn_find_log}
{fn_parse}
{fn_darwin}

int main(void) {{
  /* 1. find_log_partition() returns NULL without calling BS->locate_handle_buffer */
  if (find_log_partition() != NULL || g_locate_called != 0) {{
    fprintf(stderr, "find_log_partition failed NULL guard (called=%d)\\n", g_locate_called);
    return 1;
  }}
  /* 2. parse_payload() refuses PAYLOAD_BASE == 0ULL without dereferencing 0 */
  struct payload_info pi;
  if (parse_payload(&pi, 1) != 0 || strstr(g_last_msg, "PAYLOAD_BASE") == NULL) {{
    fprintf(stderr, "parse_payload failed 0ULL guard: msg=%s\\n", g_last_msg);
    return 2;
  }}
  /* 3. block_is_darwin() refuses a matching 'darwin' partition on pa3q (darwin_first == 0) */
  efi_block_media media = {{ .block_size = 4096, .read_only = 0 }};
  efi_block_io bio = {{ .media = &media }};
  efi_partition_info info;
  memset(&info, 0, sizeof(info));
  static const efi_guid d_type = BLOCK_DARWIN_TYPE;
  info.type_guid = d_type;
  struct loader_block_part bp;
  memset(&bp, 0, sizeof(bp));
  memcpy(bp.name, "darwin", 7);
  bp.unit = 0;
  bp.block_size = 4096;
  if (block_is_darwin(&info, &bio, &bp) != 0 || strstr(g_last_msg, "no write will be served") == NULL) {{
    fprintf(stderr, "block_is_darwin failed pa3q refusal: msg=%s\\n", g_last_msg);
    return 3;
  }}
  /* 4. run_kernel() gic_dist == 0 guard condition triggers for platform_pa3q */
  int gic_refused = 0;
  {m_gic_guard.group(0)}
    gic_refused = 1;
  }}
  if (!gic_refused) {{
    fprintf(stderr, "run_kernel gic_dist==0 guard did not trigger for platform_pa3q\\n");
    return 4;
  }}
  return 0;
}}
"""
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t5_ldr_") as ws:
        ok, comp, run_res = c_compile_and_run(
            c_code,
            ws.path,
            include_dirs=[ctx.repo_root / "xnuloader"],
            defines=["LOADER_TARGET_PA3Q=1"],
            cflags=["-Wno-unused-function", "-Wno-address-of-packed-member"],
        )
        if comp.returncode != 0 or not ok or run_res is None:
            return False, f"xnuloader C guard harness failed: comp={comp.combined} run={run_res.combined if run_res else 'no run'}"
    return True, "xnuloader/loader.c PA3Q preprocessor & compiled guards (PAYLOAD_BASE=0, log_partition=NULL, gic_dist=0, block_is_darwin) verified"


def t5_03_darwin_write_live_pa3q_check_adb_device_refusal(ctx: RunContext) -> tuple[bool, str]:
    """Verify tools/darwin-write.py check_adb_device() refuses z3q/redwood against live pa3q."""
    ok_adb, msg_adb, props = adb_live_pa3q()
    if not ok_adb:
        return False, f"Live ADB unavailable: {msg_adb}"

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t5_dw_") as ws:
        ws.copy_rel("tools/darwin-write.py")
        ws.copy_rel("common")
        env = os.environ.copy()
        env.pop("XL_DEVICE", None)
        env.pop("DEVICE", None)
        env["ANDROID_SERIAL"] = props["serial"]

        r_z3q = run_cmd(
            ["python3", "-B", str(ws.path / "tools/darwin-write.py"), "--device", "z3q", "check"],
            cwd=ws.path,
            env=env,
            timeout=20,
        )
        if r_z3q.returncode != 2:
            return False, f"darwin-write.py --device z3q check exited {r_z3q.returncode}, expected 2: {r_z3q.combined}"
        if "connected adb device is 'pa3q' (SM-S938B)" not in r_z3q.combined or "STRICTLY FORBIDDEN" not in r_z3q.combined:
            return False, f"darwin-write.py --device z3q check missing refusal message: {r_z3q.combined}"
        if "(or z3q sda38)" in r_z3q.combined:
            return False, f"darwin-write.py --device z3q check still has duplicate '(or z3q sda38)' wording: {r_z3q.combined}"

        r_rdw = run_cmd(
            ["python3", "-B", str(ws.path / "tools/darwin-write.py"), "--device", "redwood", "check"],
            cwd=ws.path,
            env=env,
            timeout=20,
        )
        if r_rdw.returncode != 2 or "reusing redwood sda34 (or z3q sda38) is STRICTLY FORBIDDEN" not in r_rdw.combined:
            return False, f"darwin-write.py --device redwood check failed expectation (rc={r_rdw.returncode}): {r_rdw.combined}"
    return True, "darwin-write.py check_adb_device() refused --device z3q & redwood against live pa3q (rc=2)"


def t5_04_bootstrap_pa3q_uefi_missing_inputs_halt(ctx: RunContext) -> tuple[bool, str]:
    """Verify common/bootstrap.sh pa3q halts with rc=1 when Binaries/pa3q or pa3q.dtb are missing."""
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t5_boot_") as ws:
        ws.copy_rel("common")
        ws.copy_rel("uefi")
        env = os.environ.copy()
        for k in ("DEVICE", "XL_DEVICE", "UEFI_FD", "DTB"):
            env.pop(k, None)
        env["SKIP"] = "setup ios xnu deps firmware build"

        r1 = run_cmd(["bash", str(ws.path / "common/bootstrap.sh"), "pa3q"], cwd=ws.path, env=env)
        if r1.returncode != 1 or "uefi/files/Binaries/pa3q" not in r1.combined or "pa3q.dtb" not in r1.combined:
            return False, f"bootstrap.sh pa3q missing-inputs halt failed (rc={r1.returncode}): {r1.combined}"

        # Partial 1: Binaries/pa3q exists, pa3q.dtb missing -> still rc=1
        (ws.path / "uefi/files/Binaries/pa3q").mkdir(parents=True, exist_ok=True)
        r2 = run_cmd(["bash", str(ws.path / "common/bootstrap.sh"), "pa3q"], cwd=ws.path, env=env)
        if r2.returncode != 1 or "pa3q.dtb" not in r2.combined:
            return False, f"bootstrap.sh pa3q passed without pa3q.dtb (rc={r2.returncode}): {r2.combined}"

        # Partial 2: pa3q.dtb exists, Binaries/pa3q missing -> still rc=1
        (ws.path / "uefi/files/Binaries/pa3q").rmdir()
        (ws.path / "uefi/files/Resources/DTBs").mkdir(parents=True, exist_ok=True)
        (ws.path / "uefi/files/Resources/DTBs/pa3q.dtb").write_bytes(b"dtb")
        r3 = run_cmd(["bash", str(ws.path / "common/bootstrap.sh"), "pa3q"], cwd=ws.path, env=env)
        if r3.returncode != 1 or "uefi/files/Binaries/pa3q" not in r3.combined:
            return False, f"bootstrap.sh pa3q passed without Binaries/pa3q (rc={r3.returncode}): {r3.combined}"
    return True, "common/bootstrap.sh pa3q halts (rc=1) when either Binaries/pa3q or pa3q.dtb is missing"


def t5_05_common_build_pa3q_refuses_prebuilt_fallbacks(ctx: RunContext) -> tuple[bool, str]:
    """Verify common/build.sh pa3q refuses synthetic prebuilt/mach.* and prebuilt/loader.efi."""
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t5_bld_") as ws:
        ws.copy_tree(["common", "xnuloader", "mkxnuimg.py"])
        (ws.path / "xnuloader/loader.efi").unlink(missing_ok=True)
        (ws.path / "xnuloader/loader.obj").unlink(missing_ok=True)
        pre = ws.path / "prebuilt"
        pre.mkdir(parents=True, exist_ok=True)
        (pre / "mach.development.bcm2837").write_bytes(b"\xcf\xfa\xed\xfe" + b"\x00" * 4092)
        (pre / "loader.efi").write_bytes(b"MZ" + b"\x00" * 4094)

        # 1. Kernel step with missing SDK must refuse prebuilt/mach.development.bcm2837
        env_k = os.environ.copy()
        for k in ("DEVICE", "XL_DEVICE", "UEFI_TARGET", "LOADER_TARGET", "PAYLOAD_BASE"):
            env_k.pop(k, None)
        env_k["THEOS"] = str(ws.path / "no_theos")
        env_k["SKIP"] = "loader images boot"
        rk = run_cmd(["bash", str(ws.path / "common/build.sh"), "pa3q"], cwd=ws.path, env=env_k)
        if rk.returncode != 1 or "using prebuilt/mach.development.bcm2837" in rk.combined or "iPhoneOS16.5.sdk" not in rk.combined:
            return False, f"common/build.sh pa3q did not refuse prebuilt kernel (rc={rk.returncode}): {rk.combined}"

        # 2. Loader step without clang/lld-link must refuse prebuilt/loader.efi
        empty_bin = ws.path / "empty_bin"
        empty_bin.mkdir()
        for tool in ("bash", "dirname", "readlink", "mkdir", "ls", "sed", "grep", "tr"):
            for p in ("/bin/" + tool, "/usr/bin/" + tool, "/opt/homebrew/bin/" + tool):
                if Path(p).exists():
                    (empty_bin / tool).symlink_to(p)
                    break
        env_l = os.environ.copy()
        for k in ("DEVICE", "XL_DEVICE", "UEFI_TARGET", "LOADER_TARGET", "PAYLOAD_BASE"):
            env_l.pop(k, None)
        env_l["PATH"] = str(empty_bin)
        env_l["LLD_LINK"] = "/nonexistent/lld-link"
        env_l["SKIP"] = "kernel images boot"
        rl = run_cmd(["/bin/bash", str(ws.path / "common/build.sh"), "pa3q"], cwd=ws.path, env=env_l)
        if rl.returncode != 1 or "using prebuilt/loader.efi" in rl.combined or "pa3q" not in rl.combined:
            return False, f"common/build.sh pa3q did not refuse prebuilt/loader.efi in loader step (rc={rl.returncode}): {rl.combined}"

        # 3. Boot step without xnuloader/loader.efi must refuse prebuilt/loader.efi fallback
        env_b = os.environ.copy()
        for k in ("DEVICE", "XL_DEVICE", "UEFI_TARGET", "LOADER_TARGET", "PAYLOAD_BASE"):
            env_b.pop(k, None)
        env_b["SKIP"] = "kernel loader images"
        rb = run_cmd(["bash", str(ws.path / "common/build.sh"), "pa3q"], cwd=ws.path, env=env_b)
        if rb.returncode != 1 or "refusing prebuilt/loader.efi fallback" not in rb.combined:
            return False, f"common/build.sh pa3q did not refuse prebuilt/loader.efi in boot step (rc={rb.returncode}): {rb.combined}"
    return True, "common/build.sh pa3q refused synthetic prebuilt/mach.* and prebuilt/loader.efi across kernel, loader, and boot steps"


def t5_06_common_run_pa3q_refuses_fastboot_with_synthetic_apfs(ctx: RunContext) -> tuple[bool, str]:
    """Verify common/run.sh pa3q refuses fastboot boot (BOOT_VIA=odin) even when userland APFS files exist."""
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t5_run_") as ws:
        ws.copy_tree(["common", "xl"])
        ul = ws.path / "userland"
        ul.mkdir(parents=True, exist_ok=True)
        (ul / "root.apfs").write_bytes(b"NXSB" + b"\x00" * 4092)
        (ul / "system.apfs").write_bytes(b"NXSB" + b"\x00" * 4092)

        env = adb_disconnected_env()
        for k in ("DEVICE", "XL_DEVICE", "KIND"):
            env.pop(k, None)
        res = run_cmd(["bash", str(ws.path / "common/run.sh"), "pa3q"], cwd=ws.path, env=env, timeout=20)
        if res.returncode == 0:
            return False, "common/run.sh pa3q unexpectedly exited 0"
        if "Odin/Download mode (BOOT_VIA=odin, A/B slot boot_a), not fastboot boot" not in res.combined:
            return False, f"common/run.sh pa3q lacked Odin refusal diagnostic: {res.combined}"
    return True, "common/run.sh pa3q refused fastboot boot (BOOT_VIA=odin) even with userland/*.apfs present"


def t5_07_xl_restore_boot_autoboot_and_prebuilt_loader_refusal(ctx: RunContext) -> tuple[bool, str]:
    """Verify xl restore-boot <file>, xl autoboot-image, and prebuilt/loader.efi refusal."""
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t5_xl_") as ws:
        ws.copy_tree(["common", "xl", "xnuloader", "mkxnuimg.py"])
        (ws.path / "xnuloader/loader.efi").unlink(missing_ok=True)
        (ws.path / "xnuloader/loader.obj").unlink(missing_ok=True)
        (ws.path / "prebuilt").mkdir(exist_ok=True)
        (ws.path / "prebuilt/loader.efi").write_bytes(b"MZ" + b"\x00" * 4094)
        (ws.path / "userland").mkdir(exist_ok=True)
        (ws.path / "userland/flashboot.apfs").write_bytes(b"\x00" * 4096)
        (ws.path / "userland/root.apfs").write_bytes(b"\x00" * 4096)
        boot_img = ws.path / "stock-boot.img"
        boot_img.write_bytes(b"ANDROID!" + b"\x00" * 4096)

        env_pa3q = adb_disconnected_env()
        for k in ("DEVICE", "KIND"):
            env_pa3q.pop(k, None)
        env_pa3q["XL_DEVICE"] = "pa3q"

        r_rb = run_cmd(["bash", str(ws.path / "xl"), "restore-boot", str(boot_img)], cwd=ws.path, env=env_pa3q)
        if r_rb.returncode != 1 or "refusing restore-boot for pa3q" not in r_rb.combined or "Odin/Download mode required" not in r_rb.combined:
            return False, f"xl restore-boot <file> failed pa3q Odin refusal (rc={r_rb.returncode}): {r_rb.combined}"

        r_ab = run_cmd(["bash", str(ws.path / "xl"), "autoboot-image"], cwd=ws.path, env=env_pa3q)
        if r_ab.returncode != 1 or "profile has no AUTOBOOT_ARGS" not in r_ab.combined:
            return False, f"xl autoboot-image pa3q unexpected output (rc={r_ab.returncode}): {r_ab.combined}"

        # With XL_DEVICE=z3q (which has AUTOBOOT_ARGS), xl must still refuse prebuilt/loader.efi fallback
        env_z3q = adb_disconnected_env()
        for k in ("DEVICE", "KIND"):
            env_z3q.pop(k, None)
        env_z3q["XL_DEVICE"] = "z3q"
        r_z3q = run_cmd(["bash", str(ws.path / "xl"), "autoboot-image"], cwd=ws.path, env=env_z3q)
        if r_z3q.returncode != 1 or "loader xnuloader/loader.efi not found" not in r_z3q.combined:
            return False, f"xl failed prebuilt/loader.efi refusal for z3q (rc={r_z3q.returncode}): {r_z3q.combined}"
    return True, "xl refused restore-boot <file>, pa3q autoboot-image, and prebuilt/loader.efi fallback"


def t5_08_apfs_build_tool_host_compile_and_exec(ctx: RunContext) -> tuple[bool, str]:
    """Verify tools/apfs/build-tool.sh compiles apfs-tool cleanly into an isolated path."""
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t5_apfs_") as ws:
        out_bin = ws.path / "apfs-tool"
        res = run_cmd(
            ["bash", str(ctx.repo_root / "tools/apfs/build-tool.sh"), str(out_bin)],
            cwd=ctx.repo_root,
            timeout=60,
        )
        if res.returncode != 0 or not out_bin.is_file() or not os.access(out_bin, os.X_OK):
            return False, f"tools/apfs/build-tool.sh failed (rc={res.returncode}): {res.combined}"
        usage_res = run_cmd([str(out_bin)], cwd=ws.path, timeout=10)
        if usage_res.returncode <= 0 or "apfs-tool" not in usage_res.combined:
            return False, f"compiled apfs-tool usage check failed (rc={usage_res.returncode}): {usage_res.combined}"
    return True, f"tools/apfs/build-tool.sh compiled executable apfs-tool ({usage_res.returncode} on usage)"


def t5_09_configurationmaplib_guard_and_verified_compile(ctx: RunContext) -> tuple[bool, str]:
    """Verify ConfigurationMapLib.c fails without PA3Q_CONFIGMAP_VERIFIED and compiles/runs when supplied."""
    cfg_c = ctx.repo_root / "uefi/files/Platforms/Samsung/pa3qPkg/Library/ConfigurationMapLib/ConfigurationMapLib.c"
    if not cfg_c.is_file():
        return False, f"Missing {cfg_c}"

    header = """\
#pragma once
#include <stdint.h>
#define STATIC static
#define VOID void
#define OUT
#define UINT8 uint8_t
#define UINT32 uint32_t
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
typedef struct {
  const char *Key;
  uint64_t Value;
} EFI_CONFIGURATION_ENTRY_DESCRIPTOR;
"""
    probe_c = """\
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include "ConfigurationMapLib.c"

int main(void) {
  EFI_CONFIGURATION_ENTRY_DESCRIPTOR *desc = NULL;
  UINT8 count = 0;
  GetConfigurationMap(&desc, &count);
  if (desc == NULL || count != 10) {
    fprintf(stderr, "unexpected count=%u\\n", (unsigned)count);
    return 1;
  }
  for (UINT8 i = 0; i < count; i++) {
    if ((strcmp(desc[i].Key, "NumCpus") == 0 ||
         strcmp(desc[i].Key, "NumActiveCores") == 0 ||
         strcmp(desc[i].Key, "MaxCoreCnt") == 0) && desc[i].Value != 8) {
      fprintf(stderr, "unexpected %s=%llu\\n", desc[i].Key, (unsigned long long)desc[i].Value);
      return 2;
    }
  }
  return 0;
}
"""
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t5_cfg_") as ws:
        inc_dir = ws.path / "inc"
        (inc_dir / "Library").mkdir(parents=True)
        (inc_dir / "Library/ConfigurationMapLib.h").write_text(header, encoding="utf-8")

        unguarded = c_syntax_check([cfg_c], include_dirs=[inc_dir], cflags=["-Wall", "-Wextra"])
        if unguarded.returncode == 0 or "UNVERIFIED SM8750 configuration map" not in unguarded.combined:
            return False, f"ConfigurationMapLib.c failed PA3Q_CONFIGMAP_VERIFIED guard: {unguarded.combined}"

        ok, comp, run_res = c_compile_and_run(
            probe_c,
            ws.path,
            include_dirs=[inc_dir, cfg_c.parent],
            defines=[
                "PA3Q_CONFIGMAP_VERIFIED=1",
                "PA3Q_SHARED_IMEM_BASE_ADDR=0x14680000",
                "PA3Q_EUD_ENABLE_ADDR=0x088E0000",
                "PA3Q_DLOAD_COOKIE_ADDR=0x14680000",
                "PA3Q_DLOAD_COOKIE_VALUE=0x10",
            ],
            cflags=["-Werror"],
        )
        if comp.returncode != 0 or not ok or run_res is None:
            return False, f"ConfigurationMapLib.c verified probe failed: comp={comp.combined} run={run_res.combined if run_res else 'no run'}"
    return True, "ConfigurationMapLib.c enforces PA3Q_CONFIGMAP_VERIFIED and returns 8-core SM8750 entries when verified"


def t5_10_live_elf_probe_vs_shell_probe_parity_and_clean_tmp(ctx: RunContext) -> tuple[bool, str]:
    """Verify freestanding ELF pa3q-probe.c and --shell-probe parity on live SM-S938B with zero tmp residue."""
    ok_adb, msg_adb, props = adb_live_pa3q()
    if not ok_adb:
        return False, f"Live ADB unavailable: {msg_adb}"

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t5_probe_") as ws:
        ws.copy_rel("tools/android")
        env = os.environ.copy()
        env.pop("PA3Q_OUT_DIR", None)
        env.pop("OUT_DIR", None)

        out_elf = ws.path / "out_elf"
        out_sh = ws.path / "out_sh"
        r_elf = run_cmd(["bash", str(ws.path / "tools/android/pa3q-inspect.sh"), "-s", props["serial"], "-o", str(out_elf)], cwd=ws.path, env=env, timeout=45)
        if r_elf.returncode != 0:
            return False, f"ELF pa3q-inspect.sh failed (rc={r_elf.returncode}): {r_elf.combined}"
        r_sh = run_cmd(["bash", str(ws.path / "tools/android/pa3q-inspect.sh"), "-s", props["serial"], "-o", str(out_sh), "--shell-probe"], cwd=ws.path, env=env, timeout=45)
        if r_sh.returncode != 0:
            return False, f"--shell-probe pa3q-inspect.sh failed (rc={r_sh.returncode}): {r_sh.combined}"

        elf_txt = (out_elf / "probe.txt").read_text(encoding="utf-8", errors="replace")
        sh_txt = (out_sh / "probe.txt").read_text(encoding="utf-8", errors="replace")
        if "probe_mode=shell" in elf_txt:
            return False, f"default mode unexpectedly fell back to shell probe:\n{elf_txt}"
        for req in ("auxv pagesz=4096", "arch cntfrq_hz=19200000", "status=EACCES(13)", "probe_result=PASS"):
            if req not in elf_txt:
                return False, f"ELF probe.txt missing {req!r}:\n{elf_txt}"
        for req in ("probe_mode=shell", "uid=2000", "probe_result=PASS"):
            if req not in sh_txt:
                return False, f"shell probe.txt missing {req!r}:\n{sh_txt}"
        for txt in (elf_txt, sh_txt):
            if txt.lower().count("514f0014") < 6 or txt.lower().count("513f0014") < 2:
                return False, f"probe output missing 6+2 Oryon MIDR counts:\n{txt}"

        tmp_chk = run_cmd(["adb", "-s", props["serial"], "shell", "ls -a /data/local/tmp 2>/dev/null"])
        residue = [ln.strip() for ln in tmp_chk.stdout.splitlines() if ".pa3q-" in ln]
        if residue:
            return False, f"leftover hidden .pa3q-* files in /data/local/tmp: {residue}"
    return True, "freestanding ELF probe and --shell-probe match on live SM-S938B with zero /data/local/tmp residue"


TESTS: list[TestCase] = [
    TestCase("T5_01", 5, "F6", "mkxnuimg.py symmetrically rejects --device/DEVICE/XL_DEVICE vs UEFI_TARGET conflicts", t5_01_mkxnuimg_symmetric_device_uefi_target_conflict),
    TestCase("T5_02", 5, "F4", "xnuloader/loader.c PA3Q preprocessor & compiled C refusal guards", t5_02_xnuloader_pa3q_preprocessor_and_c_guards),
    TestCase("T5_03", 5, "F6+F1", "darwin-write.py --device z3q/redwood check refuses live pa3q via check_adb_device()", t5_03_darwin_write_live_pa3q_check_adb_device_refusal),
    TestCase("T5_04", 5, "F3+F5", "common/bootstrap.sh pa3q halts (rc=1) when Binaries/pa3q or pa3q.dtb missing", t5_04_bootstrap_pa3q_uefi_missing_inputs_halt),
    TestCase("T5_05", 5, "F3+F4", "common/build.sh pa3q refuses synthetic prebuilt/mach.* and prebuilt/loader.efi", t5_05_common_build_pa3q_refuses_prebuilt_fallbacks),
    TestCase("T5_06", 5, "F3+F6", "common/run.sh pa3q refuses fastboot boot with synthetic userland/*.apfs", t5_06_common_run_pa3q_refuses_fastboot_with_synthetic_apfs),
    TestCase("T5_07", 5, "F6", "xl refuses restore-boot <file>, pa3q autoboot-image, and prebuilt/loader.efi", t5_07_xl_restore_boot_autoboot_and_prebuilt_loader_refusal),
    TestCase("T5_08", 5, "F8+F7", "tools/apfs/build-tool.sh compiles apfs-tool cleanly into isolated path", t5_08_apfs_build_tool_host_compile_and_exec),
    TestCase("T5_09", 5, "F5", "ConfigurationMapLib.c enforces PA3Q_CONFIGMAP_VERIFIED and returns 8-core entries", t5_09_configurationmaplib_guard_and_verified_compile),
    TestCase("T5_10", 5, "F2+F1", "live ELF pa3q-probe vs --shell-probe parity & zero /data/local/tmp residue", t5_10_live_elf_probe_vs_shell_probe_parity_and_clean_tmp),
]
