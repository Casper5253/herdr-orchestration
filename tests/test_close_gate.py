import copy
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from hx import close_seat as close_mod

BASE_LABELS = {'team':'dev','role':'sol2'}
REAL_HERDR_KEYS = {
    'address', 'argv', 'cols', 'created_ms', 'cwd', 'die_with_parent', 'exit_code', 'finished_ms',
    'foreground', 'identity', 'keep', 'labels', 'name', 'notify', 'parent', 'pid', 'reason',
    'records', 'reported', 'rm', 'rows', 'screen', 'signal', 'state', 'status', 'status_ms',
    'template', 'title', 'turn',
}
BASE_ROW = {
    'address':'t1','argv':['powershell.exe'],'cols':80,'created_ms':1,'cwd':'C:/repo',
    'die_with_parent':False,'exit_code':None,'finished_ms':None,
    'foreground':{'pid':100,'name':'powershell.exe','argv':['powershell.exe'],'cwd':'C:/repo'},
    'identity':'fixture-terminal','keep':False,'labels':BASE_LABELS,'name':'dev-sol2','notify':None,
    'parent':None,'pid':100,'reason':'restored','records':[],'reported':False,'rm':False,'rows':24,
    'screen':'','signal':None,'state':'live','status':{'state':'idle'},'status_ms':1,
    'template':None,'title':None,'turn':1,
}
OTHER = dict(BASE_ROW, address='t2', name='dev-sol1', pid=200, labels={'team':'dev','role':'sol1'})
PROMPT = 'noise' + chr(10) + 'PS C:' + chr(92) + 'repo>'


def row(**kw):
    out = {k:(dict(v) if isinstance(v,dict) else v) for k,v in BASE_ROW.items()}
    out['labels'] = dict(BASE_LABELS)
    out.update(kw)
    return out

def expected(**kw):
    out = {'address':'t1','name':'dev-sol2','pid':100,'created_ms':1,'cwd':'C:/repo',
           'session_id':None,'turn':0,'kind':None,'labels':dict(BASE_LABELS),'children':[],
           'reason':'empty-shell','decision_state':'empty-shell','captured_at':time.time()}
    out['snapshot']=close_mod.read_snapshot(row(),row(),out['reason'])
    out.update(kw)
    return out

class FakeHost:
    def __init__(self, first=None, final=None, after=None):
        self.first = first if first is not None else row()
        self.final = final if final is not None else row()
        self.after = after
        self.calls=[]; self.list_calls=0
    def _live_rows(self):
        self.list_calls += 1
        if self.list_calls >= 3 and self.after is not None:
            return self.after
        return [self.first if self.list_calls == 1 else self.final, dict(OTHER)]
    def _detail(self,address):
        source = self.first if self.list_calls <= 1 else self.final
        if source.get('address') != address: raise ValueError('missing detail')
        return dict(source)
    def read_address(self,address,lines):
        return SimpleNamespace(complete=True,text=PROMPT)
    def _run(self,*args,**kw):
        self.calls.append(args)
        return SimpleNamespace(returncode=0,stdout='',stderr='')

def inventory(rows=None):
    return lambda: rows if rows is not None else [{'ProcessId':100,'ParentProcessId':1},{'ProcessId':200,'ParentProcessId':1}]

def refusal(excinfo):
    return excinfo.value.field



def test_runner_hc_host_forwards_stdin_to_stand_in_hc_program(tmp_path):
    import sys
    recorder=tmp_path/'stdin.txt'
    script=tmp_path/'hc-stand-in.py'
    script.write_text(
        'import sys\n'
        'from pathlib import Path\n'
        'Path(sys.argv[1]).write_text(sys.stdin.read(), encoding="utf-8")\n',
        encoding='utf-8')
    cmd=tmp_path/'hc.cmd'
    cmd.write_text(
        '@echo off\n"' + str(Path(sys.executable)) + '" "' + str(script) + '" "' + str(recorder) + '" %*\n',
        encoding='utf-8')
    h=close_mod.RunnerHcHost(executable=str(cmd))
    result=h._run('ls','--json',stdin_text='secret-stdin')
    assert result.returncode==0
    assert recorder.read_text(encoding='utf-8')=='secret-stdin'

def test_fixture_rows_keep_the_real_herdr_key_contract():
    assert set(BASE_ROW) == REAL_HERDR_KEYS
    assert not {'generation', 'restored'} & set(BASE_ROW)


def test_cpu_limit_wrapped_empty_shell_close_uses_real_shell_leaf():
    wrapped=copy.deepcopy(row())
    wrapped['argv']=['python','C:/repo/team/cpu_limit.py','--state','C:/repo/.hx/cpu-limit','start','--record','C:/repo/.hx/cpu-limit/r.json','--','powershell.exe']
    wrapped['foreground']={'pid':103,'name':'powershell.exe','argv':['powershell.exe'],'cwd':'C:/repo'}
    rows=[
        {'ProcessId':100,'ParentProcessId':1,'Name':'python.exe'},
        {'ProcessId':103,'ParentProcessId':100,'Name':'powershell.exe'},
        {'ProcessId':200,'ParentProcessId':1,'Name':'powershell.exe'},
    ]
    inv=inventory(rows)
    record=close_mod.capture_close_record(FakeHost(first=wrapped),'t1','empty-shell',inventory=inv)
    assert record['children']==[103]
    close_mod.close_seat(record,host=FakeHost(first=wrapped,final=wrapped,after=[dict(OTHER)]),inventory=inv)


def test_cpu_limit_wrapped_empty_shell_with_an_extra_program_refuses():
    wrapped=copy.deepcopy(row())
    wrapped['argv']=['python','C:/repo/team/cpu_limit.py','--state','C:/repo/.hx/cpu-limit','start','--record','C:/repo/.hx/cpu-limit/r.json','--','powershell.exe']
    wrapped['foreground']={'pid':103,'name':'powershell.exe','argv':['powershell.exe'],'cwd':'C:/repo'}
    rows=[
        {'ProcessId':100,'ParentProcessId':1,'Name':'python.exe'},
        {'ProcessId':103,'ParentProcessId':100,'Name':'powershell.exe'},
        {'ProcessId':104,'ParentProcessId':100,'Name':'node.exe'},
        {'ProcessId':200,'ParentProcessId':1,'Name':'powershell.exe'},
    ]
    inv=inventory(rows)
    record=close_mod.capture_close_record(FakeHost(first=wrapped),'t1','empty-shell',inventory=inv)
    with pytest.raises(close_mod.CloseRefusal) as e:
        close_mod.close_seat(record,host=FakeHost(first=wrapped,final=wrapped),inventory=inv)
    assert refusal(e)=='foreground'


def test_working_word_inside_idle_conversation_is_not_busy_proof():
    r=reason_row('idle')
    r['status']={'app':'opencode','state':'idle'}
    r['foreground']={'pid':100,'name':'opencode.exe','argv':['opencode.exe'],'cwd':'C:/repo'}
    snapshot=close_mod.read_snapshot(r,r,'idle')
    exp={'address':r['address'],'name':r['name'],'pid':r['pid'],'created_ms':r['created_ms'],'cwd':r['cwd'],
         'labels':dict(r['labels']),'children':[],'reason':'idle','decision_state':'idle','captured_at':time.time(),
         'snapshot':snapshot,'session_id':snapshot['session_id'],'turn':snapshot['turn'],'kind':snapshot['kind']}
    screen=(Path(__file__).parent/'fixtures'/'q1858-opencode-idle.txt').read_text(encoding='utf-8')
    screen='The previous task is working through a summary\n'+screen
    h=FakeHost(first=r,final=dict(r))
    h.read_address=lambda address,lines: SimpleNamespace(complete=True,text=screen)
    result=close_mod.close_seat(exp,host=h,inventory=inventory(),pretend=True)
    assert result['outcome']=='pretend'

def test_empty_shell_positive_close_exactly_once_and_readback():
    h=FakeHost(after=[dict(OTHER)])
    result=close_mod.close_seat(expected(),host=h,inventory=inventory())
    assert result['outcome']=='closed'
    assert h.calls == [('kill','t1')]

def test_close_address_cli_captures_and_closes_through_shared_gate(monkeypatch):
    class CliHost:
        def __init__(self):
            self.killed = False
            self.calls = []
        def _live_rows(self):
            rows = [dict(OTHER)]
            if not self.killed:
                rows.insert(0, row())
            return rows
        def _detail(self, address):
            if self.killed or address != 't1':
                raise ValueError('missing detail')
            detail = row()
            detail['process_list'] = [{'ProcessId':100,'ParentProcessId':1},{'ProcessId':200,'ParentProcessId':1}]
            return detail
        def read_address(self, address, lines):
            return SimpleNamespace(complete=True, text=PROMPT)
        def _run(self, *args, **kw):
            self.calls.append(args)
            if args == ('kill', 't1'):
                self.killed = True
            return SimpleNamespace(returncode=0, stdout='', stderr='')

    fake = CliHost()
    monkeypatch.setattr(close_mod, 'RunnerHcHost', lambda executable='hc': fake)
    monkeypatch.setattr(close_mod, '_own_process_chain', lambda: set())

    code, result = close_mod.close_address_cli('t1', 'empty-shell')

    assert code == 0
    assert result['outcome'] == 'closed'
    assert fake.calls == [('kill', 't1')]


def test_close_address_cli_refusal_closes_nothing(monkeypatch):
    class Host:
        def __init__(self): self.calls = []
        def _live_rows(self): return [row(created_ms=None), dict(OTHER)]
        def _detail(self, address):
            detail = row()
            detail['process_list'] = [{'ProcessId':100,'ParentProcessId':1},{'ProcessId':200,'ParentProcessId':1}]
            return detail
        def read_address(self, address, lines): return SimpleNamespace(complete=True, text=PROMPT)
        def _run(self, *args, **kw):
            self.calls.append(args)
            return SimpleNamespace(returncode=0, stdout='', stderr='')

    fake = Host()
    monkeypatch.setattr(close_mod, 'RunnerHcHost', lambda executable='hc': fake)
    monkeypatch.setattr(close_mod, '_own_process_chain', lambda: set())

    code, result = close_mod.close_address_cli('t1', 'empty-shell')

    assert code == 2
    assert result['outcome'] == 'refused'
    assert result['refusal_field'] == 'created_ms'
    assert fake.calls == []


def test_pretend_never_closes():
    h=FakeHost()
    assert close_mod.close_seat(expected(),host=h,inventory=inventory(),pretend=True)['outcome']=='pretend'
    assert h.calls == []

@pytest.mark.parametrize('field,value', [
    ('pid',101),('created_ms',2),('turn',4),('cwd','C:/other'),
])
def test_identity_change_refuses_before_close(field,value):
    h=FakeHost(final=row(**{field:value}))
    with pytest.raises(close_mod.CloseRefusal) as e:
        close_mod.close_seat(expected(),host=h,inventory=inventory())
    assert refusal(e)==field
    assert h.calls == []

@pytest.mark.parametrize('labels', [{}, {'team':'dev','role':'sol1'}])
def test_labels_removed_or_changed_refuse(labels):
    h=FakeHost(final=row(labels=labels))
    with pytest.raises(close_mod.CloseRefusal) as e:
        close_mod.close_seat(expected(),host=h,inventory=inventory())
    assert refusal(e)=='labels'
    assert h.calls == []

def test_new_child_refuses():
    h=FakeHost()
    inv=inventory([{'ProcessId':100,'ParentProcessId':1},{'ProcessId':200,'ParentProcessId':1},{'ProcessId':300,'ParentProcessId':100}])
    with pytest.raises(close_mod.CloseRefusal) as e:
        close_mod.close_seat(expected(),host=h,inventory=inv)
    assert refusal(e)=='children'
    assert h.calls == []

def test_pidless_inventory_row_refuses():
    h=FakeHost()
    inv=inventory([{'ProcessId':100,'ParentProcessId':1},{'ParentProcessId':100}])
    with pytest.raises(close_mod.CloseRefusal) as e:
        close_mod.close_seat(expected(),host=h,inventory=inv)
    assert refusal(e)=='processes'
    assert h.calls == []

def test_missing_root_inventory_refuses():
    h=FakeHost()
    with pytest.raises(close_mod.CloseRefusal) as e:
        close_mod.close_seat(expected(),host=h,inventory=inventory([{'ProcessId':200,'ParentProcessId':1}]))
    assert refusal(e)=='processes'
    assert h.calls == []

@pytest.mark.parametrize('screen', ['PS C:' + chr(92) + 'repo> echo >','C:' + chr(92) + 'repo>',''])
def test_prompt_text_or_cmd_or_missing_prompt_refuses(screen):
    h=FakeHost(); h.read_address=lambda a,l: SimpleNamespace(complete=True,text=screen)
    with pytest.raises(close_mod.CloseRefusal) as e:
        close_mod.close_seat(expected(),host=h,inventory=inventory())
    assert refusal(e)=='screen_text'
    assert h.calls == []

def test_old_record_refuses():
    with pytest.raises(close_mod.CloseRefusal) as e:
        close_mod.close_seat(expected(captured_at=time.time()-61),host=FakeHost(),inventory=inventory())
    assert refusal(e)=='age'

def test_lead_self_parent_and_cloud_refuse_before_read():
    for exp,field in [
        (expected(labels={'team':'dev','role':'lead'}),'labels'),
    ]:
        with pytest.raises(close_mod.CloseRefusal):
            close_mod.close_seat(exp,host=FakeHost(),inventory=inventory())
    with pytest.raises(close_mod.CloseRefusal) as e:
        close_mod.close_seat(expected(labels={'team':'dev','role':'lead'}),host=FakeHost(),inventory=inventory())
    with pytest.raises(close_mod.CloseRefusal) as e:
        close_mod.close_seat(expected(),host=FakeHost(),inventory=inventory(),own_terminal='t1')
    assert refusal(e)=='self'
    with pytest.raises(close_mod.CloseRefusal) as e:
        close_mod.close_seat(expected(),host=FakeHost(),inventory=inventory(),own_pids={100})
    assert refusal(e)=='parent'

def test_other_seat_vanishing_after_close_is_postclose_error():
    h=FakeHost(after=[])
    with pytest.raises(close_mod.PostCloseError):
        close_mod.close_seat(expected(),host=h,inventory=inventory())
    assert h.calls == [('kill','t1')]

def test_expected_seat_still_live_after_close_is_postclose_error():
    h=FakeHost(after=[row(),dict(OTHER)])
    with pytest.raises(close_mod.PostCloseError):
        close_mod.close_seat(expected(),host=h,inventory=inventory())
    assert h.calls == [('kill','t1')]

def test_missing_detail_pid_is_not_positive_absence_and_never_closes():
    h=FakeHost()
    def detail(address):
        d=dict(row()); d.pop('pid',None); return d
    h._detail=detail
    with pytest.raises(close_mod.CloseRefusal) as e:
        close_mod.close_seat(expected(),host=h,inventory=inventory())
    assert refusal(e)=='pid' and h.calls==[]

def test_missing_roster_created_ms_is_not_positive_absence_and_never_closes():
    missing=row(); missing.pop('created_ms',None)
    h=FakeHost(first=missing,final=missing)
    with pytest.raises(close_mod.CloseRefusal) as e:
        close_mod.close_seat(expected(),host=h,inventory=inventory())
    assert refusal(e)=='created_ms' and h.calls==[]

def test_missing_turn_is_not_positive_absence_and_never_closes():
    missing=row(); missing.pop('turn',None)
    h=FakeHost(first=missing,final=missing)
    with pytest.raises(close_mod.CloseRefusal) as e:
        close_mod.close_seat(expected(),host=h,inventory=inventory())
    assert refusal(e)=='turn' and h.calls==[]

def test_unrestored_shell_never_closes():
    unrestored=row(reason=None, template=None)
    exp=expected()
    exp['snapshot']=close_mod.read_snapshot(unrestored,unrestored,'empty-shell')
    h=FakeHost(first=unrestored,final=dict(unrestored))
    with pytest.raises(close_mod.CloseRefusal) as e:
        close_mod.close_seat(exp,host=h,inventory=inventory())
    assert refusal(e)=='restored' and h.calls==[]

def test_node_foreground_never_closes():
    changed=row(foreground={'pid':100,'name':'node.exe'})
    h=FakeHost(first=changed,final=changed)
    with pytest.raises(close_mod.CloseRefusal) as e:
        close_mod.close_seat(expected(),host=h,inventory=inventory())
    assert refusal(e)=='foreground' and h.calls==[]

def test_missing_or_inconsistent_busy_state_never_closes():
    missing=row(); missing.pop('status',None)
    for changed in (missing,row(status={'state':'busy'})):
        h=FakeHost(first=changed,final=changed)
        with pytest.raises(close_mod.CloseRefusal) as e:
            close_mod.close_seat(expected(),host=h,inventory=inventory())
        assert refusal(e)=='status_state' and h.calls==[]

def test_nonzero_close_after_attempt_is_postclose_halt_not_refusal():
    h=FakeHost(after=[dict(OTHER)])
    def run(*args,**kw):
        h.calls.append(args)
        return SimpleNamespace(returncode=1,stdout='',stderr='no')
    h._run=run
    with pytest.raises(close_mod.PostCloseError):
        close_mod.close_seat(expected(),host=h,inventory=inventory())
    assert h.calls==[('kill','t1')]

def snapshot_spec():
    spec=dict(close_mod.BASE_SNAPSHOT_SPEC); spec.update(close_mod.REASON_SNAPSHOT_SPEC['empty-shell'])
    return spec

def mutate_value(source, field, mode):
    target='status' if field=='status_state' else field
    if mode=='removed':
        if field=='status_state': source.pop('status',None)
        else: source.pop(field,None)
        return
    value=None if mode=='null' else ('' if mode=='empty' else ('wrong' if mode=='wrong_type' else 'changed'))
    if mode=='wrong_type' and field in {'labels','foreground'}: value='wrong'
    if mode=='wrong_type' and field in {'pid','created_ms','turn'}: value='wrong'
    if mode=='empty' and field in {'labels','foreground'}: value={}
    if mode=='empty' and field in {'pid','created_ms','turn'}: value=0
    if mode=='changed':
        old=source.get(target)
        value=(old or 0)+1 if isinstance(old,(int,float)) and not isinstance(old,bool) else ({} if isinstance(old,dict) else 'changed')
    if field=='status_state':
        source['status']={'state':value}
    else:
        source[target]=value

def generated_cases():
    cases=[]
    for field,(types,nullable) in snapshot_spec().items():
        if field in close_mod.DERIVED_SNAPSHOT_SPEC:
            continue
        for mode in ('removed','empty','wrong_type','changed') + (() if nullable else ('null',)):
            for reading in ('first','final'):
                for source in ('roster','detail'):
                    cases.append((field,mode,reading,source))
    return cases

@pytest.mark.parametrize('field,mode,reading,source', generated_cases())
def test_generated_incomplete_or_changed_snapshot_never_closes(field,mode,reading,source):
    first=row(); final=row()
    target=first if reading=='first' else final
    detail_only={}
    if source=='roster': mutate_value(target,field,mode)
    else: detail_only[field]=(mode,reading)
    h=FakeHost(first=first,final=final)
    if source=='roster':
        h._detail=lambda address: dict(row())
    if source=='detail':
        original=h._detail
        def detail(address):
            d=original(address)
            if (reading=='first' and h.list_calls<=1) or (reading=='final' and h.list_calls>1):
                mutate_value(d,field,mode)
            return d
        h._detail=detail
    with pytest.raises(close_mod.CloseRefusal) as e:
        close_mod.close_seat(expected(),host=h,inventory=inventory())
    assert refusal(e)==field
    assert h.calls==[]

def reason_row(reason):
    r=row(reason=None, template=None)
    if reason in {'idle','retired'}:
        r.update(turn=1, status={'app':'codex','state':'idle'},
                 foreground={'pid':100,'name':'codex.exe','argv':['codex.exe'],'cwd':'C:/repo'})
    if reason == 'empty-shell':
        r['reason'] = 'restored'
    if reason=='setup':
        r['labels']={'purpose':'setup','setup_id':'s1'}
    return r

def reason_expected(reason):
    r=reason_row(reason)
    snapshot=close_mod.read_snapshot(r,r,reason)
    labels=dict(r['labels'])
    e={'address':r['address'],'name':r['name'],'pid':r['pid'],'created_ms':r['created_ms'],'cwd':r['cwd'],
       'labels':labels,'children':[],'reason':reason,'decision_state':reason,
       'captured_at':time.time(),'snapshot':snapshot}
    if reason!='setup': e.update(session_id=snapshot['session_id'],turn=snapshot['turn'],kind=snapshot['kind'])
    else: e['setup_id']='s1'
    return e

def all_reason_cases():
    cases=[]
    for reason in ['empty-shell','setup','idle','retired']:
        spec=dict(close_mod.BASE_SNAPSHOT_SPEC, **close_mod.REASON_SNAPSHOT_SPEC[reason])
        for field,(types,nullable) in spec.items():
            if field in close_mod.DERIVED_SNAPSHOT_SPEC:
                continue
            for mode in ('removed','empty','wrong_type','changed') + (() if nullable else ('null',)):
                cases.append((reason,field,mode))
    return cases

@pytest.mark.parametrize('reason,field,mode', all_reason_cases())
def test_generated_snapshot_mutations_all_reasons_never_close(reason,field,mode):
    first=reason_row(reason); final=reason_row(reason)
    mutate_value(first,field,mode)
    h=FakeHost(first=first,final=final)
    h._detail=lambda address: dict(reason_row(reason))
    with pytest.raises(close_mod.CloseRefusal) as e:
        close_mod.close_seat(reason_expected(reason),host=h,inventory=inventory())
    assert refusal(e)==field
    assert h.calls==[]

def test_setup_node_foreground_never_closes():
    mutated=reason_row('setup') | {'foreground':{'pid':100,'name':'node.exe'}}
    h=FakeHost(first=mutated,final=dict(mutated))
    with pytest.raises(close_mod.CloseRefusal) as e:
        close_mod.close_seat(reason_expected('setup'),host=h,inventory=inventory())
    assert refusal(e)=='foreground'
    assert h.calls==[]


def test_q3500_probe_recording_is_the_terminal_root_helper_shape():
    recording_path = Path(__file__).parent / 'fixtures' / 'q3500_limit_probe_recording.json'
    recording = __import__('json').loads(recording_path.read_text(encoding='utf-8'))
    detail = __import__('json').loads(next(step['stdout'] for step in recording['transcript']
                                          if step['cmd'][:2] == ['hc', 'get']))
    assert close_mod._cpu_limit_wrapped(detail['argv'])
    assert detail['argv'][detail['argv'].index('--') + 2].endswith('probe_agent.py')
    assert detail['pid'] != recording['evidence']['record']['pid']
    assert detail['exit_code'] == 42
