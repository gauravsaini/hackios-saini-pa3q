#!/usr/bin/env python3
"""Generate the ignored private A650 firmware include from phone-extracted files."""
from pathlib import Path
import argparse,hashlib,json
p=argparse.ArgumentParser();p.add_argument('firmware_dir',type=Path);p.add_argument('--xnu',type=Path,required=True);a=p.parse_args()
out=a.xnu/'bsd/dev/z3q_gpu_firmware.private.h'
assert (a.xnu/'bsd/dev/z3q_adreno.c').is_file(), 'Apply the kernel source overlay first'
parts=[];entries=[];report={}
for i,n in enumerate(['a650_gmu.bin','a650_sqe.fw','a650_zap.mdt','a650_zap.b02']):
 b=(a.firmware_dir/n).read_bytes()
 if not b or len(b)>1024*1024:raise ValueError('Unexpected firmware size: '+n)
 parts.append('static const unsigned char z3q_fw_%d[] = {\n'%i+','.join('0x%02x'%v for v in b)+'\n};\n')
 entries.append('{"%s",z3q_fw_%d,sizeof(z3q_fw_%d)}'%(n,i,i));report[n]={'bytes':len(b),'sha256':hashlib.sha256(b).hexdigest()}
out.write_text('/* PRIVATE Qualcomm firmware from the phone. Do not commit. */\n'+''.join(parts)+'static const struct { const char *name; const uint8_t *data; uint64_t size; } z3q_gpu_firmware[] = {\n'+',\n'.join(entries)+'\n};\n')
print(json.dumps(report,indent=2));print('Generated',out)
