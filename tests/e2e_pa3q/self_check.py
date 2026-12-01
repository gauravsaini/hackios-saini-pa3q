#!/usr/bin/env python3
"""Self-check verifier for the hackios-saini (pa3q) E2E test suite."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import py_compile
import shutil

from harness import (
    IsolatedWorkspace,
    REPO_ROOT,
    TestCase,
    adb_disconnected_env,
    git_status_porcelain,
    resolve_pa3q_adb_serial,
    run_cmd,
)


REQUIRED_FEATURES = [f"F{i}" for i in range(1, 10)]


def _feature_tokens(feature_str: str) -> set[str]:
    return {tok.strip() for tok in feature_str.replace(",", "+").split("+") if tok.strip()}


def run_self_check(all_tests: list[TestCase], suite_dir: Path | None = None) -> tuple[bool, list[str]]:
    suite_dir = suite_dir or Path(__file__).resolve().parent
    messages: list[str] = []
    ok = True

    def record(passed: bool, label: str, detail: str) -> None:
        nonlocal ok
        tag = "PASS" if passed else "FAIL"
        messages.append(f"[{tag}] {label}: {detail}")
        if not passed:
            ok = False

    # 1. Total & per-tier thresholds
    tier_counts = Counter(tc.tier for tc in all_tests)
    total = len(all_tests)
    record(total >= 104, "total_count", f"{total} tests (minimum >= 104)")
    record(tier_counts[1] >= 45, "tier1_count", f"{tier_counts[1]} (minimum >= 45)")
    record(tier_counts[2] >= 45, "tier2_count", f"{tier_counts[2]} (minimum >= 45)")
    record(tier_counts[3] >= 9, "tier3_count", f"{tier_counts[3]} (minimum >= 9)")
    record(tier_counts[4] >= 5, "tier4_count", f"{tier_counts[4]} (minimum >= 5)")
    record(tier_counts[5] >= 8, "tier5_count", f"{tier_counts[5]} (minimum >= 8)")

    # 2. Per-feature coverage thresholds
    missing_f = []
    for feat in REQUIRED_FEATURES:
        t1 = sum(1 for tc in all_tests if tc.tier == 1 and feat in _feature_tokens(tc.feature))
        t2 = sum(1 for tc in all_tests if tc.tier == 2 and feat in _feature_tokens(tc.feature))
        t34 = sum(1 for tc in all_tests if tc.tier in (3, 4) and feat in _feature_tokens(tc.feature))
        if t1 < 5 or t2 < 5 or t34 < 1:
            missing_f.append(f"{feat}(T1={t1},T2={t2},T3/4={t34})")
    record(len(missing_f) == 0, "feature_matrix", "all F1..F9 >=5 T1, >=5 T2, >=1 T3/T4" if not missing_f else f"under-covered: {missing_f}")

    # 3. Unique IDs & callable verification
    ids = [tc.id for tc in all_tests]
    dups = [tid for tid, cnt in Counter(ids).items() if cnt > 1]
    record(len(dups) == 0, "unique_ids", f"{len(ids)} unique IDs" if not dups else f"duplicates: {dups}")
    non_call = [tc.id for tc in all_tests if not callable(tc.fn)]
    record(len(non_call) == 0, "callables", "all test functions callable" if not non_call else f"non-callable: {non_call}")

    # 4. Syntax check all .py files in suite_dir
    py_files = sorted(suite_dir.glob("*.py"))
    syntax_errs = []
    for pf in py_files:
        try:
            py_compile.compile(str(pf), doraise=True)
        except py_compile.PyCompileError as exc:
            syntax_errs.append(f"{pf.name}: {exc.msg}")
    record(len(syntax_errs) == 0, "py_compile", f"compiled {len(py_files)} files cleanly" if not syntax_errs else "; ".join(syntax_errs))

    # 5. IsolatedWorkspace temp-dir isolation & cleanup + git invariance
    git_before = git_status_porcelain(REPO_ROOT)
    ws_path: Path | None = None
    with IsolatedWorkspace(REPO_ROOT, prefix="e2e_selfchk_") as ws:
        ws_path = ws.path
        ws.copy_rel("common/lib.sh")
        (ws.path / "probe.txt").write_text("temp", encoding="utf-8")
        exists_inside = (ws.path / "common/lib.sh").is_file()
    cleaned = ws_path is not None and not ws_path.exists()
    git_after = git_status_porcelain(REPO_ROOT)
    record(exists_inside and cleaned and git_before == git_after, "temp_isolation", "IsolatedWorkspace created, isolated, cleaned up, and left git status unchanged")

    # 6. Real negative ADB probe (ANDROID_SERIAL=NONEXISTENT_PA3Q_0000) without harming live ADB
    adb_bin = shutil.which("adb")
    if not adb_bin:
        record(False, "adb_binary", "adb not found in PATH")
    else:
        live_serial, _ = resolve_pa3q_adb_serial(adb_bin=adb_bin, timeout=8)
        state_cmd = [adb_bin, "-s", live_serial, "get-state"] if live_serial else [adb_bin, "get-state"]
        was_live = run_cmd(state_cmd, timeout=8).stdout.strip() == "device"
        neg = run_cmd([adb_bin, "get-state"], env=adb_disconnected_env(), timeout=8)
        still_live = (run_cmd(state_cmd, timeout=8).stdout.strip() == "device") if was_live else True
        record(
            neg.returncode != 0 and still_live,
            "adb_negative_probe",
            f"ANDROID_SERIAL=NONEXISTENT_PA3Q_0000 exited {neg.returncode}; live_session_preserved={still_live}",
        )

    return ok, messages
