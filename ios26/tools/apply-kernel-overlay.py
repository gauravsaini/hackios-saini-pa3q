#!/usr/bin/env python3
"""Validate the source export; optionally apply it to a clean, pinned Apple XNU tree."""
import argparse,hashlib,json,subprocess,shutil
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('--xnu',type=Path);p.add_argument('--apply',action='store_true');a=p.parse_args()
root=Path(__file__).resolve().parents[1];m=json.loads((root/'kernel-source-manifest.json').read_text())
for rel,expected in m['files'].items():
 path=Path(rel)
 if path.is_absolute() or '..' in path.parts:raise SystemExit('Unsafe source path')
 if hashlib.sha256((root/'kernel-overlay'/path).read_bytes()).hexdigest()!=expected:raise SystemExit('Source checksum mismatch: '+rel)
print(f"Verified {len(m['files'])} source files")
if not a.apply:raise SystemExit(0)
if not a.xnu:raise SystemExit('--apply requires --xnu PATH')
tree=a.xnu.resolve()
def git(*args):return subprocess.check_output(['git','-C',str(tree),*args],text=True).strip()
if git('rev-parse','HEAD')!=m['base_commit']:raise SystemExit('Wrong XNU base; expected '+m['base_commit'])
if git('status','--porcelain','--untracked-files=all'):raise SystemExit('Use a clean, separate XNU checkout')
for rel in m['files']:
 target=tree/rel
 if not target.parent.resolve().is_relative_to(tree):raise SystemExit('Source path escapes tree')
 target.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(root/'kernel-overlay'/rel,target)
for rel in m['deleted']:
 target=tree/rel
 if target.exists():target.unlink()
print('Applied iOS26 source snapshot. Generate the private GPU firmware include separately.')
