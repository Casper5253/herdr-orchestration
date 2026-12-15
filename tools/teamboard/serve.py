"""Team board server: serves the live board page and board.json on 127.0.0.1.

Each /board.json request runs the collector. When collection fails the last
good snapshot is served with stale=true so the page keeps its data and shows a
stale badge. The page refreshes every 15 seconds without reloading.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

sys.path.insert(0, str(Path(__file__).resolve().parent))

import collect
from jotarium_adapter import JotariumAdapter, JotariumAdapterError

HOST = "127.0.0.1"
PORT = 4190
REFRESH_SECONDS = 15

BOARD_HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Team board</title>
<style>
*{box-sizing:border-box;margin:0;padding:0}
html,body{min-height:100%}
body{background:#f4f1e9;color:#1b2530;font-family:"Segoe UI Variable","Segoe UI",system-ui,sans-serif;padding:18px 26px 26px}
header{display:flex;align-items:center;justify-content:space-between;gap:16px;margin-bottom:12px}
.brand{display:flex;align-items:baseline;gap:12px}
h1{font-size:22px;font-weight:700;letter-spacing:-.015em}
.sublabel{font-size:12px;color:#746d60}
.statusline{display:flex;align-items:center;gap:8px;font-size:12px;color:#5c574d}
.dot{width:8px;height:8px;border-radius:50%;flex:none}
.dot.live{background:#15803d;box-shadow:0 0 0 3px rgba(21,128,61,.13)}
.dot.stale{background:#d97706;box-shadow:0 0 0 3px rgba(217,119,6,.16)}
.dot.idle{background:#98a2ad}
.dot.working{background:#15803d}
.badge{display:inline-flex;align-items:center;gap:6px;font-size:11px;font-weight:700;border-radius:99px;padding:4px 9px;border:1px solid #d8d2c5;background:#fbf9f4;color:#4f4a41}
.badge.stale{background:#fdf1df;border-color:#f0c68a;color:#a14b07}
.tabs{display:flex;gap:4px;background:#e9e4d8;border-radius:9px;padding:3px}
.tab{border:none;background:transparent;font:inherit;font-size:12.5px;font-weight:650;color:#655f55;padding:6px 13px;border-radius:7px;cursor:pointer}
.tab.active{background:#fbf9f4;color:#17202b;box-shadow:0 1px 2px rgba(0,0,0,.08)}
.strip{display:flex;gap:8px;overflow:hidden;padding-bottom:2px;margin-bottom:14px;flex-wrap:wrap}
.chip{display:flex;align-items:center;gap:8px;background:#fbf9f4;border:1px solid #dcd6c9;border-radius:10px;padding:7px 10px;min-width:0;box-shadow:0 1px 2px rgba(20,20,20,.03)}
.chip.warn{border-color:#e5be80;background:#fdf5e7}
.chip .who{font-weight:700;font-size:12.5px;white-space:nowrap}
.chip .ref{font-family:Consolas,"Cascadia Mono",monospace;font-size:10.5px;font-weight:700;color:#1d4ed8;background:#e7eefc;border:1px solid #cfdcf7;border-radius:4px;padding:1px 4px;white-space:nowrap}
.chip .pct{font-size:11px;font-weight:700;color:#0f665f;font-variant-numeric:tabular-nums;white-space:nowrap}
.chip .age{font-size:10.5px;color:#7a7366;white-space:nowrap}
.chip .state{font-size:10px;font-weight:700;text-transform:uppercase;letter-spacing:.04em;color:#6b7580}
.chip.isworking .state{color:#15803d}
.mini{width:44px;height:4px;background:#e7e1d5;border-radius:99px;overflow:hidden;flex:none}
.mini i{display:block;height:100%;background:#0f766e;border-radius:99px}
.panel{background:#fbf9f4;border:1px solid #dcd6c9;border-radius:13px;overflow:hidden;box-shadow:0 1px 3px rgba(30,25,15,.04)}
.panelhead{display:flex;justify-content:space-between;align-items:center;padding:10px 16px;border-bottom:1px solid #e6e0d4;background:#f7f3eb}
.kicker{font-size:10px;letter-spacing:.13em;text-transform:uppercase;color:#7a7366;font-weight:700}
.sub{font-size:11.5px;color:#7a7366}
.proj{display:grid;grid-template-columns:230px 1fr;gap:18px;padding:13px 16px;border-bottom:1px solid #e6e0d4}
.proj:last-child{border-bottom:none}
.pname{font-size:17px;font-weight:700;line-height:1.2;color:#16202b}
.pmeta{font-size:11.5px;color:#746d60;margin-top:4px}
.rows{display:flex;flex-direction:column;gap:8px;min-width:0}
.row{display:grid;grid-template-columns:112px 1fr 104px 40px 74px;gap:10px;align-items:center;min-width:0;font-size:12px}
.row.headless{grid-template-columns:112px 1fr 104px 40px 74px}
.row.idle{opacity:.72}
.agent{display:flex;align-items:center;gap:6px;font-weight:700;color:#1f2937;white-space:nowrap;min-width:0}
.agent span{overflow:hidden;text-overflow:ellipsis}
.taskwrap{min-width:0}
.tmain{display:flex;align-items:center;gap:7px;min-width:0}
.tref{font-family:Consolas,"Cascadia Mono",monospace;font-size:10.5px;font-weight:700;color:#1d4ed8;background:#e7eefc;border:1px solid #cfdcf7;border-radius:4px;padding:1px 5px;white-space:nowrap;flex:none}
.ttitle{color:#2e3945;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
.tmeta{font-size:10.5px;color:#8a8375;margin-top:3px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.waiting{display:inline-block;margin-left:6px;font-size:10px;font-weight:700;color:#a14b07;background:#fdf1df;border:1px solid #f0c68a;border-radius:4px;padding:0 4px}
.bar{height:7px;background:#e9e4d8;border-radius:99px;overflow:hidden}
.bar i{display:block;height:100%;border-radius:99px;background:#0f766e}
.row.idle .bar i{background:#9aa3ad}
.pct{font-size:11px;font-weight:700;color:#35404d;text-align:right;font-variant-numeric:tabular-nums}
.age{font-size:10.5px;color:#7a7366;text-align:right;white-space:nowrap}
.age.warn{color:#b45309;font-weight:700}
.nothing{padding:26px 16px;color:#7a7366;font-size:13px}
.hist{padding:4px 0}
.hrow{display:grid;grid-template-columns:120px 118px 1fr 96px;gap:12px;align-items:baseline;padding:9px 16px;border-bottom:1px solid #ece7dc;font-size:12px}
.hrow:last-child{border-bottom:none}
.hat{color:#7a7366;font-size:11px;white-space:nowrap}
.hworker{font-weight:700;color:#25313d;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hmain{min-width:0;color:#2e3945}
.hmain .ttitle{display:inline;white-space:normal}
.hsum{color:#6b6559;font-size:11px;margin-left:5px}
.hsrc{font-size:10px;color:#8a8375;text-align:right;white-space:nowrap}
.hrow.fail .hsum{color:#b91c1c}
.hidden{display:none}
footer{margin-top:10px;font-size:11px;color:#8a8375;display:flex;justify-content:space-between}
@media (max-width:900px){.proj{grid-template-columns:1fr}.row{grid-template-columns:96px 1fr 80px 34px 60px}}
</style></head>
<body>
<header>
 <div class="brand"><h1>Team board</h1><span class="sublabel">project &gt; feature &gt; task, with history</span></div>
 <div class="statusline" id="statusline"></div>
 <div class="tabs" role="tablist">
  <button class="tab active" data-tab="main" id="tab-main">Main</button>
  <button class="tab" data-tab="history" id="tab-history">History</button>
 </div>
</header>
<div class="strip" id="strip"></div>
<section id="view-main">
 <div class="panel"><div class="panelhead"><span class="kicker" id="tree-title">Projects</span><span class="sub" id="tree-sub"></span></div><div id="tree"></div></div>
</section>
<section id="view-history" class="hidden">
 <div class="panel"><div class="panelhead"><span class="kicker">Last 7 days · newest first</span><span class="sub" id="hist-sub"></span></div><div class="hist" id="history"></div></div>
</section>
<footer><span id="foot-left">Reads only what the team already writes: briefs, reports, routing, PROGRESS.md, Jotarium.</span><span id="foot-right">auto refresh 15s · no reload</span></footer>
<script>
const INITIAL_BOARD = __INITIAL_BOARD__;
const REFRESH_MS = 15000;
let lastBoard = null;
let lastGoodAt = null;
let staleSince = null;
let activeTab = 'main';
const $ = (id) => document.getElementById(id);
function esc(v){return String(v == null ? '' : v).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function ageText(min){ if(min == null) return ''; min = Math.max(0, Math.round(min)); if(min < 1) return 'just now'; if(min < 60) return min + 'm ago'; const h = Math.floor(min/60); if(h < 24) return h + 'h ago'; return Math.floor(h/24) + 'd ago'; }
function fmtDate(iso){ if(!iso) return ''; const d = new Date(iso); if(isNaN(d)) return iso; return d.toLocaleDateString([], {weekday:'short', day:'2-digit', month:'short'}) + ', ' + d.toLocaleTimeString([], {hour:'2-digit', minute:'2-digit'}); }
function setHtml(el, html){ if (el.dataset.html === html) return; el.innerHTML = html; el.dataset.html = html; }
function signalWarn(status, age){ return (status === 'idle' && age != null && age >= 120) || (status === 'working' && age != null && age >= 30); }
function taskLabel(task){ if(!task) return ''; return (task.ref || '') + ' ' + (task.title || ''); }
function featureOf(task){ const pc = (task && task.parent_chain) || []; const feats = pc.filter(p => p.kind === 'feature').map(p => p.title); if(feats.length) return feats.join(' · '); return pc.map(p => p.title).join(' · '); }
function blockersOf(task){ return (task && task.blockers_waiting_on_creator) || []; }
function renderStrip(board){
 const workers = board.workers || [];
 return workers.map(w => {
   const active = w.task;
   const last = w.last_task;
   const ref = active ? active.ref : (last ? last.ref : '—');
   const prog = active ? w.progress : (last ? w.last_task ? w.last_task.progress : null : null);
   const percent = prog && prog.percent != null ? prog.percent : null;
   const age = w.last_signal ? w.last_signal.age_minutes : null;
   const warn = signalWarn(w.status === 'done' ? 'idle' : w.status, age);
   const state = w.status === 'working' ? 'working' : (w.status === 'blocked' ? 'blocked' : 'idle');
   const cls = 'chip' + (warn ? ' warn' : '') + (state === 'working' ? ' isworking' : '');
   return '<div class="' + cls + '"><i class="dot ' + (state === 'working' ? 'working' : 'idle') + '"></i>'
     + '<span class="who">' + esc(w.name) + '</span><span class="state">' + esc(state) + '</span>'
     + '<span class="ref">' + esc(ref) + '</span>'
     + (percent != null ? '<span class="mini"><i style="width:' + percent + '%"></i></span><span class="pct">' + percent + '%</span>' : '')
     + '<span class="age">' + esc(ageText(age)) + '</span></div>';
 }).join('');
}
function groupedRows(board){
 const groups = new Map();
 function add(project, item){ const key = project || 'unassigned'; if(!groups.has(key)) groups.set(key, []); groups.get(key).push(item); }
 (board.workers || []).forEach(w => {
   const project = w.project || 'unassigned';
   if (w.task) {
     add(project, {sort: w.status === 'working' ? 0 : 1, html: rowHtml(w.name, w.status, w.task, w.progress, w.last_signal, false)});
   } else if (w.last_task) {
     add(project, {sort: 3, html: rowHtml(w.name, 'idle', w.last_task, w.last_task.progress, {age_minutes: ageMinutes(w.last_task.ended_at)}, true)});
   } else {
     add(project, {sort: 4, html: '<div class="row idle"><span class="agent"><i class="dot idle"></i><span>' + esc(w.name) + '</span></span><div class="taskwrap"><div class="tmeta">idle, no task held · ' + esc(w.status || '') + '</div></div><span></span><span></span><span class="age">' + esc(ageText(w.last_signal && w.last_signal.age_minutes)) + '</span></div>'});
   }
 });
 (board.headless_runs || []).forEach(r => {
   const project = r.project || 'unassigned';
   const finished = r.state === 'finished';
   add(project, {sort: finished ? 3 : 0, html: rowHtml(r.worker + ' (headless)', finished ? 'idle' : 'working', r.task, r.progress, r.last_signal, finished, r.run)});
 });
 const keys = Array.from(groups.keys()).sort((a,b) => a.localeCompare(b));
 return keys.map(project => {
   const items = groups.get(project).sort((a,b) => a.sort - b.sort).map(x => x.html).join('');
   const count = groups.get(project).filter(x => x.sort < 3).length;
   return '<div class="proj"><div><div class="pname">' + esc(project) + '</div><div class="pmeta">' + count + ' active · ' + groups.get(project).length + ' row' + (groups.get(project).length === 1 ? '' : 's') + '</div></div><div class="rows">' + items + '</div></div>';
 }).join('');
}
function ageMinutes(iso){ if(!iso) return null; const m = (Date.now() - new Date(iso).getTime()) / 60000; return isNaN(m) ? null : Math.max(0, m); }
function rowHtml(who, status, task, progress, signal, idle, runId){
 const ref = task && task.ref ? task.ref : '';
 const title = task && task.title ? task.title : (ref ? '' : (task && task.summary) || 'task');
 const feature = featureOf(task);
 const waits = blockersOf(task);
 const percent = progress && progress.percent != null ? progress.percent : null;
 const source = progress && progress.source ? progress.source : '';
 const age = signal ? signal.age_minutes : null;
 const warn = signalWarn(status, age);
 const meta = feature ? 'feature · ' + esc(feature) + (progress && progress.note ? ' · ' + esc(progress.note) : '') : (progress && progress.note ? esc(progress.note) : (runId ? esc(runId) : ''));
 return '<div class="row' + (idle ? ' idle' : '') + (runId ? ' headless' : '') + '">'
  + '<span class="agent"><i class="dot ' + (status === 'working' ? 'working' : 'idle') + '"></i><span>' + esc(who) + '</span></span>'
  + '<div class="taskwrap"><div class="tmain">' + (ref ? '<span class="tref">' + esc(ref) + '</span>' : '') + '<span class="ttitle" title="' + esc(title) + '">' + esc(title) + '</span>'
  + waits.map(b => '<span class="waiting">waiting on creator: ' + esc(b.kind || 'card') + '</span>').join('') + '</div>'
  + '<div class="tmeta">' + meta + '</div></div>'
  + '<span class="bar"><i style="width:' + (percent == null ? 0 : percent) + '%"></i></span>'
  + '<span class="pct">' + (percent == null ? '' : percent + '%') + '</span>'
  + '<span class="age' + (warn ? ' warn' : '') + '">' + esc(ageText(age)) + (source ? ' · ' + esc(source) : '') + '</span></div>';
}
function renderHistory(board){
 const entries = board.history || [];
 $('hist-sub').textContent = entries.length + ' finished events';
 if (!entries.length) return '<div class="nothing">No finished work in the last 7 days yet.</div>';
 return entries.map(e => {
   const heading = (e.ref ? '<span class="tref">' + esc(e.ref) + '</span> ' : '') + (e.title ? '<span class="ttitle">' + esc(e.title) + '</span>' : '');
   return '<div class="hrow' + (e.ok === false ? ' fail' : '') + '"><span class="hat">' + esc(fmtDate(e.at)) + '</span>'
     + '<span class="hworker">' + esc(e.worker || 'unknown') + '</span>'
     + '<div class="hmain">' + heading + '<span class="hsum">' + esc(e.summary || '') + (e.project ? ' · ' + esc(e.project) : '') + '</span></div>'
     + '<span class="hsrc">' + esc(e.source || '') + '</span></div>';
 }).join('');
}
function renderStatus(stale, message){
 const el = $('statusline');
 const fetchAge = lastGoodAt ? Math.max(0, Math.round((Date.now() - lastGoodAt) / 1000)) : null;
 const staleBadge = stale ? '<span class="badge stale"><i class="dot stale"></i>STALE' + (lastGoodAt ? ' · last good ' + new Date(lastGoodAt).toLocaleTimeString([], {hour:'2-digit', minute:'2-digit'}) : '') + '</span>' : '';
 const live = '<span class="badge"><i class="dot live"></i>live</span><span>' + (fetchAge == null ? 'loading' : 'updated ' + (fetchAge < 2 ? 'now' : fetchAge + 's ago')) + '</span>';
 el.innerHTML = live + staleBadge + (message ? '<span title="' + esc(message) + '"></span>' : '');
}
function render(board, stale, message){
 lastBoard = board;
 lastGoodAt = lastGoodAt || Date.now();
 setHtml($('strip'), renderStrip(board));
 const tree = groupedRows(board);
 setHtml($('tree'), tree || '<div class="nothing">No live workers or runs yet.</div>');
 $('tree-sub').textContent = (board.workers || []).length + ' workers · ' + (board.headless_runs || []).length + ' headless';
 setHtml($('history'), renderHistory(board));
 renderStatus(stale, message);
}
async function refresh(){
 try {
   const response = await fetch('/board.json', {cache:'no-store'});
   const body = await response.json();
   if (!response.ok) throw new Error(body && body.error ? body.error : 'HTTP ' + response.status);
   const stale = body.stale === true;
   if (!stale) { lastGoodAt = Date.now(); staleSince = null; }
   render(body, stale, body.stale_reason || '');
 } catch (error) {
   staleSince = staleSince || Date.now();
   if (lastBoard) render(lastBoard, true, error && error.message ? error.message : 'collector unavailable');
   else $('statusline').innerHTML = '<span class="badge stale"><i class="dot stale"></i>STALE · collector unavailable</span>';
 }
}
function selectTab(name){
 activeTab = name;
 document.querySelectorAll('.tab').forEach(b => b.classList.toggle('active', b.dataset.tab === name));
 $('view-main').classList.toggle('hidden', name !== 'main');
 $('view-history').classList.toggle('hidden', name !== 'history');
}
document.querySelectorAll('.tab').forEach(b => b.addEventListener('click', () => selectTab(b.dataset.tab)));
if (location.hash === '#history' || new URLSearchParams(location.search).get('tab') === 'history') {
  selectTab('history');
  setTimeout(() => window.scrollTo(0, 0), 0);
}
if (INITIAL_BOARD && INITIAL_BOARD.workers) {
  lastBoard = INITIAL_BOARD;
  lastGoodAt = Date.now();
  render(INITIAL_BOARD, INITIAL_BOARD.stale === true, INITIAL_BOARD.stale_reason || '');
} else {
  render({workers:[], headless_runs:[], history:[]}, false, '');
}
refresh();
setInterval(refresh, REFRESH_MS);
setInterval(() => renderStatus(staleSince != null, ''), 5000);
</script>
</body></html>
"""


def default_adapter() -> JotariumAdapter:
    # Task titles come from Jotarium when this agent has a token; without one the board still runs.
    try:
        return JotariumAdapter.live()
    except JotariumAdapterError:
        return JotariumAdapter.off()


def make_handler(
    collect_fn: Callable[[], dict[str, Any]] | None = None,
) -> type[BaseHTTPRequestHandler]:
    if collect_fn is None:
        adapter = default_adapter()
        collect_fn = lambda: collect.collect(adapter=adapter)  # noqa: E731
    collect_board = collect_fn
    lock = threading.Lock()
    cache: dict[str, Any] = {"board": None}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                with lock:
                    initial = cache["board"]
                initial_json = (
                    json.dumps(initial, ensure_ascii=False).replace("</", "<\\/")
                    if isinstance(initial, dict)
                    else "null"
                )
                html = BOARD_HTML.replace("__INITIAL_BOARD__", initial_json)
                self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
                return
            if path == "/health":
                self._send(200, b'{"ok":true}', "application/json; charset=utf-8")
                return
            if path == "/board.json":
                try:
                    board = collect_board()
                    with lock:
                        cache["board"] = board
                    payload = json.dumps(board, ensure_ascii=False).encode("utf-8")
                    self._send(200, payload, "application/json; charset=utf-8")
                except Exception as exc:
                    with lock:
                        last = cache["board"]
                    if isinstance(last, dict):
                        stale = dict(last)
                        stale["stale"] = True
                        stale["stale_reason"] = str(exc)
                        stale["last_good_at"] = last.get("generated_at")
                        payload = json.dumps(stale, ensure_ascii=False).encode("utf-8")
                        self._send(200, payload, "application/json; charset=utf-8")
                    else:
                        payload = json.dumps(
                            {"ok": False, "stale": True, "error": str(exc)}, ensure_ascii=False
                        ).encode("utf-8")
                        self._send(503, payload, "application/json; charset=utf-8")
                return
            self._send(404, b"not found", "text/plain; charset=utf-8")

    return Handler


def serve(
    port: int = PORT,
    collect_fn: Callable[[], dict[str, Any]] | None = None,
) -> None:
    server = ThreadingHTTPServer((HOST, port), make_handler(collect_fn))
    try:
        server.serve_forever()
    finally:
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="serve.py", description="Serve the team board.")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args(argv)
    try:
        serve(port=args.port)
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
