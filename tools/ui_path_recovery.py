"""Recover STB paths by full path hashes; path recovery is not usage proof."""
import argparse
import hashlib
import json
import re

from context_build import DEFAULT_DB, ROOT
from context_query import connect
from ftsig import hashlittle2
from gfx_context_scan import SOURCE, movie_body
from myp import Myp
from signature_audit import sha256_file
from lookup3_batch import hash_many


def recover(apply=False):
    before=sha256_file(SOURCE)
    archive=Myp(str(SOURCE));tokens={}
    try:
        for e in archive.entries:
            data=archive.read(e)
            if data[:3] not in (b'GFX',b'CFX',b'FWS',b'CWS'):continue
            body=movie_body(data)
            digest=hashlib.sha256(body).hexdigest()
            for match in re.finditer(rb'[A-Za-z_][A-Za-z0-9_./]{1,100}',body):
                token=match.group().decode('ascii')
                normalized=token.lower()
                if normalized not in tokens:
                    tokens[normalized]={'raw_token':token,'movie_sh':e['sh'],'movie_ph':e['ph'],'offset':match.start(),
                                        'expanded_body_sha256':digest}
    finally:archive.f.close()
    if sha256_file(SOURCE)!=before:raise ValueError('UI source changed')
    db=connect(DEFAULT_DB,writable=apply)
    try:
        unknown={(r['sh'],r['ph']):dict(r) for r in db.execute('''SELECT a.id,a.sh,a.ph FROM assets a JOIN sources s ON s.id=a.source_id WHERE s.kind='english' AND a.internal_path IS NULL''')}
        found={}
        batch=[]
        def consume():
            for key,(path,evidence) in zip(hash_many([p.encode('ascii') for p,_ in batch]),batch):
                if key in unknown:
                    if key in found and found[key]['path']!=path:raise ValueError('Ambiguous full hash collision')
                    if hashlittle2(path.encode('ascii'))!=key:raise ValueError('Scalar path-hash verification failed')
                    found[key]={'asset_id':unknown[key]['id'],'path':path,'source_sha256':before,'evidence':evidence,'usage_proven':False}
            batch.clear()
        for token,evidence in tokens.items():
            for prefix in ('gui/','sys/','','ui/','client/','interface/'):
                path='/resources/en-us/str/'+prefix+token.replace('.','/')+'.stb'
                batch.append((path,evidence))
                if len(batch)>=20000:consume()
        if batch:consume()
        rows=list(found.values())
        if apply:
            db.execute('PRAGMA busy_timeout=60000')
            with db:
                for row in rows:
                    db.execute('UPDATE assets SET internal_path=?,path_evidence=? WHERE id=? AND internal_path IS NULL',
                               (row['path'],'Full 64-bit path hash match from a Scaleform byte-token candidate; usage not inferred',row['asset_id']))
        report={'tokens_examined':len(tokens),'paths_recovered':len(rows),'applied':apply,'source_sha256':before,'matches':rows,'usage_context_inferred':False}
        (ROOT/'out/ui_path_recovery.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        print(json.dumps({k:v for k,v in report.items() if k!='matches'},indent=2),flush=True)
        return report
    finally:db.close()


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--apply',action='store_true');a=p.parse_args();recover(a.apply)
