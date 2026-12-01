#!/usr/bin/env python3
"""F4: xnuloader pa3q Platform, PE32+ EFI Build & mkpayload.py."""

from __future__ import annotations

import os
from pathlib import Path
import re

from harness import (
    IsolatedWorkspace,
    RunContext,
    TestCase,
    env_with_lld,
    parse_xnup,
    run_cmd,
    verify_pe32_efi,
)


def _run_loader_build(
    ws: IsolatedWorkspace,
    target: str | None,
    env: dict[str, str] | None = None,
) -> tuple[int, str, Path | None]:
    ws.copy_rel("xnuloader")
    (ws.path / "xnuloader/loader.efi").unlink(missing_ok=True)
    (ws.path / "xnuloader/loader.obj").unlink(missing_ok=True)
    run_env = (env or os.environ).copy()
    for var in ("PAYLOAD_BASE", "LOADER_TARGET", "UEFI_TARGET", "DEVICE", "XL_DEVICE", "KIND", "LLD_LINK"):
        run_env.pop(var, None)
    if target is not None:
        run_env["LOADER_TARGET"] = target
    res = run_cmd(["bash", str(ws.path / "xnuloader/build.sh")], cwd=ws.path / "xnuloader", env=run_env, timeout=60)
    efi = ws.path / "xnuloader/loader.efi"
    return res.returncode, res.combined, (efi if efi.is_file() else None)


def f4_t1_01_build_pa3q_default_path_discovers_lld(ctx: RunContext) -> tuple[bool, str]:
    loader_c = (ctx.repo_root / "xnuloader/loader.c").read_text(encoding="utf-8", errors="replace")
    if "LOADER_TARGET_PA3Q" not in loader_c or "platform_pa3q" not in loader_c:
        return False, "Missing M2 artifact: LOADER_TARGET_PA3Q / platform_pa3q in xnuloader/loader.c"

    # Intentionally use default environment PATH (without pre-adding /opt/homebrew/opt/lld@21/bin)
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f4_") as ws:
        rc, out, efi = _run_loader_build(ws, "PA3Q", env=os.environ.copy())
        if rc != 0 or efi is None:
            return False, f"LOADER_TARGET=PA3Q xnuloader/build.sh failed with default PATH (rc={rc}): {out}"
        if b"pa3q" not in efi.read_bytes():
            return False, "LOADER_TARGET=PA3Q loader.efi missing 'pa3q' platform bytes"
        return True, f"LOADER_TARGET=PA3Q built loader.efi ({efi.stat().st_size} bytes) under default PATH"


def f4_t1_02_pa3q_loader_efi_is_valid_pe32_aarch64(ctx: RunContext) -> tuple[bool, str]:
    loader_c = (ctx.repo_root / "xnuloader/loader.c").read_text(encoding="utf-8", errors="replace")
    if "LOADER_TARGET_PA3Q" not in loader_c:
        return False, "Missing M2 artifact: LOADER_TARGET_PA3Q in xnuloader/loader.c"

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f4_") as ws:
        rc, out, efi = _run_loader_build(ws, "PA3Q", env=env_with_lld())
        if rc != 0 or efi is None:
            return False, f"LOADER_TARGET=PA3Q build failed (rc={rc}): {out}"
        if b"pa3q" not in efi.read_bytes():
            return False, "LOADER_TARGET=PA3Q loader.efi missing 'pa3q' platform bytes"
        ok, detail = verify_pe32_efi(efi)
        return ok, detail


def f4_t1_03_platform_pa3q_preprocessed_and_warning_free(ctx: RunContext) -> tuple[bool, str]:
    loader_c_path = ctx.repo_root / "xnuloader/loader.c"
    loader_c = loader_c_path.read_text(encoding="utf-8", errors="replace")
    if "LOADER_TARGET_PA3Q" not in loader_c or "platform_pa3q" not in loader_c:
        return False, "Missing M2 artifact: LOADER_TARGET_PA3Q / platform_pa3q in xnuloader/loader.c"

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f4_pp_") as ws:
        ws.copy_rel("xnuloader")
        obj_out = ws.path / "loader_pa3q.obj"
        comp = run_cmd(
            [
                "/usr/bin/clang",
                "--target=aarch64-unknown-windows",
                "-ffreestanding",
                "-fno-builtin",
                "-fno-stack-protector",
                "-fshort-wchar",
                "-mgeneral-regs-only",
                "-O1",
                "-Wall",
                "-Wextra",
                "-Werror",
                "-Wno-unused-parameter",
                "-DLOADER_TARGET_PA3Q",
                "-c",
                str(ws.path / "xnuloader/loader.c"),
                "-o",
                str(obj_out),
            ]
        )
        if comp.returncode != 0:
            return False, f"clang -Werror failed under -DLOADER_TARGET_PA3Q: {comp.combined}"

        pp = run_cmd(
            [
                "/usr/bin/clang",
                "--target=aarch64-unknown-windows",
                "-E",
                "-DLOADER_TARGET_PA3Q",
                str(ws.path / "xnuloader/loader.c"),
            ]
        )
        if pp.returncode != 0:
            return False, f"clang -E failed: {pp.combined}"
        if "&platform_pa3q" not in pp.stdout:
            return False, "preprocessed platforms[] does not include &platform_pa3q under -DLOADER_TARGET_PA3Q"
        m = re.search(r"platform_pa3q\s*=\s*\{(.*?)\};", pp.stdout, re.S)
        if not m:
            return False, "platform_pa3q definition missing from preprocessed output"
        body = m.group(1)
        if '"pa3q"' not in body or not re.search(r"\.cores\s*=\s*8", body) or not re.search(r"\.small_cores\s*=\s*0x3[fF]", body):
            return False, f"platform_pa3q fields mismatch: {body[:300]}"
    return True, "LOADER_TARGET_PA3Q compiled with -Wall -Wextra -Werror and verified platform_pa3q in platforms[]"


def f4_t1_04_z3q_and_default_targets_still_build(ctx: RunContext) -> tuple[bool, str]:
    for target in ("z3q", None):
        with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f4_") as ws:
            rc, out, efi = _run_loader_build(ws, target, env=env_with_lld())
            if rc != 0 or efi is None:
                return False, f"regression: LOADER_TARGET={target!r} failed (rc={rc}): {out}"
            ok, detail = verify_pe32_efi(efi)
            if not ok:
                return False, f"regression for LOADER_TARGET={target!r}: {detail}"
            if b"pa3q" in efi.read_bytes():
                return False, f"LOADER_TARGET={target!r} unexpectedly contains 'pa3q' platform bytes"
    return True, "non-regression: LOADER_TARGET=z3q and default target build valid PE32+ EFI binaries without pa3q bytes"


def f4_t1_05_mkpayload_packs_pa3q_loader_efi(ctx: RunContext) -> tuple[bool, str]:
    loader_c = (ctx.repo_root / "xnuloader/loader.c").read_text(encoding="utf-8", errors="replace")
    if "LOADER_TARGET_PA3Q" not in loader_c:
        return False, "Missing M2 artifact: LOADER_TARGET_PA3Q in xnuloader/loader.c"

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f4_") as ws:
        rc, out, efi = _run_loader_build(ws, "PA3Q", env=env_with_lld())
        if rc != 0 or efi is None:
            return False, f"PA3Q build failed: {out}"
        payload = ws.path / "usb-payload.bin"
        mk = run_cmd(
            [
                "python3",
                str(ws.path / "xnuloader/mkpayload.py"),
                "-o",
                str(payload),
                f"loader.efi={efi}",
                "--usb",
            ]
        )
        if mk.returncode != 0 or not payload.is_file():
            return False, f"mkpayload.py failed: {mk.combined}"
        ok, msg, entries = parse_xnup(payload.read_bytes())
        if not ok:
            return False, msg
        if "loader.efi" not in entries or entries.get("usb") != b"1\x00":
            return False, f"unexpected XNUP entries: {list(entries)}"
    return True, f"mkpayload.py packed PA3Q loader.efi ({len(entries['loader.efi'])} bytes) + usb flag"


def f4_t2_01_platform_pa3q_guards_z3q_darwin_and_unverified_mmio(ctx: RunContext) -> tuple[bool, str]:
    loader_c = (ctx.repo_root / "xnuloader/loader.c").read_text(encoding="utf-8", errors="replace")
    m = re.search(r"static const struct platform platform_pa3q\s*=\s*\{(.*?)\};", loader_c, re.S)
    if not m:
        return False, "Missing M2 artifact: platform_pa3q in xnuloader/loader.c"
    body = m.group(1)
    # Must NOT copy z3q's darwin_first=28904448 / darwin_last=62458874 or z3q's unique GUID
    if "28904448" in body or "62458874" in body or "0x489c5013" in body.lower():
        return False, "SAFETY VIOLATION: platform_pa3q copied z3q darwin LBA/GUID"
    # darwin_last must be 0 (or omitted -> zero-initialized), keeping block_is_darwin() in read-only refusal mode
    m_last = re.search(r"\.darwin_last\s*=\s*([0-9xXa-fA-F]+)", body)
    if m_last and int(m_last.group(1), 0) != 0:
        return False, f"platform_pa3q has non-zero darwin_last={m_last.group(1)} without verified pa3q GPT"
    # Unverified MMIO constants must be explicitly documented/guarded
    if "unverified" not in body.lower() and "provisional" not in body.lower() and "todo" not in body.lower():
        return False, "platform_pa3q lacks explicit unverified/provisional guard comment for SM8750 MMIO/DTB fields"
    return True, "platform_pa3q refuses z3q darwin LBA/GUID and explicitly marks provisional SM8750 MMIO fields"


def f4_t2_02_build_sh_fails_cleanly_without_lld_link(ctx: RunContext) -> tuple[bool, str]:
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f4_nolld_") as ws:
        ws.copy_rel("xnuloader")
        (ws.path / "xnuloader/loader.efi").unlink(missing_ok=True)
        (ws.path / "xnuloader/loader.obj").unlink(missing_ok=True)
        fake_bin = ws.path / "fake_bin"
        fake_bin.mkdir()
        stub = fake_bin / "lld-link"
        stub.write_text("#!/bin/sh\necho 'lld-link: disabled for negative test' >&2\nexit 127\n", encoding="utf-8")
        stub.chmod(0o755)
        env = os.environ.copy()
        for var in ("PAYLOAD_BASE", "UEFI_TARGET", "DEVICE", "XL_DEVICE", "KIND"):
            env.pop(var, None)
        env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
        env["LLD_LINK"] = "/nonexistent/lld-link"
        env["LOADER_TARGET"] = "PA3Q"
        res = run_cmd(["bash", str(ws.path / "xnuloader/build.sh")], cwd=ws.path / "xnuloader", env=env)
        if res.returncode == 0 or (ws.path / "xnuloader/loader.efi").exists():
            return False, "xnuloader/build.sh succeeded or left loader.efi even when lld-link failed/missing"
    return True, f"xnuloader/build.sh failed cleanly (rc={res.returncode}) when lld-link unavailable"


def f4_t2_03_mkpayload_missing_file_fails(ctx: RunContext) -> tuple[bool, str]:
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f4_mkmiss_") as ws:
        res = run_cmd(
            [
                "python3",
                str(ctx.repo_root / "xnuloader/mkpayload.py"),
                "-o",
                str(ws.path / "out.bin"),
                f"loader.efi={ws.path}/does_not_exist.efi",
            ]
        )
        if res.returncode == 0:
            return False, "mkpayload.py unexpectedly exited 0 on missing input file"
    return True, f"mkpayload.py failed cleanly on missing input file (rc={res.returncode})"


def f4_t2_04_mkpayload_malformed_arg_and_missing_output_fail(ctx: RunContext) -> tuple[bool, str]:
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f4_mkbad_") as ws:
        r1 = run_cmd(
            [
                "python3",
                str(ctx.repo_root / "xnuloader/mkpayload.py"),
                "-o",
                str(ws.path / "out1.bin"),
                "no_equals_sign",
            ]
        )
        r2 = run_cmd(
            [
                "python3",
                str(ctx.repo_root / "xnuloader/mkpayload.py"),
                "--usb",
            ]
        )
        if r1.returncode == 0 or r2.returncode == 0:
            return False, f"mkpayload.py accepted invalid args: r1={r1.returncode}, r2={r2.returncode}"
    return True, f"mkpayload.py rejected malformed key=file arg (rc={r1.returncode}) and missing -o (rc={r2.returncode})"


def f4_t2_05_mkpayload_encodes_cmdline_physbase_checkpoint(ctx: RunContext) -> tuple[bool, str]:
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f4_mkmeta_") as ws:
        out = ws.path / "meta.bin"
        res = run_cmd(
            [
                "python3",
                str(ctx.repo_root / "xnuloader/mkpayload.py"),
                "-o",
                str(out),
                "--cmdline",
                "cpus=8 -v",
                "--physbase",
                "0x80000000",
                "--checkpoint",
                "999",
                "--usb",
            ]
        )
        if res.returncode != 0 or not out.is_file():
            return False, f"mkpayload.py failed: {res.combined}"
        ok, msg, entries = parse_xnup(out.read_bytes())
        if not ok:
            return False, msg
        if (
            entries.get("cmdline") != b"cpus=8 -v\x00"
            or entries.get("physbase") != b"80000000\x00"
            or entries.get("checkpoint") != b"999\x00"
            or entries.get("usb") != b"1\x00"
        ):
            return False, f"XNUP metadata mismatch: {entries}"
    return True, "mkpayload.py encoded cmdline, physbase, checkpoint, and usb entries accurately"


TESTS: list[TestCase] = [
    TestCase("F4_T1_01", 1, "F4", "LOADER_TARGET=PA3Q builds loader.efi under default PATH", f4_t1_01_build_pa3q_default_path_discovers_lld),
    TestCase("F4_T1_02", 1, "F4", "PA3Q loader.efi verified as PE32+ AArch64 EFI", f4_t1_02_pa3q_loader_efi_is_valid_pe32_aarch64),
    TestCase("F4_T1_03", 1, "F4", "platform_pa3q compiles -Werror & wires into platforms[]", f4_t1_03_platform_pa3q_preprocessed_and_warning_free),
    TestCase("F4_T1_04", 1, "F4", "z3q and default targets still build valid PE32+ EFI", f4_t1_04_z3q_and_default_targets_still_build),
    TestCase("F4_T1_05", 1, "F4", "mkpayload.py builds valid XNUP with PA3Q loader.efi", f4_t1_05_mkpayload_packs_pa3q_loader_efi),
    TestCase("F4_T2_01", 2, "F4", "platform_pa3q guards z3q darwin LBA/GUID & unverified MMIO", f4_t2_01_platform_pa3q_guards_z3q_darwin_and_unverified_mmio),
    TestCase("F4_T2_02", 2, "F4", "xnuloader/build.sh fails cleanly when lld-link unavailable", f4_t2_02_build_sh_fails_cleanly_without_lld_link),
    TestCase("F4_T2_03", 2, "F4", "mkpayload.py fails on nonexistent input file", f4_t2_03_mkpayload_missing_file_fails),
    TestCase("F4_T2_04", 2, "F4", "mkpayload.py rejects malformed arg & missing -o", f4_t2_04_mkpayload_malformed_arg_and_missing_output_fail),
    TestCase("F4_T2_05", 2, "F4", "mkpayload.py encodes cmdline/physbase/checkpoint/usb", f4_t2_05_mkpayload_encodes_cmdline_physbase_checkpoint),
]
