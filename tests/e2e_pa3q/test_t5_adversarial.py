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
    verify_aarch64_elf,
)
from test_f6_packaging_safety import STUB_MULTI_ADB, _prepare_mkxnuimg_ws
from test_f7_xnu_gating import _extract_c_function, _strip_c_comments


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


def _extract_if_block(src_text: str, cond_regex: str) -> str | None:
    """Extract a complete `if (...) { ... }` block by matching braces."""
    pat = re.compile(cond_regex, re.S)
    m = pat.search(src_text)
    if not m:
        return None
    brace_idx = m.end() - 1
    depth = 0
    for i in range(brace_idx, len(src_text)):
        ch = src_text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return src_text[m.start() : i + 1]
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
    fn_run_kernel = _extract_c_fn_any_ret(loader_c, "run_kernel")
    gic_guard_early = (
        _extract_if_block(fn_run_kernel, r"if\s*\(\s*PLAT->io_base\s*==\s*0\s*\|\|[^;{}]*?PLAT->gic_dist\s*==\s*0[^;{}]*?\)\s*\{")
        if fn_run_kernel
        else None
    )
    gic_guard_dt = (
        _extract_if_block(fn_run_kernel, r"if\s*\(\s*plat->io_base\s*==\s*0\s*\|\|[^;{}]*?plat->gic_dist\s*==\s*0[^;{}]*?\)\s*\{")
        if fn_run_kernel
        else None
    )
    fn_log_name = _extract_c_fn_any_ret(loader_c, "log_partition_name")
    fn_find_log = _extract_c_fn_any_ret(loader_c, "find_log_partition")
    fn_parse = _extract_c_function(loader_c, "parse_payload")
    fn_darwin = _extract_c_function(loader_c, "block_is_darwin")
    if not all([m_hdr, m_plat_def, m_pa3q_def, m_block_defs, m_part_struct, m_pi_struct,
                fn_run_kernel, gic_guard_early, gic_guard_dt,
                fn_log_name, fn_find_log, fn_parse, fn_darwin]):
        missing_parts = [
            name for name, val in (
                ("m_hdr", m_hdr), ("m_plat_def", m_plat_def),
                ("m_pa3q_def", m_pa3q_def), ("m_block_defs", m_block_defs), ("m_part_struct", m_part_struct),
                ("m_pi_struct", m_pi_struct), ("fn_run_kernel", fn_run_kernel),
                ("gic_guard_early", gic_guard_early), ("gic_guard_dt", gic_guard_dt),
                ("fn_log_name", fn_log_name), ("fn_find_log", fn_find_log),
                ("fn_parse", fn_parse), ("fn_darwin", fn_darwin),
            ) if not val
        ]
        return False, f"failed to extract guard functions/structs from xnuloader/loader.c: {missing_parts}"

    assert fn_run_kernel is not None and gic_guard_early is not None and gic_guard_dt is not None
    if not re.search(r"\breturn\s+0\s*;", _strip_c_comments(gic_guard_early)):
        return False, f"run_kernel() early PLAT->gic_dist==0 guard lacks 'return 0;': {gic_guard_early}"
    if not re.search(r"\breturn\s+0\s*;", _strip_c_comments(gic_guard_dt)):
        return False, f"run_kernel() DT plat->gic_dist==0 guard lacks 'return 0;': {gic_guard_dt}"

    idx_early = fn_run_kernel.find(gic_guard_early)
    idx_choose = fn_run_kernel.find("choose_window(&pi)")
    idx_dt = fn_run_kernel.find(gic_guard_dt)
    idx_sub = fn_run_kernel.find("plat->gic_dist - plat->io_base")
    if idx_early < 0 or idx_choose < 0 or idx_early >= idx_choose:
        return False, "run_kernel() early PLAT->gic_dist == 0 guard does not precede choose_window(&pi)"
    if idx_dt < 0 or idx_sub < 0 or idx_dt >= idx_sub:
        return False, "run_kernel() DT plat->gic_dist == 0 guard does not precede plat->gic_dist - plat->io_base"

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

static int check_run_kernel_early_gic_guard(void) {{
{gic_guard_early}
  return 1;
}}

static int check_run_kernel_dt_gic_guard(const struct platform *plat) {{
{gic_guard_dt}
  return 1;
}}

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
  /* 4. Both run_kernel() gic_dist == 0 guard blocks actually execute return 0 for platform_pa3q */
  if (check_run_kernel_early_gic_guard() != 0) {{
    fprintf(stderr, "run_kernel early PLAT->gic_dist==0 guard did not return 0 for platform_pa3q\\n");
    return 4;
  }}
  if (check_run_kernel_dt_gic_guard(PLAT) != 0) {{
    fprintf(stderr, "run_kernel DT plat->gic_dist==0 guard did not return 0 for platform_pa3q\\n");
    return 5;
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
    return True, "xnuloader/loader.c PA3Q preprocessor & compiled guards (PAYLOAD_BASE=0, log_partition=NULL, both gic_dist=0 return 0, block_is_darwin) verified"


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
        if (
            rl.returncode != 1
            or "using prebuilt/loader.efi" in rl.combined
            or "needs a loader built for it" not in rl.combined
            or (ws.path / "xnuloader/loader.efi").exists()
        ):
            return False, f"common/build.sh pa3q did not refuse prebuilt/loader.efi in loader step (rc={rl.returncode}, efi_exists={(ws.path / 'xnuloader/loader.efi').exists()}): {rl.combined}"

        # 2b. Loader step with normal PATH (clang present) + explicit invalid LLD_LINK must fail fast
        env_bad_lld = os.environ.copy()
        for k in ("DEVICE", "XL_DEVICE", "UEFI_TARGET", "LOADER_TARGET", "PAYLOAD_BASE"):
            env_bad_lld.pop(k, None)
        env_bad_lld["LLD_LINK"] = "/nonexistent/lld-link"
        env_bad_lld["SKIP"] = "kernel images boot"
        rl_bad = run_cmd(["bash", str(ws.path / "common/build.sh"), "pa3q"], cwd=ws.path, env=env_bad_lld)
        if rl_bad.returncode != 1 or (ws.path / "xnuloader/loader.efi").exists() or "using prebuilt/loader.efi" in rl_bad.combined:
            return False, f"common/build.sh pa3q did not fail fast on LLD_LINK=/nonexistent/lld-link (rc={rl_bad.returncode}): {rl_bad.combined}"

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


def t5_11_mkxnuimg_rejects_zero_negative_addrs_and_empty_device(ctx: RunContext) -> tuple[bool, str]:
    """Verify mkxnuimg.py rejects PAYLOAD_BASE/FD_BASE/FD_SIZE <= 0 and explicit --device ''."""
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t5_mkaddr_") as ws:
        _pre, fd, dtb = _prepare_mkxnuimg_ws(ws, 0x300000)

        addr_cases = [
            ("PAYLOAD_BASE=0", {"PAYLOAD_BASE": "0"}),
            ("PAYLOAD_BASE=0x0", {"PAYLOAD_BASE": "0x0"}),
            ("PAYLOAD_BASE=-1", {"PAYLOAD_BASE": "-1"}),
            ("FD_BASE=0", {"FD_BASE": "0"}),
            ("FD_BASE=-1", {"FD_BASE": "-1"}),
            ("FD_SIZE=0", {"FD_SIZE": "0"}),
            ("FD_SIZE=-0x1000", {"FD_SIZE": "-0x1000"}),
        ]
        for idx, (label, override) in enumerate(addr_cases):
            out_img = ws.path / f"bad_addr_{idx}.img"
            env = os.environ.copy()
            for k in ("DEVICE", "XL_DEVICE", "UEFI_TARGET", "KIND"):
                env.pop(k, None)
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
            env.update(override)
            res = run_cmd(
                ["python3", "-B", str(ws.path / "mkxnuimg.py"), "--device", "pa3q", "-o", str(out_img)],
                cwd=ws.path,
                env=env,
            )
            if res.returncode == 0 or out_img.exists():
                return False, f"mkxnuimg.py accepted invalid address ({label}): rc={res.returncode}"
            if "must be > 0" not in res.combined:
                return False, f"mkxnuimg.py invalid address ({label}) lacked diagnostic: {res.combined}"

        # Explicit --device "" / "   " must fail rather than falling back to redwood
        dev_cases = [
            ("", {}, "empty --device '' with unset UEFI_TARGET"),
            ("   ", {}, "whitespace --device '   ' with unset UEFI_TARGET"),
            ("", {"UEFI_TARGET": "pa3q", "UEFI_FD": str(fd), "DTB": str(dtb), "FD_BASE": "0xA0000000", "FD_SIZE": "0x300000", "PAYLOAD_BASE": "0xB0000000"}, "empty --device '' with UEFI_TARGET=pa3q"),
        ]
        for idx, (dev_arg, extra_env, label) in enumerate(dev_cases):
            out_img = ws.path / f"bad_dev_{idx}.img"
            env = os.environ.copy()
            for k in ("DEVICE", "XL_DEVICE", "UEFI_TARGET", "KIND", "FD_BASE", "FD_SIZE", "PAYLOAD_BASE", "UEFI_FD", "DTB"):
                env.pop(k, None)
            env.update(extra_env)
            res = run_cmd(
                ["python3", "-B", str(ws.path / "mkxnuimg.py"), "--device", dev_arg, "-o", str(out_img)],
                cwd=ws.path,
                env=env,
            )
            if res.returncode == 0 or out_img.exists():
                return False, f"mkxnuimg.py accepted {label}: rc={res.returncode}"
            if "--device must not be empty" not in res.combined:
                return False, f"mkxnuimg.py {label} lacked diagnostic: {res.combined}"

        # Positive control: valid pa3q inputs succeed
        ok_img = ws.path / "ok_pa3q.img"
        ok_env = os.environ.copy()
        for k in ("DEVICE", "XL_DEVICE", "KIND"):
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
            return False, f"mkxnuimg.py positive control failed: {ok_res.combined}"
    return True, "mkxnuimg.py rejects zero/negative FD_BASE/FD_SIZE/PAYLOAD_BASE and explicit empty --device ''"


def t5_12_xl_multi_device_adb_resolution_adversarial(ctx: RunContext) -> tuple[bool, str]:
    """Verify xl resolves -s <serial> across multi-device ADB without bare adb failures."""
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t5_xlmulti_") as ws:
        ws.copy_tree(["xl", "common"])
        stub_dir = ws.path / "stub_bin"
        stub_dir.mkdir()
        (stub_dir / "adb").write_text(STUB_MULTI_ADB, encoding="utf-8")
        (stub_dir / "adb").chmod(0o755)
        (stub_dir / "fastboot").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        (stub_dir / "fastboot").chmod(0o755)

        env = os.environ.copy()
        for k in ("ANDROID_SERIAL", "DEVICE", "KIND"):
            env.pop(k, None)
        env["PATH"] = f"{stub_dir}:{env.get('PATH', '')}"
        env["XL_DEVICE"] = "pa3q"

        # 1. Multi-device pa3q present -> state == 'android' and enter includes ro.boot.flash.locked=1
        e_pa3q = {**env, "MOCK_ADB_MODE": "multi_pa3q"}
        r_state = run_cmd(["bash", str(ws.path / "xl"), "state"], cwd=ws.path, env=e_pa3q, timeout=15)
        if r_state.returncode != 0 or r_state.stdout.strip() != "android":
            return False, f"xl state failed in multi_pa3q (rc={r_state.returncode}): {r_state.combined!r}"
        r_enter = run_cmd(["bash", str(ws.path / "xl"), "enter"], cwd=ws.path, env=e_pa3q, timeout=15)
        if r_enter.returncode == 0 or "BOOT_VIA=odin" not in r_enter.combined or "ro.boot.flash.locked=1" not in r_enter.combined:
            return False, f"xl enter multi_pa3q missing Odin or ro.boot.flash.locked=1 (rc={r_enter.returncode}): {r_enter.combined!r}"

        # 2. Multi-device without pa3q -> state == 'absent' and enter refuses without flash.locked
        e_nopa3q = {**env, "MOCK_ADB_MODE": "multi_nopa3q"}
        r_abs = run_cmd(["bash", str(ws.path / "xl"), "state"], cwd=ws.path, env=e_nopa3q, timeout=15)
        if r_abs.returncode != 0 or r_abs.stdout.strip() != "absent":
            return False, f"xl state failed in multi_nopa3q (rc={r_abs.returncode}): {r_abs.combined!r}"
        r_enter_abs = run_cmd(["bash", str(ws.path / "xl"), "enter"], cwd=ws.path, env=e_nopa3q, timeout=15)
        if r_enter_abs.returncode == 0 or "BOOT_VIA=odin" not in r_enter_abs.combined or "ro.boot.flash.locked=" in r_enter_abs.combined:
            return False, f"xl enter multi_nopa3q unexpected (rc={r_enter_abs.returncode}): {r_enter_abs.combined!r}"
    return True, "xl resolves -s <serial> under multi-device ADB for state ('android'/'absent') and enter (ro.boot.flash.locked=1)"


def t5_13_fail_fast_ld_lld_lld_link_and_android_out_isolation(ctx: RunContext) -> tuple[bool, str]:
    """Verify explicit invalid LD_LLD/LLD_LINK fail fast across tools/android, xnuloader, and common/setup.sh."""
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t5_lldfail_") as ws:
        ws.copy_tree(["tools/android", "xnuloader", "common"])
        (ws.path / "tools/android/f2fs-resize").unlink(missing_ok=True)
        (ws.path / "xnuloader/loader.efi").unlink(missing_ok=True)
        (ws.path / "xnuloader/loader.obj").unlink(missing_ok=True)
        (ws.path / "userland").mkdir(parents=True, exist_ok=True)
        (ws.path / "userland/build.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        for gcmd in (
            ["git", "init"],
            ["git", "config", "user.name", "E2E Test"],
            ["git", "config", "user.email", "e2e@example.invalid"],
            ["git", "add", "common", "userland/build.sh"],
            ["git", "commit", "-m", "init"],
        ):
            gr = run_cmd(gcmd, cwd=ws.path, timeout=15)
            if gr.returncode != 0:
                return False, f"git init in IsolatedWorkspace failed: {gr.combined}"

        # 1. tools/android/build.sh with invalid LD_LLD fails fast and writes nothing
        iso_out = ws.path / "iso_out/f2fs-resize"
        env_bad_ld = os.environ.copy()
        env_bad_ld["LD_LLD"] = "/nonexistent/ld.lld"
        r_ld = run_cmd(["bash", str(ws.path / "tools/android/build.sh"), "-o", str(iso_out)], cwd=ws.path, env=env_bad_ld, timeout=20)
        if r_ld.returncode == 0 or "explicit LD_LLD=" not in r_ld.combined or iso_out.exists() or (ws.path / "tools/android/f2fs-resize").exists():
            return False, f"tools/android/build.sh did not fail fast on invalid LD_LLD (rc={r_ld.returncode}): {r_ld.combined}"

        # 2. tools/android/build.sh -o <isolated_path> builds static ARM64 ELF without polluting tools/android/
        env_ok_ld = os.environ.copy()
        env_ok_ld.pop("LD_LLD", None)
        env_ok_ld.pop("OUT", None)
        r_ok_ld = run_cmd(["bash", str(ws.path / "tools/android/build.sh"), "-o", str(iso_out)], cwd=ws.path, env=env_ok_ld, timeout=20)
        if r_ok_ld.returncode != 0 or not iso_out.is_file() or (ws.path / "tools/android/f2fs-resize").exists():
            return False, f"tools/android/build.sh -o failed or polluted default path (rc={r_ok_ld.returncode}): {r_ok_ld.combined}"
        ok_elf, elf_msg = verify_aarch64_elf(iso_out, expect_static=True)
        if not ok_elf:
            return False, f"tools/android/build.sh -o invalid ELF: {elf_msg}"

        # 3. xnuloader/build.sh with invalid LLD_LINK fails fast and never falls back to Homebrew
        env_bad_link = os.environ.copy()
        env_bad_link["LLD_LINK"] = "/nonexistent/lld-link"
        env_bad_link["LOADER_TARGET"] = "PA3Q"
        r_xnu = run_cmd(["bash", str(ws.path / "xnuloader/build.sh")], cwd=ws.path / "xnuloader", env=env_bad_link, timeout=20)
        if r_xnu.returncode == 0 or "explicit LLD_LINK=" not in r_xnu.combined or (ws.path / "xnuloader/loader.efi").exists():
            return False, f"xnuloader/build.sh did not fail fast on invalid LLD_LINK (rc={r_xnu.returncode}): {r_xnu.combined}"

        # 4. common/setup.sh with invalid LLD_LINK reports lld-link missing (never falls back to Homebrew)
        r_setup = run_cmd(["bash", str(ws.path / "common/setup.sh")], cwd=ws.path, env=env_bad_link, timeout=20)
        if r_setup.returncode != 0 or not re.search(r"^\s*lld-link\s+missing\b", r_setup.stdout, re.M) or "/opt/homebrew" in r_setup.stdout:
            return False, f"common/setup.sh did not reject invalid LLD_LINK cleanly (rc={r_setup.returncode}): {r_setup.combined}"

    return True, "explicit invalid LD_LLD/LLD_LINK fail fast across tools/android/build.sh, xnuloader/build.sh, and common/setup.sh; -o isolates output"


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
    TestCase("T5_11", 5, "F6", "mkxnuimg.py rejects zero/negative FD_BASE/FD_SIZE/PAYLOAD_BASE & empty --device", t5_11_mkxnuimg_rejects_zero_negative_addrs_and_empty_device),
    TestCase("T5_12", 5, "F6", "xl resolves -s <serial> across multi-device ADB for state & enter", t5_12_xl_multi_device_adb_resolution_adversarial),
    TestCase("T5_13", 5, "F2+F3+F4", "fail-fast explicit invalid LD_LLD/LLD_LINK & tools/android/build.sh -o isolation", t5_13_fail_fast_ld_lld_lld_link_and_android_out_isolation),
]
