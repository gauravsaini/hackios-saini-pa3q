#!/usr/bin/env python3
"""Shared opaque-box test harness helpers for hackios-saini (pa3q) E2E suite."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import time
from typing import Any, Callable, Iterable


REPO_ROOT = Path(__file__).resolve().parents[2]
DISCONNECTED_SERIAL = "NONEXISTENT_PA3Q_0000"
LLD21_BIN = Path("/opt/homebrew/opt/lld@21/bin")
OBJDUMP_BIN = Path("/opt/homebrew/bin/aarch64-elf-objdump")
FILE_BIN = Path("/usr/bin/file")
CLANG_BIN = Path("/usr/bin/clang")
TARGET_REMOTE_URL = "https://github.com/gauravsaini/hackios-saini"


class SkipTest(Exception):
    """Raised only when an explicit CLI flag (e.g., --no-verify-remote) skips a check."""


@dataclass(frozen=True)
class TestCase:
    id: str
    tier: int
    feature: str
    name: str
    fn: Callable[["RunContext"], tuple[bool, str]]


@dataclass
class RunContext:
    repo_root: Path = REPO_ROOT
    verify_remote: bool = True
    cache: dict[str, Any] = field(default_factory=dict)


@dataclass
class CmdResult:
    cmd: list[str] | str
    returncode: int
    stdout: str
    stderr: str
    elapsed_ms: float

    @property
    def combined(self) -> str:
        if self.stdout and self.stderr:
            return f"{self.stdout}\n{self.stderr}"
        return self.stdout or self.stderr


def run_cmd(
    cmd: list[str] | str,
    cwd: Path | str | None = None,
    env: dict[str, str] | None = None,
    timeout: int = 60,
    input_data: str | bytes | None = None,
    shell: bool = False,
) -> CmdResult:
    start = time.monotonic()
    run_env = os.environ.copy() if env is None else env
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(cwd) if cwd is not None else None,
            env=run_env,
            capture_output=True,
            text=not isinstance(input_data, bytes),
            input=input_data,
            timeout=timeout,
            shell=shell,
        )
        stdout = (
            proc.stdout.decode("utf-8", errors="replace")
            if isinstance(proc.stdout, bytes)
            else proc.stdout
        )
        stderr = (
            proc.stderr.decode("utf-8", errors="replace")
            if isinstance(proc.stderr, bytes)
            else proc.stderr
        )
        rc = proc.returncode
    except subprocess.TimeoutExpired as exc:
        out = exc.stdout or ""
        err = exc.stderr or ""
        stdout = out.decode("utf-8", errors="replace") if isinstance(out, bytes) else out
        stderr = (
            err.decode("utf-8", errors="replace") if isinstance(err, bytes) else err
        ) + f"\n[harness: command timed out after {timeout}s]"
        rc = -1
    except OSError as exc:
        stdout = ""
        stderr = f"[harness: OSError: {exc}]"
        rc = -1
    elapsed = (time.monotonic() - start) * 1000.0
    return CmdResult(
        cmd=cmd,
        returncode=rc,
        stdout=stdout,
        stderr=stderr,
        elapsed_ms=elapsed,
    )


class IsolatedWorkspace:
    """Temporary directory workspace for running builds/scripts without dirtying REPO_ROOT."""

    def __init__(self, repo_root: Path = REPO_ROOT, prefix: str = "e2e_pa3q_") -> None:
        self.repo_root = repo_root
        self.prefix = prefix
        self._tmp: tempfile.TemporaryDirectory[str] | None = None
        self.path: Path = Path()

    def __enter__(self) -> "IsolatedWorkspace":
        self._tmp = tempfile.TemporaryDirectory(prefix=self.prefix)
        self.path = Path(self._tmp.name)
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._tmp is not None:
            self._tmp.cleanup()
            self._tmp = None

    def copy_rel(self, rel_path: str) -> Path:
        src = self.repo_root / rel_path
        dst = self.path / rel_path
        if not src.exists():
            raise FileNotFoundError(f"Missing source path for isolation copy: {src}")
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(
                src,
                dst,
                dirs_exist_ok=True,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git"),
            )
        else:
            shutil.copy2(src, dst)
        return dst

    def copy_tree(self, rel_paths: Iterable[str]) -> None:
        for rel in rel_paths:
            if (self.repo_root / rel).exists():
                self.copy_rel(rel)


def find_lld_link() -> str | None:
    if (LLD21_BIN / "lld-link").is_file() and os.access(LLD21_BIN / "lld-link", os.X_OK):
        return str(LLD21_BIN / "lld-link")
    return shutil.which("lld-link")


def env_with_lld(base_env: dict[str, str] | None = None) -> dict[str, str]:
    env = (base_env or os.environ).copy()
    if LLD21_BIN.is_dir():
        env["PATH"] = f"{LLD21_BIN}:{env.get('PATH', '')}"
    return env


def env_without_adb(base_env: dict[str, str] | None = None) -> dict[str, str]:
    env = (base_env or os.environ).copy()
    # Keep standard POSIX system binaries (/usr/bin:/bin) and drop /opt/homebrew/bin where adb lives.
    parts = [p for p in env.get("PATH", "").split(":") if p and not (Path(p) / "adb").exists()]
    if not parts:
        parts = ["/usr/bin", "/bin"]
    env["PATH"] = ":".join(parts)
    return env


def adb_disconnected_env(base_env: dict[str, str] | None = None) -> dict[str, str]:
    env = (base_env or os.environ).copy()
    env["ANDROID_SERIAL"] = DISCONNECTED_SERIAL
    return env


def resolve_pa3q_adb_serial(
    adb_bin: str | None = None,
    env: dict[str, str] | None = None,
    timeout: int = 10,
) -> tuple[str | None, str]:
    """Resolve pa3q ADB serial explicitly, matching tools/android/pa3q-inspect.sh:72-94."""
    active_env = os.environ if env is None else env
    explicit = active_env.get("ANDROID_SERIAL", "").strip()
    if explicit:
        return explicit, "from ANDROID_SERIAL"

    adb_exe = adb_bin or shutil.which("adb", path=active_env.get("PATH"))
    if not adb_exe:
        return None, "adb binary not found in PATH"

    dev_res = run_cmd([adb_exe, "devices", "-l"], env=active_env, timeout=timeout)
    if dev_res.returncode != 0:
        return None, f"adb devices -l failed (rc={dev_res.returncode}): {dev_res.combined.strip()}"

    lines = []
    for raw in dev_res.stdout.splitlines()[1:]:
        parts = raw.split()
        if len(parts) >= 2 and parts[1] == "device":
            lines.append(raw.strip())

    if not lines:
        return None, "no connected adb device in 'device' state"
    if len(lines) == 1:
        return lines[0].split()[0], "single connected adb device"

    pa3q_lines = [ln for ln in lines if "device:pa3q" in ln or "model:SM_S938B" in ln]
    if len(pa3q_lines) == 1:
        return pa3q_lines[0].split()[0], "matched pa3q/SM_S938B among multiple adb devices"
    return None, "multiple adb devices connected without unique pa3q/SM_S938B match"


def adb_logcat_crash_snapshot(
    serial: str,
    adb_bin: str | None = None,
    timeout: int = 10,
) -> tuple[bool, list[str], str]:
    adb_exe = adb_bin or shutil.which("adb")
    if not adb_exe:
        return False, [], "adb binary not found in PATH"
    res = run_cmd([adb_exe, "-s", serial, "logcat", "-d", "-b", "crash"], timeout=timeout)
    if res.returncode != 0:
        return False, [], f"adb -s {serial} logcat -d -b crash failed (rc={res.returncode}): {res.combined.strip()}"
    lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
    return True, lines, res.stdout


def adb_live_pa3q(timeout: int = 10) -> tuple[bool, str, dict[str, str]]:
    adb_bin = shutil.which("adb")
    if not adb_bin:
        return False, "adb binary not found in PATH", {}
    serial, serial_msg = resolve_pa3q_adb_serial(adb_bin=adb_bin, timeout=timeout)
    if not serial:
        return False, serial_msg, {}
    st = run_cmd([adb_bin, "-s", serial, "get-state"], timeout=timeout)
    if st.returncode != 0 or st.stdout.strip() != "device":
        return False, f"adb -s {serial} get-state failed (rc={st.returncode}): {st.combined.strip()}", {}

    props_cmd = (
        "getprop ro.product.device; echo '---'; "
        "getprop ro.product.model; echo '---'; "
        "getprop ro.product.name; echo '---'; "
        "getprop ro.boot.flash.locked; echo '---'; "
        "getprop ro.boot.verifiedbootstate; echo '---'; "
        "getprop ro.build.version.incremental; echo '---'; "
        "id -u; echo '---'; "
        "id -Z 2>/dev/null || id"
    )
    res = run_cmd([adb_bin, "-s", serial, "shell", props_cmd], timeout=timeout)
    if res.returncode != 0:
        return False, f"adb -s {serial} shell props failed (rc={res.returncode}): {res.combined.strip()}", {}

    parts = [p.strip() for p in res.stdout.split("---")]
    if len(parts) < 8:
        return False, f"unexpected adb prop output: {res.stdout!r}", {}

    props = {
        "serial": serial,
        "device": parts[0],
        "model": parts[1],
        "name": parts[2],
        "flash_locked": parts[3],
        "verifiedbootstate": parts[4],
        "incremental": parts[5],
        "uid": parts[6],
        "context": parts[7],
    }
    if props["device"] != "pa3q" or props["model"] != "SM-S938B":
        return (
            False,
            f"connected device is not SM-S938B/pa3q (got device={props['device']!r}, model={props['model']!r})",
            props,
        )
    return True, f"live SM-S938B (pa3q) online ({serial})", props


def verify_pe32_efi(efi_path: Path) -> tuple[bool, str]:
    if not efi_path.is_file():
        return False, f"EFI binary missing: {efi_path}"
    size = efi_path.stat().st_size
    if size < 4096:
        return False, f"EFI binary unexpectedly small ({size} bytes): {efi_path}"

    f_res = run_cmd([str(FILE_BIN), str(efi_path)])
    if f_res.returncode != 0:
        return False, f"file failed on {efi_path}: {f_res.combined}"
    if "PE32+" not in f_res.stdout or "EFI application" not in f_res.stdout or "Aarch64" not in f_res.stdout:
        return False, f"unexpected file output for PE32+ AArch64 EFI: {f_res.stdout.strip()}"

    if not OBJDUMP_BIN.is_file():
        return False, f"objdump missing at {OBJDUMP_BIN}"
    o_res = run_cmd([str(OBJDUMP_BIN), "-p", str(efi_path)])
    if o_res.returncode != 0:
        return False, f"objdump -p failed: {o_res.combined}"
    out = o_res.stdout
    checks = [
        ("pei-aarch64-little", "PEI AArch64 format"),
        ("020b", "PE32+ magic"),
        ("00000000a1000000", "ImageBase 0xa1000000"),
        ("0000000a", "Subsystem EFI application"),
    ]
    for needle, label in checks:
        if needle.lower() not in out.lower():
            return False, f"objdump -p missing {label} ({needle})"
    return True, f"valid PE32+ AArch64 EFI ({size} bytes, ImageBase=0xa1000000, Subsystem=EFI)"


def verify_aarch64_elf(elf_path: Path, expect_static: bool = True) -> tuple[bool, str]:
    if not elf_path.is_file():
        return False, f"ELF binary missing: {elf_path}"
    f_res = run_cmd([str(FILE_BIN), str(elf_path)])
    if f_res.returncode != 0:
        return False, f"file failed: {f_res.combined}"
    if "ELF 64-bit" not in f_res.stdout or "aarch64" not in f_res.stdout.lower():
        return False, f"not an AArch64 ELF64 binary: {f_res.stdout.strip()}"
    if expect_static and "statically linked" not in f_res.stdout:
        return False, f"expected statically linked ELF, got: {f_res.stdout.strip()}"
    if OBJDUMP_BIN.is_file():
        o_res = run_cmd([str(OBJDUMP_BIN), "-f", str(elf_path)])
        if o_res.returncode != 0 or "elf64-littleaarch64" not in o_res.stdout:
            return False, f"objdump -f did not report elf64-littleaarch64: {o_res.combined.strip()}"
    return True, f"valid AArch64 ELF64 ({elf_path.stat().st_size} bytes)"


def c_syntax_check(
    sources: list[Path],
    include_dirs: list[Path] | None = None,
    defines: list[str] | None = None,
    cflags: list[str] | None = None,
    cpp: bool = False,
) -> CmdResult:
    cmd = [str(CLANG_BIN), "-fsyntax-only"]
    if cpp:
        cmd.extend(["-x", "c++"])
    if cflags:
        cmd.extend(cflags)
    if defines:
        for d in defines:
            cmd.append(f"-D{d}")
    if include_dirs:
        for inc in include_dirs:
            cmd.extend(["-I", str(inc)])
    cmd.extend(str(s) for s in sources)
    return run_cmd(cmd)


def c_compile_and_run(
    c_code: str,
    tmpdir: Path,
    include_dirs: list[Path] | None = None,
    extra_sources: list[Path] | None = None,
    defines: list[str] | None = None,
    cflags: list[str] | None = None,
    ldflags: list[str] | None = None,
) -> tuple[bool, CmdResult, CmdResult | None]:
    src_file = tmpdir / "harness_test.c"
    bin_file = tmpdir / "harness_test_bin"
    src_file.write_text(c_code, encoding="utf-8")

    cmd = [str(CLANG_BIN), "-O1", "-Wall", "-Wextra"]
    if cflags:
        cmd.extend(cflags)
    if defines:
        for d in defines:
            cmd.append(f"-D{d}")
    if include_dirs:
        for inc in include_dirs:
            cmd.extend(["-I", str(inc)])
    cmd.append(str(src_file))
    if extra_sources:
        cmd.extend(str(s) for s in extra_sources)
    cmd.extend(["-o", str(bin_file)])
    if ldflags:
        cmd.extend(ldflags)

    comp = run_cmd(cmd)
    if comp.returncode != 0:
        return False, comp, None
    run_res = run_cmd([str(bin_file)], cwd=tmpdir)
    return run_res.returncode == 0, comp, run_res


def git_status_porcelain(repo_root: Path = REPO_ROOT) -> list[str]:
    res = run_cmd(["git", "-C", str(repo_root), "status", "--porcelain"])
    if res.returncode != 0:
        raise RuntimeError(f"git status failed: {res.combined}")
    return [line for line in res.stdout.splitlines() if line.strip()]


def source_device_conf(
    repo_root: Path, device_name: str, extra_cmd: str = ""
) -> tuple[CmdResult, dict[str, str]]:
    """Source common/lib.sh load_device <device_name> in real bash and extract variables."""
    py_dump = (
        "import json, os; "
        "keys = ['DEVICE','NAME','KIND','SOC','UEFI_TARGET','UEFI_FD','DTB','DTB_FILE',"
        "'FD_BASE','FD_SIZE','PAYLOAD_BASE','FB_BASE','FB_WIDTH','FB_HEIGHT',"
        "'CORES','SMALL_CORES','AB_SLOTS','BOOT_PARTITION','BOOT_VIA','LOADER_TARGET',"
        "'DEVICE_NAME','DEVICE_DESC','BOOT_IMG','WIFI_ATH11K','BOOTARGS','DEFAULT_SECS','USERLAND_VARS','AUTOBOOT_ARGS']; "
        "print(json.dumps({k: os.environ.get(k, '') for k in keys if k in os.environ}))"
    )
    script = (
        f'set -e\n'
        f'. "{repo_root}/common/lib.sh"\n'
        f'load_device "{device_name}"\n'
        f'set -a\n'
        f'. "{repo_root}/common/devices/{device_name}.conf"\n'
        f'set +a\n'
        f'{extra_cmd}\n'
        f'python3 -c {json.dumps(py_dump)}\n'
    )
    res = run_cmd(["bash", "-c", script], cwd=repo_root)
    if res.returncode != 0:
        return res, {}
    last_line = [ln for ln in res.stdout.splitlines() if ln.strip()][-1]
    try:
        parsed = json.loads(last_line)
    except json.JSONDecodeError:
        parsed = {}
    return res, parsed


def parse_xnup(data: bytes) -> tuple[bool, str, dict[str, bytes]]:
    if len(data) < 8:
        return False, f"XNUP too short ({len(data)} bytes)", {}
    magic, body_len = struct.unpack_from("<II", data, 0)
    if magic != 0x50554E58:
        return False, f"bad XNUP magic: {magic:#x} (expected 0x50554e58)", {}
    if len(data) != 8 + body_len:
        return False, f"XNUP length mismatch: header says {8 + body_len}, got {len(data)}", {}
    entries: dict[str, bytes] = {}
    off = 8
    found_end = False
    while off + 24 <= len(data):
        raw_name, esize, _res = struct.unpack_from("<16sII", data, off)
        off += 24
        name = raw_name.split(b"\x00", 1)[0].decode("ascii", errors="replace")
        if not name:
            found_end = True
            break
        if off + esize > len(data):
            return False, f"XNUP entry {name!r} overflows container", entries
        entries[name] = data[off : off + esize]
        pad = (-esize) % 16
        off += esize + pad
    if not found_end:
        return False, "XNUP missing 24-byte zero terminator", entries
    return True, f"valid XNUP ({len(entries)} entries)", entries


def make_synthetic_dtb(tmpdir: Path, name: str = "pa3q.dtb") -> Path:
    """Compile a minimal valid DTB via host dtc inside tmpdir for opaque-box mkxnuimg.py testing."""
    dts_path = tmpdir / "synth.dts"
    dtb_path = tmpdir / name
    dts_content = (
        '/dts-v1/;\n'
        '/ {\n'
        '    compatible = "samsung,pa3q", "qcom,sun";\n'
        '    model = "Samsung Galaxy S25 Ultra (synthetic test DTB)";\n'
        '    #address-cells = <2>;\n'
        '    #size-cells = <2>;\n'
        '};\n'
    )
    dts_path.write_text(dts_content, encoding="utf-8")
    dtc = shutil.which("dtc")
    if not dtc:
        raise RuntimeError("dtc binary missing on host")
    res = run_cmd([dtc, "-I", "dts", "-O", "dtb", "-o", str(dtb_path), str(dts_path)])
    if res.returncode != 0 or not dtb_path.is_file():
        raise RuntimeError(f"dtc failed: {res.combined}")
    return dtb_path


def find_first_existing(paths: list[Path]) -> Path | None:
    for p in paths:
        if p.exists():
            return p
    return None


def normalize_hex(val: str) -> int | None:
    try:
        return int(val.strip(), 0)
    except ValueError:
        return None


def is_clean_baseline_status(lines: list[str]) -> tuple[bool, list[str]]:
    """Allow only untracked tests/e2e_pa3q/ during suite development; flag anything else."""
    bad = []
    for ln in lines:
        path = ln[3:].strip()
        if path.startswith("tests/e2e_pa3q/") or path == "tests/e2e_pa3q":
            continue
        bad.append(ln)
    return len(bad) == 0, bad
