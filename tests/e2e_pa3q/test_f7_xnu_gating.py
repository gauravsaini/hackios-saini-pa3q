#!/usr/bin/env python3
"""F7: XNU pa3q Platform & Core Driver Gating (xnu/files/, xnu/redwood.patch, xnu-build.sh)."""

from __future__ import annotations

import os
from pathlib import Path
import re

from harness import (
    IsolatedWorkspace,
    RunContext,
    TestCase,
    c_compile_and_run,
    run_cmd,
)


def _extract_c_function(src_text: str, func_name: str) -> str | None:
    """Extract a top-level C function definition by matching braces."""
    pat = re.compile(rf"(?:static\s+)?(?:bool|void|int)\s*\n?\s*{re.escape(func_name)}\s*\([^)]*\)\s*\{{", re.S)
    m = pat.search(src_text)
    if not m:
        return None
    start = m.start()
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


def _strip_c_comments(text: str) -> str:
    """Strip /* ... */ and // ... comments from C/C++ source for structural guard checks."""
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"//[^\n]*", "", text)
    return text


def _verify_redwood_ufs_pa3q_guards(ufs_c: str) -> tuple[bool, str]:
    """Verify ufs_darwin_place(), ufs_write, and ufs_native pa3q guards are actively coded."""
    fn_place = _extract_c_function(ufs_c, "ufs_darwin_place")
    if not fn_place:
        return False, "failed to extract ufs_darwin_place() from redwood_ufs.c"
    place_clean = _strip_c_comments(fn_place)
    m_pa3q_place = re.search(
        r'if\s*\(\s*redwood_platform_exact\s*\(\s*"pa3q"\s*\)\s*\)\s*\{[^}]*return\s*;',
        place_clean,
        re.S,
    )
    if not m_pa3q_place:
        return False, "ufs_darwin_place() missing active if (redwood_platform_exact(\"pa3q\")) { return; } guard"
    idx_redwood = place_clean.find('redwood_platform_is("redwood")')
    idx_z3q = place_clean.find('redwood_platform_exact("z3q")')
    if (idx_redwood >= 0 and m_pa3q_place.start() > idx_redwood) or (idx_z3q >= 0 and m_pa3q_place.start() > idx_z3q):
        return False, "ufs_darwin_place() pa3q guard does not precede redwood/z3q branches"

    fn_init = _extract_c_function(ufs_c, "redwood_ufs_init")
    if not fn_init:
        return False, "failed to extract redwood_ufs_init() from redwood_ufs.c"
    init_clean = _strip_c_comments(fn_init)

    m_write = re.search(
        r'PE_parse_boot_argn\s*\(\s*"ufs_write".*?(?=PE_parse_boot_argn\s*\(\s*"ufs_native")',
        init_clean,
        re.S,
    )
    if not m_write:
        return False, "failed to isolate ufs_write block inside redwood_ufs_init()"
    write_blk = m_write.group(0)
    m_pa3q_wr = re.search(
        r'if\s*\(\s*redwood_platform_exact\s*\(\s*"pa3q"\s*\)\s*\)\s*\{[^}]*\}\s*else\s*\{',
        write_blk,
        re.S,
    )
    idx_offer = write_blk.find("write_part_plus_one")
    if not m_pa3q_wr or idx_offer < 0 or m_pa3q_wr.start() > idx_offer:
        return False, "redwood_ufs_init() ufs_write block missing if (redwood_platform_exact(\"pa3q\")) { ... } else { ... } guard before write_part_plus_one"

    m_native = re.search(
        r'PE_parse_boot_argn\s*\(\s*"ufs_native".*?(?=PE_parse_boot_argn\s*\(\s*"ufs_bench")',
        init_clean,
        re.S,
    )
    if not m_native:
        return False, "failed to isolate ufs_native block inside redwood_ufs_init()"
    native_blk = m_native.group(0)
    m_nat_guard = re.search(
        r'if\s*\(\s*!redwood_platform_is\s*\(\s*"redwood"\s*\)\s*&&\s*!redwood_platform_is\s*\(\s*"y2q"\s*\)\s*\)\s*\{[^}]*\}\s*else\s*\{',
        native_blk,
        re.S,
    )
    idx_probe = native_blk.find("ufshc_probe")
    if not m_nat_guard or idx_probe < 0 or m_nat_guard.start() > idx_probe:
        return False, "redwood_ufs_init() ufs_native block missing !redwood_platform_is(\"redwood\") && !redwood_platform_is(\"y2q\") guard before ufshc_probe"

    return True, "ufs_darwin_place(), ufs_write, and ufs_native pa3q guards verified"


def _run_platform_harness(repo_root: Path, dt_device_type: str | None, probe_expr: str) -> tuple[bool, str]:
    """Compile real redwood_platform_exact/redwood_platform_is/ufs_darwin_place from xnu/files/ and run."""
    input_c = (repo_root / "xnu/files/bsd/dev/redwood_input.c").read_text(encoding="utf-8", errors="replace")
    ufs_c = (repo_root / "xnu/files/bsd/dev/redwood_ufs.c").read_text(encoding="utf-8", errors="replace")

    fn_exact = _extract_c_function(input_c, "redwood_platform_exact")
    fn_is = _extract_c_function(input_c, "redwood_platform_is")
    fn_place = _extract_c_function(ufs_c, "ufs_darwin_place")
    if not fn_exact or not fn_is or not fn_place:
        return False, "failed to extract redwood_platform_exact / redwood_platform_is / ufs_darwin_place from xnu/files"

    dt_lit = f'"{dt_device_type}"' if dt_device_type is not None else "NULL"
    harness_c = f"""\
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef void *DTEntry;
#define kSuccess 0
static const char *g_dt_type = {dt_lit};
static int SecureDTLookupEntry(void *p, const char *path, DTEntry *e) {{
  (void)p;
  if (strcmp(path, "/arm-io") == 0 && g_dt_type != NULL) {{ *e = (void *)1; return kSuccess; }}
  return -1;
}}
static int SecureDTGetProperty(DTEntry e, const char *prop, void const **val, unsigned int *sz) {{
  (void)e;
  if (strcmp(prop, "device_type") == 0 && g_dt_type != NULL) {{
    *val = g_dt_type;
    *sz = (unsigned int)(strlen(g_dt_type) + 1);
    return kSuccess;
  }}
  return -1;
}}
static uint64_t ufs_darwin_first = 0, ufs_darwin_blocks = 0;
{fn_exact}
{fn_is}
{fn_place}
int main(void) {{
  ufs_darwin_first = 28904448ULL;
  ufs_darwin_blocks = 33554427ULL;
  ufs_darwin_place();
  if (!({probe_expr})) {{
    fprintf(stderr, "assertion failed for dt=%s: first=%llu blocks=%llu\\n",
            g_dt_type ? g_dt_type : "NULL",
            (unsigned long long)ufs_darwin_first,
            (unsigned long long)ufs_darwin_blocks);
    return 1;
  }}
  return 0;
}}
"""
    with IsolatedWorkspace(repo_root, prefix="e2e_f7_c_") as ws:
        ok, comp, run_res = c_compile_and_run(harness_c, ws.path)
        if comp.returncode != 0:
            return False, f"C harness compile failed: {comp.combined}"
        if not ok or run_res is None:
            return False, f"C harness assertion failed: {run_res.combined if run_res else 'no run'}"
    return True, f"compiled XNU C functions passed assertion ({probe_expr})"


def f7_t1_01_redwood_input_supports_pa3q(ctx: RunContext) -> tuple[bool, str]:
    input_text = (ctx.repo_root / "xnu/files/bsd/dev/redwood_input.c").read_text(encoding="utf-8", errors="replace")
    if "pa3q" not in input_text:
        return False, "Missing M3 artifact: pa3q handling/documentation in xnu/files/bsd/dev/redwood_input.c"
    return _run_platform_harness(
        ctx.repo_root,
        "pa3q",
        'redwood_platform_exact("pa3q") && redwood_platform_is("pa3q")',
    )


def f7_t1_02_redwood_ufs_refuses_z3q_sda38_on_pa3q(ctx: RunContext) -> tuple[bool, str]:
    ufs_text = (ctx.repo_root / "xnu/files/bsd/dev/redwood_ufs.c").read_text(encoding="utf-8", errors="replace")
    ok_guard, msg_guard = _verify_redwood_ufs_pa3q_guards(ufs_text)
    if not ok_guard:
        return False, msg_guard
    return _run_platform_harness(
        ctx.repo_root,
        "pa3q",
        "ufs_darwin_first == 0 && ufs_darwin_blocks == 0",
    )


def f7_t1_03_framebuffer_pa3q_gating_and_safety(ctx: RunContext) -> tuple[bool, str]:
    fb_path = ctx.repo_root / "xnu/files/iokit/Kernel/MiniIOMobileFramebuffer.cpp"
    if not fb_path.is_file():
        return False, f"Missing {fb_path}"
    fb_text = fb_path.read_text(encoding="utf-8", errors="replace")
    if "pa3q" not in fb_text:
        return False, "Missing M3 artifact: pa3q display/safety gating in MiniIOMobileFramebuffer.cpp"
    m_panel = re.search(r"panelInit\s*\([^)]*\)\s*\{.*", fb_text, re.S)
    if not m_panel:
        return False, "MiniIOMobileFramebuffer.cpp missing panelInit()"
    panel_clean = _strip_c_comments(m_panel.group(0))
    gate_idx = panel_clean.find('!redwood_platform_is("y2q")')
    map_idx = panel_clean.find("ml_io_map(MDSS_BASE")
    if gate_idx < 0 or map_idx < 0 or gate_idx >= map_idx:
        return False, "MiniIOMobileFramebuffer.cpp panelInit() missing !redwood_platform_is(\"y2q\") gate before ml_io_map(MDSS_BASE, ...)"
    if "panelClocks()" not in panel_clean or "gPanelPhys" not in panel_clean:
        return False, "MiniIOMobileFramebuffer.cpp panelInit() appears incomplete/stubbed"
    return True, "MiniIOMobileFramebuffer.cpp has pa3q awareness and guards MDSS_BASE in panelInit() to y2q/z3q"


def f7_t1_04_xnu_redwood_patch_synchronized_with_pa3q(ctx: RunContext) -> tuple[bool, str]:
    patch_path = ctx.repo_root / "xnu/redwood.patch"
    if not patch_path.is_file():
        return False, f"Missing {patch_path}"
    patch_text = patch_path.read_text(encoding="utf-8", errors="replace")
    if len(patch_text) < 50000 or "diff --git" not in patch_text:
        return False, f"xnu/redwood.patch is empty, stubbed, or not a valid full git diff ({len(patch_text)} bytes)"
    required_hunks = [
        ("BOOTSTRAP_TABLE_SIZE", "BOOTSTRAP_TABLE_SIZE"),
        ("ARM_PGBYTES * 32", "ARM_PGBYTES * 32"),
        ("0xFFFFFF", "0xFFFFFF Aff2 MPIDR mask"),
        ("ml_choose_slow_core_partners", "ml_choose_slow_core_partners"),
        ("pa3q", "pa3q"),
    ]
    missing = [label for tok, label in required_hunks if tok not in patch_text]
    if missing or ("Aff2" not in patch_text and "Affinity0..2" not in patch_text):
        return False, f"xnu/redwood.patch missing expected pa3q-era hunks: {missing or ['Aff2/Affinity0..2']}"
    return True, f"xnu/redwood.patch ({len(patch_text)} bytes) includes synchronized pa3q-era hunks"


def f7_t1_05_non_regression_z3q_y2q_redwood_platform_matching(ctx: RunContext) -> tuple[bool, str]:
    cases = [
        ("z3q", 'redwood_platform_exact("z3q") && redwood_platform_is("y2q") && ufs_darwin_first == 28904448ULL && ufs_darwin_blocks == 33554427ULL'),
        ("y2q", 'redwood_platform_exact("y2q") && !redwood_platform_exact("z3q") && ufs_darwin_first == 28904192ULL'),
        ("redwood", 'redwood_platform_exact("redwood") && ufs_darwin_first == 25374720ULL && ufs_darwin_blocks == 5242875ULL'),
        ("qemu-virt", 'redwood_platform_exact("qemu-virt") && ufs_darwin_blocks == 0'),
    ]
    for dt, expr in cases:
        ok, msg = _run_platform_harness(ctx.repo_root, dt, expr)
        if not ok:
            return False, f"regression on {dt}: {msg}"
    return True, "z3q, y2q, redwood, and qemu-virt platform matching & UFS LBA bounds preserved"


def f7_t2_01_pa3q_never_matches_y2q_z3q_or_redwood(ctx: RunContext) -> tuple[bool, str]:
    return _run_platform_harness(
        ctx.repo_root,
        "pa3q",
        '!redwood_platform_exact("y2q") && !redwood_platform_is("y2q") && '
        '!redwood_platform_exact("z3q") && !redwood_platform_is("z3q") && '
        '!redwood_platform_exact("redwood") && !redwood_platform_is("redwood")',
    )


def f7_t2_02_pa3q_never_selects_legacy_darwin_lba(ctx: RunContext) -> tuple[bool, str]:
    ufs_text = (ctx.repo_root / "xnu/files/bsd/dev/redwood_ufs.c").read_text(encoding="utf-8", errors="replace")
    ok_guard, msg_guard = _verify_redwood_ufs_pa3q_guards(ufs_text)
    if not ok_guard:
        return False, msg_guard
    return _run_platform_harness(
        ctx.repo_root,
        "pa3q",
        "ufs_darwin_first != 28904448ULL && ufs_darwin_first != 28904192ULL && ufs_darwin_first != 25374720ULL",
    )


def f7_t2_03_xnu_build_sh_missing_xnu_src_fails_cleanly(ctx: RunContext) -> tuple[bool, str]:
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f7_xnubld_") as ws:
        ws.copy_rel("xnu-build.sh")
        ws.copy_rel("xnu-env.sh")
        env = os.environ.copy()
        env["XNU_SRC"] = str(ws.path / "nonexistent_xnu_src")
        res = run_cmd(["bash", str(ws.path / "xnu-build.sh")], cwd=ws.path, env=env)
        if res.returncode == 0:
            return False, "xnu-build.sh exited 0 when XNU_SRC does not exist"
        if "missing required external build inputs" not in res.combined or "MakeInc.def" not in res.combined:
            return False, f"xnu-build.sh failed without expected missing-input/MakeInc.def diagnostic: {res.combined}"
    return True, f"xnu-build.sh failed cleanly (rc={res.returncode}) when XNU_SRC missing"


def f7_t2_04_speaker_guard_test_compiles_and_passes(ctx: RunContext) -> tuple[bool, str]:
    guard_test = ctx.repo_root / "tools/guard_test.c"
    guard_c = ctx.repo_root / "xnu/files/bsd/dev/redwood_guard.c"
    audio_h = ctx.repo_root / "xnu/files/bsd/sys/redwood_audio.h"
    for p in (guard_test, guard_c, audio_h):
        if not p.is_file():
            return False, f"Missing guard test input: {p}"

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f7_guard_") as ws:
        inc_sys = ws.path / "inc/sys"
        inc_sys.mkdir(parents=True)
        (inc_sys / "redwood_audio.h").write_text(audio_h.read_text(encoding="utf-8"), encoding="utf-8")
        (inc_sys / "ioccom.h").write_text("#define _IOW(g, n, t) 0\n", encoding="utf-8")
        out_bin = ws.path / "guard_test"
        comp = run_cmd(
            [
                "/usr/bin/clang",
                "-O2",
                "-Wall",
                "-DKERNEL",
                f"-I{ws.path / 'inc'}",
                str(guard_test),
                str(guard_c),
                "-lm",
                "-o",
                str(out_bin),
            ]
        )
        if comp.returncode != 0:
            return False, f"guard_test compile failed: {comp.combined}"
        run_res = run_cmd([str(out_bin)], cwd=ws.path)
        if run_res.returncode != 0:
            return False, f"guard_test execution failed: {run_res.combined}"
    return True, "tools/guard_test.c compiled and passed against xnu/files/bsd/dev/redwood_guard.c"


def f7_t2_05_loader_block_static_assert_abi_matches(ctx: RunContext) -> tuple[bool, str]:
    ufs_text = (ctx.repo_root / "xnu/files/bsd/dev/redwood_ufs.c").read_text(encoding="utf-8", errors="replace")
    m2 = re.search(r"(struct loader_block_part\s*\{.*?_Static_assert\(__builtin_offsetof\(struct loader_block,\s*ask\)\s*==\s*128.*?\);)", ufs_text, re.S)
    if not m2:
        return False, "could not extract loader_block structs from redwood_ufs.c"
    c_code = f"""\
#include <stdint.h>
#define BLOCK_MAX_PARTS 160
{m2.group(1)}
int main(void) {{
  return sizeof(struct loader_block) > 128 ? 0 : 1;
}}
"""
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f7_abi_") as ws:
        ok, comp, run_res = c_compile_and_run(c_code, ws.path)
        if comp.returncode != 0 or not ok:
            return False, f"struct loader_block _Static_assert failed: {comp.combined} {run_res.combined if run_res else ''}"
    return True, "struct loader_block _Static_assert(__builtin_offsetof(ask) == 128) compiled and passed"


TESTS: list[TestCase] = [
    TestCase("F7_T1_01", 1, "F7", "redwood_input.c supports & matches pa3q in compiled C harness", f7_t1_01_redwood_input_supports_pa3q),
    TestCase("F7_T1_02", 1, "F7", "redwood_ufs.c refuses z3q sda38 LBA writes on pa3q", f7_t1_02_redwood_ufs_refuses_z3q_sda38_on_pa3q),
    TestCase("F7_T1_03", 1, "F7", "MiniIOMobileFramebuffer.cpp guards SM8250 MDSS & supports pa3q", f7_t1_03_framebuffer_pa3q_gating_and_safety),
    TestCase("F7_T1_04", 1, "F7", "xnu/redwood.patch synchronized with pa3q changes", f7_t1_04_xnu_redwood_patch_synchronized_with_pa3q),
    TestCase("F7_T1_05", 1, "F7", "non-regression: z3q/y2q/redwood/qemu-virt platform matching", f7_t1_05_non_regression_z3q_y2q_redwood_platform_matching),
    TestCase("F7_T2_01", 2, "F7", "pa3q never matches y2q, z3q, or redwood in C harness", f7_t2_01_pa3q_never_matches_y2q_z3q_or_redwood),
    TestCase("F7_T2_02", 2, "F7", "pa3q never selects z3q/y2q/redwood darwin LBA", f7_t2_02_pa3q_never_selects_legacy_darwin_lba),
    TestCase("F7_T2_03", 2, "F7", "xnu-build.sh fails cleanly on missing XNU_SRC", f7_t2_03_xnu_build_sh_missing_xnu_src_fails_cleanly),
    TestCase("F7_T2_04", 2, "F7", "tools/guard_test.c compiles & passes against redwood_guard.c", f7_t2_04_speaker_guard_test_compiles_and_passes),
    TestCase("F7_T2_05", 2, "F7", "struct loader_block _Static_assert ABI check passes", f7_t2_05_loader_block_static_assert_abi_matches),
]
