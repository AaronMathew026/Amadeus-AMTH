// The dashboard: one read of GET /dashboard/data, redrawn every REFRESH_MS.
// It polls rather than listening on /events on purpose: an open /events
// stream counts as "the user is looking", and a dashboard left open in a tab
// shouldn't stop proactive messages from reaching the phone.
//
// The editors (core memory, the long-term memory list) are not redrawn by the
// poll: core memory only takes the server's text while you aren't editing it,
// and the memory list loads when you ask.
const REFRESH_MS = 20000;

const $ = (id) => document.getElementById(id);
const time = (iso) => (iso ? new Date(iso).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" }) : "—");
let name = "Amadeus";

// An element with `text` as its content. Everything here is text, never HTML,
// so nothing the agent wrote can inject markup into the page.
function el(tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

function button(label, className, onclick) {
  const b = el("button", label, `btn ${className}`);
  b.type = "button";
  b.onclick = onclick;
  return b;
}

async function api(path, options = {}) {
  const r = await fetch(path, { cache: "no-store", ...options });
  if (r.status === 401) {
    location.href = "/login";
    throw new Error("signed out");
  }
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `server returned ${r.status}`);
  return r.json();
}

const send = (method, path, body) => api(path, {
  method,
  headers: body === undefined ? undefined : { "Content-Type": "application/json" },
  body: body === undefined ? undefined : JSON.stringify(body),
});

// Fill a <dl> from [label, value] pairs.
function pairs(dl, rows) {
  dl.replaceChildren(...rows.flatMap(([k, v]) => {
    const row = document.createElement("div");
    row.append(el("dt", k), el("dd", String(v)));
    return row;
  }));
}

// Fill a <ul> with one entry per item, or a placeholder when there are none.
function feed(ul, items, render, empty) {
  ul.replaceChildren(...(items.length ? items.map(render) : [el("li", empty, "muted")]));
}

function entry(head, body) {
  const li = el("li");
  li.append(el("b", head), el("span", body));
  return li;
}

function render(data) {
  name = data.persona.name;
  document.title = `${name} · Dashboard`;
  $("brand-name").textContent = name.toUpperCase();

  const hb = data.heartbeat;
  const change = hb.last_change;
  pairs($("heartbeat"), [
    ["Every", `${hb.interval_minutes} min`],
    ["Next beat", time(hb.next_beat_at)],
    ["Last full run", time(hb.last_full_beat)],
    ["Pre-check before each beat", hb.triage ? "on (skips beats with nothing to do)" : "off"],
    ["Quiet hours", hb.quiet_hours],
    [`${name} may re-pace it`, hb.agent_can_adjust ? "yes" : "asks first"],
    ["Last change", change ? `${change.minutes} min by ${change.by}${change.reason ? ` — ${change.reason}` : ""}` : "—"],
    ["Pending request", hb.request ? `${hb.request.minutes} min — ${hb.request.reason}` : "none"],
  ]);
  $("last-beat").textContent = hb.last_beat
    ? `Last beat ${time(hb.last_beat.at)}: ${hb.last_beat.reply}`
    : "No beat since the server started.";

  const table = $("routines");
  table.replaceChildren();
  const head = table.createTHead().insertRow();
  for (const h of ["Routine", "When", "Last run", "Next", ""]) head.append(el("th", h));
  const body = table.createTBody();
  for (const r of hb.routines) {
    const row = body.insertRow();
    for (const v of [r.label, r.schedule, r.last_run || "—", time(r.next_run)]) row.insertCell().textContent = v;
    const run = el("button", "Run now", "btn ghost");
    run.type = "button";
    run.dataset.run = r.name;
    row.insertCell().append(run);
  }

  pairs($("today"), [
    ["Your messages", data.today.user_messages],
    ["Replies", data.today.replies],
    [`Messages ${name} started`, data.today.reached_out.length],
    ["Heartbeats", data.today.beats.length],
    ["Chat mode", data.chat_mode],
  ]);
  feed($("reached-out"), data.today.reached_out, (t) => entry(t.time, t.text), "Nothing yet today.");
  feed($("beats"), data.today.beats, (t) => entry(t.time, t.text), "No beats logged today.");

  // Scheduled tasks: open ones first, with a way to drop them.
  const open = data.followups.filter((f) => f.status === "open");
  const closed = data.followups.filter((f) => f.status !== "open").slice(-5).reverse();
  $("followups-note").textContent = hb.next_followup
    ? `Next one due ${time(hb.next_followup)}; the heartbeat wakes for it.`
    : "Nothing scheduled. The agent books tasks here when something needs doing later.";
  feed($("followups"), [...open, ...closed], (f) => {
    const state = f.status === "open" ? (f.every ? `every ${f.every} min` : "waiting") : f.status;
    const note = f.status === "open" ? f.last : f.outcome;
    const li = entry(time(f.due), `${f.what} · ${state}${note ? ` — ${note}` : ""}`);
    if (f.status !== "open") li.classList.add("muted");
    else li.append(button("Drop", "ghost small", async (e) => {
      e.target.disabled = true;
      try { await send("DELETE", `/followups/${f.id}`); refresh(); } catch (err) { e.target.textContent = err.message; }
    }));
    return li;
  }, "Nothing scheduled.");

  feed($("approvals"), data.approvals, (a) => {
    const li = entry("Command", `${a.command} — ${a.reason}`);
    for (const [label, approve] of [["Approve", true], ["Deny", false]]) {
      li.append(button(label, approve ? "primary small" : "ghost small", async (e) => {
        e.target.disabled = true;
        try { await send("POST", `/approvals/${a.id}`, { approve }); refresh(); } catch (err) { e.target.textContent = err.message; }
      }));
    }
    return li;
  }, "No commands waiting for approval.");

  const fb = data.feedback;
  $("feedback-counts").textContent = `▲ ${fb.up} · ▼ ${fb.down}`;
  feed($("feedback"), fb.recent, (f) => entry(
    `${f.rating === "up" ? "▲" : "▼"} ${time(f.at)}`,
    `${f.reply.slice(0, 160)}${f.note ? ` — “${f.note}”` : ""}`,
  ), "No ratings yet. Use ▲ / ▼ on a reply.");

  const consolidated = hb.consolidated || {};
  pairs($("memory"), [
    ["Long-term memories", data.memory.long_term_count],
    ["Conversation in context", `${Math.round(data.memory.short_term_chars / 1000)}k of ${Math.round(data.memory.short_term_limit / 1000)}k characters`],
    ["Last consolidation", consolidated.at ? `${time(consolidated.at)} — ${consolidated.summary}` : "not yet"],
  ]);
  showCore(data.memory.core, data.memory.core_limit);
  $("lt-count").textContent = `${data.memory.long_term_count} stored`;

  feed($("terminals"), data.terminals, (t) => {
    const state = t.running ? `running ${t.running}` : "at its prompt";
    const li = entry(t.name, `${state} · ${t.path}${t.attached ? " · you're attached" : ""}`);
    if (t.attach) li.append(el("code", t.attach, "attach"));
    return li;
  }, "No terminals open.");
  feed($("skills"), data.skills, (s) => entry(s.name, `${s.description} (${s.path})`), "No skills found.");
  pairs($("connections"), Object.entries(data.connections).map(([k, ok]) => [k, ok ? "✓ yes" : "✗ no"]));
  pairs($("persona"), [
    ["Name", name],
    ["Persona files", data.persona.missing.length ? `missing: ${data.persona.missing.join(", ")}` : "all loaded"],
    ["Workspace", data.persona.workspace],
  ]);
}

/* ---- core memory editor ---- */
const core = $("core");
const coreSave = $("core-save");
let coreServer = null, coreLimit = 0;

function showCore(text, limit) {
  coreLimit = limit;
  const editing = document.activeElement === core || (coreServer !== null && core.value !== coreServer);
  coreServer = text;
  if (!editing) core.value = text;
  syncCore();
}

function syncCore() {
  $("core-size").textContent = `${core.value.trim().length} / ${coreLimit} characters`;
  coreSave.disabled = coreServer === null || core.value.trim() === coreServer.trim();
}

core.addEventListener("input", syncCore);
coreSave.onclick = async () => {
  coreSave.disabled = true;
  const note = $("core-note");
  try {
    const result = await send("PUT", "/memory/core", { text: core.value });
    coreServer = result.core;
    core.value = result.core;
    note.textContent = "Saved. It's in the next message's context.";
    note.className = "note show ok";
  } catch (err) {
    note.textContent = err.message;
    note.className = "note show bad";
  }
  syncCore();
};

/* ---- long-term memory browser ---- */
let memories = [];

async function loadMemories() {
  $("lt-load").textContent = "Loading…";
  try {
    memories = (await api("/memory/long-term")).memories;
    renderMemories();
  } catch (err) {
    $("lt-list").replaceChildren(el("li", err.message, "muted"));
  } finally {
    $("lt-load").textContent = "Reload";
  }
}

function renderMemories() {
  const q = $("lt-filter").value.trim().toLowerCase();
  const shown = memories.filter((m) => !q || m.text.toLowerCase().includes(q));
  feed($("lt-list"), shown, memoryRow, q ? "No memory matches that." : "Nothing stored yet.");
}

function memoryRow(m) {
  const li = el("li", "", "mem");
  const text = el("span", m.text);
  const actions = el("span", "", "mem-actions");
  const edit = button("Edit", "ghost small", () => {
    const box = el("textarea");
    box.value = m.text;
    box.rows = 3;
    const save = button("Save", "primary small", async () => {
      save.disabled = true;
      try {
        Object.assign(m, await send("PUT", `/memory/long-term/${m.id}`, { text: box.value }));
        renderMemories();
      } catch (err) { save.textContent = err.message; save.disabled = false; }
    });
    const cancel = button("Cancel", "ghost small", renderMemories);
    text.replaceWith(box);
    actions.replaceChildren(save, cancel);
    box.focus();
  });
  const del = button("Delete", "ghost small", async () => {
    if (!confirm(`Forget this?\n\n${m.text}`)) return;
    del.disabled = true;
    try {
      await send("DELETE", `/memory/long-term/${m.id}`);
      memories = memories.filter((x) => x.id !== m.id);
      renderMemories();
    } catch (err) { del.textContent = err.message; del.disabled = false; }
  });
  actions.append(edit, del);
  li.append(el("b", (m.updated || m.saved || "").slice(0, 10)), text, actions);
  return li;
}

$("lt-load").onclick = loadMemories;
$("lt-filter").addEventListener("input", () => (memories.length ? renderMemories() : null));

async function refresh() {
  try {
    render(await api("/dashboard/data"));
    $("updated").textContent = `Updated ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}`;
  } catch (err) {
    $("updated").textContent = `Offline — ${err.message}`;
  }
}

// "Run now" buttons: a beat, or a routine by name.
document.addEventListener("click", async (e) => {
  const run = e.target.closest("[data-run]");
  if (!run || run.disabled) return;
  const label = run.textContent;
  run.disabled = true;
  run.textContent = "Started…";
  try {
    await send("POST", `/heartbeat/run/${encodeURIComponent(run.dataset.run)}`);
  } catch {
    run.textContent = "Failed";
  }
  // The run takes a while; the regular refresh picks up what it did.
  setTimeout(() => { run.textContent = label; run.disabled = false; refresh(); }, 3000);
});

refresh();
setInterval(() => { if (!document.hidden) refresh(); }, REFRESH_MS);
