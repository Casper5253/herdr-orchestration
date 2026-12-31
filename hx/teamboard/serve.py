"""Team board server: serves the live board page and board.json on 127.0.0.1.

Prepare a snapshot before listening. The first reader after expiry starts a
single refresh. Readers keep the last good data during collection or failure.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from time import monotonic
from typing import Any, Callable
from urllib.parse import parse_qs, parse_qsl, quote, unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

import collect
import opinions
import spars
from jotarium_adapter import JotariumAdapter, JotariumAdapterError

HOST = "127.0.0.1"
PORT = 4190
REFRESH_SECONDS = 15

BOARD_HTML = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Team board</title><link rel="icon" href="data:,">
<style>
*{box-sizing:border-box;margin:0;padding:0}
:root{--bg:#f4f1e9;--panel:#fbf9f4;--panelalt:#f7f3eb;--ink:#1b2530;--soft:#4b5563;--muted:#746d60;--line:#ded8cb;--line2:#e9e4d8;--working:#15803d;--working-bg:#eaf5ee;--working-line:#b8dfc5;--idle:#1d4ed8;--idle-bg:#eaf0fe;--idle-line:#bfd0fb;--offline:#6b7280;--offline-bg:#f0efeb;--offline-line:#d6d3cc;--bar:#475569;--stale:#92400e;--stale-bg:#fdf1df;--stale-line:#f0c68a}
html,body{min-height:100%}
body{background:var(--bg);color:var(--ink);font-family:"Segoe UI Variable","Segoe UI",system-ui,sans-serif;padding:18px 26px 26px}
.wrap{max-width:1392px;margin:0 auto}
header{display:flex;align-items:center;justify-content:space-between;gap:16px;margin-bottom:10px;flex-wrap:wrap}
.brand{display:flex;align-items:baseline;gap:12px;flex-wrap:wrap}
h1{font-size:22px;font-weight:700;letter-spacing:-.015em}
.sublabel{font-size:12px;color:var(--muted)}
.statusline{display:flex;align-items:center;gap:8px;font-size:12px;color:var(--soft)}
.dot{width:8px;height:8px;border-radius:50%;flex:none;display:inline-block}
.dot.live{background:var(--working);box-shadow:0 0 0 3px rgba(21,128,61,.13)}
.dot.stale{background:var(--stale);box-shadow:0 0 0 3px rgba(146,64,14,.14)}
.dot.working{background:var(--working)}
.dot.idle{background:var(--idle)}
.dot.offline{background:var(--offline)}
.badge{display:inline-flex;align-items:center;gap:6px;font-size:11px;font-weight:700;border-radius:99px;padding:4px 9px;border:1px solid var(--line);background:var(--panel);color:var(--soft)}
.badge.stale{background:var(--stale-bg);border-color:var(--stale-line);color:var(--stale)}
.tabs{display:flex;gap:4px;background:#e9e4d8;border-radius:9px;padding:3px}
.tab{border:none;background:transparent;font:inherit;font-size:12.5px;font-weight:650;color:#655f55;padding:6px 13px;border-radius:7px;cursor:pointer;text-decoration:none}
.tab.active{background:var(--panel);color:#17202b;box-shadow:0 1px 2px rgba(0,0,0,.08)}
.legend{display:flex;align-items:center;gap:14px;flex-wrap:wrap;background:var(--panel);border:1px solid var(--line);border-radius:11px;padding:8px 13px;margin:0 0 12px;font-size:12px;color:var(--soft)}
.legend strong{font-size:10px;letter-spacing:.11em;text-transform:uppercase;color:var(--muted)}
.legend-item{display:inline-flex;align-items:center;gap:6px}
.legend-item .dot{width:9px;height:9px}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:13px;overflow:hidden;box-shadow:0 1px 3px rgba(30,25,15,.04);margin-bottom:14px}
.panelhead{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:10px 16px;border-bottom:1px solid var(--line2);background:var(--panelalt)}
.kicker{font-size:10px;letter-spacing:.13em;text-transform:uppercase;color:var(--muted);font-weight:700}
.sub{font-size:11.5px;color:var(--muted)}
.agent-table{display:flex;flex-direction:column}
.table-head,.agent-row{display:grid;grid-template-columns:190px 118px minmax(250px,1fr) 150px 86px 150px;gap:12px;align-items:center}
.table-head{padding:8px 16px;border-bottom:1px solid var(--line2);font-size:10px;letter-spacing:.1em;text-transform:uppercase;color:var(--muted);font-weight:700;background:#fcfaf6}
.agent-row{padding:12px 16px;border-bottom:1px solid var(--line2);text-decoration:none;color:inherit;transition:background .12s ease}
.agent-row:last-child{border-bottom:none}
.agent-row:hover,.agent-row:focus-visible{background:#f7f3eb;outline:none}
.agent-row.offline{background:#faf8f3}
.agent-cell{min-width:0;display:flex;flex-direction:column;gap:3px}
.agent-name{font-size:13.5px;font-weight:700;color:var(--ink);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.agent-sub{font-size:10.5px;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.cloud-sub{white-space:normal;overflow-wrap:anywhere;text-overflow:clip}
.status-chip{display:inline-flex;align-items:center;gap:6px;font-size:11.5px;font-weight:700;border-radius:99px;padding:4px 8px;border:1px solid transparent;white-space:nowrap}
.status-chip.working{color:var(--working);background:var(--working-bg);border-color:var(--working-line)}
.status-chip.idle{color:var(--idle);background:var(--idle-bg);border-color:var(--idle-line)}
.status-chip.offline{color:var(--offline);background:var(--offline-bg);border-color:var(--offline-line)}
.now-cell{min-width:0}
.tmain{display:flex;align-items:center;gap:7px;min-width:0}
.tref{font-family:Consolas,"Cascadia Mono",monospace;font-size:10.5px;font-weight:700;color:#334155;background:#eceff3;border:1px solid #d7dde6;border-radius:4px;padding:1px 5px;white-space:nowrap;flex:none}
.ttitle{color:var(--ink);font-size:12.5px;line-height:1.3;overflow-wrap:anywhere}
.agent-row .ttitle{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.lastline{font-size:12px;color:var(--soft);line-height:1.3;overflow:hidden;text-overflow:ellipsis;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical}
.lastlabel{color:var(--muted);font-weight:600}
.muted{color:var(--muted);font-size:12px}
.waiting{display:inline-block;margin-left:4px;font-size:10px;font-weight:700;color:var(--soft);background:#eef0f3;border:1px solid #d8dde5;border-radius:4px;padding:0 4px}
.proj-cell{font-size:12px;color:var(--soft);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.time-cell{font-size:12px;color:var(--soft);font-variant-numeric:tabular-nums;white-space:nowrap}
.prog-cell{min-width:0}
.pwrap{display:flex;flex-direction:column;gap:4px}
.bar{height:6px;background:#e7e1d5;border-radius:99px;overflow:hidden}
.bar i{display:block;height:100%;border-radius:99px;background:var(--bar)}
.prow{display:flex;align-items:baseline;gap:6px;min-width:0}
.pct{font-size:11px;font-weight:700;color:var(--soft);font-variant-numeric:tabular-nums;white-space:nowrap}
.pnote{font-size:10px;color:var(--muted);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.team-layout{margin-bottom:12px}
.busy-split{display:grid;grid-template-columns:repeat(4,minmax(120px,1fr));gap:10px;padding:11px 16px}
.busy-cell{border-left:2px solid var(--line2);padding-left:10px}
.busy-value{font-size:15px;font-weight:700}
.busy-note{font-size:11px;color:var(--muted)}
.team-spaces{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px;padding:12px 16px}
.team-space{border-left:2px solid var(--line2);padding-left:10px}
.team-space h3{margin:0 0 4px;font-size:13px}
.team-seat{display:flex;justify-content:space-between;gap:8px;font-size:12px}
.nothing{padding:26px 16px;color:var(--muted);font-size:13px}
.boardnote{padding:9px 16px;border-bottom:1px solid var(--line2);color:var(--muted);font-size:12px;background:#fcfaf6}
.hist{padding:2px 0}
.hrow{display:grid;grid-template-columns:165px 1fr;gap:14px;align-items:start;padding:11px 16px;border-bottom:1px solid #ece7dc}
.hrow:last-child{border-bottom:none}
.hwho{display:flex;flex-direction:column;gap:3px;min-width:0}
.hworker{font-size:12px;font-weight:700;color:var(--ink);text-decoration:none;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
a.hworker:hover{text-decoration:underline}
.hproj{font-size:10.5px;color:var(--muted);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.hmain{min-width:0;font-size:12.5px;line-height:1.45;color:var(--soft);overflow-wrap:anywhere}
.hmain .tref{margin-right:6px;vertical-align:1px}
.htitle{color:var(--ink);font-weight:600}
.hsentence{color:var(--soft)}
.backlink{display:inline-flex;align-items:center;gap:6px;font-size:12px;font-weight:650;color:var(--soft);text-decoration:none;margin-bottom:10px}
.backlink:hover{text-decoration:underline}
.agent-head{display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:10px}
.agent-head h2{font-size:20px;font-weight:700;letter-spacing:-.01em}
.agent-head .agent-sub{font-size:11.5px}
.agent-meta{display:grid;grid-template-columns:repeat(4,minmax(120px,1fr));gap:12px;padding:14px 16px}
.meta-item{min-width:0}
.meta-label{font-size:10px;letter-spacing:.1em;text-transform:uppercase;color:var(--muted);font-weight:700;margin-bottom:4px}
.meta-value{font-size:12.5px;color:var(--ink);overflow-wrap:anywhere}
.current-task{padding:14px 16px}
.current-title{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:5px}
.current-title .ttitle{font-size:15px;font-weight:650}
.current-sub{font-size:12px;color:var(--muted);margin-bottom:10px}
.current-progress{max-width:420px}
.hidden{display:none}
footer{margin-top:10px;font-size:11px;color:var(--muted);display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}
@media (max-width:1100px){.table-head,.agent-row{grid-template-columns:160px 104px minmax(180px,1fr) 120px 72px 120px}}
@media (max-width:900px){.table-head{display:none}.agent-row{grid-template-columns:1fr 1fr;gap:7px 12px}.agent-cell{grid-column:1}.status-wrap{grid-column:2;justify-self:end}.now-cell,.proj-cell,.time-cell,.prog-cell{grid-column:1 / -1}.agent-meta{grid-template-columns:1fr 1fr}.hrow{grid-template-columns:1fr;gap:4px}}
</style></head>
<body>
<div class="wrap">
<header>
 <div class="brand"><h1>Team board</h1><span class="sublabel">who is doing what now · auto refresh 15s</span></div>
 <div class="statusline" id="statusline"></div>
 <nav class="tabs" aria-label="Board views">
  <a class="tab active" href="/" data-tab="agents">Agents</a>
  <a class="tab" href="/#history" data-tab="history">History</a>
 </nav>
</header>
<div class="legend" aria-label="Status legend">
 <strong>Status</strong>
 <span class="legend-item"><i class="dot working"></i><b>Working</b> doing a task now</span>
 <span class="legend-item"><i class="dot idle"></i><b>Idle</b> online, no task right now</span>
 <span class="legend-item"><i class="dot offline"></i><b>Offline</b> not connected or run ended</span>
</div>
<section id="view-agents">
 <div class="panel team-layout hidden" id="team-layout"></div>
 <div class="panel hidden" id="busy-split-panel"><div class="panelhead"><span class="kicker">Today · busy seat minutes</span><span class="sub" id="busy-split-sub"></span></div><div class="busy-split" id="busy-split"></div></div>
 <div class="panel">
  <div class="panelhead"><span class="kicker">Agents first · click an agent for its page and history</span><span class="sub" id="agents-sub"></span></div>
  <div class="agent-table">
   <div class="table-head"><span>Agent</span><span>Status</span><span>What they are doing now</span><span>Project</span><span>On it</span><span>Progress</span></div>
   <div id="agents"></div>
  </div>
 </div>
</section>
<section id="view-history" class="hidden">
 <div class="panel"><div class="panelhead"><span class="kicker">Last 7 days · newest first</span><span class="sub" id="hist-sub"></span></div><div class="hist" id="history"></div></div>
</section>
<section id="view-agent" class="hidden">
 <a class="backlink" href="/">&larr; All agents</a>
 <div id="agent-head"></div>
 <div class="panel"><div class="panelhead"><span class="kicker">Current task</span></div><div id="agent-current"></div></div>
 <div class="panel"><div class="panelhead"><span class="kicker">History · last 7 days · newest first</span><span class="sub" id="agent-hist-sub"></span></div><div class="hist" id="agent-history"></div></div>
</section>
<footer><span id="foot-left">Reads only what the team already writes: briefs, reports, routing, PROGRESS.md, ledger, Jotarium.</span><span id="foot-right">auto refresh 15s · no reload · scroll kept</span></footer>
</div>
<script>
const INITIAL_BOARD = __INITIAL_BOARD__;
const REFRESH_MS = 15000;
let lastBoard = null;
let lastGoodAt = null;
let fetching = false;
let refreshTimer;
let activeTab = 'agents';
const $ = (id) => document.getElementById(id);
function esc(v){return String(v == null ? '' : v).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function setHtml(el, html){ if (!el) return; if (el.dataset.html === html) return; el.innerHTML = html; el.dataset.html = html; }
function ageText(min){ if(min == null) return ''; min = Math.max(0, Math.round(min)); if(min < 1) return 'just now'; if(min < 60) return min + 'm ago'; const h = Math.floor(min/60); if(h < 24) return h + 'h ago'; return Math.floor(h/24) + 'd ago'; }
function elapsedText(iso, nowMs){ if(!iso) return ''; const t = Date.parse(iso); if(isNaN(t) || !nowMs) return ''; let s = Math.max(0, Math.floor((nowMs - t) / 1000)); if(s < 60) return 'just now'; const m = Math.floor(s/60); if(m < 60) return m + 'm'; const h = Math.floor(m/60); if(h < 24) return h + 'h ' + String(m%60).padStart(2,'0') + 'm'; const d = Math.floor(h/24); return d + 'd ' + (h%24) + 'h'; }
function statusKey(raw){ const v = String(raw || '').toLowerCase(); if(v === 'working' || v === 'busy' || v === 'running' || v === 'active') return 'working'; if(v === 'offline' || v === 'closed' || v === 'exited' || v === 'missing') return 'offline'; return 'idle'; }
function statusWord(k){ return k === 'working' ? 'Working' : (k === 'offline' ? 'Offline' : 'Idle'); }
function deriveAgents(board){
 const out = [];
 (board.workers || []).forEach(w => {
   const name = String(w.name || '');
   const role = String(w.role || (name.startsWith('dev-') ? name.slice(4) : name));
   const id = String(w.id || name || 'agent');
   const label = String(w.label || role || id);
   const key = statusKey(w.status);
   const current = w.task || null;
   const last = w.last_task || null;
   out.push({id: id, name: name, label: label, role: role, kind: 'agent', agent_type: w.agent || '', status: key, status_word: statusWord(key), task: current, task_unknown_reason: w.task_unknown_reason, last_task: last, project: w.project || null, progress: w.progress || null, started_at: (current && (current.brief_at || current.started_at)) || (w.last_signal && w.last_signal.at) || null, last_signal: w.last_signal || {}, aliases: name ? [name, role] : []});
 });
 (board.headless_runs || []).forEach(r => {
   const run = String(r.run || '');
   const worker = String(r.worker || 'headless');
   const active = r.state === 'running';
   const key = active ? 'working' : 'offline';
   const task = r.task || {};
   out.push({id: 'headless:' + run, name: run, label: worker + ' (headless)', role: worker, kind: 'headless', agent_type: worker, status: key, status_word: statusWord(key), task: active ? task : null, last_task: active ? null : Object.assign({}, task, {ended_at: r.ended_at || (r.last_signal && r.last_signal.at)}), project: r.project || null, progress: active ? (r.progress || null) : null, started_at: active ? (r.started_at || task.brief_at) : null, last_signal: r.last_signal || {}, aliases: [worker, run, 'headless:' + run], run_id: run});
 });
 return out;
}
function normAgents(board){ const list = Array.isArray(board.agents) && board.agents.length ? board.agents : deriveAgents(board); return list.filter(a => a && a.kind !== 'notice').map(a => { const key = statusKey(a.status); return Object.assign({}, a, {status: key, status_word: a.status_word || statusWord(key)}); }); }
function featureOf(task){ const pc = (task && task.parent_chain) || []; const feats = pc.filter(p => p.kind === 'feature').map(p => p.title); if(feats.length) return feats.join(' · '); return pc.map(p => p.title).join(' · '); }
function blockersOf(task){ return (task && task.blockers_waiting_on_creator) || []; }
function progressHtml(progress){
 if(!progress || progress.source === 'inferred' || progress.percent == null) return '<span class="muted">unknown</span>';
 const pct = Math.max(0, Math.min(100, Math.round(progress.percent)));
 return '<div class="pwrap"><div class="bar"><i style="width:' + pct + '%"></i></div><div class="prow"><span class="pct">' + pct + '%</span>' + (progress.note ? '<span class="pnote">' + esc(progress.note) + '</span>' : '') + '</div></div>';
}
function taskBlock(task, opts){
 const t = task || {};
 const ref = t.ref ? '<span class="tref">' + esc(t.ref) + '</span>' : '';
 const title = t.title ? esc(t.title) : '<span class="muted">Title unavailable</span>';
 const waits = blockersOf(t).map(b => '<span class="waiting">waiting on creator: ' + esc(b.kind || 'card') + '</span>').join('');
 return '<div class="tmain">' + ref + '<span class="ttitle" title="' + esc(t.title || '') + '">' + title + '</span>' + waits + '</div>';
}
function unknownTask(a){
 return '<span class="muted">Task unknown. ' + esc(a.task_unknown_reason || 'No confirmed brief.') + '</span>';
}
function nowCell(a){
 if (a.kind === 'cloud') {
   if (a.status === 'working') return unknownTask(a);
   if (a.status === 'offline') return '<span class="muted">Session unusable, needs replacing</span>';
   return '<span class="muted">No task right now</span>';
 }
 if (a.task && (a.task.title || a.task.ref)) {
   return taskBlock(a.task);
 }
 if (a.status === 'working') return unknownTask(a);
  if (a.last_task && (a.last_task.title || a.last_task.ref)) {
    const ref = a.last_task.ref ? '<span class="tref">' + esc(a.last_task.ref) + '</span>' : '';
    const failed = a.last_task.failed === true || a.last_task.state === 'failed' || a.last_task.ok === false;
    return '<div class="lastline"><span class="lastlabel">Last:</span> ' + ref + ' ' + esc(a.last_task.title || '') + (failed ? ' (failed)' : '') + '</div>';
  }
 if (a.status === 'offline' && a.kind === 'headless') return '<span class="muted">Run ended</span>';
 if (a.status === 'offline') return '<span class="muted">No live session</span>';
 return '<span class="muted">No task right now</span>';
}
function agentHref(id){ return '/agent/' + encodeURIComponent(id); }
function agentRow(a, nowMs){
 const s = a.status;
 const isCloud = a.kind === 'cloud';
 let sub;
 if (a.kind === 'headless') sub = a.run_id || a.name;
 else if (isCloud) {
   const billing = a.billing_mode || '';
   const session = a.session_id ? 'session ' + a.session_id : (s === 'offline' ? 'no usable session' : 'no session id');
   sub = [billing, session].filter(Boolean).join(' · ');
 } else sub = [a.name, a.agent_type].filter(Boolean).join(' · ');
 const time = isCloud
   ? (a.last_activity ? (elapsedText(a.last_activity, nowMs) || a.last_activity) : '—')
   : (s === 'working' && a.started_at ? elapsedText(a.started_at, nowMs) : '—');
 const primaryName = isCloud ? a.name : (a.label || a.name);
 const timeTitle = isCloud && a.last_activity ? ' title="last activity ' + esc(a.last_activity) + '"' : '';
 return '<a class="agent-row ' + s + '" href="' + agentHref(a.id) + '" data-agent="' + esc(a.id) + '">'
  + '<span class="agent-cell"><span class="agent-name">' + esc(primaryName) + '</span><span class="agent-sub' + (isCloud ? ' cloud-sub' : '') + '">' + esc(sub) + '</span></span>'
  + '<span class="status-wrap"><span class="status-chip ' + s + '"><i class="dot ' + s + '"></i>' + esc(a.status_word || statusWord(s)) + '</span></span>'
  + '<span class="now-cell">' + nowCell(a) + '</span>'
  + '<span class="proj-cell">' + esc(a.project || '—') + '</span>'
  + '<span class="time-cell"' + timeTitle + '>' + esc(time) + '</span>'
  + '<span class="prog-cell">' + (s === 'working' && !isCloud ? progressHtml(a.progress) : '<span class="muted">—</span>') + '</span></a>';
}
function renderAgents(board){
 const agents = normAgents(board);
 const nowMs = Date.parse(board.generated_at || '') || Date.now();
 const note = board.devin_cloud_note ? '<div class="boardnote">' + esc(board.devin_cloud_note) + '</div>' : '';
 const rows = agents.map(a => agentRow(a, nowMs)).join('');
 setHtml($('agents'), note + (rows || (note ? '' : '<div class="nothing">No agents or runs yet.</div>')));
 $('agents-sub').textContent = agents.length + ' rows · ' + agents.filter(a => a.status === 'working').length + ' working';
 return agents;
}
function agentForWorker(worker, agents){
 const value = String(worker || '');
 return agents.find(a => (a.aliases || []).includes(value)) || agents.find(a => a.name === value) || null;
}
function shortSentence(text, limit){
 const full = String(text || '').replace(/\s+/g, ' ').trim();
 if (full.length <= limit) return full;
 const slice = full.slice(0, limit - 1);
 let cut = slice.lastIndexOf(' ');
 if (cut < Math.floor(limit * 0.6)) cut = slice.length;
 const trimmed = slice.slice(0, cut).replace(/[\s.,;:!?-]+$/, '');
 return trimmed + '…';
}
function historyList(entries, agents){
 if (!entries.length) return '<div class="nothing">No finished work in the last 7 days yet.</div>';
 return entries.map(e => {
   const worker = String(e.worker || 'unknown');
   const label = worker.startsWith('dev-') ? worker.slice(4) : worker;
   const target = agentForWorker(worker, agents);
   const who = target ? '<a class="hworker" href="' + agentHref(target.id) + '">' + esc(label) + '</a>' : '<span class="hworker">' + esc(label) + '</span>';
   const ref = e.ref ? '<span class="tref">' + esc(e.ref) + '</span>' : '';
   const full = String(e.summary || e.sentence || '');
   const detailFull = String(e.detail || full);
   const short = shortSentence(detailFull, 160);
   const itemTitle = String(e.title || '');
   return '<div class="hrow" title="' + esc(full) + '"><div class="hwho">' + who + (e.project ? '<span class="hproj">' + esc(e.project) + '</span>' : '') + '</div><div class="hmain" title="' + esc(full) + '">' + ref + (itemTitle ? '<span class="htitle">' + esc(itemTitle) + '</span> ' : '') + '<span class="hsentence" title="' + esc(full) + '">' + esc(short) + '</span></div></div>';
 }).join('');
}
function renderHistory(board, agents){
 const entries = board.history || [];
 $('hist-sub').textContent = entries.length + ' events';
 setHtml($('history'), historyList(entries, agents));
}
function renderAgentPage(agentId, board, agents){
 const rawId = decodeURIComponent(agentId);
 const agent = agents.find(a => a.id === rawId) || agents.find(a => (a.aliases || []).includes(rawId));
 if (!agent) {
   setHtml($('agent-head'), '<div class="agent-head"><h2>' + esc(rawId) + '</h2><span class="status-chip offline"><i class="dot offline"></i>Offline</span></div>');
   setHtml($('agent-current'), '<div class="current-task"><span class="muted">No data for this agent in the last 7 days.</span></div>');
   setHtml($('agent-history'), '<div class="nothing">No history for this agent in the last 7 days.</div>');
   $('agent-hist-sub').textContent = '0 events';
   return;
 }
 const s = agent.status;
 const isCloud = agent.kind === 'cloud';
 let sub;
 if (agent.kind === 'headless') sub = 'headless run · ' + (agent.run_id || agent.name);
 else if (isCloud) {
   const session = agent.session_id ? 'session ' + agent.session_id : (s === 'offline' ? 'no usable session' : 'no session id');
   sub = [agent.name, agent.billing_mode, session].filter(Boolean).join(' · ');
 } else sub = [agent.name, agent.agent_type].filter(Boolean).join(' · ');
 const headName = isCloud ? agent.name : (agent.label || agent.name);
 setHtml($('agent-head'), '<div class="agent-head"><h2>' + esc(headName) + '</h2><span class="status-chip ' + s + '"><i class="dot ' + s + '"></i>' + esc(agent.status_word || statusWord(s)) + '</span><span class="agent-sub">' + esc(sub) + '</span></div>');
 const nowMs = Date.parse(board.generated_at || '') || Date.now();
 let current = '';
 if (isCloud) {
   if (s === 'working') {
     current = '<div class="current-task">' + unknownTask(agent) + '</div>';
   } else if (s === 'offline') {
     current = '<div class="current-task"><span class="muted">' + esc(agent.status_word || 'Unavailable') + '</span></div>';
   } else {
     current = '<div class="current-task"><span class="muted">' + (s === 'idle' ? 'Idle, no current task.' : 'No current task.') + '</span></div>';
   }
 } else if (s === 'working' && agent.task && (agent.task.title || agent.task.ref)) {
   const t = agent.task;
   const feature = featureOf(t);
   const time = agent.started_at ? elapsedText(agent.started_at, nowMs) : '';
   const blockers = blockersOf(t).map(b => '<span class="waiting">waiting on creator: ' + esc(b.kind || 'card') + '</span>').join('');
   current = '<div class="current-task"><div class="current-title">' + (t.ref ? '<span class="tref">' + esc(t.ref) + '</span>' : '') + '<span class="ttitle">' + esc(t.title || 'Title unavailable') + '</span>' + blockers + '</div>'
    + '<div class="current-sub">' + esc(agent.project || '—') + (feature ? ' · feature: ' + esc(feature) : '') + (time ? ' · on it ' + esc(time) : '') + '</div>'
    + '<div class="current-progress">' + progressHtml(agent.progress) + '</div></div>';
 } else if (s === 'working') {
   current = '<div class="current-task">' + unknownTask(agent) + '</div>';
 } else if (agent.last_task && (agent.last_task.title || agent.last_task.ref)) {
   const lt = agent.last_task;
   const failed = lt.failed === true || lt.state === 'failed' || lt.ok === false;
   current = '<div class="current-task"><div class="current-title"><span class="muted">No current task.</span> <span class="lastlabel">Last:</span> ' + (lt.ref ? '<span class="tref">' + esc(lt.ref) + '</span>' : '') + '<span class="ttitle">' + esc(lt.title || 'Title unavailable') + (failed ? ' (failed)' : '') + '</span></div>'
    + '<div class="current-sub">' + esc(agent.project || '—') + (lt.ended_at ? ' · ended ' + esc(elapsedText(lt.ended_at, nowMs)) + ' ago' : '') + '</div></div>';
 } else {
   current = '<div class="current-task"><span class="muted">' + (s === 'idle' ? 'Idle, no current task.' : 'No current task.') + '</span></div>';
 }
 setHtml($('agent-current'), current);
 const aliases = new Set(agent.aliases || [agent.id, agent.name, agent.role].filter(Boolean));
 const entries = (board.history || []).filter(e => aliases.has(String(e.worker || '')));
 $('agent-hist-sub').textContent = entries.length + ' events';
 setHtml($('agent-history'), historyList(entries, agents));
}
function currentAgentId(){ const m = location.pathname.match(/^\/agent\/(.+?)\/?$/); return m ? m[1] : null; }
function syncFromLocation(){
 const agentId = currentAgentId();
 if (!agentId) {
   activeTab = (location.hash === '#history' || new URLSearchParams(location.search).get('tab') === 'history') ? 'history' : 'agents';
 }
}
function applyVisibility(){
 const onAgent = !!currentAgentId();
 $('view-agent').classList.toggle('hidden', !onAgent);
 $('view-agents').classList.toggle('hidden', onAgent || activeTab !== 'agents');
 $('view-history').classList.toggle('hidden', onAgent || activeTab !== 'history');
 document.querySelectorAll('.tab').forEach(b => {
   if (b.dataset.tab === 'agents') b.classList.toggle('active', !onAgent && activeTab === 'agents');
   if (b.dataset.tab === 'history') b.classList.toggle('active', !onAgent && activeTab === 'history');
 });
}
function renderBusySplit(split) {
 const panel = $('busy-split-panel');
 if (!split) {
   panel.classList.add('hidden');
   return;
 }
 panel.classList.remove('hidden');
 const coverage = split.coverage || {};
 const complete = coverage.status === 'complete';
 const tiers = split.tiers || {};
 const order = [['leads','Leads',20],['pod_leads','Pod leads',20],['workers','Workers',60]];
 const cells = order.map(row => {
   const tier = tiers[row[0]] || {};
   const minutes = tier.minutes == null ? 0 : tier.minutes;
   const valid = tier.comparison === 'valid';
   const pct = !valid ? 'not comparable' : (tier.percent_observed == null ? '—' : tier.percent_observed + '%');
   return '<div class="busy-cell"><div class="busy-value">' + esc(minutes + 'm') + '</div><div class="busy-note">' + esc(row[1]) + ' · ' + esc(pct + (valid ? ' observed / ' : ' / ') + row[2] + '% target') + '</div></div>';
 }).join('') + '<div class="busy-cell"><div class="busy-value">' + esc((split.observed_minutes == null ? 0 : split.observed_minutes) + 'm') + '</div><div class="busy-note">observed denominator</div></div>';
 const note = complete ? 'complete coverage' : 'coverage incomplete — observed minutes only, not the full split';
 $('busy-split-sub').textContent = note + ' · ' + String(split.timezone || 'UTC') + ' window';
 setHtml($('busy-split'), '<div class="busy-cell"><div class="busy-value">' + esc(note) + '</div><div class="busy-note">' + esc(split.timezone) + ' · ' + esc((split.window || {}).start || '') + ' to ' + esc((split.window || {}).end || '') + '</div></div>' + cells);
}
function renderHierarchy(layout) {
 const panel = $('team-layout');
 panel.classList.toggle('hidden', !layout);
 if (!layout) return;
 const ram = typeof layout.free_gb === 'number' ? layout.free_gb.toFixed(2) + ' GB free RAM' : 'Free RAM unavailable';
 const spaces = layout.spaces.map(space => '<div class="team-space"><h3>' + esc(space.name) + '</h3>' + space.seats.map(seat => {
   const memory = typeof seat.resident_bytes === 'number' ? Math.round(seat.resident_bytes / 1048576) + ' MB' : '';
   return '<div class="team-seat"><span>' + esc(seat.role + (seat.slot ? ' / ' + seat.slot : ''))
     + '</span><span class="muted">' + esc(memory || seat.status) + '</span></div>';
 }).join('') + '</div>').join('');
 setHtml(panel, '<div class="panelhead"><strong>' + esc(ram) + '</strong></div><div class="team-spaces">' + spaces + '</div>');
}
function renderCurrent(){
 const board = lastBoard || {generated_at: '', agents: [], workers: [], headless_runs: [], history: []};
 const agents = normAgents(board);
 applyVisibility();
 const agentId = currentAgentId();
 if (agentId) {
   renderAgentPage(agentId, board, agents);
 } else {
   renderHierarchy(board.team_hierarchy);
   renderBusySplit(board.busy_split);
   renderAgents(board);
   renderHistory(board, agents);
 }
}
function renderStatus(){
 const el = $('statusline');
 const age = Number.isFinite(lastGoodAt) ? Math.max(0, Math.floor((Date.now() - lastGoodAt) / 1000)) : null;
 const stale = lastBoard && lastBoard.stale;
 const label = stale ? (lastBoard.refreshing ? 'Refreshing' : 'STALE') : (age == null ? 'Loading' : 'Snapshot');
 const when = age == null ? '' : ' · ' + (age < 60 ? age + 's ago' : ageText(age / 60));
 el.innerHTML = '<span class="badge' + (stale ? ' stale' : '') + '" title="' + esc(lastBoard?.stale_reason || '') + '">' + label + when + '</span>';
}
function render(board){
 lastBoard = board;
 lastGoodAt = Date.parse(board.generated_at);
 renderStatus();
 renderCurrent();
}
async function refresh(){
 if (document.hidden || fetching) return;
 fetching = true;
 clearTimeout(refreshTimer);
 let delay = REFRESH_MS;
 try {
   const response = await fetch('/board.json', {cache:'no-store'});
   const body = await response.json();
   if (body.refreshing) delay = 1000;
   if (!response.ok) throw new Error(body && body.error ? body.error : 'HTTP ' + response.status);
   render(body);
 } catch (error) {
   render({...lastBoard, stale:true, refreshing:false, stale_reason:error.message});
 } finally {
   fetching = false;
   if (!document.hidden) refreshTimer = setTimeout(refresh, delay);
 }
}
document.addEventListener('click', (ev) => {
 if (ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
 const link = ev.target && ev.target.closest ? ev.target.closest('a.agent-row, a.tab, a.hworker, a.backlink') : null;
 if (!link || !link.getAttribute) return;
 const href = link.getAttribute('href');
 if (!href || href.startsWith('http') || href.startsWith('#')) return;
 ev.preventDefault();
 history.pushState({}, '', href);
 syncFromLocation();
 renderCurrent();
 window.scrollTo(0, 0);
});
window.addEventListener('popstate', () => { syncFromLocation(); renderCurrent(); });
syncFromLocation();
if (INITIAL_BOARD && (INITIAL_BOARD.workers || INITIAL_BOARD.agents)) {
 render(INITIAL_BOARD);
} else {
 lastBoard = {generated_at: '', agents: [], workers: [], headless_runs: [], history: []};
 render(lastBoard);
}
refresh();
document.addEventListener('visibilitychange', refresh);
setInterval(renderStatus, 5000);
</script>
</body></html>
"""


def default_adapter() -> JotariumAdapter:
    # Task titles come from Jotarium when this agent has a token; without one the board still runs.
    try:
        return JotariumAdapter.live()
    except JotariumAdapterError:
        return JotariumAdapter.off()


class BoardSnapshots:
    """One complete result per server. No timer or collection on reader threads."""

    def __init__(self, collector: Callable[[], dict[str, Any]]) -> None:
        self._collector = collector
        self._lock = threading.Lock()
        self._last: dict[str, Any] | None = None
        self._due: float | None = None
        self._collect()

    def _fallback(self, reason: str, *, refreshing: bool = False) -> tuple[int, bytes]:
        if self._last is None:
            status, data = 503, {"ok": False, "stale": True, "error": reason}
        else:
            status, data = 200, dict(self._last, stale=True, stale_reason=reason,
                                     last_good_at=self._last.get("generated_at"))
        if refreshing:
            data["refreshing"] = True
        return status, json.dumps(data, ensure_ascii=False).encode("utf-8", errors="backslashreplace")

    def _failed(self, exc: Exception) -> None:
        self._response = self._fallback(str(exc))
        self._due = monotonic() + REFRESH_SECONDS

    def _collect(self) -> None:
        try:
            board = self._collector()
            if not isinstance(board, dict):
                raise ValueError("collector returned no board")
            payload = json.dumps(board, ensure_ascii=False).encode("utf-8")
        except Exception as exc:
            with self._lock:
                self._failed(exc)
            return
        with self._lock:
            self._last = board
            self._response = 200, payload
            self._due = monotonic() + REFRESH_SECONDS

    def read(self) -> tuple[int, bytes]:
        with self._lock:
            if self._due is not None and monotonic() >= self._due:
                self._due = None  # The worker sets the next deadline on completion.
                self._response = self._fallback("Refreshing", refreshing=True)
                try:
                    threading.Thread(target=self._collect, name="board-refresh", daemon=True).start()
                except RuntimeError as exc:
                    self._failed(exc)
            return self._response


def make_handler(
    collect_fn: Callable[[], dict[str, Any]] | None = None,
    opinion_store: Any = None,
    *,
    opinions_root: str | os.PathLike[str] | None = None,
    spar_root: str | os.PathLike[str] | None = None,
    spars_root: str | os.PathLike[str] | None = None,
    trusted_team: str | None = None,
) -> type[BaseHTTPRequestHandler]:
    if collect_fn is None:
        adapter = default_adapter()
        collect_fn = lambda: collect.collect(adapter=adapter, trusted_team=trusted_team)  # noqa: E731
    if opinions_root is not None:
        if opinion_store is not None:
            raise ValueError("pass opinion_store or opinions_root, not both")
        opinion_store = opinions.OpinionStore(opinions_root)
    elif isinstance(opinion_store, (str, os.PathLike)):
        opinion_store = opinions.OpinionStore(opinion_store)
    if spars_root is not None:
        if spar_root is not None:
            raise ValueError("pass spar_root or spars_root, not both")
        spar_root = spars_root
    registered_spar_root = Path(spar_root).expanduser().resolve() if spar_root is not None else None
    store = opinion_store
    snapshots = BoardSnapshots(collect_fn)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send(
            self,
            status: int,
            body: bytes,
            content_type: str,
            headers: dict[str, str] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, status: int, body: str) -> None:
            headers = {
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            }
            self._send(status, body.encode("utf-8"), "text/html; charset=utf-8", headers=headers)

        def _send_spar_html(self, status: int, body: str) -> None:
            headers = {
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; img-src 'self' data:; font-src 'self' data:; form-action 'self'; base-uri 'none'",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
            }
            self._send(status, body.encode("utf-8"), "text/html; charset=utf-8", headers=headers)

        def _send_js(self, status: int, body: bytes) -> None:
            headers = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
            self._send(status, body, "text/javascript; charset=utf-8", headers=headers)

        def _send_redirect(self, status: int, location: str) -> None:
            self.send_response(status)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()

        def _send_error_page(self, status: int, title: str, message: str) -> None:
            body = opinions.render_error_page(title, message, status=status)
            self._send_html(status, body)

        def _send_opinion_error(self, exc: opinions.OpinionError, *, not_saved: bool = False) -> None:
            if exc.code.startswith("spar"):
                title = {403: "Forbidden", 404: "Spar page not found", 409: "Spar page changed"}.get(exc.status, "Spar page unavailable")
            else:
                title = {403: "Forbidden", 404: "Opinion review not found"}.get(exc.status, "Opinion sheet unavailable")
            message = exc.message
            if not_saved and not message.lower().startswith("not saved"):
                message = f"Not saved: {message}"
            self._send_error_page(exc.status, title, message)

        def _port(self) -> int:
            return int(self.server.server_address[1])

        def _expected_host(self) -> str:
            return f"127.0.0.1:{self._port()}"

        def _host_ok(self) -> bool:
            hosts = self.headers.get_all("Host") or []
            return len(hosts) == 1 and hosts[0].strip().lower() == self._expected_host()

        def _origin_ok(self) -> bool:
            origins = self.headers.get_all("Origin") or []
            expected = f"http://{self._expected_host()}"
            return len(origins) == 1 and origins[0].strip().lower() == expected

        def _opinion_route(self) -> tuple[str, dict[str, list[str]]]:
            parsed = urlsplit(self.path)
            raw_path = parsed.path
            if raw_path in ("/opinions", "/opinions/"):
                raise opinions.InvalidIdError("Invalid review path.")
            prefix = "/opinions/"
            if not raw_path.startswith(prefix):
                raise opinions.ManifestNotFoundError("Opinion review not found.")
            tail = raw_path[len(prefix):]
            if tail.endswith("/"):
                tail = tail[:-1]
            if not tail or "/" in tail:
                raise opinions.InvalidIdError("Invalid review path.")
            review_id = unquote(tail)
            opinions.validate_review_id(review_id)
            query = parse_qs(parsed.query, keep_blank_values=True)
            return review_id, query

        def _spar_route(self) -> tuple[str, str, dict[str, list[str]]]:
            parsed = urlsplit(self.path)
            raw_path = parsed.path
            prefix = "/spar/"
            if raw_path in ("/spar", "/spar/") or not raw_path.startswith(prefix):
                raise spars.SparNotFoundError("Spar page not found.")
            tail = raw_path[len(prefix):]
            if tail.endswith("/"):
                tail = tail[:-1]
            parts = tail.split("/")
            if len(parts) != 2:
                raise spars.SparNotFoundError("Spar page not found.")
            review_id = unquote(parts[0])
            token = unquote(parts[1])
            if (
                not review_id
                or not token
                or ".." in review_id
                or ".." in token
                or "/" in review_id
                or "\\" in review_id
                or "/" in token
                or "\\" in token
            ):
                raise opinions.InvalidIdError("Invalid spar path.")
            opinions.validate_review_id(review_id)
            candidate = token[:-5] if token.endswith(".html") else token
            opinions.validate_review_id(candidate)
            return review_id, token, parse_qs(parsed.query, keep_blank_values=True)

        def _resolve_spar_page(self, manifest: dict[str, Any], token: str) -> dict[str, Any]:
            page_id = token[:-5] if token.endswith(".html") else token
            page = next((item for item in manifest["pages"] if item["page_id"] == page_id), None)
            if page is None:
                raise spars.SparNotFoundError("Spar page not found.")
            if token.endswith(".html") and page.get("file") != token:
                raise spars.SparNotFoundError("Spar page not found.")
            if "file" not in page or "content_sha256" not in page:
                raise spars.SparError("Spar page is not registered for static serving.")
            return page

        def _handle_get_spar_client(self) -> None:
            if registered_spar_root is None:
                self._send_error_page(404, "Spar page not found", "Spar pages are not configured.")
                return
            if not self._host_ok():
                self._send_error_page(403, "Forbidden", "This spar page only serves its configured loopback host.")
                return
            if self.headers.get_all("Origin") and not self._origin_ok():
                self._send_error_page(403, "Forbidden", "This spar page only accepts its configured loopback origin.")
                return
            try:
                body = spars.client_source()
            except opinions.OpinionError as exc:
                self._send_opinion_error(exc)
                return
            self._send_js(200, body)

        def _handle_get_spar_page(self) -> None:
            if registered_spar_root is None or store is None:
                self._send_error_page(404, "Spar page not found", "Spar pages are not configured.")
                return
            if not self._host_ok():
                self._send_error_page(403, "Forbidden", "This spar page only serves its configured loopback host.")
                return
            if self.headers.get_all("Origin") and not self._origin_ok():
                self._send_error_page(403, "Forbidden", "This spar page only accepts its configured loopback origin.")
                return
            try:
                review_id, token, query = self._spar_route()
                manifest = store.load_manifest(review_id)
                page = self._resolve_spar_page(manifest, token)
                raw_page = spars.read_registered_page(registered_spar_root, page)
                picks = store.load_picks(review_id)
                saved_values = query.get("saved") or []
                saved_page = saved_values[0] if saved_values else None
                state = spars.page_state(review_id, page, picks, saved_page=saved_page)
                body = spars.render_page(raw_page.decode("utf-8"), state)
            except (UnicodeDecodeError, UnicodeEncodeError):
                self._send_opinion_error(spars.SparError("Spar page is not valid UTF-8."))
                return
            except opinions.OpinionError as exc:
                self._send_opinion_error(exc)
                return
            self._send_spar_html(200, body)

        def _render_post_error(self, review_id: str, exc: opinions.OpinionError) -> None:
            if isinstance(exc, (opinions.InvalidSubmissionError, opinions.StaleRevisionError)):
                try:
                    manifest = store.load_manifest(review_id)
                except opinions.OpinionError as load_exc:
                    self._send_opinion_error(load_exc, not_saved=True)
                    return
                body = opinions.render_sheet(manifest, {}, error=exc.message)
                self._send_html(exc.status, body)
                return
            self._send_opinion_error(exc, not_saved=True)

        def _handle_get_opinion(self) -> None:
            if store is None:
                self._send_error_page(404, "Opinion review not found", "Opinion sheet is not configured.")
                return
            if not self._host_ok():
                self._send_error_page(403, "Forbidden", "This opinion sheet only serves its configured loopback address.")
                return
            if self.headers.get_all("Origin") and not self._origin_ok():
                self._send_error_page(403, "Forbidden", "This opinion sheet only accepts its configured loopback origin.")
                return
            try:
                review_id, query = self._opinion_route()
                manifest = store.load_manifest(review_id)
                picks = store.load_picks(review_id)
            except opinions.OpinionError as exc:
                self._send_opinion_error(exc)
                return
            saved_values = query.get("saved") or []
            saved_page = saved_values[0] if saved_values else None
            body = opinions.render_sheet(manifest, picks, saved_page=saved_page)
            self._send_html(200, body)

        def _handle_post_opinion(self) -> None:
            if store is None:
                self._send_error_page(404, "Opinion review not found", "Opinion sheet is not configured.")
                return
            if not self._host_ok():
                self._send_error_page(403, "Forbidden", "This opinion sheet only accepts its configured loopback host.")
                return
            if not self._origin_ok():
                self._send_error_page(403, "Forbidden", "This opinion sheet only accepts its configured loopback origin.")
                return
            try:
                review_id, _ = self._opinion_route()
            except opinions.OpinionError as exc:
                self._send_opinion_error(exc)
                return
            content_type = self.headers.get("Content-Type", "")
            content_parts = [part.strip().lower() for part in content_type.split(";")]
            if (
                not content_parts
                or content_parts[0] != "application/x-www-form-urlencoded"
                or any(part != "charset=utf-8" for part in content_parts[1:])
            ):
                self._send_error_page(415, "Unsupported Media Type", "Opinion saves require a form POST.")
                return
            if self.headers.get("Transfer-Encoding"):
                self._send_error_page(400, "Bad Request", "Opinion saves require a bounded Content-Length body.")
                return
            raw_length = self.headers.get("Content-Length")
            if raw_length is None:
                self._send_error_page(411, "Length Required", "Opinion saves require a Content-Length.")
                return
            try:
                length = int(raw_length)
            except ValueError:
                self._send_error_page(400, "Bad Request", "Content-Length is invalid.")
                return
            if length < 0:
                self._send_error_page(400, "Bad Request", "Content-Length is invalid.")
                return
            if length > opinions.MAX_BODY_BYTES:
                if length <= 65_536:
                    try:
                        self.rfile.read(length)
                    except OSError:
                        pass
                else:
                    self.close_connection = True
                self._send_error_page(413, "Request too large", "Opinion save body exceeds the limit.")
                return
            body = self.rfile.read(length)
            if len(body) != length:
                self._send_error_page(400, "Bad Request", "Opinion save body is incomplete.")
                return
            try:
                text_body = body.decode("utf-8")
                pairs = parse_qsl(text_body, keep_blank_values=True, max_num_fields=20)
                allowed = {"review_id", "page_id", "revision", "pick", "other_text"}
                fields: dict[str, str] = {}
                for key, value in pairs:
                    if key not in allowed:
                        raise opinions.InvalidSubmissionError("Unknown form field.")
                    if key in fields:
                        raise opinions.InvalidSubmissionError("Duplicate form field.")
                    fields[key] = value
                if "review_id" in fields and fields["review_id"] != review_id:
                    raise opinions.InvalidSubmissionError("Submission does not match this review.")
                for required in ("page_id", "revision", "pick"):
                    if required not in fields or fields[required] == "":
                        raise opinions.InvalidSubmissionError(f"Missing {required}.")
                record = store.save_pick(
                    review_id,
                    fields["page_id"],
                    fields["revision"],
                    fields["pick"],
                    fields.get("other_text", ""),
                    spar_root=registered_spar_root,
                )
            except (UnicodeDecodeError, ValueError):
                self._render_post_error(review_id, opinions.InvalidSubmissionError("Malformed form body."))
                return
            except opinions.OpinionError as exc:
                self._render_post_error(review_id, exc)
                return
            location = f"/opinions/{quote(review_id, safe='')}?saved={quote(record['page_id'], safe='')}"
            self._send_redirect(303, location)

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html") or path.startswith("/agent/"):
                status, payload = snapshots.read()
                initial_json = payload.replace(b"</", b"<\\/") if status == 200 else b"null"
                html = BOARD_HTML.encode("utf-8").replace(b"__INITIAL_BOARD__", initial_json)
                self._send(200, html, "text/html; charset=utf-8")
                return
            if path == "/health":
                self._send(200, b'{"ok":true}', "application/json; charset=utf-8")
                return
            if path == "/board.json":
                status, payload = snapshots.read()
                self._send(status, payload, "application/json; charset=utf-8")
                return
            if path == "/opinions" or path.startswith("/opinions/"):
                self._handle_get_opinion()
                return
            if path == "/spar-client.js":
                self._handle_get_spar_client()
                return
            if path == "/spar" or path.startswith("/spar/"):
                self._handle_get_spar_page()
                return
            self._send(404, b"not found", "text/plain; charset=utf-8")

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/opinions" or path.startswith("/opinions/"):
                self._handle_post_opinion()
                return
            self.send_error(501, "Unsupported method")
            return

    return Handler


def serve(
    port: int = PORT,
    collect_fn: Callable[[], dict[str, Any]] | None = None,
    opinion_store: Any = None,
    *,
    opinions_root: str | os.PathLike[str] | None = None,
    spar_root: str | os.PathLike[str] | None = None,
    spars_root: str | os.PathLike[str] | None = None,
    trusted_team: str | None = None,
) -> None:
    server = ThreadingHTTPServer(
        (HOST, port),
        make_handler(
            collect_fn,
            opinion_store=opinion_store,
            opinions_root=opinions_root,
            spar_root=spar_root,
            spars_root=spars_root,
            trusted_team=trusted_team,
        ),
    )
    try:
        server.serve_forever()
    finally:
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="serve.py", description="Serve the team board.")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument(
        "--spar-root",
        "--spars-root",
        dest="spar_root",
        default=os.environ.get("HX_SPAR_ROOT") or os.environ.get("HX_SPARS_ROOT") or None,
    )
    parser.add_argument(
        "--opinions-root",
        "--opinion-store-root",
        dest="opinions_root",
        default=os.environ.get("HX_OPINIONS_ROOT") or os.environ.get("HX_OPINION_STORE_ROOT") or None,
    )
    parser.add_argument("--register-spars", action="store_true", help="Build the registered manifest from the three spar card files before serving.")
    parser.add_argument("--trusted-team", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.register_spars:
        if args.spar_root is None or args.opinions_root is None:
            parser.error("--register-spars requires both spar and opinions roots")
        try:
            spars.write_manifest(args.spar_root, args.opinions_root)
        except opinions.OpinionError as exc:
            parser.error(exc.message)
    try:
        serve(port=args.port, opinions_root=args.opinions_root, spar_root=args.spar_root, trusted_team=args.trusted_team or collect.busy_minutes.verified_own_team())
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
