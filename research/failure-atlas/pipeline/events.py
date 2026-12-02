"""Adapter for Claude and Codex JSONL. Keep only closed-vocabulary observations."""
from datetime import datetime, timezone
from collections import defaultdict
import sqlite3
from common import *
from frame import freeze

TOOLS = set("bash powershell exec_command exec apply_patch edit write read grep glob agent task webfetch websearch write_stdin wait notebookedit skill todowrite".split())
PROJECT_NAMES = sorted({p.name for p in PROJECTS.iterdir() if p.is_dir() and safe(p) and not p.name.startswith(".")},key=len,reverse=True)
def project(cwd):
    parts=re.split(r"[\\/]",str(cwd))
    for name in PROJECT_NAMES:
        if name.lower() in (s.lower() for s in parts):
            stem=re.sub(r"-(?:q\d+.*|worktrees|[ab]\d+)$","",name,flags=re.I)
            if stem.startswith("herdr-orchestration") or stem.startswith(("hxo-","hx-q")):return "herdr-orchestration"
            if stem.startswith("agent-memory"):return "agent-memory"
            return "Jotarium" if stem=="todo-rpg" else stem
    return "unattributed"

def timestamp(s):
    if not isinstance(s,str):return ""
    try:
        d=datetime.fromisoformat(s.replace("Z","+00:00"))
        if d.tzinfo is None:return ""
        return d.astimezone(timezone.utc).isoformat(timespec="milliseconds")[:23]
    except ValueError:return ""

def body(v):
    if isinstance(v,str):return v
    if isinstance(v,list):return "\n".join(x.get("text","") for x in v if isinstance(x,dict) and isinstance(x.get("text"),str))
    return ""

def toolname(s):
    t=str(s).lower().rsplit(".",1)[-1]
    return t if t in TOOLS else "other"

def family(s):
    match=re.match(r"(?i)^\s*(?:(?:cd|set-location)\s+.{1,160}?(?:&&|;)\s*)?(?:&\s*)?([a-z][a-z0-9._-]+)",s)
    t=match[1].lower() if match else ""
    return t if t in set("git hx hc herdr python python3 py node npm npx pnpm pytest uv rg cat grep ls bash pwsh powershell echo get-content get-childitem test-path opencode mem curl sed find cd mkdir".split()) else "other"

SEND=re.compile(r"(?im)(?:^|[;|&\n(]\s*)\s*(?:&\s+)?hx(?:\.exe)?\s+say\s+(?:[a-z][\w.-]*)(?=\s|$)")
RECEIPT=re.compile(r"(?im)^.{0,80}?->\s*[\w.-]+:\s*uncertain\s*\(sent;\s*no [a-z -]{1,40} evidence\)\s*$")
REFUSAL=re.compile(r"(?i)^\s*(?:<tool_use_error>\s*)?permission for this action was denied by the claude code auto mode classifier\b")
def request(v):
    if isinstance(v,str):
        try:v=json.loads(v)
        except ValueError:v={"cmd":v}
    if not isinstance(v,dict):v={}
    cmd=str(v.get("command",v.get("cmd","")))
    path=str(v.get("file_path",v.get("path","")))
    return {"send": bool(SEND.search(cmd)), "family":family(cmd),"test":bool(re.search(r"(?i)(?:^|[;&|\s])(?:pytest|vitest|playwright test|npm (?:run )?(?:test|check)|unittest)(?:\s|$)",cmd)),
            "path":bool(path),"cwd":project(v.get("workdir","")), "sig":key(cmd,path,v.get("old_string","")) if cmd or path else ""}

# Diagnostic evidence codes are descriptive features. Detector eligibility is a separate stage.
DIAG = {
 "missing_cmd":r"(?:is not recognized as (?:the name of|an internal)|(?:^|\n)[^\n]{0,140}: (?:command not found|not found)(?:\n|$)|CommandNotFoundException)",
 "edit_missing":r"(?:String to replace not found in file|old_string.{0,60}not found|Failed to find expected lines|apply_patch verification failed|Could not find the specified (?:old_string|text))",
 "read_first":r"(?:File has not been read yet|must read (?:the |this )?file before|read (?:the )?file first before writing)",
 "stale":r"(?:File has been modified since read|File has been unexpectedly modified|file has changed since (?:it was|last) read)",
 "parallel_cancel":r"(?:Cancelled: parallel tool call|cancelled due to error in sibling|Sibling tool call errored|cancelled because.{0,80}parallel)",
 "size_read":r"(?:exceeds maximum allowed tokens|exceeds the maximum allowed tokens|exceeds maximum allowed size|File content.{0,70}exceeds maximum)",
 "unicode":r"(?:Unicode(?:Encode|Decode)Error:|charmap.{0,18}codec can't (?:encode|decode))",
 "syntax":r"(?:ParserError:|was unexpected at this time|syntax error near unexpected token|The token .{1,12} is not a valid statement separator|Missing expression after|Unexpected token .{1,80} in expression or statement)",
 "guard":r"(?:Permission to use .{1,70} has been denied|requires approval|denied by (?:policy|rule)|rejected by (?:the )?user|permission prompt|Permission denied|Access is denied|approval policy is)",
 "sandbox":r"(?:windows sandbox.{0,60}(?:setup|spawn).{0,60}(?:failed|timed out)|sandbox setup.{0,50}(?:failed|timed out)|CreateProcessAsUserW failed)",
 "missing_path":r"(?:File does not exist|No such file or directory|Cannot find path.{1,180}because it does not exist|The system cannot find the (?:file|path) specified|FileNotFoundError:)",
 "bad_args":r"(?:InputValidationError|invalid tool parameters|Invalid tool parameters|unexpected keyword argument|required parameter .{0,50} is missing)",
 "timeout":r"(?:command timed out|timed out after|TimeoutExpired:|Test timed out in|exceeded (?:the )?timeout)",
 "git_trust":r"detected dubious ownership in repository",
 "test_fail":r"(?:\d+ failed[, ]|FAIL(?:ED)?\s+(?:tests?[/\\]|src[/\\])|Tests\s+\d+ failed)",
 "no_change":r"(?:No changes to make|old_string and new_string are exactly the same)",
 "multiple":r"(?:Found \d+ matches of the string to replace|multiple matches.{0,60}old_string)",
}
PAT = {k:re.compile(v,re.I|re.M) for k,v in DIAG.items()}
def signals(s):
    return ",".join(k for k,p in PAT.items() if p.search(s[:16000]))
def inspect_text(s):
    # Review projection. Keep words from a public diagnostic vocabulary in order.
    allowed=set("""error warning invalid parameter required missing supplied arguments input validation tool use call calls failed failure successful exit code file directory does not exist cannot find path system specified no such command found unknown is recognized as the name of a cmdlet function script executable program check spelling if included verify correct try again not internal or external operable batch permission denied rejected approval policy user allowed read has been yet before writing editing must first use instead existing string to replace in found expected lines multiple matches exactly same old new since modified unexpectedly subprocess stdout stderr utf encode decode charmap codec unicode character position traceback parser syntax unexpected token expression statement separator bash line powershell python git npm hx hc node pytest write edit read shell no output timed timeout after seconds exceeded maximum content tokens size limit offset smaller range pagination fewer requested pages unavailable parallel cancelled canceled sibling errored other due another operation was unsuccessful error occurred calling tool attempting relative absolute working current requested returned invocation terminated with status result verification patch apply hunk context match old_string new_string required parameter commandnotfoundexception filenotfounderror unicodeencodeerror unicodedecodeerror permissionerror inputvalidationerror interrupted allowed exhausted test tests passed failed runtime exception version installed location directory create result unsuccessful did you mean appropriate changed since it was most recent running cannot reading contents modified read again multiple found matches replace all line endings invalid original actual expected""".split())
    words=re.findall("[a-zA-Z_]+|[0-9]+",s[:16000].lower())
    return " ".join(w if not w.isdigit() else "#" for w in words if w in allowed or w.isdigit())[:520]

SCHEMA="""CREATE TABLE event(id TEXT PRIMARY KEY, agent TEXT, project TEXT, session TEXT, ts TEXT, kind TEXT, file INT, line INT, req INT, tool TEXT, family TEXT, outcome TEXT, signals TEXT, elapsed REAL, duration REAL, tokens INT, test INT, sig TEXT, context TEXT)"""
def make_db(path):
    DATA.mkdir(exist_ok=True)
    db=sqlite3.connect(path)
    db.execute("PRAGMA temp_store=MEMORY")
    db.execute("DROP TABLE IF EXISTS event")
    db.execute(SCHEMA)
    return db

def ingest(db,frame):
    counts=Counter()
    for idx,(agent,rel,size) in enumerate(frame):
        if agent not in ("claude","codex"):continue
        path=HOME/rel
        pending={}
        proj="unattributed"
        session=key(agent,path.stem)
        for n,raw in lines(path,counts,size):
            try:d=json.loads(raw)
            except (ValueError,RecursionError):counts["invalid_json"]+=1;continue
            if not isinstance(d,dict):continue
            ts=timestamp(d.get("timestamp"))
            if not ts or ts>=END:continue
            typ=d.get("type")
            pay=d.get("payload",{})
            msg=d.get("message",{})
            if not isinstance(pay,dict) or not isinstance(msg,dict):continue
            cwd=d.get("cwd") or pay.get("cwd")
            if cwd:proj=project(cwd)
            def add(kind,*,ident="",req=0,tool="",fam="",out="",sg="",elapsed=None,duration=None,tokens=None,test=False,sig="",context="",pr=None):
                eid=key(agent,ident,kind) if ident else key(agent,rel,n,kind)
                db.execute("INSERT OR IGNORE INTO event VALUES ("+",".join("?"*19)+")",(eid,agent,pr or proj,session,ts,kind,idx,n,req,tool,fam,out,sg,elapsed,duration,tokens,int(test),sig,context))
            def start(id,name,v):
                if not id:return
                t=toolname(name)
                m=request(v)
                if m["cwd"]=="unattributed":m["cwd"]=proj
                pending[id]=(n,ts,t,m)
                add("call",ident=id,tool=t,fam=m["family"],sig=m["sig"],test=m["test"],pr=m["cwd"])
            def finish(id,s,bad=None,dur=None):
                if id not in pending:counts["orphan_results"]+=1;return
                rn,rt,t,m=pending.pop(id)
                code=re.search(r"(?im)^(?:Exit code|Process exited with code)[: ]+(-?\d+)\b",s[:1000])
                if code:bad=int(code[1])!=0
                if re.match(r"(?is)^\s*(?:<tool_use_error>|Error:|Error executing tool|exec_command failed:)",s):bad=True
                outcome="error" if bad else ("ok" if bad is False else "unknown")
                flags=[]
                if m["send"] and "uncertain" in s.lower() and RECEIPT.search(s):
                    flags.append("uncertain_send")
                if REFUSAL.match(s):
                    flags.append("policy_refusal")
                diag=signals(s) if bad is not False else ""
                sg=",".join(flags+([diag] if diag else []))
                elapsed=(datetime.fromisoformat(ts)-datetime.fromisoformat(rt)).total_seconds()
                wall=re.search(r"(?im)^Wall time:\s*([0-9.]+)\s*seconds",s[:500])
                if wall:dur=float(wall[1])
                add("result",ident=id,req=rn,tool=t,fam=m["family"],out=outcome,sg=sg,elapsed=elapsed if elapsed>=0 else None,duration=dur,tokens=None,test=m["test"],sig=m["sig"],pr=m["cwd"])
            def utterance(s):
                if not s.strip():return
                bridge=bool(re.search(r"(?im)^\s*(?:\[team|<system|<local-command|<task-notification|# AGENTS\.md|<environment_context|This session is being continued|<command-|You are a |{\s*\"|<user_query)",s))
                cue=bool(re.search(r"(?i)\b(?:i (?:already|explicitly) (?:said|asked|told)|i (?:told|asked) you (?:to|not)|as i said|i said not to|why (?:did|didn't|are|haven't) you|you (?:still |again )?(?:missed|forgot)|stop (?:doing|asking)|that's not what i)\b",s[:1800]))
                add("relay" if bridge else "user",sg="correction_cue" if cue and not bridge else "")
            if agent=="claude":
                content=msg.get("content")
                if typ=="system" and d.get("subtype")=="compact_boundary":add("compaction")
                if typ=="assistant":
                    u=msg.get("usage",{})
                    if msg.get("id") and isinstance(u,dict) and isinstance(u.get("output_tokens"),int):
                        add("usage",ident=msg["id"],tokens=u["output_tokens"])
                if typ=="user" and isinstance(content,str):utterance(content)
                if isinstance(content,list):
                    for b in content:
                        if not isinstance(b,dict):continue
                        if typ=="assistant" and b.get("type")=="tool_use":start(b.get("id"),b.get("name"),b.get("input"))
                        elif typ=="user" and b.get("type")=="tool_result":
                            r=d.get("toolUseResult",{})
                            dur=r.get("durationMs") if isinstance(r,dict) else None
                            finish(b.get("tool_use_id"),body(b.get("content")),bool(b.get("is_error",False)),dur/1000 if isinstance(dur,(float,int)) else None)
                        elif typ=="user" and b.get("type")=="text":utterance(body([b]))
                        elif typ=="assistant" and b.get("type")=="text" and re.search(r"(?i)\b(?:all tests pass|verified|status: done|implementation complete)\b",body([b])[:2000]):add("claim")
            elif typ=="response_item":
                sub=pay.get("type")
                if sub in ("function_call","custom_tool_call"):start(pay.get("call_id"),pay.get("name"),pay.get("arguments",pay.get("input")))
                elif sub in ("function_call_output","custom_tool_call_output"):finish(pay.get("call_id"),body(pay.get("output")))
            elif typ=="event_msg":
                if pay.get("type")=="user_message":utterance(body(pay.get("message")))
                if pay.get("type")=="token_count":
                    u=(pay.get("info") or {}).get("last_token_usage") or {}
                    if isinstance(u.get("output_tokens"),int):add("usage",tokens=u["output_tokens"])
            elif typ=="compacted":add("compaction")
        db.commit()
    return counts

def rebuild():
    path=DATA/"events.next.sqlite"
    db=make_db(path)
    try:
        counts=ingest(db,freeze())
        if db.execute("PRAGMA integrity_check").fetchone()[0]!="ok":
            raise ValueError("Invalid event database")
    finally:
        db.close()
    path.replace(DATA/"events.sqlite")
    put(DATA/"exclusions.json",counts)

if __name__=="__main__":
    rebuild()
