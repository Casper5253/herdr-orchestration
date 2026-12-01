"""Schema-only schema inspection. Whitelist field names and type tags; exclude content."""
from common import *
from itertools import islice
from datetime import datetime
fields = set("type subtype timestamp time message sessionId session_id cwd role content usage id name input text tool_use_id toolUseResult toolUseID result is_error durationMs exitCode stdout stderr data payload call_id arguments output tool_name tool_input status state created_at updated_at messages parts info start end duration_ms".split())
tags=set("assistant user system summary progress result tool_use tool_result text thinking session_meta turn_context event_msg response_item function_call function_call_output custom_tool_call custom_tool_call_output token_count user_message agent_message task_started task_complete compact_boundary tool call human ai".split())
def shape(d):
    if not isinstance(d,dict):return type(d).__name__
    return sorted(fields.intersection(d))
def study():
    for ag in ("codex","claude"):
        found={}
        paths=[p for a,p in transcript_files() if a==ag]
        for p in paths[:6]:
            for _,r in islice(lines(p,Counter()),60):
                try:d=json.loads(r)
                except ValueError:continue
                typ=d.get("type","")
                if typ not in tags:continue
                v=d.get("payload",d.get("message",{}))
                sub=v.get("type") if isinstance(v,dict) else ""
                tag=(typ,sub if sub in tags else "")
                c=v.get("content") if isinstance(v,dict) else None
                found[tag]=(shape(d),shape(v),[shape(t) for t in c[:2]] if isinstance(c,list) else type(c).__name__,shape(d.get("toolUseResult")))
        print(ag,found)
    print("development dates",[(ag,p.name[:22] if ag=="codex" else datetime.fromtimestamp(p.stat().st_mtime).date().isoformat()) for ag,p in transcript_files()][:60])
    for p in sorted((HOME/"AppData/Roaming/devin/cli/transcripts").glob("*.json"))[:1]:
        for n,b in islice(lines(p,Counter()),12):
            safe_keys=re.findall(rb'^\s*"([a-z_]+)"\s*:',b)
            print("devin",n,len(b),[x.decode() for x in safe_keys if x.decode() in fields])
if __name__=="__main__":study()
