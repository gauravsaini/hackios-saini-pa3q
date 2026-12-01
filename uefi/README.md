# UEFI for redwood

A port of [Project Silicium / Mu-Silicium](https://github.com/Project-Silicium/Mu-Silicium) to the POCO X5 Pro 5G
(redwood). The device is not upstream; the port follows `lisa` (the same SoC package, `KodiakPkg`).

You do not need to rebuild the UEFI to run HackiOS -- a ready image is in `prebuilt/uefi`, and `mkxnuimg.py`
takes it by itself.

What is here:

- `BASE` -- the Mu-Silicium commit the port is made on;
- `mu-silicium.patch` -- changes to existing files:
  `BootShim/BootShim.S` (copies our "XNUP" container, which follows the UEFI image, to 0xF0000000),
  `BootManagerLib` (starts the XNU loader from the container instead of the boot menu);
- `files/` -- new files: `Platforms/Xiaomi/redwoodPkg` (memory map, driver list),
  `Silicon/.../BootManagerLib/XnuLoader.[ch]`, `Resources/Configs/redwood.toml`, `Resources/DTBs/redwood.dtb`
  (the device tree from the phone's vendor_boot), `Binaries/redwood` (UEFI drivers from the firmware
  `OS1.0.3.0.UMSMIXM`, extracted with [UEFIReader](https://github.com/WOA-Project/UEFIReader) from `xbl.img`,
  with Silicium's five usual patches -- see `files/Binaries/redwood/README.md`).

## Building

Packages as in Mu-Silicium's `setup_env.sh` (on Arch: `git base-devel lld nasm clang llvm aarch64-linux-gnu-gcc
python python-pip python-virtualenv`).

```sh
uefi/apply.sh                                   # clones Mu-Silicium (with submodules, ~3 GB) and applies the port
python3 -m venv venv && venv/bin/pip install -r Mu-Silicium/pip-requirements.txt
cd Mu-Silicium
source ../venv/bin/activate
python3 build_uefi.py -d redwood -r RELEASE     # -> Build/redwoodPkg/RELEASE_CLANGPDB/FV/SILICIUM_UEFI.fd
```

A pitfall: the `mu_nasm` dependency is installed through NuGet and needs Mono. To do without Mono, put the
system nasm in its place:

```sh
D=Mu_Basecore/BaseTools/Bin/mu_nasm_extdep
mkdir -p $D/Linux-x86-64
echo 'version: 20016.1.1' > $D/extdep_state.yaml
ln -s /usr/bin/nasm /usr/bin/ndisasm $D/Linux-x86-64/
```

After a build, `mkxnuimg.py` (called by `./xl enter` and `common/build.sh`) takes the UEFI from `Mu-Silicium/`,
and `tools/update-prebuilt.sh` refreshes `prebuilt/uefi`.

`uefi/export.sh` is the reverse: save the changes made in `Mu-Silicium/` back here.

A build from scratch by these instructions has not been re-run since (the tree was built along the way while
the port was made). For a port to another phone, see `docs/PORTING.md`.

## pa3q (Samsung Galaxy S25 Ultra, SM-S938B, SM8750)

Stage-1 UEFI scaffolding lives at `files/Platforms/Samsung/pa3qPkg/` and `files/Resources/Configs/pa3q.toml`.
Unlike SM8250 (`y2qPkg`/`z3qPkg`), SM8750 (`sun`) requires `PakalaPkg`, separate `xbl_a` (`sdb1`) and
`uefi_a` (`sdd21`) DXE extraction (`Binaries/pa3q/`), and `Resources/DTBs/pa3q.dtb`, plus verified
`uefiplat.cfg` memory-map/FD/payload regions (SM8250 `0xF0000000` collides with `trust_ui_vm_region@f3800000`,
and `gunyah_hyp_region@80000000` / `aop_tme_uefi_merged_region@81c80000` / `smem_region@81d00000` are
reserved). Because the connected unit is bootloader-locked (`ro.boot.flash.locked=1`, `/sys/firmware/fdt`
and `xbl_a`/`uefi_a` blocked), those SM8750 inputs remain **missing / unverified**; `MemoryMapLib.c`,
`ConfigurationMapLib.c`, and `pa3qPkg/DeviceBuild.py` fail closed rather than reusing SM8250 addresses.
