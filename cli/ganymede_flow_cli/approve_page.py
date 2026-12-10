"""The approval page of `gmd serve`: `GET /approve` and `GET /approve/{run id}`.

One static page. It holds no run data and needs no token to load, so a message can link to it. Everything it
shows it fetches with the approver (or admin) token the person types in, through the same endpoints anyone could
call (`GET /runs/{id}`, `POST /runs/{id}/approve`, `POST /runs/{id}/answer`), so the page can do nothing the token
cannot. The token stays in the tab's sessionStorage: never in a URL, a cookie or the server's logs.

The page's script and style are the only ones its Content-Security-Policy allows (by hash), it connects only back
to the server it came from, and everything from a run is put on the page as text, never as markup.
"""
from __future__ import annotations

import base64
import hashlib

STYLE = """
:root { color-scheme: light dark; --fg: #1d2024; --bg: #fafafa; --card: #fff; --line: #d6d9de; --accent: #1f6feb;
        --bad: #b42318; --ok: #1a7f37; --muted: #5b6370; }
@media (prefers-color-scheme: dark) { :root { --fg: #e6e8eb; --bg: #15171a; --card: #1e2125; --line: #353a41;
        --accent: #6ea8ff; --bad: #ff8a80; --ok: #6fd08c; --muted: #9aa3af; } }
* { box-sizing: border-box; }
body { margin: 0; font: 16px/1.5 system-ui, sans-serif; color: var(--fg); background: var(--bg); }
main { max-width: 42rem; margin: 0 auto; padding: 1.5rem 1rem 4rem; }
h1 { font-size: 1.25rem; margin: 0 0 1rem; }
.card { background: var(--card); border: 1px solid var(--line); border-radius: 8px; padding: 1rem; margin: 1rem 0; }
.meta { color: var(--muted); font-size: .875rem; margin: 0 0 .5rem; }
pre { white-space: pre-wrap; overflow-wrap: anywhere; margin: .5rem 0; padding: .75rem; background: var(--bg);
      border: 1px solid var(--line); border-radius: 6px; font: .875rem/1.45 ui-monospace, monospace; max-height: 24rem;
      overflow: auto; }
label { display: block; margin: .75rem 0 .25rem; font-size: .875rem; color: var(--muted); }
input, textarea { width: 100%; padding: .5rem; font: inherit; color: inherit; background: var(--bg);
                  border: 1px solid var(--line); border-radius: 6px; }
textarea { min-height: 7rem; font-family: ui-monospace, monospace; font-size: .875rem; }
.row { display: flex; gap: .5rem; flex-wrap: wrap; margin-top: 1rem; }
button { font: inherit; padding: .5rem 1rem; border-radius: 6px; border: 1px solid var(--line); background: var(--card);
         color: inherit; cursor: pointer; }
button.go { background: var(--accent); border-color: var(--accent); color: #fff; }
button.no { color: var(--bad); border-color: var(--bad); }
button:disabled { opacity: .5; cursor: default; }
.error { color: var(--bad); } .done { color: var(--ok); }
[hidden] { display: none !important; }
"""

BODY = """
<main>
  <h1>ganymede-flow: a run needs you</h1>
  <p id="say" class="meta" role="status"></p>
  <form id="find" class="card" hidden>
    <label for="rid">Run id</label><input id="rid" autocomplete="off" placeholder="run_1a2b3c4d" required>
    <div class="row"><button class="go">Open</button></div>
  </form>
  <form id="auth" class="card" hidden>
    <label for="tok">Approver token (kept in this tab only)</label>
    <input id="tok" type="password" autocomplete="off" required>
    <div class="row"><button class="go">Continue</button></div>
  </form>
  <section id="run" class="card" hidden>
    <p class="meta" id="head"></p>
    <p id="what"></p>
    <pre id="value"></pre>
    <div id="edit" hidden>
      <label for="text" id="textlabel"></label><textarea id="text" spellcheck="false"></textarea>
    </div>
    <label for="reason" id="reasonlabel" hidden>Reason (optional)</label><input id="reason" autocomplete="off" hidden>
    <div class="row" id="buttons"></div>
  </section>
</main>
"""

SCRIPT = """
"use strict";
const $ = (id) => document.getElementById(id);
const say = (text, cls) => { $("say").textContent = text; $("say").className = "meta " + (cls || ""); };
const KEY = "gmd-token";
let run = null;

function runId() {
  const m = location.pathname.match(/run_[0-9a-f]{8}/);
  return m ? m[0] : null;
}

async function api(method, path, body) {
  const headers = {};
  const token = sessionStorage.getItem(KEY);
  if (token) headers["Authorization"] = "Bearer " + token;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const res = await fetch(path, { method, headers, cache: "no-store",
                                  body: body === undefined ? undefined : JSON.stringify(body) });
  let data = {};
  try { data = await res.json(); } catch (e) { /* no body */ }
  if (res.status === 401) { const e = new Error("unauthorized"); e.auth = true; throw e; }
  if (!res.ok) throw new Error((data.error && data.error.message) || ("HTTP " + res.status));
  return data;
}

function show(el, on) { el.hidden = !on; }
function pretty(v) { return typeof v === "string" ? v : JSON.stringify(v, null, 2); }
function button(label, cls, fn) {
  const b = document.createElement("button");
  b.textContent = label; b.type = "button"; if (cls) b.className = cls;
  b.addEventListener("click", async () => {
    document.querySelectorAll("#buttons button").forEach((x) => { x.disabled = true; });
    try { await fn(); } catch (e) { say(e.message, "error"); await load(); }
  });
  return b;
}

async function load() {
  const id = runId();
  show($("run"), false); show($("find"), false); show($("auth"), false);
  if (!id) { say(""); show($("find"), true); return; }
  try {
    run = await api("GET", "/runs/" + id);
  } catch (e) {
    if (e.auth) { say("Sign in to see this run."); show($("auth"), true); $("tok").focus(); return; }
    say(e.message, "error"); return;
  }
  render();
}

function render() {
  const a = run.awaiting;
  say("");
  show($("run"), true);
  $("head").textContent = run.flow + "  ·  " + run.run_id + "  ·  " + run.status;
  const buttons = $("buttons"); buttons.textContent = "";
  show($("edit"), false); show($("reason"), false); show($("reasonlabel"), false);
  if (run.status !== "suspended" || !a || !["approval", "review", "input"].includes(a.kind)) {
    $("what").textContent = run.status === "suspended"
      ? "This run is waiting for something that is not a person's decision." : "This run is not waiting for anyone.";
    $("what").className = "done"; show($("value"), false);
    return;
  }
  $("what").className = ""; show($("value"), true);
  $("value").textContent = pretty(a.asking);
  if (a.kind === "approval") {
    $("what").textContent = "Approve this?";
  } else if (a.kind === "review") {
    $("what").textContent = "Review this. You may approve it as it is, change it, or reject it.";
    $("text").value = pretty(a.asking); $("textlabel").textContent = "Your changed version (leave as it is to approve the original)";
    show($("edit"), true);
  } else {
    $("what").textContent = "Answer:";
    $("text").value = ""; $("textlabel").textContent = "Your answer" +
      (a.schema && a.schema.type !== "string" ? " (JSON)" : "");
    show($("edit"), true); show($("value"), true);
  }
  if (a.kind !== "input") { show($("reason"), true); show($("reasonlabel"), true); }
  if (a.kind === "input") {
    buttons.append(button("Send answer", "go", () => answer(a)));
  } else {
    buttons.append(button("Approve", "go", () => decide(true, a)));
    buttons.append(button("Reject", "no", () => decide(false, a)));
  }
}

async function decide(approved, a) {
  const body = { approved };
  if (!approved && $("reason").value) body.reason = $("reason").value;
  if (approved && a.kind === "review") {
    const text = $("text").value;
    if (text !== pretty(a.asking)) {
      if (typeof a.asking === "string") body.value = text;
      else {
        try { body.value = JSON.parse(text); } catch (e) { throw new Error("The changed version is not valid JSON."); }
      }
    }
  }
  await api("POST", "/runs/" + run.run_id + "/approve", body);
  finish(approved ? "Approved. The run continues." : "Rejected.");
}

async function answer(a) {
  const text = $("text").value;
  let value = text;
  if (!a.schema || a.schema.type !== "string") {
    try { value = JSON.parse(text); } catch (e) { throw new Error("The answer is not valid JSON."); }
  }
  await api("POST", "/runs/" + run.run_id + "/answer", { value });
  finish("Answer sent. The run continues.");
}

function finish(message) {
  show($("run"), false); show($("find"), false); show($("auth"), false);
  say(message, "done");
}

$("auth").addEventListener("submit", (ev) => {
  ev.preventDefault();
  sessionStorage.setItem(KEY, $("tok").value.trim()); $("tok").value = "";
  load();
});
$("find").addEventListener("submit", (ev) => {
  ev.preventDefault();
  const id = $("rid").value.trim();
  if (/^run_[0-9a-f]{8}$/.test(id)) location.assign("/approve/" + id); else say("That is not a run id.", "error");
});
load();
"""


def _hash(text: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(text.encode("utf-8")).digest()).decode("ascii") + "'"


PAGE = ('<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="referrer" content="no-referrer">\n<title>ganymede-flow: approve</title>\n'
        f"<style>{STYLE}</style>\n</head>\n<body>{BODY}<script>{SCRIPT}</script>\n</body>\n</html>\n")

CSP = ("default-src 'none'; "
       f"script-src {_hash(SCRIPT)}; style-src {_hash(STYLE)}; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
