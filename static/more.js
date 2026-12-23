"use strict";
// Pages added around the desk: inbox, assistants, handbook, tables, files. Uses the helpers in app.js.
const name = () => (S?.brand || shown)?.name || "Proofdesk";
let shown = {}, assistantId = null, pageId = null, gridId = null, screenTimer = null, seenOpen = null;

function brand(b) {
  shown = b || {};
  document.title = shown.name || "Proofdesk";
  if (shown.colour) document.documentElement.style.setProperty("--blue", shown.colour);
}
function brandForm() {
  ask("Your brand", [["name", "Name", { value: name() }], ["colour", "Colour", { type: "color", value: S.brand.colour || "#0f5c8c" }]], d => api("PUT", "brand", d), "Save brand");
}
// A page that loads its own data, then fills itself in.
function page(path, fill) {
  const box = h("div", {}, h("p", {}, "Loading"));
  api("GET", path).then(d => box.replaceChildren(...[fill(d)].flat(9).filter(Boolean))).catch(e => box.replaceChildren(h("p.error", {}, e.message)));
  return h("main.page", {}, box);
}
const head = (title, ...tools) => h("div.row.spread", {}, h("h1", {}, title), h("div.row", {}, tools));
const teams = () => [...new Set(S.assistants.map(a => a.team).filter(Boolean))].sort();
const teamField = v => ["team", "Team", { value: v ?? "", options: [["", "Everyone"], ...[...new Set([...teams(), v].filter(Boolean))].map(t => [t, t])] }];
const openChat = id => { briefId = id; tab = "desk"; return refresh(true); };

// ---------- inbox ----------
function inboxPage() {
  return page("inbox", d => {
    const from = x => h("p.soft", {}, x.assistant, " in ", btn(x.chat, () => openChat(x.brief_id), ".plain"));
    const items = [...d.asks.map(a => [a, askCard(a)]), ...d.proofs.map(p => [p, proof(p)])];
    return [head("Waiting for you", "Notification" in window && Notification.permission === "default" && btn("Notify me on this device", () => Notification.requestPermission().then(draw))),
      items.length ? items.map(([x, card]) => h("section", {}, from(x), card)) : h("p", {}, "Nothing needs a decision.")];
  });
}
function notify() {
  const open = S.briefs.reduce((n, b) => n + b.open, 0);
  if (seenOpen !== null && open > seenOpen && document.hidden && "Notification" in window && Notification.permission === "granted")
    new Notification(name(), { body: `${open} waiting for you` });
  seenOpen = open;
}

// ---------- assistants ----------
function teamPage() {
  clearInterval(screenTimer);
  if (assistantId && by(S.assistants, assistantId)) return assistantPage(assistantId);
  const mine = S.me.role === "owner", groups = Object.entries(Object.groupBy(S.assistants, a => a.team || "Everyone"));
  return h("main.page", {}, h("div", {}, head("Assistants", mine && btn("Describe a new job", () => assistantForm())),
    groups.map(([t, list]) => h("section.block", {}, h("h2", {}, t), list.map(a => h("div.row.spread", {}, h("div.grow", {}, btn(a.name, () => { assistantId = a.id; draw(); }, ".plain"), h("p.soft", {}, a.active ? a.instructions : "Not working")),
      a.active && btn("Chat", () => chatWith(a)))))),
    mine && h("section.block", {}, h("h2", {}, "Ready to hire"), h("p.soft", {}, "Each one starts by asking you what it needs."),
      Object.entries(Object.groupBy(S.roles.map((r, i) => ({ ...r, i })), r => r.team)).map(([t, rs]) => h("details", {}, h("summary", {}, `${t}, ${rs.length}`),
        rs.map(r => h("div.row.spread.hire", {}, h("div.grow", {}, h("strong", {}, r.name), h("p.soft", {}, r.instructions)),
          btn("Hire", () => ask(`Hire ${r.name}`, choiceFields(), async d => { const n = await api("POST", "hire", { role: r.i, ...choices(d) }); if (n.brief_id) { briefId = n.brief_id; tab = "desk"; } }, "Hire")))))))));
}
function asksText(a) {
  const free = a.no_ask.split(",").filter(Boolean), setter = by(S.members, a.no_ask_by);
  if (!free.length) return "Asks for approval before every action that changes something.";
  if (!setter?.active) return "Asks for approval before every action, because the person who switched that off can no longer sign in.";
  return `Does not ask before it ${free.map(k => S.kinds[k]).join(", ")}. Set by ${setter.name}. Similar posts and posts over the daily limit still stop for a person.`;
}
function chatWith(a) {
  ask(`Chat with ${a.name}`, [["title", "What is it for?"], ["client_id", "Client", { ids: 1, options: S.clients.map(c => [c.id, c.name]) }]],
    async d => { briefId = (await api("POST", "briefs", { ...d, assistant_id: a.id })).id; tab = "desk"; }, "Start chat");
}
function skillForm(a, k) {
  ask(k ? "Edit skill" : "Teach a skill", [["name", "Name", { value: k?.name }], ["body", "Steps", { type: "area", rows: 10, value: k?.body }]],
    d => k ? api("PUT", `skills/${k.id}`, d) : api("POST", `assistants/${a.id}/skills`, d), "Save skill");
}
function assistantPage(id) {
  return page(`assistants/${id}`, a => [
    head(a.name, btn("All assistants", () => { assistantId = null; draw(); }), S.me.role === "owner" && btn("Edit", () => assistantForm(a)), a.active && btn("Chat", () => chatWith(a), ".main")),
    h("section.block", {}, h("h2", {}, "Job"), h("p.text", {}, a.instructions), h("h2", {}, "Remembers"), h("p.text", {}, a.memory || "Nothing yet. Tell it something in a chat and ask it to remember.")),
    h("section.block", {}, h("h2", {}, "Approvals and models"),
      h("p", {}, asksText(a)), h("p", {}, a.model_ids ? `Models: ${a.model_ids.split(",").map(i => by(S.models, Number(i)).name).join(", then ")}.` : "Models: the shared order in Setup.")),
    h("section.block", {}, h("div.row.spread", {}, h("h2", {}, "Skills"), btn("Teach a skill", () => skillForm(a))),
      a.skills.length ? a.skills.map(k => h("details", {}, h("summary", {}, k.name), h("p.text", {}, k.body), h("div.row", {}, btn("Edit", () => skillForm(a, k)), btn("Remove", act(() => api("DELETE", `skills/${k.id}`), "Removed"))))) : h("p.soft", {}, "Write down the steps of a job and it will follow them each time.")),
    h("section.block", {}, h("h2", {}, "Routines"), a.routines.length ? a.routines.map(r => h("div.row.spread", {}, h("span", {}, `${rhythm(r)}: ${r.prompt.slice(0, 90)}`), btn(r.chat, () => openChat(r.brief_id), ".plain"))) : h("p.soft", {}, "Add one from any chat.")),
    screenBlock(a)]);
}
function screenBlock(a) {
  const img = h("img.screen", { alt: `${a.name}'s browser`, hidden: !a.screen }), note = h("p.soft", {}, a.screen ? "Click the picture to take over." : "The browser has not been used since the app started. Open a page to begin.");
  const send = body => api("POST", `assistants/${a.id}/screen`, body).then(() => setTimeout(load, 1500)).catch(e => toast(e.message));
  const load = async () => {
    if (!img.isConnected && !note.isConnected) return clearInterval(screenTimer);
    const r = await fetch(`/api/assistants/${a.id}/screen`).catch(() => null);
    if (!r?.ok) return;
    const old = img.src; img.src = URL.createObjectURL(await r.blob()); img.hidden = false;
    if (old) URL.revokeObjectURL(old);
  };
  img.onclick = e => { const b = img.getBoundingClientRect(); send({ action: "point", x: Math.round((e.clientX - b.left) / b.width * 1200), y: Math.round((e.clientY - b.top) / b.height * 760) }); };
  const line = (label, type, action, go) => { const i = h("input", { type, required: true, "aria-label": label, placeholder: label, autocomplete: "off" }); return h("form.answer", { onsubmit: e => { e.preventDefault(); send(go(i.value)); i.value = ""; } }, i, h("button", { type: "submit" }, action)); };
  clearInterval(screenTimer); screenTimer = setInterval(load, 2500); setTimeout(load);
  return h("section.block", {}, h("h2", {}, "Its screen"), note, line("Web address", "url", "Open", url => ({ action: "open", url })), img,
    line("Type into the page (kept out of the record)", "password", "Type", text => ({ action: "write", text })),
    h("div.row", {}, ["Enter", "Tab", "Backspace", "Escape", "PageDown", "PageUp"].map(k => btn(k, () => send({ action: "press", text: k })))));
}

// ---------- handbook ----------
function pageForm(p) {
  ask(p ? "Edit page" : "New page", [["title", "Title", { value: p?.title }], teamField(p?.team), ["body", "Text", { type: "area", rows: 14, value: p?.body, required: false }]],
    async d => { p ? await api("PUT", `pages/${p.id}`, d) : pageId = (await api("POST", "pages", d)).id; }, "Save page");
}
function handbookPage() {
  return page("shared", d => {
    const p = by(d.pages, pageId);
    if (p) return [head(p.title, btn("All pages", () => { pageId = null; draw(); }), btn("History", async () => {
      try {
        const vs = await api("GET", `pages/${p.id}/versions`);
        $("dialog").replaceChildren(h("h2", {}, "History"), ...vs.map(v => h("details", {}, h("summary", {}, `${when(v.at)} by ${v.author}`), h("p.text", {}, v.body),
          btn("Restore this version", act(async () => { await api("PUT", `pages/${p.id}`, { title: p.title, team: p.team, body: v.body }); $("dialog").close(); }, "Restored")))), btn("Close", () => $("dialog").close()));
        $("dialog").showModal();
      } catch (e) { toast(e.message); }
    }), btn("Edit", () => pageForm(p), ".main")), h("section.block", {}, h("p.text", {}, p.body || "This page is empty."))];
    return [head("Handbook", btn("Fill from your website", fromSite), uploader("Import .md, .txt or .zip", "handbook", ".md,.txt,.zip"), btn("New page", () => pageForm(), ".main")),
      h("p", {}, "What every assistant should know: prices, policies, tone. Assistants propose changes and you approve them."),
      Object.entries(Object.groupBy(d.pages, x => x.team || "Everyone")).map(([t, ps]) => h("section.block", {}, h("h2", {}, t), ps.map(x => h("div", {}, btn(x.title, () => { pageId = x.id; draw(); }, ".plain")))))];
  });
}
function fromSite() {
  const lead = S.assistants.find(a => a.active);
  if (!lead) return toast("Add an assistant first.");
  ask("Fill from your website", [["url", "Web address", { type: "url" }], ["client_id", "Client", { ids: 1, options: S.clients.map(c => [c.id, c.name]) }], ["assistant_id", "Assistant", { ids: 1, options: S.assistants.filter(a => a.active).map(a => [a.id, a.name]) }]], async d => {
    const b = await api("POST", "briefs", { title: "Fill the handbook", client_id: d.client_id, assistant_id: d.assistant_id });
    await api("POST", `briefs/${b.id}/messages`, { body: `Read ${d.url} and the pages it links to that matter. Then propose handbook pages covering what the business does, its products and prices, its policies, and its tone. Use only what the site says.` });
    briefId = b.id; tab = "desk";
  }, "Start reading");
}
function uploader(label, into, accept) {
  const pick = h("input", { type: "file", accept, hidden: true, onchange: async () => {
    const f = pick.files[0]; if (!f) return;
    try {
      const r = await fetch(`/api/files?${new URLSearchParams({ name: f.name, into })}`, { method: "POST", body: f }), d = await r.json().catch(() => ({}));
      toast(r.ok ? `Added ${d.count}` : typeof d.detail === "string" ? d.detail : "The upload failed.");
    } catch { toast("The upload failed. Check that the app is still running."); }
    draw();
  } });
  return h("span", {}, pick, btn(label, () => pick.click()));
}

// ---------- tables ----------
function tablesPage() {
  if (gridId) return page(`grids/${gridId}`, g => {
    const row = r => ask(r ? "Edit row" : "Add row", g.columns.map((k, i) => [`c${i}`, k, { value: r ? (typeof r[k] === "object" && r[k] ? JSON.stringify(r[k]) : r[k]) : "", required: false }]),
      d => api("POST", `grids/${g.id}/rows`, { row: { ...Object.fromEntries(g.columns.map((k, i) => [k, d[`c${i}`]])), ...(r && { id: r.id }) } }), "Save row");
    return [head(g.name, btn("All tables", () => { gridId = null; draw(); }), btn("Add row", () => row(), ".main")), h("section.block.scroll", {}, g.rows.length ? h("table", {}, h("thead", {}, h("tr", {}, g.columns.map(k => h("th", {}, k)), h("th", {}))),
      h("tbody", {}, g.rows.map(r => h("tr", {}, g.columns.map(k => h("td", {}, r[k] == null ? "" : typeof r[k] === "object" ? JSON.stringify(r[k]) : String(r[k]))),
        h("td", {}, h("div.row", {}, btn("Edit", () => row(r)), btn("Remove", act(() => api("DELETE", `grids/${g.id}/rows/${r.id}`), "Removed")))))))) : h("p", {}, "No rows yet."))];
  });
  return page("shared", d => [head("Tables", uploader("Import CSV", "table", ".csv"), btn("New table", () => ask("New table", [["name", "Name"], ["columns", "Columns", { hint: "Separate with commas." }], teamField()], async x => { gridId = (await api("POST", "grids", x)).id; }, "Create table"), ".main")),
    h("p", {}, "Shared records that every assistant can read and add to."),
    d.grids.length > 0 && h("section.block", {}, d.grids.map(g => h("div.row.spread", {}, btn(g.name, () => { gridId = g.id; draw(); }, ".plain"), h("span.soft", {}, `${g.rows} rows${g.team ? `, ${g.team}` : ""}`))))]);
}

// ---------- files ----------
function filesPage() {
  return page("shared", d => [head("Files", uploader("Upload a file", "files", "")), h("p", {}, "Give assistants files to read, and collect the ones they make."),
    d.files.length > 0 && h("section.block", {}, d.files.map(f => h("div.row.spread", {}, h("a", { href: `/api/files/${f.id}` }, f.name), h("div.row", {}, h("span.soft", {}, `${f.author}, ${when(f.at)}, ${Math.ceil(f.size / 1024)} KB`), btn("Remove", act(() => api("DELETE", `files/${f.id}`), "Removed"))))))]);
}

// ---------- apps ----------
function appPicker() {
  $("dialog").replaceChildren(h("h2", {}, "Connect app"), h("p", {}, "Pick one to fill in its details, or add your own."),
    h("div.row", { style: "margin:1rem 0" }, S.apps.map(a => btn(a.name, () => { $("dialog").close(); appForm(null, a); }))), h("div.row", {}, btn("Add my own", () => { $("dialog").close(); appForm(); }, ".main"), btn("Cancel", () => $("dialog").close())));
  $("dialog").showModal();
}
function appForm(k, from) {
  const v = k || from;
  ask(k ? `Edit ${k.name}` : "Connect app", [["name", "Name", { value: v?.name }], ["kind", "Type", { value: v?.kind, options: [["http", "Web API"], ["mcp", "MCP server"]] }],
    ["url", "Web address", { type: "url", value: v?.url }], ["key_env", "Environment variable holding the key", { value: v?.key_env, required: false, hint: "Set it before starting the app. Enter the variable's name, never the key." }],
    ["headers", "Extra headers", { type: "area", rows: 2, value: v?.headers, required: false, hint: "One per line, as Name: value." }],
    ["ask_first", "Ask before changing anything", { type: "checkbox", value: k ? k.ask_first : true }], ["enabled", "Connected", { type: "checkbox", value: k ? k.enabled : true }]], put("connections", k), "Save app");
}

// ---------- voice ----------
let voice = null;
function talkButton(box) {
  const Rec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!Rec) return null;
  return btn("Speak", e => {
    if (voice) return voice.stop();
    const b = e.currentTarget; voice = new Rec(); voice.lang = navigator.language;
    voice.onresult = r => { const now = $("say") || box; now.value = `${now.value} ${r.results[0][0].transcript}`.trim(); now.focus(); };
    voice.onerror = x => toast(x.error === "not-allowed" ? "Allow the microphone to speak." : "Nothing was heard.");
    voice.onend = () => { voice = null; b.textContent = "Speak"; };
    b.textContent = "Stop"; voice.start();
  });
}

refresh("first").then(() => { if (!S) door(); });
