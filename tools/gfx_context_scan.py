"""Read original Scaleform movies for explicit localization references.

Collect evidence only; UI labels and widget semantics are not guessed from
English text. No live archive or context database is modified by this scan.
"""
import io
import json
import re
import struct
import time
import zlib

import zstandard as zstd

from context_build import ROOT
from myp import Myp
from signature_audit import GAME, sha256_file
from turkish_fonts import unpack_movie

SOURCE=GAME/'swtor/retailclient/main_gfx_1.tor'
PATTERN=re.compile(rb'(?:str[./]|loc[:./]|gui[./]|sys[./])[A-Za-z0-9_./:#-]{2,220}')
LOC=re.compile(rb'loc:([0-9]+):([A-Za-z_][A-Za-z0-9_./-]*)')


def movie_body(data):
    if data[:3] not in (b'GFX',b'CFX',b'FWS',b'CWS'):raise ValueError('Unsupported movie signature')
    raw=zlib.decompress(data[8:]) if data[0]==ord('C') else data[8:]
    declared=struct.unpack_from('<I',data,4)[0]
    if not 8<=declared<=len(raw)+8:raise ValueError('Movie extent mismatch')
    body=raw[:declared-8]
    _,tags,tail=unpack_movie(b'GFX'+data[3:8]+body)
    if not tags or tags[-1][0]!=0 or tail:raise ValueError('Movie end tag disagrees with declared extent')
    return body


def scan():
    expected=sha256_file(SOURCE)
    archive=Myp(str(SOURCE));started=time.monotonic();movies=0;errors=[];examples=[]
    output=ROOT/'out/gfx_localization_evidence.jsonl'
    try:
        with output.open('w',encoding='utf-8') as stream:
            for index,entry in enumerate(sorted(archive.entries,key=lambda e:e['off']),1):
                archive.f.seek(entry['off']+entry['hsize'])
                packed=archive.f.read(entry['csize'])
                if entry['comp']==0:prefix=packed[:4]
                elif packed.startswith(b'\x28\xb5\x2f\xfd'):
                    with zstd.ZstdDecompressor().stream_reader(io.BytesIO(packed)) as r:prefix=r.read(4)
                else:continue
                if prefix[:3] in (b'GFX',b'CFX',b'FWS',b'CWS'):
                    movies+=1
                    try:
                        data=packed if entry['comp']==0 else zstd.ZstdDecompressor().decompress(packed,max_output_size=entry['usize'])
                        # UI archive entries contain page-rounded trailing bytes,
                        # including stale data. Only the declared movie is evidence.
                        body=movie_body(data)
                        tokens=sorted(set(m.group().decode('ascii') for m in PATTERN.finditer(body)))
                        if tokens:
                            row={'sh':entry['sh'],'ph':entry['ph'],'source_sha256':expected,'source_path':str(SOURCE),
                                 'body_sha256':__import__('hashlib').sha256(data).hexdigest(),
                                 'expanded_movie_body_sha256':__import__('hashlib').sha256(body).hexdigest(),
                                 'tokens':tokens,'references':[{'k1':int(m[1]),'table_token':m[2].decode('ascii'),
                                     'expanded_body_offset':m.start(),'literal':m.group().decode('ascii')} for m in LOC.finditer(body)]}
                            stream.write(json.dumps(row,ensure_ascii=False)+'\n')
                            if len(examples)<8:examples.append(row)
                    except (ValueError,zstd.ZstdError,zlib.error) as error:
                        errors.append({'sh':entry['sh'],'ph':entry['ph'],'error':str(error)})
                if index%10000==0:print(json.dumps({'entries':index,'movies':movies,'elapsed_s':round(time.monotonic()-started,1)}),flush=True)
        if sha256_file(SOURCE)!=expected:raise ValueError('Source changed while scanning')
        report={'entries':len(archive.entries),'movies':movies,'elapsed_s':round(time.monotonic()-started,1),
                'source_sha256':expected,'errors':errors,'examples':examples,'evidence_path':str(output)}
        (ROOT/'out/gfx_context_scan.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        print(json.dumps(report,ensure_ascii=True),flush=True)
        return report
    finally:archive.f.close()


if __name__=='__main__':scan()
