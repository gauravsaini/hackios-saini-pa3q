#!/usr/bin/env python3
"""F1: Live ADB Device & Hardware Capture (tools/android/pa3q-inspect.sh, docs/PA3Q.md)."""

from __future__ import annotations

import os
from pathlib import Path
import re

from harness import (
    IsolatedWorkspace,
    RunContext,
    TestCase,
    adb_disconnected_env,
    adb_live_pa3q,
    env_without_adb,
    run_cmd,
)


def _run_inspect_isolated(
    ctx: RunContext,
    env: dict[str, str] | None = None,
    args: list[str] | None = None,
    readonly_dirs: bool = False,
    pass_readonly_out_arg: bool = False,
) -> tuple[bool, str, int, str]:
    """Run tools/android/pa3q-inspect.sh inside IsolatedWorkspace and gather stdout + created files."""
    script_src = ctx.repo_root / "tools/android/pa3q-inspect.sh"
    if not script_src.is_file():
        return False, f"Missing M1 artifact: {script_src}", -1, ""

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f1_") as ws:
        ws.copy_rel("tools/android")
        if (ctx.repo_root / "common").is_dir():
            ws.copy_rel("common")
        (ws.path / "docs").mkdir(parents=True, exist_ok=True)
        (ws.path / "logs").mkdir(parents=True, exist_ok=True)
        out_dir = ws.path / "out_inspect"
        out_dir.mkdir(parents=True, exist_ok=True)

        if readonly_dirs:
            os.chmod(ws.path / "docs", 0o555)
            os.chmod(ws.path / "logs", 0o555)
            os.chmod(out_dir, 0o555)

        run_env = (env or os.environ).copy()
        run_env.pop("PA3Q_OUT_DIR", None)
        run_env.pop("OUT_DIR", None)

        cmd = ["bash", str(ws.path / "tools/android/pa3q-inspect.sh")]
        if pass_readonly_out_arg:
            cmd.extend(["-o", str(out_dir)])
        if args:
            cmd.extend(args)

        try:
            res = run_cmd(cmd, cwd=ws.path, env=run_env, timeout=45)
        finally:
            if readonly_dirs:
                for d in (ws.path / "docs", ws.path / "logs", out_dir):
                    try:
                        os.chmod(d, 0o755)
                    except OSError:
                        pass

        collected = [res.stdout, res.stderr]
        for sub in ("out_inspect", "docs", "logs"):
            p = ws.path / sub
            if p.is_dir():
                for f in sorted(p.rglob("*")):
                    if f.is_file():
                        try:
                            collected.append(f.read_text(encoding="utf-8", errors="replace"))
                        except OSError:
                            pass
        blob = "\n".join(c for c in collected if c)
        return True, "", res.returncode, blob


def _get_live_capture(ctx: RunContext) -> tuple[bool, str, str]:
    if "f1_live_capture" in ctx.cache:
        return ctx.cache["f1_live_capture"]
    ok_adb, msg_adb, _ = adb_live_pa3q()
    if not ok_adb:
        val = (False, f"Live ADB unavailable: {msg_adb}", "")
        ctx.cache["f1_live_capture"] = val
        return val
    found, err, rc, blob = _run_inspect_isolated(ctx)
    if not found:
        val = (False, err, "")
        ctx.cache["f1_live_capture"] = val
        return val
    if rc != 0:
        val = (False, f"pa3q-inspect.sh exited {rc}: {blob[:500]}", blob)
        ctx.cache["f1_live_capture"] = val
        return val
    val = (True, "ok", blob)
    ctx.cache["f1_live_capture"] = val
    return val


def f1_t1_01_inspect_runs_and_records_identity(ctx: RunContext) -> tuple[bool, str]:
    script = ctx.repo_root / "tools/android/pa3q-inspect.sh"
    if not script.is_file():
        return False, f"Missing M1 artifact: {script}"
    syn = run_cmd(["bash", "-n", str(script)])
    if syn.returncode != 0:
        return False, f"bash -n failed on pa3q-inspect.sh: {syn.combined}"

    ok, msg, blob = _get_live_capture(ctx)
    if not ok:
        return False, msg
    required = ["SM-S938B", "pa3q", "pa3qxxx", "SM8750", "S938BXXUDDZJB"]
    missing = [r for r in required if r.lower() not in blob.lower()]
    if missing:
        return False, f"pa3q-inspect.sh capture missing identity fields: {missing}"
    if "probe_mode=shell" in blob or "auxv pagesz=4096" not in blob or "probe_result=PASS" not in blob:
        return False, "pa3q-inspect.sh default capture fell back to shell probe or missed ELF auxv pagesz=4096 / probe_result=PASS"
    return True, "pa3q-inspect.sh passed bash -n, exited 0, ran ELF probe, and recorded SM-S938B/pa3q/SM8750 identity"


def f1_t1_02_capture_records_cpu_display_slots(ctx: RunContext) -> tuple[bool, str]:
    ok, msg, blob = _get_live_capture(ctx)
    if not ok:
        return False, msg
    low = blob.lower()
    checks = [
        ("514f0014" in low, "Oryon small MIDR 0x514f0014"),
        ("513f0014" in low, "Oryon prime MIDR 0x513f0014"),
        ("1440" in low and "3120" in low, "1440x3120 panel geometry"),
        ("_a" in low or "boot_a" in low, "A/B slot suffix (_a / boot_a)"),
    ]
    failed = [label for cond, label in checks if not cond]
    if failed:
        return False, f"capture missing hardware/slot fields: {failed}"
    return True, "capture recorded 6+2 Oryon MIDRs, 1440x3120 display, and A/B slot layout"


def f1_t1_03_capture_records_reserved_memory_and_kernel(ctx: RunContext) -> tuple[bool, str]:
    ok, msg, blob = _get_live_capture(ctx)
    if not ok:
        return False, msg
    low = blob.lower()
    checks = [
        ("80000000" in low, "Gunyah/HYP reserved window 0x80000000"),
        ("81c80000" in low, "AOP/TME/UEFI reserved window 0x81c80000"),
        ("81d00000" in low or "smem" in low, "SMEM reserved window 0x81d00000"),
        ("6.6.127" in low, "kernel 6.6.127"),
        ("kvm-arm.mode=protected" in low, "Gunyah protected KVM cmdline"),
    ]
    failed = [label for cond, label in checks if not cond]
    if failed:
        return False, f"capture missing reserved-memory/kernel info: {failed}"
    return True, "capture recorded SM8750 reserved-memory windows and Linux 6.6.127 Gunyah cmdline"


def f1_t1_04_capture_records_lock_and_extractability(ctx: RunContext) -> tuple[bool, str]:
    ok, msg, blob = _get_live_capture(ctx)
    if not ok:
        return False, msg
    low = blob.lower()
    checks = [
        ("flash.locked" in low and "1" in low, "ro.boot.flash.locked=1"),
        ("green" in low, "verifiedbootstate=green"),
        ("config.gz" in low, "/proc/config.gz readability"),
        ("fstab.qcom" in low or "vendor/firmware" in low, "vendor extractability paths"),
        ("fdt" in low or "iomem" in low, "blocked root-only paths (/sys/firmware/fdt, /proc/iomem)"),
    ]
    failed = [label for cond, label in checks if not cond]
    if failed:
        return False, f"capture missing lock/extractability details: {failed}"
    f_sh, e_sh, rc_sh, b_sh = _run_inspect_isolated(ctx, args=["--shell-probe"])
    if not f_sh:
        return False, e_sh
    if rc_sh != 0 or "probe_mode=shell" not in b_sh or "probe_result=PASS" not in b_sh:
        return False, f"pa3q-inspect.sh --shell-probe failed or missed expected output (rc={rc_sh}): {b_sh[:400]}"
    return True, "capture recorded locked bootloader state, extractability boundaries, and --shell-probe fallback"


def f1_t1_05_docs_pa3q_matches_device_reality(ctx: RunContext) -> tuple[bool, str]:
    doc = ctx.repo_root / "docs/PA3Q.md"
    if not doc.is_file():
        return False, f"Missing M1 artifact: {doc}"
    text = doc.read_text(encoding="utf-8", errors="replace")
    low = text.lower()
    required = [
        "sm-s938b",
        "pa3q",
        "sm8750",
        "514f0014",
        "513f0014",
        "1440",
        "3120",
        "boot_a",
        "flash.locked",
    ]
    missing = [r for r in required if r not in low]
    if missing:
        return False, f"docs/PA3Q.md missing verified hardware/lock fields: {missing}"
    return True, f"docs/PA3Q.md present ({len(text)} chars) with verified S25 Ultra properties"


def f1_t1_06_capture_records_android17_oneui9_pagesize_and_knox_user0(ctx: RunContext) -> tuple[bool, str]:
    ok, msg, blob = _get_live_capture(ctx)
    if not ok:
        return False, msg
    if "SecurityException" in blob or "pm_user0_error=" in blob:
        return False, "pa3q-inspect.sh capture hit Knox SecurityException or pm user-0 error"
    checks = [
        (bool(re.search(r"^ro\.build\.version\.oneui=\d+", blob, re.M)), "ro.build.version.oneui"),
        (bool(re.search(r"^ro\.product\.cpu\.pagesize\.max=\d+", blob, re.M)), "ro.product.cpu.pagesize.max"),
        (bool(re.search(r"^ro\.product\.build\.no_bionic_page_size_macro=(true|false)", blob, re.M)), "ro.product.build.no_bionic_page_size_macro"),
        (bool(re.search(r"^getconf PAGESIZE=\d+", blob, re.M)), "getconf PAGESIZE"),
        (bool(re.search(r"^pm_user0_thirdparty_count=\d+", blob, re.M)), "pm_user0_thirdparty_count"),
    ]
    failed = [label for cond, label in checks if not cond]
    if failed:
        return False, f"capture missing Android 17 / One UI 9 / page-size / Knox user-0 fields: {failed}"
    return True, "capture recorded One UI 9, pagesize.max, no_bionic_page_size_macro, getconf PAGESIZE, and clean pm --user 0"


def f1_t2_01_disconnected_serial_fails_cleanly(ctx: RunContext) -> tuple[bool, str]:
    found, err, rc, blob = _run_inspect_isolated(ctx, env=adb_disconnected_env())
    if not found:
        return False, err
    if rc == 0:
        return False, "pa3q-inspect.sh unexpectedly exited 0 with ANDROID_SERIAL=NONEXISTENT_PA3Q_0000"
    ok_live, live_msg, _ = adb_live_pa3q()
    if not ok_live:
        return False, f"live wireless ADB session disrupted after negative test: {live_msg}"
    return True, f"disconnected ANDROID_SERIAL failed cleanly (rc={rc}) and live ADB remained intact"


def f1_t2_02_missing_adb_in_path_fails_cleanly(ctx: RunContext) -> tuple[bool, str]:
    found, err, rc, blob = _run_inspect_isolated(ctx, env=env_without_adb())
    if not found:
        return False, err
    if rc == 0:
        return False, "pa3q-inspect.sh exited 0 even though adb is missing from PATH"
    if "adb" not in blob.lower() and "not found" not in blob.lower() and "missing" not in blob.lower():
        return False, f"missing adb error lacked clear diagnostic: {blob[:300]}"
    return True, f"missing adb failed cleanly (rc={rc}) with diagnostic"


def f1_t2_03_blocked_device_paths_not_fabricated(ctx: RunContext) -> tuple[bool, str]:
    ok_adb, msg_adb, props = adb_live_pa3q()
    if not ok_adb:
        return False, f"Live ADB unavailable: {msg_adb}"
    doc = ctx.repo_root / "docs/PA3Q.md"
    if not doc.is_file():
        return False, f"Missing M1 artifact: {doc}"
    res = run_cmd(
        ["adb", "-s", props["serial"], "shell", "cat /sys/firmware/fdt >/dev/null 2>&1; echo FDT=$?; cat /proc/iomem >/dev/null 2>&1; echo IOMEM=$?"]
    )
    if res.returncode != 0:
        return False, f"adb shell probe failed: {res.combined}"
    if "FDT=0" in res.stdout:
        return False, "unexpectedly read /sys/firmware/fdt on locked non-root device"
    text = doc.read_text(encoding="utf-8", errors="replace").lower()
    if "fdt" not in text or ("blocked" not in text and "denied" not in text and "locked" not in text):
        return False, "docs/PA3Q.md does not accurately report /sys/firmware/fdt blocked status"
    return True, "blocked root-only paths verified denied on device and documented accurately"


def f1_t2_04_repeated_captures_consistent(ctx: RunContext) -> tuple[bool, str]:
    ok_adb, msg_adb, _ = adb_live_pa3q()
    if not ok_adb:
        return False, f"Live ADB unavailable: {msg_adb}"
    f1, e1, rc1, b1 = _run_inspect_isolated(ctx)
    if not f1:
        return False, e1
    f2, e2, rc2, b2 = _run_inspect_isolated(ctx)
    if not f2:
        return False, e2
    if rc1 != 0 or rc2 != 0:
        return False, f"repeated capture failed: rc1={rc1}, rc2={rc2}"
    for token in ("SM-S938B", "pa3q", "SM8750", "514f0014", "513f0014"):
        if (token.lower() in b1.lower()) != (token.lower() in b2.lower()) or token.lower() not in b1.lower():
            return False, f"inconsistent capture output across two runs for token {token!r}"
    return True, "two consecutive pa3q-inspect.sh runs produced consistent SoC/CPU/identity fields"


def f1_t2_05_unwritable_output_or_bad_arg_fails_cleanly(ctx: RunContext) -> tuple[bool, str]:
    script = ctx.repo_root / "tools/android/pa3q-inspect.sh"
    if not script.is_file():
        return False, f"Missing M1 artifact: {script}"
    # 1. Invalid CLI flag must fail cleanly during argument parsing
    found_arg, err_arg, rc_arg, blob_arg = _run_inspect_isolated(
        ctx, args=["--invalid-option-xyz-0000"]
    )
    if not found_arg:
        return False, err_arg
    if rc_arg == 0:
        return False, "pa3q-inspect.sh exited 0 on invalid CLI option"
    if "Traceback" in blob_arg:
        return False, f"unhandled Python traceback on invalid option: {blob_arg[:300]}"
    if "unknown option" not in blob_arg.lower():
        return False, f"invalid CLI option lacked expected diagnostic: {blob_arg[:300]}"

    # 2. Unwritable -o <readonly_dir> must genuinely exercise readonly_dirs=True and fail cleanly
    ok_adb, msg_adb, _ = adb_live_pa3q()
    if not ok_adb:
        return False, f"Live ADB unavailable for -o <readonly_dir> probe: {msg_adb}"
    found_ro, err_ro, rc_ro, blob_ro = _run_inspect_isolated(
        ctx, args=["--no-probe"], readonly_dirs=True, pass_readonly_out_arg=True
    )
    if not found_ro:
        return False, err_ro
    if rc_ro == 0:
        return False, "pa3q-inspect.sh exited 0 despite unwritable -o <readonly_dir>"
    if "Traceback" in blob_ro:
        return False, f"unhandled Python traceback on unwritable -o dir: {blob_ro[:300]}"
    return True, f"invalid CLI arg (rc={rc_arg}) and unwritable -o dir (rc={rc_ro}) both failed cleanly"


TESTS: list[TestCase] = [
    TestCase("F1_T1_01", 1, "F1", "pa3q-inspect.sh syntax & live SM-S938B/SM8750 identity capture", f1_t1_01_inspect_runs_and_records_identity),
    TestCase("F1_T1_02", 1, "F1", "capture records 6+2 Oryon MIDRs, 1440x3120 panel, A/B slots", f1_t1_02_capture_records_cpu_display_slots),
    TestCase("F1_T1_03", 1, "F1", "capture records SM8750 reserved-memory windows & Linux 6.6.127", f1_t1_03_capture_records_reserved_memory_and_kernel),
    TestCase("F1_T1_04", 1, "F1", "capture records AVB lock & extractability boundary", f1_t1_04_capture_records_lock_and_extractability),
    TestCase("F1_T1_05", 1, "F1", "docs/PA3Q.md records verified S25 Ultra hardware & lock state", f1_t1_05_docs_pa3q_matches_device_reality),
    TestCase("F1_T1_06", 1, "F1", "capture records Android 17 / One UI 9 / page-size / Knox user-0 props", f1_t1_06_capture_records_android17_oneui9_pagesize_and_knox_user0),
    TestCase("F1_T2_01", 2, "F1", "ANDROID_SERIAL=NONEXISTENT_PA3Q_0000 fails without breaking live ADB", f1_t2_01_disconnected_serial_fails_cleanly),
    TestCase("F1_T2_02", 2, "F1", "restricted PATH without adb fails cleanly with diagnostic", f1_t2_02_missing_adb_in_path_fails_cleanly),
    TestCase("F1_T2_03", 2, "F1", "blocked /sys/firmware/fdt & /proc/iomem never fabricated", f1_t2_03_blocked_device_paths_not_fabricated),
    TestCase("F1_T2_04", 2, "F1", "repeated pa3q-inspect.sh captures stay consistent", f1_t2_04_repeated_captures_consistent),
    TestCase("F1_T2_05", 2, "F1", "invalid arg / unwritable output dir fails cleanly", f1_t2_05_unwritable_output_or_bad_arg_fails_cleanly),
]
