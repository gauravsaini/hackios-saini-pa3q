#!/usr/bin/env python3
"""F3: pa3q Device Profile & Common Build Wiring (common/devices/pa3q.*, common/*.sh)."""

from __future__ import annotations

import os
from pathlib import Path
import re

from harness import (
    IsolatedWorkspace,
    LLD21_BIN,
    RunContext,
    TestCase,
    c_syntax_check,
    env_with_lld,
    find_lld_link,
    git_status_porcelain,
    normalize_hex,
    run_cmd,
    source_device_conf,
    verify_pe32_efi,
)


def f3_t1_01_pa3q_conf_loads_and_matches_contract(ctx: RunContext) -> tuple[bool, str]:
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    if not conf.is_file():
        return False, f"Missing M1 artifact: {conf}"
    res, env_vars = source_device_conf(ctx.repo_root, "pa3q")
    if res.returncode != 0:
        return False, f"load_device pa3q failed (rc={res.returncode}): {res.combined}"

    checks = [
        (env_vars.get("DEVICE") == "pa3q", f"DEVICE={env_vars.get('DEVICE')!r}"),
        (env_vars.get("KIND") == "phone", f"KIND={env_vars.get('KIND')!r}"),
        (env_vars.get("UEFI_TARGET") == "pa3q", f"UEFI_TARGET={env_vars.get('UEFI_TARGET')!r}"),
        (env_vars.get("LOADER_TARGET", "").upper() == "PA3Q", f"LOADER_TARGET={env_vars.get('LOADER_TARGET')!r}"),
        ("sm8750" in env_vars.get("SOC", "").lower(), f"SOC={env_vars.get('SOC')!r}"),
        (env_vars.get("FB_WIDTH") == "1440", f"FB_WIDTH={env_vars.get('FB_WIDTH')!r}"),
        (env_vars.get("FB_HEIGHT") == "3120", f"FB_HEIGHT={env_vars.get('FB_HEIGHT')!r}"),
        (env_vars.get("CORES") == "8", f"CORES={env_vars.get('CORES')!r}"),
        (normalize_hex(env_vars.get("SMALL_CORES", "")) == 0x3F, f"SMALL_CORES={env_vars.get('SMALL_CORES')!r}"),
        (env_vars.get("AB_SLOTS") == "true", f"AB_SLOTS={env_vars.get('AB_SLOTS')!r}"),
        (env_vars.get("BOOT_PARTITION") == "boot_a", f"BOOT_PARTITION={env_vars.get('BOOT_PARTITION')!r}"),
        ("pa3q.dtb" in (env_vars.get("DTB", "") + env_vars.get("DTB_FILE", "")), "DTB references pa3q.dtb"),
        (bool(env_vars.get("BOOT_VIA")), "BOOT_VIA set"),
        ("FD_BASE" in env_vars and (env_vars["FD_BASE"] == "" or normalize_hex(env_vars["FD_BASE"]) is not None), f"FD_BASE={env_vars.get('FD_BASE')!r}"),
        ("FD_SIZE" in env_vars and (env_vars["FD_SIZE"] == "" or normalize_hex(env_vars["FD_SIZE"]) is not None), f"FD_SIZE={env_vars.get('FD_SIZE')!r}"),
        ("PAYLOAD_BASE" in env_vars, "PAYLOAD_BASE key declared"),
    ]
    failed = [desc for ok, desc in checks if not ok]
    if failed:
        return False, f"pa3q.conf contract mismatch: {failed}"
    return True, "common/lib.sh load_device pa3q exported all contract variables cleanly"


def f3_t1_02_pa3q_platform_c_syntax_valid(ctx: RunContext) -> tuple[bool, str]:
    plat_c = ctx.repo_root / "common/devices/pa3q.platform.c"
    if not plat_c.is_file():
        return False, f"Missing M1 artifact: {plat_c}"
    text = plat_c.read_text(encoding="utf-8", errors="replace")
    if "platform_pa3q" not in text or '"pa3q"' not in text:
        return False, "pa3q.platform.c does not define platform_pa3q / .name = \"pa3q\""

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f3_platc_") as ws:
        shim = ws.path / "test_plat.c"
        shim.write_text(
            "#include <stddef.h>\n"
            "#include <stdint.h>\n"
            "typedef struct { uint32_t a; uint16_t b, c; uint8_t d[8]; } efi_guid;\n"
            "struct platform {\n"
            "  const char *name;\n"
            "  uint64_t io_base, io_size, gic_dist, gic_redist, uart;\n"
            "  int psci_hvc, log_other_cpu, cores, core_shift;\n"
            "  uint32_t timeout_scale, small_cores;\n"
            "  uint64_t fb_base, darwin_first, darwin_last;\n"
            "  efi_guid darwin_unique;\n"
            "  const uint16_t *log_partition;\n"
            "};\n"
            f'#include "{plat_c}"\n'
            "int check_pa3q(void) {\n"
            "  return platform_pa3q.cores == 8 && platform_pa3q.small_cores == 0x3f && platform_pa3q.log_partition == NULL ? 0 : 1;\n"
            "}\n",
            encoding="utf-8",
        )
        syn = c_syntax_check([shim], cflags=["-Wall", "-Wextra", "-Werror", "-Wno-unused-variable"])
        if syn.returncode != 0:
            return False, f"clang -fsyntax-only failed on pa3q.platform.c: {syn.combined}"
    if not re.search(r"\.small_cores\s*=\s*0x3[fF]", text) or not re.search(r"\.cores\s*=\s*8", text):
        return False, "pa3q.platform.c missing .cores = 8 or .small_cores = 0x3f"
    return True, "pa3q.platform.c passed clang -fsyntax-only against struct platform with 6+2 Oryon topology"


def f3_t1_03_common_build_pa3q_loader_step(ctx: RunContext) -> tuple[bool, str]:
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    if not conf.is_file():
        return False, f"Missing M1 artifact: {conf}"
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f3_bld_") as ws:
        ws.copy_rel("common")
        ws.copy_rel("xnuloader")
        (ws.path / "xnuloader/loader.efi").unlink(missing_ok=True)
        (ws.path / "xnuloader/loader.obj").unlink(missing_ok=True)
        env = env_with_lld()
        for var in ("PAYLOAD_BASE", "LOADER_TARGET", "UEFI_TARGET", "DEVICE", "XL_DEVICE", "KIND", "LLD_LINK"):
            env.pop(var, None)
        env["SKIP"] = "kernel images boot"
        res = run_cmd(["bash", str(ws.path / "common/build.sh"), "pa3q"], cwd=ws.path, env=env, timeout=60)
        if res.returncode != 0:
            return False, f"common/build.sh pa3q (loader step) failed (rc={res.returncode}): {res.combined}"
        efi_path = ws.path / "xnuloader/loader.efi"
        ok_efi, msg_efi = verify_pe32_efi(efi_path)
        if not ok_efi:
            return False, f"common/build.sh pa3q loader output invalid: {msg_efi}"
        if b"pa3q" not in efi_path.read_bytes():
            return False, (
                "common/build.sh pa3q built loader.efi without pa3q platform bytes "
                "(LOADER_TARGET_PA3Q / platform_pa3q not compiled into loader.efi)"
            )
    return True, f"common/build.sh pa3q built valid PA3Q loader.efi ({msg_efi})"


def f3_t1_04_existing_profiles_load_without_regression(ctx: RunContext) -> tuple[bool, str]:
    expected = {
        "z3q": "phone",
        "y2q": "phone",
        "redwood": "phone",
        "qemu-virt": "qemu",
    }
    for dev, kind in expected.items():
        res, env_vars = source_device_conf(ctx.repo_root, dev)
        if res.returncode != 0:
            return False, f"load_device {dev} failed: {res.combined}"
        if env_vars.get("DEVICE") != dev or env_vars.get("KIND") != kind:
            return False, f"unexpected DEVICE/KIND for {dev}: {env_vars}"
    return True, "all existing profiles (z3q, y2q, redwood, qemu-virt) load cleanly"


def f3_t1_05_bootstrap_and_run_accept_pa3q(ctx: RunContext) -> tuple[bool, str]:
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    if not conf.is_file():
        return False, f"Missing M1 artifact: {conf}"
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f3_bootrun_") as ws:
        ws.copy_rel("common")
        env = os.environ.copy()
        env["SKIP"] = "setup ios xnu deps uefi firmware build"
        b_res = run_cmd(["bash", str(ws.path / "common/bootstrap.sh"), "pa3q"], cwd=ws.path, env=env)
        if b_res.returncode != 0:
            return False, f"common/bootstrap.sh pa3q failed (rc={b_res.returncode}): {b_res.combined}"
        if "pa3q" not in b_res.stdout:
            return False, f"bootstrap.sh output did not identify pa3q: {b_res.stdout}"

        r_res = run_cmd(["bash", str(ws.path / "common/run.sh"), "pa3q"], cwd=ws.path)
        if r_res.returncode == 0:
            return False, "common/run.sh pa3q unexpectedly succeeded without userland/root.apfs"
        if "device pa3q" not in r_res.stdout or "no images" not in r_res.stderr:
            return False, f"common/run.sh pa3q gave unexpected error: {r_res.combined}"
    return True, "common/bootstrap.sh and common/run.sh handle pa3q cleanly"


def f3_t1_06_setup_sh_detects_lld_link_via_find_lld_link(ctx: RunContext) -> tuple[bool, str]:
    setup_sh = ctx.repo_root / "common/setup.sh"
    if not setup_sh.is_file():
        return False, f"Missing artifact: {setup_sh}"
    syn = run_cmd(["bash", "-n", str(setup_sh)])
    if syn.returncode != 0:
        return False, f"bash -n failed on common/setup.sh: {syn.combined}"

    expected_lld = find_lld_link()
    if not expected_lld:
        return False, "lld-link not found on host (expected Homebrew lld@21 or PATH lld-link)"

    env = os.environ.copy()
    env.pop("LLD_LINK", None)
    path_parts = [p for p in env.get("PATH", "").split(":") if p and p != str(LLD21_BIN)]
    env["PATH"] = ":".join(path_parts)

    before = git_status_porcelain(ctx.repo_root)
    res = run_cmd(["bash", str(setup_sh)], cwd=ctx.repo_root, env=env, timeout=30)
    after = git_status_porcelain(ctx.repo_root)
    if before != after:
        return False, f"common/setup.sh mutated git status: before={before} after={after}"
    if res.returncode != 0:
        return False, f"common/setup.sh failed (rc={res.returncode}): {res.combined}"
    if re.search(r"^\s*lld-link\s+missing\b", res.stdout, re.M):
        return False, f"common/setup.sh falsely reported lld-link missing:\n{res.stdout}"
    if expected_lld not in res.stdout:
        return False, f"common/setup.sh did not report resolved lld-link path {expected_lld!r}:\n{res.stdout}"
    if "theos + iPhoneOS16.5.sdk" not in res.stdout or "7z" not in res.stdout:
        return False, f"common/setup.sh missing 7z/theos host check output:\n{res.stdout}"
    return True, f"common/setup.sh detected lld-link via find_lld_link ({expected_lld}) with zero false negative"


def f3_t2_01_load_device_unknown_fails(ctx: RunContext) -> tuple[bool, str]:
    res, _ = source_device_conf(ctx.repo_root, "nonexistent_pa3q_dev_0000")
    if res.returncode == 0:
        return False, "load_device unexpectedly succeeded for nonexistent device"
    if "no profile" not in res.stderr:
        return False, f"unexpected error message: {res.combined}"
    return True, "load_device nonexistent device failed cleanly with 'no profile' error"


def f3_t2_02_build_pa3q_missing_inputs_explicit_error(ctx: RunContext) -> tuple[bool, str]:
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    if not conf.is_file():
        return False, f"Missing M1 artifact: {conf}"
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f3_miss_") as ws:
        ws.copy_rel("common")
        ws.copy_rel("xnuloader")
        ws.copy_rel("mkxnuimg.py")
        (ws.path / "xnuloader/loader.efi").unlink(missing_ok=True)
        (ws.path / "xnuloader/loader.obj").unlink(missing_ok=True)
        # 1. Images step missing userland/ios165
        env1 = env_with_lld()
        for var in ("PAYLOAD_BASE", "LOADER_TARGET", "UEFI_TARGET", "DEVICE", "XL_DEVICE", "KIND", "LLD_LINK", "THEOS"):
            env1.pop(var, None)
        env1["SKIP"] = "kernel loader boot"
        r1 = run_cmd(["bash", str(ws.path / "common/build.sh"), "pa3q"], cwd=ws.path, env=env1)
        if r1.returncode == 0:
            return False, "common/build.sh pa3q images step unexpectedly passed without userland/ios165"
        if "userland" not in r1.combined.lower() and "ios" not in r1.combined.lower():
            return False, f"images step lacked explicit missing-input diagnostic: {r1.combined}"

        # 2. Boot step missing pa3q.dtb / SILICIUM_UEFI.fd must NOT silently succeed or produce out/pa3q-boot.img
        env2 = env_with_lld()
        for var in ("PAYLOAD_BASE", "LOADER_TARGET", "UEFI_TARGET", "DEVICE", "XL_DEVICE", "KIND", "LLD_LINK", "THEOS", "UEFI_FD", "DTB", "FD_BASE", "FD_SIZE"):
            env2.pop(var, None)
        env2["SKIP"] = "kernel images"
        r2 = run_cmd(["bash", str(ws.path / "common/build.sh"), "pa3q"], cwd=ws.path, env=env2)
        if r2.returncode == 0 or (ws.path / "out/pa3q-boot.img").exists():
            return False, "common/build.sh pa3q boot step silently succeeded without pa3q.dtb / SILICIUM_UEFI.fd"
    return True, "common/build.sh pa3q failed cleanly with explicit missing-input errors and no silent fallback"


def f3_t2_03_build_z3q_preserves_loader_guard(ctx: RunContext) -> tuple[bool, str]:
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f3_z3q_") as ws:
        ws.copy_rel("common")
        # Empty bin dir so clang & lld-link are not found
        empty_bin = ws.path / "empty_bin"
        empty_bin.mkdir()
        # Symlink bash utilities needed by lib.sh/build.sh without clang/lld-link
        for tool in ("bash", "dirname", "readlink", "mkdir", "ls", "sed", "grep", "tr"):
            for p in ("/bin/" + tool, "/usr/bin/" + tool, "/opt/homebrew/bin/" + tool):
                if Path(p).exists():
                    (empty_bin / tool).symlink_to(p)
                    break
        env = os.environ.copy()
        env["PATH"] = str(empty_bin)
        env["SKIP"] = "kernel images boot"
        res = run_cmd(["/bin/bash", str(ws.path / "common/build.sh"), "z3q"], cwd=ws.path, env=env)
        if res.returncode == 0:
            return False, "common/build.sh z3q bypassed missing clang/lld-link guard"
        if "z3q needs a loader built" not in res.stderr:
            return False, f"unexpected error output for z3q loader guard: {res.combined}"
    return True, "common/build.sh z3q preserved missing-clang/lld-link refusal guard"


def f3_t2_04_new_device_rejects_invalid_and_existing_pa3q(ctx: RunContext) -> tuple[bool, str]:
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    if not conf.is_file():
        return False, f"Missing M1 artifact: {conf}"
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f3_newdev_") as ws:
        ws.copy_rel("common")
        r_bad = run_cmd(["bash", str(ws.path / "common/new-device.sh"), "PA3Q!"], cwd=ws.path)
        if r_bad.returncode == 0:
            return False, "new-device.sh accepted invalid uppercase/punctuation codename"
        r_dup = run_cmd(["bash", str(ws.path / "common/new-device.sh"), "pa3q"], cwd=ws.path)
        if r_dup.returncode == 0:
            return False, "new-device.sh overwrote existing pa3q.conf"
    return True, "common/new-device.sh rejected invalid codename and duplicate pa3q.conf"


def f3_t2_05_pa3q_conf_no_z3q_or_sda38_assignments(ctx: RunContext) -> tuple[bool, str]:
    conf = ctx.repo_root / "common/devices/pa3q.conf"
    if not conf.is_file():
        return False, f"Missing M1 artifact: {conf}"
    active_lines = [
        ln.split("#", 1)[0].strip()
        for ln in conf.read_text(encoding="utf-8", errors="replace").splitlines()
        if ln.split("#", 1)[0].strip()
    ]
    active_blob = "\n".join(active_lines).lower()
    forbidden = ["z3q", "sm8250", "sda38", "3200", "28904448"]
    found = [tok for tok in forbidden if tok in active_blob]
    if found:
        return False, f"pa3q.conf active assignments contain non-pa3q tokens: {found}"
    return True, "pa3q.conf active assignments contain zero z3q/SM8250/sda38/3200 leakage"


def f3_t2_06_setup_sh_invalid_lld_link_and_no_pager(ctx: RunContext) -> tuple[bool, str]:
    import pty
    import select
    import subprocess

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f3_setup_") as ws:
        ws.copy_rel("common")
        (ws.path / "userland").mkdir(parents=True, exist_ok=True)
        (ws.path / "userland/build.sh").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")

        # Initialize minimal git repo so setup.sh skips network userland clone and runs git log -1
        for gcmd in (
            ["git", "init"],
            ["git", "config", "user.name", "E2E Test"],
            ["git", "config", "user.email", "e2e@example.invalid"],
            ["git", "add", "common", "userland/build.sh"],
            ["git", "commit", "-m", "init"],
        ):
            gr = run_cmd(gcmd, cwd=ws.path, timeout=15)
            if gr.returncode != 0:
                return False, f"git setup in IsolatedWorkspace failed: {gr.combined}"

        # 1. find_lld_link must fail fast when LLD_LINK is explicitly non-executable
        lib_res = run_cmd(
            ["bash", "-c", f'. "{ws.path}/common/lib.sh" && LLD_LINK=/nonexistent/lld-link find_lld_link'],
            cwd=ws.path,
            timeout=10,
        )
        if lib_res.returncode == 0 or "/opt/homebrew" in lib_res.stdout:
            return False, f"find_lld_link fell back on invalid LLD_LINK (rc={lib_res.returncode}): {lib_res.combined}"

        setup_bad_env = os.environ.copy()
        setup_bad_env["LLD_LINK"] = "/nonexistent/lld-link"
        r_bad = run_cmd(["bash", str(ws.path / "common/setup.sh")], cwd=ws.path, env=setup_bad_env, timeout=20)
        if r_bad.returncode != 0:
            return False, f"common/setup.sh exited non-zero on invalid LLD_LINK (rc={r_bad.returncode}): {r_bad.combined}"
        if not re.search(r"^\s*lld-link\s+missing\b", r_bad.stdout, re.M):
            return False, f"common/setup.sh silently fell back instead of reporting lld-link missing:\n{r_bad.stdout}"

        # 2. Running common/setup.sh in a PTY under stripped env without TERM must not invoke git pager
        master_fd, slave_fd = pty.openpty()
        pty_env = {
            "PATH": "/usr/bin:/bin",
            "HOME": str(ws.path),
            "GIT_PAGER": "sh -c 'echo PAGER_INVOKED; exit 99'",
        }
        proc = subprocess.Popen(
            ["/bin/bash", str(ws.path / "common/setup.sh")],
            cwd=str(ws.path),
            env=pty_env,
            stdin=slave_fd,
            stdout=slave_fd,
            stderr=slave_fd,
            close_fds=True,
        )
        os.close(slave_fd)
        chunks: list[bytes] = []
        try:
            while True:
                rlist, _, _ = select.select([master_fd], [], [], 10.0)
                if not rlist:
                    proc.kill()
                    return False, "common/setup.sh hung in PTY (likely spawned pager)"
                try:
                    data = os.read(master_fd, 4096)
                except OSError:
                    break
                if not data:
                    break
                chunks.append(data)
            rc = proc.wait(timeout=10)
        finally:
            os.close(master_fd)
        pty_out = b"".join(chunks).decode("utf-8", errors="replace")
        if rc != 0 or "PAGER_INVOKED" in pty_out:
            return False, f"common/setup.sh invoked git pager or failed in PTY (rc={rc}): {pty_out}"
        if "setup: hackios-xnu-kernel" not in pty_out:
            return False, f"common/setup.sh PTY output missing kernel commit line: {pty_out}"

    return True, "common/lib.sh & common/setup.sh fail fast on invalid LLD_LINK and use git --no-pager under stripped PTY env"


TESTS: list[TestCase] = [
    TestCase("F3_T1_01", 1, "F3", "load_device pa3q exports contract variables", f3_t1_01_pa3q_conf_loads_and_matches_contract),
    TestCase("F3_T1_02", 1, "F3", "pa3q.platform.c passes clang syntax check", f3_t1_02_pa3q_platform_c_syntax_valid),
    TestCase("F3_T1_03", 1, "F3", "common/build.sh pa3q builds PE32+ loader.efi", f3_t1_03_common_build_pa3q_loader_step),
    TestCase("F3_T1_04", 1, "F3", "z3q/y2q/redwood/qemu-virt profiles still load", f3_t1_04_existing_profiles_load_without_regression),
    TestCase("F3_T1_05", 1, "F3", "bootstrap.sh & run.sh accept pa3q cleanly", f3_t1_05_bootstrap_and_run_accept_pa3q),
    TestCase("F3_T1_06", 1, "F3", "common/setup.sh detects lld-link via find_lld_link on macOS", f3_t1_06_setup_sh_detects_lld_link_via_find_lld_link),
    TestCase("F3_T2_01", 2, "F3", "load_device rejects nonexistent device", f3_t2_01_load_device_unknown_fails),
    TestCase("F3_T2_02", 2, "F3", "build.sh pa3q fails explicitly on missing inputs", f3_t2_02_build_pa3q_missing_inputs_explicit_error),
    TestCase("F3_T2_03", 2, "F3", "build.sh z3q preserves missing clang/lld-link guard", f3_t2_03_build_z3q_preserves_loader_guard),
    TestCase("F3_T2_04", 2, "F3", "new-device.sh rejects invalid codename & existing pa3q", f3_t2_04_new_device_rejects_invalid_and_existing_pa3q),
    TestCase("F3_T2_05", 2, "F3", "pa3q.conf active values free of z3q/SM8250/sda38", f3_t2_05_pa3q_conf_no_z3q_or_sda38_assignments),
    TestCase("F3_T2_06", 2, "F3", "common/setup.sh rejects invalid LLD_LINK & avoids pager in stripped PTY", f3_t2_06_setup_sh_invalid_lld_link_and_no_pager),
]
