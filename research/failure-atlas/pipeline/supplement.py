"""Extend the frozen transcript frame with Devin steps, verification receipts and Git history."""
import csv
import subprocess
from collections import Counter
from common import *
from events import END, REFUSAL, RECEIPT, project, request, signals, timestamp, toolname, body
from frame import freeze

FIELDS="id agent project session ts kind source line tool outcome signals elapsed duration tokens".split()
def git(repo,*args):
    return subprocess.run(["git","--no-optional-locks","--no-pager","-c","safe.directory="+repo.as_posix(),"-C",str(repo),*args],
                          stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,check=False)

def extension():
    path=ROOT/"extension.json"
    if path.exists():return json.loads(path.read_text())
    files={}
    for p in sorted((HOME/"AppData/Roaming/devin/cli/transcripts").glob("*.json")):
        if safe(p):files[relative(p)]=["devin",p.stat().st_size]
    groups={}
    missing=[]
    for repo in repos():
        for kind in ("runs","receipts"):
            folder=repo/".hx"/kind
            if not safe(folder) or not folder.is_dir():continue
            for p in folder.rglob("*.json"):
                if safe(p):files[relative(p)]=["receipt",p.stat().st_size]
        res=git(repo,"rev-parse","--path-format=absolute","--git-common-dir")
        if res.returncode:
            missing.append(relative(repo))
            continue
        group=res.stdout.strip().lower()
        if group in groups:continue
        refs=git(repo,"rev-parse","--all")
        if refs.returncode:
            missing.append(relative(repo))
            continue
        heads=sorted({x.decode() for x in refs.stdout.splitlines() if re.fullmatch(rb"[0-9a-f]{40,64}",x)})
        groups[group]=[relative(repo),heads]
    obj=dict(files=files,git=list(groups.values()),git_unavailable=missing)
    put(path,obj)
    return obj

def devin_steps(path,limit,counts):
    pieces=[]; size=0; start=None; previous=0; valid=False
    for n,b in lines(path,counts,limit):
        if b.rstrip()==b"    {":
            pieces=[b]; size=len(b); start=n; valid=True
        elif start is not None:
            valid=valid and n==previous+1
            size+=len(b)
            if size>MAX_LINE:valid=False
            if valid:pieces.append(b)
            if b.rstrip() in (b"    },",b"    }"):
                if valid:
                    try:step=json.loads(b"".join(pieces).rstrip().rstrip(b","))
                    except ValueError:step={}
                    if "step_id" in step:yield start,step
                else:counts["devin_incomplete_object"]+=1
                start=None;pieces=[]
        previous=n

def series():
    ext=extension(); counts=Counter(); seen=set()
    for rel,(group,size) in ext["files"].items():
        path=HOME/rel
        if group=="devin":
            for line,step in devin_steps(path,size,counts):
                ts=timestamp(step.get("timestamp"))
                if not ts or ts>=END:continue
                common=dict(agent="devin",project="unattributed",session=key("devin",rel),ts=ts,source=rel,line=line)
                usage=step.get("metrics") or {}
                if isinstance(usage.get("completion_tokens"),int):
                    yield dict(common,id=key(rel,line,"usage"),kind="usage",tokens=usage["completion_tokens"])
                calls={c.get("tool_call_id"):c for c in step.get("tool_calls",[]) if isinstance(c,dict)}
                for idx,item in enumerate((step.get("observation") or {}).get("results",[])):
                    call=calls.get(item.get("source_call_id"))
                    if not call:continue
                    s=body(item.get("content")); m=request(call.get("arguments"))
                    flags=[]
                    if m["send"] and RECEIPT.search(s):flags.append("uncertain_send")
                    if REFUSAL.match(s):flags.append("policy_refusal")
                    code=re.match(r"(?i)^\s*(?:exit code|process exited with code)[: ]+(\d+)",s)
                    outcome=("error" if int(code[1]) else "ok") if code else "unknown"
                    if outcome=="error" and signals(s):flags.append(signals(s))
                    yield dict(common,id=key(rel,line,idx),kind="result",tool=toolname(call.get("function_name")),outcome=outcome,signals=",".join(flags))
        else:
            meta={}
            for n,b in lines(path,counts,size):
                m=re.match(rb'^  "(duration_seconds|started_at|ended_at|exit_code|passed|commit|tree|command_text)": (.*?)[,]?\s*$',b)
                if m:
                    try:meta[m[1].decode()]=json.loads(m[2])
                    except ValueError:pass
            ts=timestamp(meta.get("ended_at")); code=meta.get("exit_code")
            if not ts or ts>=END or not isinstance(code,int):continue
            ident=key("receipt",ts,meta.get("commit"),meta.get("command_text"),code)
            if ident in seen:continue
            seen.add(ident)
            yield dict(id=ident,agent="hx",project=project(rel),ts=ts,source=rel,line=1,kind="verification_receipt",outcome="error" if code else "ok",duration=meta.get("duration_seconds"))
    for rel,heads in ext["git"]:
        if not heads:continue
        proc=subprocess.Popen(["git","--no-optional-locks","--no-pager","-c","safe.directory="+(HOME/rel).as_posix(),"-C",str(HOME/rel),
            "log","--no-show-signature","--no-notes","--format=%H%x09%cI%x09%s","--stdin"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        proc.stdin.write(("\n".join(heads)+"\n").encode());proc.stdin.close()
        for raw in proc.stdout:
            if len(raw)>MAX_LINE or SECRET.search(raw):continue
            fields=raw.rstrip().split(b"\t",2)
            if len(fields)!=3:continue
            sha,t,sub=fields;ts=timestamp(t.decode("ascii","ignore"))
            if not ts or ts>=END:continue
            kind="revert" if sub.lower().startswith(b"revert ") else "fixup" if sub.startswith((b"fixup!",b"squash!")) else "commit"
            ident=key("git",sha.decode())
            if ident in seen:continue
            seen.add(ident)
            yield dict(id=ident,agent="git",project=project(rel),ts=ts,source=rel+"@"+sha.decode(),kind=kind)
        if proc.wait():raise RuntimeError("Frozen Git history unavailable in "+rel)
    put(DATA/"supplement-exclusions.json",counts)

def write():
    path=DATA/"supplement.csv"
    with path.with_suffix(".next").open("w",encoding="utf-8",newline="") as f:
        w=csv.DictWriter(f,fieldnames=FIELDS);w.writeheader();w.writerows(series())
    path.with_suffix(".next").replace(path)
if __name__=="__main__":write()
