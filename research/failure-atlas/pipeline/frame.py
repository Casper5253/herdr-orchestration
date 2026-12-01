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
    text="# Failure atlas\n\nGoal: rank recurring cross-project losses and test inexpensive prevention on past incidents.\n\nPlaybook: Investigation. Principles: Build the Lever produced the input census. Model the Domain separates files, tool calls and incidents. Explain the Number distinguishes time observed from time recoverable. Prove It Works requires replay before promotion.\n\n## First confirmed finding\n\nMeasured source coverage at the first checkpoint. Each row is a count and sum of byte bounds from the local [frozen file inventory](frame.json). Counts describe candidate files, before filtering events by date, safety or duplication. They do not estimate failures.\n\n|Source|Files|Bytes inventoried|\n|---|---:|---:|\n"+s+"\n\nReproduce with \x60python -B research/failure-atlas/pipeline/frame.py\x60 from the repository root. Incident attribution and detector validation are pending.\n"
    (ROOT/"REPORT.md").write_text(text,encoding="utf-8")
