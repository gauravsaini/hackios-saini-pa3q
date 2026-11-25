#!/bin/sh
# Build the EFI component only; this does not package or write a Samsung BOOT image.
set -eu
[ "$#" -eq 1 ] || { echo "usage: $0 DeviceTree.d421ap.adt" >&2; exit 2; }
ROOT=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
REPO=$(CDPATH= cd -- "$ROOT/.." && pwd)
OUT="$ROOT/out/loader"
mkdir -p "$OUT"
python3 "$REPO/xnuloader/mkidentity.py" "$1" > "$OUT/identity26.raw.h"
python3 - "$OUT/identity26.raw.h" "$OUT/identity26.h" <<'PY'
from pathlib import Path
import sys
s=Path(sys.argv[1]).read_text().replace('identity_', 'identity26_').replace('struct identity26_prop','struct identity_prop')
s='\n'.join(line for line in s.splitlines() if not line.startswith('struct identity_prop {'))+'\n'
Path(sys.argv[2]).write_text(s)
PY
cp "$REPO/xnuloader/identity.h" "$OUT/identity.h"
CLANG=${CLANG:-clang}
LLD_LINK=${LLD_LINK:-lld-link}
"$CLANG" -target aarch64-unknown-windows -ffreestanding -fshort-wchar -mno-red-zone -O1 -Wall -DLOADER_TARGET_Z3Q -I"$OUT" -I"$ROOT/loader" -c "$ROOT/loader/loader.c" -o "$OUT/loader.obj"
"$LLD_LINK" /subsystem:efi_application /entry:efi_main /nodefaultlib /base:0xA1000000 "/out:$OUT/loader.efi" "$OUT/loader.obj"
echo "$OUT/loader.efi"
