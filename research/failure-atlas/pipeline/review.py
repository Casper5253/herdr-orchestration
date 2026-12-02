"""Read only nominated call/result pairs. Display a bounded diagnostic vocabulary."""
import json
import re
import sqlite3
from collections import defaultdict
from common import DATA, HOME, MAX_LINE, SECRET, safe
from events import body, inspect_text
from frame import freeze

WORDS = set("""permission approval permissions blocked denied rejected requires rule classifier allow allowlisted allowed refused approve restricted disallowed safety pending waiting confirm confirmation user requested does want proceed tool use with been has policy workspace cwd path directory working current command commands failed error exit code status timed timeout delivery delivered sent terminal composer queued missing unavailable unknown cannot find not found agent role target recipient task lease stale active held usage option argument unrecognized invalid cli stdout stderr return rejected cancelled canceled due parallel sibling powershell bash intentionally interrupted approve don't granted ask interactive prompt this operation running mode call matching patterns explicit permissionerror inputvalidationerror stopped prevented responding hook pretooluse tool_use_error suggestion different approach needs manual intervention unable prohibited auto automatic could you doing do should said asked why already again previously still missed forgot meant wanted""".split())
def vocabulary(s):
    return " ".join(w for w in re.findall(r"[a-z_']+",s[:700].lower()) if w in WORDS)[:260]

def pairs(rows):
    frame=freeze()
    byfile=defaultdict(set)
    for r in rows:
        byfile[r["file"]].update((r["req"],r["line"]))
    payload={}
    for i,ns in byfile.items():
        _,rel,limit=frame[i]
        path=HOME/rel
        if not safe(path):raise ValueError("unsafe source")
        with path.open("rb") as f:
            n=0
            while ns and f.tell()<limit:
                b=f.readline(min(MAX_LINE+1,limit-f.tell()))
                if not b:break
                n+=1
                if len(b)>MAX_LINE:
                    while f.tell()<limit and not b.endswith(b"\n"):
                        b=f.readline(min(MAX_LINE,limit-f.tell()))
                        if not b:break
                    ns.discard(n)
                    continue
                if n not in ns:continue
                ns.remove(n)
                if not SECRET.search(b):payload[i,n]=json.loads(b)
    for r in rows:
        call=payload.get((r["file"],r["req"]),{})
        result=payload.get((r["file"],r["line"]),{})
        if r["agent"]=="claude":
            cs=[v for v in call.get("message",{}).get("content",[]) if isinstance(v,dict) and v.get("type")=="tool_use"]
            rs=[v for v in result.get("message",{}).get("content",[]) if isinstance(v,dict) and v.get("type")=="tool_result"]
            from common import key
            rr=next((v for v in rs if key("claude",v.get("tool_use_id"),"result")==r["id"]),{})
            cc=next((v for v in cs if v.get("id")==rr.get("tool_use_id")),{})
            args=cc.get("input",{})
            s=body(rr.get("content"))
        else:
            cc=call.get("payload",{})
            args=cc.get("arguments","")
            try:args=json.loads(args)
            except (ValueError,TypeError):args={}
            s=body(result.get("payload",{}).get("output"))
        yield r,args if isinstance(args,dict) else {},s

def dbread():
    db=sqlite3.connect((DATA/"events.sqlite").as_uri()+"?mode=ro",uri=True)
    db.row_factory=sqlite3.Row
    return db

if __name__=="__main__":
    from common import HOLD
    rows=list(dbread().execute("""with strata as (select *,row_number() over(partition by tool,family order by id) n from event
    where kind='result' and outcome='error' and ts<?) select * from strata where n<=3 order by tool,family""",(HOLD,)))
    for r,a,s in pairs(rows):
        print(r["id"],r["tool"],r["family"],r["signals"],vocabulary(s),inspect_text(s)[:100])
