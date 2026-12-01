const log = document.getElementById("log");
const form = document.getElementById("form");
const msg = document.getElementById("msg");
const send = document.getElementById("send");
const statusEl = document.getElementById("status");
const statusText = document.getElementById("status-text");

const stopBtn = document.getElementById("stop");

// On touch keyboards Enter inserts a newline and the send button submits.
const touch = matchMedia("(hover: none)").matches;
let busy = false;
// The /chat/stream exchange in flight, for the stop button.
let currentExchange = null;
// The persona's name, from IDENTITY.md via /settings: the turn labels, the
// title and the placeholder all follow it.
let botName = "AMADEUS";
const displayName = () => settings?.persona?.name || "Amadeus";
// The day shown while browsing history (null = today). Today's turns wait in
// todayStash meanwhile, so a reply or a proactive message landing while you
// read an old day goes where it belongs.
let viewingDay = null;
const todayStash = document.createDocumentFragment();
const logTarget = () => (viewingDay ? todayStash : log);

const scrollDown = () => log.scrollTo({ top: log.scrollHeight });
// False once the reader has scrolled up to read; a growing reply then stops
// dragging the view down with it.
const atBottom = () => log.scrollHeight - log.scrollTop - log.clientHeight < 80;
const clock = () => new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

// ---- markdown ----
// A small renderer for what replies actually use. Inline text is escaped
// before any rule runs and block rules escape what they emit, so the only
// tags that reach the DOM are the ones built here.
const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
const esc = (s) => s.replace(/[&<>"']/g, (c) => ESC[c]);
// URLs arrive already escaped, which is what an attribute value wants.
const safeUrl = (u, img) =>
  /^(?:https?:\/\/|mailto:|\/|\.\.?\/|#)/i.test(u) || (img && /^data:image\//i.test(u)) ? u : null;
const IMG_URL = /\.(?:gif|png|jpe?g|webp|avif|svg|bmp)(?:[?#]\S*)?$/i;
const EXT = 'target="_blank" rel="noopener noreferrer"';

const FENCE = /^ {0,3}(`{3,}|~{3,})\s*([^\s`]*)/;
const HEADING = /^ {0,3}(#{1,6})\s+(.*?)(?:\s+#+)?\s*$/;
const HR = /^ {0,3}([-*_])(?:\s*\1){2,}\s*$/;
const QUOTE = /^ {0,3}> ?/;
const LI = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
const TABLE_SEP = /^\s*\|?\s*:?-+:?\s*(?:\|\s*:?-+:?\s*)*\|?\s*$/;
const isTable = (l, next = "") => l.includes("|") && next.includes("|") && TABLE_SEP.test(next);
const MATH_OPEN = /^ {0,3}(\$\$|\\\[)/;
const isStart = (l, next) =>
  FENCE.test(l) || MATH_OPEN.test(l) || HEADING.test(l) || HR.test(l) || QUOTE.test(l) || LI.test(l) || isTable(l, next);

function emphasis(s) {
  return s
    .replace(/\*\*\*(?=\S)([\s\S]*?\S)\*\*\*/g, "<strong><em>$1</em></strong>")
    .replace(/\*\*(?=\S)([\s\S]*?\S)\*\*/g, "<strong>$1</strong>")
    .replace(/(?<![\w\\])__(?=\S)([\s\S]*?\S)__(?!\w)/g, "<strong>$1</strong>")
    .replace(/\*(?=\S)([^*\n]*?\S)\*/g, "<em>$1</em>")
    .replace(/(?<![\w\\])_(?=\S)([^_\n]*?\S)_(?!\w)/g, "<em>$1</em>")
    .replace(/~~(?=\S)([\s\S]*?\S)~~/g, "<del>$1</del>");
}

// ---- math ----
// The agent writes LaTeX: $...$ and \(...\) inline, $$...$$ and \[...\] for
// display. The renderer only emits an escaped placeholder carrying the source;
// renderMath() hands those to KaTeX once the HTML is in the DOM, so a missing
// KaTeX degrades to readable TeX instead of broken markup.
const unesc = (s) => s.replace(/&(?:amp|lt|gt|quot|#39);/g, (e) =>
  ({ "&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&#39;": "'" })[e]);
const mathHtml = (tex, display, tag = "span") => {
  const t = tex.trim(), open = display ? "$$" : "$";
  return `<${tag} class="math${display ? " display" : ""}" data-tex="${esc(t)}">${esc(open + t + open)}</${tag}>`;
};

// A display block spanning whole lines: "$$ x $$" on one line, or an opening
// "$$" line, the formula, and a closing "$$" line. Returns null if unclosed.
function displayMath(lines, i) {
  const m = lines[i].match(MATH_OPEN);
  if (!m) return null;
  const close = m[1] === "$$" ? "$$" : "\\]";
  let body = lines[i].slice(m[0].length);
  for (let j = i; ; ) {
    const at = body.indexOf(close);
    if (at >= 0) return body.slice(at + close.length).trim() ? null : { tex: body.slice(0, at), next: j + 1 };
    if (++j >= lines.length || !lines[j].trim()) return null;
    body += "\n" + lines[j];
  }
}

// Finished fragments are parked in `stash` behind \0n\0 markers, so later
// rules can't reach into a URL or a code span and mangle it.
function inline(src) {
  const stash = [];
  const put = (html) => `\u0000${stash.push(html) - 1}\u0000`;
  const restore = (t) => t.replace(/\u0000(\d+)\u0000/g, (_, i) => restore(stash[i]));
  let s = esc(src.replace(/\u0000/g, ""));

  s = s.replace(/(`+)([^`]|[^`][\s\S]*?[^`])\1(?!`)/g,
    (_, _t, code) => put(`<code>${code.replace(/^ ([\s\S]*) $/, "$1")}</code>`));
  // Before the escape rule below, which would eat the backslashes in TeX.
  s = s.replace(/\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]/g, (_, a, b) => put(mathHtml(unesc(a ?? b), true)));
  s = s.replace(/\\\(([\s\S]+?)\\\)/g, (_, t) => put(mathHtml(unesc(t), false)));
  // Pandoc's rule keeps "$5 and $10" as prose: no space inside the delimiters,
  // and the closing $ is not followed by a digit.
  s = s.replace(/(?<![\\$\w])\$(?=[^\s$])((?:\\[\s\S]|[^$\\\n])+?)(?<=\S)\$(?![\d$])/g,
    (_, t) => put(mathHtml(unesc(t), false)));
  s = s.replace(/\\([\\`*_{}\[\]()#+\-.!~|])/g, (_, c) => put(c));
  s = s.replace(/!\[([^\]]*)\]\(\s*([^\s)]+)(?:\s+&quot;([\s\S]*?)&quot;)?\s*\)/g, (m, alt, url, title) => {
    const u = safeUrl(url, true);
    return u ? put(`<img src="${u}" alt="${alt}"${title ? ` title="${title}"` : ""} loading="lazy">`) : m;
  });
  s = s.replace(/\[([^\]]+)\]\(\s*([^\s)]+)(?:\s+&quot;[\s\S]*?&quot;)?\s*\)/g, (m, text, url) => {
    const u = safeUrl(url);
    return u ? put(`<a href="${u}" ${EXT}>${emphasis(text)}</a>`) : m;
  });
  // Bare URLs, stopping before trailing punctuation. One that points at an
  // image (a GIF included) is shown inline rather than as a link.
  s = s.replace(/(?:&lt;)?\b(https?:\/\/[^\s\u0000]+?)(?:&gt;)?(?=(?:[.,;:!?)\]]|&quot;|&#39;|&gt;)*(?:\s|$|\u0000))/g,
    (_, url) => put(IMG_URL.test(url)
      ? `<a href="${url}" ${EXT}><img src="${url}" alt="" loading="lazy"></a>`
      : `<a href="${url}" ${EXT}>${url}</a>`));

  return restore(emphasis(s).replace(/\n/g, "<br>"));
}

const cells = (row) => row.trim().replace(/^\|/, "").replace(/(?<!\\)\|$/, "")
  .split(/(?<!\\)\|/).map((c) => c.trim().replace(/\\\|/g, "|"));

function dedent(lines) {
  const pad = Math.min(...lines.filter((l) => l.trim()).map((l) => l.match(/^\s*/)[0].length));
  return lines.map((l) => l.slice(pad));
}

// Index of the first line after the list that starts at lines[i].
function listEnd(lines, i) {
  const first = lines[i].match(LI), base = first[1].length, ordered = /\d/.test(first[2]);
  for (i++; i < lines.length; i++) {
    const l = lines[i];
    if (!l.trim()) {
      const next = lines[i + 1] || "";
      if (LI.test(next) || /^\s+\S/.test(next)) continue;
      return i;
    }
    if (HR.test(l)) return i;
    const m = l.match(LI);
    if (m) {
      if (m[1].length <= base + 1 && /\d/.test(m[2]) !== ordered) return i;
      continue;
    }
    if (/^\s+\S/.test(l)) continue;
    if (isStart(l, lines[i + 1]) || !lines[i - 1].trim()) return i;
    // otherwise a lazy continuation of the item above
  }
  return i;
}

function list(lines) {
  const first = lines[0].match(LI), base = first[1].length;
  const items = [];
  for (const l of lines) {
    const m = l.match(LI);
    if (m && m[1].length <= base + 1) { items.push({ text: [m[3]], rest: [] }); continue; }
    const item = items[items.length - 1];
    if (!item.rest.length && l.trim() && !isStart(l.trim())) item.text.push(l.trim());
    else item.rest.push(l);
  }
  const body = items.map(({ text, rest }) => {
    let head = text.join("\n"), cls = "";
    const task = head.match(/^\[([ xX])\]\s+/);
    if (task) {
      head = head.slice(task[0].length);
      cls = ' class="task"';
    }
    const box = task ? `<input type="checkbox" disabled${task[1] === " " ? "" : " checked"}>` : "";
    const nested = rest.some((l) => l.trim()) ? blocks(dedent(rest)) : "";
    return `<li${cls}>${box}${inline(head)}${nested}</li>`;
  }).join("");
  if (!/\d/.test(first[2])) return `<ul>${body}</ul>`;
  const start = parseInt(first[2], 10);
  return `<ol${start !== 1 ? ` start="${start}"` : ""}>${body}</ol>`;
}

function table(head, sep, rows) {
  const align = cells(sep).map((c) =>
    /^:-+:$/.test(c) ? "center" : /-:$/.test(c) ? "right" : /^:/.test(c) ? "left" : "");
  const row = (tag, r) => "<tr>" + head.map((_, i) =>
    `<${tag}${align[i] ? ` style="text-align:${align[i]}"` : ""}>${inline(r[i] || "")}</${tag}>`).join("") + "</tr>";
  return `<div class="table-wrap"><table><thead>${row("th", head)}</thead>` +
    `<tbody>${rows.map((r) => row("td", r)).join("")}</tbody></table></div>`;
}

function blocks(lines) {
  let out = "", i = 0, m;
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }

    let dm;
    if ((dm = displayMath(lines, i))) {
      out += mathHtml(dm.tex, true, "div");
      i = dm.next;
    } else if ((m = line.match(FENCE))) {
      const close = new RegExp(`^ {0,3}${m[1][0]}{${m[1].length},}\\s*$`), code = [];
      for (i++; i < lines.length && !close.test(lines[i]); i++) code.push(lines[i]);
      i++;
      out += `<div class="code"><div class="code-head"><span>${esc(m[2] || "code")}</span>` +
        `<button type="button" class="copy">Copy</button></div><pre><code>${esc(code.join("\n"))}</code></pre></div>`;
    } else if ((m = line.match(HEADING))) {
      const n = m[1].length;
      out += `<h${n}>${inline(m[2])}</h${n}>`;
      i++;
    } else if (HR.test(line)) {
      out += "<hr>";
      i++;
    } else if (QUOTE.test(line)) {
      const quoted = [];
      while (i < lines.length && QUOTE.test(lines[i])) quoted.push(lines[i++].replace(QUOTE, ""));
      out += `<blockquote>${blocks(quoted)}</blockquote>`;
    } else if (LI.test(line)) {
      const end = listEnd(lines, i);
      out += list(lines.slice(i, end));
      i = end;
    } else if (isTable(line, lines[i + 1])) {
      const sep = lines[i + 1], rows = [];
      for (i += 2; i < lines.length && lines[i].includes("|") && lines[i].trim(); i++) rows.push(cells(lines[i]));
      out += table(cells(line), sep, rows);
    } else {
      const para = [];
      while (i < lines.length && lines[i].trim() && (!para.length || !isStart(lines[i], lines[i + 1]))) {
        para.push(lines[i++].trim());
      }
      out += `<p>${inline(para.join("\n"))}</p>`;
    }
  }
  return out;
}

const markdown = (text) => blocks(text.replace(/\r\n?/g, "\n").split("\n"));

function renderMath(root) {
  if (!window.katex) return;
  for (const el of root.querySelectorAll(".math")) {
    try {
      katex.render(el.dataset.tex, el, { displayMode: el.classList.contains("display"), throwOnError: false });
    } catch {}
  }
}

// Replies are rendered; the user's own messages and errors stay verbatim.
function setBody(bubble, text, rich) {
  bubble.classList.toggle("md", rich);
  if (rich) {
    bubble.innerHTML = markdown(text);
    renderMath(bubble);
  }
  else bubble.textContent = text;
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    // Plain http on a LAN address isn't a secure context, so there is no
    // async clipboard there; fall back to the old selection trick.
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.cssText = "position:fixed;opacity:0";
    document.body.append(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand("copy"); } catch {}
    ta.remove();
    return ok;
  }
}

log.addEventListener("click", async (e) => {
  const btn = e.target.closest(".md .copy");
  if (!btn) return;
  const ok = await copyText(btn.closest(".code").querySelector("code").textContent);
  btn.textContent = ok ? "Copied" : "Copy failed";
  setTimeout(() => { btn.textContent = "Copy"; }, 1500);
});

// Images finish loading after the reply is laid out; follow them down only if
// the reader was already at the bottom.
log.addEventListener("load", (e) => {
  const img = e.target;
  if (img.tagName !== "IMG" || !img.closest(".md")) return;
  if (log.scrollHeight - log.scrollTop - log.clientHeight < img.offsetHeight + 120) scrollDown();
}, true);

// A broken image falls back to a plain link rather than an empty frame.
log.addEventListener("error", (e) => {
  const img = e.target;
  if (img.tagName !== "IMG" || !img.closest(".md")) return;
  if (img.parentElement.tagName === "A") {
    img.replaceWith(img.getAttribute("src"));
    return;
  }
  const a = document.createElement("a");
  a.href = img.src;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  a.textContent = img.alt || img.getAttribute("src");
  img.replaceWith(a);
}, true);

function syncSend() {
  send.disabled = busy || !(msg.value.trim() || attached.length);
  // While a reply is being written the send button becomes stop.
  send.hidden = busy;
  stopBtn.hidden = !busy;
}

// What went wrong, in words a person can act on.
function friendlyError(err) {
  const text = String(err?.message || err);
  if (/Failed to fetch|NetworkError|Load failed/i.test(text)) return "Couldn't reach the server. Check the connection and try again.";
  if (/\b401\b/.test(text)) return "Your session has expired. Reload the page to sign in again.";
  if (/\b5\d\d\b/.test(text)) return "The server hit an error. Try again in a moment.";
  if (/connection closed/i.test(text)) return "The connection dropped before the reply finished. It may still appear after a reload.";
  return text.replace(/^Error:\s*/, "");
}

// A fetch that sends you to sign in when the session has gone.
async function api(path, options = {}) {
  const r = await fetch(path, { cache: "no-store", ...options });
  if (r.status === 401) {
    location.href = "/login";
    throw new Error("server returned 401");
  }
  return r;
}

const postJson = (path, body) => api(path, {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

/* ---------------- file attachments ---------------- */
const attached = []; // File objects waiting to be sent with the next message
const filesEl = document.getElementById("files");
const fileInput = document.getElementById("file-input");

// Thumbnails of attached images, released whenever the chips are redrawn.
let thumbUrls = [];

function renderFiles() {
  filesEl.textContent = "";
  thumbUrls.forEach((u) => URL.revokeObjectURL(u));
  thumbUrls = [];
  attached.forEach((f, i) => {
    const chip = document.createElement("div");
    chip.className = "file";
    if (f.type?.startsWith("image/")) {
      const img = document.createElement("img");
      img.alt = "";
      img.src = URL.createObjectURL(f);
      thumbUrls.push(img.src);
      chip.append(img);
    }
    const name = document.createElement("span");
    name.textContent = f.name;
    const x = document.createElement("button");
    x.type = "button";
    x.textContent = "×";
    x.setAttribute("aria-label", `Remove ${f.name}`);
    x.onclick = () => { attached.splice(i, 1); renderFiles(); };
    chip.append(name, x);
    filesEl.append(chip);
  });
  syncSend();
}

function addFiles(list) {
  attached.push(...list);
  renderFiles();
}

document.getElementById("attach").onclick = () => fileInput.click();
fileInput.onchange = () => { addFiles(fileInput.files); fileInput.value = ""; };

let dragDepth = 0;
addEventListener("dragenter", (e) => {
  if (!e.dataTransfer?.types.includes("Files")) return;
  dragDepth++;
  document.body.classList.add("dragging");
});
addEventListener("dragleave", () => {
  if (--dragDepth <= 0) { dragDepth = 0; document.body.classList.remove("dragging"); }
});
addEventListener("dragover", (e) => e.preventDefault());
addEventListener("drop", (e) => {
  e.preventDefault();
  dragDepth = 0;
  document.body.classList.remove("dragging");
  if (e.dataTransfer?.files.length) addFiles(e.dataTransfer.files);
});

// Pasting an image (a screenshot, an image copied from a page) attaches it
// like a dropped file. Clipboard images all arrive as "image.png", so each
// gets a name of its own; the server prefixes a timestamp too, but two
// pastes in one message would otherwise show as the same chip.
const PASTE_TYPES = { "image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif" };
let pasteCount = 0;
addEventListener("paste", (e) => {
  // The quick-link form and the settings fields take their paste as text.
  if (e.target.closest?.(".panel, .quick-links")) return;
  const files = [...(e.clipboardData?.files || [])];
  // Spreadsheets and word processors put a picture of the selection next to
  // its text; that paste means the text. A copied image or screenshot has no
  // text/plain at all.
  if (!files.length || e.clipboardData.getData("text/plain").trim()) return;
  e.preventDefault();
  const stamp = new Date().toISOString().slice(0, 19).replace(/[-:]/g, "").replace("T", "-");
  addFiles(files.map((f) => {
    const ext = PASTE_TYPES[f.type];
    if (!ext || (f.name && f.name !== "image.png")) return f;
    return new File([f], `pasted-${stamp}-${++pasteCount}.${ext}`, { type: f.type });
  }));
  if (!touch) msg.focus();
});

// Uploads each file, returning the server-side names to send with the message.
async function uploadAll(files) {
  const names = [];
  for (const f of files) {
    const r = await api(`/upload?filename=${encodeURIComponent(f.name)}`, { method: "POST", body: f });
    if (!r.ok) throw new Error(`${f.name}: ${(await r.json().catch(() => ({}))).detail || r.status}`);
    names.push((await r.json()).name);
  }
  return names;
}

function autoGrow() {
  msg.style.height = "auto";
  msg.style.height = Math.min(msg.scrollHeight, 160) + "px";
}


let turnCount = 0;
const tMsgs = document.getElementById("t-msgs");
const tLast = document.getElementById("t-last");
const tVoice = document.getElementById("t-voice");

// A reply that has no text yet: the typing dots, plus what is running when
// the model is busy with tools.
function showPending(bubble, activity = "") {
  bubble.classList.remove("md");
  bubble.innerHTML = '<span class="typing" aria-label="Amadeus is typing"><i></i><i></i><i></i></span>';
  if (activity) {
    const span = document.createElement("span");
    span.className = "activity";
    span.textContent = activity;
    bubble.append(span);
  }
}

// One message as an element. `proactive` marks a message Amadeus sent
// without being asked.
function buildTurn(role, text, time = clock(), proactive = false) {
  const turn = document.createElement("div");
  turn.className = `turn ${role}${proactive ? " proactive" : ""}`;
  turn.innerHTML = '<div class="tag"><b></b><time></time></div><div class="bubble"></div>';
  turn.querySelector("b").textContent = role === "bot" ? botName : "YOU";
  turn.querySelector("time").textContent = time;
  if (proactive) {
    const mark = document.createElement("span");
    mark.className = "reached";
    mark.textContent = "REACHED OUT";
    turn.querySelector("time").after(mark);
  }
  const bubble = turn.querySelector(".bubble");
  if (text === null) {
    showPending(bubble);
  } else {
    setBody(bubble, text, role === "bot");
    turn.dataset.text = text;
  }
  return turn;
}

// Returns the bubble so a pending turn can be filled in once the reply lands.
function addTurn(role, text, time = clock(), proactive = false) {
  document.body.classList.add("started");
  const turn = buildTurn(role, text, time, proactive);
  logTarget().append(turn);
  syncActions();
  tMsgs.textContent = ++turnCount;
  if (!viewingDay) scrollDown();
  return turn.querySelector(".bubble");
}

function buildInterim(text, time = clock()) {
  const turn = document.createElement("div");
  turn.className = "turn interim";
  turn.title = `${time} · interim, not kept in memory`;
  turn.innerHTML = '<div class="bubble"></div>';
  setBody(turn.querySelector(".bubble"), text, true);
  return turn;
}

// What Amadeus wrote mid-reply before going back to its tools ("let me
// check"): a small message that stays in the chat. `before` is the reply
// still being written, so it lands above it; from history it is appended in
// order. It isn't counted as a message and can't be replayed.
function addInterim(text, time = clock(), before = null) {
  document.body.classList.add("started");
  const turn = buildInterim(text, time);
  if (before) before.before(turn);
  else logTarget().append(turn);
}

/* ---- tool cards: what the agent ran, and what came back ---- */
// One card per round of tool calls, above the reply, collapsed by default.
// Live only: the chat log keeps the conversation, not the tool traffic.
function addToolRun(calls, beforeTurn, cards) {
  const run = document.createElement("div");
  run.className = "turn toolrun";
  for (const call of calls) {
    const card = document.createElement("details");
    card.className = "tool-card running";
    card.innerHTML = '<summary><span class="tool-name"></span><span class="tool-state">running…</span></summary>' +
      '<div class="tool-io"><small>ARGUMENTS</small><pre class="tool-args"></pre><small>RESULT</small><pre class="tool-result">…</pre></div>';
    card.querySelector(".tool-name").textContent = call.name;
    card.querySelector(".tool-args").textContent = call.args;
    run.append(card);
    cards.set(call.id, card);
  }
  beforeTurn.before(run);
}

function fillToolResult(event, cards) {
  const card = cards.get(event.id);
  if (!card) return;
  card.classList.remove("running");
  card.classList.toggle("failed", !event.ok);
  card.querySelector(".tool-state").textContent = event.ok ? "done" : "failed";
  card.querySelector(".tool-result").textContent = event.result;
}

/* ---- answers the agent asked for: options and approvals ---- */
// Buttons under a reply that asked the user to pick (ask_user). A tap sends
// the pick as the next message.
function showOptions(turn, options) {
  turn.querySelector(".options")?.remove();
  if (!options?.length) return;
  const row = document.createElement("div");
  row.className = "options";
  for (const option of options) {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "chip";
    b.textContent = option;
    b.onclick = () => sendText(option);
    row.append(b);
  }
  turn.append(row);
}

// A risky command waiting for the user's OK (approvals.py): Approve, Approve
// all or Deny, then tell the agent which, as a message. "Approve all" clears
// every open card and stops the asking for a while (approvals.APPROVAL_TTL);
// the Auto mode in Settings stops it for good.
function showApproval(turn, event) {
  const card = document.createElement("div");
  card.className = "approval";
  card.dataset.id = event.id;
  card.innerHTML = '<p><b>Needs your OK:</b> <span class="why"></span></p><pre></pre>' +
    '<div class="row"><button type="button" class="btn primary">Approve</button>' +
    '<button type="button" class="btn ghost" title="Approve this and anything else risky for the next 15 minutes">Approve all</button>' +
    '<button type="button" class="btn ghost">Deny</button><span class="note show"></span></div>';
  card.querySelector(".why").textContent = `this command ${event.reason}.`;
  card.querySelector("pre").textContent = event.command;
  const [approve, all, deny] = card.querySelectorAll("button");
  const status = card.querySelector(".note");
  const lock = (on) => { approve.disabled = all.disabled = deny.disabled = on; };
  const decide = async (ok) => {
    lock(true);
    try {
      const r = await postJson(`/approvals/${event.id}`, { approve: ok });
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || `server returned ${r.status}`);
      settle(card, ok ? "Approved." : "Denied.", ok);
      sendText(ok ? `Approved, go ahead and run it: ${event.command}` : `Denied, don't run that: ${event.command}`);
    } catch (err) {
      status.textContent = friendlyError(err);
      lock(false);
    }
  };
  approve.onclick = () => decide(true);
  deny.onclick = () => decide(false);
  all.onclick = async () => {
    lock(true);
    try {
      const r = await api("/approvals/all", { method: "POST" });
      if (!r.ok) throw new Error(`server returned ${r.status}`);
      const { approved, until } = await r.json();
      const ids = new Set(approved.map((a) => a.id));
      for (const other of log.querySelectorAll(".approval:not(.approved):not(.denied)")) {
        if (other === card || ids.has(other.dataset.id)) settle(other, "Approved (all).", true);
      }
      const commands = approved.length ? approved.map((a) => a.command) : [event.command];
      const grace = until ? ` You don't need to ask again until ${hhmm(until)}.` : "";
      sendText(`Approved all, go ahead and run ${commands.length > 1 ? "them" : "it"}:\n${commands.join("\n")}${grace}`);
      settingsRequest("/settings").catch(() => {});
    } catch (err) {
      status.textContent = friendlyError(err);
      lock(false);
    }
  };
  turn.append(card);
}

function settle(card, text, ok) {
  card.querySelectorAll("button").forEach((b) => { b.disabled = true; });
  card.querySelector(".note").textContent = text;
  card.classList.add(ok ? "approved" : "denied");
}

// Only the newest few replies can be replayed; the server keeps just that many clips.
const REPLAY_LIMIT = 5;

function tagButton(turn, cls, label, title) {
  const b = document.createElement("button");
  b.type = "button";
  b.className = `act ${cls}`;
  b.title = title;
  b.setAttribute("aria-label", title);
  b.textContent = label;
  turn.querySelector(".tag").append(b);
  return b;
}

// The buttons on replies: replay voice on the newest few, 👍 / 👎 on every
// reply, and regenerate on the last one if it answers a message of yours.
function syncActions() {
  if (viewingDay) return;
  const replies = [...log.querySelectorAll(".turn.bot[data-text]:not(.error)")];
  const replayable = replies.slice(-REPLAY_LIMIT);
  const turns = [...log.querySelectorAll(".turn.bot, .turn.user")];
  const last = turns[turns.length - 1];
  for (const turn of log.querySelectorAll(".turn.bot")) {
    const btn = turn.querySelector(".replay");
    if (replayable.includes(turn)) btn || tagButton(turn, "replay", "▶ REPLAY", "Replay voice");
    else btn?.remove();

    const ratable = turn.dataset.text && !turn.classList.contains("error") && !turn.classList.contains("proactive");
    if (ratable && !turn.querySelector(".rate")) {
      tagButton(turn, "rate up", "▲", "Good reply");
      tagButton(turn, "rate down", "▼", "Bad reply");
    }
    const regen = turn.querySelector(".regen");
    const canRegen = turn === last && ratable && previousUserTurn(turn);
    if (canRegen && !regen) tagButton(turn, "regen", "↻", "Answer again");
    else if (!canRegen) regen?.remove();
  }
}

function previousUserTurn(turn) {
  for (let el = turn.previousElementSibling; el; el = el.previousElementSibling) {
    if (el.classList.contains("user")) return el;
    if (el.classList.contains("bot")) return null;
  }
  return null;
}

// The message a user turn sent, without the attachment lines.
const sentText = (turn) => (turn.dataset.text || "").split("\n📎 ")[0];

log.addEventListener("click", async (e) => {
  const rate = e.target.closest(".rate");
  if (rate) return rateReply(rate);
  const regen = e.target.closest(".regen");
  if (regen && !busy) return regenerate(regen.closest(".turn"));
});

async function rateReply(btn) {
  const turn = btn.closest(".turn");
  const rating = btn.classList.contains("up") ? "up" : "down";
  turn.querySelectorAll(".rate").forEach((b) => b.classList.toggle("on", b === btn));
  const user = previousUserTurn(turn);
  const base = { rating, text: turn.dataset.text, prompt: user ? sentText(user) : "" };
  const send = (note = "") => postJson("/feedback", { ...base, note }).catch(() => {});
  if (rating === "up") return send();
  // A thumbs down asks, once, what was off. Enter sends it; leaving it sends the rating alone.
  if (turn.querySelector(".rate-note")) return;
  const input = document.createElement("input");
  input.className = "rate-note";
  input.placeholder = "What was off? (optional · Enter to send)";
  let sent = false;
  const finish = (note) => {
    if (sent) return;
    sent = true;
    send(note);
    input.replaceWith(Object.assign(document.createElement("span"), { className: "rate-thanks", textContent: "Thanks, noted." }));
  };
  input.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter") finish(input.value.trim());
    if (ev.key === "Escape") finish("");
  });
  input.addEventListener("blur", () => finish(input.value.trim()));
  turn.append(input);
  input.focus();
}

log.addEventListener("click", async (e) => {
  const btn = e.target.closest(".replay");
  if (!btn || btn.disabled) return;
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = "… LOADING";
  try {
    const r = await postJson("/voice/replay", { text: btn.closest(".turn").dataset.text });
    const { audio } = await r.json();
    if (!audio) throw new Error("no audio");
    voicePlayer.src = `${audio}?t=${Date.now()}`;
    await voicePlayer.play();
  } catch {
    btn.textContent = "✕ FAILED";
    await new Promise((res) => setTimeout(res, 1500));
  } finally {
    btn.textContent = label;
    btn.disabled = false;
  }
});

function fill(bubble, text, isError) {
  setBody(bubble, text, !isError);
  const turn = bubble.closest(".turn");
  if (!isError) turn.dataset.text = text;
  if (isError) {
    turn.classList.add("error");
    turn.querySelector("b").textContent = "ERROR";
  }
  syncActions();
  turn.querySelector("time").textContent = clock();
}

// The JSON carried by one Server-Sent Event block ("data: {...}" lines), or
// null for a block with no data, such as a keep-alive comment.
function sseData(block) {
  const data = block.split("\n").filter((l) => l.startsWith("data:")).map((l) => l.slice(5).trimStart()).join("\n");
  return data ? JSON.parse(data) : null;
}

// The events of a Server-Sent Events response, parsed as they arrive.
// EventSource can't POST, so /chat/stream is read by hand.
async function* sseEvents(response) {
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffered = "";
  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffered += value;
      const blocks = buffered.split("\n\n");
      buffered = blocks.pop();
      for (const block of blocks) {
        const event = sseData(block);
        if (event) yield event;
      }
    }
  } finally {
    reader.cancel().catch(() => {});
  }
}

// Shows the reply in `bubble` while /chat/stream writes it, and resolves with
// the finished one: the same {response, audio} /chat returns, which the
// caller renders over the draft. The draft is repainted at most once a frame,
// since every paint re-renders its markdown from the top.
async function streamReply(response, bubble) {
  let draft = "", activity = "", frame = 0;
  const turn = bubble.closest(".turn");
  const cards = new Map();
  const paint = () => {
    frame = 0;
    const following = atBottom();
    if (draft) setBody(bubble, draft, true);
    else showPending(bubble, activity);
    if (following) scrollDown();
  };
  try {
    for await (const event of sseEvents(response)) {
      if (event.type === "done") return event;
      if (event.type === "stopped") return { stopped: true, response: draft };
      if (event.type === "error") throw new Error(event.message);
      if (event.type === "start") currentExchange = event.id;
      else if (event.type === "delta") draft += event.text;
      else if (event.type === "replace") draft = event.text;
      else if (event.type === "status") activity = event.text;
      else if (event.type === "note") {
        const following = atBottom();
        addInterim(event.text, clock(), turn);
        draft = "";
        if (following) scrollDown();
      }
      else if (event.type === "tools") {
        // That turn's text was not the reply; the model is working instead.
        draft = "";
        activity = `running ${[...new Set(event.names)].join(", ")}`;
        if (event.calls) addToolRun(event.calls, turn, cards);
      }
      else if (event.type === "tool_result") fillToolResult(event, cards);
      else if (event.type === "approval") showApproval(turn, event);
      if (draft) activity = "";
      frame ||= requestAnimationFrame(paint);
    }
  } finally {
    cancelAnimationFrame(frame);
  }
  throw new Error("the connection closed before the reply was finished");
}

function setStatus(online) {
  statusEl.className = "status " + (online ? "online" : "offline");
  statusText.textContent = online ? "Online" : "Offline";
}

async function ping() {
  try {
    setStatus((await fetch("/health", { cache: "no-store" })).ok);
  } catch {
    setStatus(false);
  }
}

// Replays today's conversation from the server's daily chat log.
async function loadHistory() {
  try {
    const r = await api("/history");
    if (!r.ok) return;
    const turns = (await r.json()).turns;
    for (const t of turns) {
      if (t.interim) addInterim(t.text, t.time);
      else addTurn(t.role, t.text, t.time, t.proactive);
    }
    // A question still waiting for its answer gets its buttons back.
    const last = turns[turns.length - 1];
    const lastBot = [...log.querySelectorAll(".turn.bot")].pop();
    if (last?.options?.length && lastBot) showOptions(lastBot, last.options);
  } catch {
    // Offline: start with an empty log; ping() shows the status.
  }
}

// Fire and forget: the face follows a message, it never holds it up.
// Skipped when the face is switched off, so no beam call is spent on it.
function react(text) {
  if (document.body.classList.contains("no-lights")) return;
  postJson("/emotion", { text })
    .then((e) => e.json()).then((d) => window.Lights?.set(d.emotion)).catch(() => {});
}

/* ---------------- messages Amadeus starts ----------------
   GET /events carries what the server says unprompted. It is held open only
   while the page is visible: with no page listening, the server pushes a
   proactive message to the phone instead, so a tab left in the background
   doesn't swallow it. Coming back, catchUp() shows what arrived meanwhile. */
let events = null;

function showProactive(text, time) {
  addTurn("bot", text, time, true);
  react(text);
}

function openEvents() {
  if (events) return;
  events = new EventSource("/events");
  events.onmessage = (e) => {
    const event = JSON.parse(e.data);
    if (event.type === "message") showProactive(event.text, event.time);
    // The agent re-paced its heartbeat, or a beat finished: refresh the readouts.
    else settingsRequest("/settings").catch(() => {});
  };
}

function closeEvents() {
  events?.close();
  events = null;
}

async function catchUp() {
  try {
    const r = await api("/history");
    if (!r.ok) return;
    const shown = new Set([...log.querySelectorAll(".turn.proactive"), ...todayStash.querySelectorAll(".turn.proactive")]
      .map((t) => t.dataset.text));
    for (const t of (await r.json()).turns) {
      if (t.proactive && !shown.has(t.text)) showProactive(t.text, t.time);
    }
  } catch {
    // Offline: ping() shows the status.
  }
}

// One exchange with the server, streamed into a new reply bubble. With
// `regenerate` the user's message is already on screen (and in the log), and
// the old reply has just been taken away.
async function exchange(text, toUpload = [], { regenerate = false } = {}) {
  if (viewingDay) showToday();
  document.querySelectorAll(".options").forEach((el) => el.remove());
  busy = true;
  const t0 = performance.now();
  syncSend();
  document.body.classList.add("thinking");
  if (!regenerate) addTurn("user", text + toUpload.map((f) => `\n📎 ${f.name}`).join(""));
  const pending = addTurn("bot", null);
  const turn = pending.closest(".turn");

  try {
    const files = await uploadAll(toUpload);
    const r = await api("/chat/stream", {
      method: "POST",
      // Without this the server answers in the NDJSON an older app.js expects.
      headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
      body: JSON.stringify({ message: text, files, speak: voiceEnabled.checked, regenerate }),
    });
    if (!r.ok) throw new Error(`server returned ${r.status}`);
    const result = await streamReply(r, pending);
    const following = atBottom();
    if (result.stopped) {
      fill(pending, result.response ? `${result.response}\n\n*(stopped)*` : "*(stopped)*");
      turn.classList.add("stopped");
    } else {
      fill(pending, result.response);
      showOptions(turn, result.options);
      playVoice(result.audio);
      react(result.response);
    }
    if (following) scrollDown();
    tLast.textContent = Math.round(performance.now() - t0) + " ms";
    setStatus(true);
  } catch (err) {
    fill(pending, friendlyError(err), true);
    scrollDown();
    ping();
  } finally {
    busy = false;
    currentExchange = null;
    syncSend();
    syncActions();
    document.body.classList.remove("thinking");
    if (!touch && !document.body.matches(".settings-open, .history-open")) msg.focus();
  }
}

// Send `text` as if typed: option buttons, approvals, starter chips.
function sendText(text) {
  if (busy) return;
  exchange(text);
}

// Answer the last message again: the old reply (and the tool cards and
// interim notes in front of it) goes, and a fresh one is written.
function regenerate(botTurn) {
  const user = previousUserTurn(botTurn);
  if (!user) return;
  for (let el = user.nextElementSibling; el; ) {
    const next = el.nextElementSibling;
    el.remove();
    el = next;
  }
  exchange(sentText(user), [], { regenerate: true });
}

form.onsubmit = async (e) => {
  e.preventDefault();
  const typed = msg.value.trim();
  if ((!typed && !attached.length) || busy) return;
  const text = typed || "(see attached files)";
  const toUpload = attached.splice(0);
  msg.value = "";
  autoGrow();
  renderFiles();
  exchange(text, toUpload);
};

stopBtn.onclick = async () => {
  if (!currentExchange) return;
  stopBtn.disabled = true;
  try {
    await api(`/chat/${currentExchange}/cancel`, { method: "POST" });
  } catch {
    // The stream ends on its own; nothing to undo.
  } finally {
    stopBtn.disabled = false;
  }
};

msg.addEventListener("input", () => { autoGrow(); syncSend(); });
msg.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing && !touch) {
    e.preventDefault();
    form.requestSubmit();
  }
});

document.querySelectorAll(".empty .chip").forEach((chip) => {
  chip.onclick = () => sendText(chip.textContent);
});

/* ---------------- history drawer ----------------
   Every day the chat log has, and a search across all of them. Opening a day
   shows it read-only in place of today; "Back to today" (or sending a
   message) brings today back exactly as it was. */
const historyPanel = document.getElementById("history-panel");
const historyBtn = document.getElementById("history-btn");
const historyQ = document.getElementById("history-q");
const historyResults = document.getElementById("history-results");
const historyDays = document.getElementById("history-days");
const dayLabel = (day) => new Date(`${day}T12:00:00`)
  .toLocaleDateString([], { weekday: "short", day: "numeric", month: "short", year: "numeric" });
const mutedItem = (text) => Object.assign(document.createElement("li"), { className: "muted", textContent: text });

function historyItem(head, body, onclick) {
  const li = document.createElement("li");
  const b = document.createElement("button");
  b.type = "button";
  b.innerHTML = "<b></b><span></span>";
  b.querySelector("b").textContent = head;
  b.querySelector("span").textContent = body;
  b.onclick = onclick;
  li.append(b);
  return li;
}

async function loadDays() {
  try {
    const { days } = await (await api("/history/days")).json();
    historyDays.replaceChildren(...(days.length
      ? days.map((d) => historyItem(dayLabel(d), d, () => viewDay(d)))
      : [mutedItem("No conversations yet.")]));
  } catch (err) {
    historyDays.replaceChildren(mutedItem(friendlyError(err)));
  }
}

let searchTimer = 0;
historyQ.addEventListener("input", () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(async () => {
    const q = historyQ.value.trim();
    historyResults.hidden = q.length < 2;
    if (q.length < 2) return;
    try {
      const { results } = await (await api(`/history/search?q=${encodeURIComponent(q)}`)).json();
      historyResults.replaceChildren(...(results.length
        ? results.map((h) => historyItem(
            `${dayLabel(h.day)} · ${h.time} · ${h.role === "user" ? "you" : botName.toLowerCase()}`,
            h.snippet, () => viewDay(h.day, q)))
        : [mutedItem("Nothing found.")]));
    } catch (err) {
      historyResults.replaceChildren(mutedItem(friendlyError(err)));
    }
  }, 250);
});

// Today as the server's log names it (the browser's date; close enough for
// "is this the day already on screen").
const isToday = (day) => day === new Date().toLocaleDateString("en-CA");

async function viewDay(day, highlight = "") {
  closeDrawer(historyPanel);
  if (isToday(day)) return showToday();
  let turns;
  try {
    const r = await api(`/history?day=${day}`);
    if (!r.ok) throw new Error(`server returned ${r.status}`);
    turns = (await r.json()).turns;
  } catch (err) {
    return alert(friendlyError(err));
  }
  if (!viewingDay) todayStash.append(...log.childNodes);
  viewingDay = day;
  document.body.classList.add("viewing-past");
  const banner = document.createElement("div");
  banner.className = "past-banner";
  banner.innerHTML = '<span></span><button type="button" class="btn ghost">Back to today</button>';
  banner.querySelector("span").textContent = `${dayLabel(day)} · read-only`;
  banner.querySelector("button").onclick = showToday;
  const nodes = turns.map((t) => (t.interim ? buildInterim(t.text, t.time) : buildTurn(t.role, t.text, t.time, t.proactive)));
  log.replaceChildren(banner, ...nodes);
  log.scrollTo({ top: 0 });
  if (highlight) {
    const hit = nodes.find((n) => (n.dataset.text || "").toLowerCase().includes(highlight.toLowerCase()));
    if (hit) {
      hit.classList.add("flash");
      hit.scrollIntoView({ block: "center" });
    }
  }
}

function showToday() {
  if (!viewingDay) return;
  viewingDay = null;
  document.body.classList.remove("viewing-past");
  log.replaceChildren(...todayStash.childNodes);
  syncActions();
  scrollDown();
}

/* ---------------- settings drawer ---------------- */
const panel = document.getElementById("panel");
const scrim = document.getElementById("scrim");
const settingsBtn = document.getElementById("settings-btn");
const panelClose = document.getElementById("panel-close");
const iterRange = document.getElementById("iter-range");
const iterNum = document.getElementById("iter-num");
const saveIter = document.getElementById("save-iter");
const iterNote = document.getElementById("iter-note");
const hkPrompt = document.getElementById("hk-prompt");
const saveHk = document.getElementById("save-hk");
const resetHk = document.getElementById("reset-hk");
const hkNote = document.getElementById("hk-note");
const voiceEnabled = document.getElementById("voice-enabled");
const voicePlayer = document.getElementById("voice-player");
const VOICE_ENABLED_KEY = "amadeus:voice-enabled";
const modeInputs = [...document.querySelectorAll('input[name="chat-mode"]')];
const modePill = document.getElementById("mode-pill");
const modeNote = document.getElementById("mode-note");
const tMode = document.getElementById("t-mode");
const hbNum = document.getElementById("hb-num");
const saveHb = document.getElementById("save-hb");
const hbAgent = document.getElementById("hb-agent");
const hbNext = document.getElementById("hb-next");
const hbChange = document.getElementById("hb-change");
const hbRequest = document.getElementById("hb-request");
const hbRequestText = document.getElementById("hb-request-text");
const hbNote = document.getElementById("hb-note");
const tBeat = document.getElementById("t-beat");
const apprInputs = [...document.querySelectorAll('input[name="approval-mode"]')];
const apprNote = document.getElementById("appr-note");
const allowAll = document.getElementById("allow-all");
const allowAllText = document.getElementById("allow-all-text");
const hhmm = (iso) => new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

// Last state the server confirmed. Every field compares against this to decide
// whether it is dirty, so Save only lights up when there is a real change.
let settings = null;

function note(el, text, kind) {
  el.textContent = text;
  el.className = "note show " + (kind || "");
  if (kind === "ok") {
    clearTimeout(el._t);
    el._t = setTimeout(() => el.classList.remove("show"), 2600);
  }
}

// A number input's value if it is a whole number within its min/max, else null.
function boundedValue(input) {
  const n = parseInt(input.value, 10);
  if (!Number.isFinite(n)) return null;
  const lo = parseInt(input.min, 10), hi = parseInt(input.max, 10);
  return n < lo || n > hi ? null : n;
}
const iterValue = () => boundedValue(iterNum);
const hbValue = () => boundedValue(hbNum);

function syncPanel() {
  const n = iterValue();
  saveIter.disabled = n === null || !settings || n === settings.max_iterations;
  const beat = hbValue();
  saveHb.disabled = beat === null || !settings || beat === settings.heartbeat.interval_minutes;
  const prompt = hkPrompt.value.trim();
  saveHk.disabled = !prompt || !settings || prompt === settings.housekeeping_prompt;
  // Nothing to reset to when the prompt on the server is already the default.
  resetHk.disabled = !settings || settings.housekeeping_prompt_is_default;
}

// The persona's name everywhere the page shows one.
function applyName(name) {
  if (!name) return;
  botName = name.toUpperCase();
  document.title = name;
  document.getElementById("brand-name").textContent = botName;
  document.getElementById("empty-title").textContent = `${name} online`;
  msg.placeholder = `Message ${name}…`;
  for (const b of document.querySelectorAll(".turn.bot:not(.error) .tag b")) b.textContent = botName;
}

// Sidebar links from local extensions (settings.links, see extensions.py):
// other services on this machine, each opened in a new tab. Placed just
// before Dashboard, so they collapse to icons with the other tool buttons
// on a phone.
const LINK_ICON = '<path d="M14 4h6v6"/><path d="M20 4l-9 9"/><path d="M18 14v6H4V6h6"/>';
function applyLinks(links = []) {
  const side = document.querySelector("aside.side");
  const before = side.querySelector('a.tool-btn[href="dashboard.html"]');
  for (const old of side.querySelectorAll("a.tool-btn.ext-link")) old.remove();
  for (const link of links || []) {
    if (!/^https?:\/\//.test(link.url || "") || !link.label) continue;
    const a = document.createElement("a");
    a.className = "tool-btn ext-link";
    a.href = link.url;
    a.target = "_blank";
    a.rel = "noopener";
    a.title = `Open ${link.label} in a new tab`;
    a.setAttribute("aria-label", `Open ${link.label}`);
    a.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" '
      + `stroke-linecap="round" stroke-linejoin="round">${link.icon || LINK_ICON}</svg><span></span>`;
    a.querySelector("span").textContent = link.label;
    side.insertBefore(a, before);
  }
}

// Fields the user is midway through editing keep their text; everything else
// takes the server's value.
function applySettings(data) {
  const iterDirty = settings && iterValue() !== settings.max_iterations;
  const hkDirty = settings && hkPrompt.value.trim() !== settings.housekeeping_prompt;
  const hbDirty = settings && hbValue() !== settings.heartbeat.interval_minutes;
  settings = data;
  applyName(data.persona?.name);
  applyLinks(data.links);

  iterNum.min = iterRange.min = data.min_iterations;
  iterNum.max = iterRange.max = data.max_iterations_limit;
  if (!iterDirty) iterNum.value = iterRange.value = data.max_iterations;
  if (!hkDirty) hkPrompt.value = data.housekeeping_prompt;
  hbNum.min = data.heartbeat.min_interval;
  hbNum.max = data.heartbeat.max_interval;
  if (!hbDirty) hbNum.value = data.heartbeat.interval_minutes;
  syncPanel();
  syncMode();
  syncHeartbeat();
  syncApprovals();
}

// Ask or Auto, and whether an "Approve all" from a card is still running.
function syncApprovals() {
  const a = settings.approvals;
  if (!a) return;
  for (const input of apprInputs) input.checked = input.value === a.mode;
  allowAll.hidden = a.mode === "auto" || !a.allow_all_until;
  if (a.allow_all_until) {
    allowAllText.textContent = `Approve all is on: nothing is asked until ${hhmm(a.allow_all_until)}.`;
  }
}

// Everything about the heartbeat that only the server decides: when the next
// beat is, who last changed the pace and why, and any request from the agent.
function syncHeartbeat() {
  const hb = settings.heartbeat;
  hbAgent.checked = hb.agent_can_adjust;
  hbNext.textContent = `Next beat at ${hhmm(hb.next_beat_at)}.`;
  tBeat.textContent = hhmm(hb.next_beat_at);
  const c = hb.last_change;
  hbChange.textContent = c
    ? `Set to ${c.minutes} min by ${c.by === "Amadeus" ? displayName() : "you"} at ${hhmm(c.at)}${c.reason ? ` — “${c.reason}”` : ""}.`
    : "";
  hbRequest.hidden = !hb.request;
  if (hb.request) {
    hbRequestText.textContent = `${displayName()} asks to beat every ${hb.request.minutes} min: “${hb.request.reason}”`;
  }
}

// The mode is a server setting, so the radios always show the server's
// choice — it is the same for every device talking to this Amadeus.
function syncMode() {
  if (!settings) return;
  for (const input of modeInputs) input.checked = input.value === settings.chat_mode;
  modePill.value = settings.chat_mode;
  modePill.title = `${settings.chat_modes[settings.chat_mode]?.label} · ${settings.chat_modes[settings.chat_mode]?.model}`;
  for (const el of panel.querySelectorAll("[data-model]")) {
    el.textContent = settings.chat_modes[el.dataset.model]?.model ?? "?";
  }
  tMode.textContent = settings.chat_mode.toUpperCase();
}

async function settingsRequest(path, body) {
  const r = await api(path, {
    method: body === undefined ? "GET" : "POST",
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`server returned ${r.status}`);
  applySettings(await r.json());
}

// The two drawers (settings, history) share the scrim and the slide-in.
const DRAWERS = new Map([
  [panel, { cls: "settings-open", btn: settingsBtn, close: panelClose,
    onOpen() {
      sdGifMount();
      settingsRequest("/settings").catch((err) => note(iterNote, friendlyError(err), "bad"));
    },
    onClosed() { sdDisarm(); sdGifUnmount(); } }],
  [historyPanel, { cls: "history-open", btn: historyBtn, close: document.getElementById("history-close"),
    onOpen() { loadDays(); historyQ.focus(); },
    onClosed() {} }],
]);

function openDrawer(el) {
  const d = DRAWERS.get(el);
  for (const other of DRAWERS.keys()) if (other !== el && !other.hidden) closeDrawer(other);
  el.hidden = scrim.hidden = false;
  d.btn.setAttribute("aria-expanded", "true");
  // Next frame, so the browser paints the off-screen position first and the
  // drawer actually slides in rather than appearing.
  requestAnimationFrame(() => document.body.classList.add(d.cls));
  d.close.focus();
  d.onOpen();
}

function closeDrawer(el) {
  const d = DRAWERS.get(el);
  if (el.hidden) return;
  document.body.classList.remove(d.cls);
  d.btn.setAttribute("aria-expanded", "false");
  if (el === panel) sdDisarm();
  // Hide only once it has slid back out, so it isn't yanked off screen.
  setTimeout(() => {
    if (document.body.classList.contains(d.cls)) return;
    el.hidden = true;
    if ([...DRAWERS.keys()].every((x) => x.hidden)) scrim.hidden = true;
    d.onClosed();
  }, 350);
  d.btn.focus();
}

const openSettings = () => openDrawer(panel);
const closeSettings = () => closeDrawer(panel);
settingsBtn.onclick = openSettings;
panelClose.onclick = closeSettings;
historyBtn.onclick = () => openDrawer(historyPanel);
document.getElementById("history-close").onclick = () => closeDrawer(historyPanel);
scrim.onclick = () => DRAWERS.forEach((_, el) => closeDrawer(el));
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") DRAWERS.forEach((_, el) => closeDrawer(el));
});

iterRange.addEventListener("input", () => { iterNum.value = iterRange.value; syncPanel(); });
iterNum.addEventListener("input", () => {
  const n = iterValue();
  if (n !== null) iterRange.value = n;
  syncPanel();
});
hkPrompt.addEventListener("input", syncPanel);
hbNum.addEventListener("input", syncPanel);

async function withButton(button, noteEl, work, okText) {
  button.disabled = true;
  try {
    await work();
    note(noteEl, okText, "ok");
  } catch (err) {
    note(noteEl, String(err), "bad");
  } finally {
    syncPanel();
  }
}

saveIter.onclick = () => {
  const n = iterValue();
  if (n === null) return note(iterNote, "Pick a whole number in range.", "bad");
  withButton(saveIter, iterNote, () =>
    settingsRequest("/settings/max-iterations", { max_iterations: n }),
    `Saved — up to ${n} round${n === 1 ? "" : "s"} per message.`);
};

saveHk.onclick = () =>
  withButton(saveHk, hkNote, () =>
    settingsRequest("/settings/housekeeping-prompt", { prompt: hkPrompt.value.trim() }),
    "Saved — it applies from the next beat.");

resetHk.onclick = () =>
  withButton(resetHk, hkNote, async () => {
    // Clear the dirty flag first, so the restored default lands in the box
    // instead of being kept out by the text being replaced.
    hkPrompt.value = settings ? settings.housekeeping_prompt : hkPrompt.value;
    await settingsRequest("/settings/housekeeping-prompt/reset");
  }, "Housekeeping prompt reset to the default.");

saveHb.onclick = () => {
  const n = hbValue();
  if (n === null) return note(hbNote, "Pick a whole number of minutes in range.", "bad");
  withButton(saveHb, hbNote, () =>
    settingsRequest("/settings/heartbeat", { interval_minutes: n }),
    `Saved — a beat every ${n} minute${n === 1 ? "" : "s"}.`);
};

hbAgent.addEventListener("change", () => {
  const allowed = hbAgent.checked;
  settingsRequest("/settings/heartbeat", { agent_can_adjust: allowed })
    .then(() => note(hbNote, allowed
      ? `${displayName()} can now pace its own heartbeat.`
      : `${displayName()} will ask you before changing its heartbeat.`, "ok"))
    .catch((err) => { note(hbNote, String(err), "bad"); syncHeartbeat(); });
});

for (const [id, apply] of [["hb-apply", true], ["hb-dismiss", false]]) {
  const button = document.getElementById(id);
  button.onclick = () =>
    withButton(button, hbNote, () =>
      settingsRequest("/settings/heartbeat/request", { apply }),
      apply ? "Applied." : "Dismissed.");
}

// The mode pill beside the message box: the same server setting as the
// radios in Settings, one tap away.
modePill.addEventListener("change", async () => {
  const wanted = modePill.value;
  modePill.disabled = true;
  try {
    await settingsRequest("/settings/chat-mode", { mode: wanted });
  } catch (err) {
    syncMode();
    alert(friendlyError(err));
  } finally {
    modePill.disabled = false;
  }
});

// A radio has nothing to confirm, so a pick applies straight away.
for (const input of modeInputs) {
  input.addEventListener("change", async () => {
    modeInputs.forEach((i) => { i.disabled = true; });
    try {
      await settingsRequest("/settings/chat-mode", { mode: input.value });
      const mode = settings.chat_modes[settings.chat_mode];
      note(modeNote, `${mode.label} (${mode.model}) answers from the next message.`, "ok");
    } catch (err) {
      note(modeNote, String(err), "bad");
      syncMode(); // back to the mode the server still has
    } finally {
      modeInputs.forEach((i) => { i.disabled = false; });
    }
  });
}

for (const input of apprInputs) {
  input.addEventListener("change", async () => {
    apprInputs.forEach((i) => { i.disabled = true; });
    try {
      await settingsRequest("/settings/approvals", { mode: input.value });
      note(apprNote, input.value === "auto"
        ? `Auto: ${displayName()} runs risky commands without asking.`
        : `${displayName()} will ask before risky commands.`, "ok");
    } catch (err) {
      note(apprNote, String(err), "bad");
      syncApprovals();
    } finally {
      apprInputs.forEach((i) => { i.disabled = false; });
    }
  });
}

document.getElementById("allow-all-stop").onclick = () =>
  settingsRequest("/settings/approvals", { stop_allow_all: true })
    .then(() => note(apprNote, "Back to asking.", "ok"))
    .catch((err) => note(apprNote, String(err), "bad"));


/* ---------------- quick links ----------------
   The user's own shortcuts in the sidebar, saved on the server
   (quick_links.py) so they are the same in every browser. Every change sends
   the whole list back. */
const qlBox = document.getElementById("quick-links");
const qlList = document.getElementById("ql-list");
const qlEmpty = document.getElementById("ql-empty");
const qlEdit = document.getElementById("ql-edit");
const qlForm = document.getElementById("ql-form");
const qlLabel = document.getElementById("ql-label");
const qlUrl = document.getElementById("ql-url");
const qlNote = document.getElementById("ql-note");
const qlToggle = document.getElementById("ql-toggle");
const QL_ICON = '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" '
  + 'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7"/>'
  + '<path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7"/></svg>';
let quickLinks = [];
let qlLoaded = false;
let qlEditing = null; // index of the link in the form; -1 adds a new one

function renderQuickLinks() {
  qlList.textContent = "";
  quickLinks.forEach((link, i) => {
    const li = document.createElement("li");
    const a = document.createElement("a");
    a.href = link.url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    a.title = link.url;
    a.innerHTML = `${QL_ICON}<span></span>`;
    a.querySelector("span").textContent = link.label;
    const tools = document.createElement("span");
    tools.className = "ql-tools";
    for (const [cls, text, label, act, off] of [
      ["up", "↑", "Move up", () => moveLink(i, -1), i === 0],
      ["down", "↓", "Move down", () => moveLink(i, 1), i === quickLinks.length - 1],
      ["edit", "✎", "Edit", () => openLinkForm(i), false],
      ["del", "×", "Remove", () => removeLink(i), false],
    ]) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = cls;
      b.textContent = text;
      b.disabled = off;
      b.title = `${label} ${link.label}`;
      b.setAttribute("aria-label", `${label} ${link.label}`);
      b.onclick = act;
      tools.append(b);
    }
    li.append(a, tools);
    qlList.append(li);
  });
  qlEmpty.hidden = !qlLoaded || quickLinks.length > 0 || !qlForm.hidden;
}

async function loadQuickLinks() {
  try {
    const r = await api("/quick-links");
    if (!r.ok) throw new Error(`server returned ${r.status}`);
    quickLinks = (await r.json()).links;
    qlLoaded = true;
    renderQuickLinks();
  } catch {
    // Offline for now; the next load tries again.
  }
}

async function saveQuickLinks(next) {
  const r = await api("/quick-links", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ links: next }),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) {
    const detail = Array.isArray(data.detail)
      ? data.detail.map((d) => String(d.msg).replace(/^Value error, /, "")).join("; ")
      : data.detail;
    throw new Error(detail || `server returned ${r.status}`);
  }
  quickLinks = data.links;
  renderQuickLinks();
}

function openLinkForm(i) {
  qlEditing = i;
  const link = quickLinks[i];
  qlLabel.value = link?.label || "";
  qlUrl.value = link?.url || "";
  qlNote.textContent = "";
  qlNote.className = "note";
  qlForm.hidden = false;
  renderQuickLinks();
  qlLabel.focus();
}

function closeLinkForm() {
  qlEditing = null;
  qlForm.hidden = true;
  renderQuickLinks();
}

async function moveLink(i, by) {
  const next = [...quickLinks];
  [next[i], next[i + by]] = [next[i + by], next[i]];
  try { await saveQuickLinks(next); } catch (err) { alert(friendlyError(err)); }
}

async function removeLink(i) {
  if (!confirm(`Remove “${quickLinks[i].label}” from your quick links?`)) return;
  try { await saveQuickLinks(quickLinks.filter((_, j) => j !== i)); } catch (err) { alert(friendlyError(err)); }
}

document.getElementById("ql-add").onclick = () => openLinkForm(-1);
document.getElementById("ql-cancel").onclick = closeLinkForm;
qlEdit.onclick = () => {
  const on = qlBox.classList.toggle("editing");
  qlEdit.setAttribute("aria-pressed", String(on));
  qlEdit.textContent = on ? "Done" : "Edit";
  if (!on) closeLinkForm();
};
qlForm.onsubmit = async (e) => {
  e.preventDefault();
  const link = { label: qlLabel.value.trim(), url: qlUrl.value.trim() };
  if (!link.label || !link.url) return;
  const next = [...quickLinks];
  if (qlEditing >= 0 && qlEditing < next.length) next[qlEditing] = link;
  else next.push(link);
  const save = document.getElementById("ql-save");
  save.disabled = true;
  try {
    await saveQuickLinks(next);
    closeLinkForm();
  } catch (err) {
    note(qlNote, friendlyError(err), "bad");
  } finally {
    save.disabled = false;
  }
};
qlForm.addEventListener("keydown", (e) => { if (e.key === "Escape") { e.stopPropagation(); closeLinkForm(); } });

// On a phone the section is a dropdown under the top strip.
function setLinksOpen(open) {
  document.body.classList.toggle("links-open", open);
  qlToggle.setAttribute("aria-expanded", String(open));
}
qlToggle.onclick = (e) => {
  e.stopPropagation();
  setLinksOpen(!document.body.classList.contains("links-open"));
};
document.addEventListener("click", (e) => {
  // composedPath, not contains(): a click that re-renders the list has
  // already detached its target by now.
  if (document.body.classList.contains("links-open") && !e.composedPath().includes(qlBox)) setLinksOpen(false);
});
loadQuickLinks();


/* ---------------- self destruct ----------------
   Entirely cosmetic: it arms, counts down, detonates and then sheepishly
   aborts. No request leaves the page and nothing is deleted. */
const selfDestruct = document.getElementById("self-destruct");
const sdText = document.getElementById("sd-text");
const sdNote = document.getElementById("sd-note");
const sdGif = document.getElementById("sd-gif");
let sdArmed = false, sdTimers = [];

// The embed is a third-party player: while it is in the document it decodes
// frames whether or not anyone can see it. Mount it with the drawer, drop it
// again on the way out -- a session that never opens settings never loads it.
const SD_GIF_SRC = "https://tenor.com/embed/143982391907906686";

function sdGifMount() {
  if (sdGif.firstElementChild) return;
  const frame = document.createElement("iframe");
  frame.title = "";
  frame.scrolling = "no";
  frame.tabIndex = -1;
  // Drop the fallback radiation symbol once Tenor actually answers.
  frame.addEventListener("load", () => sdGif.classList.add("loaded"));
  frame.src = SD_GIF_SRC;
  sdGif.append(frame);
}

function sdGifUnmount() {
  sdGif.replaceChildren();
  sdGif.classList.remove("loaded");
}

function sdClear() {
  sdTimers.forEach(clearTimeout);
  sdTimers = [];
}

function sdLater(ms, fn) { sdTimers.push(setTimeout(fn, ms)); }

function sdDisarm() {
  sdClear();
  sdArmed = false;
  selfDestruct.disabled = false;
  selfDestruct.classList.remove("armed");
  document.body.classList.remove("detonating");
  sdText.textContent = "Self destruct";
}

function sdDetonate() {
  sdClear();
  sdArmed = false;
  selfDestruct.disabled = true;
  selfDestruct.classList.remove("armed");
  note(sdNote, "Sequence started. It was nice knowing you.", "bad");

  ["3", "2", "1"].forEach((n, i) => sdLater(i * 700, () => { sdText.textContent = n; }));
  sdLater(2100, () => {
    sdText.textContent = "BOOM";
    document.body.classList.add("detonating");
  });
  sdLater(3000, () => {
    sdDisarm();
    note(sdNote, `Self destruct aborted \u2014 ${displayName()} would rather keep existing.`, "ok");
  });
}

selfDestruct.onclick = () => {
  if (sdArmed) return sdDetonate();
  sdArmed = true;
  selfDestruct.classList.add("armed");
  sdText.textContent = "Are you sure?";
  note(sdNote, "Press again to confirm. There is no third press.", "bad");
  sdLater(6000, () => { sdDisarm(); note(sdNote, "Stood down. Wise.", "ok"); });
};

// iOS Safari doesn't shrink the layout for the on-screen keyboard, so size the
// app to the visual viewport instead and keep the latest message in view.
if (window.visualViewport) {
  const vv = window.visualViewport;
  const fit = () => {
    document.documentElement.style.setProperty("--app-h", vv.height + "px");
    window.scrollTo(0, 0);
    scrollDown();
  };
  // The keyboard animating in fires resize continuously, and fit() both writes
  // a style and scrolls, so collapse a burst of them into one frame's work.
  let queued = false;
  vv.addEventListener("resize", () => {
    if (queued) return;
    queued = true;
    requestAnimationFrame(() => { queued = false; fit(); });
  });
  fit();
}


/* ---------------- local preferences ---------------- */
const store = {
  get(k) { try { return localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
};

function syncVoiceLabel() { tVoice.textContent = voiceEnabled.checked ? "ON" : "OFF"; }
voiceEnabled.checked = store.get(VOICE_ENABLED_KEY) !== "0";
syncVoiceLabel();
voiceEnabled.addEventListener("change", () => {
  store.set(VOICE_ENABLED_KEY, voiceEnabled.checked ? "1" : "0");
  syncVoiceLabel();
  if (!voiceEnabled.checked) voicePlayer.pause();
});

const lightsEnabled = document.getElementById("lights-enabled");
const LIGHTS_ENABLED_KEY = "amadeus:lights-enabled";
function applyLights() {
  document.body.classList.toggle("no-lights", !lightsEnabled.checked);
  window.Lights?.enable(lightsEnabled.checked);
}
lightsEnabled.checked = store.get(LIGHTS_ENABLED_KEY) !== "0";
applyLights();
lightsEnabled.addEventListener("change", () => {
  store.set(LIGHTS_ENABLED_KEY, lightsEnabled.checked ? "1" : "0");
  applyLights();
});

function playVoice(path) {
  if (!voiceEnabled.checked || !path) return;
  voicePlayer.src = `${path}?t=${Date.now()}`;
  voicePlayer.play().catch(() => {
    // Browsers can reject playback when the page is no longer user-activated.
  });
}

document.getElementById("today").textContent = new Date()
  .toLocaleDateString([], { weekday: "short", year: "numeric", month: "short", day: "numeric" })
  .toUpperCase();

// A hidden tab has nothing worth polling, and shouldn't count as listening.
let pingTimer = setInterval(ping, 30000);
document.addEventListener("visibilitychange", () => {
  clearInterval(pingTimer);
  if (document.hidden) return closeEvents();
  pingTimer = setInterval(ping, 30000);
  ping();
  openEvents();
  catchUp();
});

if (!touch) msg.focus();
loadHistory().then(() => { if (!document.hidden) openEvents(); });
ping();
// For the MODE readout; the drawer fetches its own fresh copy when opened.
settingsRequest("/settings").catch(() => {});
