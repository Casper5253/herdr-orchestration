"""Freeze input membership and byte bounds. No message bodies or file contents here."""
from common import *

def freeze():
    manifest = ROOT/"frame.json"
    if not manifest.exists():
        files = [[g,relative(p),p.stat().st_size] for g,p in source_files()]
        put(manifest,files)
    return json.loads(manifest.read_text(encoding="utf-8"))

def inventory():
    frame=freeze()
    counts=Counter()
    sizes=Counter()
    for g,p,n in frame:
        counts[g]+=1
        sizes[g]+=n
    return "\n".join(f"|{g}|{counts[g]:,}|{sizes[g]:,}|" for g in sorted(counts))

if __name__=="__main__":
    s=inventory()
    print(s)
