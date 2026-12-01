#!/usr/bin/env python3
"""Single entry-point opaque-box E2E test runner for hackios-saini (pa3q)."""

from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys
import time

SUITE_DIR = Path(__file__).resolve().parent
if str(SUITE_DIR) not in sys.path:
    sys.path.insert(0, str(SUITE_DIR))

from harness import REPO_ROOT, RunContext, SkipTest, TestCase, git_status_porcelain
from self_check import run_self_check
import test_f1_adb_capture
import test_f2_adb_probe
import test_f3_profile_build
import test_f4_xnuloader
import test_f5_uefi_pa3qpkg
import test_f6_packaging_safety
import test_f7_xnu_gating
import test_f8_verification_apfs
import test_f9_git_github
import test_t3_pairwise
import test_t4_scenarios
import test_t5_adversarial


ALL_TESTS: list[TestCase] = [
    *test_f1_adb_capture.TESTS,
    *test_f2_adb_probe.TESTS,
    *test_f3_profile_build.TESTS,
    *test_f4_xnuloader.TESTS,
    *test_f5_uefi_pa3qpkg.TESTS,
    *test_f6_packaging_safety.TESTS,
    *test_f7_xnu_gating.TESTS,
    *test_f8_verification_apfs.TESTS,
    *test_f9_git_github.TESTS,
    *test_t3_pairwise.TESTS,
    *test_t4_scenarios.TESTS,
    *test_t5_adversarial.TESTS,
]


def _feature_tokens(feature_str: str) -> set[str]:
    return {tok.strip().upper() for tok in feature_str.replace(",", "+").split("+") if tok.strip()}


def _parse_tiers(raw: list[str] | None) -> set[int]:
    if not raw:
        return {1, 2, 3, 4, 5}
    tiers: set[int] = set()
    for item in raw:
        for tok in item.split(","):
            t = tok.strip().lower()
            if t == "all":
                return {1, 2, 3, 4, 5}
            if t in ("1", "2", "3", "4", "5"):
                tiers.add(int(t))
            else:
                raise ValueError(f"Invalid --tier value: {tok!r} (expected 1,2,3,4,5,all)")
    return tiers


def _parse_features(raw: list[str] | None) -> set[str]:
    valid = {f"F{i}" for i in range(1, 10)}
    if not raw:
        return valid
    feats: set[str] = set()
    for item in raw:
        for tok in item.split(","):
            f = tok.strip().upper()
            if f not in valid:
                raise ValueError(f"Invalid --feature value: {tok!r} (expected F1..F9)")
            feats.add(f)
    return feats


def build_arg_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="Opaque-box E2E test suite for HackiOS/XNU S25 Ultra (pa3q) port."
    )
    ap.add_argument(
        "--tier",
        action="append",
        help="Filter by tier {1,2,3,4,5,all}; repeatable or comma-separated (default: all)",
    )
    ap.add_argument(
        "--feature",
        action="append",
        help="Filter by feature {F1..F9}; repeatable or comma-separated (default: all)",
    )
    ap.add_argument(
        "--self-check",
        action="store_true",
        help="Validate suite inventory thresholds (>=104), syntax, isolation, and negative ADB probe",
    )
    ap.add_argument(
        "--verify-remote",
        dest="verify_remote",
        action="store_true",
        default=True,
        help="Verify remote gauravsaini/hackios-saini HEAD matches local HEAD (default: on)",
    )
    ap.add_argument(
        "--no-verify-remote",
        dest="verify_remote",
        action="store_false",
        help="Flag remote-SHA check as skipped for pre-push local checks without masking other failures",
    )
    ap.add_argument(
        "--json-report",
        type=Path,
        default=None,
        help="Write structured JSON report to PATH",
    )
    ap.add_argument(
        "--list",
        action="store_true",
        help="List all matching test cases and exit",
    )
    ap.add_argument(
        "--fail-fast",
        action="store_true",
        help="Stop immediately on the first FAIL or ERROR",
    )
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_arg_parser()
    args = ap.parse_args(argv)

    try:
        tiers = _parse_tiers(args.tier)
        features = _parse_features(args.feature)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.self_check:
        ok, msgs = run_self_check(ALL_TESTS, SUITE_DIR)
        for m in msgs:
            print(m)
        if args.json_report:
            args.json_report.parent.mkdir(parents=True, exist_ok=True)
            args.json_report.write_text(
                json.dumps(
                    {
                        "mode": "self-check",
                        "passed": ok,
                        "total_tests": len(ALL_TESTS),
                        "checks": msgs,
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        print(f"SELF-CHECK: {'PASS' if ok else 'FAIL'} ({len(ALL_TESTS)} tests registered)")
        return 0 if ok else 1

    selected = [
        tc
        for tc in ALL_TESTS
        if tc.tier in tiers and bool(_feature_tokens(tc.feature) & features)
    ]

    if args.list:
        for tc in selected:
            print(f"{tc.id:10s} | T{tc.tier} | {tc.feature:18s} | {tc.name}")
        print(f"Total listed: {len(selected)}")
        return 0

    if not selected:
        print("error: no tests matched the requested --tier / --feature filters", file=sys.stderr)
        return 2

    ctx = RunContext(repo_root=REPO_ROOT, verify_remote=args.verify_remote)
    git_before = git_status_porcelain(REPO_ROOT)
    suite_start = time.monotonic()

    results: list[dict[str, object]] = []
    counts = Counter()

    for tc in selected:
        t0 = time.monotonic()
        try:
            passed, detail = tc.fn(ctx)
            status = "PASS" if passed else "FAIL"
        except SkipTest as exc:
            status = "SKIPPED"
            detail = str(exc)
        except AssertionError as exc:
            status = "FAIL"
            detail = str(exc) or "assertion failed"
        except Exception as exc:  # noqa: BLE001
            status = "ERROR"
            detail = f"{type(exc).__name__}: {exc}"
        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 2)
        counts[status] += 1
        results.append(
            {
                "id": tc.id,
                "tier": tc.tier,
                "feature": tc.feature,
                "name": tc.name,
                "status": status,
                "detail": detail,
                "elapsed_ms": elapsed_ms,
            }
        )
        print(f"[{status:7s}] {tc.id:10s} (T{tc.tier} {tc.feature}): {tc.name} -- {detail}")
        if args.fail_fast and status in ("FAIL", "ERROR"):
            break

    total_ms = round((time.monotonic() - suite_start) * 1000.0, 2)
    git_after = git_status_porcelain(REPO_ROOT)
    repo_polluted = git_before != git_after

    passed_n = counts["PASS"]
    failed_n = counts["FAIL"]
    errors_n = counts["ERROR"]
    skipped_n = counts["SKIPPED"]

    per_tier = {}
    for t in sorted({tc.tier for tc in selected}):
        sub = [r for r in results if r["tier"] == t]
        per_tier[f"T{t}"] = dict(Counter(str(r["status"]) for r in sub))

    summary = {
        "mode": "full" if args.verify_remote else "no-verify-remote",
        "verify_remote": args.verify_remote,
        "remote_verify_skipped": (not args.verify_remote) and skipped_n > 0,
        "selected": len(selected),
        "executed": len(results),
        "passed": passed_n,
        "failed": failed_n,
        "errors": errors_n,
        "skipped": skipped_n,
        "repo_polluted": repo_polluted,
        "elapsed_ms": total_ms,
        "per_tier": per_tier,
        "results": results,
    }

    if args.json_report:
        args.json_report.parent.mkdir(parents=True, exist_ok=True)
        args.json_report.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    print("-" * 72)
    print(
        f"SUMMARY: total={len(results)} passed={passed_n} failed={failed_n} "
        f"errors={errors_n} skipped={skipped_n} verify_remote={args.verify_remote} "
        f"elapsed={total_ms:.0f}ms"
    )
    if repo_polluted:
        print(f"ERROR: git status changed during E2E run! before={git_before} after={git_after}", file=sys.stderr)
        return 1

    if failed_n > 0 or errors_n > 0:
        return 1
    if args.verify_remote and skipped_n > 0:
        print("ERROR: unallowed skipped tests in --verify-remote mode", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
