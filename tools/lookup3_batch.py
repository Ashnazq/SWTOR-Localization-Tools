"""Vectorized path hashing, checked against the scalar archive implementation."""
from collections import defaultdict
from ftsig import hashlittle2


def hash_many(paths):
    try:import numpy as np
    except ImportError:return [hashlittle2(p) for p in paths]
    groups=defaultdict(list);result=[None]*len(paths)
    for i,path in enumerate(paths):groups[len(path)].append((i,path))
    for length,group in groups.items():
        if not length:
            for i,_ in group:result[i]=(0xdeadbeef,0xdeadbeef)
            continue
        width=((length+11)//12)*12
        words=np.frombuffer(b''.join(p+b'\0'*(width-length) for _,p in group),dtype='<u4').reshape(len(group),width//4)
        a=np.full(len(group),(0xdeadbeef+length)&0xffffffff,dtype=np.uint32);b=a.copy();c=a.copy()
        rot=lambda x,k:(x<<k)|(x>>(32-k))
        remaining,pos=length,0
        while remaining>12:
            a=a+words[:,pos];b=b+words[:,pos+1];c=c+words[:,pos+2]
            a=(a-c)^rot(c,4);c=c+b
            b=(b-a)^rot(a,6);a=a+c
            c=(c-b)^rot(b,8);b=b+a
            a=(a-c)^rot(c,16);c=c+b
            b=(b-a)^rot(a,19);a=a+c
            c=(c-b)^rot(b,4);b=b+a
            pos+=3;remaining-=12
        a=a+words[:,pos];b=b+words[:,pos+1];c=c+words[:,pos+2]
        c=(c^b)-rot(b,14)
        a=(a^c)-rot(c,11)
        b=(b^a)-rot(a,25)
        c=(c^b)-rot(b,16)
        a=(a^c)-rot(c,4)
        b=(b^a)-rot(a,14)
        c=(c^b)-rot(b,24)
        for (index,_),pc,pb in zip(group,c.tolist(),b.tolist()):result[index]=(pc,pb)
    return result
