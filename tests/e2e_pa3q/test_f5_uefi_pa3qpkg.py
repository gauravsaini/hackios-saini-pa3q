#!/usr/bin/env python3
"""F5: uefi/ Mu-Silicium pa3qPkg Scaffolding & pa3q.toml."""

from __future__ import annotations

import ast
from pathlib import Path
import re
import shutil
import tomllib

from harness import (
    IsolatedWorkspace,
    RunContext,
    TestCase,
    c_compile_and_run,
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


PA3Q_EPHEMERAL_MEMMAP_DEFINES = [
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
        if (
            isinstance(base, bool)
            or isinstance(size, bool)
            or not isinstance(base, int)
            or not isinstance(size, int)
            or base <= 0
            or size <= 0
        ):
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
            defines=PA3Q_EPHEMERAL_MEMMAP_DEFINES,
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
    text = memmap_c.read_text(encoding="utf-8", errors="replace")

    decls = _parse_memory_map_declarations(text)
    if len(decls) < 18:
        return False, f"expected >= 18 gMemoryDescriptor declarations in MemoryMapLib.c, got {len(decls)}"

    seen_names: set[str] = set()
    seen_bases: set[int] = set()
    forbidden_sm8250 = {0x9FC00000, 0x9FD00000, 0xF0000000}
    for name, base_expr, size_expr, _mtype in decls:
        if name in seen_names:
            return False, f"duplicate region name in MemoryMapLib.c: {name!r}"
        seen_names.add(name)

        b = normalize_hex(base_expr)
        if b is not None:
            if b == 0:
                return False, f"raw zero base for region {name!r}: {base_expr!r}"
            if b in forbidden_sm8250:
                return False, f"forbidden SM8250 base literal {hex(b)} for region {name!r}"
            if b in seen_bases:
                return False, f"duplicate numeric base {hex(b)} for region {name!r}"
            seen_bases.add(b)
        elif not re.fullmatch(r"PA3Q_[A-Z0-9_]+_BASE", base_expr):
            return False, f"unexpected symbolic base expression for {name!r}: {base_expr!r}"

        s = normalize_hex(size_expr)
        if s is not None:
            if s <= 0:
                return False, f"zero/invalid numeric size for region {name!r}: {size_expr!r}"
        elif not re.fullmatch(r"PA3Q_[A-Z0-9_]+_SIZE", size_expr):
            return False, f"unexpected symbolic size expression for {name!r}: {size_expr!r}"

    # Verify any numeric-literal entries present (including future full-numeric mode) are non-zero and non-overlapping.
    entries = _parse_memory_map_entries(text)
    for name, _base, size, _ in entries:
        if size <= 0:
            return False, f"zero/invalid length for region {name!r}: {size}"
    sorted_e = sorted(entries, key=lambda x: (x[1], x[1] + x[2]))
    for i in range(len(sorted_e) - 1):
        n1, b1, s1, _ = sorted_e[i]
        n2, b2, _s2, _ = sorted_e[i + 1]
        if b1 + s1 > b2:
            return False, f"memory map overlap: {n1} [{hex(b1)}..{hex(b1+s1)}) vs {n2} [{hex(b2)}..)"

    probe_c = """\
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include "MemoryMapLib.c"

typedef struct {
  const char *name;
  uint64_t addr;
  uint64_t len;
} Region;

static int cmp_region(const void *a, const void *b) {
  const Region *ra = (const Region *)a;
  const Region *rb = (const Region *)b;
  if (ra->addr < rb->addr) return -1;
  if (ra->addr > rb->addr) return 1;
  if (ra->len < rb->len) return -1;
  if (ra->len > rb->len) return 1;
  return 0;
}

int main(void) {
  EFI_MEMORY_REGION_DESCRIPTOR *desc = NULL;
  UINT8 count = 0;
  GetMemoryMap(&desc, &count);
  if (desc == NULL || count != EXPECTED_COUNT) {
    fprintf(stderr, "unexpected count=%u expected=%d\\n", (unsigned)count, EXPECTED_COUNT);
    return 1;
  }
  Region *regs = calloc(count, sizeof(Region));
  if (!regs) return 2;
  for (UINT8 i = 0; i < count; i++) {
    if (desc[i].Address == 0 || desc[i].Length == 0) {
      fprintf(stderr, "zero Address/Length at %s (addr=0x%llx len=0x%llx)\\n",
              desc[i].Name ? desc[i].Name : "<null>",
              (unsigned long long)desc[i].Address,
              (unsigned long long)desc[i].Length);
      free(regs);
      return 3;
    }
    if (desc[i].Address + desc[i].Length < desc[i].Address) {
      fprintf(stderr, "uint64 overflow at %s\\n", desc[i].Name ? desc[i].Name : "<null>");
      free(regs);
      return 4;
    }
    regs[i].name = desc[i].Name;
    regs[i].addr = desc[i].Address;
    regs[i].len = desc[i].Length;
  }
  qsort(regs, count, sizeof(Region), cmp_region);
  for (UINT8 i = 0; i + 1 < count; i++) {
    if (regs[i].addr + regs[i].len > regs[i + 1].addr) {
      fprintf(stderr, "overlap: %s [0x%llx..0x%llx) vs %s [0x%llx..)\\n",
              regs[i].name,
              (unsigned long long)regs[i].addr,
              (unsigned long long)(regs[i].addr + regs[i].len),
              regs[i + 1].name,
              (unsigned long long)regs[i + 1].addr);
      free(regs);
      return 5;
    }
  }
  free(regs);
  return 0;
}
"""
    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f5_t2_mem_") as ws:
        inc_dir = ws.path / "inc"
        (inc_dir / "Library").mkdir(parents=True)
        (inc_dir / "Library/MemoryMapLib.h").write_text(EDK2_SHIM_HEADER, encoding="utf-8")

        unguarded = c_syntax_check([memmap_c], include_dirs=[inc_dir], cflags=["-Wall", "-Wextra"])
        if unguarded.returncode == 0 or "UNVERIFIED SM8750 memory map" not in unguarded.combined:
            return False, f"MemoryMapLib.c failed to enforce fail-closed PA3Q_MEMMAP_VERIFIED guard: {unguarded.combined}"

        ok, comp, run_res = c_compile_and_run(
            probe_c,
            ws.path,
            include_dirs=[inc_dir, memmap_c.parent],
            defines=[*PA3Q_EPHEMERAL_MEMMAP_DEFINES, f"EXPECTED_COUNT={len(decls)}"],
            cflags=["-Werror"],
        )
        if comp.returncode != 0:
            return False, f"MemoryMapLib.c C probe compile failed: {comp.combined}"
        if not ok or run_res is None:
            return False, f"MemoryMapLib.c GetMemoryMap() probe failed: {run_res.combined if run_res else 'no run'}"

    return True, f"MemoryMapLib.c enforces guard, declares {len(decls)} valid regions, and GetMemoryMap() passes non-zero/non-overlap probe"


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


def verify_pa3q_devicebuild_prebuild(devbuild_path: Path, ws: IsolatedWorkspace) -> tuple[bool, str]:
    """Verify DeviceBuild.py PlatformPreBuild via AST and isolated python3 -B execution on all 6 inputs."""
    devbuild_txt = devbuild_path.read_text(encoding="utf-8", errors="replace")
    try:
        dev_ast = ast.parse(devbuild_txt)
    except SyntaxError as exc:
        return False, f"DeviceBuild.py syntax error: {exc}"
    prebuild_node = next(
        (n for n in ast.walk(dev_ast) if isinstance(n, ast.FunctionDef) and n.name == "PlatformPreBuild"),
        None,
    )
    if prebuild_node is None:
        return False, "DeviceBuild.py missing PlatformPreBuild method"
    prebuild_body = ast.get_source_segment(devbuild_txt, prebuild_node) or ""
    for tok in ("FD_BASE", "FD_SIZE", "FD_BLOCKS", "PakalaPkg", "Binaries", "pa3q.dtb", "raise RuntimeError"):
        if tok not in prebuild_body:
            return False, f"DeviceBuild.py missing pre-build guard for {tok!r} in PlatformPreBuild"

    iso_pkg = ws.path / "pa3qPkg_isolated"
    iso_pkg.mkdir(parents=True, exist_ok=True)
    iso_devbuild = iso_pkg / "DeviceBuild.py"
    shutil.copy2(devbuild_path, iso_devbuild)

    prebuild_probe = (
        "import importlib.util, shutil, sys, types\n"
        "from pathlib import Path\n"
        "for name in ('edk2toolext','edk2toolext.environment','edk2toolext.environment.shell_environment',\n"
        "'edk2toolext.environment.uefi_build','edk2toolext.invocables','edk2toolext.invocables.edk2_platform_build',\n"
        "'edk2toolext.invocables.edk2_pr_eval','edk2toolext.invocables.edk2_setup','edk2toolext.invocables.edk2_update',\n"
        "'edk2toolext.invocables.edk2_parse','edk2toollib','edk2toollib.utility_functions'):\n"
        "  sys.modules[name] = types.ModuleType(name)\n"
        "sys.modules['edk2toolext.environment.uefi_build'].UefiBuilder = type('UefiBuilder', (), {'__init__': lambda self: None})\n"
        "sys.modules['edk2toolext.invocables.edk2_platform_build'].BuildSettingsManager = type('BuildSettingsManager', (), {})\n"
        "sys.modules['edk2toolext.invocables.edk2_pr_eval'].PrEvalSettingsManager = type('PrEvalSettingsManager', (), {})\n"
        "sys.modules['edk2toolext.invocables.edk2_setup'].SetupSettingsManager = type('SetupSettingsManager', (), {})\n"
        "sys.modules['edk2toolext.invocables.edk2_setup'].RequiredSubmodule = lambda *a, **k: None\n"
        "sys.modules['edk2toolext.invocables.edk2_update'].UpdateSettingsManager = type('UpdateSettingsManager', (), {})\n"
        "sys.modules['edk2toolext.invocables.edk2_parse'].ParseSettingsManager = type('ParseSettingsManager', (), {})\n"
        "sys.modules['edk2toollib.utility_functions'].RunCmd = lambda *a, **k: 0\n"
        "spec = importlib.util.spec_from_file_location('devbuild_mod', sys.argv[1])\n"
        "mod = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(mod)\n"
        "root = Path(sys.argv[2])\n"
        "class _Env:\n"
        "  def __init__(self, d): self._d = d\n"
        "  def GetValue(self, k): return self._d.get(k, '')\n"
        "def _make_full(r):\n"
        "  shutil.rmtree(r, ignore_errors=True)\n"
        "  (r / 'Silicon/Qualcomm/PakalaPkg').mkdir(parents=True)\n"
        "  (r / 'Binaries/pa3q').mkdir(parents=True)\n"
        "  (r / 'Resources/DTBs').mkdir(parents=True)\n"
        "  (r / 'Resources/DTBs/pa3q.dtb').write_bytes(b'dtb')\n"
        "  return {'FD_BASE': '0xA0000000', 'FD_SIZE': '0x300000', 'FD_BLOCKS': '0x300'}\n"
        "pb = mod.PlatformBuilder()\n"
        "# 1. All 6 missing\n"
        "r0 = root / 'pb_empty'\n"
        "r0.mkdir(parents=True, exist_ok=True)\n"
        "mod.CommonPlatform.WorkspaceRoot = str(r0)\n"
        "pb.env = _Env({})\n"
        "try:\n"
        "  pb.PlatformPreBuild()\n"
        "  raise SystemExit('PlatformPreBuild did not fail on empty root/env')\n"
        "except RuntimeError as exc:\n"
        "  msg = str(exc)\n"
        "  for req in ('PakalaPkg', 'Binaries/pa3q', 'pa3q.dtb', 'FD_BASE', 'FD_SIZE', 'FD_BLOCKS'):\n"
        "    assert req in msg, f'missing {req} in {msg}'\n"
        "# 2. Each of the 6 missing individually while the other 5 are present\n"
        "cases = [\n"
        "  ('PakalaPkg', lambda r, e: shutil.rmtree(r / 'Silicon/Qualcomm/PakalaPkg')),\n"
        "  ('Binaries/pa3q', lambda r, e: shutil.rmtree(r / 'Binaries/pa3q')),\n"
        "  ('pa3q.dtb', lambda r, e: (r / 'Resources/DTBs/pa3q.dtb').unlink()),\n"
        "  ('FD_BASE', lambda r, e: e.pop('FD_BASE')),\n"
        "  ('FD_SIZE', lambda r, e: e.pop('FD_SIZE')),\n"
        "  ('FD_BLOCKS', lambda r, e: e.pop('FD_BLOCKS')),\n"
        "]\n"
        "for label, mut in cases:\n"
        "  rcase = root / f'pb_case_{label.replace(\"/\", \"_\")}'\n"
        "  env_d = _make_full(rcase)\n"
        "  mut(rcase, env_d)\n"
        "  mod.CommonPlatform.WorkspaceRoot = str(rcase)\n"
        "  pb.env = _Env(env_d)\n"
        "  try:\n"
        "    pb.PlatformPreBuild()\n"
        "    raise SystemExit(f'PlatformPreBuild passed despite missing {label}')\n"
        "  except RuntimeError as exc:\n"
        "    assert label in str(exc), f'missing {label!r} in error: {exc}'\n"
        "# 3. All 6 present -> passes\n"
        "rfull = root / 'pb_full'\n"
        "env_full = _make_full(rfull)\n"
        "mod.CommonPlatform.WorkspaceRoot = str(rfull)\n"
        "pb.env = _Env(env_full)\n"
        "assert pb.PlatformPreBuild() == 0\n"
    )
    pb_res = run_cmd(["python3", "-B", "-c", prebuild_probe, str(iso_devbuild), str(ws.path)], cwd=ws.path)
    if pb_res.returncode != 0:
        return False, f"DeviceBuild.py PlatformPreBuild isolated check failed: {pb_res.combined}"
    return True, "DeviceBuild.py PlatformPreBuild AST and 6 individual missing-input checks passed"


def f5_t2_03_pa3q_toml_matches_pa3q_conf_fd_bounds(ctx: RunContext) -> tuple[bool, str]:
    pkg = _pa3q_pkg_dir(ctx.repo_root)
    toml_path = ctx.repo_root / "uefi/files/Resources/Configs/pa3q.toml"
    conf_path = ctx.repo_root / "common/devices/pa3q.conf"
    memmap_c = pkg / "Library/MemoryMapLib/MemoryMapLib.c"
    configmap_c = pkg / "Library/ConfigurationMapLib/ConfigurationMapLib.c"
    fdf_path = pkg / "pa3q.fdf"
    devbuild_path = pkg / "DeviceBuild.py"
    for p in (toml_path, conf_path, memmap_c, configmap_c, fdf_path, devbuild_path):
        if not p.is_file():
            return False, f"Missing artifact: {p}"

    raw_toml = toml_path.read_text(encoding="utf-8")
    try:
        data = tomllib.loads(raw_toml)
    except tomllib.TOMLDecodeError as exc:
        return False, f"pa3q.toml invalid TOML: {exc}"

    active_lines = [ln.strip().lower() for ln in raw_toml.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    for forbidden in ("0x9fc00000", "0x9fd00000", "0xf0000000"):
        if any(forbidden in ln for ln in active_lines):
            return False, f"pa3q.toml contains active SM8250/redwood literal {forbidden}"

    res, env_vars = source_device_conf(ctx.repo_root, "pa3q")
    if res.returncode != 0:
        return False, f"load_device pa3q failed: {res.combined}"
    raw_fd_base = env_vars.get("FD_BASE", "").strip()
    raw_fd_size = env_vars.get("FD_SIZE", "").strip()
    if bool(raw_fd_base) != bool(raw_fd_size):
        return False, f"pa3q.conf has partial FD definition: FD_BASE={raw_fd_base!r}, FD_SIZE={raw_fd_size!r}"

    memmap_text = memmap_c.read_text(encoding="utf-8", errors="replace")
    decls = _parse_memory_map_declarations(memmap_text)
    fd_decls = [d for d in decls if d[0] == "UEFI FD"]
    if len(fd_decls) != 1:
        return False, f"MemoryMapLib.c expected single 'UEFI FD' declaration, found {fd_decls}"
    _fd_name, mem_fd_base_expr, mem_fd_size_expr, _mem_fd_type = fd_decls[0]

    fdf_text = fdf_path.read_text(encoding="utf-8", errors="replace")
    cfgmap_text = configmap_c.read_text(encoding="utf-8", errors="replace")
    forbidden_sm8250 = {0x9FC00000, 0x9FD00000, 0xF0000000}

    with IsolatedWorkspace(ctx.repo_root, prefix="e2e_f5_t2_03_") as ws:
        inc_dir = ws.path / "inc"
        (inc_dir / "Library").mkdir(parents=True)
        (inc_dir / "Library/MemoryMapLib.h").write_text(EDK2_SHIM_HEADER, encoding="utf-8")
        (inc_dir / "Library/ConfigurationMapLib.h").write_text("", encoding="utf-8")

        ok_dev, msg_dev = verify_pa3q_devicebuild_prebuild(devbuild_path, ws)
        if not ok_dev:
            return False, msg_dev

        if raw_fd_base and raw_fd_size:
            fd_base = normalize_hex(raw_fd_base)
            fd_size = normalize_hex(raw_fd_size)
            if fd_base is None or fd_size is None or fd_base <= 0 or fd_size <= 0:
                return False, f"pa3q.conf invalid FD_BASE/FD_SIZE: FD_BASE={raw_fd_base!r}, FD_SIZE={raw_fd_size!r}"
            if fd_base in forbidden_sm8250:
                return False, f"pa3q.conf uses forbidden SM8250 FD_BASE={fd_base:#x}"
            if "uefi_fd" not in data:
                return False, "pa3q.conf defines FD_BASE/FD_SIZE but pa3q.toml omits [uefi_fd]"
            t_base = data["uefi_fd"].get("base")
            t_size = data["uefi_fd"].get("size")
            if (
                isinstance(t_base, bool)
                or isinstance(t_size, bool)
                or not isinstance(t_base, int)
                or not isinstance(t_size, int)
                or t_base <= 0
                or t_size <= 0
            ):
                return False, f"pa3q.toml [uefi_fd] invalid base/size: {data['uefi_fd']}"
            if t_base != fd_base or t_size != fd_size:
                return False, f"FD mismatch: pa3q.conf=({fd_base:#x},{fd_size:#x}) vs pa3q.toml=({t_base:#x},{t_size:#x})"
            mem_b = normalize_hex(mem_fd_base_expr)
            mem_s = normalize_hex(mem_fd_size_expr)
            numeric_ok = mem_b == fd_base and mem_s == fd_size
            symbolic_ok = (
                "#ifndef PA3Q_MEMMAP_VERIFIED" in memmap_text
                and mem_fd_base_expr == "PA3Q_FD_BASE"
                and mem_fd_size_expr == "PA3Q_FD_SIZE"
            )
            if not (numeric_ok or symbolic_ok):
                return False, f"MemoryMapLib.c 'UEFI FD' ({mem_fd_base_expr}, {mem_fd_size_expr}) does not match ({fd_base:#x}, {fd_size:#x})"
            for macro in ("$(FD_BASE)", "$(FD_SIZE)", "$(FD_BLOCKS)"):
                if macro not in fdf_text:
                    return False, f"pa3q.fdf missing parameterized FD macro {macro}"
            if "#ifndef PA3Q_CONFIGMAP_VERIFIED" in cfgmap_text:
                unguarded_cfg = c_syntax_check([configmap_c], include_dirs=[inc_dir], cflags=["-Wall", "-Wextra"])
                if unguarded_cfg.returncode == 0 or "UNVERIFIED SM8750 configuration map" not in unguarded_cfg.combined:
                    return False, f"ConfigurationMapLib.c failed PA3Q_CONFIGMAP_VERIFIED guard: {unguarded_cfg.combined}"
            return True, f"pa3q.toml [uefi_fd], pa3q.conf, MemoryMapLib.c, ConfigurationMapLib.c, pa3q.fdf, and DeviceBuild.py agree on FD_BASE={fd_base:#x}, FD_SIZE={fd_size:#x}"

        # pa3q.conf intentionally leaves FD_BASE/FD_SIZE empty as unverified.
        if "uefi_fd" in data:
            t_base = data["uefi_fd"].get("base")
            t_size = data["uefi_fd"].get("size")
            if (
                isinstance(t_base, bool)
                or isinstance(t_size, bool)
                or not isinstance(t_base, int)
                or not isinstance(t_size, int)
                or t_base <= 0
                or t_size <= 0
            ):
                return False, f"pa3q.toml [uefi_fd] invalid base/size: {data['uefi_fd']}"
            if t_base in forbidden_sm8250:
                return False, f"pa3q.toml [uefi_fd] uses forbidden SM8250 base: {t_base:#x}"
            entries = _parse_memory_map_entries(memmap_text)
            if not any(n == "UEFI FD" and b == t_base and s == t_size for n, b, s, _m in entries):
                return False, f"pa3q.toml [uefi_fd] ({t_base:#x}, {t_size:#x}) not matched by MemoryMapLib.c 'UEFI FD'"
            for macro in ("$(FD_BASE)", "$(FD_SIZE)", "$(FD_BLOCKS)"):
                if macro not in fdf_text:
                    return False, f"pa3q.fdf missing parameterized FD macro {macro}"
            if "#ifndef PA3Q_CONFIGMAP_VERIFIED" in cfgmap_text:
                unguarded_cfg = c_syntax_check([configmap_c], include_dirs=[inc_dir], cflags=["-Wall", "-Wextra"])
                if unguarded_cfg.returncode == 0 or "UNVERIFIED SM8750 configuration map" not in unguarded_cfg.combined:
                    return False, f"ConfigurationMapLib.c failed PA3Q_CONFIGMAP_VERIFIED guard: {unguarded_cfg.combined}"
            return True, f"pa3q.toml [uefi_fd] ({t_base:#x}, {t_size:#x}) matches MemoryMapLib.c, pa3q.fdf, DeviceBuild.py & ConfigurationMapLib.c (pa3q.conf empty)"

        # Guarded unverified state across pa3q.toml, pa3q.conf, MemoryMapLib.c, ConfigurationMapLib.c, pa3q.fdf, and DeviceBuild.py.
        if "#[uefi_fd]" not in raw_toml or "UNVERIFIED" not in raw_toml or "uefiplat.cfg" not in raw_toml:
            return False, "pa3q.toml omits [uefi_fd] without #[uefi_fd] / UNVERIFIED / uefiplat.cfg boundary markers"
        if "#ifndef PA3Q_MEMMAP_VERIFIED" not in memmap_text or mem_fd_base_expr != "PA3Q_FD_BASE" or mem_fd_size_expr != "PA3Q_FD_SIZE":
            return False, f"MemoryMapLib.c must guard unverified 'UEFI FD' symbolically as (PA3Q_FD_BASE, PA3Q_FD_SIZE), got ({mem_fd_base_expr!r}, {mem_fd_size_expr!r})"
        unguarded_mem = c_syntax_check([memmap_c], include_dirs=[inc_dir], cflags=["-Wall", "-Wextra"])
        if unguarded_mem.returncode == 0 or "UNVERIFIED SM8750 memory map" not in unguarded_mem.combined:
            return False, f"MemoryMapLib.c failed PA3Q_MEMMAP_VERIFIED guard: {unguarded_mem.combined}"
        if "#ifndef PA3Q_CONFIGMAP_VERIFIED" not in cfgmap_text:
            return False, "ConfigurationMapLib.c missing #ifndef PA3Q_CONFIGMAP_VERIFIED guard"
        unguarded_cfg = c_syntax_check([configmap_c], include_dirs=[inc_dir], cflags=["-Wall", "-Wextra"])
        if unguarded_cfg.returncode == 0 or "UNVERIFIED SM8750 configuration map" not in unguarded_cfg.combined:
            return False, f"ConfigurationMapLib.c failed PA3Q_CONFIGMAP_VERIFIED guard: {unguarded_cfg.combined}"
        for macro in ("$(FD_BASE)", "$(FD_SIZE)", "$(FD_BLOCKS)"):
            if macro not in fdf_text:
                return False, f"pa3q.fdf missing parameterized FD macro {macro}"
    return True, "pa3q.toml #[uefi_fd], pa3q.conf, MemoryMapLib.c, ConfigurationMapLib.c, pa3q.fdf, and DeviceBuild.py consistently guard unverified SM8750 FD bounds"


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
