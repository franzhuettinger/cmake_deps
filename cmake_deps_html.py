"""
cmake_deps_html.py - Self-contained interactive HTML export for cmake_deps.

The generated page embeds the dependency graph as JSON and renders a
collapsible, mind-map style tree with plain JavaScript and inline SVG.
A second view lists the findings, and a menu limits the page to one preset
or configuration.
It loads no external resources, so it works offline and behind proxies.
"""
from __future__ import annotations

import html
import json


def render_html(data: dict) -> str:
    """Return the complete HTML document for the graph `data`.

    `data` is built by cmake_deps.export_html(); see the JavaScript below
    for the fields it uses.
    """
    # "</" inside the JSON would end the <script> element early.
    payload = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    page = _TEMPLATE.replace("__TITLE__", html.escape(data.get("title", "CMake project")))
    return page.replace("__CMAKE_DEPS_DATA__", payload)


_TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__ – CMake dependencies</title>
<style>
:root {
  --bg: #f7f7f5; --panel: #ffffff; --fg: #1f2328; --muted: #6b7280;
  --line: #c4c8ce; --border: #e2e4e8; --accent: #2563eb; --accent-fg: #ffffff;
  --file: #0e7490; --target: #15803d; --package: #a21caf; --unknown: #a16207;
  --hit: #fde68a; --hit-fg: #1f2328; --cycle: #dc2626; --undeclared: #dc2626; --transitive: #d97706;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #15171b; --panel: #1d2025; --fg: #e6e7e9; --muted: #9aa0a8;
    --line: #4b5059; --border: #2d3138; --accent: #60a5fa; --accent-fg: #0b1220;
    --file: #22d3ee; --target: #4ade80; --package: #e879f9; --unknown: #facc15;
    --hit: #854d0e; --hit-fg: #ffffff; --cycle: #f87171; --undeclared: #f87171; --transitive: #fbbf24;
  }
}
* { box-sizing: border-box; }
html, body { margin: 0; height: 100%; }
body {
  display: flex; flex-direction: column; background: var(--bg); color: var(--fg);
  font: 14px/1.45 ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif;
}
header {
  display: flex; flex-wrap: wrap; align-items: center; gap: 8px 14px;
  padding: 10px 16px; background: var(--panel); border-bottom: 1px solid var(--border);
}
h1 { margin: 0; font-size: 16px; font-weight: 650; }
button {
  font: inherit; color: inherit; background: var(--bg); cursor: pointer;
  border: 1px solid var(--border); border-radius: 6px; padding: 4px 10px;
}
button:hover { border-color: var(--muted); }
.seg { display: inline-flex; }
.seg button { border-radius: 0; }
.seg button:first-child { border-radius: 6px 0 0 6px; }
.seg button + button { border-left: 0; }
.seg button:last-child { border-radius: 0 6px 6px 0; }
.seg button.on { background: var(--accent); color: var(--accent-fg); border-color: var(--accent); }
input[type=search] {
  font: inherit; color: inherit; background: var(--bg); width: min(300px, 100%);
  border: 1px solid var(--border); border-radius: 6px; padding: 5px 10px;
}
select {
  font: inherit; color: inherit; background: var(--bg); max-width: 260px;
  border: 1px solid var(--border); border-radius: 6px; padding: 4px 8px;
}
[hidden] { display: none !important; }
.f-undeclared { color: var(--undeclared); } .f-transitive-only { color: var(--transitive); }
#findings { padding: 14px 20px; max-width: 1000px; }
#findings summary { cursor: pointer; }
#findings section { margin-bottom: 22px; }
#findings h2 { margin: 0; font-size: 15px; }
#findings p { margin: 2px 0 6px; }
#findings ul { margin: 0; padding-left: 18px; list-style: none; }
#findings li { margin: 3px 0; overflow-wrap: anywhere; }
#findings li li { font-family: ui-monospace, Menlo, Consolas, monospace; font-size: 12px; }
#findings a { color: inherit; font-weight: 600; text-decoration: none; border-bottom: 1px dotted var(--muted); }
.muted { color: var(--muted); }
.spacer { flex: 1; }
#focusbar { display: none; padding: 6px 16px; background: var(--panel); border-bottom: 1px solid var(--border); }
#focusbar.on { display: block; }
details.diag summary { cursor: pointer; color: var(--muted); }
details.diag[open] { flex-basis: 100%; }
details.diag ul { margin: 6px 0 0; padding-left: 20px; max-height: 30vh; overflow: auto; }
main { flex: 1; display: flex; min-height: 0; }
#canvas { flex: 1; overflow: auto; min-width: 0; }
#empty { padding: 24px; }
#panel {
  width: 340px; flex-shrink: 0; overflow: auto; padding: 14px 16px;
  background: var(--panel); border-left: 1px solid var(--border);
}
@media (max-width: 800px) {
  main { flex-direction: column; }
  #panel { width: auto; max-height: 42vh; border-left: 0; border-top: 1px solid var(--border); }
}
#panel h2 { margin: 0 0 2px; font-size: 16px; word-break: break-all; }
#panel h3 { margin: 16px 0 4px; font-size: 13px; text-transform: uppercase; letter-spacing: .04em; color: var(--muted); }
#panel ul { margin: 0; padding-left: 18px; }
#panel li { margin: 2px 0; word-break: break-all; }
#panel a { color: inherit; text-decoration: none; border-bottom: 1px dotted var(--muted); }
#panel a:hover { color: var(--accent); }
#panel .actions { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }
.legend { display: grid; grid-template-columns: auto 1fr; gap: 4px 10px; align-items: center; }
.sw { display: inline-block; width: 10px; height: 10px; border-radius: 50%; background: currentColor; }
.ln { display: inline-block; width: 28px; border-top: 2px solid var(--line); vertical-align: middle; }
.ln.private { border-top-style: dashed; } .ln.interface { border-top-style: dotted; }
.ln.undeclared { border-top: 3px dashed var(--undeclared); }
.ln.transitive-only { border-top: 3px dashed var(--transitive); }
svg { display: block; }
svg text { font: 13px ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif; fill: var(--fg); }
.k-file { color: var(--file); } .k-target { color: var(--target); }
.k-package { color: var(--package); } .k-unknown { color: var(--unknown); }
.link { fill: none; stroke: var(--line); stroke-width: 1.4; }
.link.private { stroke-dasharray: 5 3; } .link.interface { stroke-dasharray: 1.5 3; }
.link.undeclared { stroke: var(--undeclared); stroke-width: 2.4; stroke-dasharray: 9 4; }
.link.transitive-only { stroke: var(--transitive); stroke-width: 2.4; stroke-dasharray: 9 4; }
.link.off, .node.off { opacity: .45; }
.node { cursor: pointer; }
.node .dot { stroke: currentColor; stroke-width: 2; fill: var(--panel); }
.node .dot.closed, .node .dot.leaf { fill: currentColor; }
.node .name { font-weight: 600; fill: currentColor; }
.node .extra, .node .mark { fill: var(--muted); }
.node .mark.cycle { fill: var(--cycle); }
.node .cond { fill: var(--muted); font-style: italic; }
.node .undeclared { fill: var(--undeclared); } .node .transitive-only { fill: var(--transitive); }
.node .hitbg { fill: var(--hit); }
.node.hit .name, .node.hit .extra, .node.hit .mark { fill: var(--hit-fg); }
.node .selbg { fill: none; stroke: var(--accent); stroke-width: 1.5; }
.node:hover .name { text-decoration: underline; }
</style>
</head>
<body>
<header>
  <h1 id="title"></h1>
  <div class="seg" id="views"></div>
  <input type="search" id="filter" placeholder="Filter: zlib Qt6::*  (press /)" autocomplete="off" spellcheck="false">
  <select id="config" title="Only show what holds in this preset or configuration" aria-label="Configuration" hidden></select>
  <label id="incs" title="Show dependencies that exist only through #include" hidden><input type="checkbox" id="showincs" checked> Undeclared includes</label>
  <span id="count" class="muted"></span>
  <button id="expand" title="Expand everything (repeated subtrees stay collapsed)">Expand all</button>
  <button id="collapse">Collapse all</button>
  <span class="spacer"></span>
  <details class="diag" id="diag"></details>
</header>
<div id="focusbar"></div>
<main>
  <div id="canvas"></div>
  <aside id="panel"></aside>
</main>
<script type="application/json" id="cmake-deps-data">__CMAKE_DEPS_DATA__</script>
<script>
(() => {
"use strict";
const D = JSON.parse(document.getElementById("cmake-deps-data").textContent);
const N = D.nodes;                      // [{n: name, k: kind, t: type/via, v: version, f: defined in}]
const OUT = N.map(() => []), IN = N.map(() => []);
// Edge rows: [from, to, [relations], widest visibility, description, condition,
//             [configuration numbers] or null if unknown, ["file:line", ...]]
for (const [u, v, rs, vis, text, cond, act, at] of D.edges) {
  OUT[u].push({ to: v, rs, vis, text, cond, act, at });
  IN[v].push({ to: u, rs, vis, text, cond, act, at });
}
// Includes without a matching link: not declared, so they are drawn differently.
const INCLUDE_KINDS = ["undeclared", "transitive-only"];
for (const f of D.findings) {
  if (!INCLUDE_KINDS.includes(f.k) || f.o === null) continue;
  const text = `${f.k} (${f.cf} confidence)`, at = f.e.slice(0, 3).map(e => e[0]);
  // The condition is that of the #include, if there is only one.
  const row = { rs: [f.k], vis: "", text, cond: f.n === 1 ? f.e[0][1] : "", act: f.a, at, find: f.k };
  OUT[f.t].push({ to: f.o, ...row });
  IN[f.o].push({ to: f.t, ...row });
}
// Whether something with the configurations `act` holds in the selected ones
const active = act => !S.config || !act || act.some(i => S.config.has(i));
const has = (e, rels) => e.rs.some(r => rels.has(r)) && active(e.act);
const nowhere = e => !!e.act && !e.act.length;
function activity(act) {
  if (!act || act.length === D.labels.length) return "";
  if (!act.length) return "not active in any examined configuration";
  let left = act; const names = [];
  for (const [name, own] of D.presets) {
    if (own.every(i => left.includes(i))) { names.push(name); left = left.filter(i => !own.includes(i)); }
  }
  return "only in " + names.concat(left.map(i => D.labels[i])).join(", ");
}
const describe = e => [e.text, e.cond && "if " + e.cond, activity(e.act)].filter(Boolean).join("; ");
const byName = (a, b) => N[a.to].n.localeCompare(N[b.to].n);
OUT.forEach(l => l.sort(byName));
IN.forEach(l => l.sort(byName));

const S = {
  view: "targets",     // key of D.views
  focus: null,         // node index shown as single root, or null for the overview
  reverse: false,      // true: follow edges backwards ("who uses this?")
  auto: false,         // expand everything by default (first occurrence only)
  open: new Map(),     // explicit expand/collapse state per tree path
  selected: null,      // node index shown in the details panel
  filter: D.filter || "",
  config: null,        // Set of selected configuration numbers, or null for all
  includes: true,      // show includes without a matching link in the target tree
};
let C = null;          // per-render context (relations, matches, relevant nodes)
let byKey = new Map(); // tree path → rendered tree node

const $ = id => document.getElementById(id);
const esc = s => String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// ---- Filtering (same semantics as --dep) ------------------------------------
function globRe(p) {
  let s = "^";
  for (const c of p) {
    if (c === "*") s += ".*";
    else if (c === "?") s += ".";
    else if (c === "[" || c === "]" || c === "-" || c === "!") s += c;
    else s += c.replace(/[.+^${}()|\\\/]/g, "\\$&");
  }
  return new RegExp(s.replace(/\[!/g, "[^") + "$");
}
function parsePatterns(text) {
  return text.toLowerCase().split(/[\s,]+/).filter(Boolean).map(p => {
    if (/[*?[]/.test(p)) { try { return { re: globRe(p) }; } catch (e) { /* fall through */ } }
    return { s: p };
  });
}
function computeContext() {
  const R = new Set(D.views[S.view].rels);
  if (S.includes && S.view === "targets") INCLUDE_KINDS.forEach(k => R.add(k));
  const pats = parsePatterns(S.filter);
  let matches = null, keep = null;
  if (pats.length) {
    matches = new Set();
    N.forEach((x, i) => {
      if (x.k === "file") return;
      const n = x.n.toLowerCase();
      if (pats.some(p => (p.re ? p.re.test(n) : n.includes(p.s)))) matches.add(i);
    });
  }
  // In "who uses this?" mode the filter only highlights; pruning the reverse
  // tree by forward matches would hide exactly the users one is looking for.
  if (matches && !S.reverse) {
    // Nodes from which a match is reachable: walk the edges backwards.
    keep = new Set(matches);
    const stack = [...matches];
    while (stack.length) {
      for (const e of IN[stack.pop()]) {
        if (has(e, R) && !keep.has(e.to)) { keep.add(e.to); stack.push(e.to); }
      }
    }
  }
  return { R, matches, keep };
}
const kids = i => (S.reverse ? IN : OUT)[i].filter(e => has(e, C.R) && (!C.keep || C.keep.has(e.to)));

// ---- Tree construction --------------------------------------------------------
// Root targets of the selected configurations: targets that exist in them and
// that no other target links to. A cycle contributes its first member.
function rootsOf(view) {
  const all = D.views[view].roots;
  if (view !== "targets" || !S.config) return all;
  const rels = new Set(D.views.targets.rels), known = new Set(all);
  const exists = N.map((x, i) => {
    if (x.k !== "target") return false;
    const defs = IN[i].filter(e => e.rs.includes("defines"));
    return defs.length ? defs.some(e => active(e.act)) : known.has(i);
  });
  const links = i => OUT[i].filter(e => has(e, rels) && exists[e.to]);
  const ids = N.map((_, i) => i).filter(i => exists[i]).sort((a, b) => N[a].n.localeCompare(N[b].n));
  const seen = new Set(), roots = [];
  const add = i => {
    roots.push(i); seen.add(i);
    for (const stack = [i]; stack.length;) {
      for (const e of links(stack.pop())) if (!seen.has(e.to)) { seen.add(e.to); stack.push(e.to); }
    }
  };
  ids.filter(i => !IN[i].some(e => e.to !== i && has(e, rels) && exists[e.to])).forEach(add);
  ids.forEach(i => { if (!seen.has(i)) add(i); });
  return roots.sort((a, b) => N[a].n.localeCompare(N[b].n));
}
function buildForest() {
  let roots = S.focus !== null ? [S.focus] : rootsOf(S.view);
  if (C.keep) roots = roots.filter(r => C.keep.has(r));
  const seen = new Set();               // nodes already expanded higher up
  const single = roots.length === 1;
  function visit(id, key, depth, edge, ancestors) {
    const cycle = ancestors.has(id);
    const ks = cycle ? [] : kids(id);
    const repeat = ks.length > 0 && seen.has(id);
    const node = { id, key, depth, edge, cycle, repeat, nkids: ks.length, children: [] };
    const want = S.open.has(key) ? S.open.get(key) : (S.auto ? !repeat : single && depth === 0);
    node.open = want && ks.length > 0;
    if (node.open) {
      seen.add(id);
      const anc = new Set(ancestors).add(id);
      for (const e of ks) node.children.push(visit(e.to, key + "/" + e.to + (e.find ? "!" : ""), depth + 1, e, anc));
    }
    return node;
  }
  return roots.map(r => visit(r, String(r), 0, null, new Set()));
}

// ---- Layout & rendering ---------------------------------------------------
const FONT = '13px ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif';
const measure = document.createElement("canvas").getContext("2d");
const widthOf = (text, bold) => { measure.font = (bold ? "600 " : "") + FONT; return measure.measureText(text).width; };
const ROW = 26, GAP = 44, PAD = 18, DOT = 5, TX = 11;

function labelOf(node) {
  const x = N[node.id];
  const extra = [x.t, x.v].filter(Boolean).join(" ");
  let mark = "";
  if (node.cycle) mark = "⟲ cycle";
  else if (!node.open && node.repeat) mark = "↑ shown above";
  else if (!node.open && node.nkids) mark = "+" + node.nkids;
  const e = node.edge, find = e && e.find ? "⚠ " + e.find : "";
  const cond = e && e.cond ? "if " + (e.cond.length > 32 ? e.cond.slice(0, 31) + "…" : e.cond) : "";
  const sp = widthOf(" "), more = t => (t ? sp * 2 + widthOf(t) : 0);
  const w = widthOf(x.n, true) + (extra ? sp + widthOf(extra) : 0) + more(find) + more(cond) + more(mark);
  return { name: x.n, extra, find, cond, mark, w };
}

function render() {
  C = computeContext();
  if (S.view === "findings") {
    byKey = new Map();
    renderFindings(); renderChrome(); renderPanel();
    return;
  }
  const forest = buildForest();
  byKey = new Map();
  const all = [], colW = [];
  (function walk(list) {
    for (const n of list) {
      n.label = labelOf(n);
      colW[n.depth] = Math.max(colW[n.depth] || 0, TX + n.label.w);
      all.push(n); byKey.set(n.key, n);
      walk(n.children);
    }
  })(forest);
  const X = []; let acc = PAD + DOT;
  colW.forEach((w, d) => { X[d] = acc; acc += w + GAP; });
  let row = 0;
  (function place(list) {
    for (const n of list) {
      if (n.children.length) { place(n.children); n.y = (n.children[0].y + n.children[n.children.length - 1].y) / 2; }
      else n.y = PAD + row++ * ROW + ROW / 2;
    }
  })(forest);

  const width = acc + PAD, height = PAD * 2 + row * ROW;
  let links = "", nodes = "";
  for (const n of all) n.x = X[n.depth];
  for (const n of all) {
    const x = n.x, y = n.y, l = n.label, kind = N[n.id].k;
    for (const c of n.children) {
      const x1 = x + TX + l.w + 6, x2 = X[c.depth] - DOT - 3, m = (x1 + x2) / 2;
      const e = c.edge, vis = (e.vis ? " " + e.vis : "") + (e.find ? " " + e.find : "") + (nowhere(e) ? " off" : "");
      links += `<path class="link${vis}" d="M${x1},${y}C${m},${y} ${m},${c.y} ${x2},${c.y}"/>`;
    }
    const hit = C.matches && C.matches.has(n.id);
    const dot = n.nkids && !n.cycle ? (n.open ? "open" : "closed") : "leaf";
    const tip = n.edge ? describe(n.edge) : "root";
    nodes += `<g class="node k-${kind}${hit ? " hit" : ""}${n.edge && nowhere(n.edge) ? " off" : ""}" data-key="${n.key}"><title>${esc(N[n.id].n)} – ${esc(tip)}</title>`;
    if (hit) nodes += `<rect class="hitbg" x="${x + TX - 4}" y="${y - 11}" width="${l.w + 8}" height="22" rx="4"/>`;
    if (n.id === S.selected) nodes += `<rect class="selbg" x="${x - DOT - 4}" y="${y - 12}" width="${l.w + TX + DOT + 12}" height="24" rx="5"/>`;
    nodes += `<circle class="dot ${dot}" cx="${x}" cy="${y}" r="${dot === "leaf" ? 3 : DOT}"/>`;
    nodes += `<text x="${x + TX}" y="${y + 4.5}"><tspan class="name">${esc(l.name)}</tspan>`;
    if (l.extra) nodes += `<tspan class="extra"> ${esc(l.extra)}</tspan>`;
    if (l.find) nodes += `<tspan class="${n.edge.find}">  ${esc(l.find)}</tspan>`;
    if (l.cond) nodes += `<tspan class="cond">  ${esc(l.cond)}</tspan>`;
    if (l.mark) nodes += `<tspan class="mark${n.cycle ? " cycle" : ""}">  ${esc(l.mark)}</tspan>`;
    nodes += `</text></g>`;
  }

  const canvas = $("canvas");
  if (!forest.length) {
    canvas.innerHTML = `<div id="empty" class="muted">${C.keep ? "Nothing in this view leads to a dependency matching the filter." : "This view is empty."}</div>`;
  } else {
    canvas.innerHTML = `<svg width="${width}" height="${height}" viewBox="0 0 ${width} ${height}">${links}${nodes}</svg>`;
  }
  $("count").textContent = C.matches ? `${C.matches.size} match${C.matches.size === 1 ? "" : "es"}` : `${forest.length} root${forest.length === 1 ? "" : "s"}`;
  renderChrome();
  renderPanel();
}

// ---- Findings ---------------------------------------------------------------
const HELP = {
  "undeclared": "The target uses a header of a target it does not link, not even indirectly.",
  "transitive-only": "The header is only available because a linked target passes it on.",
  "ambiguous": "Several targets could own the header, and none of them is linked directly.",
  "possibly-unused": "The target is linked, but none of its headers is used. Only a hint: it can still be needed.",
  "orphan": "Files in no target that no captured file includes.",
  "inactive": "Files that are only in a target under a condition that holds in none of the examined builds.",
  "included-only": "Files in no target that are reached through #include. Normal for headers.",
};
const link = i => `<a href="#" data-id="${i}">${esc(N[i].n)}</a>`;
function renderFindings() {
  const pats = parsePatterns(S.filter);
  const hit = names => !pats.length || names.some(n => pats.some(p => (p.re ? p.re.test(n.toLowerCase()) : n.toLowerCase().includes(p.s))));
  const groups = new Map(Object.keys(HELP).map(k => [k, []]));
  for (const f of D.findings) {
    if (!active(f.a) || !hit([N[f.t].n, f.on, ...f.c])) continue;
    const owner = f.o !== null ? link(f.o) : esc(f.on || f.c.join(" or "));
    const notes = [f.cf + " confidence", f.via.length && "via " + f.via.join(" → "), activity(f.a)].filter(Boolean);
    const lines = f.e.map(e => `<li>${esc(e[0])}${e[1] ? ` <span class="muted">if ${esc(e[1])}</span>` : ""}</li>`).join("");
    const more = f.n > f.e.length ? `<li class="muted">and ${f.n - f.e.length} more, see the JSON export</li>` : "";
    const head = `${link(f.t)} → ${owner} <span class="muted">(${esc(notes.join("; "))})</span>`;
    groups.get(f.k).push(lines ? `<li><details${S.auto ? " open" : ""}><summary>${head}</summary><ul>${lines}${more}</ul></details></li>` : `<li>${head}</li>`);
  }
  for (const u of D.uncaptured) {
    if (!hit([u.file, ...u.targets, ...u.depends_on])) continue;
    const notes = [u.confidence + " confidence"];
    if (u.targets.length) notes.push((u.category === "inactive" ? "in " : "may belong to ") + u.targets.join(", ") + (u.condition ? " if " + u.condition : ""));
    if (u.mentioned_in) notes.push("mentioned in " + u.mentioned_in);
    if (u.included_by) notes.push("included by " + u.included_by);
    if (u.depends_on.length) notes.push("depends on " + u.depends_on.join(", "));
    groups.get(u.category).push(`<li><b>${esc(u.file)}</b> <span class="muted">(${esc(notes.join("; "))})</span></li>`);
  }
  let total = 0, out = "";
  for (const [kind, items] of groups) {
    if (!items.length) continue;
    total += items.length;
    out += `<section><h2 class="f-${kind}">${kind} (${items.length})</h2><p class="muted">${HELP[kind]}</p><ul>${items.join("")}</ul></section>`;
  }
  const files = S.config && D.uncaptured.length ? `<p class="muted">Files in no target are judged over all configurations.</p>` : "";
  $("canvas").innerHTML = `<div id="findings">${files}${out || `<p class="muted">${pats.length || S.config ? "No finding matches the selection." : "No findings."}</p>`}</div>`;
  $("count").textContent = `${total} finding${total === 1 ? "" : "s"}`;
}

// ---- Header, focus bar, details panel ----------------------------------------
function renderChrome() {
  $("views").innerHTML = Object.entries(D.views).map(([k, v]) =>
    `<button data-view="${k}" class="${k === S.view ? "on" : ""}">${esc(v.label)}${v.count !== undefined ? ` (${v.count})` : ""}</button>`).join("");
  $("incs").hidden = S.view !== "targets" || !D.findings.some(f => INCLUDE_KINDS.includes(f.k));
  const fb = $("focusbar");
  if (S.focus !== null) {
    fb.className = "on";
    fb.innerHTML = `<span class="muted">${S.reverse ? "Who uses" : "Dependencies of"}</span> <b>${esc(N[S.focus].n)}</b>
      &nbsp;<button id="unfocus">✕ Back to overview</button>
      ${S.reverse && C.matches ? `&nbsp;<span class="muted">The filter only highlights in this view.</span>` : ""}`;
  } else { fb.className = ""; fb.innerHTML = ""; }
}

function edgeList(list, empty) {
  if (!list.length) return `<p class="muted">${empty}</p>`;
  return "<ul>" + list.map(e => `<li class="k-${N[e.to].k}"><a href="#" data-id="${e.to}">${esc(N[e.to].n)}</a>
    <span class="${e.find ? "f-" + e.find : "muted"}">${esc(e.text)}</span>
    <span class="muted">${esc([e.cond && "if " + e.cond, activity(e.act)].filter(Boolean).join("; "))}
    ${e.at.length ? `<br>${e.at.map(esc).join("<br>")}` : ""}</span></li>`).join("") + "</ul>";
}

function renderPanel() {
  const p = $("panel"), v = D.views[S.view];
  if (S.selected === null) {
    p.innerHTML = `<h2>${esc(D.title)}</h2>
      <p class="muted">${N.length} nodes · ${D.edges.length} edges · generated ${esc(D.generated)}</p>
      <h3>How to use</h3>
      <ul>
        <li>Click a node to expand or collapse it and to show its details here.</li>
        <li>The filter works like <code>--dep</code>: case-insensitive substring, or a glob such as <code>Qt6::*</code>. Several patterns are combined with OR.</li>
        <li>A subtree that already appears higher up is collapsed and marked <i>↑ shown above</i>.</li>
        <li>Use <i>Who uses this?</i> in the details to see everything that depends on a node.</li>
      </ul>
      <h3>Legend</h3>
      <div class="legend">
        <span class="k-target"><span class="sw"></span></span><span>Target defined in the project</span>
        <span class="k-package"><span class="sw"></span></span><span>External package or component</span>
        <span class="k-unknown"><span class="sw"></span></span><span>Referenced, not defined (system library …)</span>
        <span class="k-file"><span class="sw"></span></span><span>CMake file</span>
        <span class="ln"></span><span>public link</span>
        <span class="ln private"></span><span>private link</span>
        <span class="ln interface"></span><span>interface link</span>
        ${D.findings.length ? `<span class="ln undeclared"></span><span>uses headers without any link</span>
        <span class="ln transitive-only"></span><span>uses headers of an indirect dependency</span>` : ""}
        ${D.labels.length ? `<span class="muted">faded</span><span>not active in any examined configuration</span>` : ""}
      </div>`;
    return;
  }
  if (S.view === "findings") {  // the details describe links
    const T = D.views.targets;
    C = { ...C, R: new Set([...T.rels, ...INCLUDE_KINDS]) };
  }
  const i = S.selected, x = N[i], w = S.view === "findings" ? D.views.targets : v;
  const outs = OUT[i].filter(e => has(e, C.R)), ins = IN[i].filter(e => has(e, C.R));
  p.innerHTML = `<h2 class="k-${x.k}">${esc(x.n)}</h2>
    <div class="muted">${esc([x.k, x.t, x.v].filter(Boolean).join(" · "))}</div>
    ${x.f ? `<div class="muted">defined in ${esc(x.f)}</div>` : ""}
    <div class="actions">
      <button data-act="deps">${esc(w.focus_label)}</button>
      <button data-act="users">Who uses this?</button>
      <button data-act="close">Close</button>
    </div>
    <h3>${esc(w.out_label)} (${outs.length})</h3>${edgeList(outs, "none")}
    <h3>${esc(w.in_label)} (${ins.length})</h3>${edgeList(ins, "none")}`;
}

function renderDiagnostics() {
  const unknown = N.filter(x => x.k === "unknown").map(x => x.n);
  const parts = [];
  if (D.cycles.length) parts.push(`${D.cycles.length} cycle${D.cycles.length === 1 ? "" : "s"}`);
  if (unknown.length) parts.push(`${unknown.length} unresolved`);
  if (D.warnings.length) parts.push(`${D.warnings.length} warning${D.warnings.length === 1 ? "" : "s"}`);
  const el = $("diag");
  if (!parts.length) { el.style.display = "none"; return; }
  const li = items => items.map(t => `<li>${esc(t)}</li>`).join("");
  el.innerHTML = `<summary>⚠ ${parts.join(" · ")}</summary>
    ${D.cycles.length ? `<b>Cyclic dependencies</b><ul>${li(D.cycles.map(c => c.concat(c[0]).map(i => N[i].n).join(" → ")))}</ul>` : ""}
    ${unknown.length ? `<b>Unresolved (system libraries etc.)</b><ul>${li(unknown)}</ul>` : ""}
    ${D.warnings.length ? `<b>Warnings</b><ul>${li(D.warnings)}</ul>` : ""}`;
}

// ---- Events -------------------------------------------------------------------
function resetTree(auto) { S.open.clear(); S.auto = auto; }
const filtering = () => S.filter.trim() !== "";

$("canvas").addEventListener("click", ev => {
  const a = ev.target.closest("a[data-id]");
  if (a) { ev.preventDefault(); S.selected = +a.dataset.id; renderPanel(); return; }
  const g = ev.target.closest(".node");
  if (!g) return;
  const n = byKey.get(g.dataset.key);
  const expanding = n.nkids && !n.cycle && !n.open;
  if (n.nkids && !n.cycle) S.open.set(n.key, !n.open);
  S.selected = n.id;
  render();
  if (expanding) revealChildren(n.key);
});
// Scroll horizontally so that the children of a freshly expanded node are visible.
function revealChildren(key) {
  const n = byKey.get(key), canvas = $("canvas");
  if (!n || !n.children.length) return;
  const right = Math.max(...n.children.map(c => c.x + TX + c.label.w)) + PAD;
  if (right > canvas.scrollLeft + canvas.clientWidth) {
    canvas.scrollLeft = Math.min(n.x - DOT - PAD, right - canvas.clientWidth);
  }
}
$("views").addEventListener("click", ev => {
  const b = ev.target.closest("button[data-view]");
  if (!b || b.dataset.view === S.view) return;
  S.view = b.dataset.view; S.focus = null; S.reverse = false;
  resetTree(filtering()); render();
});
$("focusbar").addEventListener("click", ev => {
  if (!ev.target.closest("#unfocus")) return;
  S.focus = null; S.reverse = false; resetTree(filtering()); render();
});
$("panel").addEventListener("click", ev => {
  const a = ev.target.closest("a[data-id]");
  if (a) { ev.preventDefault(); S.selected = +a.dataset.id; render(); return; }
  const b = ev.target.closest("button[data-act]");
  if (!b) return;
  if (b.dataset.act === "close") { S.selected = null; render(); return; }
  if (S.view === "findings") S.view = "targets";
  S.focus = S.selected; S.reverse = b.dataset.act === "users";
  resetTree(true); $("canvas").scrollTo(0, 0); render();
});
$("expand").addEventListener("click", () => { resetTree(true); render(); });
$("collapse").addEventListener("click", () => { resetTree(false); render(); });
$("config").addEventListener("change", ev => {
  const v = ev.target.value;
  S.config = v === "" ? null : new Set(v.split(",").map(Number));
  render();
});
$("showincs").addEventListener("change", ev => { S.includes = ev.target.checked; render(); });
let timer = null;
$("filter").addEventListener("input", ev => {
  clearTimeout(timer);
  timer = setTimeout(() => { S.filter = ev.target.value; resetTree(filtering() || S.focus !== null); render(); }, 150);
});
document.addEventListener("keydown", ev => {
  if (ev.key === "/" && document.activeElement !== $("filter")) { ev.preventDefault(); $("filter").focus(); }
});

// ---- Start ------------------------------------------------------------------
document.title = D.title + " – CMake dependencies";
$("title").textContent = D.title;
$("filter").value = S.filter;
if (D.labels.length) {
  const options = D.presets.map(([name, own]) => [name + " (any configuration)", own]).concat(D.labels.map((l, i) => [l, [i]]));
  options.sort((a, b) => a[1][0] - b[1][0] || b[1].length - a[1].length);
  $("config").innerHTML = `<option value="">All configurations</option>` + options.map(([l, own]) => `<option value="${own}">${esc(l)}</option>`).join("");
  $("config").hidden = false;
}
S.auto = filtering();
renderDiagnostics();
render();
})();
</script>
</body>
</html>
"""
