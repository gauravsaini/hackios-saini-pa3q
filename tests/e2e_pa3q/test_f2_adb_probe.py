#!/usr/bin/env python3
"""F2: Non-destructive ADB /data/local/tmp device probe (u:r:shell:s0)."""

from __future__ import annotations

import os
from pathlib import Path

from harness import (
    IsolatedWorkspace,
    RunContext,
    TestCase,
    adb_disconnected_env,
    adb_live_pa3q,
    adb_logcat_crash_snapshot,
    env_with_lld,
    resolve_pa3q_adb_serial,
    run_cmd,
    verify_aarch64_elf,
)


def _find_probe_entrypoint(repo_root: Path) -> tuple[Path | None, Path | None]:
    """Locate M1 probe script or C probe source if present."""
    inspect_sh = repo_root / "tools/android/pa3q-inspect.sh"
    probe_sh = repo_root / "tools/android/pa3q-probe.sh"
    probe_c = repo_root / "tools/android/pa3q-probe.c"
    script = probe_sh if probe_sh.is_file() else (inspect_sh if inspect_sh.is_file() else None)
    return script, (probe_c if probe_c.is_file() else None)


def _run_device_shell_probe(
    script_body: str,
    env: dict[str, str] | None = None,
    serial: str | None = None,
) -> tuple[int, str]:
    """Push a temporary non-destructive probe script to /data/local/tmp, run it, and always remove it."""
    target_serial = serial
    if not target_serial:
        target_serial, serial_msg = resolve_pa3q_adb_serial(env=env)
        if not target_serial:
            return 1, serial_msg
    remote_path = f"/data/local/tmp/e2e_pa3q_probe_{os.getpid()}.sh"
    with IsolatedWorkspace(prefix="e2e_f2_probe_") as ws:
        local_sh = ws.path / "probe.sh"
        local_sh.write_text(script_body, encoding="utf-8")
        try:
            push = run_cmd(["adb", "-s", target_serial, "push", str(local_sh), remote_path], env=env, timeout=15)
            if push.returncode != 0:
                return push.returncode, f"adb push failed: {push.combined}"
            exec_res = run_cmd(
                ["adb", "-s", target_serial, "shell", f"chmod 0755 {remote_path} && sh {remote_path}"],
                env=env,
                timeout=20,
            )
            return exec_res.returncode, exec_res.combined
        finally:
            run_cmd(["adb", "-s", target_serial, "shell", f"rm -f {remote_path}"], env=env, timeout=10)


def f2_t1_01_m1_probe_runs_under_shell_context(ctx: RunContext) -> tuple[bool, str]:
    script, _ = _find_probe_entrypoint(ctx.repo_root)
    if script is None:
        return False, "Missing M1 probe script: tools/android/pa3q-inspect.sh"
    ok_adb, msg_adb, props = adb_live_pa3q()
    if not ok_adb:
        return False, f"Live ADB unavailable: {msg_adb}"

    text = script.read_text(encoding="utf-8", errors="replace")
    if "/data/local/tmp" not in text:
        return False, f"{script.name} does not exercise /data/local/tmp device probe"

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f2_m1_") as ws:
        ws.copy_rel("tools/android")
        (ws.path / "docs").mkdir(exist_ok=True)
        (ws.path / "logs").mkdir(exist_ok=True)
        env = env_with_lld()
        env.pop("PA3Q_OUT_DIR", None)
        env.pop("OUT_DIR", None)
        rel = script.relative_to(ctx.repo_root)
        res = run_cmd(["bash", str(ws.path / rel)], cwd=ws.path, env=env, timeout=45)
        if res.returncode != 0:
            return False, f"{rel} exited {res.returncode}: {res.combined[:400]}"
        probe_file = ws.path / "logs/pa3q-inspect/probe.txt"
        if not probe_file.is_file():
            return False, f"{rel} did not produce {probe_file}"
        probe_txt = probe_file.read_text(encoding="utf-8", errors="replace")
        if "probe_mode=shell" in probe_txt:
            return False, f"{rel} fell back to POSIX shell probe instead of freestanding ELF pa3q-probe.c:\n{probe_txt}"
        for req in ("auxv pagesz=4096", "arch cntfrq_hz=19200000", "probe_result=PASS"):
            if req not in probe_txt:
                return False, f"logs/pa3q-inspect/probe.txt missing {req!r}:\n{probe_txt}"
    if "u:r:shell:s0" not in props["context"] or props["uid"] != "2000":
        return False, f"unexpected ADB shell context: uid={props['uid']} ctx={props['context']}"
    return True, f"M1 freestanding ELF /data/local/tmp probe executed cleanly under {props['context']}"


def f2_t1_02_probe_verifies_8_oryon_cpus(ctx: RunContext) -> tuple[bool, str]:
    script, _ = _find_probe_entrypoint(ctx.repo_root)
    if script is None:
        return False, "Missing M1 probe script: tools/android/pa3q-inspect.sh"
    ok_adb, msg_adb, _ = adb_live_pa3q()
    if not ok_adb:
        return False, f"Live ADB unavailable: {msg_adb}"

    probe = (
        "#!/system/bin/sh\n"
        "set -e\n"
        "count=0\n"
        "for i in 0 1 2 3 4 5 6 7; do\n"
        "  midr=$(cat /sys/devices/system/cpu/cpu$i/regs/identification/midr_el1)\n"
        "  freq=$(cat /sys/devices/system/cpu/cpu$i/cpufreq/cpuinfo_max_freq)\n"
        "  echo \"cpu$i:$midr:$freq\"\n"
        "  count=$((count+1))\n"
        "done\n"
        "echo \"TOTAL=$count\"\n"
    )
    rc, out = _run_device_shell_probe(probe)
    if rc != 0:
        return False, f"/data/local/tmp CPU topology probe failed (rc={rc}): {out}"
    if "TOTAL=8" not in out:
        return False, f"expected 8 CPUs, got: {out}"
    if "514f0014" not in out.lower() or "513f0014" not in out.lower():
        return False, f"expected Oryon 0x514f0014 + 0x513f0014 MIDRs, got: {out}"
    return True, "live /data/local/tmp probe confirmed 6+2 Oryon CPUs (0x514f0014 + 0x513f0014)"


def f2_t1_03_probe_verifies_4k_pages_and_va39(ctx: RunContext) -> tuple[bool, str]:
    script, _ = _find_probe_entrypoint(ctx.repo_root)
    if script is None:
        return False, "Missing M1 probe script: tools/android/pa3q-inspect.sh"
    ok_adb, msg_adb, _ = adb_live_pa3q()
    if not ok_adb:
        return False, f"Live ADB unavailable: {msg_adb}"

    probe = (
        "#!/system/bin/sh\n"
        "gzip -dc /proc/config.gz | grep -E '^(CONFIG_ARM64_4K_PAGES|CONFIG_ARM64_VA_BITS)='\n"
    )
    rc, out = _run_device_shell_probe(probe)
    if rc != 0:
        return False, f"/proc/config.gz probe failed (rc={rc}): {out}"
    if "CONFIG_ARM64_4K_PAGES=y" not in out or "CONFIG_ARM64_VA_BITS=39" not in out:
        return False, f"unexpected kernel page/VA config: {out}"
    return True, "live /data/local/tmp probe confirmed CONFIG_ARM64_4K_PAGES=y and CONFIG_ARM64_VA_BITS=39"


def f2_t1_04_probe_verifies_lock_and_readable_vendor_paths(ctx: RunContext) -> tuple[bool, str]:
    script, _ = _find_probe_entrypoint(ctx.repo_root)
    if script is None:
        return False, "Missing M1 probe script: tools/android/pa3q-inspect.sh"
    ok_adb, msg_adb, props = adb_live_pa3q()
    if not ok_adb:
        return False, f"Live ADB unavailable: {msg_adb}"

    if props["flash_locked"] != "1" or props["verifiedbootstate"] != "green":
        return False, f"unexpected bootloader state: {props}"
    probe = (
        "#!/system/bin/sh\n"
        "set -e\n"
        "test -r /vendor/etc/fstab.qcom && echo FSTAB_OK\n"
        "ls /vendor/firmware >/dev/null 2>&1 && echo FW_OK\n"
        "ls /dev/block/by-name/boot_a >/dev/null 2>&1 && echo BOOTA_OK\n"
    )
    rc, out = _run_device_shell_probe(probe)
    if rc != 0 or "FSTAB_OK" not in out or "FW_OK" not in out or "BOOTA_OK" not in out:
        return False, f"vendor/slot readability probe failed (rc={rc}): {out}"
    return True, "locked-bootloader & readable /vendor/etc/fstab.qcom, /vendor/firmware, boot_a verified"


def f2_t1_05_probe_leaves_zero_tmp_artifacts(ctx: RunContext) -> tuple[bool, str]:
    script, _ = _find_probe_entrypoint(ctx.repo_root)
    if script is None:
        return False, "Missing M1 probe script: tools/android/pa3q-inspect.sh"
    ok_adb, msg_adb, props = adb_live_pa3q()
    if not ok_adb:
        return False, f"Live ADB unavailable: {msg_adb}"

    res = run_cmd(["adb", "-s", props["serial"], "shell", "ls -1 /data/local/tmp 2>/dev/null"])
    if res.returncode != 0:
        return False, f"failed to list /data/local/tmp: {res.combined}"
    leftover = [
        ln.strip()
        for ln in res.stdout.splitlines()
        if ln.strip() and ("pa3q" in ln.lower() or "e2e_pa3q" in ln.lower() or "e2e_f2fs_resize" in ln.lower())
    ]
    if leftover:
        return False, f"leftover probe files found in /data/local/tmp: {leftover}"
    return True, "zero leftover pa3q/e2e probe files in /data/local/tmp"


def f2_t1_06_android_build_sh_f2fs_resize_runs_on_pa3q_zero_crash(ctx: RunContext) -> tuple[bool, str]:
    build_sh = ctx.repo_root / "tools/android/build.sh"
    if not build_sh.is_file():
        return False, f"Missing artifact: {build_sh}"
    ok_adb, msg_adb, props = adb_live_pa3q()
    if not ok_adb:
        return False, f"Live ADB unavailable: {msg_adb}"
    serial = props["serial"]

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f2_f2fs_") as ws:
        ws.copy_rel("tools/android")
        out_bin = ws.path / "tools/android/f2fs-resize"
        out_bin.unlink(missing_ok=True)
        # Run with host environment (without injecting lld@21 into PATH) so build.sh discovery is tested
        bld_env = os.environ.copy()
        bld_env.pop("LD_LLD", None)
        bld = run_cmd(["bash", str(ws.path / "tools/android/build.sh")], cwd=ws.path / "tools/android", env=bld_env, timeout=30)
        if bld.returncode != 0:
            return False, f"tools/android/build.sh failed (rc={bld.returncode}): {bld.combined}"
        ok_elf, elf_msg = verify_aarch64_elf(out_bin, expect_static=True)
        if not ok_elf:
            return False, f"tools/android/build.sh output invalid: {elf_msg}"

        ok_before, crash_before, crash_before_err = adb_logcat_crash_snapshot(serial)
        if not ok_before:
            return False, crash_before_err

        remote_bin = f"/data/local/tmp/.e2e_f2fs_resize_{os.getpid()}"
        try:
            push = run_cmd(["adb", "-s", serial, "push", str(out_bin), remote_bin], timeout=15)
            if push.returncode != 0:
                return False, f"adb -s {serial} push failed: {push.combined}"
            chm = run_cmd(["adb", "-s", serial, "shell", f"chmod 755 '{remote_bin}'"], timeout=10)
            if chm.returncode != 0:
                return False, f"chmod failed on {remote_bin}: {chm.combined}"

            # Non-destructive usage and argument-validation execution (never opens block devices)
            u_res = run_cmd(["adb", "-s", serial, "shell", f"'{remote_bin}'"], timeout=10)
            if u_res.returncode != 2 or "usage: f2fs-resize MOUNTPOINT BLOCKS|probe" not in u_res.combined:
                return False, f"unexpected usage response (rc={u_res.returncode}): {u_res.combined}"

            b_res = run_cmd(["adb", "-s", serial, "shell", f"'{remote_bin}' /data/local/tmp invalid_blocks"], timeout=10)
            if b_res.returncode != 2 or "BLOCKS is a number of 4 KB blocks" not in b_res.combined:
                return False, f"unexpected bad-blocks response (rc={b_res.returncode}): {b_res.combined}"
        finally:
            run_cmd(["adb", "-s", serial, "shell", f"rm -f '{remote_bin}'"], timeout=10)

        chk = run_cmd(["adb", "-s", serial, "shell", "ls -1 /data/local/tmp 2>/dev/null"], timeout=10)
        if chk.returncode != 0 or f".e2e_f2fs_resize_{os.getpid()}" in chk.stdout:
            return False, f"cleanup failed for {remote_bin}: {chk.stdout}"

        ok_after, crash_after, crash_after_err = adb_logcat_crash_snapshot(serial)
        if not ok_after:
            return False, crash_after_err
        new_crashes = crash_after[len(crash_before):] if len(crash_after) >= len(crash_before) else crash_after
        if new_crashes or any(tok in "\n".join(crash_after) for tok in ("f2fs-resize", "pa3q-probe", "/data/local/tmp")):
            return False, f"unexpected crash entries in adb -s {serial} logcat -d -b crash: {new_crashes or crash_after}"

    return True, f"tools/android/build.sh built static ARM64 ELF ({elf_msg}), executed cleanly on {serial}, zero logcat crashes"


def f2_t2_01_disconnected_serial_probe_fails_cleanly(ctx: RunContext) -> tuple[bool, str]:
    rc, out = _run_device_shell_probe("#!/system/bin/sh\necho hi\n", env=adb_disconnected_env())
    if rc == 0:
        return False, "probe unexpectedly succeeded with ANDROID_SERIAL=NONEXISTENT_PA3Q_0000"
    ok_live, live_msg, _ = adb_live_pa3q()
    if not ok_live:
        return False, f"live wireless ADB disrupted: {live_msg}"
    return True, f"disconnected probe failed cleanly (rc={rc}): {out.strip()[:160]}"


def f2_t2_02_forbidden_device_paths_denied(ctx: RunContext) -> tuple[bool, str]:
    ok_adb, msg_adb, _ = adb_live_pa3q()
    if not ok_adb:
        return False, f"Live ADB unavailable: {msg_adb}"
    probe = (
        "#!/system/bin/sh\n"
        "head -c 16 /sys/firmware/fdt >/dev/null 2>&1; echo FDT_RC=$?\n"
        "head -c 16 /dev/block/sda >/dev/null 2>&1; echo SDA_RC=$?\n"
        "getenforce\n"
    )
    rc, out = _run_device_shell_probe(probe)
    if rc != 0:
        return False, f"negative boundary probe script failed unexpectedly: {out}"
    if "FDT_RC=0" in out or "SDA_RC=0" in out or "Enforcing" not in out:
        return False, f"expected permission denial under Enforcing SELinux, got: {out}"
    return True, "SELinux Enforcing denied /sys/firmware/fdt and /dev/block/sda under uid=2000"


def f2_t2_03_missing_remote_probe_binary_fails_127(ctx: RunContext) -> tuple[bool, str]:
    ok_adb, msg_adb, props = adb_live_pa3q()
    if not ok_adb:
        return False, f"Live ADB unavailable: {msg_adb}"
    res = run_cmd(["adb", "-s", props["serial"], "shell", "/data/local/tmp/nonexistent_pa3q_probe_0000"])
    if res.returncode == 0:
        return False, "executing nonexistent /data/local/tmp binary unexpectedly returned 0"
    return True, f"missing remote probe binary failed cleanly (rc={res.returncode})"


def f2_t2_04_freestanding_arm64_android_binary_builds(ctx: RunContext) -> tuple[bool, str]:
    script, probe_c = _find_probe_entrypoint(ctx.repo_root)
    if script is None:
        return False, "Missing M1 probe script: tools/android/pa3q-inspect.sh"

    src = probe_c if probe_c is not None else (ctx.repo_root / "tools/android/f2fs-resize.c")
    if not src.is_file():
        return False, f"Missing Android C source: {src}"

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f2_elf_") as ws:
        out_bin = ws.path / "probe-arm64"
        cmd = [
            "/usr/bin/clang",
            "--target=aarch64-linux-gnu",
            "-ffreestanding",
            "-fno-builtin",
            "-fno-stack-protector",
            "-nostdlib",
            "-static",
            "-fuse-ld=lld",
            "-O1",
            "-Wall",
            "-Wl,-e,_start",
            "-o",
            str(out_bin),
            str(src),
        ]
        res = run_cmd(cmd, env=env_with_lld())
        if res.returncode != 0:
            return False, f"freestanding arm64 Android build failed: {res.combined}"
        ok_elf, elf_msg = verify_aarch64_elf(out_bin, expect_static=True)
        if not ok_elf:
            return False, elf_msg
    return True, f"built freestanding static AArch64 ELF from {src.name}: {elf_msg}"


def f2_t2_05_cleanup_after_failed_device_probe(ctx: RunContext) -> tuple[bool, str]:
    ok_adb, msg_adb, props = adb_live_pa3q()
    if not ok_adb:
        return False, f"Live ADB unavailable: {msg_adb}"
    probe = "#!/system/bin/sh\ncat /sys/firmware/fdt >/dev/null 2>&1 || exit 42\n"
    rc, _ = _run_device_shell_probe(probe, serial=props["serial"])
    if rc == 0:
        return False, "expected non-zero exit from forbidden probe step"
    chk = run_cmd(["adb", "-s", props["serial"], "shell", "ls -1 /data/local/tmp 2>/dev/null"])
    leftover = [ln for ln in chk.stdout.splitlines() if "e2e_pa3q_probe_" in ln]
    if leftover:
        return False, f"cleanup failed after negative probe: {leftover}"
    return True, f"failed probe exited {rc} and cleaned /data/local/tmp completely"


def f2_t2_06_android_build_sh_cli_flags_and_ld_lld_override(ctx: RunContext) -> tuple[bool, str]:
    build_sh = ctx.repo_root / "tools/android/build.sh"
    if not build_sh.is_file():
        return False, f"Missing artifact: {build_sh}"

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f2_bldflags_") as ws:
        ws.copy_rel("tools/android")
        default_out = ws.path / "tools/android/f2fs-resize"
        default_out.unlink(missing_ok=True)
        sh_path = ws.path / "tools/android/build.sh"

        # 1. Explicit invalid LD_LLD must fail immediately instead of falling back to Homebrew
        bad_env = os.environ.copy()
        bad_env["LD_LLD"] = "/nonexistent/ld.lld"
        r_bad_lld = run_cmd(["bash", str(sh_path)], cwd=ws.path, env=bad_env, timeout=20)
        if r_bad_lld.returncode == 0 or default_out.exists():
            return False, (
                f"tools/android/build.sh silently fell back on invalid LD_LLD "
                f"(rc={r_bad_lld.returncode}, out_exists={default_out.exists()}): {r_bad_lld.combined}"
            )
        if "ld_lld" not in r_bad_lld.combined.lower():
            return False, f"invalid LD_LLD failure lacked clear LD_LLD diagnostic: {r_bad_lld.combined}"

        # 2. Unknown CLI flags must fail immediately
        clean_env = os.environ.copy()
        clean_env.pop("LD_LLD", None)
        clean_env.pop("OUT", None)
        r_unk = run_cmd(["bash", str(sh_path), "--unknown-flag"], cwd=ws.path, env=clean_env, timeout=15)
        if r_unk.returncode == 0 or default_out.exists():
            return False, f"tools/android/build.sh accepted unknown flag (rc={r_unk.returncode}): {r_unk.combined}"

        # 3. OUT=<path> creates parent directory and writes static ARM64 ELF without touching default path
        out_env_path = ws.path / "custom_out/nested/f2fs-out-env"
        out_env = {**clean_env, "OUT": "custom_out/nested/f2fs-out-env"}
        r_out = run_cmd(["bash", str(sh_path)], cwd=ws.path, env=out_env, timeout=20)
        if r_out.returncode != 0 or not out_env_path.is_file() or default_out.exists():
            return False, (
                f"tools/android/build.sh OUT=... failed (rc={r_out.returncode}, "
                f"out_exists={out_env_path.is_file()}, default_exists={default_out.exists()}): {r_out.combined}"
            )
        ok_e1, msg_e1 = verify_aarch64_elf(out_env_path, expect_static=True)
        if not ok_e1:
            return False, f"OUT= output invalid ELF: {msg_e1}"

        # 4. -o <path> writes static ARM64 ELF to requested path
        dash_o_path = ws.path / "dash_o_dir/f2fs-dash-o"
        r_dash_o = run_cmd(["bash", str(sh_path), "-o", str(dash_o_path)], cwd=ws.path, env=clean_env, timeout=20)
        if r_dash_o.returncode != 0 or not dash_o_path.is_file() or default_out.exists():
            return False, (
                f"tools/android/build.sh -o failed (rc={r_dash_o.returncode}, "
                f"out_exists={dash_o_path.is_file()}, default_exists={default_out.exists()}): {r_dash_o.combined}"
            )
        ok_e2, msg_e2 = verify_aarch64_elf(dash_o_path, expect_static=True)
        if not ok_e2:
            return False, f"-o output invalid ELF: {msg_e2}"

    return True, "tools/android/build.sh fails fast on invalid LD_LLD & unknown flags, and honors OUT= and -o"


TESTS: list[TestCase] = [
    TestCase("F2_T1_01", 1, "F2", "M1 /data/local/tmp probe runs under u:r:shell:s0", f2_t1_01_m1_probe_runs_under_shell_context),
    TestCase("F2_T1_02", 1, "F2", "probe verifies 6+2 Oryon CPUs and MIDRs on device", f2_t1_02_probe_verifies_8_oryon_cpus),
    TestCase("F2_T1_03", 1, "F2", "probe verifies CONFIG_ARM64_4K_PAGES=y & VA_BITS=39", f2_t1_03_probe_verifies_4k_pages_and_va39),
    TestCase("F2_T1_04", 1, "F2", "probe verifies flash.locked=1 & readable vendor/boot_a paths", f2_t1_04_probe_verifies_lock_and_readable_vendor_paths),
    TestCase("F2_T1_05", 1, "F2", "zero leftover pa3q/e2e probe artifacts in /data/local/tmp", f2_t1_05_probe_leaves_zero_tmp_artifacts),
    TestCase("F2_T1_06", 1, "F2", "tools/android/build.sh builds static f2fs-resize & executes cleanly on pa3q with zero logcat crash", f2_t1_06_android_build_sh_f2fs_resize_runs_on_pa3q_zero_crash),
    TestCase("F2_T2_01", 2, "F2", "disconnected ANDROID_SERIAL probe fails cleanly", f2_t2_01_disconnected_serial_probe_fails_cleanly),
    TestCase("F2_T2_02", 2, "F2", "blocked /sys/firmware/fdt & /dev/block/sda denied cleanly", f2_t2_02_forbidden_device_paths_denied),
    TestCase("F2_T2_03", 2, "F2", "nonexistent remote probe binary exits non-zero", f2_t2_03_missing_remote_probe_binary_fails_127),
    TestCase("F2_T2_04", 2, "F2", "freestanding static AArch64 Android ELF binary builds cleanly", f2_t2_04_freestanding_arm64_android_binary_builds),
    TestCase("F2_T2_05", 2, "F2", "cleanup verified after failed device probe", f2_t2_05_cleanup_after_failed_device_probe),
    TestCase("F2_T2_06", 2, "F2", "tools/android/build.sh rejects invalid LD_LLD/flags and supports OUT/-o", f2_t2_06_android_build_sh_cli_flags_and_ld_lld_override),
]
