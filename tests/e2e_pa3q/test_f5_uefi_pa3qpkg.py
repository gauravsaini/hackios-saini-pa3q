#!/usr/bin/env python3
"""F5: uefi/ Mu-Silicium pa3qPkg Scaffolding & pa3q.toml."""

from __future__ import annotations

from pathlib import Path
import re
import tomllib

from harness import (
    IsolatedWorkspace,
    RunContext,
    TestCase,
    c_syntax_check,
    normalize_hex,
    run_cmd,
    source_device_conf,
)


EDK2_SHIM_HEADER = """\
#pragma once
#include <stdint.h>
#define STATIC static
#define VOID void
#define OUT
#define UINT8 uint8_t
#define UINT32 uint32_t
#define UINT64 uint64_t
#define ARRAY_SIZE(a) (sizeof(a) / sizeof((a)[0]))
typedef enum { AddMem, AddDev, NoHob, HobOnlyNoCacheSetting, MaxHob } EFI_HOB_OPTION;
typedef enum { SYS_MEM, MEM_RES, MMAP_IO } EFI_RESOURCE_TYPE;
typedef enum { SYS_MEM_CAP, UNCACHEABLE, INITIALIZED } EFI_RESOURCE_ATTRIBUTE;
typedef enum { Reserv, BsData, RtData, Conv, MmIO } EFI_MEMORY_TYPE;
typedef enum { WRITE_BACK, WRITE_BACK_XN, WRITE_THROUGH_XN, UNCACHED_UNBUFFERED_XN, NS_DEVICE } ARM_MEMORY_ATTRIBUTE;
typedef struct {
  const char *Name;
  uint64_t Address;
  uint64_t Length;
  EFI_HOB_OPTION HobOption;
  EFI_RESOURCE_TYPE ResourceType;
  EFI_RESOURCE_ATTRIBUTE ResourceAttribute;
  EFI_MEMORY_TYPE MemoryType;
  ARM_MEMORY_ATTRIBUTE ArmAttribute;
} EFI_MEMORY_REGION_DESCRIPTOR;
"""


def _pa3q_pkg_dir(repo_root: Path) -> Path:
    return repo_root / "uefi/files/Platforms/Samsung/pa3qPkg"


def _parse_memory_map_entries(memmap_text: str) -> list[tuple[str, int, int, str]]:
    """Extract (name, base, size, mem_type) tuples from MemoryMapLib.c."""
    pattern = re.compile(
        r'\{\s*"([^"]+)"\s*,\s*(0x[0-9a-fA-F]+|\d+)\s*,\s*(0x[0-9a-fA-F]+|\d+)\s*,\s*'
        r'[^,]+\s*,\s*[^,]+\s*,\s*[^,]+\s*,\s*([A-Za-z0-9_]+)\s*,'
    )
    entries = []
    for m in pattern.finditer(memmap_text):
        entries.append((m.group(1), int(m.group(2), 0), int(m.group(3), 0), m.group(4)))
    return entries


def _parse_memory_map_declarations(memmap_text: str) -> list[tuple[str, str, str, str]]:
    """Extract (name, base_expr, size_expr, mem_type) declarations from MemoryMapLib.c (supports symbolic macros)."""
    pattern = re.compile(
        r'\{\s*"([^"]+)"\s*,\s*([^,]+?)\s*,\s*([^,]+?)\s*,\s*'
        r'[^,]+\s*,\s*[^,]+\s*,\s*[^,]+\s*,\s*([A-Za-z0-9_]+)\s*,'
    )
    return [
        (m.group(1), m.group(2).strip(), m.group(3).strip(), m.group(4).strip())
        for m in pattern.finditer(memmap_text)
    ]


def f5_t1_01_pa3qpkg_layout_complete(ctx: RunContext) -> tuple[bool, str]:
    pkg = _pa3q_pkg_dir(ctx.repo_root)
    if not pkg.is_dir():
        return False, f"Missing M2 artifact: {pkg}"
    required = [
        "pa3q.dsc",
        "pa3q.fdf",
        "pa3q.dec",
        "DeviceBuild.py",
        "Include/APRIORI.inc",
        "Include/DXE.inc",
        "Include/RAW.inc",
        "Library/MemoryMapLib/MemoryMapLib.c",
        "Library/MemoryMapLib/MemoryMapLib.inf",
        "Library/ConfigurationMapLib/ConfigurationMapLib.c",
        "Library/ConfigurationMapLib/ConfigurationMapLib.inf",
    ]
    missing = [rel for rel in required if not (pkg / rel).is_file()]
    if missing:
        return False, f"pa3qPkg missing required EDK2/Mu-Silicium files: {missing}"
    return True, f"pa3qPkg contains all {len(required)} required Mu-Silicium files"


def f5_t1_02_pa3q_toml_parses_with_required_sections(ctx: RunContext) -> tuple[bool, str]:
    toml_path = ctx.repo_root / "uefi/files/Resources/Configs/pa3q.toml"
    if not toml_path.is_file():
        return False, f"Missing M2 artifact: {toml_path}"
    raw_text = toml_path.read_text(encoding="utf-8")
    try:
        data = tomllib.loads(raw_text)
    except tomllib.TOMLDecodeError as exc:
        return False, f"pa3q.toml invalid TOML: {exc}"
    for sec in ("boot_shim", "boot_image_kernel", "boot_image"):
        if sec not in data:
            return False, f"pa3q.toml missing [{sec}] section"
    if data["boot_image_kernel"].get("append_dtb") is not True:
        return False, f"unexpected [boot_image_kernel].append_dtb: {data['boot_image_kernel']}"
    if data["boot_image"].get("header_version") not in (1, 2):
        return False, f"unexpected [boot_image].header_version: {data['boot_image']}"
    active_lines = [ln.strip().lower() for ln in raw_text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    for forbidden in ("0x9fc00000", "0x9fd00000", "0xf0000000"):
        if any(forbidden in ln for ln in active_lines):
            return False, f"pa3q.toml contains active SM8250/redwood assignment {forbidden}"
    if "uefi_fd" in data:
        base = data["uefi_fd"].get("base")
        size = data["uefi_fd"].get("size")
        if not isinstance(base, int) or not isinstance(size, int) or base <= 0 or size <= 0:
            return False, f"pa3q.toml [uefi_fd] invalid base/size: {data['uefi_fd']}"
        if base in (0x9FC00000, 0x9FD00000, 0xF0000000):
            return False, f"pa3q.toml [uefi_fd] uses forbidden SM8250/redwood base: {hex(base)}"
        return True, f"pa3q.toml parsed cleanly (uefi_fd base={hex(base)}, size={hex(size)})"
    if "#[uefi_fd]" not in raw_text or "UNVERIFIED" not in raw_text or "uefiplat.cfg" not in raw_text:
        return False, "pa3q.toml omits [uefi_fd] without documented #[uefi_fd] / UNVERIFIED / uefiplat.cfg boundary"
    return True, "pa3q.toml parsed cleanly with active boot sections and explicit #[uefi_fd] UNVERIFIED boundary"


def f5_t1_03_memorymaplib_compiles_and_reserves_sm8750_windows(ctx: RunContext) -> tuple[bool, str]:
    memmap_c = _pa3q_pkg_dir(ctx.repo_root) / "Library/MemoryMapLib/MemoryMapLib.c"
    if not memmap_c.is_file():
        return False, f"Missing M2 artifact: {memmap_c}"
    text = memmap_c.read_text(encoding="utf-8", errors="replace")

    ephemeral_defines = [
        "PA3Q_MEMMAP_VERIFIED=1",
        "PA3Q_GUNYAH_HYP_SIZE=0x1000",
        "PA3Q_XBL_DTLOG_SIZE=0x1000",
        "PA3Q_AOP_IMG_SIZE=0x1000",
        "PA3Q_AOP_CMDDB_SIZE=0x1000",
        "PA3Q_AOP_TME_SIZE=0x1000",
        "PA3Q_SMEM_SIZE=0x1000",
        "PA3Q_TUIVM_DUMP_SIZE=0x1000",
        "PA3Q_TUIVM_SIZE=0x1000",
        "PA3Q_FD_BASE=0xA0000000",
        "PA3Q_FD_SIZE=0x1000",
        "PA3Q_PAYLOAD_BASE=0xB0000000",
        "PA3Q_PAYLOAD_SIZE=0x1000",
        "PA3Q_IMEM_SIZE=0x1000",
        "PA3Q_UFSHC_SIZE=0x1000",
        "PA3Q_EUD_SIZE=0x1000",
        "PA3Q_SSUSB_SIZE=0x1000",
        "PA3Q_MDSS_SIZE=0x1000",
        "PA3Q_GIC_SIZE=0x1000",
        "PA3Q_SPMI_SIZE=0x1000",
        "PA3Q_TLMM_SIZE=0x1000",
        "PA3Q_SMMU_SIZE=0x1000",
        "PA3Q_TIMER_SIZE=0x1000",
    ]

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f5_mem_") as ws:
        inc_dir = ws.path / "inc"
        (inc_dir / "Library").mkdir(parents=True)
        (inc_dir / "Library/MemoryMapLib.h").write_text(EDK2_SHIM_HEADER, encoding="utf-8")

        unguarded = c_syntax_check([memmap_c], include_dirs=[inc_dir], cflags=["-Wall", "-Wextra"])
        if unguarded.returncode == 0 or "UNVERIFIED SM8750 memory map" not in unguarded.combined:
            return False, f"MemoryMapLib.c failed to enforce fail-closed PA3Q_MEMMAP_VERIFIED guard: {unguarded.combined}"

        syn = c_syntax_check(
            [memmap_c],
            include_dirs=[inc_dir],
            defines=ephemeral_defines,
            cflags=["-Wall", "-Wextra", "-Werror"],
        )
        if syn.returncode != 0:
            return False, f"MemoryMapLib.c syntax check failed with PA3Q_MEMMAP_VERIFIED: {syn.combined}"

    decls = _parse_memory_map_declarations(text)
    if not decls:
        return False, "failed to parse any gMemoryDescriptor declarations in MemoryMapLib.c"

    by_base: dict[int, list[tuple[str, str, str]]] = {}
    for name, base_expr, size_expr, mtype in decls:
        b = normalize_hex(base_expr)
        if b is not None:
            by_base.setdefault(b, []).append((name, size_expr, mtype))

    for req_addr, label in (
        (0x80000000, "gunyah_hyp_region@80000000"),
        (0x81C80000, "aop_tme_uefi_merged_region@81c80000"),
        (0x81D00000, "smem_region@81d00000"),
        (0xF3800000, "trust_ui_vm_region@f3800000"),
    ):
        matches = by_base.get(req_addr, [])
        if not any(
            mtype == "Reserv" and size_expr.startswith("PA3Q_") and size_expr.endswith("_SIZE")
            for _name, size_expr, mtype in matches
        ):
            return False, f"MemoryMapLib.c does not declare {label} ({hex(req_addr)}) as Reserv with symbolic PA3Q_*_SIZE (found={matches})"
    return True, f"MemoryMapLib.c enforces PA3Q_MEMMAP_VERIFIED, compiles cleanly ({len(decls)} declarations), and reserves SM8750 windows"


def f5_t1_04_pa3q_dsc_declares_1440x3120_and_aarch64(ctx: RunContext) -> tuple[bool, str]:
    dsc = _pa3q_pkg_dir(ctx.repo_root) / "pa3q.dsc"
    if not dsc.is_file():
        return False, f"Missing M2 artifact: {dsc}"
    text = dsc.read_text(encoding="utf-8", errors="replace")
    checks = [
        ("PLATFORM_NAME" in text and "pa3q" in text, "PLATFORM_NAME = pa3q"),
        ("AARCH64" in text, "SUPPORTED_ARCHITECTURES = AARCH64"),
        ("pa3qPkg/pa3q.fdf" in text, "FLASH_DEFINITION = pa3qPkg/pa3q.fdf"),
        ("PcdFrameBufferWidth|1440" in text, "PcdFrameBufferWidth|1440"),
        ("PcdFrameBufferHeight|3120" in text, "PcdFrameBufferHeight|3120"),
        ("pa3qPkg/Library/MemoryMapLib/MemoryMapLib.inf" in text, "pa3qPkg MemoryMapLib"),
    ]
    failed = [label for ok, label in checks if not ok]
    if failed:
        return False, f"pa3q.dsc missing required declarations: {failed}"
    return True, "pa3q.dsc declares AARCH64, 1440x3120 framebuffer, and pa3qPkg libraries"


def f5_t1_05_uefi_docs_document_pa3q_and_missing_inputs(ctx: RunContext) -> tuple[bool, str]:
    pkg = _pa3q_pkg_dir(ctx.repo_root)
    if not pkg.is_dir():
        return False, f"Missing M2 artifact: {pkg}"
    readme = ctx.repo_root / "uefi/README.md"
    if not readme.is_file():
        return False, "Missing uefi/README.md"
    text = readme.read_text(encoding="utf-8", errors="replace").lower()
    if "pa3q" not in text:
        return False, "uefi/README.md does not mention pa3q port"
    if not any(status in text for status in ("missing", "unverified", "blocked")):
        return False, "uefi/README.md does not document missing/unverified/blocked input status for pa3q"
    missing_tokens = [tok for tok in ("pa3q.dtb", "xbl", "uefi_a") if tok not in text]
    if missing_tokens:
        return False, f"uefi/README.md missing pa3q missing-input boundary note(s): {missing_tokens}"
    return True, "uefi/README.md documents pa3q and missing xbl_a/uefi_a/pa3q.dtb inputs"


def f5_t2_01_memorymaplib_nonzero_and_nonoverlapping(ctx: RunContext) -> tuple[bool, str]:
    memmap_c = _pa3q_pkg_dir(ctx.repo_root) / "Library/MemoryMapLib/MemoryMapLib.c"
    if not memmap_c.is_file():
        return False, f"Missing M2 artifact: {memmap_c}"
    entries = _parse_memory_map_entries(memmap_c.read_text(encoding="utf-8", errors="replace"))
    if not entries:
        return False, "no gMemoryDescriptor entries parsed"
    for name, base, size, _ in entries:
        if size <= 0:
            return False, f"zero/invalid length for region {name!r}: {size}"
    sorted_e = sorted(entries, key=lambda x: (x[1], x[1] + x[2]))
    for i in range(len(sorted_e) - 1):
        n1, b1, s1, _ = sorted_e[i]
        n2, b2, _s2, _ = sorted_e[i + 1]
        if b1 + s1 > b2:
            return False, f"memory map overlap: {n1} [{hex(b1)}..{hex(b1+s1)}) vs {n2} [{hex(b2)}..)"
    return True, f"all {len(entries)} MemoryMapLib regions have non-zero size and zero overlaps"


def f5_t2_02_pa3qpkg_free_of_stray_z3q_identifiers(ctx: RunContext) -> tuple[bool, str]:
    pkg = _pa3q_pkg_dir(ctx.repo_root)
    if not pkg.is_dir():
        return False, f"Missing M2 artifact: {pkg}"
    for fname in ("pa3q.dsc", "pa3q.fdf", "pa3q.dec", "DeviceBuild.py"):
        fpath = pkg / fname
        if not fpath.is_file():
            return False, f"Missing {fpath}"
        txt = fpath.read_text(encoding="utf-8", errors="replace")
        for stray in ("z3qPkg", "z3q.fdf", 'RetailModel|"z3q"', "3200"):
            if stray in txt:
                return False, f"{fname} contains stray z3q value {stray!r}"
    return True, "pa3qPkg descriptors contain zero stray z3qPkg/z3q.fdf/3200 leftovers"


def f5_t2_03_pa3q_toml_matches_pa3q_conf_fd_bounds(ctx: RunContext) -> tuple[bool, str]:
    toml_path = ctx.repo_root / "uefi/files/Resources/Configs/pa3q.toml"
    conf_path = ctx.repo_root / "common/devices/pa3q.conf"
    memmap_c = _pa3q_pkg_dir(ctx.repo_root) / "Library/MemoryMapLib/MemoryMapLib.c"
    if not toml_path.is_file() or not conf_path.is_file():
        return False, f"Missing artifact(s): toml={toml_path.is_file()}, conf={conf_path.is_file()}"
    data = tomllib.loads(toml_path.read_text(encoding="utf-8"))
    res, env_vars = source_device_conf(ctx.repo_root, "pa3q")
    if res.returncode != 0:
        return False, f"load_device pa3q failed: {res.combined}"
    fd_base = normalize_hex(env_vars.get("FD_BASE", ""))
    fd_size = normalize_hex(env_vars.get("FD_SIZE", ""))
    if fd_base is not None and fd_size is not None:
        if fd_base != data["uefi_fd"]["base"] or fd_size != data["uefi_fd"]["size"]:
            return (
                False,
                f"FD mismatch: pa3q.conf=({fd_base:#x},{fd_size:#x}) vs pa3q.toml=({data['uefi_fd']['base']:#x},{data['uefi_fd']['size']:#x})",
            )
        return True, f"pa3q.toml [uefi_fd] matches pa3q.conf FD_BASE={fd_base:#x}, FD_SIZE={fd_size:#x}"
    # If pa3q.conf intentionally leaves FD_BASE/FD_SIZE empty as unverified, verify pa3q.toml matches MemoryMapLib.c
    if not memmap_c.is_file():
        return False, f"Missing {memmap_c}"
    entries = _parse_memory_map_entries(memmap_c.read_text(encoding="utf-8", errors="replace"))
    t_base, t_size = data["uefi_fd"]["base"], data["uefi_fd"]["size"]
    if not any(b == t_base and s == t_size for _n, b, s, _m in entries):
        return False, f"pa3q.toml [uefi_fd] ({t_base:#x}, {t_size:#x}) not matched in MemoryMapLib.c"
    return True, f"pa3q.toml [uefi_fd] ({t_base:#x}, {t_size:#x}) matches MemoryMapLib.c (pa3q.conf unverified empty)"


def f5_t2_04_uefi_apply_refuses_existing_musilicium(ctx: RunContext) -> tuple[bool, str]:
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f5_apply_") as ws:
        ws.copy_rel("uefi")
        (ws.path / "Mu-Silicium").mkdir()
        res = run_cmd(["bash", str(ws.path / "uefi/apply.sh")], cwd=ws.path / "uefi")
        if res.returncode == 0:
            return False, "uefi/apply.sh exited 0 when ../Mu-Silicium already exists"
        if "already exists" not in res.combined:
            return False, f"unexpected error output: {res.combined}"
    return True, "uefi/apply.sh safely refused overwrite when ../Mu-Silicium already existed"


def f5_t2_05_no_z3q_binary_substitution_for_pa3q(ctx: RunContext) -> tuple[bool, str]:
    pkg = _pa3q_pkg_dir(ctx.repo_root)
    if not pkg.is_dir():
        return False, f"Missing M2 artifact: {pkg}"
    # Ensure no prebuilt z3q/redwood DTB or FD is masquerading as pa3q.dtb or Binaries/pa3q
    pa3q_dtb = ctx.repo_root / "uefi/files/Resources/DTBs/pa3q.dtb"
    z3q_dtb = ctx.repo_root / "uefi/files/Resources/DTBs/z3q.dtb"
    if pa3q_dtb.is_file() and z3q_dtb.is_file() and pa3q_dtb.read_bytes() == z3q_dtb.read_bytes():
        return False, "pa3q.dtb is an identical copy of z3q.dtb"
    pa3q_bins = ctx.repo_root / "uefi/files/Binaries/pa3q"
    if pa3q_bins.is_dir() and any(pa3q_bins.rglob("*.bin")):
        return False, "unexpected unverified Binaries/pa3q/*.bin committed in repo"
    return True, "no z3q/redwood binary substitution present for missing pa3q DTB/UEFI blobs"


TESTS: list[TestCase] = [
    TestCase("F5_T1_01", 1, "F5", "pa3qPkg directory contains required EDK2/Mu-Silicium files", f5_t1_01_pa3qpkg_layout_complete),
    TestCase("F5_T1_02", 1, "F5", "pa3q.toml parses cleanly with all required sections", f5_t1_02_pa3q_toml_parses_with_required_sections),
    TestCase("F5_T1_03", 1, "F5", "MemoryMapLib.c syntax-checks & reserves SM8750 windows", f5_t1_03_memorymaplib_compiles_and_reserves_sm8750_windows),
    TestCase("F5_T1_04", 1, "F5", "pa3q.dsc declares AARCH64 and 1440x3120 framebuffer", f5_t1_04_pa3q_dsc_declares_1440x3120_and_aarch64),
    TestCase("F5_T1_05", 1, "F5", "uefi/README.md documents pa3q and missing xbl_a/uefi_a/dtb", f5_t1_05_uefi_docs_document_pa3q_and_missing_inputs),
    TestCase("F5_T2_01", 2, "F5", "MemoryMapLib.c regions non-zero and pairwise non-overlapping", f5_t2_01_memorymaplib_nonzero_and_nonoverlapping),
    TestCase("F5_T2_02", 2, "F5", "pa3qPkg descriptors free of stray z3qPkg/z3q.fdf/3200", f5_t2_02_pa3qpkg_free_of_stray_z3q_identifiers),
    TestCase("F5_T2_03", 2, "F5", "pa3q.toml [uefi_fd] matches pa3q.conf FD_BASE/FD_SIZE", f5_t2_03_pa3q_toml_matches_pa3q_conf_fd_bounds),
    TestCase("F5_T2_04", 2, "F5", "uefi/apply.sh refuses overwrite when Mu-Silicium exists", f5_t2_04_uefi_apply_refuses_existing_musilicium),
    TestCase("F5_T2_05", 2, "F5", "no z3q/redwood binary substitution for missing pa3q blobs", f5_t2_05_no_z3q_binary_substitution_for_pa3q),
]
