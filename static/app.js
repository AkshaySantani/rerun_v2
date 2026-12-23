"use strict";
const $ = id => document.getElementById(id);
let S = null, B = null, tab = "desk", briefId = null, who = null, recordKind = "", last = "";

// Text always goes in as text nodes, so model output can never become markup.
function h(tag, props, ...kids) {
  const [name, ...cls] = tag.split(".");
  const el = document.createElement(name);
  if (cls.length) el.className = cls.join(" ");
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k in el && k !== "list") el[k] = v;
    else el.setAttribute(k, v);
  }
  el.append(...kids.flat(9).filter(k => k != null && k !== false));
  return el;
}

async function api(method, path, body) {
  let r;
  try {
    r = await fetch("/api/" + path, { method, headers: { "Content-Type": "application/json" }, body: body && JSON.stringify(body) });
  } catch { throw new Error("Proofdesk is not responding. Check that it is still running."); }
  const data = await r.json().catch(() => ({}));
  if (r.ok) return data;
  if (r.status === 401 && S) { S = B = null; last = ""; door(); }
  const d = data.detail;
  throw new Error(Array.isArray(d) ? d.map(e => `${e.loc.at(-1)}: ${e.msg}`).join(". ") : d || "Something failed on the server. Check its log.");
}

let timer;
function toast(text) { $("toast").textContent = text; clearTimeout(timer); timer = setTimeout(() => $("toast").textContent = "", 6000); }
const act = (fn, done) => async e => {
  const b = e?.currentTarget; if (b) b.disabled = true;
  try { await fn(); if (done) toast(done); } catch (x) { toast(x.message); }
  if (b) b.disabled = false;
  if (S) await refresh(true);
};
const when = t => new Date(t * 1000).toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
const btn = (text, onclick, cls = "") => h("button" + cls, { type: "button", onclick }, text);
const by = (list, id) => list.find(x => x.id === id);

// ---------- forms ----------
// field: [key, label, {type, hint, options, value, required}]
function form(fields, submit, action, cancel) {
  const err = h("p.error", { role: "alert" });
  const f = h("form", {
    onsubmit: async e => {
      e.preventDefault(); err.textContent = "";
      const out = {};
      for (const [k, , o = {}] of fields) {
        const i = f.elements[k];
        out[k] = o.type === "checkbox" ? i.checked : o.type === "number" || o.ids ? Number(i.value) : i.value;
        if (o.nullable && !out[k]) out[k] = null;
        if (o.type === "password" && !i.value) delete out[k];
      }
      const b = f.querySelector("button.main"); b.disabled = true;
      try { await submit(out); } catch (x) { err.textContent = x.message; }
      b.disabled = false;
    }
  }, fields.map(([k, label, o = {}]) => {
    const p = { name: k, required: o.required !== false && o.type !== "checkbox", value: o.value ?? "" };
    if (o.type === "checkbox") return h("label.switch", {}, h("input", { type: "checkbox", name: k, checked: !!o.value }), label);
    const input = o.options ? h("select", { name: k }, o.options.map(([v, t]) => h("option", { value: v, selected: v === o.value }, t)))
      : o.type === "area" ? h("textarea", { ...p, rows: o.rows || 5 }) : h("input", { ...p, type: o.type || "text", min: o.min, autocomplete: o.auto });
    return h("label", {}, h("span", {}, label), input, o.hint && h("small", {}, o.hint));
  }), err, h("div.row", {}, h("button.main", { type: "submit" }, action), cancel && btn("Cancel", cancel)));
  return f;
}
function ask(title, fields, submit, action) {
  const close = () => $("dialog").close();
  $("dialog").replaceChildren(h("h2", { style: "margin-bottom:1rem" }, title),
    form(fields, async d => { await submit(d); close(); await refresh(true); }, action, close));
  $("dialog").showModal();
}

// ---------- sign in ----------
async function door() {
  let start;
  try { start = await api("GET", "start"); } catch (e) { return $("app").replaceChildren(h("main.door", {}, h("p", {}, e.message))); }
  const setup = start.needs_setup;
  const fields = [setup && ["name", "Your name", { auto: "name" }], ["email", "Email", { type: "email", auto: "username" }],
    ["password", "Password", { type: "password", auto: setup ? "new-password" : "current-password", hint: setup && "At least 8 characters." }]].filter(Boolean);
  brand(start.brand);
  const card = h("div.proof", { id: "enter" }, h("h2", {}, setup ? "Create your workspace" : "Sign in"),
    form(fields, async d => { await api("POST", setup ? "setup" : "login", d); await refresh(true); }, setup ? "Create workspace" : "Sign in"));
  const teams = Object.entries(Object.groupBy(start.roles, r => r.team));
  $("app").replaceChildren(h("main.welcome", {},
    h("section.hero", {}, h("div", {}, h("h1", {}, "Assistants do the work. You sign it off."),
      h("p", {}, `${name()} gives each job in your business its own assistant. They research, write, keep records and use your apps, then stop at the line where a person should decide.`)), card),
    h("section.block", {}, h("h2", {}, `${start.roles.length} assistants ready to hire`),
      h("dl.roles", {}, teams.map(([t, rs]) => [h("dt", {}, t), h("dd", {}, rs.map(r => r.name).join(", "))]))),
    h("section.block", {}, h("h2", {}, "What they can do"), h("ul", {}, [
      "Browse the web on their own screen, which you can watch and take over",
      "Hand work to each other and report back to one Team Lead",
      "Share a handbook, tables and files, kept apart by team",
      "Run on a schedule, or when another app calls",
      "Use your apps through their API or MCP",
      "Run on the Claude or ChatGPT plan you have, move to another model at a limit, and restart after the reset"].map(t => h("li", {}, t))))));
}

// ---------- desk ----------
const JOB = { queued: "In line to be written.", running: "Writing now." };
function jobNotice(j) {
  if (!j || j.state === "done") return null;
  if (j.state === "waiting") return h("div.notice", {}, h("p", {}, `${j.note}. Work restarts by itself ${when(j.run_after)}.`), btn("Try again now", act(() => api("POST", "wake")), ".plain"));
  if (j.state === "failed") return h("div.notice", {}, h("p.red", {}, j.note), btn("Try again", act(() => api("POST", `briefs/${B.id}/retry`)), ".plain"));
  return h("div.notice", {}, JOB[j.state]);
}

// Actions show as one line each; the full request stays readable underneath.
function said(m) {
  if (m.role === "tool") return h("details", {}, h("summary", {}, "Result"), h("p.text.soft", {}, m.body));
  return m.body.split(/(<act tool="\w+">[\s\S]*?<\/act>)/).map(part => {
    const a = part.match(/^<act tool="(\w+)">([\s\S]*)<\/act>$/);
    return a ? h("details", {}, h("summary", {}, `Action: ${a[1].replaceAll("_", " ")}`), h("p.text.soft", {}, a[2].trim())) : part.trim() && h("p.text", {}, part.trim());
  });
}
function askCard(a) {
  const p = JSON.parse(a.payload), send = (approve, answer = "") => act(() => api("POST", `asks/${a.id}`, { approve, answer }), a.kind === "question" ? "Answered" : approve ? "Approved" : "Declined");
  const box = h("input", { "aria-label": "Your answer", id: `answer-${a.id}` });
  if (a.kind === "question") return h("article.proof", {}, h("p", {}, h("strong", {}, a.title)),
    h("div.row", {}, (Array.isArray(p.args.options) ? p.args.options : []).map(o => btn(String(o), send(true, String(o))))),
    h("form.answer", { onsubmit: e => { e.preventDefault(); if (box.value.trim()) send(true, box.value.trim())(); } }, box, h("button.main", { type: "submit" }, "Answer")));
  return h("article.proof", {}, h("p", {}, h("strong", {}, a.title)), h("p.text.scrap", {}, Object.entries(p.args).map(([k, v]) => `${k}: ${typeof v === "string" ? v : JSON.stringify(v, null, 1)}`).join("\n")),
    h("div.row", {}, btn("Approve", send(true), ".main"), btn("Decline", () => ask("Decline", [["answer", "Reason", { required: false, hint: "The assistant reads this." }]], d => api("POST", `asks/${a.id}`, { approve: false, answer: d.answer }), "Decline"))));
}

const words = t => t.toLowerCase().match(/[\p{L}\p{N}_]+/gu) || [];
function marked(text, other) {
  const seen = new Set(words(other).filter(w => w.length > 3));
  return text.split(/([\p{L}\p{N}_]+)/u).map(w => seen.has(w.toLowerCase()) ? h("mark", {}, w) : w);
}
const STATES = { sending: "Sending", published: "Published", approved: "Approved, ready to copy", rejected: "Rejected", unknown: "Not sure it was published" };

function proof(p) {
  const close = p.score >= (B?.similar_limit ?? 0.6), open = p.state === "pending";
  const approve = override => act(async () => {
    const r = await api("POST", `proofs/${p.id}/approve`, { text: p.body, override });
    toast({ published: "Published", approved: "Approved, ready to copy" }[r.state] || "Not published. See the note on the proof.");
  });
  return h("article.proof" + (open || p.state === "unknown" ? "" : ".done"), {},
    !open && h("p.state." + p.state, {}, STATES[p.state], p.decided_name && h("span.soft", { style: "font-weight:400" }, ` by ${p.decided_name}, ${when(p.decided_at)}`)),
    h("p.body.text", {}, open && close ? marked(p.body, p.match) : p.body),
    p.note && !(open && close) && h("p" + (open || p.state === "unknown" ? ".red" : ".soft"), {}, p.note),
    open && (close ? h("details", {}, h("summary", {}, `${Math.round(p.score * 100)}% similar to an earlier post. Compare`), h("p.text.soft", {}, p.match))
      : h("p.soft", {}, p.score ? `Closest earlier post is ${Math.round(p.score * 100)}% similar.` : "No similar earlier posts.")),
    open && h("div.row", {}, btn(close ? "Publish anyway" : "Publish", approve(close), close ? "" : ".main"),
      btn("Edit", () => ask("Edit proof", [["text", "Post", { type: "area", rows: 9, value: p.body }]], d => api("PUT", `proofs/${p.id}`, d), "Save changes")),
      btn("Reject", act(() => api("POST", `proofs/${p.id}/reject`), "Rejected"))),
    p.state === "unknown" && h("div.row", {}, btn("It was published", act(() => api("POST", `proofs/${p.id}/resolve`, { published: true }))),
      btn("It was not published", act(() => api("POST", `proofs/${p.id}/resolve`, { published: false })))),
    p.state === "approved" && h("div.row", {}, btn("Copy text", act(() => navigator.clipboard.writeText(p.body), "Copied"))));
}

const DAYS = [["", "Every day"], ["mon,tue,wed,thu,fri", "Weekdays"], ["mon", "Mondays"], ["tue", "Tuesdays"], ["wed", "Wednesdays"], ["thu", "Thursdays"], ["fri", "Fridays"], ["sat", "Saturdays"], ["sun", "Sundays"], ["last", "Last day of the month"]];
const rhythm = r => (r.at_time ? `${(DAYS.find(d => d[0] === r.days) || [0, r.days])[1]} at ${r.at_time}` : r.every_hours ? `Every ${r.every_hours} hours` : "When another app calls") + (r.enabled ? "" : " (off)");
function routineForm(r) {
  const days = DAYS.some(d => d[0] === (r?.days ?? "")) ? DAYS : [...DAYS, [r.days, r.days]];
  ask(r ? "Edit routine" : "Add a routine", [["prompt", "What to ask each time", { type: "area", value: r?.prompt }],
    ["days", "Days", { value: r?.days ?? "", options: days }], ["at_time", "Time", { type: "time", value: r ? r.at_time : "09:00", required: false, hint: "Leave empty to use hours below, or only the trigger address." }],
    ["every_hours", "Or repeat every (hours)", { type: "number", min: 0, value: r?.every_hours ?? 0, hint: "Used when no time is set. 0 means never." }],
    ["enabled", "Routine is on", { type: "checkbox", value: r ? r.enabled : true }]],
    d => r ? api("PUT", `routines/${r.id}`, d) : api("POST", `briefs/${B.id}/routines`, d), "Save routine");
  if (r) $("dialog").append(h("label", { style: "margin-top:1rem" }, h("span", {}, "Trigger address"), h("input", { readOnly: true, value: `${location.origin}/hooks/${r.hook}` }), h("small", {}, "Another app can start this routine by sending a POST here. Keep it secret.")));
}
function newBrief() {
  if (!S.clients.length) { tab = "setup"; draw(); return toast("Add a client first."); }
  ask("New chat", [["title", "What is it for?", { hint: "For example: Saturday opening" }],
    ["client_id", "Client", { ids: 1, options: S.clients.map(c => [c.id, c.name]) }],
    ["assistant_id", "Assistant", { ids: 1, options: S.assistants.filter(a => a.active).map(a => [a.id, a.name]) }]],
    async d => { briefId = (await api("POST", "briefs", d)).id; }, "Start chat");
}

function desk() {
  const list = h("nav.list", { "aria-label": "Chats" }, btn("New chat", newBrief, ".main"),
    h("ul", {}, S.briefs.map(b => h("li", {}, h("button", { type: "button", "aria-current": b.id === briefId ? "true" : null, onclick: () => { briefId = b.id; refresh(true); } },
      h("span", {}, b.title, h("br"), h("span.soft", {}, by(S.clients, b.client_id).name, { waiting: ", waiting", failed: ", needs help", running: ", writing" }[b.job] || "")),
      b.open > 0 && h("span.count", { title: `${b.open} to review` }, b.open))))));
  if (!B) return h("main.desk", {}, list, h("section.talk", {}, h("div.head", {}, h("h1", {}, S.clients.length ? "Start a chat" : "Add your first client"),
    h("p", {}, S.clients.length ? "Tell an assistant what a client needs. Finished posts appear beside the chat for you to check." : "A client holds the brand's voice, its earlier posts, and where to publish."),
    h("div.row", {}, S.clients.length ? btn("New chat", newBrief, ".main") : S.me.role === "owner" ? btn("Add client", () => clientForm(), ".main") : "Ask an owner to add one."))));

  const auto = by(S.members, B.auto_by);
  const thread = h("div.thread", {}, B.messages.map(m => h("div.msg." + m.role, {}, h("p", {}, h("strong", {}, m.author), h("span.soft", {}, "  " + when(m.at))), said(m))), B.asks.filter(a => a.state === "pending").map(askCard),
    B.children.filter(c => !c.reported).map(c => h("div.notice", {}, "Waiting for work handed over: ", btn(c.title, () => { briefId = c.id; refresh(true); }, ".plain"))), jobNotice(B.job));
  const box = h("textarea", { id: "say", "aria-label": "Message", placeholder: "Say what you need", required: true,
    onkeydown: e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); e.target.form.requestSubmit(); } } });
  const send = h("form.composer", { onsubmit: async e => {
    e.preventDefault(); const body = box.value.trim(); if (!body) return;
    box.value = "";
    try { await api("POST", `briefs/${B.id}/messages`, { body }); } catch (x) { box.value = body; toast(x.message); }
    await refresh(true);
  } }, box, talkButton(box), h("button.main", { type: "submit" }, "Send"));
  return h("main.desk", {}, list,
    h("section.talk", {}, h("div.head", {}, h("div", {}, h("h1", {}, B.title), h("p.soft", {}, `${by(S.assistants, B.assistant_id).name} for ${by(S.clients, B.client_id).name}`)),
      h("label.switch", {}, h("input", { type: "checkbox", checked: !!B.auto_by, onchange: e => { const on = e.target.checked; act(() => api("PUT", `briefs/${B.id}/auto`, { on }))(); } }),
        "Do not ask for approval in this chat"),
      auto && h("p.red", {}, `New posts publish by themselves on ${auto.name}'s approval. App actions run without asking too. Similar posts, posts over the daily limit and questions still stop here.`),
      h("div.row", {}, B.routines.map(r => btn(rhythm(r), () => routineForm(r))), btn("Add a routine", () => routineForm(), ".plain"))),
      thread, send),
    h("aside.proofs", { "aria-label": "Proofs" }, h("h2", {}, "Proofs"), B.proofs.length ? B.proofs.map(p => proof(p)) : h("p", {}, "Finished posts from this chat land here to be checked.")));
}

// ---------- record ----------
const RECORD_KINDS = [["", "Everything"], ["approval", "Approvals"], ["task", "Tasks"], ["change", "Changes"], ["commit", "Commits"]];
function recordPage() {
  const box = h("div", {}, h("p", {}, "Loading")), q = new URLSearchParams();
  if (who) q.set(who.id ? "member_id" : "person", who.id || who.name);
  if (recordKind) q.set("kind", recordKind);
  api("GET", `record?${q}`).then(r => box.replaceChildren(
    h("div.block.scroll", {}, h("div.row.spread", {}, h("h1", {}, "Who did what"), who && btn("Show everyone", () => { who = null; draw(); })),
      h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Member"), ["Tasks", "Approved", "Declined", "All entries", "Commits"].map(t => h("th.num", {}, t)))),
        h("tbody", {}, r.people.map(p => h("tr", {}, h("td", {}, btn(p.name, () => { who = p; draw(); }, ".plain")), [p.tasks, p.approved, p.declined, p.changes, p.commits].map(n => h("td.num", {}, n)))))),
      h("p.soft", {}, "Commits are matched to members by email. The record cannot be edited or deleted here.")),
    h("div.block.scroll", {}, h("nav.row", { "aria-label": "Show" }, RECORD_KINDS.map(([k, t]) => h("button", { type: "button", "aria-pressed": String(recordKind === k), onclick: () => { recordKind = k; draw(); } }, t))),
      r.items.length ? h("table", {}, h("tbody", {}, r.items.map(i => h("tr", {}, h("td", { style: "white-space:nowrap" }, when(i.at)),
      h("td", {}, h("strong", {}, i.who || "Proofdesk"), ` ${i.action}: ${i.target}`,
        i.detail && (i.detail.length > 120 || i.detail.includes("\n") ? h("details", {}, h("summary", {}, "Show details"), h("p.text", {}, i.detail)) : h("p.text.soft", {}, i.detail))))))) : h("p", {}, "Nothing recorded yet."))
  )).catch(e => box.replaceChildren(h("p.error", {}, e.message)));
  return h("main.page", {}, box);
}

// ---------- setup ----------
const put = (path, row) => d => row ? api("PUT", `${path}/${row.id}`, d) : api("POST", path, d);
function clientForm(c) {
  ask(c ? `Edit ${c.name}` : "Add client", [["name", "Client name", { value: c?.name }],
    ["voice", "Voice and rules", { type: "area", value: c?.voice, required: false, hint: "Tone, banned words, facts to get right." }],
    ["webhook_url", "Publishing address", { type: "url", value: c?.webhook_url, required: false, hint: "A webhook from Zapier, Make, n8n or your own site. Leave empty to copy posts by hand." }],
    ["daily_cap", "Most posts per day", { type: "number", min: 0, value: c?.daily_cap ?? 5 }]], put("clients", c), "Save client");
}
function assistantForm(a) {
  ask(a ? `Edit ${a.name}` : "Add assistant", [["name", "Name", { value: a?.name }], ["instructions", "Job", { type: "area", value: a?.instructions }],
    ["team", "Team", { value: a?.team, required: false, hint: "Only members of this team can see it. Leave empty to share with everyone." }],
    ["memory", "Things to remember", { type: "area", value: a?.memory, required: false }],
    ["active", "Working", { type: "checkbox", value: a ? a.active : true }], ...choiceFields(a)], d => put("assistants", a)(choices(d)), "Save assistant");
}
// The same questions when an assistant is created, hired or edited.
function choiceFields(a) {
  const free = (a?.no_ask || "").split(","), order = (a?.model_ids || "").split(",").filter(Boolean).map(Number);
  return [...Object.entries(S.kinds).map(([k, t]) => [`ask_${k}`, `Ask for approval before it ${t}`, { type: "checkbox", value: !free.includes(k) }]),
    ...S.models.slice(0, Math.max(5, order.length)).map((m, i) => [`model_${i}`, i ? `Then, model ${i + 1}` : "Model to use first", { ids: 1, value: order[i] ?? 0,
      options: [[0, i ? "None" : "Use the shared order"], ...S.models.map(m => [m.id, m.enabled ? m.name : `${m.name} (off)`])], hint: i ? "" : "When a model reaches its limit, the next one below takes over. If none is left, the task waits and carries on after the reset." }])];
}
function choices(d) {
  const out = { no_ask: [], model_ids: [] };
  for (const [k, v] of Object.entries(d)) {
    if (k.startsWith("ask_")) { if (!v) out.no_ask.push(k.slice(4)); }
    else if (k.startsWith("model_")) { if (v && !out.model_ids.includes(v)) out.model_ids.push(v); }
    else out[k] = v;
  }
  return out;
}
function modelForm(m) {
  ask(m ? `Edit ${m.name}` : "Add model", [["name", "Name", { value: m?.name }],
    ["kind", "Runs through", { value: m?.kind, options: [["claude_cli", "Claude plan, signed in on this computer"], ["codex_cli", "ChatGPT plan, signed in to Codex on this computer"], ["openai", "An API key or web address"]] }],
    ["model", "Model", { value: m?.model, hint: "Claude plan: sonnet, haiku or opus. ChatGPT plan: default." }],
    ["base_url", "Web address", { type: "url", value: m?.base_url, required: false, hint: "OpenAI https://api.openai.com/v1, OpenRouter https://openrouter.ai/api/v1, Gemini https://generativelanguage.googleapis.com/v1beta/openai, Claude https://api.anthropic.com/v1, Ollama http://localhost:11434/v1" }],
    ["key_env", "Environment variable holding the key", { value: m?.key_env, required: false, hint: "The variable's name, never the key itself." }],
    ["position", "Order to try", { type: "number", min: 1, value: m?.position ?? S.models.length + 1 }],
    ["enabled", "Use this model", { type: "checkbox", value: m ? m.enabled : true }]], put("models", m), "Save model");
}
function memberForm(m) {
  ask(m ? `Edit ${m.name}` : "Add member", [["name", "Name", { value: m?.name }], ["email", "Email", { type: "email", value: m?.email, hint: "Use their git email so their commits are counted." }],
    ["password", m ? "New password" : "Password", { type: "password", required: !m, auto: "new-password", hint: m ? "Leave empty to keep the current one." : "At least 8 characters. Tell them in person." }],
    ["role", "Role", { value: m?.role || "member", options: [["member", "Member: writes, approves"], ["owner", "Owner: also changes setup"]] }],
    ["teams", "Teams", { value: m?.teams, required: false, hint: "Separate with commas. Leave empty to allow every team." }],
    ["active", "Can sign in", { type: "checkbox", value: m ? m.active : true }]], put("members", m), "Save member");
}
function setupPage() {
  const mine = S.me.role === "owner";
  const block = (title, intro, add, rows) => h("section.block", {}, h("div.row.spread", {}, h("h2", {}, title), mine && btn(add[0], () => add[1]())), h("p.soft", {}, intro),
    rows.length > 0 && h("div.scroll", {}, h("table.set", {}, h("tbody", {}, rows.map(([name, about, ...tools]) => h("tr", {}, h("td", {}, h("strong", {}, name)), h("td", {}, about), h("td", {}, h("div.row", {}, tools))))))));
  const edit = (fn, row) => mine && btn("Edit", () => fn(row));
  return h("main.page", {}, h("div", {},
    block("Clients", "Each client has its own voice, daily limit and earlier posts to check against.", ["Add client", clientForm], S.clients.map(c => [c.name, `Up to ${c.daily_cap} posts a day, ${c.imported} earlier ${c.imported === 1 ? "post" : "posts"} imported`,
      btn("Import earlier posts", () => ask(`Import posts for ${c.name}`, [["text", "Earlier posts", { type: "area", rows: 12, hint: "Put a line with only --- between posts. New proofs are compared with these." }]], d => api("POST", `clients/${c.id}/library`, d), "Import posts")), edit(clientForm, c)])),
    block("Models", "Tried from the top. When one runs out, the next takes over. When all run out, work waits and restarts after the reset.", ["Add model", modelForm], S.models.map(m => [m.name,
      !m.enabled ? "Off" : m.limited_until > Date.now() / 1000 ? h("span.red", {}, `At its limit until ${when(m.limited_until)}`) : "Ready", edit(modelForm, m)])),
    block("Apps", "Services your assistants can use. Changes ask for approval first unless you turn that off.", ["Connect app", appPicker], S.connections.map(k => [k.name, `${k.url}${k.enabled ? "" : ", off"}${k.ask_first ? "" : ", does not ask first"}`, edit(appForm, k)])),
    block("Members", "Members see shared work and the teams listed for them. An empty list means every team.", ["Add member", memberForm], S.members.map(m => [m.name, `${m.role === "owner" ? "Owner" : "Member"}, ${m.email}${m.teams ? `, ${m.teams}` : ""}${m.active ? "" : ", cannot sign in"}`, edit(memberForm, m)])),
    mine && h("section.block", {}, h("div.row.spread", {}, h("h2", {}, "Your brand"), btn("Edit", brandForm)), h("p.soft", {}, "Show your own name and colour to your team."))));
}

// ---------- shell ----------
function draw() {
  const waiting = S.briefs.reduce((n, b) => n + b.open, 0);
  const old = $("say"), kept = old && old.dataset.brief === String(briefId) ? old.value : "", focused = old && document.activeElement === old;
  const t = document.querySelector(".thread"), atEnd = !t || t.scrollHeight - t.scrollTop - t.clientHeight < 60, top = t?.scrollTop;
  const side = document.querySelector(".proofs")?.scrollTop, same = old?.dataset.brief === String(briefId);
  $("app").replaceChildren(h("div.shell", {}, h("header.top", {}, h("strong", {}, name()),
    h("nav", { "aria-label": "Main" }, [["inbox", `Inbox${waiting ? ` ${waiting}` : ""}`], ["desk", "Desk"], ["team", "Assistants"], ["handbook", "Handbook"], ["tables", "Tables"], ["files", "Files"], ["record", "Record"], ["setup", "Setup"]].map(([k, n]) => h("button", { type: "button", "aria-current": tab === k ? "page" : null, onclick: () => { tab = k; draw(); } }, n))),
    btn(`Sign out ${S.me.name}`, async () => { try { await api("POST", "logout"); } catch (e) { return toast(e.message); } S = B = null; briefId = null; last = ""; door(); })),
    { desk, inbox: inboxPage, team: teamPage, handbook: handbookPage, tables: tablesPage, files: filesPage, record: recordPage, setup: setupPage }[tab]()));
  const say = $("say"), now = document.querySelector(".thread");
  if (say) { say.dataset.brief = briefId; say.value = kept; if (focused) say.focus(); }
  if (now) now.scrollTop = atEnd || !same ? now.scrollHeight : top;
  if (same && side) document.querySelector(".proofs").scrollTop = side;
}
async function refresh(force) {
  try {
    const s = await api("GET", "state");
    if (!by(s.briefs, briefId)) briefId = s.briefs[0]?.id ?? null;
    const id = briefId, b = id ? await api("GET", `briefs/${id}`) : null;
    if (id !== briefId) return;
    S = s; B = b; brand(s.brand); notify();
    const now = JSON.stringify([s, b]);
    // Redraw only on change, and leave the Record page alone while someone reads it.
    if ((now !== last || force) && (force || tab === "desk" || tab === "inbox" || tab === "setup")) { last = now; draw(); }
  } catch (e) { if (S) toast(e.message); else if (force !== "first") throw e; }
}
setInterval(() => { if (S && !document.hidden && !$("dialog").open && !document.activeElement?.id.startsWith("answer-")) refresh(); }, 2500);
