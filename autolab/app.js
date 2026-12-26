"use strict";
/* The page. It polls /api/state, redraws only the cards whose data changed, and sends every change to /api/do.
   A button is identified by its action and arguments, so it keeps its loading state across redraws. */

let S = null, tag = null, skew = 0;
const saved = JSON.parse(localStorage.getItem("lab") || "{}");
const ui = {proposal: null, type: "all", filter: "current", tab: "queue", open: [], ...saved, type: "all", search: ""};
const open = new Set(ui.open);
const busy = new Map();        // button key -> operation id, or true while the request is on its way
const cards = new Map();       // card key -> {json, el}
const docs = new Map();        // path@mtime -> text
const orders = new Map();      // server -> uncommitted order of its queue
let unreachable = false;

const persist = () => localStorage.setItem("lab", JSON.stringify({...ui, open: [...open]}));
const $ = id => document.getElementById(id);

/* ------------------------------------------------------------------------------------------------ building blocks */
function h(tagName, attrs, ...kids) {
  const e = document.createElement(tagName);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k.startsWith("aria-") && typeof v === "boolean") { e.setAttribute(k, v); continue; }
    if (v === null || v === undefined || v === false) continue;
    if (k === "html") e.innerHTML = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k in {value: 1, checked: 1, disabled: 1, selected: 1, hidden: 1}) e[k] = v;
    else e.setAttribute(k === "cls" ? "class" : k, v === true ? "" : v);
  }
  for (const k of kids.flat(Infinity)) if (k !== null && k !== undefined && k !== false && k !== "") e.append(k.nodeType ? k : String(k));
  return e;
}
const badge = (text, tone) => h("span", {cls: "badge " + (tone || "")}, text);
const TONE = {done: "good", failed: "bad", running: "live", cancelling: "warn", stopped: "warn", queued: "live", not_analysed: "warn",
  confirmed: "good", refuted: "bad", inconclusive: "warn", pass: "good", fail: "bad", ACTIVE: "live", CONCLUDED: "good", refused: "bad"};
const HUMAN = () => h("span", {cls: "tag", title: "Agents cannot change this field"}, "human only");

function clock(t) {
  const d = new Date(t * 1000), today = new Date().toDateString() === d.toDateString();
  return d.toLocaleString([], today ? {hour: "2-digit", minute: "2-digit"} : {weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"});
}
function span(s) {
  const m = Math.round(s / 60);
  return s < 90 ? `${Math.round(s)} s` : m < 60 ? `${m} min` : `${Math.floor(m / 60)} h` + (m % 60 ? ` ${m % 60} min` : "");
}
const now = () => Date.now() / 1000 + skew;

function message(text, tone, also) {   // also: {label, run}, a button in it
  const box = h("div", {cls: "message " + (tone || "")}, h("div", {cls: "grow"}, text),
    also ? h("button", {type: "button", onclick: () => { box.remove(); also.run(); }}, also.label) : null,
    h("button", {cls: "icon", "aria-label": "Dismiss", onclick: () => box.remove()}, "✕"));
  $("messages").append(box);
  if (tone !== "bad") setTimeout(() => box.remove(), also ? 15000 : 6000);
}

/* The servers. An item runs on i.on; a page shows one queue at a time (ui.server). */
const serverOf = name => S.servers.find(x => x.name === name);
const shownServer = () => serverOf(ui.server) || S.servers.find(x => x.default) || S.servers[0];
const onLocal = i => (serverOf(i.on) || {}).type === "local";
const labPath = () => S.root.replace(S.project_root + "/", "");
const place_ = i => i.on || "no server yet";

/* ------------------------------------------------------------------------------------------------ talking to the API */
async function send(action, args) {
  const r = await fetch("/api/do", {method: "POST", headers: {"X-Lab": "1", "Content-Type": "application/json"}, body: JSON.stringify({action, args})});
  const j = await r.json();
  if (j.refused) throw Object.assign(new Error(j.refused), {refused: true});
  if (j.error) throw new Error(j.error);
  return j;
}
const keyOf = (action, args) => action + JSON.stringify(args || {});

async function act(action, args, then) {
  const key = keyOf(action, args);
  if (busy.has(key)) return;
  busy.set(key, true); paintBusy();
  try {
    const r = await send(action, args || {});
    if (r.op) busy.set(key, r.op);
    else { busy.delete(key); if (r.message) message(r.message, "good"); }
    if (then) then(r);
  } catch (e) {
    busy.delete(key);
    message(e.refused ? e.message : "This did not work: " + e.message, "bad");
    if (action === "commit_queue") orders.delete(args.server);
  }
  paintBusy();
  await poll();
}

function btn(label, action, args, o = {}) {
  const key = keyOf(action, args);
  return h("button", {type: "button", cls: o.cls, "data-key": key, "data-label": label, title: o.title, disabled: o.disabled, "aria-label": o.aria,
    onclick: () => { if (!o.confirm || confirm(o.confirm)) act(action, args, o.then); }}, label);
}
function paintBusy() {
  for (const b of document.querySelectorAll("button[data-key]")) {
    const on = busy.has(b.dataset.key);
    if (on === (b.getAttribute("aria-busy") === "true")) continue;
    b.setAttribute("aria-busy", on);
    if (on) { b.dataset.was = b.disabled; b.disabled = true; b.replaceChildren(h("span", {cls: "busy"}, b.dataset.label)); }
    else { b.disabled = b.dataset.was === "true"; b.replaceChildren(b.dataset.label); }
  }
}

let timer = null, polling = null;
function poll() {
  if (polling) return polling;
  clearTimeout(timer);
  polling = (async () => {
    try {
      const j = await (await fetch("/api/state?tag=" + (tag || ""))).json();
      if (j.error) throw new Error(j.error);
      unreachable = false;
      if (!j.same) { S = j; tag = j.tag; skew = j.now - Date.now() / 1000; settle(); }
      render();
    } catch (e) { unreachable = e.message || "no answer"; if (S) banners(); }
    polling = null;
    const active = S && S.ops.some(o => !o.ended);
    timer = setTimeout(poll, unreachable ? 5000 : active || busy.size ? 700 : 2500);
  })();
  return polling;
}
/* Release buttons whose operation has ended and report the outcome. */
function settle() {
  const byId = new Map(S.ops.map(o => [o.id, o]));
  for (const [key, id] of busy) {
    if (id === true) continue;
    const o = byId.get(id);
    if (o && !o.ended) continue;
    busy.delete(key);
    if (!o) continue;
    if (o.state === "done") { if (o.message) message(o.message, "good"); }
    else if (o.state === "cancelled") message(`Cancelled: ${o.label}`);
    else message(`${o.label}\n${o.error}`, "bad");
    if (key.startsWith("commit_queue")) orders.delete(o.subject);
  }
}

/* ---------------------------------------------------------------------------------------------------- shared pieces */
/* A section that opens. The long kinds scroll in a box of limited height. */
const LONG = /^(spec|doc|global|figs|tests|readme|items|smoke):/;
function fold(key, title, content, o = {}) {
  const d = h("details", {cls: o.box === false ? "" : "box", open: open.has(key), "data-fold": key}, h("summary", {}, title));
  let filled = false;
  const fill = () => { if (!filled) { filled = true; const parts = [content()].flat(Infinity).filter(Boolean); d.append(...(LONG.test(key) ? [h("div", {cls: "foldbody", tabindex: 0, "data-scroll": key}, parts)] : parts)); paintBusy(); } };
  d.fill = fill;
  if (open.has(key)) fill();
  d.addEventListener("toggle", () => { d.open ? open.add(key) : open.delete(key); persist(); if (d.open) fill(); });
  return d;
}
function doc(path, mtime) {
  const el = h("div", {cls: "doc"}, h("p", {cls: "muted"}, "Loading…")), key = path + "@" + mtime, before = docs.get(path);
  const put = t => { el.innerHTML = t.trim() ? md(t, path.replace(/\/[^/]*$/, "")) : '<p class="muted">Empty.</p>'; };
  if (before !== undefined) put(before);   // the last version, until the new one is here
  if (docs.has(key)) put(docs.get(key));
  else fetch(fileURL(path)).then(r => r.ok ? r.text() : Promise.reject(new Error("The file is missing: " + path)))
    .then(t => { docs.set(key, t); docs.set(path, t); if (t !== before) put(t); }, e => el.replaceChildren(h("p", {cls: "badge bad"}, e.message)));
  return el;
}
const prose = (text, base, empty) => text && text.trim() ? h("div", {cls: "doc", html: md(text, base)}) : h("p", {cls: "muted"}, empty || "Not written yet.");

let docWindow = null;          // the open documentation window: {key, draw}
/* False if the reader wants to keep typing. Closing the window ends the edit in it. */
function leaveDoc() {
  const e = docWindow && editors.get(docWindow.key);
  if (e && !same(e.draft, e.base) && !confirm("Discard your changes?")) return false;
  const key = docWindow && docWindow.key; docWindow = null;
  if (e) closeEditor(key);
  return true;
}
$("viewer").addEventListener("cancel", e => { if (!leaveDoc()) e.preventDefault(); });
$("viewer").addEventListener("close", () => { if (docWindow) leaveDoc(); });
function showDialog(title, ...body) {
  const v = $("viewer");
  body = body.flat().filter(Boolean); const isSub = x => x.nodeType && x.classList.contains("subtitle");   // a subtitle stays in place with the title
  v.replaceChildren(h("div", {cls: "row"}, h("h2", {id: "viewer-title", cls: "grow"}, title), h("button", {type: "button", onclick: () => leaveDoc() && v.close()}, "Close"), body.filter(isSub)), h("div", {id: "viewer-body", tabindex: 0, role: "region", "aria-labelledby": "viewer-title"}, body.filter(x => !isSub(x))));   // only the body scrolls
  if (!v.open) v.showModal();
  $("viewer-body").scrollTop = 0;
}
const lastOf = i => i.attempts[i.attempts.length - 1];
const dirOf = a => { const x = serverOf(a.server); return x && x.type === "ssh" ? `${x.dir}/runs/${a.dir}` : x ? `${labPath()}/runs/${a.dir}` : `runs/${a.dir}`; };
/* The end of an item's log. More lines are added at the top; what you read stays where it is. */
let logLines = 300;            // as last chosen with Show
async function showLog(i) {
  let shown = logLines;
  const pre = h("pre", {cls: "wrap log", tabindex: 0}, "Loading…"), info = h("span", {cls: "small muted grow", role: "status"});
  const count = h("input", {type: "number", min: 1, step: 1, value: logLines, "aria-label": "Number of lines", onkeydown: e => { if (e.key === "Enter") choose(); }});
  const load = async (n, end) => {   // n = 0: the whole log
    if (!(n >= (end ? 1 : 0))) return message("Give a number of lines, 1 or more.", "bad");
    buttons.forEach(b => { b.disabled = true; }); info.textContent = "Loading…";
    const before = pre.scrollHeight - pre.scrollTop;   // distance from the end
    let r; try { r = await (await fetch(`/api/log?id=${i.id}&lines=${Math.round(n)}`)).json(); } catch (e) { r = {error: e.message}; }
    buttons.forEach(b => { b.disabled = false; });
    if (r.error) { info.textContent = r.error; if (pre.textContent === "Loading…") pre.textContent = ""; return; }
    pre.textContent = r.text || "Empty."; info.textContent = r.lines >= r.total ? `All ${r.total} lines` : `The last ${r.lines} of ${r.total} lines`;
    if (n) count.value = shown = Math.round(n);
    more.disabled = all.disabled = r.lines >= r.total;
    pre.scrollTop = end ? pre.scrollHeight : pre.scrollHeight - before;
  };
  const choose = async () => { await load(Number(count.value), true); logLines = shown; };
  const more = h("button", {type: "button", onclick: () => load(shown + 500)}, "Load 500 more"), all = h("button", {type: "button", onclick: () => load(0)}, "Load all");
  const buttons = [more, all, h("button", {type: "button", onclick: choose}, "Show"), h("button", {type: "button", title: "Read the log again and go to its end", onclick: () => load(shown, true)}, "Refresh")];
  showDialog(`Log of ${i.name}`, h("div", {cls: "row logbar"}, h("label", {}, "Last ", count, " lines"), buttons[2], more, all, buttons[3], info), h("p", {cls: "small muted"}, `File on ${lastOf(i).server}: `, h("code", {}, dirOf(lastOf(i)) + "/stdout.log")), pre);
  await load(logLines, true);
}
/* The documentation of a queue item, a test or a figure: a window with the text and an Edit button. x: {kind, id, task, doc: {path, mtime} or null}. */
const DOC_START = {
  item: "## What it takes\n\n\n## What it does\n\n\n## What it writes\n\n\n## How to read it\n\n",
  test: "## What it reads\n\n\n## What it does\n\n\n## What it writes\n\n\n## How to read it\n\n",
  artifact: "## What it shows\n\n\n## Where the data comes from\n\n\n## How to read it\n\n"};
const docBtn = x => h("button", {type: "button", cls: x.doc ? "" : "nodoc", title: x.doc ? "What it does and how to read it" : "Nobody has described it yet", "aria-label": `${x.doc ? "Documentation" : "Write documentation"} of ${x.name || x.id}`, onclick: () => showDoc(x)}, x.doc ? "Documentation" : "Write documentation");
async function showDoc(x) {
  const key = `doc:${x.kind}:${x.task || ""}:${x.id}`, scope = x.task ? x.task.split(".")[0] : "queue", name = x.name || x.id;
  let text = "";
  if (x.doc) {
    const f = await fetch(fileURL(x.doc.path) + "&v=" + Date.now()).catch(() => null);
    if (!f || !f.ok) return message("The documentation could not be read.", "bad");
    text = await f.text();
  }
  const save = async d => { const ok = await put("set_doc", {kind: x.kind, id: x.id, task: x.task || null, text: d.v, base: text}); if (ok) text = d.v; return ok; };
  const draw = () => {
    const now_ = {v: text.trim() ? text : DOC_START[x.kind]}, path = x.doc ? x.doc.path.replace(S.project_root + "/", "") : null;
    const top = docWindow.drawn ? $("viewer-body").scrollTop : 0;
    // Both states have the same heading row, and the text box gets the height of the text, so nothing moves when Edit is pressed.
    showDialog("Documentation: " + name, h("p", {cls: "small muted subtitle"}, path ? ["File: ", h("code", {}, path), " · "] : null, "Markdown. Saving an empty text deletes the documentation."),
      editors.has(key) ? editor(key, [{name: "v", label: "Text", long: true, rows: 22}], now_, save)
        : h("div", {}, h("h4", {cls: "edithead"}, "Text", " ", editBtn(key, scope, now_, "documentation of " + name, text.trim() ? "Edit" : "Write")),
          view(text.trim() ? key : null, prose(text, S.root, "Nobody has described it yet."))));
    $("viewer-body").scrollTop = top; docWindow.drawn = true;
  };
  if (!leaveDoc()) return;
  docWindow = {key, draw}; draw();
}
const showText = (title, text) => showDialog(title, h("pre", {cls: "wrap", tabindex: 0}, text || "Empty."));
document.addEventListener("click", e => {
  const a = e.target.closest && e.target.closest("a[data-md]");
  if (a && !e.metaKey && !e.ctrlKey) { e.preventDefault(); showDialog(a.dataset.md.split("/").slice(-2).join("/"), doc(a.dataset.md, Date.now())); }
});

async function copy(text, what) {
  try { await navigator.clipboard.writeText(text); message(`${what} copied.${/terminal/.test(what) ? " Paste it in your project's folder." : ""}`, "good"); }
  catch (e) { showText(`${what}: copy it from here`, text); }
}
/* The scripts a command runs, as buttons that show their code. */
function scripts(text, dir) {
  const found = new Map();
  for (const [m] of text.matchAll(/(\$TASK|\$PROJECT|\$CODE\/common|\.|\b(?:tests|analysis|methods|repos))\/[\w./-]*\w\.(py|sh|r|R|jl|js|m|toml|yaml|yml)\b/g))
    found.set(m, m.startsWith("$TASK") ? S.root + "/" + dir + m.slice(5) : m.startsWith("$PROJECT") ? S.project_root + m.slice(8) : S.root + "/common/" + m.replace(/^\$CODE\/common\//, "").replace(/^\.\//, ""));
  return [...found].map(([m, path]) => h("button", {type: "button", title: path, onclick: async () => {
    const x = await fetch(fileURL(path) + "&v=" + Date.now());
    showDialog(path.replace(S.project_root + "/", ""), h("p", {cls: "small muted"}, "Change it in your editor; the next run uses the new version. Tests and figures share common/tests and common/analysis, so other tasks may use this script too."), h("pre", {tabindex: 0}, x.ok ? await x.text() : "This file does not exist, or is outside the served folders."));
  }}, "Show " + m.split("/").pop()));
}
const command = (key, text, label, more, ekey, edit, env, after) => fold(key, label || "Show command", () => [after ? h("h5", {}, "Test run") : null, ekey && editors.has(ekey) ? edit() : [h("pre", {cls: "wrap", tabindex: 0, "data-view": ekey}, text), h("div", {cls: "row"}, more, copyBtn(env, text))], envList(env), after], {box: false});

/* ---- editing in place. Every editable thing has its own Edit button; while an editor is open, agents cannot write that one field. */
const editors = new Map();     // key -> {scope, target, base, draft}; the draft survives redraws of the card
const drafts = new Map();      // the same for the forms that stand on the page: form key -> {base, draft}
const held = new Set();        // fields locked by an open editor of this tab
let lockCalls = Promise.resolve();
const lock = (scope, on) => lockCalls = lockCalls.then(() => send("set_edit_mode", {scope, on})).then(poll, e => message(`Agents could not be ${on ? "kept out" : "let back in"}: ` + e.message, "bad"));
const editingIn = scope => [...editors.values()].some(e => e.scope === scope);
const editingAt = target => [...editors.values()].some(e => e.target === target);
/* The field an editor changes, named as in write_targets() of api.py: "P2/conclusion", "P2.T10/H2/text", "P2.T10/test:exact/def", "queue/FDcont/doc". */
function targetOf(key) {
  const item = id => (S.items.find(i => i.id === id) || {name: id}).name;
  let m;
  if ((m = key.match(/^doc:(\w+):([^:]*):([^]*)$/))) return m[1] === "item" ? `queue/${item(m[3])}/doc` : `${m[2]}/${m[1]}:${m[3]}/doc`;
  if ((m = key.match(/^(?:T:[^|]+|Q)\|(?:reads:[^]*:|\w+:)?item:(Q\d+)$/))) return `queue/${item(m[1])}/def`;
  if ((m = key.match(/^(?:T:[^|]+|Q)\|(?:reads:[^]*:|\w+:)?inote:(Q\d+):(\w+)$/))) return `queue/${item(m[1])}/${m[2]}`;
  if ((m = key.match(/^T:([^|]+)\|(?:row:[^|]*\|)?(test|art):([^]*)$/))) return `${m[1]}/${m[2] === "art" ? "artifact" : "test"}:${m[3]}/def`;
  if ((m = key.match(/^T:([^|]+)\|(H\d+):(\w+)$/))) return `${m[1]}/${m[2]}/${m[3]}`;
  if ((m = key.match(/^[PT]:([^|]+)\|(\w+)$/))) return `${m[1]}/${m[2]}`;
  throw new Error("No field for the editor " + key);
}
const openIn = prefix => [...editors.keys()].filter(k => k.startsWith(prefix));
const same = (x, y) => JSON.stringify(x) === JSON.stringify(y);
const letGo = () => { if (document.activeElement && document.activeElement !== document.body) document.activeElement.blur(); };

function openEditor(key, scope, values, name) {
  const target = targetOf(key);
  if (!editingAt(target)) { held.add(target); lock(target, true); }
  const seen = [...document.querySelectorAll("[data-view]")].find(x => x.dataset.view === key);   // the text that turns into a text box of the same size
  editors.set(key, {scope, target, name, h: seen ? seen.getBoundingClientRect().height : 0, base: {...values}, draft: {...values}});
  letGo(); render(); if (docWindow) docWindow.draw();
  const f = [...document.querySelectorAll("form.editor")].find(x => x.dataset.editor === key), el = f && f.querySelector("textarea, input, select");
  if (!el) return;
  el.focus({preventScroll: true});   // with the cursor at the start: at the end of a long text the browser would scroll there
  if (/^(text|textarea)$/.test(el.type)) { el.setSelectionRange(0, 0); el.scrollTop = 0; }
  const top = f.getBoundingClientRect().top;
  if (top < 0 || top > innerHeight - 80) f.scrollIntoView({block: "start"});
}
function closeEditor(key) {
  const e = editors.get(key);
  if (!e) return;
  editors.delete(key);
  if (!editingAt(e.target)) { held.delete(e.target); lock(e.target, false); }
  letGo(); render(); if (docWindow && docWindow.key === key) docWindow.draw();
}
setInterval(() => held.forEach(target => lock(target, true)), 5 * 60 * 1000);   // an untouched lock ends after 30 minutes
addEventListener("beforeunload", e => { if ([...editors.values()].some(x => !same(x.draft, x.base))) e.preventDefault(); });
addEventListener("pagehide", () => held.forEach(target => fetch("/api/do", {method: "POST", keepalive: true, headers: {"X-Lab": "1"}, body: JSON.stringify({action: "set_edit_mode", args: {scope: target, on: false}})})));

/* Send one change and wait for its end. Returns the reply, or null after showing why it failed. */
async function put(action, args) {
  try {
    const r = await send(action, args);
    if (r.op) {
      for (;;) {
        await new Promise(ok => setTimeout(ok, 300)); await poll();
        const o = S.ops.find(x => x.id === r.op);
        if (!o || o.ended) { if (o && o.state !== "done") throw new Error(o.error || o.state); break; }
      }
    }
    return r;
  } catch (e) { message(e.refused ? e.message : "This did not work: " + e.message, "bad"); return null; }
}
const editBtn = (key, scope, values, name, label, before) => h("button", {type: "button", cls: "edit", "aria-label": `${label || "Edit"}: ${name}`, onclick: e => { e.preventDefault(); if (before) before(e); openEditor(key, scope, values, name); }}, label || "Edit");

/* Keeps agents out of a whole proposal or the queue. An open editor keeps them out of its own field only. */
const keepOut = (scope, kept, title) => btn(kept ? "Let agents back in" : "Keep agents out", "set_edit_mode", {scope, on: !kept}, {cls: kept ? "keepout primary" : "keepout", title});

/* One input of a form. x: {name, label, long, rows, code, type, options, checks, hint, required, human}.
   x.size: {h} makes a text box exactly h pixels high; it grows when more is typed. x.look: "text" or "pre", what it stands in for. */
function control(x, value, put_) {
  if (x.type === "check") return h("p", {}, h("label", {}, h("input", {type: "checkbox", name: x.name, checked: !!value, onchange: e => put_(e.target.checked)}), x.label));
  if (x.checks) return h("fieldset", {}, h("legend", {}, x.label), x.checks.length ? x.checks.map(([v, t]) => h("label", {cls: "line"}, h("input", {type: "checkbox", checked: value.includes(v), onchange: e => { value = e.target.checked ? [...value, v] : value.filter(y => y !== v); put_(value); }}), t)) : h("p", {cls: "muted small"}, x.none));
  const on = e => put_(x.type === "number" ? (e.target.value === "" ? "" : Number(e.target.value)) : e.target.value);
  const o = {name: x.name, "aria-label": x.aria, required: x.required, cls: x.code ? "code" : null, spellcheck: x.code ? "false" : null};
  const el = x.options ? h("select", {name: x.name, onchange: on}, x.options.map(([v, t]) => h("option", {value: v, selected: v === value}, t)))
    : x.long ? h("textarea", {...o, rows: x.rows || 4, oninput: on}) : h("input", {...o, type: x.type || "text", step: "any", oninput: on});
  if (!x.options) el.value = value === undefined || value === null ? "" : value;
  if (x.size) {
    el.classList.add("as-" + x.look);
    if (x.long && x.size.h) {
      el.classList.add("sized"); el.style.height = x.size.h + "px";
      el.addEventListener("input", () => { const want = Math.min(el.scrollHeight + 2, Math.max(x.size.h, .6 * innerHeight)); if (want > el.offsetHeight) { el.style.height = want + "px"; x.size.h = want; } });
    }
  }
  return h("label", {cls: "field"}, x.label ? h("span", {}, x.label, " ", x.human ? HUMAN() : null) : null, el, x.hint ? h("small", {cls: "muted"}, x.hint) : null);
}

/* Save and Cancel stand where the Edit button was. o.also: {label, run} a second way to save; o.remove: {label, ask, run}. */
const goers = new Map();       // editor key -> its save function
const saveCancel = (key, o = {}) => [h("button", {cls: "primary", form: "edit:" + key, "data-label": "Save", "data-for": key, title: "Ctrl/Cmd + Enter"}, "Save"),
  o.also ? h("button", {type: "button", "data-for": key, "data-label": o.also.label, onclick: e => { e.preventDefault(); goers.get(key)(e.currentTarget, o.also.run); }}, o.also.label) : null,
  h("button", {type: "button", "data-for": key, title: "Esc", onclick: e => { e.preventDefault(); closeEditor(key); }}, "Cancel"),
  o.remove ? h("button", {type: "button", cls: "danger", "data-for": key, onclick: async e => { e.preventDefault(); if (confirm(o.remove.ask) && await o.remove.run()) { closeEditor(key); await poll(); } }}, o.remove.label || "Remove") : null];
/* The open editor `key`. now_: the values as they are on disk. save(draft) returns something true when it worked. Its first field takes the place and size of
   the text it edits (the element with data-view = key). The buttons are where Edit was: o.at = "heading": in the heading above; "after": in a row below the first
   field; "before": in a row above all fields; "inline": in one line with the fields; "outside": the caller puts saveCancel(key) into its own heading. */
function editor(key, fields, now_, save, o = {}) {
  const e = editors.get(key), at = o.at || "heading";
  if (!same(now_, e.base) && same(e.draft, e.base)) { e.base = {...now_}; e.draft = {...now_}; }
  const go = async (b, then) => {
    if (!f.reportValidity()) return;
    const all = [...document.querySelectorAll("button[data-for]")].filter(x => x.dataset.for === key); all.forEach(x => { x.disabled = true; }); b.setAttribute("aria-busy", true); b.replaceChildren(h("span", {cls: "busy"}, "Saving…"));
    const ok = same(e.draft, now_) || await save(e.draft);
    if (ok) { closeEditor(key); await poll(); if (then) then(); }
    else { all.forEach(x => { x.disabled = false; }); b.removeAttribute("aria-busy"); b.replaceChildren(b.dataset.label); }
  };
  goers.set(key, go);
  const saveIt = () => go([...document.querySelectorAll("button.primary[data-for]")].find(x => x.dataset.for === key));
  const [first, ...rest] = fields, put_ = x => v => { e.draft[x.name] = v; };
  const lead = at === "before" ? null : control({...first, label: null, human: false, aria: first.label, size: e, look: first.code ? "pre" : "text"}, e.draft[first.name], put_(first));
  const more = (at === "before" ? fields : rest).map(x => control(at === "inline" ? {...x, label: null, aria: x.label} : x, e.draft[x.name], put_(x))), buttons = at === "outside" ? null : saveCancel(key, o);
  const f = h("form", {cls: "editor " + at, id: "edit:" + key, "data-editor": key, onsubmit: ev => { ev.preventDefault(); saveIt(); }, onkeydown: ev => {
    if (ev.key === "Escape") { ev.preventDefault(); if (same(e.draft, e.base) || confirm("Discard your changes?")) closeEditor(key); }
    if (ev.key === "Enter" && (ev.metaKey || ev.ctrlKey)) { ev.preventDefault(); saveIt(); }
  }},
    at === "heading" ? h("h4", {cls: "edithead"}, first.label, " ", first.human ? HUMAN() : null, " ", buttons) : null,
    same(now_, e.base) ? null : h("p", {cls: "small"}, "⚠ This was changed by someone else since you opened it. Saving replaces their version; Cancel shows it."),
    lead, at === "inline" ? buttons : at === "after" || at === "before" ? h("div", {cls: "row"}, buttons) : null, more.length && at !== "inline" ? h("div", {cls: "more"}, more) : more);
  return f;
}
const view = (key, ...kids) => h("div", {cls: "viewof", "data-view": key}, kids);
/* One text with its heading and Edit button. at: {key, scope} of the card it is in. o.at = "outside": the heading and the button are already above it. */
function field(at, name, label, value, save, o = {}) {
  const key = at.key + name, now_ = {v: value || ""};
  if (editors.has(key)) return editor(key, [{name: "v", label, human: o.human, long: !o.line, rows: o.rows, hint: o.hint}], now_, d => save(d.v), {at: o.at});
  const edit = editBtn(key, at.scope, now_, label, value && value.trim() ? "Edit" : "Write");
  const gone = !o.remove || !(value && value.trim()) ? null : h("button", {type: "button", cls: "edit danger", "aria-label": `Remove: ${label}`, title: "Removes the note at once. No agent is disturbed.", onclick: e => o.remove(e.currentTarget)}, "Remove");
  const hide = "hide:" + key, show = "show:" + key, hidden = o.hides && (open.has(hide) || o.hides === "hidden" && !open.has(show));   // o.hides: a Show / Hide button next to Edit; "shown" or "hidden" until it is pressed
  const toggle = o.hides && value && value.trim() ? h("button", {type: "button", cls: "edit", "aria-expanded": String(!hidden), "aria-label": `${hidden ? "Show" : "Hide"}: ${label}`, onclick: () => { open.delete(hidden ? hide : show); open.add(hidden ? show : hide); persist(); render(); }}, hidden ? "Show" : "Hide") : null;
  return h("div", {}, o.at === "outside" ? null : h("h4", {}, label, " ", o.human ? HUMAN() : null, " ", edit, gone ? [" ", gone] : null, toggle ? [" ", toggle] : null), o.plain || hidden ? null : view(key, prose(value, o.base || S.root, o.empty)));
}
/* A human's notes for agents: only a button until there are some. */
const agentNotes = (at, value, save, o) => [agentNotesField(at, value, save, o), fillSend(h("div", {cls: "tosend", "data-note": targetOf(at.key + "agents")}))];
/* When the agent is told about a note: at the press of "Send now", else 3 minutes after the last change of this note. Filled in place, so it never causes a redraw. */
function fillSend(el) {
  const n = S.notify, id = el.dataset.note, mine = id in n.due, due = n.due[id], sent = n.sent[id], wait = due - now();
  const kind = !mine ? sent && now() - sent < 1800 ? "sent" : "" : due === null ? "kept" : wait > 0 ? "timer" : n.listening ? "going" : "busy";
  const s = Math.ceil(wait), text = {"": "", sent: `Sent to the agent at ${clock(sent)}`, kept: "Not sent while agents are kept out.", timer: `Goes to the agent in ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`,
    going: "Sending to the agent…", busy: "The agent is not listening now and gets it once it does (lab.py watch)."}[kind];
  if (el.dataset.kind !== kind) {
    el.dataset.kind = kind;
    el.replaceChildren(...!kind ? [] : [h("span", {cls: "small muted"}, text), ...["timer", "kept"].includes(kind) ? [btn("Send now", "send_notes", {note: id}, {title: "Tells the agent now about this note. Other notes keep their own time."})] : [],
      ...kind === "timer" ? [btn("Wait 3 min longer", "delay_notes", {note: id})] : []]);
    paintBusy();
  } else if (kind && el.firstChild.textContent !== text) el.firstChild.textContent = text;
  return el;
}
setInterval(() => S && S.notify && document.querySelectorAll(".tosend").forEach(fillSend), 1000);
const agentNotesField = (at, value, save, o) => value && value.trim() || editors.has(at.key + "agents") ? field(at, "agents", "Notes for agents", value, save, {human: true, rows: 3, ...o, remove: async b => {
  b.disabled = true;
  if (await save("")) { message("The note is removed.", "good", {label: "Undo", run: async () => { if (await save(value)) await poll(); }}); await poll(); } else b.disabled = false;
}})
  : h("div", {cls: "inrow addnote"}, editBtn(at.key + "agents", at.scope, {v: ""}, "notes for agents", "Add notes for agents"));
/* What agents wrote about one thing (P2, P2.T10 or "P2.T10 H2"), under its notes, until dismissed. */
function messages(all, about, place = about.split(".")[0], heading = "Agent messages") {
  const ms = all.filter(m => m.about === about);
  return !ms.length ? null : h("div", {cls: "msgs"}, heading ? h("h4", {}, heading) : null, ms.map(m => h("div", {cls: "msg", "data-msg": m.id},
    h("div", {cls: "grow"}, h("div", {html: md(m.text, S.root)}), h("p", {cls: "small muted"}, `${m.who}, ${clock(m.t)}`)),
    btn("Dismiss", "dismiss_message", {proposal: place, id: m.id}, {aria: "Dismiss: " + m.text.slice(0, 60)}))));
}
/* Every message that is not dismissed, newest first within its place: [{place, about, title, detail, ms}]. */
function inbox() {
  const out = [], add = (place, about, title, detail, all) => { const ms = all.filter(m => m.about === about).sort((a, b) => b.t - a.t); if (ms.length) out.push({place, about, title, detail, ms}); };
  for (const p of inOrder(S.proposals)) {
    add(p.id, p.id, `${p.id} · ${p.title}`, "", p.messages);
    for (const t of p.tasks) for (const about of new Set(t.messages.map(m => m.about))) {
      const hyp = about.split(" ")[1], x = hyp && t.hypotheses.find(x => x.id === hyp);
      add(p.id, about, `${t.id} · ${t.title}`, hyp ? `${hyp}: ${x ? x.text : "this hypothesis was removed"}` : "", t.messages);
    }
  }
  for (const i of S.items) add("queue", i.name, `Queue item ${i.name}`, [i.label, i.tasks.join(", ")].filter(Boolean).join(" · "), i.messages);
  return out;
}
const countMessages = groups => groups.reduce((n, g) => n + g.ms.length, 0), nMessages = n => `${n} message${n === 1 ? "" : "s"}`;
function inboxButton() {
  const n = countMessages(inbox());
  return n ? h("button", {type: "button", id: "inbox-count", "aria-haspopup": "dialog", title: "Messages from agents that you have not dismissed", onclick: showInbox}, nMessages(n)) : h("span", {cls: "muted small"}, "No messages");
}
const nUpdates = n => `${n} update${n === 1 ? "" : "s"}`;
const updatesButton = () => S.updates.length ? h("button", {type: "button", id: "updates-count", "aria-haspopup": "dialog", title: "Finished queue items, new test results and figures, and what agents changed, since you last dismissed them", onclick: showUpdates}, nUpdates(S.updates.length)) : h("span", {cls: "muted small"}, "No updates");
let inboxShown = "";           // what the open messages or updates window shows
function inboxList() {
  const groups = inbox();
  inboxShown = JSON.stringify(groups);
  return h("div", {id: "inbox-list"}, groups.length ? groups.map(g => h("section", {},
    h("div", {cls: "row"}, h("h3", {cls: "grow"}, g.title), h("button", {type: "button", "aria-label": `Go to ${g.about}`, onclick: () => goToMessage(g)}, "Go to")),
    g.detail ? h("p", {cls: "small muted"}, g.detail) : null, messages(g.ms, g.about, g.place, ""))) : h("p", {cls: "muted"}, "No messages. You have dismissed them all."));
}
function showInbox() { if (leaveDoc()) showDialog("Messages from agents", inboxList()); }
/* Finished items, test results, figures, documents and edits of agents, by proposal, newest first within it (api: updates.py). */
const UPDATE_KIND = {run: ["RUN", "live"], test: ["TEST", ""], plot: ["FIGURE", ""], doc: ["DOCUMENT", ""], edit: ["EDIT", ""], new: ["NEW TASK", "live"]};
const seenOf = us => Object.fromEntries(us.flatMap(u => u.covers.map(k => [k, u.t])));
function updateRow(u) {
  const [label, tone] = UPDATE_KIND[u.kind];
  return h("div", {cls: "msg update"}, h("div", {cls: "grow"},
    h("div", {}, badge(label, u.tone || tone), " ", h("b", {}, u.title), u.sub ? h("span", {cls: "small muted"}, ` ${u.sub}`) : null),
    u.lines.map(l => h("p", {cls: "small"}, l)), h("p", {cls: "small muted"}, clock(u.t))),
    h("div", {cls: "row"}, h("button", {type: "button", "aria-label": "Go to: " + u.title.slice(0, 60), onclick: () => goToUpdate(u)}, "Go to"),
      btn("Dismiss", "dismiss_updates", {seen: seenOf([u])}, {aria: "Dismiss: " + u.title.slice(0, 60)})));
}
function updatesList() {
  const us = S.updates, groups = [...inOrder(S.proposals).map(p => [`${p.id} · ${p.title}`, us.filter(u => u.place.proposal === p.id)]), ["Queue and general documents", us.filter(u => !u.place.proposal)]].filter(g => g[1].length);
  inboxShown = JSON.stringify(us);
  return h("div", {id: "updates-list"}, groups.length ? [h("div", {cls: "row"}, h("span", {cls: "grow muted"}, nUpdates(us.length)), btn("Dismiss all", "dismiss_updates", {seen: seenOf(us)})),
    groups.map(([title, g]) => h("section", {}, h("h3", {}, title, h("span", {cls: "muted"}, ` (${g.length})`)), g.map(updateRow)))] : h("p", {cls: "muted"}, "No updates. You have dismissed them all."));
}
function showUpdates() { if (leaveDoc()) showDialog("Updates", updatesList()); }
/* Keep the open window up to date, but not under a text selection or a pressed button. */
function refreshInbox() {
  if ($("servers-list")) return refreshServers();
  const el = $("inbox-list") || $("updates-list"), ups = el && el.id === "updates-list";
  if (!el || !$("viewer").open || selecting(el) || (pressed && el.contains(pressed)) || JSON.stringify(ups ? S.updates : inbox()) === inboxShown) return;
  const had = el.contains(document.activeElement), top = $("viewer-body").scrollTop;
  el.replaceWith(ups ? updatesList() : inboxList());
  $("viewer-body").scrollTop = top;
  if (had) $("viewer-body").focus({preventScroll: true});
}
const showTask = id => { ui.proposal = id.split(".")[0]; ui.type = "all"; if (id.includes(".")) { open.add("task:" + id); ui.filter = "current"; } history.pushState(null, "", "#" + id); };
/* Close the window and show one thing where it stands on the page. at(root) finds its element; an item is looked for in the queue first.
   folds: what it stands in, outermost first; a redraw alone does not open a fold of a card that stayed the same. */
function goTo({item, id, folds = []}, at) {
  $("viewer").close();
  const unfold = () => folds.forEach(k => { open.add(k); const d = [...document.querySelectorAll("[data-fold]")].find(d => d.dataset.fold === k); if (d && !d.open) { d.open = true; d.fill(); } });
  let el = null;
  if (item) {
    const i = S.items.find(i => i.name === item);
    if (!i) return;
    ui.server = i.on; ui.tab = ["done", "failed"].includes(i.state) ? "past" : ["backlog", "cancelled"].includes(i.state) ? "backlog" : "queue";
    ui.search = ui.tab === "past" ? i.name : "";   // that list shows only the newest ones
    persist(); render(); el = at($("queue"));
    if (!el && i.tasks.length) { id = i.tasks[0]; folds = [(i.kind === "smoke" ? "smoke:" : "items:") + id]; ui.items = {...ui.items, [id]: "all"}; }   // items of this computer that wait stand only there
  }
  if (!el) { if (id) showTask(id); persist(); render(); unfold(); persist(); el = at(document) || (id && $(id)) || $(item || !id ? "queue" : "proposal"); }
  el.scrollIntoView({block: el.clientHeight > innerHeight ? "start" : "center"});
  el.tabIndex = -1; el.focus({preventScroll: true});
}
const goToMessage = ({place, about, ms}) => goTo(place === "queue" ? {item: about} : {id: about.split(" ")[0]}, root => root.querySelector(`[data-msg="${ms[0].id}"]`));
const inTask = (t, at) => ({"data-at": `${t.id} ${at}`});   // marks what an update can point to
function goToUpdate({place: {proposal, task, item, at}}) {
  const find = v => root => [...root.querySelectorAll("[data-at]")].find(e => e.dataset.at === v);
  if (item) return goTo({item}, root => root.querySelector(`[data-item="${CSS.escape(item)}"]`));
  if (at && at.startsWith("global:")) return goTo({folds: ["global-docs", at]}, find(at));
  if (at && at.startsWith("doc:")) return goTo({id: proposal, folds: [`doc:${proposal}:${at.slice(4)}`]}, find(`${proposal} ${at}`));
  const f = at && {test: "tests:", art: "figs:", readme: "readme:"}[at.split(":")[0]];
  goTo({id: task || proposal, folds: f ? [f + task] : []}, at ? find(`${task} ${at}`) : () => null);
}
const check = (label, value, save, title) => h("label", {cls: "check", title}, h("input", {type: "checkbox", checked: value, onchange: e => save(e.target.checked)}), label);

/* start: {title, label, hint, button, value, list, fill} is an optional box above the fields that fills them in. fill(text, d) returns the values and a note. */
const starts = new Map();      // form key -> {text, note}
function starter(key, start, d, draw) {
  if (!starts.has(key)) starts.set(key, {text: start.value || ""});
  const s = starts.get(key), go = h("button", {type: "button"}, start.button);
  const run = async () => {
    if (!s.text.trim()) { input.focus(); return message(start.missing, "bad"); }
    go.disabled = true;
    const r = await start.fill(s.text.trim(), d);
    go.disabled = false;
    if (!r) return;
    const lost = Object.keys(r.values).filter(k => String(d[k] ?? "").trim() && !same(d[k], r.values[k]) && start.typed.includes(k));
    if (lost.length && !confirm("This replaces what you typed in the fields below. Go on?")) return;
    Object.assign(d, r.values); s.note = r.note;
    letGo(); draw();
  };
  const input = h("input", {type: "text", cls: "code", spellcheck: "false", list: start.list ? "list:" + key : null, oninput: e => { s.text = e.target.value; }, onkeydown: e => { if (e.key === "Enter") { e.preventDefault(); run(); } }});
  input.value = s.text; go.addEventListener("click", run);
  return h("fieldset", {cls: "starter"}, h("legend", {}, start.title), h("label", {cls: "field"}, h("span", {}, start.label), input), start.list ? h("datalist", {id: "list:" + key}, start.list.map(v => h("option", {value: v}))) : null,
    h("p", {cls: "small muted"}, start.hint), h("div", {cls: "row"}, go), s.note ? h("div", {cls: "note small"}, h("p", {}, s.note), d.command ? h("div", {cls: "row"}, scripts(d.command, "")) : null) : null);
}
/* A form in a fold. One that nobody has typed in follows the values of `fields`. After it worked, a form that adds something is empty again; `edits`: it keeps
   what was saved, because the new values are not in `fields` before the next redraw. */
function form(key, title, fields, submit, {label = "Add", start = null, edits = false} = {}) {
  return fold(key, title, () => {
    const fresh = () => Object.fromEntries(fields.map(x => [x.name, x.value !== undefined ? x.value : x.type === "check" ? false : x.options ? x.options[0][0] : ""]));
    const box = h("div"), draw = () => {
      const old = drafts.get(key), now_ = fresh();
      if (!old || (same(old.draft, old.base) && !same(now_, old.base))) drafts.set(key, {base: now_, draft: {...now_}});
      const d = drafts.get(key).draft;
      box.replaceChildren(...(start ? [starter(key, start, d, draw)] : []), h("form", {onsubmit: e => { e.preventDefault(); const sent = {...d}; submit(sent, () => {
        starts.delete(key); letGo();
        if (edits) { drafts.get(key).base = sent; return; }
        drafts.delete(key); draw(); }); }},
        fields.map(x => control(x, d[x.name], v => { d[x.name] = v; })), h("button", {cls: "primary"}, label)));
    };
    draw();
    return box;
  });
}
const words = s => s.split(/[\s,]+/).filter(Boolean);

/* ------------------------------------------------------------------------------------------------- top of the page */
const gbOf = (v, d = 0) => !v || v[0] === null || v[0] === undefined ? "–" : v[1] ? `${v[0].toFixed(d)}/${v[1].toFixed(d)} GB` : `${v[0].toFixed(v[0] < 10 ? 1 : 0)} GB`;
/* CPU, GPU, memory and disk of one server, as last reported. */
function numbers(s) {
  const x = s.stats || {}, g = x.gpus || [], sum = k => g.reduce((n, y) => n + y[k], 0), each = g.map(y => `GPU ${y[0]}: ${Math.round(y[3])} %, ${y[1].toFixed(1)} of ${y[2].toFixed(0)} GB`).join("\n");
  return [h("span", {}, "CPU ", h("b", {}, x.cpu_pct === undefined ? "–" : Math.round(x.cpu_pct) + " %")),
    g.length ? [h("span", {title: "How busy at the moment of the last contact" + (g.length > 1 ? " (mean)" : "") + "\n" + each}, g.length > 1 ? `${g.length} GPUs ` : "GPU ", h("b", {}, Math.round(sum(3) / g.length) + " %")), h("span", {title: "GPU memory\n" + each}, "VRAM ", h("b", {}, gbOf([sum(1), sum(2)])))] : null,
    h("span", {}, "RAM ", h("b", {}, gbOf(x.ram_gb))),
    h("span", {title: `Size of the lab's folder there${s.disk_limit_gb ? ", and its limit" : ""}.${x.disk_free_gb ? ` The disk has ${Math.round(x.disk_free_gb)} GB free.` : ""}`}, "Disk ", h("b", {}, gbOf(x.disk_gb)))];
}
function serverStatus() {
  const all = S.servers, gear = h("button", {type: "button", onclick: showServers, title: "Connections: where the experiments run"}, all.length ? "Servers" : "Set up a server");
  return h("div", {cls: "servers"}, all.filter(s => !s.paused).map(s => h("div", {cls: "row"}, all.length > 1 ? h("button", {type: "button", cls: "edit", title: "Show its queue", onclick: () => { ui.server = s.name; ui.tab = "queue"; persist(); render(); }}, s.name) : h("b", {}, s.name),
    s.error ? h("span", {cls: "badge bad", title: s.error}, s.runner ? "Runner not running" : `Last connection failed ${clock(s.tried_at)}`) : null, numbers(s), h("span", {cls: "muted", "data-age": s.name}, ageOf(s)))),
    h("div", {cls: "row"}, all.some(s => !s.paused) ? btn("Check now", "refresh_server") : null, gear));
}
const ageOf = s => s.ok_at ? `${span(now() - s.ok_at)} ago` : "never reached";

/* ------------------------------------------------------------------------------------------------- the servers window */
const serverFields = (type, isNew) => [
  isNew ? {name: "name", label: "Name", required: true, hint: "Short: it stands at every queue item.", value: type === "local" ? "local" : ""} : null,
  ...(type === "ssh" ? [{name: "host", label: "Address", required: true, code: true, hint: "user@host, or a name from ~/.ssh/config (best: jump hosts and special options then go there). ssh has to work without a password."},
    {name: "dir", label: "Folder on the server", required: true, code: true, value: "~/autolab", hint: "The lab writes only below it: code, results and the queue. No spaces."},
    {name: "port", label: "Port (optional)", type: "number"}, {name: "identity", label: "Key file (optional)", code: true, hint: "Path of the private key, from the lab's folder or absolute. .ssh/ in the lab's folder is never committed."}] : []),
  {name: "setup", label: "Setup commands (optional)", long: true, rows: 3, code: true, hint: "Shell lines that run before every item, for example: source ~/venv/bin/activate, or export DATA=/data/set1."},
  {name: "gpus", label: "GPUs (optional)", code: true, hint: "Numbers separated by commas, for example 1 or 0,1. Items see only these. Empty: all."},
  {name: "slots", label: "Items at the same time", type: "number", value: 1, hint: "How many Auto-start runs side by side. Runs that measure time need 1."},
  {name: "disk_limit_gb", label: "Size limit of the folder in GB (optional)", type: "number", hint: "Only a warning here and to agents; nothing is deleted."},
  {name: "auto_sync", label: "Send the newest code whenever something is queued", type: "check", value: type === "local"},
  isNew ? null : {name: "paused", label: "Paused: do not contact it", type: "check"},
  {name: "note", label: "Rules and remarks (optional)", long: true, rows: 2, hint: "Agents read this, for example: shared with others, GPU 1 only; no runs over 12 hours."}].filter(Boolean);
const serverValues = v => ({...v, port: v.port || null, slots: v.slots || 1, disk_limit_gb: v.disk_limit_gb || null});
function serverCard(s) {
  const local = s.type === "local", mine = S.items.filter(i => i.on === s.name), n = mine.filter(i => ["running", "stopped", "cancelling"].includes(i.state)).length, w = mine.filter(i => i.state === "queued").length;
  return h("section", {cls: "servercard"}, h("div", {cls: "row"}, h("h3", {}, s.name), s.default ? badge("DEFAULT", "live") : null, s.paused ? badge("PAUSED", "warn") : s.error ? badge(local ? "RUNNER NOT RUNNING" : "NOT REACHED", "bad") : s.ok_at ? badge("CONNECTED", "good") : badge("NOT CONTACTED YET"), h("span", {cls: "grow"}),
      btn("Test", "test_server", {name: s.name}), local && S.in_container ? null : btn(local ? "Start the runner" : "Set up and start the runner", "start_runner", {name: s.name})),
    h("p", {cls: "small muted"}, local ? ["This computer", s.runs_on ? `; its jobs run on ${s.runs_on}` : "", ". Its queue: ", h("code", {}, s.folder)] : [h("code", {}, s.host), ", folder ", h("code", {}, s.dir)], ` · ${n} running, ${w} waiting`),
    s.paused ? null : h("div", {cls: "row small"}, numbers(s), h("span", {cls: "muted", "data-age": s.name}, ageOf(s))),
    s.error && !s.paused ? h("pre", {cls: "wrap"}, s.error) : null, local && (s.error || !s.ok_at) ? runnerHelp(s) : null, s.note ? h("p", {cls: "small"}, s.note) : null,
    h("div", {cls: "row actions"}, s.default ? null : btn("Use as default", "set_default_server", {name: s.name}, {title: "Items that name no server run here from now on. Items that wait elsewhere stay there."}),
      btn("Run everything here", "set_default_server", {name: s.name, move_all: true}, {title: "Makes it the default and moves everything that has not run yet here", confirm: `Make ${s.name} the default server, and move everything that waits, failed or is in the backlog there?`}),
      btn("Remove", "remove_server", {name: s.name}, {cls: "danger", confirm: `Remove the connection ${s.name}? Nothing is deleted there, and its past runs stay listed.`})),
    form("server:" + s.name, "Settings", serverFields(s.type).map(x => ({...x, value: s[x.name] ?? ""})), (v, ok) => act("set_server", {name: s.name, values: serverValues(v)}, ok), {label: "Save", edits: true}));
}
const runnerHelp = s => h("div", {cls: "note small"}, h("p", {}, S.in_container ? "The lab runs in a container. To run experiments on its host, open a terminal on the host, go to the project's folder, and keep this running:" : "Start it with the button, or in a terminal in the project's folder:"), h("pre", {cls: "wrap", tabindex: 0}, s.runner),
  h("div", {cls: "row"}, h("button", {type: "button", onclick: () => copy(s.runner, "Command for a terminal")}, "Copy"), S.in_container ? btn("Start it inside this container instead", "start_runner", {name: s.name, here: true}, {title: "Jobs then run in the container, with its programs and limits"}) : null),
  S.in_container ? h("p", {}, "While it runs, whoever can write to this folder, agents included, can run commands on the host as you. Ctrl+C ends it.") : null);
let serversShown = "";
const serversData = () => JSON.stringify([S.servers.map(({ok_at, tried_at, time, stats, heartbeat_age, order, rev, ...x}) => [x, order.length]), S.items.map(i => i.state + i.on).sort()]);
function serversList() {
  serversShown = serversData();
  const add = type => (v, ok) => { const {name, ...x} = v; act("set_server", {name: name.trim(), new: true, values: {type, ...serverValues(x)}}, r => { ok(r); open.delete("server-new-" + type); persist(); const el = $("servers-list"); if (el) { el.replaceWith(serversList()); $("viewer-body").scrollTop = 0; } }); };
  return h("div", {id: "servers-list"}, S.servers.length ? null : h("p", {}, "Where shall the experiments run? Add this computer, one or more servers, or both. You can change it later."), S.servers.map(serverCard),
    h("section", {}, form("server-new-ssh", "Add a server (ssh)", serverFields("ssh", true), add("ssh"), {label: "Add and connect"}),
      S.servers.some(s => s.type === "local") ? null : form("server-new-local", "Run experiments on this computer" + (S.in_container ? " (the container's host)" : ""), serverFields("local", true), add("local"), {label: "Add this computer"})),
    h("p", {cls: "small muted"}, "Details, and how to keep a server or your computer safe: Procedure and instructions → Servers."));
}
function showServers() { if (leaveDoc()) showDialog("Servers", serversList()); }
function refreshServers() {
  const el = $("servers-list");
  if (!$("viewer").open || serversData() === serversShown || typing(el) || selecting(el) || (pressed && el.contains(pressed))) return;
  const top = $("viewer-body").scrollTop;
  el.replaceWith(serversList()); $("viewer-body").scrollTop = top;
}
let bannerText = "";
let pageAt = null;   // when the page files that this tab runs were last changed
function banners() {
  const out = [];
  if (unreachable) out.push(h("div", {cls: "banner bad"}, `The website's own server does not answer (${unreachable}). What you see is old. Start it again with: python3 lab.py serve`));
  for (const [scope, l] of Object.entries(S.locks)) if (!scope.includes("/")) out.push(h("div", {cls: "banner live"},
    h("span", {cls: "grow"}, `Agents are kept out of ${scope === "queue" ? "the queue" : scope}. This ends by itself at ${clock(l.active + 1800)} if you stop working.`), btn("Let agents back in", "set_edit_mode", {scope, on: false})));
  pageAt = pageAt || S.page;
  if (S.page !== pageAt) out.push(h("div", {cls: "banner"}, "This website has been updated. Reload the page to use the new version. ", h("button", {type: "button", onclick: () => location.reload()}, "Reload")));
  for (const t of S.tampered) out.push(h("div", {cls: "banner warn"},
    h("span", {cls: "grow"}, h("b", {}, t.path), t.kind === "missing" ? " was removed without the API." : t.kind === "new file" ? " appeared without the API." : " was changed without the API."),
    t.kind === "missing" ? null : h("button", {type: "button", onclick: () => showDialog(t.path, h("pre", {cls: "wrap", id: "raw"}, "Loading…")) || fetch(fileURL(S.root + "/" + t.path)).then(r => r.text()).then(x => { $("raw").textContent = x; })}, "Look"),
    btn("Accept", "resolve_tampered", {path: t.path, accept: true}), t.kind === "new file" ? null : btn("Revert", "resolve_tampered", {path: t.path, accept: false}, {confirm: `Put back the last version of ${t.path} that was saved through the API?`})));
  if (!S.git) out.push(h("div", {cls: "banner warn"}, h("span", {cls: "grow"}, "The lab has no git repository of its own yet. It needs one to keep a history of changes and to give every run a fixed version of the code."), btn("Create it", "init_repo")));
  if (!S.servers.length) out.push(h("div", {cls: "banner live"}, h("span", {cls: "grow"}, "No place to run experiments has been set up yet."), h("button", {type: "button", onclick: showServers}, "Set up a server or this computer")));
  for (const s of S.servers) {
    if (s.paused) continue;
    if (s.runner && s.error) out.push(h("div", {cls: "banner bad"}, h("span", {cls: "grow"}, `The runner of ${s.name} is not running, so none of its items will start.`, S.in_container ? [" On the host, in the project's folder: ", h("code", {}, s.runner)] : ""), S.in_container ? h("button", {type: "button", onclick: showServers}, "More") : btn("Start the runner", "start_runner", {name: s.name})));
    else if (!s.runner && s.ok_at && !s.error && (s.heartbeat_age === null || s.heartbeat_age > 60)) out.push(h("div", {cls: "banner bad"}, h("span", {cls: "grow"}, `The queue runner on ${s.name} is not running, so no item will start there.`), btn("Start the runner", "start_runner", {name: s.name})));
    const disk = (s.stats || {}).disk_gb;
    if (disk && disk[1] && disk[0] > .9 * disk[1]) out.push(h("div", {cls: "banner bad"}, `The lab's folder on ${s.name} holds ${disk[0].toFixed(1)} of ${disk[1]} GB. Delete old runs or checkpoints there, or raise the limit.`));
  }
  const text = out.map(e => e.outerHTML).join("");
  if (text !== bannerText && !selecting($("banners"))) { bannerText = text; $("banners").replaceChildren(...out); }
  paintBusy();
}

let listHeight = 0;   // a filtered list of proposals stays as high as the full one, so that nothing below it moves
/* Active proposals first; among equals those with queue items that run or wait; then the last edited. */
const busyItems = p => { const ids = new Set(p.tasks.flatMap(t => t.items)); return S.items.filter(i => ids.has(i.id) && ["running", "queued", "stopped", "cancelling"].includes(i.state)).length; };
const inOrder = ps => { const rank = new Map(ps.map(p => [p, [p.status === "ACTIVE" ? 0 : 1, busyItems(p) ? 0 : 1, -p.edited]])); return [...ps].sort((a, b) => { const x = rank.get(a), y = rank.get(b); return x[0] - y[0] || x[1] - y[1] || x[2] - y[2]; }); };
function picker() {
  const kinds = {all: "All", design: "Design proposals", discovery: "Discovery proposals"};
  const list = inOrder(S.proposals.filter(p => ui.type === "all" || p.type === ui.type));
  return [h("div", {cls: "row"},
    h("div", {cls: "tabs", role: "group", "aria-label": "Type of proposal"}, Object.entries(kinds).map(([k, t]) => h("button", {type: "button", "aria-pressed": ui.type === k, onclick: () => { listHeight = k === "all" ? 0 : Math.max(listHeight, $("proposal-list").offsetHeight); ui.type = k; persist(); render(); }}, t)))),
  h("ul", {cls: "proposals", id: "proposal-list", style: `min-height: ${listHeight}px`}, list.map(p => {
    const n = p.tasks.filter(t => t.state === "done").length, live = busyItems(p);
    return h("li", {}, h("button", {type: "button", "aria-current": p.id === ui.proposal, onclick: () => { ui.proposal = p.id; persist(); location.hash = p.id; render(); }},
      h("span", {cls: "row"}, h("span", {cls: "small muted"}, `${p.id} · ${p.type}`), badge(p.status, TONE[p.status])), h("span", {cls: "name"}, p.title),
      h("span", {cls: "small muted"}, `${n} of ${p.tasks.length} tasks done` + (live ? ` · ${live} in the queue` : "") + ` · edited ${clock(p.edited)}`)));
  })),
  h("div", {cls: "row top"}, h("div", {cls: "grow"}, form("new-proposal", "New proposal", [
    {name: "title", label: "Title", required: true}, {name: "type", label: "Type", options: [["design", "Design: test whether a design is a good idea"], ["discovery", "Discovery: answer a question or solve a problem"]]}],
  (v, ok) => act("add_proposal", v, r => { ok(); ui.type = "all"; ui.proposal = r.id; persist(); }), {label: "Create proposal"})),
  h("div", {cls: "grow"}, fold("global-docs", "Procedure and instructions", () => S.docs.map(d => h("div", {"data-at": "global:" + d.name}, fold("global:" + d.name, d.name, () => doc(d.path, d.mtime))))))) ];
}

/* ---------------------------------------------------------------------------------------------------- the proposal */
function proposalHead(p) {
  const at = {key: `P:${p.id}|`, scope: p.id}, kept = p.id in S.locks, base = S.root + "/" + p.dir;
  const set = f => v => put("set_proposal", {id: p.id, field: f, value: v}), head = {title: p.title, status: p.status, type: p.type};
  return h("section", {cls: "card"},
    h("div", {}, h("p", {cls: "small muted"}, `${p.id} · ${p.type === "design" ? "Design" : "Discovery"} proposal`), h("div", {cls: "row titlerow"},
        ...(editors.has(at.key + "head") ? [editor(at.key + "head", [{name: "title", label: "Title", required: true}, {name: "status", label: "Status", options: ["DRAFT", "ACTIVE", "PAUSED", "CONCLUDED"].map(x => [x, x])}, {name: "type", label: "Type", options: [["design", "design"], ["discovery", "discovery"]]}],
          head, async d => { for (const f of Object.keys(head)) if (d[f] !== head[f] && !await set(f)(d[f])) return false; return true; }, {at: "inline"})]
          : [h("h2", {}, p.title), editBtn(at.key + "head", p.id, head, "title, status and type"), h("span", {cls: "grow"})]),
        editors.has(at.key + "head") ? null : badge(p.status, TONE[p.status]), keepOut(p.id, kept, "Stops agents from changing anything in this proposal. While you edit a field, they are kept out of that field without this."))),
    fold("spec:" + p.id, h("span", {cls: "inrow"}, "Spec", HUMAN(), editors.has(at.key + "spec") ? saveCancel(at.key + "spec") : editBtn(at.key + "spec", p.id, {v: p.spec || ""}, "Spec", p.spec && p.spec.trim() ? "Edit" : "Write", e => { const d = e.currentTarget.closest("details"); open.add("spec:" + p.id); d.open = true; d.fill(); })), () => h("div", {cls: "spec"}, h("p", {cls: "small muted"}, `${base}/SPEC.md`.replace(S.project_root + "/", "")), field(at, "spec", "Spec", p.spec, set("spec"), {human: true, at: "outside", rows: 14, base, empty: "No spec yet."}))),
    field(at, "notes", "Notes", p.notes, set("notes"), {human: true, base, empty: "Room for your own thoughts."}), agentNotes(at, p.agent_notes, set("agent_notes"), {base}), messages(p.messages, p.id),
    field(at, "success", "Success criteria", p.success_criteria, set("success_criteria"), {empty: "None set yet."}),
    field(at, "conclusion", "Conclusion", p.conclusion, set("conclusion"), {empty: "None yet."}),
    h("h4", {}, "Documents"), h("div", {}, p.docs.map(d => h("div", {"data-at": `${p.id} doc:${d.name}`}, fold(`doc:${p.id}:${d.name}`, h("span", {}, d.name.replace(".md", "").toLowerCase().replace(/^./, c => c.toUpperCase()), h("span", {cls: "muted small"}, ` changed ${clock(d.mtime)}`)),
      () => [h("p", {cls: "small muted"}, d.path.replace(S.project_root + "/", "")), doc(d.path, d.mtime)])))),
    h("p", {}, btn("Re-read files", "refresh_files", {}, {title: "Files are also re-read automatically every few seconds"})));
}

const FILTERS = {
  current: ["Current", t => t.state !== "backlog" || open.has("task:" + t.id)]   /* an open task does not vanish when it gets a new item */, active: ["Running or queued", t => ["running", "queued", "stopped", "cancelling", "failed"].includes(t.state)],
  not_analysed: ["To analyse", t => t.state === "not_analysed"], done: ["Done", t => t.state === "done"],
  not_implemented: ["Not implemented", t => t.state === "not_implemented"], backlog: ["Backlog", t => t.state === "backlog"],
};
/* Tasks with items in the queue first, in the order they will run; then the last edited or run. While a task is open the others keep their places, so that a
   save does not move what you read; the order is renewed when the view changes, when no task is open, or when a task enters or leaves the queue. */
let placed = {view: null, waiting: "", rank: new Map()};
function tasksInOrder(p, shown) {
  const next = t => Math.min(...itemsOf(t).map(i => ["running", "stopped", "cancelling"].includes(i.state) ? -1 : i.state === "queued" ? Math.max(0, ((serverOf(i.on) || {}).order || []).indexOf(i.name)) : Infinity));
  const first = new Map(shown.map(t => [t, next(t)])), view = p.id + ui.filter, waiting = shown.filter(t => first.get(t) < Infinity).map(t => t.id).sort().join();
  if (placed.view !== view || !shown.some(t => open.has("task:" + t.id)) || (placed.waiting !== waiting && !editingIn(p.id))) {
    const by = [...shown].sort((a, b) => (first.get(a) === first.get(b) ? 0 : first.get(a) - first.get(b)) || b.edited - a.edited || parseInt(b.id.split(".T")[1]) - parseInt(a.id.split(".T")[1]));
    placed = {view, waiting, rank: new Map(by.map((t, k) => [t.id, k]))};
  }
  const rank = t => placed.rank.has(t.id) ? placed.rank.get(t.id) : -1;   // a new task: on top
  return [...shown].sort((a, b) => rank(a) - rank(b));
}
function taskFilters(p) {
  return h("div", {}, h("h3", {}, "Tasks"),
    h("div", {cls: "tabs", role: "group", "aria-label": "Which tasks to show"}, Object.entries(FILTERS).map(([k, [t, f]]) =>
      h("button", {type: "button", "aria-pressed": ui.filter === k, onclick: () => { ui.filter = k; persist(); render(); }}, `${t} (${p.tasks.filter(f).length})`))));
}

/* Items that run or wait come first, in the order of the queue; then those that ran, the latest first; then those that never ran, the newest first. */
function byRecency(items) {
  const place = new Map(S.servers.flatMap(s => s.order.map((n, k) => [n, k]))), last = i => i.attempts[i.attempts.length - 1];
  const rank = i => ["running", "cancelling"].includes(i.state) ? 0 : i.state === "stopped" ? 1 : i.state === "queued" ? 2 : i.attempts.length ? 3 : 4;
  const late = i => rank(i) === 2 ? -(place.has(i.name) ? place.get(i.name) : 1e9) : rank(i) === 4 ? 0 : last(i) ? last(i).end || last(i).start || 0 : 0;
  return [...items].sort((a, b) => rank(a) - rank(b) || late(b) - late(a) || parseInt(b.id.slice(1)) - parseInt(a.id.slice(1)));
}
const itemsOf = t => { const m = new Map(S.items.map(i => [i.id, i])); return byRecency(t.items.map(i => m.get(i)).filter(Boolean)); };

const testFields = [{name: "command", label: "Command", long: true, code: true, required: true, hint: "Runs in the lab's folder common/. $TASK is this task's folder, $RUNS the results. It writes its results to $LAB_RESULT."},
  {name: "results", label: "Ids of the results it reports", hint: "Separated by spaces. Shown as NOT RUN until the first run."}, {name: "needs_full", label: "Only once every queue item is done", type: "check"}];
function testEditor(t, c, key) {
  return editor(key, testFields, {command: c.command, results: (c.results || []).join(" "), needs_full: !!c.needs_full}, d => put("set_test", {task: t.id, id: c.id, ...d, results: words(d.results)}),
    {at: "after", also: {label: "Save and run", run: () => act("run_tests", {task: t.id, only: c.id})}, remove: {ask: `Remove the test ${c.id}? Its script stays.`, run: () => put("remove_test", {task: t.id, id: c.id})}});
}
const testEdit = (t, c, key) => editBtn(key, scopeOf(t), {command: c.command, results: (c.results || []).join(" "), needs_full: !!c.needs_full}, "test " + c.id, "Edit command");
const scopeOf = t => t.id.split(".")[0];
/* Where a command runs and the variables it gets: [name, value shown, value in a copied command or null]. The list on the page and "Copy for a terminal"
   both come from here. Commands that run on this computer are copied without absolute paths, for the project's folder on any computer that has it. */
const hereEnv = (dir, extra) => {
  const root = labPath(), up = root.split("/").map(() => "..").join("/") + "/..", threads = ["OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS"].map(n => [n, "2", "2"]);
  return {on: "this computer", cwd: `${root}/common`, paste: "in your project's folder", start: `cd ${root}/common`,
    vars: [["RUNS", `${root}/runs`, '"$PWD/../runs"'], dir ? ["TASK", `${root}/${dir}`, `"$PWD/../${dir}"`] : null, ["PROJECT", "the project's folder", `"$PWD/${up}"`], ["PYTHONPATH", "tests:analysis", "tests:analysis"], ...threads, ...(extra || [])].filter(Boolean)};
};
const testEnv = t => hereEnv(t.dir, [["LAB_RESULT", "a new file, where the script writes its result", null]]);
const BY_HAND = "A copied command writes to a folder of its own (runs/.by_hand), so it cannot overwrite recorded results.";
function itemEnv(i) {
  const last = lastOf(i), live = last && ["running", "stopped", "cancelling", "done"].includes(i.state), next = `.attempts/${i.name}/a${live ? last.k : i.attempts.reduce((m, a) => Math.max(m, a.k), 0) + 1}`;
  const s = serverOf(live ? last.server : i.on);
  if (!s) return {on: "no server yet", cwd: "$CODE/common", paste: "on the server", start: "", vars: [["OUT", `$RUNS/${next}`, null], ["NAME", i.name, i.name]]};
  const ssh = s.type === "ssh", dir = ssh ? s.dir.replace(/^~/, "$HOME") : `$PWD/${s.folder}`, commit = live && last.commit;
  return {on: s.name + (s.runs_on && s.runs_on !== s.name ? ` (${s.runs_on})` : ""), cwd: "$CODE/common", paste: ssh ? `on ${s.name}` : "in the project's folder on the computer that runs the jobs", start: "", note: BY_HAND,
    prepare: ['mkdir -p "$OUT"', 'cd "$CODE/common"', ...(s.setup || "").split("\n").map(x => x.trim()).filter(x => x && x[0] !== "#")].join(" && "),
    vars: [["LAB_DIR", ssh ? s.dir : s.folder, `"${dir}"`], ["RUNS", ssh ? "$LAB_DIR/runs" : `${labPath()}/runs`, ssh ? '"$LAB_DIR/runs"' : `"$PWD/${labPath()}/runs"`], ["CODE", commit ? `$LAB_DIR/code/${commit}` : "$LAB_DIR/code/<the latest synced code when it starts>", commit ? `"$LAB_DIR/code/${commit}"` : '"$LAB_DIR/code/current"'],
      ["OUT", `$RUNS/${next}`, `"$RUNS/.by_hand/${i.name}"`], ["NAME", i.name, i.name], ["PYTHONUNBUFFERED", "1", null], s.gpus ? ["CUDA_VISIBLE_DEVICES", s.gpus, s.gpus] : null, i.kind === "smoke" ? ["SMOKE", "1", "1"] : null, s.setup ? ["Setup", s.setup, null] : null].filter(Boolean)};
}
const inTerminal = (e, c) => `(${[e.start, ...e.vars.filter(v => v[2] !== null).map(v => `export ${v[0]}=${v[2]}`), e.prepare, c].filter(Boolean).join(" && ")})`;   // one export each: later ones use earlier ones
const copyBtn = (e, c) => h("button", {type: "button", title: `Copies the command with its folder and variables. Paste it in a terminal ${e.paste}.`, onclick: () => copy(inTerminal(e, c), "Command for a terminal")}, "Copy for a terminal");
const envList = e => h("dl", {cls: "key env"}, [["Runs on", e.on], ["Folder", h("code", {}, e.cwd)], ...e.vars.map(v => [h("code", {}, v[0]), h("code", {}, v[1])]), e.note ? ["Note", e.note] : null].filter(Boolean).flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, v)]));

/* The command that runs a test through the API, so that its result is recorded and shown here. */
function updateCmd(t, c) {
  const text = `python3 ${labPath()}/lab.py do run_tests task=${t.id} only=${/^[\w.-]+$/.test(c.id) ? c.id : `'${c.id}'`}`;
  return [h("h5", {}, "To trigger an update"), h("pre", {cls: "wrap", tabindex: 0}, text), h("div", {cls: "row"}, h("button", {type: "button", title: "Paste it in a terminal in your project's folder", onclick: () => copy(text, "Command for a terminal")}, "Copy for a terminal"),
    h("span", {cls: "small muted"}, "Runs the test and records its result on this page. The test run above only prints it."))];
}

const testDoc = (t, c) => docBtn({kind: "test", id: c.id, name: `test ${c.id} of ${t.id}`, task: t.id, doc: c.doc});
/* Every test command of a task, whether or not a hypothesis uses its results. */
function testList(t) {
  return t.tests.map(c => {
    const ids = c.results && c.results.length ? c.results : [c.id], key = `T:${t.id}|test:${c.id}`, err = t.results["!" + c.id], ran = Object.values(t.results).find(r => r.command === c.id);
    const users = t.hypotheses.filter(x => x.tests.some(i => ids.includes(i) || (t.results[i] || {}).command === c.id)).map(x => x.id);
    return h("div", {cls: "cmd", ...inTask(t, "test:" + c.id)}, h("div", {cls: "row"}, h("b", {}, c.id), h("span", {cls: "small muted grow"}, [`reports ${ids.join(", ")}`, users.length ? `counts for ${users.join(", ")}` : "counts for no hypothesis", ran ? `ran ${clock(ran.ran_at)}` : "never ran"].join(" · ")), err ? badge("NO RESULT", "bad") : null, testDoc(t, c)),
      err ? h("pre", {cls: "wrap"}, err.error) : null, readsFold(t, c, key), h("h5", {}, "Test run"), editors.has(key) ? testEditor(t, c, key) : [h("pre", {cls: "wrap", tabindex: 0, "data-view": key}, c.command),
      h("div", {cls: "row"}, testEdit(t, c, key), btn("Run", "run_tests", {task: t.id, only: c.id}), scripts(c.command, t.dir), copyBtn(testEnv(t), c.command))], envList(testEnv(t)), updateCmd(t, c));
  });
}

/* The queue items whose results a test reads, whatever their state: the names after --runs, the paths under $RUNS and the "|" fields that hold only item
   names. With a result id, only the fields of that result's check ("id | description | …") count. */
function readsItems(command, id) {
  const by = new Map(S.items.map(i => [i.name, i])), quoted = [...command.matchAll(/"([^"]*)"/g)].map(m => m[1]), own = quoted.filter(q => q.split("|")[0].trim() === id), out = [];
  const runs = command.replace(/"[^"]*"/g, " ").match(/--runs((?:\s+(?!-)\S+)+)/);
  if (runs) out.push(...runs[1].trim().split(/\s+/));
  for (const q of own.length ? own : quoted) {
    out.push(...[...q.matchAll(/\$RUNS\/([\w.-]+)/g)].map(m => m[1]));
    for (const f of q.split("|")) { const names = f.trim().split(/[\s,]+/); if (names.every(n => by.has(n))) out.push(...names); }
  }
  return [...new Set(out)].map(n => by.get(n)).filter(Boolean);
}
/* The queue items behind a figure, table or video: those that its command and paths name, and those in its own list, where * matches several.
   ``other``: names in the list that are no queue items, such as runs from before the lab. */
function usesItems(a) {
  const by = new Map(S.items.map(i => [i.name, i])), found = new Set(), other = [];
  const text = [(a.command || "").replace(/"[^"=]*=/g, '"'), a.pull || "", a.file || ""].join(" ");   // without the labels of "LABEL=RUN,RUN"
  for (const w of text.match(/[\w.-]+/g) || []) if (by.has(w)) found.add(w);
  for (const p of a.items || []) {
    const re = new RegExp("^" + p.replace(/[.+?^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*") + "$"), hit = [...by.keys()].filter(n => re.test(n));
    hit.length ? hit.forEach(n => found.add(n)) : other.push(p);
  }
  return {its: [...found].map(n => by.get(n)), other};
}
function usesLine(t, a) {
  const {its, other} = usesItems(a);
  return [itemsFold(t, its, `art:${t.id}:${a.title}`, "Uses"), other.length ? h("p", {cls: "small muted"}, `${its.length ? "Also uses" : "Uses"} the runs ${other.join(", ")} (not in the queue).`) : null,
    its.length || other.length ? null : h("p", {cls: "small muted"}, "Uses no queue item.")];
}
const readsFold = (t, c, key, id) => itemsFold(t, readsItems(c.command, id), key, "Reads");
function itemsFold(t, its, key, verb) {
  if (!its.length) return null;
  const n = {}; for (const i of its) n[i.label] = (n[i.label] || 0) + 1;
  const title = its.length <= 2 ? its.map(i => [` ${i.id} ${i.name} `, badge(i.label, TONE[i.state])]) : h("span", {cls: "muted"}, Object.entries(n).map(([l, k]) => `${k} ${l.toLowerCase()}`).join(", "));
  return fold(`reads:${key}`, h("span", {}, its.length > 1 ? `${verb} ${its.length} queue items: ` : `${verb} queue item`, title), () => byRecency(its).map(i => itemRow(i, `reads:${key}`, null, `T:${t.id}|reads:${key}:`)), {box: false});
}

function testRow(t, id, key) {
  const r = t.results[id], cmd = t.tests.find(c => c.id === (r ? r.command : id)) || t.tests.find(c => (c.results || []).includes(id));
  const err = cmd && t.results["!" + cmd.id], ekey = cmd && `T:${t.id}|row:${key}${id}|test:${cmd.id}`;
  const show = ran => [h("div", {cls: "row"}, h("span", {cls: "small muted"}, "Test name: ", h("b", {}, cmd.id), ran), testDoc(t, cmd)), readsFold(t, cmd, key + id, id), command(key + id, cmd.command, null, [testEdit(t, cmd, ekey), scripts(cmd.command, t.dir)], ekey, () => testEditor(t, cmd, ekey), testEnv(t), updateCmd(t, cmd))];
  if (!r) return h("div", {cls: "test"}, badge(err ? "NO RESULT" : "NOT RUN", err ? "bad" : ""), h("div", {}, h("div", {}, id),
    err ? h("pre", {cls: "wrap"}, err.error) : null, cmd ? show() : h("p", {cls: "muted small"}, "No test command reports this result yet.")));
  const prelim = !r.finished, verdict = r.verdict === "pass" ? "PASS" : r.verdict === "fail" ? "FAIL" : "INCONCLUSIVE";
  const flags = [prelim ? "unfinished: more data is coming" : null, r.biased ? "biased: do not rely on it" : null, r.outdated ? "outdated: " + r.outdated : null].filter(Boolean);
  return h("div", {cls: "test"}, badge(prelim ? "preliminary " + verdict : verdict, r.biased || r.outdated || verdict === "INCONCLUSIVE" ? "warn" : TONE[r.verdict]),
    h("div", {}, h("div", {}, r.description || id),
      h("div", {cls: "num"}, r.value === null || r.value === undefined ? null : h("b", {}, `${fmt(r.value)}${r.unit ? " " + r.unit : ""}`),
        r.ci ? h("span", {cls: "muted"}, `  ${r.ci_level || 95} % CI ${fmt(r.ci[0])} to ${fmt(r.ci[1])}`) : null, r.p !== undefined && r.p !== null ? h("span", {cls: "muted"}, `  p ${r.p < .001 ? "< 0.001" : "= " + r.p.toFixed(3)}`) : null),
      r.criterion ? h("div", {cls: "small muted"}, "Passes if " + r.criterion) : null, r.note ? h("div", {cls: "small muted"}, r.note) : null,
      flags.map(f => h("div", {cls: "small"}, "⚠ " + f)), cmd ? show(` · ${r.type || "test"} · ran ${clock(r.ran_at)}`) : null));
}
const fmt = v => typeof v === "number" ? String(+v.toFixed(Math.abs(v) >= 100 ? 0 : Math.abs(v) >= 1 ? 1 : 3)) : String(v);

const verdictPill = (v, n) => h("span", {cls: `badge verdict ${TONE[v] || "live"}`, title: n ? `${n} ${v}` : null, "aria-label": n ? `${n} ${v}` : null}, `${{confirmed: "✓", refuted: "✗", inconclusive: "?", "in progress": "…"}[v]} ${n || v}`);

function hypothesis(t, x) {
  const at = {key: `T:${t.id}|${x.id}:`, scope: scopeOf(t)}, set = f => v => put("set_hypothesis", {task: t.id, id: x.id, field: f, value: v}), set1 = x.status !== "open", waits = itemsOf(t).filter(i => i.kind !== "smoke" && i.state !== "done").length;
  const results = x.tests.map(id => t.results[id]).filter(Boolean), verdictNow = {status: x.status, reason: x.reason || ""};
  const ids = [...new Set([...t.tests.flatMap(c => c.results && c.results.length ? c.results : [c.id]), ...Object.keys(t.results).filter(k => k[0] !== "!"), ...x.tests])];
  const clash = set1 && ((x.status === "confirmed" && results.some(r => r.verdict === "fail")) || (x.status === "refuted" && results.length && results.every(r => r.verdict === "pass")));
  const inText = editors.has(at.key + "text"), inVerdict = editors.get(at.key + "verdict"), wipe = {remove: {label: "Remove this hypothesis", ask: `Remove hypothesis ${x.id}?`, run: () => put("remove_hypothesis", {task: t.id, id: x.id})}};
  return h("div", {cls: "hyp " + x.status, ...inTask(t, "H:" + x.id)},
    h("div", {cls: "row"}, h("b", {}, x.id), set1 ? verdictPill(x.status) : badge(t.state === "done" ? "OPEN" : "IN PROGRESS", t.state === "done" ? "" : "live"), inText ? saveCancel(at.key + "text", wipe) : editBtn(at.key + "text", at.scope, {v: x.text}, "hypothesis " + x.id),
      set1 && waits ? h("span", {cls: "small muted"}, `Verdict so far; ${waits} item${waits > 1 ? "s" : ""} of this task still to finish.`) : null, clash ? h("span", {cls: "badge warn"}, "The verdict and the tests disagree") : null),
    inText ? editor(at.key + "text", [{name: "v", label: "Hypothesis", long: true, rows: 2, required: true}], {v: x.text}, d => set("text")(d.v), {at: "outside"}) : view(at.key + "text", h("p", {cls: "text", html: mdInline(x.text, "")})),
    h("h4", {}, "Verdict", inVerdict ? h("select", {"aria-label": "Verdict", onchange: e => { inVerdict.draft.status = e.target.value; }}, ["open", "confirmed", "inconclusive", "refuted"].map(v => h("option", {value: v, selected: v === inVerdict.draft.status}, v))) : null,
      inVerdict ? saveCancel(at.key + "verdict") : editBtn(at.key + "verdict", at.scope, verdictNow, "verdict of " + x.id)),
    inVerdict ? editor(at.key + "verdict", [{name: "reason", label: "Reason for the verdict", long: true, rows: 2}], verdictNow, async d => (d.status === x.status || await set("status")(d.status)) && (d.reason === (x.reason || "") || await set("reason")(d.reason)), {at: "outside"})
      : view(at.key + "verdict", x.reason ? h("p", {html: mdInline(x.reason, "")}) : h("p", {cls: "muted"}, "No verdict reason yet.")),
    h("div", {cls: t.notes[x.id] ? "note" : ""}, field(at, "note", "Note", t.notes[x.id], set("note"), {human: true, rows: 2, plain: !t.notes[x.id]})),
    h("div", {cls: t.agent_notes[x.id] ? "note" : ""}, agentNotes(at, t.agent_notes[x.id], set("agent_note"), {rows: 2})), messages(t.messages, `${t.id} ${x.id}`),
    h("h4", {}, "Auto-tests"),
    x.tests.map(id => testRow(t, id, `cmd:${t.id}:${x.id}:`)),
    editors.has(at.key + "tests") ? editor(at.key + "tests", [{name: "ids", label: `Test results that count for ${x.id}`, checks: ids.map(id => [id, `${id}${t.results[id] && t.results[id].description ? ": " + t.results[id].description : ""}`]), none: "This task has no auto-test yet. Add one under “Add to this task”."}], {ids: x.tests}, d => set("tests")(d.ids), {at: "before"})
      : h("p", {cls: "small muted"}, x.tests.length ? "" : "No auto-test counts for it yet. ", editBtn(at.key + "tests", at.scope, {ids: x.tests}, "tests that count for " + x.id, "Choose tests")));
}

const docField = (what, hint) => ({name: "doc", label: "Documentation", long: true, rows: 6, hint: `${hint} Markdown; you can also write it later, with the button at the ${what}.`});
const artifactFields = [{name: "title", label: "Title", required: true}, {name: "file", label: "File", required: true, code: true, hint: "Path from the task's folder, or $RUNS/… or $PROJECT/…; * matches several files."},
  {name: "kind", label: "Kind", options: [["figure", "Figure"], ["table", "Table"], ["video", "Video"]]}, {name: "command", label: "Command that makes it (optional)", long: true, code: true, hint: "Runs in the lab's folder common/, with $TASK and $RUNS."},
  {name: "pull", label: "Path under the server's runs/ (optional)", code: true, hint: "For things rendered on the server, for example NAME/videos."},
  {name: "items", label: "Queue items it uses (optional)", code: true, hint: "Only those that the command and paths do not name. Separated by spaces; * matches several, for example base_s*."}, {name: "needs_full", label: "Only possible once every queue item is done", type: "check"}];
function artifact(t, a) {
  const ready = a.files.length, partial = ["running", "queued", "stopped", "failed"].includes(t.state);
  const show = f => {
    const [width, height] = f.dims || [];   // the page reserves this space before the file loads
    const u = fileURL(f.path) + "&v=" + f.mtime, ext = f.name.split(".").pop().toLowerCase();
    if (["png", "jpg", "svg"].includes(ext)) return h("a", {href: u, target: "_blank", rel: "noopener"}, h("img", {loading: "lazy", src: u, alt: a.title, width, height}));
    if (ext === "mp4") return h("div", {}, h("p", {cls: "small"}, f.name), h("video", {controls: true, preload: "none", src: u, width, height}));
    if (ext === "md") return doc(f.path, f.mtime);
    return h("p", {}, h("a", {href: u, target: "_blank", rel: "noopener"}, f.name));
  };
  const vids = a.files.length > 4, key = `T:${t.id}|art:${a.title}`, now_ = {title: a.title, file: a.file, kind: a.kind || "figure", command: a.command || "", pull: a.pull || "", needs_full: !!a.needs_full, items: (a.items || []).join(" ")};
  const edit = () => editor(key, artifactFields, now_, d => put("set_artifact", {task: t.id, ...d, was: a.title}),
    {at: "before", also: {label: "Save and update", run: () => act("update_figures", {task: t.id, title: a.title})}, remove: {ask: "Remove it from the list? The file stays.", run: () => put("remove_artifact", {task: t.id, title: a.title})}});
  return h("figure", {cls: a.kind === "table" || vids ? "wide" : "", ...inTask(t, "art:" + a.title)}, h("figcaption", {}, a.title, " ", partial && ready ? badge("PARTIAL", "warn") : null),
    !ready ? h("p", {cls: a.needs_full && partial ? "muted" : "badge bad"}, a.needs_full && partial ? "Exists only once every queue item is done." : `Missing file: ${a.file}`)
      : vids ? fold(`files:${t.id}:${a.title}`, `${ready} files`, () => h("div", {cls: "figures"}, a.files.map(show)), {box: false}) : a.files.map(show),
    editors.has(key) ? [edit(), a.command ? envList(hereEnv(t.dir)) : null] : h("div", {cls: "row"}, editBtn(key, scopeOf(t), now_, a.title, a.command ? "Edit command and file" : "Edit"), a.command || a.pull ? btn("Update", "update_figures", {task: t.id, title: a.title}) : null, docBtn({kind: "artifact", id: a.title, task: t.id, doc: a.doc}), ready ? h("span", {cls: "small muted"}, `made ${clock(Math.max(...a.files.map(f => f.mtime)))}`) : null),
    usesLine(t, a),
    a.command ? command(`art:${t.id}:${a.title}`, a.command, null, scripts(a.command, t.dir), null, null, hereEnv(t.dir)) : h("p", {cls: "small muted"}, a.pull ? `Copied from the server: runs/${a.pull}` : "No command: the file is shown as it is."));
}

function smokeLine(t, its) {
  const smokes = its.filter(i => i.kind === "smoke"), testable = its.filter(i => i.kind !== "smoke" && !i.smoke && !["done", "running"].includes(i.state));
  const n = s => smokes.filter(i => i.state === s).length, sum = ["failed", "running", "queued", "done", "backlog"].filter(n).map(s => `${n(s)} ${s === "done" ? "completed" : s === "backlog" ? "not run" : s}`).join(", ");
  return fold("smoke:" + t.id, h("span", {}, "Smoke tests ", h("span", {cls: "muted"}, sum || "none")), () => [
    smokes.map(i => itemRow(i, "task", null, `T:${t.id}|`)), testable.length ? form("add-s:" + t.id, "Add a smoke test: a short run that has to pass first", [{name: "id", label: "For the item", options: testable.map(i => [i.id, i.name])},
      {name: "command", label: "Short version of its command (optional)", long: true, code: true, hint: "Empty: the item's own command, made short by the smoke_rules in lab.json."}], (v, ok) => act("add_smoke", v, ok)) : null]);
}

/* The items of a task, with a button per state that occurs in it. The choice is kept per task. */
const ITEM_STATES = {running: ["Running", ["running", "stopped", "cancelling"]], queued: ["Queued", ["queued"]], backlog: ["Backlog", ["backlog", "cancelled"]], failed: ["Failed", ["failed"]], done: ["Done", ["done"]]};
function itemList(t, main, at) {
  const of = k => main.filter(i => ITEM_STATES[k][1].includes(i.state)), chosen = (ui.items || {})[t.id] || "all";
  const kinds = Object.keys(ITEM_STATES).filter(k => of(k).length || k === chosen), editing = i => [...editors.keys()].some(k => k.startsWith(at.key) && k.includes(`item:${i.id}`) || k.startsWith(`${at.key}inote:${i.id}:`));
  const shown = chosen === "all" ? main : main.filter(i => ITEM_STATES[chosen][1].includes(i.state) || editing(i));   // an item does not vanish while you edit it
  const pick = (k, label, n) => h("button", {type: "button", "aria-pressed": chosen === k, onclick: () => { ui.items = {...ui.items, [t.id]: k}; persist(); render(); }}, `${label} (${n})`);
  return [kinds.length > 1 || chosen !== "all" ? h("div", {cls: "tabs itemtabs", role: "group", "aria-label": `Which queue items of ${t.id} to show`}, pick("all", "All", main.length), kinds.map(k => pick(k, ITEM_STATES[k][0], of(k).length))) : null,
    shown.map(i => itemRow(i, "task", null, at.key)), main.length && !shown.length ? h("p", {cls: "muted"}, "No item in this state now.") : null];
}

function taskCard(p, t) {
  const at = {key: `T:${t.id}|`, scope: p.id}, its = itemsOf(t), main = its.filter(i => i.kind !== "smoke"), done = main.filter(i => i.state === "done").length, isOpen = open.has("task:" + t.id);
  const verdicts = ["confirmed", "refuted", "inconclusive", ...["not_implemented", "backlog"].includes(t.state) ? [] : ["in progress"]].map(v => [v, t.hypotheses.filter(x => x.status === (v === "in progress" ? "open" : v)).length]).filter(x => x[1]);
  const toggle = () => { isOpen ? open.delete("task:" + t.id) : open.add("task:" + t.id); persist(); render(); }, titleKey = at.key + "title", renaming = editors.has(titleKey);
  const head = h("div", {cls: "headrow", onclick: e => { if (!e.target.closest("button, form") && getSelection().isCollapsed) toggle(); }},   // the whole row opens the task; the button is for the keyboard
    h("button", {type: "button", cls: "head", "aria-expanded": isOpen, onclick: toggle}, h("span", {cls: "muted small"}, t.id), renaming ? null : h("span", {cls: "title"}, t.title)),
    renaming ? field(at, "title", "Title", t.title, v => put("set_task", {id: t.id, field: "title", value: v}), {line: true, at: "inline"}) : editBtn(titleKey, at.scope, {v: t.title}, "title of " + t.id, "Edit title"), renaming ? null : h("span", {cls: "grow"}), t.messages.length ? h("span", {cls: "badge", title: "From agents, under the notes of this task and its hypotheses"}, `${t.messages.length} message${t.messages.length > 1 ? "s" : ""}`) : null, verdicts.map(([v, n]) => verdictPill(v, n)), t.state !== "done" && main.length ? h("span", {cls: "small muted"}, `${done} of ${main.length} items done`) : null, badge(t.label, TONE[t.state]));
  const card = h("article", {cls: "card task", id: t.id}, head);
  if (!isOpen) return card;
  const set = f => v => act("set_task", {id: t.id, field: f, value: v}), save = f => v => put("set_task", {id: t.id, field: f, value: v}), base = S.root + "/" + t.dir, waiting = main.some(i => ["backlog", "cancelled", "failed"].includes(i.state));
  const server = main.some(i => i.on && !onLocal(i)), unpulled = main.filter(i => i.unpulled.length).length;
  card.append(h("div", {cls: "body"},
    h("div", {cls: "row actions"},
      t.state === "not_implemented" ? h("button", {type: "button", cls: "primary", onclick: async () => { try { copy((await send("instructions", {task: t.id})).text, "Instructions for the agent"); } catch (e) { message(e.message, "bad"); } }}, "Copy instructions for the agent") : null,
      server ? btn("Pull results", "pull_results", {task: t.id}, {cls: unpulled ? "primary" : ""}) : null, t.tests.length ? btn("Run tests", "run_tests", {task: t.id}) : null,
      t.artifacts.some(a => a.command || a.pull) ? btn("Update all figures", "update_figures", {task: t.id}) : null, waiting ? btn("Queue all unfinished", "queue_task", {task: t.id}) : null,
      !["done", "not_analysed", "running", "backlog"].includes(t.state) ? btn("Move to backlog", "backlog_task", {task: t.id}) : null, t.state === "not_analysed" ? btn("Mark as analysed", "set_task", {id: t.id, field: "analysed", value: true}, {title: "Do this once the abstract, verdicts and write-up reflect the results"}) : null,
      t.state === "backlog" && !main.length ? btn("Take out of the backlog", "set_task", {id: t.id, field: "backlogged", value: false}) : null),
    unpulled ? h("p", {cls: "small"}, `⚠ Results of ${unpulled} item(s) are on their server but not here yet.`) : null,
    field(at, "objective", "Objective", t.objective, save("objective"), {base}), field(at, "spec", "Part of the spec it addresses", t.spec_ref, save("spec_ref"), {base, rows: 2}),
    t.state === "not_implemented" || t.instructions ? field(at, "instructions", "Implementation notes", t.instructions, save("instructions"), {base, hides: t.state === "not_implemented" ? "shown" : "hidden"}) : null,
    t.state === "not_implemented" ? [agentNotes(at, t.agent_notes[""], save("agent_notes"), {base}), messages(t.messages, t.id)] : [h("h3", {}, "Results"), field(at, "human", "Notes", t.human_abstract, save("human_abstract"), {human: true, base, plain: !t.human_abstract}), agentNotes(at, t.agent_notes[""], save("agent_notes"), {base}), messages(t.messages, t.id), field(at, "abstract", "Abstract", t.abstract, save("abstract"), {base, empty: "No results written yet."})],
    h("h3", {}, "Hypotheses", t.hypotheses.length ? h("span", {cls: "muted"}, ` (${t.hypotheses.length})`) : null), t.hypotheses.length ? h("div", {cls: "hyps", tabindex: 0, role: "region", "aria-label": "Hypotheses of " + t.id, "data-scroll": "hyps"}, t.hypotheses.map(x => hypothesis(t, x))) : h("p", {cls: "muted"}, "None yet."),
    h("h3", {}, "Material"), h("p", {cls: "small muted"}, "Folder of this task: ", h("code", {}, base.replace(S.project_root + "/", ""))),
    t.artifacts.length ? fold("figs:" + t.id, `Figures, tables and videos (${t.artifacts.length})`, () => h("div", {cls: "figures"}, t.artifacts.map(a => artifact(t, a)))) : null,
    t.tests.length ? fold("tests:" + t.id, `Auto-tests and their commands (${t.tests.length})`, () => testList(t)) : null,
    t.readme_path ? fold("readme:" + t.id, h("span", {}, "Write-up ", h("span", {cls: "muted small"}, `changed ${clock(t.readme_mtime)}`)), () => [h("p", {cls: "small muted", ...inTask(t, "readme")}, t.readme_path.replace(S.project_root + "/", "")), field(at, "readme", "File", t.readme, save("readme"), {line: true, plain: true, hint: "Path from the task's folder"}), doc(t.readme_path, t.readme_mtime)]) : t.readme_missing && t.state !== "not_implemented" ? [h("p", {cls: "muted small"}, `No write-up yet (${t.readme}).`), field(at, "readme", "Write-up file", t.readme, save("readme"), {line: true, plain: true, hint: "Path from the task's folder"})] : null,
    fold("items:" + t.id, h("span", {}, "Queue items ", h("span", {cls: "muted"}, `${done} of ${main.length} done`)), () => itemList(t, main, at)), its.length ? smokeLine(t, its) : null,
    h("div", {cls: "row"}, server ? [check("Pull automatically", t.auto_pull, set("auto_pull"), "Finished items at once, running ones at this interval"), h("label", {}, "every ", h("input", {type: "number", min: 2, value: t.pull_every_min, "aria-label": "Minutes between automatic pulls", onchange: e => Number(e.target.value) >= 2 && set("pull_every_min")(Number(e.target.value))}), " min")] : null,
      check("Test after a pull", t.auto_tests, set("auto_tests")), check("Redraw figures after a pull", t.auto_figures, set("auto_figures"))),
    fold("add:" + t.id, "Add to this task: hypothesis, auto-test, figure, queue item", () => adders(t, main)),
    fold("more:" + t.id, "More", () => h("p", {cls: "row"}, check("Implemented", t.implemented, set("implemented")), t.state === "done" ? btn("Mark as not analysed", "set_task", {id: t.id, field: "analysed", value: false}) : null,
      btn("Delete this task", "delete_task", {id: t.id}, {cls: "danger", confirm: `Delete ${t.id}? Its folder moves to state/trash; runs and queue items stay.`})), {box: false})));
  return card;
}

function adders(t, main) {
  const hyps = [["", "none"], ...t.hypotheses.map(x => [x.id, `${x.id}: ${x.text.slice(0, 60)}`])], runs = [...main].sort((a, b) => parseInt(a.id.slice(1)) - parseInt(b.id.slice(1))).map(i => i.name);
  const template = kind => ({
    title: "Create a new script from the template", label: "Name of the new script", missing: "Give the new script a name first.", typed: ["command", "results", "file"],
    button: "Create script and fill in the fields below",
    hint: `Optional. Writes common/${kind === "test" ? "tests" : "analysis"}/NAME.py and fills in the fields below to match. Nothing is added to the task until you press Add. Skip this if you have a script: write its command below.`,
    fill: async (text, d) => {
      const r = await put("create_script", {kind, name: text, runs}), name = text.replace(/\.py$/, "");
      return r && {note: r.message, values: {command: r.command, ...(kind === "test" ? {id: d.id.trim() || name, results: name} : r.file ? {file: r.file} : {})}};
    }});
  const copyItem = {
    title: "Start from an existing queue item", label: "Name or Q-number", missing: "Write the name or Q-number of an item first.", typed: ["command"], button: "Copy it into the fields below",
    value: runs[runs.length - 1], list: [...S.items].reverse().map(i => i.name),
    hint: "Optional. Copies its command, limits, requirements and note, not its name. Nothing is queued: the new item goes to the backlog when you press Add.",
    fill: (text) => {
      const i = S.items.find(x => x.name === text || x.id === text.toUpperCase());
      if (!i) { message(`There is no queue item ${text}.`, "bad"); return null; }
      return {note: `Copied from ${i.id} ${i.name}. Give the new item its own name and change what should differ, for example the seed.`,
        values: {command: i.command, server: i.server, kind: i.kind, needs: i.needs.join(" "), est_min: i.est_min || 15, timeout_min: i.timeout_s ? i.timeout_s / 60 : 45, gpu_gb: i.gpu_gb ?? "", ram_gb: i.ram_gb ?? "", expects: i.expects || "", note: i.note || ""}};
    }};
  return h("div", {}, h("p", {cls: "small muted"}, "What a script has to do, with templates: Procedure and instructions → How to add things by hand."),
    form("add-h:" + t.id, "Add a hypothesis", [{name: "text", label: "Hypothesis", long: true, required: true, hint: "One statement that the results can confirm or refute, with its threshold."}], (v, ok) => act("add_hypothesis", {task: t.id, ...v}, ok)),
    form("add-t:" + t.id, "Add an auto-test", [{name: "id", label: "Short id", required: true}, testFields[0], {...testFields[1], hint: "Leave empty if it reports one result with the id above."}, {name: "hypothesis", label: "Counts for hypothesis", options: hyps}, testFields[2], docField("test", "Which queue items it reads, what it computes, and how to read the verdict.")],
      (v, ok) => t.tests.some(c => c.id === v.id.trim()) ? message(`This task has a test ${v.id} already. Edit that one, or choose another id.`, "bad")
        : act("set_test", {task: t.id, ...v, id: v.id.trim(), results: words(v.results), hypothesis: v.hypothesis || null}, ok), {start: template("test")}),
    form("add-a:" + t.id, "Add a figure, table or video", [...artifactFields, docField("figure", "What is drawn, from which data, and how to read it.")],
      (v, ok) => t.artifacts.some(a => a.title === v.title.trim()) ? message(`This task has “${v.title}” already. Edit that one, or choose another title.`, "bad")
        : act("set_artifact", {task: t.id, ...v}, ok), {start: template("figure")}),
    form("add-q:" + t.id, "Add a queue item", [{name: "name", label: "Name", required: true, hint: "Becomes the results folder."}, itemFields()[0], ...itemFields().slice(1).map(x => ({...x, value: {est_min: 15, timeout_min: 45, slots: 1}[x.name]})), docField("queue item", "What it takes, what it does with it, what it writes, and how to read the result.")],
    (v, ok) => { const {timeout_min, ...x} = v; act("add_item", {task: t.id, ...x, needs: words(v.needs), gpu_gb: v.gpu_gb || null, ram_gb: v.ram_gb || null, timeout_s: timeout_min * 60}, ok); }, {start: copyItem}),
    form("link-q:" + t.id, "Use an existing queue item", [{name: "items", label: "Names or Q-numbers", required: true}], (v, ok) => act("link_items", {task: t.id, items: words(v.items)}, ok)));
}

/* -------------------------------------------------------------------------------------------------------- the queue */
const serverOptions = () => [["", `the default server${S.servers.length ? ` (now ${S.servers.find(x => x.default).name})` : ""}`], ...S.servers.map(x => [x.name, x.name])];
const itemFields = () => [{name: "command", label: "Command", long: true, code: true, required: true, hint: "Runs in common/ of the synced code. Write results to $OUT. $RUNS/NAME holds the results of another item, $CODE is the synced code."},
  {name: "server", label: "Runs on", options: serverOptions()}, {name: "needs", label: "Items that must finish first", hint: "Names or Q-numbers, separated by spaces."},
  {name: "est_min", label: "Expected minutes", type: "number"}, {name: "timeout_min", label: "Timeout in minutes", type: "number"}, {name: "gpu_gb", label: "Expected GPU memory in GB (optional)", type: "number"}, {name: "ram_gb", label: "Expected RAM in GB (optional)", type: "number"},
  {name: "expects", label: "File that proves success (optional)", code: true, hint: "A path in $OUT that the program writes last. The run then counts as done if it exists, whatever the exit code. Empty: exit code 0 means done."},
  {name: "kind", label: "Kind", options: [["task", "task"], ["smoke", "smoke test"], ["analysis", "analysis"]]}, {name: "note", label: "Note", long: true, rows: 2}];
function itemEditor(i, key, now_) {
  return editor(key, itemFields(), now_, d => {
    const v = {};   // only what changed
    for (const k of Object.keys(now_)) if (!same(d[k], now_[k])) v[k === "timeout_min" ? "timeout_s" : k] = k === "timeout_min" ? d[k] * 60 : k === "needs" ? words(d[k]) : k.endsWith("_gb") ? d[k] || null : d[k];
    return put("edit_item", {id: i.id, values: v});
  }, {at: "after"});
}
/* What changes all the time is written into the page in place (refreshLive), so that it never causes a redraw: a redraw loses a text selection. */
const LIVE = {
  when: i => { const last = lastOf(i), w = i.when; return (w && w[1] ? i.state === "running" ? ` · ends about ${clock(w[1])}` : ` · about ${clock(w[0])} to ${clock(w[1])} (${span(w[1] - w[0])})` : "") + (i.state === "running" && i.used_s ? ` · running ${span(now() - last.start)}` : ""); },
  ram: i => i.ram_gb_now ? ` (RAM now ${i.ram_gb_now.toFixed(1)} GB)` : "", used: i => i.timeout_s && i.used_s ? `, used ${span(i.used_s)}` : "",
};
const live = (i, what) => h("span", {"data-live": what, "data-of": i.id}, LIVE[what](i));
const steady = i => ({...i, notesOpen: open.has("inotes:" + i.id), when: null, ram_gb_now: null, used_s: null});
/* How long everything that runs or waits on the shown server still takes, and when the last of it ends. Items without a planned time are stopped ones, or all
   waiting ones while Auto-start is off: then only the working time is known. */
function queueClears() {
  const s = shownServer(), todo = S.items.filter(i => s && i.on === s.name && ["running", "stopped", "queued"].includes(i.state)), open_ = todo.filter(i => !(i.when && i.when[1]));
  if (!todo.length) return ["none", "nothing runs or waits"];
  const end = Math.max(0, ...todo.filter(i => i.when && i.when[1]).map(i => i.when[1])), left = open_.reduce((n, i) => n + Math.max((i.est_min || 15) * 60 - (i.used_s || 0), 60), 0);
  const why = open_.some(i => i.state === "queued") ? "not known, Auto-start is off" : "not known, an item is stopped";
  return ["about " + span(Math.max(end - now(), 0) + left), open_.length ? why : "about " + clock(end)];
}
function refreshLive() {
  document.querySelectorAll(".tosend").forEach(fillSend);
  document.querySelectorAll("[data-clears]").forEach(e => { const text = queueClears()[+e.dataset.clears]; if (e.textContent !== text && !selecting(e)) e.textContent = text; });
  const by = new Map(S.items.map(i => [i.id, i]));
  for (const e of document.querySelectorAll("[data-live]")) { const i = by.get(e.dataset.of), text = i ? LIVE[e.dataset.live](i) : ""; if (e.textContent !== text && !selecting(e)) e.textContent = text; }
}
function itemRow(i, where, pos, at) {
  const local = onLocal(i), last = lastOf(i), goesTo = i.state === "queued" ? i.on : i.server || (S.servers.find(x => x.default) || {}).name, others = S.servers.filter(x => x.name !== (i.state === "done" ? i.on : goesTo)).map(x => x.name), key = `${where}:${i.id}`;
  const commits = [...new Set(i.attempts.map(a => a.commit).filter(Boolean))];
  const finished = ["done", "failed", "cancelled", "backlog"].includes(i.state), ekey = `${at || "Q|" + where + ":"}item:${i.id}`;
  const now_ = {command: i.command, needs: i.needs.join(" "), est_min: i.est_min || "", timeout_min: i.timeout_s ? i.timeout_s / 60 : "", gpu_gb: i.gpu_gb || "", ram_gb: i.ram_gb || "", expects: i.expects || "", server: i.server, kind: i.kind, note: i.note || ""};
  const nat = {key: `${at || "Q|" + where + ":"}inote:${i.id}:`, scope: "queue"}, setNote = f => v => put("set_item", {id: i.id, field: f, value: v}), nkey = "inotes:" + i.id;
  const written = i.notes || i.agent_notes || editors.has(nat.key + "notes") || editors.has(nat.key + "agents"), showNotes = written || open.has(nkey);
  const row = h("div", {cls: "item", "data-item": i.name},
    h("div", {cls: "row"}, h("span", {cls: "small muted"}, i.id), h("span", {cls: "name grow"}, i.name), i.needs_rerun ? badge("NEEDS RERUN", "warn") : null, badge(i.label, TONE[i.state])),
    h("div", {cls: "small muted"}, [i.kind, place_(i), i.tasks.join(", ")].filter(Boolean).join(" · "), live(i, "when")),
    i.blocked ? h("div", {cls: "small"}, "⚠ Waits: " + i.blocked, " ", i.blocked.startsWith("smoke") ? btn("Run it anyway", "set_item", {id: i.id, field: "smoke_override", value: true}) : null)
      : i.held ? h("div", {cls: "small"}, `⚠ Waits: ${i.held}. The items behind it wait too. Run starts it all the same.`) : null,
    h("div", {cls: "row actions"},
      pos ? [h("button", {type: "button", cls: "icon", "aria-label": `Move ${i.name} up`, disabled: !pos.i, onclick: () => move(pos.i, pos.i - 1)}, "↑"), h("button", {type: "button", cls: "icon", "aria-label": `Move ${i.name} down`, disabled: pos.i === pos.n - 1, onclick: () => move(pos.i, pos.i + 1)}, "↓"), h("button", {type: "button", disabled: !pos.i, onclick: () => move(pos.i, 0), "aria-label": `Move ${i.name} to the top`}, "Top")] : null,
      i.state === "queued" ? btn("Run", "run_now", {id: i.id}, {title: "Start now, next to whatever is running", disabled: !!i.blocked}) : null,
      i.state === "running" ? btn("Stop", "stop_item", {id: i.id}, {title: "Pause it. It keeps its memory; its timeout pauses too."}) : null, i.state === "stopped" ? btn("Continue", "resume_item", {id: i.id}, {cls: "primary"}) : null,
      ["running", "stopped"].includes(i.state) ? btn("Cancel", "cancel_item", {id: i.id}, {cls: "danger", confirm: `End ${i.name} completely? Partial results stay.`}) : null, ["queued", "cancelled"].includes(i.state) ? btn("Move to backlog", "backlog_item", {id: i.id}) : null,
      finished ? btn(last ? "Run again" : "Queue", "enqueue", {items: [i.id]}, {confirm: last && i.state === "done" ? `Run ${i.name} again? The earlier results are kept.` : null}) : null,
      last && !local && where !== "task" ? btn("Pull", "pull_results", {items: [i.id]}) : null, finished && i.state !== "done" && !i.tasks.length ? btn("Delete", "delete_item", {id: i.id}, {cls: "danger", confirm: `Delete ${i.name} from the lists? Its results stay on disk.`}) : null, last ? h("button", {type: "button", title: "What the run printed", onclick: () => showLog(i)}, "Show log") : null, docBtn({kind: "item", id: i.name, doc: i.doc}),
      written ? null : h("button", {type: "button", "aria-expanded": String(showNotes), "aria-label": `${showNotes ? "Hide" : "Add"} notes of ${i.name}`, onclick: () => { showNotes ? open.delete(nkey) : open.add(nkey); persist(); render(); }}, showNotes ? "Hide notes" : "Add notes")),
    showNotes ? h("div", {cls: "note"}, field(nat, "notes", "Notes", i.notes, setNote("notes"), {human: true, rows: 3, plain: !i.notes}), agentNotes(nat, i.agent_notes, setNote("agent_notes"))) : null,
    messages(i.messages, i.name, "queue"),
    fold(key, "Details and command", () => [h("dl", {cls: "key"},
      ...[["Expected", [[`${i.est_min ?? "?"} min`, i.gpu_gb ? `${i.gpu_gb} GB GPU` : "", i.ram_gb ? `${i.ram_gb} GB RAM` : ""].filter(Boolean).join(", "), live(i, "ram")]], ["Timeout", [i.timeout_s ? span(i.timeout_s) : "none", live(i, "used")]], i.needs.length ? ["Needs", i.needs.join(", ")] : null, i.smoke ? ["Smoke test", i.smoke] : null,
        i.expects ? ["Proof of success", i.expects] : null, ["Set to run on", i.server || "the default server"], commits.length ? ["Ran with code", commits.join(", ")] : null, i.note ? ["Note", i.note] : null].filter(Boolean).flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, v)])),
      i.attempts.length ? [h("b", {cls: "small"}, "Results"), h("p", {cls: "small muted"}, i.here ? ["On this computer: ", h("code", {}, `${S.root}/runs/${i.name}`.replace(S.project_root + "/", ""))] : "Not pulled to this computer yet."), h("ul", {cls: "small"}, i.attempts.map(a => h("li", {}, `Attempt ${a.k} on ${a.server}: ${a.start ? clock(a.start) : "?"}${a.end ? " to " + clock(a.end) : ""}, ${a.state}${a.reason ? " (" + a.reason + ")" : ""}${a.alongside && a.alongside.length ? `, next to ${a.alongside.join(", ")}` : ""} `, h("code", {}, dirOf(a)),
        i.attempts.length > 1 && i.here ? String(a.k) === i.chosen ? " (used by the tests)" : btn("Use for tests", "choose_attempt", {id: i.id, k: a.k}) : null)))] : null,
      ...(editors.has(ekey) ? [itemEditor(i, ekey, now_), finished && last ? h("p", {cls: "small"}, "A change applies to its next run. The results it has came from the command before.") : null] : [h("pre", {cls: "wrap", tabindex: 0, "data-view": ekey}, i.command),
      h("div", {cls: "row"}, ["running", "stopped", "cancelling"].includes(i.state) ? h("span", {cls: "small muted"}, "Can be edited once it has ended.") : editBtn(ekey, "queue", now_, "queue item " + i.name), copyBtn(itemEnv(i), i.command), scripts(i.command, ""), i.state === "done" ? btn(i.needs_rerun ? "Results are fine after all" : "Mark as needing a rerun", "mark_rerun", {id: i.id, on: !i.needs_rerun}) : null)]),
      others.length ? h("div", {cls: "row"}, ["queued", "backlog", "failed", "cancelled"].includes(i.state) ? others.map(n => btn(`Move to ${n}`, "move_items", {items: [i.id], server: n}, {title: "Runs there from now on"})) : null, i.state === "done" ? others.map(n => btn(`Copy results to ${n}`, "copy_results", {id: i.id, server: n}, {title: "Everything, checkpoints included, so that items there can need it"})) : null) : null, envList(itemEnv(i))], {box: false}));
  if (pos) {
    row.draggable = true;
    row.addEventListener("dragstart", e => { e.dataTransfer.setData("text/plain", String(pos.i)); e.dataTransfer.effectAllowed = "move"; });
    row.addEventListener("dragover", e => { e.preventDefault(); row.classList.add("over"); });
    row.addEventListener("dragleave", () => row.classList.remove("over"));
    row.addEventListener("drop", e => { e.preventDefault(); row.classList.remove("over"); const a = parseInt(e.dataTransfer.getData("text/plain")); if (!isNaN(a)) move(a, pos.i); });
    if (orders.has(i.on) && serverOf(i.on).order.indexOf(i.name) !== pos.i) row.classList.add("moved");
  }
  return row;
}
function move(a, b) {
  const s = shownServer(), order = [...(orders.get(s.name) || s.order)];
  const [x] = order.splice(a, 1);
  order.splice(b, 0, x);
  order.join() === s.order.join() ? orders.delete(s.name) : orders.set(s.name, order);
  render();
}
/* The items on all servers, whatever their state, that hold every word of the search. Those that wait stand in the order of their queues. */
const queueView = () => "queue:" + (ui.search.trim() ? "search" : ui.tab);
function searchHits(text) {
  const wanted = text.toLowerCase().split(/\s+/).filter(Boolean), titles = new Map(S.proposals.flatMap(p => p.tasks).map(t => [t.id, t.title]));
  const rank = new Map(S.servers.flatMap(s => orders.get(s.name) || s.order).map((n, k) => [n, k]));
  const hits = S.items.filter(i => { const all = [i.name, i.id, i.label, i.on, i.note, i.notes, i.agent_notes, ...i.tasks.flatMap(t => [t, titles.get(t)])].join(" ").toLowerCase(); return wanted.every(w => all.includes(w)); });
  const group = (title, states, sort, max = Infinity) => {
    const its = sort(hits.filter(i => states.includes(i.state)));
    return its.length ? [h("h4", {}, `${title} (${its.length})`), its.slice(0, max).map(i => itemRow(i, "search")), its.length > max ? h("p", {cls: "muted small"}, `${its.length - max} older ones: narrow the search to see them.`) : null] : null;
  };
  return hits.length ? [group("Running", ["running", "stopped", "cancelling"], x => x), group("Waiting", ["queued"], x => x.sort((a, b) => (rank.get(a.name) ?? Infinity) - (rank.get(b.name) ?? Infinity) || 0)),
    group("Backlog", ["backlog", "cancelled"], byRecency), group("Finished", ["done", "failed"], byRecency, 40)] : h("p", {cls: "muted"}, "No such item.");
}
function queuePanel() {
  const s = shownServer() || {order: [], name: ""}, by = new Map(S.items.map(i => [i.name, i])), kept = "queue" in S.locks, isLive = i => ["running", "stopped", "cancelling"].includes(i.state);
  if (orders.has(s.name) && [...orders.get(s.name)].sort().join() !== [...s.order].sort().join()) orders.delete(s.name);   // jobs came or went: start over
  const order = orders.get(s.name), live = S.items.filter(i => i.on === s.name && isLive(i)), list = (order || s.order).map(n => by.get(n)).filter(Boolean);
  const mine = S.ops.filter(o => o.lane === "local"), other = S.ops.filter(o => o.lane !== "local"), backlog = byRecency(S.items.filter(i => i.state === "backlog" || i.state === "cancelled")), past = S.items.filter(i => i.attempts.length && ["done", "failed"].includes(i.state)).sort((a, b) => (lastOf(b).end || 0) - (lastOf(a).end || 0));
  const total = S.servers.reduce((n, x) => n + x.order.length, 0) + S.items.filter(isLive).length;
  const tabs = {queue: `Queue (${total})`, backlog: `Backlog (${backlog.length})`, past: "Finished", ops: `Tests and transfers (${S.ops.filter(o => !o.ended).length})`};
  const opRow = o => h("div", {cls: "item"}, h("div", {cls: "row"}, h("span", {cls: "name grow"}, o.label), badge(o.state.toUpperCase(), TONE[o.state] || (o.state === "running" ? "live" : ""))),
    h("div", {cls: "small muted"}, `${o.kind} · ${clock(o.created)}${o.ended && o.started ? " · took " + span(o.ended - o.started) : ""}`),
    o.error ? h("pre", {cls: "wrap"}, o.error) : null, o.ended ? null : h("div", {cls: "row actions"}, h("button", {type: "button", cls: "danger", onclick: () => fetch("/api/cancel", {method: "POST", headers: {"X-Lab": "1"}, body: JSON.stringify({op: o.id})}).then(poll)}, "Cancel")), o.out ? fold("op:" + o.id, "Output", () => h("pre", {cls: "wrap", tabindex: 0}, o.out), {box: false}) : null);
  const count = x => x.order.length + S.items.filter(i => i.on === x.name && isLive(i)).length;
  const settings = !s.name ? null : [
      S.servers.length > 1 ? h("div", {cls: "tabs itemtabs", role: "group", "aria-label": "Server"}, S.servers.map(x => h("button", {type: "button", "aria-pressed": x.name === s.name, onclick: () => { ui.server = x.name; persist(); render(); }}, `${x.name} (${count(x)})`))) : null,
      h("div", {cls: "row"}, check("Auto-start", !!s.autostart, v => act("set_autostart", {on: v, server: s.name}), s.slots > 1 ? `Start the next items whenever fewer than ${s.slots} run` : "Start the first item whenever nothing runs"), keepOut("queue", kept, "Stops agents from changing any queue, for example while you reorder one"), btn("Sync code", "sync_code", {name: s.name}, {title: `Commit the code and send it to ${s.name}; items that start later use it`})),
      h("p", {cls: "small muted"}, s.code ? ["Code on ", s.name, ": ", h("code", {}, s.code)] : `No code on ${s.name} yet; it is sent with the first item.`),
      order ? h("div", {cls: "note row"}, h("span", {cls: "grow"}, `The new order is not on ${s.name} yet.`), btn("Commit queue", "commit_queue", {order, rev: s.rev, server: s.name}, {cls: "primary"}), h("button", {type: "button", onclick: () => { orders.delete(s.name); render(); }}, "Restore queue")) : null];
  const body = {
    queue: () => [
      live.length ? [h("h4", {}, "Running"), live.map(i => itemRow(i, "queue"))] : null,
      h("h4", {}, `Waiting (${list.length})`), list.length ? list.map((i, k) => itemRow(i, "queue", {i: k, n: list.length})) : h("p", {cls: "muted"}, "Nothing is waiting.")],
    backlog: () => backlog.length ? backlog.map(i => itemRow(i, "backlog")) : h("p", {cls: "muted"}, "The backlog is empty."),
    past: () => [past.slice(0, 40).map(i => itemRow(i, "past")), h("p", {cls: "muted small"}, past.length > 40 ? `${past.length - 40} older ones: use the search above to find them.` : past.length ? "" : "Nothing has finished yet.")],
    ops: () => [h("h4", {}, "Tests and figures, on this computer (one at a time)"), mine.length ? [...mine].reverse().map(opRow) : h("p", {cls: "muted"}, "None yet."), h("h4", {}, "Exchanges with the servers"), other.length ? [...other].reverse().slice(0, 15).map(opRow) : h("p", {cls: "muted"}, "None yet.")],
  };
  const views = Object.entries(tabs).map(([k, t]) => h("button", {type: "button", "data-tab": k, "aria-pressed": !ui.search.trim() && ui.tab === k, onclick: () => { ui.tab = k; ui.search = ""; persist(); render(); }}, t));
  const rows = () => [ui.search.trim() ? searchHits(ui.search) : body[ui.tab]()].flat(Infinity).filter(Boolean);
  /* The card is not redrawn while someone types in it, so typing changes the list and the tabs in place. The next drawing
     must then build the card anew, also when the search is left for the tab it was built with. */
  const typed = e => {
    noteScroll("queue-list"); tops.delete("queue:search");
    ui.search = e.target.value;
    $("queue-list").replaceChildren(...rows());
    for (const v of views) v.setAttribute("aria-pressed", String(!ui.search.trim() && ui.tab === v.dataset.tab));
    setScroll("queue-list", queueView());
    cards.get("queue").json = null;
    refreshLive(); paintBusy();
  };
  const search = h("input", {type: "search", id: "queue-search", value: ui.search, "aria-label": "Search all queue items", placeholder: "Search all items: name, number, task or note", oninput: typed});
  return h("section", {cls: "card"}, h("h2", {}, "Queue"), settings,
    s.name ? h("dl", {cls: "clears", title: "From each item's expected time, if the queue runs in this order"}, ["Total expected time", "Expected finish"].map((label, k) => h("div", {}, h("dt", {}, label), h("dd", {"data-clears": k}, queueClears()[k])))) : null, search, h("div", {cls: "tabs", role: "group", "aria-label": "Queue view"}, views), h("div", {cls: "list", id: "queue-list", tabindex: 0, role: "region", "aria-label": "Queue items"}, rows()));
}

/* ------------------------------------------------------------------------------------------------------------ drawing */
const playing = el => el && [...el.querySelectorAll("video")].some(v => !v.paused && !v.ended);
const typing = el => el && el.contains(document.activeElement) && /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement.tagName) && document.activeElement.type !== "checkbox";

/* A redraw must not take anything away from the reader: not a text selection, not a button under a pressed mouse, not a scroll position, not a loaded image. */
let pressed = null;
addEventListener("pointerdown", e => { pressed = e.target; }, true);
for (const what of ["pointerup", "pointercancel", "drop", "dragend", "blur"]) addEventListener(what, e => { if (what !== "blur" || e.target === window) pressed = null; }, true);
addEventListener("click", e => { if (e.target.closest && e.target.closest("button, summary, input[type=checkbox]")) getSelection().removeAllRanges(); }, true);   // so that what the click changes is shown at once
function selecting(el) {
  const s = getSelection();
  return !!s && s.rangeCount > 0 && !s.isCollapsed && s.getRangeAt(0).intersectsNode(el);
}
const SCROLLS = "pre, .scroll, [data-scroll]", scrollLater = [];
function keepLoaded(was, el) {
  const src = x => x.tagName + x.getAttribute("src"), have = new Map([...was.querySelectorAll("img, video")].map(x => [src(x), x]));
  for (const x of el.querySelectorAll("img, video")) { const y = have.get(src(x)); if (y) { have.delete(src(x)); x.replaceWith(y); } }
  const now_ = [...el.querySelectorAll(SCROLLS)];
  for (const x of was.querySelectorAll(SCROLLS)) if (x.scrollTop || x.scrollLeft) { const k = now_.findIndex(y => x.dataset.scroll ? y.dataset.scroll === x.dataset.scroll : y.textContent === x.textContent); if (k >= 0) scrollLater.push([now_.splice(k, 1)[0], x.scrollTop, x.scrollLeft]); }
}
/* What is at the upper edge of a scrolling box stays there when something above it grows or shrinks. */
const MARKS = ".card, .item, .test, .hyp, .cmd, details, figure, h3, h4";
const signature = e => e.tagName + e.className + (e.id || e.dataset.item || (e.querySelector("summary, figcaption, .name, b") || e).textContent.slice(0, 80));
function anchor(box, top) {   // box: null for the window
  if (!(box ? box.scrollTop : scrollY)) return null;
  const all = [...(box || document).querySelectorAll(MARKS)].filter(e => box || !e.closest(".list")), e = all.find(x => { const r = x.getBoundingClientRect(); return r.height && r.top >= top; });
  return e && {box, e, sig: signature(e), nth: all.filter(x => signature(x) === signature(e)).indexOf(e), y: e.getBoundingClientRect().top};
}
function reanchor(a) {
  if (!a) return;
  const e = a.e.isConnected ? a.e : [...(a.box || document).querySelectorAll(MARKS)].filter(x => signature(x) === a.sig)[a.nth], d = e ? e.getBoundingClientRect().top - a.y : 0;
  if (Math.abs(d) >= 1) a.box ? a.box.scrollTop += d : scrollBy(0, d);
}

/* Build a card only when its data changed, and never while someone types, selects text or presses a button in it. */
function card(key, data, build) {
  const json = JSON.stringify(data), c = cards.get(key);
  if (c && (c.json === json || typing(c.el) || playing(c.el) || selecting(c.el) || (pressed && c.el.contains(pressed)))) return c.el;
  const had = c && c.el.contains(document.activeElement) ? document.activeElement : null;
  const parts = [build()].flat(Infinity).filter(Boolean), el = parts.length === 1 ? parts[0] : h("div", {}, parts);
  if (c) keepLoaded(c.el, el);
  cards.set(key, {json, el});
  if (had) refocus.push([el, had]);
  return el;
}
let refocus = [];
function place(parent, els) {
  const keep = new Set(els);   // elements that stay are not moved: moving one loses its selection and scroll positions
  els.forEach((e, k) => {
    while (e.parentNode === parent && parent.children[k] !== e && !keep.has(parent.children[k])) parent.children[k].remove();
    const at = parent.children[k];
    if (at === e) return;
    if (at && !keep.has(at)) at.replaceWith(e); else parent.insertBefore(e, at || null);
  });
  while (parent.children.length > els.length) parent.lastElementChild.remove();
}
/* The task list and the queue list scroll inside boxes of a fixed height. Each view of a list (a filter, a tab) keeps its own scroll position. */
const tasksBox = h("section", {id: "tasks"}, h("div", {id: "task-filters"}), h("div", {cls: "list", id: "task-list", tabindex: 0, role: "region", "aria-label": "Tasks"}));
let shownView = null;
const tops = new Map(), viewOf = {};
const noteScroll = id => { if ($(id) && viewOf[id]) tops.set(viewOf[id], $(id).scrollTop); };
const setScroll = (id, view) => { viewOf[id] = view; const top = tops.get(view) || 0; if ($(id).scrollTop !== top) $(id).scrollTop = top; };
function render() {
  if (!S) return;
  noteScroll("task-list"); noteScroll("queue-list");
  const was = [ui.proposal, ui.filter, queueView(), ui.type].join(), edges = shownView === was ? [anchor(null, 0), ...["task-list", "queue-list"].map(id => $(id) && anchor($(id), $(id).getBoundingClientRect().top))] : [];
  shownView = was;
  if (!S.proposals.some(p => p.id === ui.proposal)) ui.proposal = (inOrder(S.proposals)[0] || {}).id;
  const p = S.proposals.find(x => x.id === ui.proposal), list = $("proposal-list"), listTop = list ? list.scrollTop : null;
  refocus = [];
  place($("server"), [card("server", S.servers.map(s => [s.name, s.default, s.paused, s.stats, s.error, s.error && s.tried_at, s.disk_limit_gb]), serverStatus)]);
  place($("inbox"), [card("inbox", countMessages(inbox()), inboxButton), card("updates", S.updates.length, updatesButton)]);
  refreshInbox();
  banners();
  place($("picker"), [card("picker", [ui.type, listHeight, ui.proposal, S.docs, S.proposals.map(x => [x.id, x.title, x.type, x.status, x.edited, busyItems(x), x.tasks.map(t => t.state)])], picker)]);
  if (listTop !== null) $("proposal-list").scrollTop = listTop;
  else { const l = $("proposal-list"), on = l.querySelector("[aria-current=true]"); if (on) l.scrollTop = on.offsetTop - l.offsetTop; }   // first drawing: show the chosen one
  if (!p) $("proposal").replaceChildren(h("p", {}, "No proposal yet. Create one above."));
  else {
    const kept = p.id in S.locks, {tasks, edited, ...own} = p, shown = tasksInOrder(p, tasks.filter(FILTERS[ui.filter][1]));
    place($("proposal"), [card("head:" + p.id, [own, kept, openIn(`P:${p.id}|`)], () => proposalHead(p)), tasksBox,
      card("add:" + p.id, p.id, () => h("section", {cls: "card"}, form("new-task:" + p.id, "New task", [{name: "title", label: "Title", required: true}, {name: "objective", label: "Objective", long: true}, {name: "spec_ref", label: "Part of the spec it addresses", long: true, rows: 2}, {name: "instructions", label: "Implementation notes (optional)", long: true},
        {name: "implemented", label: "Already implemented: I will add its queue items, tests or files myself", type: "check"}], (v, ok) => act("add_task", {proposal: p.id, ...v}, r => { ok(); open.add("task:" + r.id); persist(); }), {label: "Create task"})))]);
    place($("task-filters"), [card("filter", [ui.filter, p.id, tasks.map(t => t.state), [...open]], () => taskFilters(p))]);
    place($("task-list"), [...shown.map(t => card("t:" + t.id, [t, openIn(`T:${t.id}|`), S.servers.map(s => [s.name, s.default]), open.has("task:" + t.id), (ui.items || {})[t.id], [...open].filter(k => /^(hide|show):/.test(k) && k.includes(`:T:${t.id}|`)), itemsOf(t).map(steady), [...t.tests.flatMap(c => readsItems(c.command)), ...t.artifacts.flatMap(a => usesItems(a).its)].map(steady)], () => taskCard(p, t))), ...(shown.length ? [] : [card("none", ui.filter, () => h("p", {cls: "muted"}, "No task in this view."))])]);
    setScroll("task-list", `tasks:${p.id}:${ui.filter}`);
  }
  place($("queue"), [card("queue", [ui.tab, ui.search, ui.server, [...orders], S.servers.map(s => [s.name, s.default, s.order, s.autostart, s.code, s.slots, s.setup, s.gpus, s.runs_on]), "queue" in S.locks, openIn("Q|"), S.items.map(steady), ui.tab === "ops" ? S.ops : S.ops.filter(o => !o.ended).length], queuePanel)]);
  setScroll("queue-list", queueView());
  refreshLive(); ages();
  if (S.title !== $("title").textContent) { $("title").textContent = S.title; document.title = S.title; }
  for (const [e, top, left] of scrollLater.splice(0)) { e.scrollTop = top; e.scrollLeft = left; }
  edges.forEach((a, k) => { if (a && k === 2) a.box = $("queue-list"); reanchor(a); });
  for (const [el, was] of refocus) {   // keep the keyboard position across a redraw
    const same = [...el.querySelectorAll(was.tagName)].find(x => x.textContent === was.textContent && x.dataset.key === was.dataset.key && x.getAttribute("aria-label") === was.getAttribute("aria-label"));
    if (same) same.focus({preventScroll: true});
  }
  paintBusy();
}
const ages = () => S && document.querySelectorAll("[data-age]").forEach(e => { const s = serverOf(e.dataset.age), text = s ? ageOf(s) : ""; if (e.textContent !== text) e.textContent = text; });
setInterval(ages, 5000);

function follow() {
  const m = location.hash.match(/^#(P\d+)(\.T\d+)?$/);
  if (!m) return;
  ui.proposal = m[1]; ui.type = "all";
  if (m[2]) { open.add("task:" + m[1] + m[2]); ui.filter = "current"; }
  render();
  if (m[2] && $(m[1] + m[2])) $(m[1] + m[2]).scrollIntoView();
}
addEventListener("hashchange", follow);
poll().then(follow);
