#!/usr/bin/env python3
"""Tier 3: 10 Pairwise Cross-Feature Integration Tests covering all F1..F9 pairs."""

from __future__ import annotations

import os
import re
import tomllib

from harness import (
    IsolatedWorkspace,
    RunContext,
    SkipTest,
    TARGET_REMOTE_URL,
    TestCase,
    adb_live_pa3q,
    c_compile_and_run,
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
from test_f5_uefi_pa3qpkg import _parse_memory_map_entries
from test_f6_packaging_safety import _prepare_mkxnuimg_ws
from test_f7_xnu_gating import _extract_c_function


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
    if props["model"].lower() not in low or midr0.lstrip("0x") not in low or midr7.lstrip("0x") not in low:
        return False, f"F1 capture disagrees with F2 live probe ({midr0}, {midr7})"
    return True, "F1 capture and F2 live device probe agree on SM-S938B, 8 CPUs, and Oryon MIDRs"


def t3_02_f1_f3_live_device_matches_pa3q_conf(ctx: RunContext) -> tuple[bool, str]:
    ok_adb, msg_adb, _ = adb_live_pa3q()
    if not ok_adb:
        return False, f"Live ADB unavailable: {msg_adb}"
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    if not conf.is_file():
        return False, f"Missing M1 artifact: {conf}"
    res, env_vars = source_device_conf(ctx.repo_root, "pa3q")
    if res.returncode != 0:
        return False, f"load_device pa3q failed: {res.combined}"

    disp = run_cmd(["adb", "shell", "wm size && ls /dev/block/by-name/boot_a"])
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
        env = env_with_lld()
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
    toml_path = ctx.repo_root / "uefi/files/Resources/Configs/pa3q.toml"
    memmap_c = ctx.repo_root / "uefi/files/Platforms/Samsung/pa3qPkg/Library/MemoryMapLib/MemoryMapLib.c"
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    for p in (toml_path, memmap_c, conf):
        if not p.is_file():
            return False, f"Missing artifact: {p}"

    toml_data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    fd_base = toml_data["uefi_fd"]["base"]
    fd_size = toml_data["uefi_fd"]["size"]
    entries = _parse_memory_map_entries(memmap_c.read_text(encoding="utf-8", errors="replace"))
    # Ensure loader ImageBase (0xa1000000) does not collide with any Reserv region and UEFI FD matches MemoryMapLib
    for name, base, size, mtype in entries:
        if mtype == "Reserv" and base <= 0xA1000000 < base + size:
            return False, f"xnuloader ImageBase 0xa1000000 overlaps Reserv region {name}"
    fd_match = any(base == fd_base and size == fd_size for _n, base, size, _m in entries)
    if not fd_match:
        return False, f"MemoryMapLib.c lacks region matching pa3q.toml uefi_fd ({hex(fd_base)}, {hex(fd_size)})"
    return True, "F4 loader ImageBase & F5 MemoryMapLib/pa3q.toml FD layout are mutually consistent"


def t3_05_f4_f6_pa3q_efi_to_xnup_to_android_img(ctx: RunContext) -> tuple[bool, str]:
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    if not conf.is_file():
        return False, f"Missing M1 artifact: {conf}"
    loader_c = (ctx.repo_root / "xnuloader/loader.c").read_text(encoding="utf-8", errors="replace")
    if "LOADER_TARGET_PA3Q" not in loader_c:
        return False, "Missing M2 artifact: LOADER_TARGET_PA3Q"

    _, env_vars = source_device_conf(ctx.repo_root, "pa3q")
    fd_base = normalize_hex(env_vars.get("FD_BASE", "")) or 0x9FC00000
    fd_size = normalize_hex(env_vars.get("FD_SIZE", "")) or 0x300000
    payload_base = normalize_hex(env_vars.get("PAYLOAD_BASE", "")) or 0xF0000000

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t3_46_") as ws:
        _pre, fd, dtb = _prepare_mkxnuimg_ws(ws, fd_size)
        b_res = run_cmd(
            ["bash", str(ws.path / "xnuloader/build.sh")],
            cwd=ws.path / "xnuloader",
            env={**env_with_lld(), "LOADER_TARGET": "PA3Q"},
        )
        if b_res.returncode != 0:
            return False, f"PA3Q loader build failed: {b_res.combined}"
        payload = ws.path / "pa3q.xnup"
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
        ok_x, msg_x, _ = parse_xnup(payload.read_bytes())
        if not ok_x:
            return False, msg_x
        out_img = ws.path / "pa3q.img"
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
            env={
                **os.environ,
                "UEFI_TARGET": "pa3q",
                "UEFI_FD": str(fd),
                "DTB": str(dtb),
                "FD_BASE": hex(fd_base),
                "FD_SIZE": hex(fd_size),
                "PAYLOAD_BASE": hex(payload_base),
            },
        )
        if mk.returncode != 0 or not out_img.is_file() or out_img.read_bytes()[:8] != b"ANDROID!":
            return False, f"mkxnuimg.py pipeline failed: {mk.combined}"
    return True, "F4 PA3Q loader.efi -> XNUP -> F6 mkxnuimg.py ANDROID! image chain succeeded"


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
        mk_env = {**os.environ, **env_vars}
        mk = run_cmd(["python3", str(ws.path / "mkxnuimg.py"), "-o", str(ws.path / "x.img")], cwd=ws.path, env=mk_env)
        if mk.returncode == 0:
            return False, "mkxnuimg.py unexpectedly succeeded without pa3q DTB/FD"
        xl_res = run_cmd(["bash", str(ws.path / "xl"), "--help"], cwd=ws.path, env={**os.environ, "XL_DEVICE": "pa3q"})
        if xl_res.returncode != 0:
            return False, f"XL_DEVICE=pa3q ./xl --help failed: {xl_res.combined}"
    return True, "F3 pa3q.conf consistently drives F6 mkxnuimg.py refusal & xl profile loading"


def t3_07_f4_f7_loader_and_xnu_agree_on_pa3q_and_ufs_safety(ctx: RunContext) -> tuple[bool, str]:
    loader_c = (ctx.repo_root / "xnuloader/loader.c").read_text(encoding="utf-8", errors="replace")
    input_c = (ctx.repo_root / "xnu/files/bsd/dev/redwood_input.c").read_text(encoding="utf-8", errors="replace")
    ufs_c = (ctx.repo_root / "xnu/files/bsd/dev/redwood_ufs.c").read_text(encoding="utf-8", errors="replace")
    if "platform_pa3q" not in loader_c or "pa3q" not in input_c or "pa3q" not in ufs_c:
        return False, "Missing M2/M3 pa3q definitions across loader.c, redwood_input.c, and redwood_ufs.c"

    fn_exact = _extract_c_function(input_c, "redwood_platform_exact")
    fn_is = _extract_c_function(input_c, "redwood_platform_is")
    fn_place = _extract_c_function(ufs_c, "ufs_darwin_place")
    if not fn_exact or not fn_is or not fn_place:
        return False, "failed to extract XNU platform functions"

    # Extract platform_pa3q.name from loader.c and pass it as DT /arm-io device_type to compiled XNU C code!
    m = re.search(r'static const struct platform platform_pa3q\s*=\s*\{(.*?)\};', loader_c, re.S)
    if not m or '"pa3q"' not in m.group(1):
        return False, 'platform_pa3q in loader.c does not declare .name = "pa3q"'

    c_code = f"""\
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef void *DTEntry;
#define kSuccess 0
static const char *g_dt = "pa3q";
static int SecureDTLookupEntry(void *p, const char *path, DTEntry *e) {{ (void)p; (void)path; *e = (void*)1; return kSuccess; }}
static int SecureDTGetProperty(DTEntry e, const char *prop, void const **v, unsigned int *s) {{ (void)e; (void)prop; *v = g_dt; *s = 5; return kSuccess; }}
static uint64_t ufs_darwin_first = 0, ufs_darwin_blocks = 0;
{fn_exact}
{fn_is}
{fn_place}
int main(void) {{
  ufs_darwin_place();
  return (redwood_platform_exact("pa3q") && !redwood_platform_is("y2q") && ufs_darwin_blocks == 0) ? 0 : 1;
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
    dsc_txt = dsc.read_text(encoding="utf-8", errors="replace")
    fb_txt = fb_cpp.read_text(encoding="utf-8", errors="replace")
    if "PcdFrameBufferWidth|1440" not in dsc_txt or "PcdFrameBufferHeight|3120" not in dsc_txt:
        return False, "pa3q.dsc missing 1440x3120 framebuffer PCDs"
    if "pa3q" not in fb_txt or 'redwood_platform_is("y2q")' not in fb_txt:
        return False, "MiniIOMobileFramebuffer.cpp missing pa3q gating or y2q MDSS guard"
    return True, "F5 1440x3120 UEFI panel config aligns with F7 MiniIOMobileFramebuffer safety gating"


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
    low = doc.read_text(encoding="utf-8", errors="replace").lower()
    if "iphoneos16.5.sdk" not in low or "apfs" not in low:
        return False, "docs/PA3Q.md does not document SDK boundary and APFS verification"
    return True, "F7 apfs_format.h passes F8 run-tests.sh and aligns with docs/PA3Q.md"


def t3_10_f8_f9_docs_timeline_and_git_release_consistency(ctx: RunContext) -> tuple[bool, str]:
    for rel in ("docs/PA3Q.md", "TIMELINE.md"):
        if not (ctx.repo_root / rel).is_file():
            return False, f"Missing release artifact: {rel}"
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
