# Project Timeline — hackios-saini (Samsung Galaxy S25 Ultra / `pa3q`)

## UPDATED ON : 2026-12-01

### feat (2026-12-01) — Samsung Galaxy S25 Ultra (`pa3q` / `SM-S938B`) M1–M3 port

1. **Port Scope**: Added live ADB capture/probe (`tools/android/pa3q-{inspect.sh,probe.c}`), `pa3q` profile (`common/devices/pa3q.{conf,platform.c}`), `xnuloader` `LOADER_TARGET_PA3Q` + `lld@21` discovery, Mu-Silicium `pa3qPkg` + `pa3q.toml` fail-closed scaffolding, A/B-safe `mkxnuimg.py`/`xl`/`darwin-write.py`, and XNU `pa3q` platform/UFS/FB gating.
2. **Tests**: `pa3q-inspect.sh` + `/data/local/tmp` probe PASS on `SM-S938B`; `LOADER_TARGET=PA3Q` builds `loader.efi`; `./xnu-build.sh --check` cleanly reports 8 missing external SDK/toolchain inputs.
3. **Files changed**: `docs/PA3Q.md`, `common/*`, `xnuloader/*`, `uefi/*`, `mkxnuimg.py`, `xl`, `tools/darwin-write.py`, `tools/android/pa3q-*`, `xnu/*`, `xnu-build.sh`.

## UPDATED ON : 2026-12-01

### fix (2026-12-01) — M4-T1 APFS OpenSSL/zbitmap build, .gitignore, docs & E2E Tier 1

1. **M4-T1 Fixes**: Added portable OpenSSL discovery + `apfs_zbitmap.c` + `-lcrypto` to `tools/apfs/{run-tests.sh,build-tool.sh}`; whitelisted `!/tests/` and `!/TIMELINE.md` and ignored `pa3q` local blobs in `.gitignore`; reconciled `F5_T1_02`, `F5_T1_03`, and `F6_T1_01` in `tests/e2e_pa3q/` without weakening M1–M3 guards; updated `docs/PA3Q.md` & `_template.conf`.
2. **Tests** (before → after): APFS `run-tests.sh` fail → PASS (0 warnings); E2E `--tier 1 --verify-remote` 36/45 → 45/45; `--self-check` 105/105 PASS.
3. **Files changed**: `tools/apfs/{run-tests.sh,build-tool.sh}`, `tests/e2e_pa3q/{test_f5_uefi_pa3qpkg.py,test_f6_packaging_safety.py}`, `.gitignore`, `common/devices/_template.conf`, `docs/PA3Q.md`, `TIMELINE.md`.

## UPDATED ON : 2026-12-01

### fix (2026-12-01) — M4-T2 E2E Tier 2 F5–F7 reconciliation & hardening

1. **M4-T2 Fixes**: Reconciled `F5_T2_01`/`F5_T2_03` with guarded SM8750 `MemoryMapLib.c`/`pa3q.toml`/`pa3q.fdf`/`DeviceBuild.py` contracts (C `GetMemoryMap()` non-zero/non-overlap probe + `F5_T1_02` bool guard + shared `PA3Q_EPHEMERAL_MEMMAP_DEFINES`), and hardened `F6_T2_01..03/05` & `F7_T2_03/05` env isolation and diagnostic assertions.
2. **Tests** (before → after): E2E `--tier 2 --verify-remote` 43/45 → 45/45; `--tier 1,2 --verify-remote` 88/90 → 90/90; `--self-check` 105/105 PASS.
3. **Files changed**: `tests/e2e_pa3q/{test_f5_uefi_pa3qpkg.py,test_f6_packaging_safety.py,test_f7_xnu_gating.py}`, `TIMELINE.md`.

## UPDATED ON : 2026-12-01

### fix (2026-12-01) — M4-T3 E2E Tier 3 pairwise reconciliation & hardening

1. **M4-T3 Fixes**: Reconciled `T3_04` with guarded SM8750 `pa3q.toml`/`MemoryMapLib.c`/`ConfigurationMapLib.c`/`pa3q.fdf`/`DeviceBuild.py`/`xnuloader` contracts (dynamic `/base:` parse, `#error` checks, compiled `GetMemoryMap()` non-overlap probe); replaced `T3_05` SM8250 fallbacks with synthetic `0xA0000000`/`0x300000`/`0xB0000000`, env isolation, and `xl`/`darwin-write.py` safety checks; hardened `T3_01` & `T3_06`–`T3_10`.
2. **Tests** (before → after): E2E `--tier 3 --verify-remote` 9/10 → 10/10; `--tier 1,2,3 --verify-remote` 99/100 → 100/100; `--self-check` 105/105 PASS.
3. **Files changed**: `tests/e2e_pa3q/test_t3_pairwise.py`, `TIMELINE.md`.

## UPDATED ON : 2026-12-01

### fix (2026-12-01) — M4-T4 E2E Tier 4 scenarios, PA3Q.md §5/§7 & 105/105 release gate

1. **M4-T4 Fixes**: Reconciled `T4_02` with guarded SM8750 `pa3q.toml`/`pa3qPkg` contracts (synthetic `0xA0000000`/`0x300000`/`0xB0000000`, `MemoryMapLib.c`/`ConfigurationMapLib.c` `#error` checks, env isolation); fixed `T4_04` false-reason `mkxnuimg.py` payload pass + added FD size mismatch, `pa3q-inspect.sh` disconnected & `lld-link` checks; hardened `T4_01`, `T4_03` (`y2q`/`redwood`, dual-target `xnuloader`, `xl` A/B & `darwin-write.py` `sda38` refusal), `T4_05`, and `docs/PA3Q.md` §5/§7.
2. **Tests** (before → after): E2E `--tier 4 --verify-remote` 4/5 (1 error) → 5/5; full `--verify-remote` 104/105 → 105/105 (`failed=0, errors=0, skipped=0`); `--self-check` 105/105 PASS.
3. **Files changed**: `tests/e2e_pa3q/test_t4_scenarios.py`, `docs/PA3Q.md`, `TIMELINE.md`.

## UPDATED ON : 2026-12-01

### fix (2026-12-01) — M4-T4 Iter 2 false-pass hardening in `test_t4_scenarios.py`

1. **Hardening Fixes**: Scoped `T4_02` `DeviceBuild.py` check to `PlatformPreBuild` AST/body + added isolated stubbed runtime `PlatformPreBuild()` check; popped `LLD_LINK` and unlinked stale `loader.efi`/`loader.obj` before `T4_02` build and each `T4_03` target (`PA3Q`, `z3q`, default), asserting `b"pa3q" not in` non-`PA3Q` outputs; cleared `PA3Q_OUT_DIR`/`OUT_DIR` in `T4_01`.
2. **Tests**: 5/5 isolated mutation probes caught (`gutted`/`dead-strings` `PlatformPreBuild`, no-op linker, stale `pa3q` bytes); `--self-check` 105 PASS; pre-commit `--no-verify-remote` 101/101 non-git checks PASS (3 git-clean checks gated on commit/push).
3. **Files changed**: `tests/e2e_pa3q/test_t4_scenarios.py`, `TIMELINE.md`.

## UPDATED ON : 2026-12-01

### fix (2026-12-01) — M5 Galaxy S25 (`pa3q`) macOS/ADB/Android-17 fixes & E2E verification

1. **M5 Fixes**: Updated `tools/android/build.sh` to resolve `ld.lld` / Homebrew `lld@21` (`--ld-path`); updated `common/setup.sh` to use `find_lld_link` from `common/lib.sh` and refine `theos` output; enhanced `tools/android/pa3q-inspect.sh` (`ro.build.version.oneui`, `ro.product.cpu.pagesize.max`, `no_bionic_page_size_macro`, `getconf PAGESIZE`, Knox `pm --user 0`); updated `tests/e2e_pa3q/` to target `-s <serial>` explicitly and verify `f2fs-resize` + `logcat -d -b crash`.
2. **Tests** (before → after): `tools/android/build.sh` fail → PASS (`f2fs-resize` runs rc=2 usage on `SM-S938B`, 0 crashes); `common/setup.sh` `lld-link` false negative → PASS; E2E `--self-check` 105 → 108 PASS; `--verify-remote` 108/108 PASS (`tools/apfs/run-tests.sh` PASS).
3. **Files changed**: `tools/android/{build.sh,pa3q-inspect.sh}`, `common/setup.sh`, `tests/e2e_pa3q/{harness.py,self_check.py,test_f1_adb_capture.py,test_f2_adb_probe.py,test_f3_profile_build.py,test_t3_pairwise.py,test_t4_scenarios.py}`, `docs/PA3Q.md`, `TIMELINE.md`.

## UPDATED ON : 2026-12-01

### fix (2026-12-01) — M4-T5 Phase-2 Tier-5 hardening & mkxnuimg.py symmetric conflict fix

1. **Bug & Isolation Fixes**: Made `mkxnuimg.py` `--device`/`DEVICE`/`XL_DEVICE` vs `UEFI_TARGET` conflict guard symmetric across all targets; fixed duplicate `(or z3q sda38)` wording in `tools/darwin-write.py`; added `python3 -B` to `tests/e2e_pa3q/run.sh` and removed repo `pa3qPkg/__pycache__`.
2. **Tier 1–4 Hardening & Tier 5**: Hardened `F1`–`F7`, `T3_04` (full `[base, base+size)` interval overlap + isolated `PlatformPreBuild`), `T4_02` (6 individual `PlatformPreBuild` checks), stale `loader.{efi,obj}`/env pops, and XNU `ufs_write`/`ufs_native`/`panelInit`/`redwood.patch` checks; added `test_t5_adversarial.py` (`T5_01..T5_10`).
3. **Tests** (before → after): E2E 108/108 (T1–T4) → 118/118 (T1–T5, `failed=0, errors=0, skipped=0`); `--self-check` 118 PASS.
4. **Files changed**: `mkxnuimg.py`, `tools/darwin-write.py`, `tests/e2e_pa3q/*`, `docs/PA3Q.md`, `TIMELINE.md`.

## UPDATED ON : 2026-12-01

### fix (2026-12-01) — M5 Iter 2 `xl` multi-device `-s`, fail-fast `LD_LLD`/`LLD_LINK`, `-o`/`OUT` & `--no-pager`

1. **M5 Iter 2 Fixes**: Added `resolve_adb_serial`/`adb_cmd` to `xl` so all `adb` calls pass `-s <serial>` (respecting `ANDROID_SERIAL`, matching `pa3q`/`SM_S938B` or target `DEVICE` when multiple ADB devices are attached, returning `absent` when unmatched); made `LD_LLD`/`LLD_LINK` invalid overrides fail fast in `tools/android/build.sh` and `common/lib.sh`; added `-o`/`OUT` + unknown-flag rejection to `tools/android/build.sh`; switched `common/setup.sh` `git log -1` to `git --no-pager log -1`; added `F2_T2_06`, `F3_T2_06`, `F6_T2_06` E2E tests.
2. **Tests** (before → after): `xl state` multi-device `absent` → `android` (`absent` when unmatched); E2E `--self-check` 118 → 121 PASS; `--verify-remote` 121/121 PASS (`tools/apfs/run-tests.sh`, `tools/android/build.sh`, `common/setup.sh`, `pa3q-inspect.sh` PASS, 0 logcat crashes).
3. **Files changed**: `xl`, `tools/android/build.sh`, `common/{lib.sh,setup.sh}`, `tests/e2e_pa3q/{test_f2_adb_probe.py,test_f3_profile_build.py,test_f6_packaging_safety.py}`, `docs/PA3Q.md`, `TIMELINE.md`.

## UPDATED ON : 2026-12-01

### fix (2026-12-01) — M4-T5 Iter 2 `xnuloader`/`mkxnuimg.py` & Tier-5 adversarial hardening

1. **Remediation Fixes**: Synced `main` with `origin/main` (`af7f0fa8`); updated `xnuloader/build.sh` to fail fast on non-executable `LLD_LINK`; hardened `mkxnuimg.py` to reject `FD_BASE`/`FD_SIZE`/`PAYLOAD_BASE <= 0` and empty `--device ""`.
2. **Tier-5 Hardening**: Strengthened `T5_02` (both `run_kernel()` `gic_dist==0` `return 0;` blocks) & `T5_05` (`"needs a loader built for it"`, absent `loader.efi`, invalid `LLD_LINK`); added `T5_11` (`mkxnuimg.py` `<=0` & `--device ""`), `T5_12` (`xl` multi-device `adb -s`), `T5_13` (`LD_LLD`/`LLD_LINK` fail-fast & `-o` isolation).
3. **Tests** (before → after): E2E `--self-check` 121 → 124 PASS; `--verify-remote` 115/118 (at `fc7ca826`) → 124/124 PASS (`failed=0, errors=0, skipped=0`, `repo_polluted=False`).
4. **Files changed**: `xnuloader/build.sh`, `mkxnuimg.py`, `tests/e2e_pa3q/test_t5_adversarial.py`, `docs/PA3Q.md`, `TIMELINE.md`.
