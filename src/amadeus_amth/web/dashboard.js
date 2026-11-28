// The dashboard: one read of GET /dashboard/data, redrawn every REFRESH_MS.
// It polls rather than listening on /events on purpose: an open /events
// stream counts as "the user is looking", and a dashboard left open in a tab
// shouldn't stop proactive messages from reaching the phone.
const REFRESH_MS = 20000;

const $ = (id) => document.getElementById(id);
const time = (iso) => (iso ? new Date(iso).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" }) : "—");

// An element with `text` as its content. Everything here is text, never HTML,
// so nothing the agent wrote can inject markup into the page.
function el(tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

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
  const hb = data.heartbeat;
  const change = hb.last_change;
  pairs($("heartbeat"), [
    ["Every", `${hb.interval_minutes} min`],
    ["Next beat", time(hb.next_beat_at)],
    ["Amadeus may re-pace it", hb.agent_can_adjust ? "yes" : "asks first"],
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
    ["Messages Amadeus started", data.today.reached_out.length],
    ["Heartbeats", data.today.beats.length],
    ["Chat mode", data.chat_mode],
  ]);
  feed($("reached-out"), data.today.reached_out, (t) => entry(t.time, t.text), "Nothing yet today.");
  feed($("beats"), data.today.beats, (t) => entry(t.time, t.text), "No beats logged today.");

  const consolidated = hb.consolidated || {};
  pairs($("memory"), [
    ["Long-term memories", data.memory.long_term_count],
    ["Last consolidation", consolidated.at ? `${time(consolidated.at)} — ${consolidated.summary}` : "not yet"],
  ]);
  $("core").textContent = data.memory.core || "(empty: filled in by the first consolidation)";
  $("core-size").textContent = `${data.memory.core.length} / ${data.memory.core_limit} characters`;

  feed($("terminals"), data.terminals, (t) => {
    const state = t.running ? `running ${t.running}` : "at its prompt";
    const li = entry(t.name, `${state} · ${t.path}${t.attached ? " · you're attached" : ""}`);
    if (t.attach) li.append(el("code", t.attach, "attach"));
    return li;
  }, "No terminals open.");
  feed($("skills"), data.skills, (s) => entry(s.name, `${s.description} (${s.path})`), "No skills found.");
  pairs($("connections"), Object.entries(data.connections).map(([k, ok]) => [k, ok ? "✓ yes" : "✗ no"]));
}

async function refresh() {
  try {
    const r = await fetch("/dashboard/data", { cache: "no-store" });
    if (!r.ok) throw new Error(`server returned ${r.status}`);
    render(await r.json());
    $("updated").textContent = `Updated ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}`;
  } catch (err) {
    $("updated").textContent = `Offline — ${err.message}`;
  }
}

// "Run now" buttons: a beat, or a routine by name.
document.addEventListener("click", async (e) => {
  const button = e.target.closest("[data-run]");
  if (!button || button.disabled) return;
  const label = button.textContent;
  button.disabled = true;
  button.textContent = "Started…";
  try {
    const r = await fetch(`/heartbeat/run/${encodeURIComponent(button.dataset.run)}`, { method: "POST" });
    if (!r.ok) throw new Error(r.status);
  } catch {
    button.textContent = "Failed";
  }
  // The run takes a while; the regular refresh picks up what it did.
  setTimeout(() => { button.textContent = label; button.disabled = false; refresh(); }, 3000);
});

refresh();
setInterval(() => { if (!document.hidden) refresh(); }, REFRESH_MS);
