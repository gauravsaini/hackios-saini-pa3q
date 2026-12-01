#!/usr/bin/env python3
"""F9: Commit & Push to https://github.com/gauravsaini/hackios-saini."""

from __future__ import annotations

from pathlib import Path

from harness import (
    IsolatedWorkspace,
    RunContext,
    SkipTest,
    TARGET_REMOTE_URL,
    TestCase,
    git_status_porcelain,
    run_cmd,
)


def _find_target_remote(repo_root: Path) -> tuple[str | None, str | None]:
    res = run_cmd(["git", "-C", str(repo_root), "remote", "-v"])
    if res.returncode != 0:
        return None, None
    for line in res.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and "gauravsaini/hackios-saini" in parts[1].lower():
            return parts[0], parts[1]
    return None, None


def f9_t1_01_git_working_tree_clean(ctx: RunContext) -> tuple[bool, str]:
    lines = git_status_porcelain(ctx.repo_root)
    if lines:
        return False, f"git working tree is not clean ({len(lines)} dirty/untracked entries): {lines[:8]}"
    return True, "git working tree is completely clean"


def f9_t1_02_git_log_contains_pa3q_port_commits(ctx: RunContext) -> tuple[bool, str]:
    res = run_cmd(["git", "-C", str(ctx.repo_root), "log", "-n", "15", "--oneline"])
    if res.returncode != 0:
        return False, f"git log failed: {res.combined}"
    low = res.stdout.lower()
    if "pa3q" not in low and "s25 ultra" not in low and "sm-s938b" not in low:
        return False, f"recent git log contains no pa3q / S25 Ultra commit messages:\n{res.stdout}"
    return True, "git log includes pa3q / S25 Ultra port commit(s)"


def f9_t1_03_git_remote_gauravsaini_configured(ctx: RunContext) -> tuple[bool, str]:
    name, url = _find_target_remote(ctx.repo_root)
    if not name or not url:
        res = run_cmd(["git", "-C", str(ctx.repo_root), "remote", "-v"])
        return False, f"no git remote points to gauravsaini/hackios-saini; current remotes:\n{res.stdout.strip()}"
    return True, f"git remote {name!r} -> {url}"


def f9_t1_04_remote_head_matches_local_head(ctx: RunContext) -> tuple[bool, str]:
    if not ctx.verify_remote:
        raise SkipTest("Skipped by --no-verify-remote (pre-push local mode)")

    head_res = run_cmd(["git", "-C", str(ctx.repo_root), "rev-parse", "HEAD"])
    if head_res.returncode != 0:
        return False, f"git rev-parse HEAD failed: {head_res.combined}"
    local_sha = head_res.stdout.strip()

    name, url = _find_target_remote(ctx.repo_root)
    remote_target = url or f"{TARGET_REMOTE_URL}.git"
    ls_res = run_cmd(["git", "ls-remote", remote_target, "HEAD"], timeout=30)
    if ls_res.returncode != 0 or not ls_res.stdout.strip():
        return False, f"git ls-remote {remote_target} failed: {ls_res.combined}"
    remote_sha = ls_res.stdout.split()[0].strip()
    if remote_sha != local_sha:
        return False, f"remote HEAD ({remote_sha}) != local HEAD ({local_sha})"

    gh_res = run_cmd(["gh", "repo", "view", "gauravsaini/hackios-saini", "--json", "nameWithOwner,url"], timeout=20)
    if gh_res.returncode != 0:
        return False, f"gh repo view gauravsaini/hackios-saini failed: {gh_res.combined}"
    return True, f"remote gauravsaini/hackios-saini HEAD matches local HEAD ({local_sha[:12]})"


def f9_t1_05_git_fsck_passes(ctx: RunContext) -> tuple[bool, str]:
    res = run_cmd(["git", "-C", str(ctx.repo_root), "fsck", "--no-progress"], timeout=60)
    if res.returncode != 0:
        return False, f"git fsck failed (rc={res.returncode}): {res.combined}"
    return True, "git fsck --no-progress passed"


def f9_t2_01_no_large_build_or_ipsw_artifacts_tracked(ctx: RunContext) -> tuple[bool, str]:
    res = run_cmd(["git", "-C", str(ctx.repo_root), "ls-files"])
    if res.returncode != 0:
        return False, f"git ls-files failed: {res.combined}"
    bad_prefixes = ("out/", "Mu-Silicium/", "xnu-src/", "ios165/rootfs", "logs/", "work/")
    bad_exts = (".img", ".dmg", ".ipsw", ".obj")
    bad = []
    for path in res.stdout.splitlines():
        if path.startswith(bad_prefixes) or path.endswith(bad_exts):
            bad.append(path)
    if bad:
        return False, f"forbidden build/IPSW/image artifacts tracked by git: {bad[:10]}"
    return True, "git ls-files contains zero large build/IPSW/image artifacts"


def f9_t2_02_gitignore_covers_build_and_log_dirs(ctx: RunContext) -> tuple[bool, str]:
    gi = (ctx.repo_root / ".gitignore").read_text(encoding="utf-8", errors="replace")
    for pattern in ("/out/", "/logs/", "/work/", "/fw-*/"):
        if pattern not in gi:
            return False, f".gitignore missing required exclusion pattern {pattern!r}"
    return True, ".gitignore excludes /out/, /logs/, /work/, /fw-*/"


def f9_t2_03_git_rev_parse_nonexistent_ref_fails(ctx: RunContext) -> tuple[bool, str]:
    res = run_cmd(["git", "-C", str(ctx.repo_root), "rev-parse", "--verify", "refs/heads/nonexistent_pa3q_0000"])
    if res.returncode == 0:
        return False, "git rev-parse unexpectedly resolved nonexistent ref"
    return True, "git rev-parse --verify nonexistent ref failed cleanly"


def f9_t2_04_isolated_repo_unreachable_remote_fails(ctx: RunContext) -> tuple[bool, str]:
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f9_git_") as ws:
        init = run_cmd(["git", "init", "-q"], cwd=ws.path)
        if init.returncode != 0:
            return False, f"git init failed: {init.combined}"
        res = run_cmd(["git", "-C", str(ws.path), "ls-remote", "file:///nonexistent_pa3q_repo_0000.git", "HEAD"])
        if res.returncode == 0:
            return False, "git ls-remote succeeded on nonexistent remote"
    return True, f"unreachable remote check failed cleanly (rc={res.returncode})"


def f9_t2_05_head_branch_and_commit_metadata_valid(ctx: RunContext) -> tuple[bool, str]:
    br = run_cmd(["git", "-C", str(ctx.repo_root), "rev-parse", "--abbrev-ref", "HEAD"])
    if br.returncode != 0 or br.stdout.strip() == "HEAD":
        return False, f"HEAD is detached or unreadable: {br.stdout.strip()} {br.stderr}"
    meta = run_cmd(["git", "-C", str(ctx.repo_root), "log", "-1", "--format=%an|%ae|%s"])
    if meta.returncode != 0 or "|" not in meta.stdout:
        return False, f"failed to read HEAD commit metadata: {meta.combined}"
    author, email, subj = meta.stdout.strip().split("|", 2)
    if not author or not email or not subj:
        return False, f"incomplete HEAD commit metadata: {meta.stdout!r}"
    return True, f"branch={br.stdout.strip()}, HEAD={subj[:60]!r}"


TESTS: list[TestCase] = [
    TestCase("F9_T1_01", 1, "F9", "git working tree is clean", f9_t1_01_git_working_tree_clean),
    TestCase("F9_T1_02", 1, "F9", "git log includes pa3q / S25 Ultra port commits", f9_t1_02_git_log_contains_pa3q_port_commits),
    TestCase("F9_T1_03", 1, "F9", "git remote configured for gauravsaini/hackios-saini", f9_t1_03_git_remote_gauravsaini_configured),
    TestCase("F9_T1_04", 1, "F9", "remote HEAD matches local HEAD on gauravsaini/hackios-saini", f9_t1_04_remote_head_matches_local_head),
    TestCase("F9_T1_05", 1, "F9", "git fsck --no-progress passes", f9_t1_05_git_fsck_passes),
    TestCase("F9_T2_01", 2, "F9", "git ls-files free of build/IPSW/image artifacts", f9_t2_01_no_large_build_or_ipsw_artifacts_tracked),
    TestCase("F9_T2_02", 2, "F9", ".gitignore excludes out/logs/work/fw-*", f9_t2_02_gitignore_covers_build_and_log_dirs),
    TestCase("F9_T2_03", 2, "F9", "git rev-parse rejects nonexistent ref", f9_t2_03_git_rev_parse_nonexistent_ref_fails),
    TestCase("F9_T2_04", 2, "F9", "unreachable remote fails cleanly in temp git repo", f9_t2_04_isolated_repo_unreachable_remote_fails),
    TestCase("F9_T2_05", 2, "F9", "HEAD on valid branch with complete commit metadata", f9_t2_05_head_branch_and_commit_metadata_valid),
]
