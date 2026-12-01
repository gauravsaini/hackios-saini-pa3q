#!/usr/bin/env python3
"""F8: Reproducible Verification, Missing-Input Docs & APFS Tests."""

from __future__ import annotations

from pathlib import Path
import re

from harness import (
    IsolatedWorkspace,
    RunContext,
    TestCase,
    git_status_porcelain,
    is_clean_baseline_status,
    run_cmd,
)


def f8_t1_01_apfs_run_tests_sh_passes(ctx: RunContext) -> tuple[bool, str]:
    script = ctx.repo_root / "tools/apfs/run-tests.sh"
    if not script.is_file():
        return False, f"Missing {script}"
    res = run_cmd(["bash", str(script)], cwd=ctx.repo_root, timeout=60)
    if res.returncode != 0:
        return False, f"tools/apfs/run-tests.sh failed (rc={res.returncode}): {res.combined}"
    if "119 field offsets" not in res.stdout or "stream_fetch: 9 cases, 0 failed" not in res.stdout:
        return False, f"run-tests.sh missing expected step 1/1c pass lines: {res.stdout}"
    return True, "tools/apfs/run-tests.sh exited 0 (Steps 1, 1b, 1c passed cleanly)"


def f8_t1_02_apfs_test_sparse_passes(ctx: RunContext) -> tuple[bool, str]:
    res = run_cmd(["python3", str(ctx.repo_root / "tools/apfs/test_sparse.py")], cwd=ctx.repo_root)
    if res.returncode != 0:
        return False, f"test_sparse.py failed (rc={res.returncode}): {res.combined}"
    if "0 failed" not in res.stdout:
        return False, f"unexpected test_sparse.py output: {res.stdout}"
    return True, res.stdout.strip()


def f8_t1_03_docs_pa3q_documents_missing_inputs(ctx: RunContext) -> tuple[bool, str]:
    doc = ctx.repo_root / "docs/PA3Q.md"
    if not doc.is_file():
        return False, f"Missing artifact: {doc}"
    low = doc.read_text(encoding="utf-8", errors="replace").lower()
    required = ["iphoneos16.5.sdk", "7z", "mu-silicium", "ios165", "pa3q.dtb", "xbl", "uefi_a"]
    missing = [r for r in required if r not in low]
    if missing:
        return False, f"docs/PA3Q.md missing exact missing-input documentation: {missing}"
    return True, "docs/PA3Q.md explicitly documents all missing host/vendor inputs"


def f8_t1_04_timeline_md_present_with_dated_entries(ctx: RunContext) -> tuple[bool, str]:
    tl = ctx.repo_root / "TIMELINE.md"
    if not tl.is_file():
        return False, f"Missing M4/protocol artifact: {tl}"
    text = tl.read_text(encoding="utf-8", errors="replace")
    headers = re.findall(r"^## UPDATED ON\s*:\s*\d{4}-\d{2}-\d{2}", text, re.M)
    if not headers:
        return False, "TIMELINE.md lacks '## UPDATED ON : YYYY-MM-DD' entry headers"
    if "pa3q" not in text.lower() and "s25 ultra" not in text.lower():
        return False, "TIMELINE.md does not record pa3q / S25 Ultra port entries"
    return True, f"TIMELINE.md present with {len(headers)} dated entry header(s)"


def f8_t1_05_git_status_invariant_outside_e2e(ctx: RunContext) -> tuple[bool, str]:
    before = git_status_porcelain(ctx.repo_root)
    run_cmd(["python3", str(ctx.repo_root / "tools/apfs/test_sparse.py")], cwd=ctx.repo_root)
    after = git_status_porcelain(ctx.repo_root)
    if before != after:
        return False, f"repo status mutated during test execution: before={before} after={after}"
    clean, bad = is_clean_baseline_status(after)
    if not clean:
        return False, f"unexpected dirty tracked/untracked files outside tests/e2e_pa3q/: {bad}"
    return True, "git status --porcelain clean and invariant"


def f8_t2_01_apfs_dmg_info_corrupt_fails_nonzero(ctx: RunContext) -> tuple[bool, str]:
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f8_dmg_") as ws:
        bad_dmg = ws.path / "corrupt.dmg"
        bad_dmg.write_bytes(b"NOT_A_VALID_UDIF_DMG" * 32)
        r1 = run_cmd(["python3", str(ctx.repo_root / "tools/apfs/dmg.py"), "info", str(ws.path / "missing.dmg")])
        r2 = run_cmd(["python3", str(ctx.repo_root / "tools/apfs/dmg.py"), "info", str(bad_dmg)])
        if r1.returncode == 0 or r2.returncode == 0:
            return False, f"dmg.py info failed to reject missing/corrupt DMG: r1={r1.returncode}, r2={r2.returncode}"
    return True, "tools/apfs/dmg.py info exited non-zero for both missing and corrupt DMGs"


def f8_t2_02_apfs_test_format_detects_corrupted_offset(ctx: RunContext) -> tuple[bool, str]:
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f8_fmt_") as ws:
        bad_fmt = ws.path / "fmt.txt"
        bad_fmt.write_text("apfs_obj_phys.o_cksum 4 8\n", encoding="utf-8")
        res = run_cmd(["python3", str(ctx.repo_root / "tools/apfs/test_format.py"), str(bad_fmt)])
        if res.returncode == 0:
            return False, "test_format.py failed to catch corrupted struct offset"
    return True, f"tools/apfs/test_format.py rejected corrupted struct offset (rc={res.returncode})"


def f8_t2_03_apfs_run_tests_explicitly_reports_skipped_image_steps(ctx: RunContext) -> tuple[bool, str]:
    res = run_cmd(
        ["bash", str(ctx.repo_root / "tools/apfs/run-tests.sh"), "/nonexistent/pa3q_image_0000.apfs"],
        cwd=ctx.repo_root,
        timeout=60,
    )
    if res.returncode != 0:
        return False, f"tools/apfs/run-tests.sh failed (rc={res.returncode}): {res.combined}"
    if "skipped:" not in res.stdout or not re.search(r"(?:3[^\n]*skipped:|skipped:[^\n]*apfs image)", res.stdout, re.I):
        return False, f"run-tests.sh did not explicitly report skipped Steps 3-7: {res.stdout}"
    return True, "tools/apfs/run-tests.sh exited 0 and explicitly reported skipped Steps 3-7 when APFS image is absent"


def f8_t2_04_timeline_entries_respect_30_line_limit(ctx: RunContext) -> tuple[bool, str]:
    tl = ctx.repo_root / "TIMELINE.md"
    if not tl.is_file():
        return False, f"Missing M4/protocol artifact: {tl}"
    text = tl.read_text(encoding="utf-8", errors="replace")
    chunks = re.split(r"(?=^## UPDATED ON\s*:)", text, flags=re.M)
    entries = [c.strip() for c in chunks if c.strip().startswith("## UPDATED ON")]
    if not entries:
        return False, "TIMELINE.md has no dated entries"
    over = [len(e.splitlines()) for e in entries if len(e.splitlines()) > 30]
    if over:
        return False, f"TIMELINE.md entry exceeds 30-line limit: {over}"
    return True, f"all {len(entries)} TIMELINE.md entries comply with <= 30 lines rule"


def f8_t2_05_docs_pa3q_no_false_sdk_build_claim(ctx: RunContext) -> tuple[bool, str]:
    doc = ctx.repo_root / "docs/PA3Q.md"
    if not doc.is_file():
        return False, f"Missing artifact: {doc}"
    low = doc.read_text(encoding="utf-8", errors="replace").lower()
    false_claims = [
        "kernel built successfully on this host",
        "xnu booted on s25 ultra",
        "flashed boot_a on s25 ultra",
    ]
    found = [c for c in false_claims if c in low]
    if found:
        return False, f"docs/PA3Q.md makes false build/boot claim: {found}"
    if "missing" not in low and "blocked" not in low:
        return False, "docs/PA3Q.md does not clearly state the missing-input / blocked boundary"
    return True, "docs/PA3Q.md accurately reports build/device boundaries without false claims"


TESTS: list[TestCase] = [
    TestCase("F8_T1_01", 1, "F8", "tools/apfs/run-tests.sh runs cleanly and exits 0", f8_t1_01_apfs_run_tests_sh_passes),
    TestCase("F8_T1_02", 1, "F8", "tools/apfs/test_sparse.py passes 9/9", f8_t1_02_apfs_test_sparse_passes),
    TestCase("F8_T1_03", 1, "F8", "docs/PA3Q.md documents exact missing inputs", f8_t1_03_docs_pa3q_documents_missing_inputs),
    TestCase("F8_T1_04", 1, "F8", "TIMELINE.md exists with valid dated entries", f8_t1_04_timeline_md_present_with_dated_entries),
    TestCase("F8_T1_05", 1, "F8", "git status --porcelain stays clean and invariant", f8_t1_05_git_status_invariant_outside_e2e),
    TestCase("F8_T2_01", 2, "F8", "dmg.py info rejects missing and corrupt DMGs", f8_t2_01_apfs_dmg_info_corrupt_fails_nonzero),
    TestCase("F8_T2_02", 2, "F8", "test_format.py catches corrupted struct offset", f8_t2_02_apfs_test_format_detects_corrupted_offset),
    TestCase("F8_T2_03", 2, "F8", "run-tests.sh explicitly reports skipped image steps", f8_t2_03_apfs_run_tests_explicitly_reports_skipped_image_steps),
    TestCase("F8_T2_04", 2, "F8", "TIMELINE.md entries comply with <= 30 line protocol", f8_t2_04_timeline_entries_respect_30_line_limit),
    TestCase("F8_T2_05", 2, "F8", "docs/PA3Q.md makes zero false kernel-build/boot claims", f8_t2_05_docs_pa3q_no_false_sdk_build_claim),
]
