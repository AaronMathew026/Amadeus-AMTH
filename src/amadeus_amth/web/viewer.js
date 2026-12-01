/* The viewer: files and links the agent shows (show_files, viewer.py), in a
   popup with one tab per item. Loaded after app.js, whose `api`, `markdown`,
   `renderMath` and `esc` it uses.

   The server hands over a "show": {id, title, items: [{name, kind, src,
   external}]}. `src` is /show/<id>/<n> for a file (only what the agent showed
   is served) or the URL itself for a link. Each kind has its own renderer;
   anything else gets Open / Download. A reply that showed something keeps a
   card under it, so the viewer can be opened again, after a reload too. */

const Viewer = (() => {
  const ICON = { image: "▣", video: "▶", audio: "♪", pdf: "▤", markdown: "¶", latex: "∑", text: "≡", file: "□" };
  // Big enough for any set of notes; past it a text file is cut, not frozen on.
  const MAX_TEXT = 2_000_000;

  const root = document.getElementById("viewer");
  const titleEl = document.getElementById("viewer-title");
  const tabsEl = document.getElementById("viewer-tabs");
  const bodyEl = document.getElementById("viewer-body");
  const openEl = document.getElementById("viewer-open");
  const downloadEl = document.getElementById("viewer-download");
  const shows = new Map();   // id -> show, so cards reopen without a fetch
  let current = null, index = 0, returnFocus = null;

  /* ---- opening, tabs, closing ---- */

  function open(show, at = 0) {
    shows.set(show.id, show);
    current = show;
    returnFocus = document.activeElement;
    titleEl.textContent = show.title;
    tabsEl.replaceChildren(...show.items.map((item, i) => {
      const tab = document.createElement("button");
      tab.type = "button";
      tab.className = "viewer-tab";
      tab.setAttribute("role", "tab");
      tab.title = item.name;
      tab.innerHTML = `<span class="ico" aria-hidden="true"></span><span class="name"></span>`;
      tab.querySelector(".ico").textContent = ICON[item.kind] || ICON.file;
      tab.querySelector(".name").textContent = item.name;
      tab.onclick = () => select(i);
      return tab;
    }));
    tabsEl.hidden = show.items.length < 2;
    root.hidden = false;
    document.body.classList.add("viewer-open");
    select(Math.min(at, show.items.length - 1));
    root.querySelector("#viewer-close").focus({ preventScroll: true });
  }

  function select(i) {
    index = i;
    const item = current.items[i];
    [...tabsEl.children].forEach((tab, n) => {
      tab.classList.toggle("on", n === i);
      tab.setAttribute("aria-selected", String(n === i));
    });
    tabsEl.children[i]?.scrollIntoView({ block: "nearest", inline: "nearest" });
    openEl.href = item.src;
    downloadEl.href = item.external ? item.src : `${item.src}?download=1`;
    downloadEl.toggleAttribute("download", !item.external);
    render(item);
  }

  function close() {
    if (root.hidden) return;
    root.hidden = true;
    bodyEl.replaceChildren();  // stops any video or audio
    document.body.classList.remove("viewer-open");
    returnFocus?.focus?.({ preventScroll: true });
  }

  root.addEventListener("click", (e) => { if (e.target === root) close(); });
  root.querySelector("#viewer-close").onclick = close;
  document.addEventListener("keydown", (e) => {
    if (root.hidden) return;
    if (e.key === "Escape") { e.stopPropagation(); close(); return; }
    const inControl = e.target.closest?.("video, audio, input, textarea, iframe");
    if (inControl || current.items.length < 2) return;
    if (e.key === "ArrowRight") select((index + 1) % current.items.length);
    if (e.key === "ArrowLeft") select((index - 1 + current.items.length) % current.items.length);
  }, true);

  /* ---- rendering, one kind at a time ---- */

  function el(tag, props = {}) {
    return Object.assign(document.createElement(tag), props);
  }

  function fallback(item, why) {
    const box = el("div", { className: "viewer-empty" });
    box.innerHTML = '<p class="why"></p><div class="row"></div>';
    box.querySelector(".why").textContent = why;
    const row = box.querySelector(".row");
    row.append(el("a", { className: "btn primary", href: item.src, target: "_blank", rel: "noopener", textContent: "Open" }));
    if (!item.external) row.append(el("a", { className: "btn ghost", href: `${item.src}?download=1`, download: "", textContent: "Download" }));
    bodyEl.replaceChildren(box);
  }

  async function fetchText(item) {
    const r = item.external ? await fetch(item.src) : await api(item.src);
    if (!r.ok) throw new Error(`server returned ${r.status}`);
    const text = await r.text();
    return text.length > MAX_TEXT ? `${text.slice(0, MAX_TEXT)}\n\n… (cut off here: the file is too big to show whole)` : text;
  }

  // Relative image paths in a note point next to the note; the server serves
  // them through the item they belong to.
  function withAssets(text, item) {
    if (item.external) return text;
    return text.replace(/!\[([^\]]*)\]\(\s*<?([^\s)>]+)>?((?:\s+"[^"]*")?)\s*\)/g, (m, alt, url, title) =>
      /^(?:[a-z][a-z0-9+.-]*:|\/|#)/i.test(url) ? m : `![${alt}](${item.src}/asset?path=${encodeURIComponent(url)}${title})`);
  }

  function documentView(html) {
    const doc = el("article", { className: "viewer-doc md" });
    doc.innerHTML = html;
    for (const a of doc.querySelectorAll("a[href]")) { a.target = "_blank"; a.rel = "noopener noreferrer"; }
    renderMath(doc);
    return doc;
  }

  const RENDER = {
    image(item) {
      const img = el("img", { src: item.src, alt: item.name, className: "viewer-img", title: "Click to zoom" });
      img.onerror = () => fallback(item, "This image couldn't be loaded.");
      img.onclick = () => bodyEl.classList.toggle("zoomed");
      bodyEl.replaceChildren(img);
    },
    video(item) {
      const video = el("video", { src: item.src, controls: true, playsInline: true, preload: "metadata", className: "viewer-media" });
      video.onerror = () => fallback(item, "This video can't be played in the browser.");
      bodyEl.replaceChildren(video);
    },
    audio(item) {
      const box = el("div", { className: "viewer-audio" });
      box.append(el("div", { className: "viewer-audio-icon", textContent: "♪" }), el("p", { textContent: item.name }));
      const audio = el("audio", { src: item.src, controls: true, preload: "metadata" });
      audio.onerror = () => fallback(item, "This audio can't be played in the browser.");
      box.append(audio);
      bodyEl.replaceChildren(box);
    },
    pdf(item) {
      const frame = el("iframe", { src: `${item.src}#view=FitH`, title: item.name, className: "viewer-frame" });
      const hint = el("p", { className: "viewer-hint" });
      hint.innerHTML = 'PDF not showing? <a target="_blank" rel="noopener">Open it in a new tab</a>.';
      hint.querySelector("a").href = item.src;
      bodyEl.replaceChildren(frame, hint);
    },
    async markdown(item) {
      const text = await fetchText(item);
      bodyEl.replaceChildren(documentView(markdown(withAssets(text, item))));
    },
    async latex(item) {
      const source = await fetchText(item);
      const rendered = documentView(markdown(withAssets(latexToMarkdown(source), item)));
      const raw = el("pre", { className: "viewer-code", textContent: source, hidden: true });
      const toggle = el("button", { type: "button", className: "btn ghost viewer-toggle", textContent: "Source" });
      toggle.onclick = () => {
        raw.hidden = !raw.hidden;
        rendered.hidden = !raw.hidden;
        toggle.textContent = raw.hidden ? "Source" : "Rendered";
      };
      bodyEl.replaceChildren(toggle, rendered, raw);
    },
    async text(item) {
      let text = await fetchText(item);
      const ext = item.name.toLowerCase().split(".").pop();
      if (ext === "csv" || ext === "tsv") {
        const table = csvTable(text, ext === "tsv" ? "\t" : ",");
        if (table) return bodyEl.replaceChildren(table);
      }
      if (ext === "json") {
        try { text = JSON.stringify(JSON.parse(text), null, 2); } catch { /* shown as it is */ }
      }
      bodyEl.replaceChildren(el("pre", { className: "viewer-code", textContent: text }));
    },
    file(item) {
      if (!item.external) {
        const ext = item.name.includes(".") ? `.${item.name.split(".").pop()}` : "this file";
        return fallback(item, `There's no preview for ${ext} files.`);
      }
      // A link with no telling extension: most are images (CDNs, imgur…).
      const img = el("img", { src: item.src, alt: item.name, className: "viewer-img" });
      img.onerror = () => fallback(item, "This link can't be shown here.");
      img.onclick = () => bodyEl.classList.toggle("zoomed");
      bodyEl.replaceChildren(img);
    },
  };

  async function render(item) {
    bodyEl.className = `viewer-body kind-${item.kind}`;
    bodyEl.replaceChildren(el("p", { className: "viewer-loading", textContent: "Loading…" }));
    try {
      await (RENDER[item.kind] || RENDER.file)(item);
    } catch (err) {
      if (current?.items[index] === item) fallback(item, `Couldn't load it: ${friendlyError(err)}`);
    }
    bodyEl.scrollTop = 0;
  }

  function csvTable(text, sep) {
    const rows = [];
    let row = [], cell = "", quoted = false;
    for (let i = 0; i < text.length; i++) {
      const c = text[i];
      if (quoted) {
        if (c === '"' && text[i + 1] === '"') { cell += '"'; i++; }
        else if (c === '"') quoted = false;
        else cell += c;
      } else if (c === '"') quoted = true;
      else if (c === sep) { row.push(cell); cell = ""; }
      else if (c === "\n" || c === "\r") {
        if (c === "\r" && text[i + 1] === "\n") i++;
        row.push(cell); rows.push(row); row = []; cell = "";
        if (rows.length > 5000) break;
      } else cell += c;
    }
    if (cell || row.length) { row.push(cell); rows.push(row); }
    if (rows.length < 1 || rows[0].length < 2) return null;
    const wrap = el("div", { className: "viewer-table md" });
    const table = el("table");
    rows.forEach((r, n) => {
      const tr = el("tr");
      for (const value of r) tr.append(el(n === 0 ? "th" : "td", { textContent: value }));
      (n === 0 ? table.createTHead() : table.tBodies[0] || table.createTBody()).append(tr);
    });
    wrap.append(table);
    return wrap;
  }

  /* ---- LaTeX, as far as a browser can take it ----
     KaTeX does the maths; the document structure (sections, lists, emphasis,
     tables, figures) is turned into the markdown the chat already renders.
     Packages, macros and layout are dropped. The Source button shows the
     .tex as it is. */
  function latexToMarkdown(src) {
    let s = src.replace(/\r\n?/g, "\n");
    const meta = (name) => new RegExp(`\\\\${name}\\{([^{}]*(?:\\{[^{}]*\\}[^{}]*)*)\\}`).exec(s)?.[1]?.trim();
    const title = meta("title"), author = meta("author"), date = meta("date");
    const body = /\\begin\{document\}([\s\S]*?)(?:\\end\{document\}|$)/.exec(s);
    if (body) s = body[1];
    s = s.replace(/(^|[^\\])%.*$/gm, "$1");

    const stash = [];
    const put = (t) => `\u0001${stash.push(t) - 1}\u0001`;
    // Verbatim and maths first, out of reach of the text rules below.
    s = s.replace(/\\begin\{(verbatim|lstlisting|minted)\}(?:\[[^\]]*\])?(?:\{[^}]*\})?([\s\S]*?)\\end\{\1\}/g,
      (_, _env, code) => put("\n```\n" + code.replace(/^\n+|\n+$/g, "") + "\n```\n"));
    s = s.replace(/\\begin\{(equation|align|alignat|gather|multline|eqnarray|displaymath|math)(\*?)\}([\s\S]*?)\\end\{\1\2\}/g,
      (_, env, _star, tex) => {
        tex = tex.replace(/\\label\{[^}]*\}|\\nonumber|\\notag/g, "").trim();
        if (/^(?:align|alignat|eqnarray)$/.test(env)) tex = `\\begin{aligned}${tex}\\end{aligned}`;
        else if (env === "gather" || env === "multline") tex = `\\begin{gathered}${tex}\\end{gathered}`;
        return put(`\n\n$$${tex}$$\n\n`);
      });
    s = s.replace(/\$\$([\s\S]+?)\$\$|\\\[([\s\S]+?)\\\]/g, (_, a, b) => put(`\n\n$$${(a ?? b).trim()}$$\n\n`));
    s = s.replace(/\\\(([\s\S]+?)\\\)|(?<!\\)\$((?:\\\$|[^$])+?)\$/g, (_, a, b) => put(`$${(a ?? b).trim()}$`));
    // TeX punctuation, before any markdown is written (whose ` and --- it would eat).
    s = s.replace(/``/g, "“").replace(/''/g, "”").replace(/`/g, "‘")
      .replace(/---/g, "—").replace(/--/g, "–").replace(/(?<!\\)~/g, " ");

    const ARG = "\\{([^{}]*(?:\\{[^{}]*\\}[^{}]*)*)\\}";
    const cmd = (names, fn) => {
      const re = new RegExp(`\\\\(?:${names})\\*?(?:\\[[^\\]]*\\])?${ARG}`, "g");
      for (let i = 0; i < 3; i++) s = s.replace(re, (_, a) => fn(a));
    };

    // Tables: tabular rows to a markdown table, the first row as its header.
    s = s.replace(/\\begin\{(tabularx?|longtable|array)\}(?:\{[^{}]*\})?\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}([\s\S]*?)\\end\{\1\}/g, (_, _env, rows) => {
      const lines = rows.replace(/\\(?:hline|toprule|midrule|bottomrule|cline\{[^}]*\})/g, "")
        .split(/\\\\/).map((r) => r.trim()).filter(Boolean)
        .map((r) => r.split(/(?<!\\)&/).map((c) => c.trim().replace(/\|/g, "\\|")));
      if (!lines.length) return "";
      const width = Math.max(...lines.map((l) => l.length));
      const fmt = (l) => `| ${[...l, ...Array(width - l.length).fill("")].join(" | ")} |`;
      return `\n\n${fmt(lines[0])}\n|${" --- |".repeat(width)}\n${lines.slice(1).map(fmt).join("\n")}\n\n`;
    });

    // Lists, nested.
    const lists = [];
    s = s.replace(/\\begin\{(itemize|enumerate|description)\}(?:\[[^\]]*\])?|\\end\{(itemize|enumerate|description)\}|\\item(?:\[([^\]]*)\])?/g,
      (m, open, shut, label) => {
        if (open) { lists.push(open); return "\n"; }
        if (shut) { lists.pop(); return "\n\n"; }
        const depth = Math.max(lists.length, 1);
        const marker = lists[lists.length - 1] === "enumerate" ? "1." : "-";
        return `\n${"  ".repeat(depth - 1)}${marker} ${label !== undefined ? `**${label}** ` : ""}`;
      });

    // Structure.
    s = s.replace(new RegExp(`\\\\(part|chapter|section|subsection|subsubsection)\\*?${ARG}`, "g"), (_, level, t) => {
      const hashes = { part: "#", chapter: "#", section: "##", subsection: "###", subsubsection: "####" }[level];
      return `\n\n${hashes} ${t}\n\n`;
    });
    cmd("paragraph|subparagraph", (t) => `\n\n**${t}** `);
    s = s.replace(/\\maketitle/, () => [title && `# ${title}`, [author, date].filter(Boolean).join(" · ") && `*${[author, date].filter(Boolean).join(" · ")}*`].filter(Boolean).join("\n\n"));
    s = s.replace(/\\begin\{abstract\}/, "\n\n**Abstract.** ").replace(/\\end\{abstract\}/, "\n\n");
    s = s.replace(/\\begin\{(quote|quotation)\}([\s\S]*?)\\end\{\1\}/g, (_, _e, q) => `\n\n${q.trim().split("\n").map((l) => `> ${l}`).join("\n")}\n\n`);
    s = s.replace(/\\includegraphics(?:\[[^\]]*\])?\{([^}]*)\}/g, (_, p) => `\n\n![](${/\.[a-z0-9]+$/i.test(p) ? p : `${p}.png`})\n\n`);
    s = s.replace(/\\href\{([^}]*)\}\{([^}]*)\}/g, "[$2]($1)");
    cmd("url", (u) => u);
    cmd("caption", (t) => `\n\n*${t}*\n\n`);

    // Inline formatting.
    cmd("textbf|mathbf|bf", (t) => `**${t}**`);
    cmd("textit|emph|textsl|it", (t) => `*${t}*`);
    cmd("texttt|verb", (t) => `\`${t}\``);
    cmd("underline|textsc|textrm|textsf|mbox|text|footnote", (t) => t);
    s = s.replace(/\\(?:label|ref|eqref|cite|pageref|vspace|hspace|addvspace)\*?\{[^}]*\}/g, "");

    // Whatever environments and commands are left: keep the words, drop the markup.
    s = s.replace(/\\(?:begin|end)\{[^}]*\}(?:\[[^\]]*\])?(?:\{[^}]*\})?/g, "\n");
    for (let i = 0; i < 3; i++) s = s.replace(/\\[a-zA-Z]+\*?(?:\[[^\]]*\])?\{([^{}]*)\}/g, "$1");
    s = s.replace(/\\(?:noindent|newpage|clearpage|centering|small|large|Large|LARGE|huge|Huge|footnotesize|normalsize|tableofcontents|medskip|bigskip|smallskip|par|hfill|vfill|linebreak|newline)\b/g, "");
    s = s.replace(/\\\\(?:\[[^\]]*\])?/g, "\n");
    s = s.replace(/\\([%&_#{}$])/g, "$1").replace(/\\ /g, " ");

    // Hard-wrapped source lines become flowing paragraphs.
    s = s.split(/\n{2,}/).map((block) => {
      const lines = block.split("\n").map((l) => l.trim()).filter(Boolean);
      const structured = lines.some((l) => /^(?:[-*+] |\d+\. |#|```|\||>)/.test(l)) || /^ {2,}[-*] /m.test(block);
      return structured ? block.replace(/^\n+|\n+$/g, "") : lines.join(" ");
    }).filter(Boolean).join("\n\n");

    s = s.replace(/\u0001(\d+)\u0001/g, (_, i) => stash[i]);
    if (title && !/^# /m.test(s)) s = `# ${title}\n\n${s}`;
    return s.replace(/\n{3,}/g, "\n\n").trim();
  }

  /* ---- the card under a reply ---- */

  function card(show) {
    const box = el("div", { className: "shown-card" });
    box.append(el("small", { textContent: "SHOWN" }));
    show.items.forEach((item, i) => {
      const chip = el("button", { type: "button", className: "chip", title: `Open ${item.name}` });
      chip.textContent = `${ICON[item.kind] || ICON.file} ${item.name}`;
      chip.onclick = () => open(show, i);
      box.append(chip);
    });
    return box;
  }

  // A show arriving in a reply's stream: card under the reply, viewer open.
  function fromEvent(turn, show) {
    turn?.append(card(show));
    open(show);
  }

  // Cards for a reply read back from the chat log.
  async function attach(turn, ids) {
    for (const id of ids || []) {
      let show = shows.get(id);
      if (!show) {
        try {
          const r = await api(`/show/${id}`);
          if (!r.ok) continue;  // forgotten (only the last few hundred are kept)
          show = await r.json();
          shows.set(id, show);
        } catch {
          continue;
        }
      }
      turn.append(card(show));
    }
  }

  return { open, close, fromEvent, attach, latexToMarkdown };
})();
