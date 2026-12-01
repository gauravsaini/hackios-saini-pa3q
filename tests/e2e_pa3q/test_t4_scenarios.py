#!/usr/bin/env python3
"""Tier 4: 5 Real-World End-to-End Application Scenarios."""

from __future__ import annotations

import ast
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
    adb_logcat_crash_snapshot,
    c_compile_and_run,
    c_syntax_check,
    env_with_lld,
    git_status_porcelain,
    normalize_hex,
    parse_xnup,
    run_cmd,
    source_device_conf,
    verify_pe32_efi,
)
from test_f1_adb_capture import _run_inspect_isolated
from test_f2_adb_probe import _run_device_shell_probe
from test_f5_uefi_pa3qpkg import EDK2_SHIM_HEADER
from test_f6_packaging_safety import _prepare_mkxnuimg_ws
from test_f7_xnu_gating import _extract_c_function


def t4_01_live_s25_ultra_capture_probe_and_docs_workflow(ctx: RunContext) -> tuple[bool, str]:
    """Scenario 1: Live S25 Ultra capture + /data/local/tmp probe + docs/PA3Q.md + TIMELINE.md check."""
    ok_adb, msg_adb, props = adb_live_pa3q()
    if not ok_adb:
        return False, f"Live ADB unavailable: {msg_adb}"
    serial = props["serial"]
    ok_before, crash_before, crash_before_err = adb_logcat_crash_snapshot(serial)
    if not ok_before:
        return False, crash_before_err

    inspect_env = os.environ.copy()
    inspect_env.pop("PA3Q_OUT_DIR", None)
    inspect_env.pop("OUT_DIR", None)
    found, err, rc, cap_blob = _run_inspect_isolated(ctx, env=inspect_env)
    if not found:
        return False, err
    if rc != 0:
        return False, f"pa3q-inspect.sh failed (rc={rc}): {cap_blob[:400]}"
    if "SecurityException" in cap_blob or "pm_user0_error=" in cap_blob:
        return False, "pa3q-inspect.sh capture hit Knox SecurityException"
    for field in ("ro.build.version.oneui=", "ro.product.cpu.pagesize.max=", "getconf PAGESIZE="):
        if field not in cap_blob:
            return False, f"pa3q-inspect.sh capture missing {field}"

    probe = (
        "#!/system/bin/sh\n"
        "set -e\n"
        "id -Z\n"
        "getprop ro.product.model\n"
        "getprop ro.boot.flash.locked\n"
        "gzip -dc /proc/config.gz | grep -q 'CONFIG_ARM64_4K_PAGES=y'\n"
        "echo PROBE_OK\n"
    )
    p_rc, p_out = _run_device_shell_probe(probe, serial=serial)
    if (
        p_rc != 0
        or "PROBE_OK" not in p_out
        or "u:r:shell:s0" not in p_out
        or props["model"] not in p_out
        or props["flash_locked"] != "1"
        or props["flash_locked"] not in p_out
    ):
        return False, f"/data/local/tmp probe failed (rc={p_rc}, locked={props['flash_locked']!r}): {p_out}"

    ok_after, crash_after, crash_after_err = adb_logcat_crash_snapshot(serial)
    if not ok_after:
        return False, crash_after_err
    new_crashes = crash_after[len(crash_before):] if len(crash_after) >= len(crash_before) else crash_after
    if new_crashes or any(tok in "\n".join(crash_after) for tok in ("f2fs-resize", "pa3q-probe", "/data/local/tmp")):
        return False, f"crash detected in adb -s {serial} logcat -d -b crash: {new_crashes or crash_after}"

    doc = ctx.repo_root / "docs/PA3Q.md"
    if not doc.is_file():
        return False, f"Missing {doc}"
    doc_txt = doc.read_text(encoding="utf-8", errors="replace").lower()
    for tok in ("sm-s938b", "pa3q", "sm8750", "514f0014", "513f0014"):
        if tok not in cap_blob.lower() or tok not in doc_txt:
            return False, f"token {tok!r} missing from capture or docs/PA3Q.md"

    tl = ctx.repo_root / "TIMELINE.md"
    if not tl.is_file():
        return False, f"Missing {tl}"
    tl_txt = tl.read_text(encoding="utf-8", errors="replace")
    if not re.findall(r"^## UPDATED ON\s*:\s*\d{4}-\d{2}-\d{2}\b", tl_txt, re.M):
        return False, "TIMELINE.md lacks '## UPDATED ON : YYYY-MM-DD' dated entries"
    return True, "Scenario 1 passed: live capture + /data/local/tmp probe + zero logcat crashes + docs/PA3Q.md + TIMELINE.md consistent"


def t4_02_full_pa3q_bootloader_and_packaging_pipeline(ctx: RunContext) -> tuple[bool, str]:
    """Scenario 2: pa3q.conf -> xnuloader PA3Q PE32+ -> XNUP -> mkxnuimg.py failure & synthetic pack."""
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    toml_p = ctx.repo_root / "uefi/files/Resources/Configs/pa3q.toml"
    pkg_d = ctx.repo_root / "uefi/files/Platforms/Samsung/pa3qPkg"
    memmap_c = pkg_d / "Library/MemoryMapLib/MemoryMapLib.c"
    configmap_c = pkg_d / "Library/ConfigurationMapLib/ConfigurationMapLib.c"
    fdf_p = pkg_d / "pa3q.fdf"
    devbuild_p = pkg_d / "DeviceBuild.py"
    for p in (conf, toml_p, pkg_d, memmap_c, configmap_c, fdf_p, devbuild_p):
        if not p.exists():
            return False, f"Missing artifact: {p}"

    res, env_vars = source_device_conf(ctx.repo_root, "pa3q")
    if res.returncode != 0:
        return False, f"load_device pa3q failed: {res.combined}"

    raw_toml = toml_p.read_text(encoding="utf-8")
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

    conf_fd_base = normalize_hex(raw_fd_base) if raw_fd_base else None
    conf_fd_size = normalize_hex(raw_fd_size) if raw_fd_size else None

    if "uefi_fd" in toml_data:
        t_base = toml_data["uefi_fd"].get("base")
        t_size = toml_data["uefi_fd"].get("size")
        if (
            isinstance(t_base, bool)
            or isinstance(t_size, bool)
            or not isinstance(t_base, int)
            or not isinstance(t_size, int)
            or t_base <= 0
            or t_size <= 0
        ):
            return False, f"pa3q.toml [uefi_fd] invalid base/size: {toml_data['uefi_fd']}"
        if t_base in forbidden_sm8250 or t_size in forbidden_sm8250:
            return False, f"pa3q.toml [uefi_fd] uses forbidden SM8250 literal: {toml_data['uefi_fd']}"
        if conf_fd_base is not None and conf_fd_base != t_base:
            return False, f"pa3q.conf FD_BASE ({conf_fd_base:#x}) != pa3q.toml ({t_base:#x})"
        if conf_fd_size is not None and conf_fd_size != t_size:
            return False, f"pa3q.conf FD_SIZE ({conf_fd_size:#x}) != pa3q.toml ({t_size:#x})"
        fd_base = t_base
        fd_size = t_size
    else:
        if "#[uefi_fd]" not in raw_toml or "UNVERIFIED" not in raw_toml or "uefiplat.cfg" not in raw_toml:
            return False, "pa3q.toml omits [uefi_fd] without #[uefi_fd] / UNVERIFIED / uefiplat.cfg boundary markers"
        if conf_fd_base is not None or conf_fd_size is not None:
            return False, f"pa3q.conf defines FD_BASE/FD_SIZE ({raw_fd_base!r}, {raw_fd_size!r}) while pa3q.toml omits [uefi_fd]"
        memmap_txt = memmap_c.read_text(encoding="utf-8", errors="replace")
        for tok in ("#ifndef PA3Q_MEMMAP_VERIFIED", "PA3Q_FD_BASE", "PA3Q_FD_SIZE", "PA3Q_PAYLOAD_BASE", "PA3Q_PAYLOAD_SIZE"):
            if tok not in memmap_txt:
                return False, f"MemoryMapLib.c missing guarded SM8750 token {tok!r}"
        cfgmap_txt = configmap_c.read_text(encoding="utf-8", errors="replace")
        if "#ifndef PA3Q_CONFIGMAP_VERIFIED" not in cfgmap_txt:
            return False, "ConfigurationMapLib.c missing PA3Q_CONFIGMAP_VERIFIED guard"
        fdf_txt = fdf_p.read_text(encoding="utf-8", errors="replace")
        for macro in ("$(FD_BASE)", "$(FD_SIZE)", "$(FD_BLOCKS)"):
            if macro not in fdf_txt:
                return False, f"pa3q.fdf missing parameterized FD macro {macro}"
        devbuild_txt = devbuild_p.read_text(encoding="utf-8", errors="replace")
        try:
            dev_ast = ast.parse(devbuild_txt)
        except SyntaxError as exc:
            return False, f"DeviceBuild.py syntax error: {exc}"
        prebuild_node = next(
            (n for n in ast.walk(dev_ast) if isinstance(n, ast.FunctionDef) and n.name == "PlatformPreBuild"),
            None,
        )
        if prebuild_node is None:
            return False, "DeviceBuild.py missing PlatformPreBuild method"
        prebuild_body = ast.get_source_segment(devbuild_txt, prebuild_node) or ""
        for tok in ("FD_BASE", "FD_SIZE", "FD_BLOCKS", "PakalaPkg", "Binaries", "pa3q.dtb", "raise RuntimeError"):
            if tok not in prebuild_body:
                return False, f"DeviceBuild.py missing pre-build guard for {tok!r} in PlatformPreBuild"
        # Isolated synthetic non-SM8250 constants used only inside IsolatedWorkspace
        fd_base = 0xA0000000
        fd_size = 0x300000

    raw_payload_base = env_vars.get("PAYLOAD_BASE", "").strip()
    payload_base = (normalize_hex(raw_payload_base) if raw_payload_base else None) or 0xB0000000
    if payload_base in forbidden_sm8250:
        return False, f"PAYLOAD_BASE uses forbidden SM8250 value {hex(payload_base)}"

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t4_s2_") as ws:
        if "uefi_fd" not in toml_data:
            inc_dir = ws.path / "inc"
            (inc_dir / "Library").mkdir(parents=True)
            (inc_dir / "Library/MemoryMapLib.h").write_text(EDK2_SHIM_HEADER, encoding="utf-8")
            (inc_dir / "Library/ConfigurationMapLib.h").write_text("", encoding="utf-8")
            unguarded_mem = c_syntax_check([memmap_c], include_dirs=[inc_dir], cflags=["-Wall", "-Wextra"])
            if unguarded_mem.returncode == 0 or "UNVERIFIED SM8750 memory map" not in unguarded_mem.combined:
                return False, f"MemoryMapLib.c failed PA3Q_MEMMAP_VERIFIED guard: {unguarded_mem.combined}"
            unguarded_cfg = c_syntax_check([configmap_c], include_dirs=[inc_dir], cflags=["-Wall", "-Wextra"])
            if unguarded_cfg.returncode == 0 or "UNVERIFIED SM8750 configuration map" not in unguarded_cfg.combined:
                return False, f"ConfigurationMapLib.c failed PA3Q_CONFIGMAP_VERIFIED guard: {unguarded_cfg.combined}"

            # Empirically execute DeviceBuild.PlatformBuilder.PlatformPreBuild with stubbed edk2toolext
            prebuild_probe = (
                "import importlib.util, sys, types\n"
                "from pathlib import Path\n"
                "for name in ('edk2toolext','edk2toolext.environment','edk2toolext.environment.shell_environment',\n"
                "'edk2toolext.environment.uefi_build','edk2toolext.invocables','edk2toolext.invocables.edk2_platform_build',\n"
                "'edk2toolext.invocables.edk2_pr_eval','edk2toolext.invocables.edk2_setup','edk2toolext.invocables.edk2_update',\n"
                "'edk2toolext.invocables.edk2_parse','edk2toollib','edk2toollib.utility_functions'):\n"
                "  sys.modules[name] = types.ModuleType(name)\n"
                "sys.modules['edk2toolext.environment.uefi_build'].UefiBuilder = type('UefiBuilder', (), {'__init__': lambda self: None})\n"
                "sys.modules['edk2toolext.invocables.edk2_platform_build'].BuildSettingsManager = type('BuildSettingsManager', (), {})\n"
                "sys.modules['edk2toolext.invocables.edk2_pr_eval'].PrEvalSettingsManager = type('PrEvalSettingsManager', (), {})\n"
                "sys.modules['edk2toolext.invocables.edk2_setup'].SetupSettingsManager = type('SetupSettingsManager', (), {})\n"
                "sys.modules['edk2toolext.invocables.edk2_setup'].RequiredSubmodule = lambda *a, **k: None\n"
                "sys.modules['edk2toolext.invocables.edk2_update'].UpdateSettingsManager = type('UpdateSettingsManager', (), {})\n"
                "sys.modules['edk2toolext.invocables.edk2_parse'].ParseSettingsManager = type('ParseSettingsManager', (), {})\n"
                "sys.modules['edk2toollib.utility_functions'].RunCmd = lambda *a, **k: 0\n"
                "spec = importlib.util.spec_from_file_location('devbuild_mod', sys.argv[1])\n"
                "mod = importlib.util.module_from_spec(spec)\n"
                "spec.loader.exec_module(mod)\n"
                "root = Path(sys.argv[2])\n"
                "empty_root = root / 'empty_uefi_root'\n"
                "empty_root.mkdir(parents=True, exist_ok=True)\n"
                "mod.CommonPlatform.WorkspaceRoot = str(empty_root)\n"
                "pb = mod.PlatformBuilder()\n"
                "class _Env:\n"
                "  def __init__(self, d): self._d = d\n"
                "  def GetValue(self, k): return self._d.get(k, '')\n"
                "pb.env = _Env({})\n"
                "try:\n"
                "  pb.PlatformPreBuild()\n"
                "  raise SystemExit('PlatformPreBuild did not fail on empty root/env')\n"
                "except RuntimeError as exc:\n"
                "  msg = str(exc)\n"
                "  for req in ('PakalaPkg', 'Binaries/pa3q', 'pa3q.dtb', 'FD_BASE', 'FD_SIZE', 'FD_BLOCKS'):\n"
                "    assert req in msg, f'missing {req} in {msg}'\n"
                "(empty_root / 'Silicon/Qualcomm/PakalaPkg').mkdir(parents=True)\n"
                "(empty_root / 'Binaries/pa3q').mkdir(parents=True)\n"
                "(empty_root / 'Resources/DTBs').mkdir(parents=True)\n"
                "(empty_root / 'Resources/DTBs/pa3q.dtb').write_bytes(b'dtb')\n"
                "try:\n"
                "  pb.PlatformPreBuild()\n"
                "  raise SystemExit('PlatformPreBuild did not fail when FD_* unset')\n"
                "except RuntimeError as exc:\n"
                "  msg = str(exc)\n"
                "  for req in ('FD_BASE', 'FD_SIZE', 'FD_BLOCKS'):\n"
                "    assert req in msg, f'missing {req} in {msg}'\n"
                "pb.env = _Env({'FD_BASE': '0xA0000000', 'FD_SIZE': '0x300000', 'FD_BLOCKS': '0x300'})\n"
                "assert pb.PlatformPreBuild() == 0\n"
            )
            pb_res = run_cmd(["python3", "-c", prebuild_probe, str(devbuild_p), str(ws.path)], cwd=ws.path)
            if pb_res.returncode != 0:
                return False, f"DeviceBuild.py PlatformPreBuild runtime guard check failed: {pb_res.combined}"

        ws.copy_rel("common")
        _pre, fd, dtb = _prepare_mkxnuimg_ws(ws, fd_size)
        (ws.path / "xnuloader/loader.efi").unlink(missing_ok=True)
        (ws.path / "xnuloader/loader.obj").unlink(missing_ok=True)

        # Build loader via common/build.sh pa3q
        build_env = env_with_lld()
        for var in ("PAYLOAD_BASE", "LOADER_TARGET", "UEFI_TARGET", "DEVICE", "XL_DEVICE", "KIND", "LLD_LINK"):
            build_env.pop(var, None)
        build_env["SKIP"] = "kernel images boot"
        b_res = run_cmd(
            ["bash", str(ws.path / "common/build.sh"), "pa3q"],
            cwd=ws.path,
            env=build_env,
        )
        if b_res.returncode != 0:
            return False, f"common/build.sh pa3q failed: {b_res.combined}"
        efi = ws.path / "xnuloader/loader.efi"
        ok_efi, msg_efi = verify_pe32_efi(efi)
        if not ok_efi:
            return False, msg_efi
        if b"pa3q" not in efi.read_bytes():
            return False, "common/build.sh pa3q built loader.efi without 'pa3q' platform bytes"

        payload = ws.path / "usb-payload.bin"
        p_res = run_cmd(
            ["python3", str(ws.path / "xnuloader/mkpayload.py"), "-o", str(payload), f"loader.efi={efi}", "--usb"]
        )
        if p_res.returncode != 0:
            return False, f"mkpayload.py failed: {p_res.combined}"
        ok_x, msg_x, entries = parse_xnup(payload.read_bytes())
        if not ok_x:
            return False, msg_x
        if "loader.efi" not in entries or entries.get("usb") != b"1\x00":
            return False, f"XNUP missing expected loader.efi/usb entries: {list(entries.keys())}"

        # First confirm missing-input failure when UEFI_FD/DTB/FD_BASE/FD_SIZE/PAYLOAD_BASE absent
        fail_env = os.environ.copy()
        for var in ("DEVICE", "XL_DEVICE", "KIND", "UEFI_FD", "DTB", "FD_BASE", "FD_SIZE", "PAYLOAD_BASE"):
            fail_env.pop(var, None)
        fail_env["UEFI_TARGET"] = "pa3q"
        fail_img = ws.path / "fail.img"
        fail_res = run_cmd(
            ["python3", str(ws.path / "mkxnuimg.py"), "-p", str(payload), "-o", str(fail_img)],
            cwd=ws.path,
            env=fail_env,
        )
        if fail_res.returncode == 0 or fail_img.exists() or "cannot package boot image for 'pa3q'" not in fail_res.combined.lower():
            return False, f"mkxnuimg.py missing-input refusal invalid (rc={fail_res.returncode}, exists={fail_img.exists()}): {fail_res.combined}"

        # Now pack with isolated synthetic DTB/FD
        out_img = ws.path / "pa3q-boot.img"
        pack_env = os.environ.copy()
        for var in ("DEVICE", "XL_DEVICE", "KIND", "UEFI_FD", "DTB"):
            pack_env.pop(var, None)
        pack_env.update(
            {
                "UEFI_TARGET": "pa3q",
                "UEFI_FD": str(fd),
                "DTB": str(dtb),
                "FD_BASE": hex(fd_base),
                "FD_SIZE": hex(fd_size),
                "PAYLOAD_BASE": hex(payload_base),
            }
        )
        pack_res = run_cmd(
            ["python3", str(ws.path / "mkxnuimg.py"), "-p", str(payload), "-o", str(out_img)],
            cwd=ws.path,
            env=pack_env,
        )
        if pack_res.returncode != 0 or not out_img.is_file():
            return False, f"mkxnuimg.py synthetic pack failed: {pack_res.combined}"
        raw_img = out_img.read_bytes()
        if len(raw_img) < 16:
            return False, f"mkxnuimg.py output truncated ({len(raw_img)} bytes)"
        magic, kernel_size, _kaddr = struct.unpack_from("<8sII", raw_img, 0)
        if magic != b"ANDROID!" or kernel_size <= 0 or "payload:" not in pack_res.stdout:
            return False, f"mkxnuimg.py synthetic pack invalid (magic={magic!r}, kernel_size={kernel_size}): {pack_res.combined}"
    return True, f"Scenario 2 passed: {msg_efi} -> XNUP -> missing-input guard + ANDROID! boot image"


def t4_03_cross_device_non_regression_and_ufs_safety(ctx: RunContext) -> tuple[bool, str]:
    """Scenario 3: z3q/y2q/redwood parity, dual-target xnuloader, xl A/B & pa3q sda38 refusal."""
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
  if (ufs_darwin_first != 0 || ufs_darwin_blocks != 0 || redwood_platform_is("y2q")) return 1;
  g_dt = "z3q"; ufs_darwin_first = ufs_darwin_blocks = 0; ufs_darwin_place();
  if (ufs_darwin_first != 28904448ULL || ufs_darwin_blocks != 33554427ULL || !redwood_platform_is("y2q")) return 2;
  g_dt = "y2q"; ufs_darwin_first = ufs_darwin_blocks = 0; ufs_darwin_place();
  if (ufs_darwin_first != 28904192ULL || ufs_darwin_blocks != 33554683ULL || !redwood_platform_is("y2q")) return 3;
  g_dt = "redwood"; ufs_darwin_first = ufs_darwin_blocks = 0; ufs_darwin_place();
  if (ufs_darwin_first != 25374720ULL || ufs_darwin_blocks != 5242875ULL || !redwood_platform_is("redwood")) return 4;
  return 0;
}}
"""
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t4_s3_") as ws:
        ok, comp, run_res = c_compile_and_run(c_code, ws.path)
        if comp.returncode != 0 or not ok or run_res is None:
            return False, f"cross-device C harness failed: comp={comp.combined} run={run_res.combined if run_res else 'no run'}"

        # F4 dual-target xnuloader build parity (PA3Q vs z3q/default)
        ws.copy_rel("xnuloader")
        for target in ("PA3Q", "z3q", None):
            (ws.path / "xnuloader/loader.efi").unlink(missing_ok=True)
            (ws.path / "xnuloader/loader.obj").unlink(missing_ok=True)
            ldr_env = env_with_lld()
            for var in ("PAYLOAD_BASE", "DEVICE", "XL_DEVICE", "KIND", "LLD_LINK"):
                ldr_env.pop(var, None)
            if target is not None:
                ldr_env["LOADER_TARGET"] = target
            else:
                ldr_env.pop("LOADER_TARGET", None)
            ldr_res = run_cmd(["bash", str(ws.path / "xnuloader/build.sh")], cwd=ws.path / "xnuloader", env=ldr_env)
            if ldr_res.returncode != 0:
                return False, f"xnuloader dual-target build failed for LOADER_TARGET={target!r}: {ldr_res.combined}"
            efi_p = ws.path / "xnuloader/loader.efi"
            ok_efi, msg_efi = verify_pe32_efi(efi_p)
            if not ok_efi:
                return False, f"xnuloader LOADER_TARGET={target!r} invalid EFI: {msg_efi}"
            efi_bytes = efi_p.read_bytes()
            if target == "PA3Q" and b"pa3q" not in efi_bytes:
                return False, "xnuloader LOADER_TARGET=PA3Q missing 'pa3q' platform bytes"
            if target != "PA3Q" and b"pa3q" in efi_bytes:
                return False, f"xnuloader LOADER_TARGET={target!r} unexpectedly contains 'pa3q' platform bytes"

        # F6 xl A/B + Odin protection & tools/darwin-write.py sda38 refusal
        ws.copy_rel("common")
        ws.copy_rel("xl")
        ws.copy_rel("tools/darwin-write.py")

        xl_env = adb_disconnected_env()
        for var in ("DEVICE", "KIND"):
            xl_env.pop(var, None)
        xl_env["XL_DEVICE"] = "pa3q"

        xl_enter = run_cmd(["bash", str(ws.path / "xl"), "enter"], cwd=ws.path, env=xl_env, timeout=15)
        if xl_enter.returncode == 0 or "odin" not in xl_enter.combined.lower() or "pa3q" not in xl_enter.combined.lower():
            return False, f"xl enter failed to refuse pa3q Odin device (rc={xl_enter.returncode}): {xl_enter.combined}"

        xl_logdump = run_cmd(["bash", str(ws.path / "xl"), "logdump"], cwd=ws.path, env=xl_env, timeout=15)
        if xl_logdump.returncode == 0 or "logfs" not in xl_logdump.combined.lower() or "pa3q" not in xl_logdump.combined.lower():
            return False, f"xl logdump failed to refuse pa3q logfs (rc={xl_logdump.returncode}): {xl_logdump.combined}"

        xl_auto = run_cmd(["bash", str(ws.path / "xl"), "install-autoboot"], cwd=ws.path, env=xl_env, timeout=15)
        if xl_auto.returncode == 0 or "odin" not in xl_auto.combined.lower() or "pa3q" not in xl_auto.combined.lower():
            return False, f"xl install-autoboot failed to refuse pa3q Odin device (rc={xl_auto.returncode}): {xl_auto.combined}"

        dw = run_cmd(
            ["python3", str(ws.path / "tools/darwin-write.py"), "check"],
            cwd=ws.path,
            env=xl_env,
        )
        if dw.returncode != 2 or "pa3q" not in dw.combined.lower() or "sda38" not in dw.combined.lower():
            return False, f"darwin-write.py check failed to refuse pa3q sda38 (rc={dw.returncode}): {dw.combined}"
    return True, "Scenario 3 passed: z3q/y2q/redwood parity, dual-target xnuloader, xl A/B & pa3q sda38 refusal verified"


def t4_04_fault_tolerance_and_boundary_diagnostics(ctx: RunContext) -> tuple[bool, str]:
    """Scenario 4: Disconnected ADB/inspect, missing XNU_SRC/SDK/lld-link, bad payload & FD size."""
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_t4_s4_") as ws:
        ws.copy_tree(["common", "xnuloader", "mkxnuimg.py", "xl", "xnu-build.sh", "xnu-env.sh"])
        if (ctx.repo_root / "tools/android/pa3q-inspect.sh").is_file():
            ws.copy_rel("tools/android/pa3q-inspect.sh")
        (ws.path / "docs").mkdir(exist_ok=True)
        (ws.path / "logs").mkdir(exist_ok=True)

        # 1. Disconnected xl state -> 'absent' & pa3q-inspect.sh disconnected diagnostic
        if not (ctx.repo_root / "common/devices/pa3q.conf").is_file():
            return False, "Missing common/devices/pa3q.conf"
        xl_env = adb_disconnected_env()
        for var in ("DEVICE", "KIND"):
            xl_env.pop(var, None)
        xl_env["XL_DEVICE"] = "pa3q"
        xl_res = run_cmd(
            ["bash", str(ws.path / "xl"), "state"],
            cwd=ws.path,
            env=xl_env,
        )
        if xl_res.returncode != 0 or xl_res.stdout.strip() != "absent":
            return False, f"xl state disconnected failed: rc={xl_res.returncode} out={xl_res.stdout!r}"

        insp_res = run_cmd(
            ["bash", str(ws.path / "tools/android/pa3q-inspect.sh"), "-o", str(ws.path / "logs/inspect")],
            cwd=ws.path,
            env=adb_disconnected_env(),
            timeout=15,
        )
        if insp_res.returncode == 0 or (
            "state is" not in insp_res.combined.lower() and "no connected adb device" not in insp_res.combined.lower()
        ):
            return False, f"pa3q-inspect.sh disconnected diagnostic unexpected (rc={insp_res.returncode}): {insp_res.combined}"

        # 2. Missing XNU_SRC & THEOS in xnu-build.sh --check -> rc=1 with exact missing-input lines
        xnu_env = os.environ.copy()
        for var in ("MACHINE", "XNUDEPS"):
            xnu_env.pop(var, None)
        xnu_env["XNU_SRC"] = str(ws.path / "no_xnu")
        xnu_env["THEOS"] = str(ws.path / "no_theos")
        xnu_res = run_cmd(
            ["bash", str(ws.path / "xnu-build.sh"), "--check"],
            cwd=ws.path,
            env=xnu_env,
        )
        if (
            xnu_res.returncode != 1
            or "missing required external build inputs" not in xnu_res.combined.lower()
            or "MakeInc.def" not in xnu_res.combined
            or "iPhoneOS16.5.sdk" not in xnu_res.combined
        ):
            return False, f"xnu-build.sh --check boundary diagnostic invalid (rc={xnu_res.returncode}): {xnu_res.combined}"

        # 3. Missing userland/ios165 in common/build.sh pa3q -> non-zero, plus unavailable lld-link check
        bld_env = env_with_lld()
        for var in ("DEVICE", "XL_DEVICE", "KIND", "THEOS", "UEFI_FD", "DTB", "PAYLOAD_BASE", "FD_BASE", "FD_SIZE"):
            bld_env.pop(var, None)
        bld_env["SKIP"] = "kernel loader boot"
        bld_res = run_cmd(
            ["bash", str(ws.path / "common/build.sh"), "pa3q"],
            cwd=ws.path,
            env=bld_env,
        )
        if bld_res.returncode == 0 or ("ios165" not in bld_res.combined.lower() and "userland" not in bld_res.combined.lower()):
            return False, f"common/build.sh pa3q images boundary invalid (rc={bld_res.returncode}): {bld_res.combined}"

        efi_ws = ws.path / "xnuloader/loader.efi"
        if efi_ws.exists():
            efi_ws.unlink()
        fake_bin = ws.path / "fake_bin"
        fake_bin.mkdir()
        stub = fake_bin / "lld-link"
        stub.write_text("#!/bin/sh\necho 'lld-link: disabled for negative test' >&2\nexit 127\n", encoding="utf-8")
        stub.chmod(0o755)
        lld_env = os.environ.copy()
        for var in ("DEVICE", "XL_DEVICE", "KIND", "PAYLOAD_BASE"):
            lld_env.pop(var, None)
        lld_env["PATH"] = f"{fake_bin}:{lld_env.get('PATH', '')}"
        lld_env["LLD_LINK"] = "/nonexistent/lld-link"
        lld_env["LOADER_TARGET"] = "PA3Q"
        lld_res = run_cmd(
            ["bash", str(ws.path / "xnuloader/build.sh")],
            cwd=ws.path / "xnuloader",
            env=lld_env,
        )
        if lld_res.returncode == 0 or "lld-link" not in lld_res.combined.lower() or efi_ws.exists():
            return False, f"xnuloader/build.sh missing lld-link check invalid (rc={lld_res.returncode}, exists={efi_ws.exists()}): {lld_res.combined}"

        # 4. Bad payload & wrong FD size in mkxnuimg.py -> non-zero with exact diagnostic
        _pre, fd, dtb = _prepare_mkxnuimg_ws(ws, 0x300000)
        bad_p = ws.path / "bad.bin"
        bad_p.write_bytes(b"BAD!" * 4)
        bad_img = ws.path / "bad.img"
        mk_env = os.environ.copy()
        for var in ("DEVICE", "XL_DEVICE", "KIND"):
            mk_env.pop(var, None)
        mk_env.update(
            {
                "UEFI_TARGET": "pa3q",
                "UEFI_FD": str(fd),
                "DTB": str(dtb),
                "FD_BASE": "0xA0000000",
                "FD_SIZE": "0x300000",
                "PAYLOAD_BASE": "0xB0000000",
            }
        )
        mk_res = run_cmd(
            ["python3", str(ws.path / "mkxnuimg.py"), "-p", str(bad_p), "-o", str(bad_img)],
            cwd=ws.path,
            env=mk_env,
        )
        if mk_res.returncode == 0 or bad_img.exists() or "bad or oversized payload" not in mk_res.combined.lower():
            return False, f"mkxnuimg.py bad-payload check invalid (rc={mk_res.returncode}, exists={bad_img.exists()}): {mk_res.combined}"

        wrong_fd = ws.path / "wrong_fd.fd"
        wrong_fd.write_bytes(b"\xaa" * 0x100000)
        wrong_img = ws.path / "wrong_fd.img"
        mk_fd_env = {**mk_env, "UEFI_FD": str(wrong_fd)}
        mk_fd_res = run_cmd(
            ["python3", str(ws.path / "mkxnuimg.py"), "-o", str(wrong_img)],
            cwd=ws.path,
            env=mk_fd_env,
        )
        if mk_fd_res.returncode == 0 or wrong_img.exists() or "!= fd_size" not in mk_fd_res.combined.lower():
            return False, f"mkxnuimg.py wrong-size FD check invalid (rc={mk_fd_res.returncode}, exists={wrong_img.exists()}): {mk_fd_res.combined}"
    return True, "Scenario 4 passed: all fault boundaries failed cleanly with zero repo pollution"


def t4_05_release_readiness_and_repo_integrity_gate(ctx: RunContext) -> tuple[bool, str]:
    """Scenario 5: tools/apfs/run-tests.sh + docs/PA3Q.md + TIMELINE.md + clean git + remote main."""
    apfs_env = os.environ.copy()
    apfs_env.pop("APFS_IMAGE", None)
    apfs_env.pop("APFS_SUBTREE", None)
    apfs = run_cmd(["bash", str(ctx.repo_root / "tools/apfs/run-tests.sh")], cwd=ctx.repo_root, env=apfs_env, timeout=60)
    if apfs.returncode != 0:
        return False, f"tools/apfs/run-tests.sh failed (rc={apfs.returncode}): {apfs.combined}"
    if "119 field offsets" not in apfs.stdout or "stream_fetch: 9 cases, 0 failed" not in apfs.stdout:
        return False, f"tools/apfs/run-tests.sh missing expected APFS checks: {apfs.stdout}"

    doc_p = ctx.repo_root / "docs/PA3Q.md"
    tl_p = ctx.repo_root / "TIMELINE.md"
    for p in (doc_p, tl_p):
        if not p.is_file():
            return False, f"Missing release file: {p}"

    doc_low = doc_p.read_text(encoding="utf-8", errors="replace").lower()
    for kw in ("iphoneos16.5.sdk", "pa3q.dtb", "xbl_a", "uefi_a"):
        if kw not in doc_low:
            return False, f"docs/PA3Q.md missing boundary keyword {kw!r}"
    for bad_claim in ("kernel built successfully on this host", "xnu booted on s25 ultra", "flashed boot_a on s25 ultra"):
        if bad_claim in doc_low:
            return False, f"docs/PA3Q.md contains false build/boot claim: {bad_claim!r}"

    tl_txt = tl_p.read_text(encoding="utf-8", errors="replace")
    chunks = re.split(r"(?=^## UPDATED ON\s*:)", tl_txt, flags=re.M)
    entries = [c.strip() for c in chunks if re.match(r"^## UPDATED ON\s*:\s*\d{4}-\d{2}-\d{2}\b", c.strip())]
    if not entries:
        return False, "TIMELINE.md lacks '## UPDATED ON : YYYY-MM-DD' entries"
    over = [len(e.splitlines()) for e in entries if len(e.splitlines()) > 30]
    if over:
        return False, f"TIMELINE.md entry exceeds 30-line rule: {over}"

    tracked = run_cmd(
        ["git", "-C", str(ctx.repo_root), "ls-files", "--error-unmatch", "docs/PA3Q.md", "TIMELINE.md", "tests/e2e_pa3q/run.sh"]
    )
    if tracked.returncode != 0:
        return False, f"release files not tracked by git: {tracked.combined}"

    dirty = git_status_porcelain(ctx.repo_root)
    if dirty:
        return False, f"git working tree not clean: {dirty[:8]}"

    rem = run_cmd(["git", "-C", str(ctx.repo_root), "remote", "-v"])
    if "gauravsaini/hackios-saini" not in rem.stdout.lower():
        return False, "target remote gauravsaini/hackios-saini not configured"

    branch_res = run_cmd(["git", "-C", str(ctx.repo_root), "rev-parse", "--abbrev-ref", "HEAD"])
    if branch_res.returncode != 0 or branch_res.stdout.strip() in ("", "HEAD"):
        return False, f"git HEAD invalid or detached: rc={branch_res.returncode} out={branch_res.stdout!r}"

    if not ctx.verify_remote:
        raise SkipTest("Remote SHA match skipped by --no-verify-remote")

    rev_res = run_cmd(["git", "-C", str(ctx.repo_root), "rev-parse", "HEAD"])
    if rev_res.returncode != 0 or not rev_res.stdout.strip():
        return False, f"git rev-parse HEAD failed: {rev_res.combined}"
    local_sha = rev_res.stdout.strip()

    ls_res = run_cmd(["git", "ls-remote", f"{TARGET_REMOTE_URL}.git", "HEAD", "refs/heads/main"], timeout=30)
    if ls_res.returncode != 0 or not ls_res.stdout.strip():
        return False, f"git ls-remote failed: {ls_res.combined}"
    refs: dict[str, str] = {}
    for line in ls_res.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            refs[parts[1].strip()] = parts[0].strip()
    if refs.get("HEAD") != local_sha or refs.get("refs/heads/main") != local_sha:
        return False, f"remote parity mismatch: local={local_sha}, remote={refs}"
    return True, f"Scenario 5 passed: APFS tests, docs, TIMELINE.md, clean git, and remote {local_sha[:12]} verified"


TESTS: list[TestCase] = [
    TestCase("T4_01", 4, "F1+F2+F8", "Live S25 Ultra capture + /data/local/tmp probe + docs/PA3Q.md", t4_01_live_s25_ultra_capture_probe_and_docs_workflow),
    TestCase("T4_02", 4, "F3+F4+F5+F6", "Full pa3q bootloader -> XNUP -> mkxnuimg.py pipeline", t4_02_full_pa3q_bootloader_and_packaging_pipeline),
    TestCase("T4_03", 4, "F3+F4+F6+F7", "Cross-device non-regression & pa3q UFS sda38 refusal", t4_03_cross_device_non_regression_and_ufs_safety),
    TestCase("T4_04", 4, "F1+F2+F3+F4+F6+F7", "Fault-tolerance & missing-input diagnostic recovery", t4_04_fault_tolerance_and_boundary_diagnostics),
    TestCase("T4_05", 4, "F8+F9", "Release readiness & gauravsaini/hackios-saini integrity gate", t4_05_release_readiness_and_repo_integrity_gate),
]
