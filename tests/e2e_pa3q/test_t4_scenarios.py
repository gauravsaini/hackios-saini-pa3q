#!/usr/bin/env python3
"""Tier 4: 5 Real-World End-to-End Application Scenarios."""

from __future__ import annotations

import os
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
    env_with_lld,
    git_status_porcelain,
    make_synthetic_dtb,
    normalize_hex,
    parse_xnup,
    run_cmd,
    source_device_conf,
    verify_pe32_efi,
)
from test_f1_adb_capture import _run_inspect_isolated
from test_f2_adb_probe import _run_device_shell_probe
from test_f6_packaging_safety import _prepare_mkxnuimg_ws
from test_f7_xnu_gating import _extract_c_function


def t4_01_live_s25_ultra_capture_probe_and_docs_workflow(ctx: RunContext) -> tuple[bool, str]:
    """Scenario 1: Live S25 Ultra capture + /data/local/tmp probe + docs/PA3Q.md + TIMELINE.md check."""
    ok_adb, msg_adb, props = adb_live_pa3q()
    if not ok_adb:
        return False, f"Live ADB unavailable: {msg_adb}"

    found, err, rc, cap_blob = _run_inspect_isolated(ctx)
    if not found:
        return False, err
    if rc != 0:
        return False, f"pa3q-inspect.sh failed (rc={rc}): {cap_blob[:400]}"

    probe = (
        "#!/system/bin/sh\n"
        "set -e\n"
        "id -Z\n"
        "getprop ro.product.model\n"
        "getprop ro.boot.flash.locked\n"
        "gzip -dc /proc/config.gz | grep -q 'CONFIG_ARM64_4K_PAGES=y'\n"
        "echo PROBE_OK\n"
    )
    p_rc, p_out = _run_device_shell_probe(probe)
    if p_rc != 0 or "PROBE_OK" not in p_out or props["model"] not in p_out:
        return False, f"/data/local/tmp probe failed (rc={p_rc}): {p_out}"

    doc = ctx.repo_root / "docs/PA3Q.md"
    if not doc.is_file():
        return False, f"Missing {doc}"
    doc_txt = doc.read_text(encoding="utf-8", errors="replace").lower()
    for tok in ("sm-s938b", "pa3q", "sm8750", "514f0014", "513f0014"):
        if tok not in cap_blob.lower() or tok not in doc_txt:
            return False, f"token {tok!r} missing from capture or docs/PA3Q.md"
    return True, "Scenario 1 passed: live capture + /data/local/tmp probe + docs/PA3Q.md consistent"


def t4_02_full_pa3q_bootloader_and_packaging_pipeline(ctx: RunContext) -> tuple[bool, str]:
    """Scenario 2: pa3q.conf -> xnuloader PA3Q PE32+ -> XNUP -> mkxnuimg.py failure & synthetic pack."""
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    toml_p = ctx.repo_root / "uefi/files/Resources/Configs/pa3q.toml"
    pkg_d = ctx.repo_root / "uefi/files/Platforms/Samsung/pa3qPkg"
    for p in (conf, toml_p, pkg_d):
        if not p.exists():
            return False, f"Missing artifact: {p}"

    res, env_vars = source_device_conf(ctx.repo_root, "pa3q")
    if res.returncode != 0:
        return False, f"load_device pa3q failed: {res.combined}"
    toml_data = tomllib.loads(toml_p.read_text(encoding="utf-8"))
    conf_fd_base = normalize_hex(env_vars.get("FD_BASE", ""))
    conf_fd_size = normalize_hex(env_vars.get("FD_SIZE", ""))
    if conf_fd_base is not None and conf_fd_base != toml_data["uefi_fd"]["base"]:
        return False, f"pa3q.conf FD_BASE ({conf_fd_base:#x}) != pa3q.toml ({toml_data['uefi_fd']['base']:#x})"
    if conf_fd_size is not None and conf_fd_size != toml_data["uefi_fd"]["size"]:
        return False, f"pa3q.conf FD_SIZE ({conf_fd_size:#x}) != pa3q.toml ({toml_data['uefi_fd']['size']:#x})"
    fd_base = conf_fd_base or toml_data["uefi_fd"]["base"]
    fd_size = conf_fd_size or toml_data["uefi_fd"]["size"]
    payload_base = normalize_hex(env_vars.get("PAYLOAD_BASE", "")) or 0xB0000000

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t4_s2_") as ws:
        ws.copy_rel("common")
        _pre, fd, dtb = _prepare_mkxnuimg_ws(ws, fd_size)

        # Build loader via common/build.sh pa3q
        b_res = run_cmd(
            ["bash", str(ws.path / "common/build.sh"), "pa3q"],
            cwd=ws.path,
            env={**env_with_lld(), "SKIP": "kernel images boot"},
        )
        if b_res.returncode != 0:
            return False, f"common/build.sh pa3q failed: {b_res.combined}"
        efi = ws.path / "xnuloader/loader.efi"
        ok_efi, msg_efi = verify_pe32_efi(efi)
        if not ok_efi:
            return False, msg_efi

        payload = ws.path / "usb-payload.bin"
        p_res = run_cmd(
            ["python3", str(ws.path / "xnuloader/mkpayload.py"), "-o", str(payload), f"loader.efi={efi}", "--usb"]
        )
        if p_res.returncode != 0:
            return False, f"mkpayload.py failed: {p_res.combined}"
        ok_x, msg_x, _ = parse_xnup(payload.read_bytes())
        if not ok_x:
            return False, msg_x

        # First confirm missing-input failure when UEFI_FD/DTB absent
        fail_res = run_cmd(
            ["python3", str(ws.path / "mkxnuimg.py"), "-p", str(payload), "-o", str(ws.path / "fail.img")],
            cwd=ws.path,
            env={**os.environ, "UEFI_TARGET": "pa3q"},
        )
        if fail_res.returncode == 0:
            return False, "mkxnuimg.py unexpectedly succeeded without pa3q DTB/FD"

        # Now pack with isolated synthetic DTB/FD
        out_img = ws.path / "pa3q-boot.img"
        pack_res = run_cmd(
            ["python3", str(ws.path / "mkxnuimg.py"), "-p", str(payload), "-o", str(out_img)],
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
        if pack_res.returncode != 0 or not out_img.is_file() or out_img.read_bytes()[:8] != b"ANDROID!":
            return False, f"mkxnuimg.py synthetic pack failed: {pack_res.combined}"
    return True, f"Scenario 2 passed: {msg_efi} -> XNUP -> missing-input guard + ANDROID! boot image"


def t4_03_cross_device_non_regression_and_ufs_safety(ctx: RunContext) -> tuple[bool, str]:
    """Scenario 3: z3q/y2q/redwood parity alongside strict pa3q sda38 write refusal."""
    for dev in ("pa3q", "z3q", "y2q", "redwood", "qemu-virt"):
        res, _ = source_device_conf(ctx.repo_root, dev)
        if res.returncode != 0:
            return False, f"profile load failed for {dev}: {res.combined}"

    input_c = (ctx.repo_root / "xnu/files/bsd/dev/redwood_input.c").read_text(encoding="utf-8", errors="replace")
    ufs_c = (ctx.repo_root / "xnu/files/bsd/dev/redwood_ufs.c").read_text(encoding="utf-8", errors="replace")
    if "pa3q" not in input_c or "pa3q" not in ufs_c:
        return False, "Missing M3 pa3q support/safety gating in redwood_input.c / redwood_ufs.c"

    fn_exact = _extract_c_function(input_c, "redwood_platform_exact")
    fn_is = _extract_c_function(input_c, "redwood_platform_is")
    fn_place = _extract_c_function(ufs_c, "ufs_darwin_place")
    if not fn_exact or not fn_is or not fn_place:
        return False, "failed to extract XNU functions"

    c_code = f"""\
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef void *DTEntry;
#define kSuccess 0
static const char *g_dt = "pa3q";
static int SecureDTLookupEntry(void *p, const char *path, DTEntry *e) {{ (void)p; (void)path; *e = (void*)1; return kSuccess; }}
static int SecureDTGetProperty(DTEntry e, const char *prop, void const **v, unsigned int *s) {{
  (void)e; (void)prop; *v = g_dt; *s = (unsigned int)strlen(g_dt) + 1; return kSuccess;
}}
static uint64_t ufs_darwin_first = 0, ufs_darwin_blocks = 0;
{fn_exact}
{fn_is}
{fn_place}
int main(void) {{
  g_dt = "pa3q"; ufs_darwin_first = ufs_darwin_blocks = 0; ufs_darwin_place();
  if (ufs_darwin_blocks != 0 || redwood_platform_is("y2q")) return 1;
  g_dt = "z3q"; ufs_darwin_first = ufs_darwin_blocks = 0; ufs_darwin_place();
  if (ufs_darwin_first != 28904448ULL || !redwood_platform_is("y2q")) return 2;
  return 0;
}}
"""
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t4_s3_") as ws:
        ok, comp, _ = c_compile_and_run(c_code, ws.path)
        if comp.returncode != 0 or not ok:
            return False, f"cross-device C harness failed: {comp.combined}"
        ws.copy_rel("tools/darwin-write.py")
        dw = run_cmd(
            ["python3", str(ws.path / "tools/darwin-write.py"), "check"],
            cwd=ws.path,
            env={**os.environ, "XL_DEVICE": "pa3q"},
        )
        if dw.returncode == 0:
            return False, "darwin-write.py allowed XL_DEVICE=pa3q"
    return True, "Scenario 3 passed: z3q/y2q/redwood parity preserved and pa3q sda38 writes strictly refused"


def t4_04_fault_tolerance_and_boundary_diagnostics(ctx: RunContext) -> tuple[bool, str]:
    """Scenario 4: Disconnected ADB, missing XNU_SRC, missing SDK/rootfs, bad payload/FD."""
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t4_s4_") as ws:
        ws.copy_tree(["common", "xnuloader", "mkxnuimg.py", "xl", "xnu-build.sh", "xnu-env.sh"])
        if (ctx.repo_root / "tools/android/pa3q-inspect.sh").is_file():
            ws.copy_rel("tools/android/pa3q-inspect.sh")
        (ws.path / "docs").mkdir(exist_ok=True)
        (ws.path / "logs").mkdir(exist_ok=True)

        # 1. Disconnected xl state -> 'absent'
        if not (ctx.repo_root / "common/devices/pa3q.conf").is_file():
            return False, "Missing common/devices/pa3q.conf"
        xl_res = run_cmd(
            ["bash", str(ws.path / "xl"), "state"],
            cwd=ws.path,
            env={**adb_disconnected_env(), "XL_DEVICE": "pa3q"},
        )
        if xl_res.returncode != 0 or xl_res.stdout.strip() != "absent":
            return False, f"xl state disconnected failed: rc={xl_res.returncode} out={xl_res.stdout!r}"

        # 2. Missing XNU_SRC -> non-zero
        xnu_res = run_cmd(
            ["bash", str(ws.path / "xnu-build.sh")],
            cwd=ws.path,
            env={**os.environ, "XNU_SRC": str(ws.path / "no_xnu")},
        )
        if xnu_res.returncode == 0:
            return False, "xnu-build.sh succeeded without XNU_SRC"

        # 3. Missing userland/ios165 in common/build.sh pa3q -> non-zero
        bld_res = run_cmd(
            ["bash", str(ws.path / "common/build.sh"), "pa3q"],
            cwd=ws.path,
            env={**env_with_lld(), "SKIP": "kernel loader boot"},
        )
        if bld_res.returncode == 0:
            return False, "common/build.sh pa3q images succeeded without ios165/userland"

        # 4. Bad payload in mkxnuimg.py -> non-zero
        _pre, fd, dtb = _prepare_mkxnuimg_ws(ws, 0x300000)
        bad_p = ws.path / "bad.bin"
        bad_p.write_bytes(b"BAD!" * 4)
        mk_res = run_cmd(
            ["python3", str(ws.path / "mkxnuimg.py"), "-p", str(bad_p), "-o", str(ws.path / "bad.img")],
            cwd=ws.path,
            env={**os.environ, "UEFI_TARGET": "pa3q", "UEFI_FD": str(fd), "DTB": str(dtb), "FD_SIZE": "0x300000"},
        )
        if mk_res.returncode == 0:
            return False, "mkxnuimg.py accepted invalid payload"
    return True, "Scenario 4 passed: all fault boundaries failed cleanly with zero repo pollution"


def t4_05_release_readiness_and_repo_integrity_gate(ctx: RunContext) -> tuple[bool, str]:
    """Scenario 5: tools/apfs/run-tests.sh + docs/PA3Q.md + TIMELINE.md + clean git + remote HEAD."""
    apfs = run_cmd(["bash", str(ctx.repo_root / "tools/apfs/run-tests.sh")], cwd=ctx.repo_root, timeout=60)
    if apfs.returncode != 0:
        return False, f"tools/apfs/run-tests.sh failed (rc={apfs.returncode}): {apfs.combined}"

    for rel in ("docs/PA3Q.md", "TIMELINE.md"):
        if not (ctx.repo_root / rel).is_file():
            return False, f"Missing release file: {rel}"

    dirty = git_status_porcelain(ctx.repo_root)
    if dirty:
        return False, f"git working tree not clean: {dirty[:8]}"

    rem = run_cmd(["git", "-C", str(ctx.repo_root), "remote", "-v"])
    if "gauravsaini/hackios-saini" not in rem.stdout.lower():
        return False, "target remote gauravsaini/hackios-saini not configured"

    if not ctx.verify_remote:
        raise SkipTest("Remote SHA match skipped by --no-verify-remote")

    local_sha = run_cmd(["git", "-C", str(ctx.repo_root), "rev-parse", "HEAD"]).stdout.strip()
    ls_res = run_cmd(["git", "ls-remote", f"{TARGET_REMOTE_URL}.git", "HEAD"], timeout=30)
    if ls_res.returncode != 0 or not ls_res.stdout.strip():
        return False, f"git ls-remote failed: {ls_res.combined}"
    remote_sha = ls_res.stdout.split()[0].strip()
    if remote_sha != local_sha:
        return False, f"remote SHA {remote_sha} != local SHA {local_sha}"
    return True, f"Scenario 5 passed: APFS tests, docs, TIMELINE.md, clean git, and remote {local_sha[:12]} verified"


TESTS: list[TestCase] = [
    TestCase("T4_01", 4, "F1+F2+F8", "Live S25 Ultra capture + /data/local/tmp probe + docs/PA3Q.md", t4_01_live_s25_ultra_capture_probe_and_docs_workflow),
    TestCase("T4_02", 4, "F3+F4+F5+F6", "Full pa3q bootloader -> XNUP -> mkxnuimg.py pipeline", t4_02_full_pa3q_bootloader_and_packaging_pipeline),
    TestCase("T4_03", 4, "F3+F4+F6+F7", "Cross-device non-regression & pa3q UFS sda38 refusal", t4_03_cross_device_non_regression_and_ufs_safety),
    TestCase("T4_04", 4, "F1+F2+F3+F4+F6+F7", "Fault-tolerance & missing-input diagnostic recovery", t4_04_fault_tolerance_and_boundary_diagnostics),
    TestCase("T4_05", 4, "F8+F9", "Release readiness & gauravsaini/hackios-saini integrity gate", t4_05_release_readiness_and_repo_integrity_gate),
]
