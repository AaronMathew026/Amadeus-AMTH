# Amadeus-AMTH

The production version of AMADEUS — an AI assistant with fully autonomous
capabilities, built to run in an isolated Docker Compose stack on a mini-server.
It doesn't only answer: it wakes on its own heartbeat, keeps its memory tidy
while you're away, and messages you first when something is worth saying.

## Layout

```
src/amadeus_amth/
  __init__.py             main() — the uvicorn launcher behind the console script
  __main__.py             python -m amadeus_amth
  app.py                  FastAPI app: sign-in and the cross-site guard, chat
                          (streamed, stoppable, regenerable), settings, SSE
                          event stream, history, memory editing, approvals,
                          feedback, dashboard data, and the web client mount
  agent.py                Amadeus — the model turn/tool-call loop and the chat
                          modes; streams every turn, and re-reads the persona
                          files before every run
  heartbeat.py            the heartbeat loop: beats (with a cheap pre-check),
                          scheduled tasks, routines (morning brief, weekly digest)
                          and sleep-time consolidation
  outreach.py             messages Amadeus sends first: chat log, live web
                          clients, phone push
  chat_log.py             the daily chat log the UI, heartbeat and history read
  clock.py                the user's clock: timezone, quiet hours
  persona.py              the persona files, and the name IDENTITY.md gives
  followups.py            scheduled tasks (one-off or repeating) the agent books
  deadlines.py            check-ins booked a day before the deadlines that
                          consolidation reads about
  approvals.py            risky terminal commands waiting for the user's OK
  feedback.py             👍 / 👎 on replies
  deepthink.py            DeepThink: parallel drafts, a judge, a retry
  structured.py           reading the JSON a model was asked for (fenced or
                          behind a <think> block)
  emotion.py              the sidebar face: classifies a reply's emotion
                          after it is on screen
  uploads.py              files dropped into the chat: saved to uploads/,
                          readable ones inlined into the message
  quick_links.py          the sidebar's quick links, saved in workspace/state
  skills.py               the skills index; seeds workspace/skills
  seed_skills/            the playbooks shipped with the code (SKILL.md files)
  models.py               request schemas
  extensions.py           loads machine-local add-ons (AMADEUS_EXTENSIONS)
  memory/str_memory.py    short-term rolling conversation memory
  memory/lt_memory.py     LongTermMemory — durable facts in a local ChromaDB
                          store, embedded with bge-m3 via Ollama
  memory/core_memory.py   the pinned note that is always in context
  memory/sleep_time.py    sleep-time memory consolidation
  memory/review.py        the weekly dry-run review of long-term memory
  memory/semantic_memory/ ChromaDB's persistence directory (generated at
                          runtime, not source)
  tools/workspace_tool.py file tools (read, write, edit, list, grep, move,
                          delete), confined to the workspace root
  tools/terminal_linux.py shell tools: one-shot commands and persistent
                          sessions, gated by ACCESS_LEVEL and approvals
  tools/tmux.py           the sessions as tmux sessions, when tmux is
                          installed (tmux_bashrc.sh is their rcfile)
  tools/memory_tool.py    save_memory / retrieve_memory / forget_memory
  tools/message_tool.py   send_message — message the user first
  tools/ask_tool.py       ask_user — a question with buttons
  tools/show_tool.py      show_files — open files or links in the viewer
  viewer.py               what the viewer may serve, and the /show routes
  tools/heartbeat_tool.py schedule / cancel / set_heartbeat — the agent books its own work
  tools/web_tool.py       web_search (SearXNG) and web_fetch
  tools/calendar_tool.py  calendar_events — read-only, via the gog CLI
  tools/lights_tool.py    lights — Tuya / Smart Life lights via the Tuya Cloud
  tools/ntfy_tool.py      the ntfy client outreach.py pushes through (not a
                          tool the model gets)
  web/                    the web chat client (index.html, PWA manifest, icon)
                          and the dashboard (dashboard.html)
scripts/basic_chat.py     interactive REPL chat client against a running instance
scripts/eval.py           scores a running instance on evals/cases.json
tests/                    pytest suite (no model or network needed)
workspace/                the agent's own space (persona files, notes, chat
                          logs, core memory, skills; runtime content, not source)
```

## Setup

Requires Python 3.14, [uv](https://docs.astral.sh/uv/), and a reachable
[Ollama](https://ollama.com) instance.

Three Ollama models are needed:

* the chat model named in `BASE_MODEL` (below),
* the terminal mode's model, `TERMINAL_MODEL` (`beam:cloud` unless set), and
* `bge-m3`, the embedding model long-term memory embeds every fact with —
  `ollama pull bge-m3`.

```sh
uv sync
```

Create a `.env` next to `pyproject.toml` (there is no checked-in example) and
fill in `BASE_MODEL` at minimum, and `AMADEUS_TOKEN` unless the port is only
reachable by you (see [Security](#security)). Everything else is optional; see
[Configuration](#configuration).

## Run

```sh
uv run amadeus-amth     # or: uv run python -m amadeus_amth
```

Serves on `http://127.0.0.2:8000`:

* `GET /` — the web chat client, mounted last so it does not swallow the API
  routes
* `GET /dashboard.html` — the dashboard (below)
* `GET /health` — liveness check
* `POST /chat` — takes `{"message": "..."}` and returns `{"response": "...",
  "options": [...]}`
* `POST /chat/stream` — the same exchange as Server-Sent Events, sent as it
  happens: `start` (the exchange id), `delta`, `replace`, `tools` and
  `tool_result` (for the tool cards), `approval`, `options` and `status`
  while the reply is written, then `done` with the finished reply (or
  `stopped`). The web UI uses this one. Send `Accept: text/event-stream`;
  without it the events come as NDJSON (one JSON object per line), the format
  older cached copies of the UI read. `regenerate: true` answers the last
  message again; `ephemeral: true` leaves no trace (the eval harness).
* `POST /chat/<id>/cancel` — the stop button
* `GET /events` — Server-Sent Events for everything the server says unasked:
  proactive messages, settings changes, finished beats
* `GET /history?day=YYYY-MM-DD`, `/history/days`, `/history/search?q=` —
  past conversations
* `/memory/long-term[/<id>]`, `PUT /memory/core`, `/followups/<id>`,
  `/approvals[/<id>]`, `POST /feedback` — what the dashboard and the chat's
  buttons call

Open `http://127.0.0.2:8000/` in a browser for the web UI. To chat from a
terminal instead:

```sh
uv run python scripts/basic_chat.py
```

— an interactive loop: type a message, get a reply, Ctrl-C to exit. It sends
`AMADEUS_TOKEN` when set; `AMADEUS_URL` points it at another server.

## Security

The agent can run shell commands, so the API is guarded:

* **`AMADEUS_TOKEN`** — a shared secret. When set, everything except
  `/health` and `/login` needs it: scripts send `Authorization: Bearer
  <token>`, and the browser signs in once at `/login`, which sets a
  long-lived HttpOnly cookie (so the PWA and the event stream work too). Unset, the server logs a warning at startup.
* **Cross-site requests are refused**, token or not: a POST, PUT or DELETE
  whose `Origin` is neither the server itself nor listed in
  `AMADEUS_ALLOWED_ORIGINS` gets a 403, so no other web page open in your
  browser can drive the agent. CORS is only switched on for the listed
  origins.

## Persona

`IDENTITY.md`, `SOUL.md` and `USER.md` in the workspace say who the agent is
and who it works for. They are checked when the agent starts (the console
logs which loaded, and from where) and re-read at the start of every run:
each chat, heartbeat beat, routine and memory consolidation. An edit lands
without a restart. While any of them is missing, the agent asks the user to
fill it in.

The agent's name comes from the `Name:` line in `IDENTITY.md`; nothing else
hardcodes it. The default system prompt names no one, and the web UI, the
dashboard, the sign-in page and phone notifications all take the persona's
name (falling back to "Amadeus"). A `SYSTEM_PROMPT` in `.env` replaces the
default; keep names out of it, or it will argue with `IDENTITY.md`.

The persona files set the voice; the built-in conversation style sets length
and shape. Persona quirks (an emoji, a catchphrase) are treated as seasoning
rather than a checklist on every message.

## Interim messages

When the model writes something before going back to its tools ("let me
check that"), the web UI keeps it as a small, muted message above the reply,
and it is logged so it is still there after a reload. It is left out of the
agent's short-term memory and out of sleep-time consolidation, so it costs no
context in later exchanges.

## Message-first

Amadeus starts conversations as well as answering them. A heartbeat that
notices something, a routine, or the agent's `send_message` tool posts a
message that:

* lands in today's chat log (marked, so the UI shows it as **reached out**),
* appears live in every open web client through `GET /events`, and
* is pushed to the phone through ntfy when no client has the chat open. The
  web UI only listens while its tab is visible, so a backgrounded tab never
  swallows a message.

Overnight (`QUIET_HOURS`, default `23-7`) only messages the agent marks
urgent get through. Replies themselves are written like texts: the one thing
that matters first, the details on request.

## Scheduled tasks

Anything the agent means to do later goes through one tool, `schedule`:

* **once at a time** — "interview Thursday at 2" becomes a check-in for just
  after it;
* **once in N minutes** — "see if the build finished in 20 minutes";
* **every N minutes until cancelled** — "watch the Claude Code session in
  tmux every 5 minutes and keep it moving until I say stop".

They are kept in `workspace/state/followups.json` and listed, with their ids,
in the system prompt, so a chat knows what is booked. The heartbeat wakes when
one falls due and runs a full beat for it, quiet hours and the pre-check
notwithstanding (`send_message` still holds non-urgent pushes back at night).
After that beat a one-off is closed, with the beat's log line as its outcome;
a repeating one is rebooked and handed that log line on its next run, since
beats don't keep their own conversation. `cancel` stops one; the dashboard
lists them and can drop one.

Words alone are forgotten, so a promise of later action ("I'll check back on
it", "every ten minutes") has to be booked. A chat reply that makes one with
no `schedule` call behind it is sent back once to be booked; so is a message
a beat or routine sent the user, if that run booked nothing.

## Heartbeat

While the server runs, `heartbeat.py` can wake the agent every
`HEARTBEAT_MINUTES` (default 60) with the housekeeping prompt and some
context: the time, how long the user has been quiet, when it last reached
out, the text of its last few unprompted messages (so it doesn't repeat
itself), questions it asked them that are still unanswered (30 minutes to
48 hours old), what the last full beat did, any scheduled tasks due, and
(when gog is set up) the calendar for today and tomorrow. The agent decides for itself whether to
tidy up, file something in memory, or message the user.

Most beats have nothing to do, so a beat is cheap until it isn't:

* **Quiet hours skip it**, unless a scheduled task is due (or you pressed
  "Run a beat now").
* **A pre-check runs first**: one structured, tool-free call that sees the
  core memory, scheduled tasks, the calendar and the end of the conversation and answers
  "worth a full run?". Skipped beats are logged with the reason. A beat
  with a task due, a booked beat, or one more than three hours after the
  last full run always runs in full. `BEAT_TRIAGE=0` turns the pre-check off.

Beats and routines run on a copy of the conversation and leave it as it was;
only the messages they actually sent the user are added to it (as
`(reached out HH:MM) …`), so a reply to one doesn't arrive out of nowhere.

The pace is adjustable:

* **Settings → Heartbeat** sets the interval.
* The agent paces itself with `set_heartbeat` (faster on a busy day, slower
  overnight); specific jobs go through `schedule` instead.
* Untick **Let Amadeus change its own heartbeat** and `set_heartbeat`
  becomes a request instead: the user is messaged, and can apply or dismiss
  it in Settings.

Unlike the other settings, the heartbeat's are saved to
`workspace/state/heartbeat.json`, since the agent changes them itself.

### Routines

Two routines run at fixed times in `AMADEUS_TIMEZONE`, each following a
playbook in `workspace/skills`, and their reply is sent as a message (and
pushed to the phone):

* **Morning brief** (daily, `MORNING_BRIEF_TIME`, default `07:30`) —
  calendar, deadlines from core and long-term memory, plan files, and
  optionally tasks and an inbox verdict.
* **Weekly digest** (Sundays, `WEEKLY_DIGEST_TIME`, default `18:00`) — the
  week in review plus a calendar-aware plan for next week, saved as a file.

A routine missed while the server was down still runs if it comes back
within three hours. Either can be run by hand from the dashboard.

## Memory

Four layers:

* **Short-term** (`memory/str_memory.py`) — the current conversation,
  measured in characters (`STR_MEMORY_CHARS`, default 60,000 ≈ 15k tokens)
  rather than messages. What is kept of a finished exchange is compacted:
  tool results and long tool arguments are cut to a preview, reasoning is
  dropped, and a message with a big attachment inlined keeps its opening.
  Past the budget, the older part is summarised in the background and the
  latest exchanges (about a third of the budget) stay word for word. Each
  user message is timestamped in the user's timezone. On startup it is
  re-seeded from today's chat log, so a restart doesn't wipe the thread.
* **Core** (`memory/core_memory.py`) — `workspace/CORE_MEMORY.md`, a short
  note pinned into every system prompt: who the user is right now, what
  they're working towards, upcoming deadlines. The agent edits it with its
  file tools; consolidation rewrites it. A rewrite by consolidation or the
  dashboard keeps the version before it: the last ten in
  `workspace/state/core_memory_history/`, the latest as `CORE_MEMORY.md.bak`.
* **Long-term** (`memory/lt_memory.py`) — durable facts in ChromaDB,
  embedded with `bge-m3` (through `OLLAMA_HOST`, like the chat model).
  Relevant memories (with their dates) are sent with every message but not
  saved into the conversation, so they don't pile up in context. A short
  message ("yes, do that") is looked up together with the end of the reply
  it answers. The agent can save, search and delete through `save_memory` /
  `retrieve_memory` / `forget_memory`; the dashboard can browse, edit and
  delete them too. A new memory that says nearly the same as an existing one
  replaces it instead of piling up beside it, and weak matches are dropped
  from searches. `AMADEUS_MEMORY_DIR` moves the store.
* **Sleep-time consolidation** (`memory/sleep_time.py`) — after Letta's
  "Sleep-time Compute": on a beat once the user has been quiet for
  `CONSOLIDATE_AFTER_IDLE_MINUTES` (default 20), one structured model call
  re-reads the conversation since the last pass, and any 👍 / 👎 given on
  replies, rewrites core memory (lessons from ratings go under "How they
  like replies"), files new durable facts in long-term memory, and books a
  check-in 24 hours before each future deadline it reads about (a date with
  no time counts as 23:59; the morning of it is the brief's). A check-in is
  never booked twice, follows a deadline that moves, and is skipped when it
  would be under an hour away or a task the agent booked is already due
  within an hour of it.

Once a week, on a quiet beat, a **memory review** (`memory/review.py`) reads
the long-term memories most likely to be stale (saved over a month ago, or
naming a date already past; 40 at most) and suggests which to forget, and why.
It is a dry run: nothing is deleted. The suggestions go to
`workspace/state/memory_review.json` to act on from the dashboard;
`MEMORY_REVIEW=0` turns it off.

## Skills

Playbooks the agent reads before a kind of task: `workspace/skills/<name>/SKILL.md`,
each with a `name` and `description` in its front matter. Only that index goes
into the system prompt; the agent reads a full playbook when it needs it, and
can improve playbooks or write new ones. The ones in `seed_skills/` are
copied in at startup where missing and never overwrite an edited copy:
`note-formats`, `coaching-patterns`, `morning-brief`, `weekly-digest`,
`weekly-planner` and `research-report`.

## Chat modes

Settings → Chat mode picks who answers the next message:

* **Full agent** — `BASE_MODEL` with every tool: files, terminal, memory,
  messaging, heartbeat, web and calendar.
* **Terminal** — `TERMINAL_MODEL` with the terminal tools only.
* **Research** — `RESEARCH_MODEL` with web, file and memory tools. Follows
  the `research-report` playbook: sub-questions, several independent
  sources read in full, and a cited Markdown report in `research/`. Gets up
  to 40 tool rounds whatever the iteration setting.
* **DeepThink** — `DEEPTHINK_MODEL`, no tools: three drafts from different
  angles in parallel, a judge that accepts them or sends back a critique for
  another round, then one final reply written from the best of them.

All modes share the same short-term conversation and long-term memory
lookup, so switching mid-conversation keeps the thread. The choice lives in
memory like the other server settings and goes back to the full agent on
restart. The heartbeat and routines always run as the full agent.

## Web UI

* **Mode pill** beside the message box switches the chat mode in one tap.
* **Stop** replaces the send button while a reply is being written.
* **Tool cards**: each round of tool calls shows above the reply,
  collapsed, with its arguments and result.
* **Buttons for answers**: when the agent asks you to pick (`ask_user`), the
  options appear under its question; when a command needs approval, an
  Approve / Deny card does. Either way your answer goes back as a message.
* **▲ / ▼** on every reply (a thumbs down asks what was off), **↻** on the
  last one to answer it again.
* **Viewer**: when the agent shows you something (`show_files`), it opens in a
  popup with a tab per file: images and GIFs, video, audio, PDF, Markdown and
  LaTeX (maths by KaTeX), CSV as a table, text and code. A card under the
  reply reopens it, after a reload too. See [Viewer](#viewer).
* **History** (sidebar): every day's conversation, read-only, and a search
  across all of them.
* Errors are explained in plain words, and a lost session sends you to sign in.

## Local extensions

`AMADEUS_EXTENSIONS` in `.env` points at add-ons that live outside the repo,
for tools and integrations that only make sense on one machine. Each is
imported at startup and can add agent tools (`SCHEMAS` / `FUNCTIONS`), a
system-prompt section, routes (`router`), sidebar links, dashboard
connections, extra fields on a `/chat` response (`on_reply`), and a script
the web UI runs after `app.js` (`web_script`, served as `/extensions.js`;
the `extensionHooks` lists at the top of `app.js` are its hook points). A
broken extension is logged and skipped. See `extensions.py` for the details.

## Viewer

Ask to see something ("show me my week 7 DB notes") and the agent finds it
with its file tools, then calls `show_files` with the paths: workspace files,
whole folders (notes first, then images, video, audio), or http(s) links to
images, video or PDFs. The web client opens a popup with one tab per item;
the arrow keys switch tabs and Esc closes it. A shown Markdown or LaTeX file
can embed images by relative path.

LaTeX is rendered in the browser: KaTeX for the maths, and sections, lists,
emphasis, tables and figures turned into the same Markdown the chat uses.
Custom macros and page layout are dropped; the Source button shows the
`.tex` as written. PDFs use the browser's own viewer, so on phones that
can't show one inline the tab offers "Open in a new tab" instead.

The browser never names a file on disk: `GET /show/<id>/<n>` serves only
what the agent showed (saved in `workspace/state/shown.json`, the last 300),
from the workspace or a folder listed in `AMADEUS_SHOW_ROOTS`. Video and
audio are served with range requests, so they seek.

## Dashboard

`/dashboard.html` (linked from the sidebar) shows the heartbeat (last beat,
last full run, whether the pre-check is on, quiet hours), the routines and
when they next run, today's activity, the messages the agent started, the
heartbeat log, scheduled tasks (with Drop), commands waiting for approval, reply
ratings, memory (how full the conversation is, last consolidation, an
editable core memory, and a browser to edit or delete long-term memories),
the skills, which optional connections are configured, and the persona
(name, any missing files, the workspace path). It polls rather than listening
on `/events`, so leaving it open doesn't stop messages reaching the phone.

## Tests and evals

```sh
uv run pytest                      # the suite; no model, network or Ollama needed
uv run python scripts/eval.py      # score a running instance on evals/cases.json
```

The tests cover the agent loop against a scripted model (what is committed,
what is sent, `ask_user`, approvals, stop, heartbeats), the heartbeat's
decisions, memory budgeting and condensing, long-term memory editing, the
chat log, scheduled tasks, the terminal approval rules, the file tools and the
HTTP guard.

The eval harness sends each case with `ephemeral: true` (nothing logged or
kept) and checks reply length, preambles, Markdown in chat replies, expected
text and which tools were called. Cases that change state are skipped unless
`--side-effects` is given. Run it before and after a prompt or model change;
`--json out.json` keeps the replies to read for tone.

## Web search

`web_search` queries a self-hosted [SearXNG](https://docs.searxng.org)
instance at `SEARXNG_URL`. Enable its JSON API in SearXNG's `settings.yml`:

```yaml
search:
  formats:
    - html
    - json
```

`web_fetch` reads a page as plain text. Both retry with backoff on timeouts,
dropped connections, 429s and 5xx responses. If the SearXNG hostname is a
Tailscale MagicDNS name that won't resolve, the host is looked up with
`tailscale ip -4` and the request goes to its tailnet IP (plain-http services).

## Calendar

`calendar_events` reads Google Calendar through the
[gog](https://github.com/openclaw/gogcli) CLI, always with `--readonly`.
Install and authenticate gog on the server and set `GOG_ACCOUNT` (and
`GOG_KEYRING_PASSWORD` if your keyring needs one) in `.env`; the tool finds
gog on `PATH` or in `~/.local/bin`, or wherever `GOG_BIN` points. Without it,
the tool reports that the calendar is unavailable and the routines carry on.

## Lights

One tool, `lights(action, …)`, controls Tuya / Smart Life
lights (Calex and other Tuya-based brands) through the Tuya Cloud API, via
[tinytuya](https://github.com/jasonacox/tinytuya). The model works in names,
percentages and colour names; each light's own value ranges come from its
function list. A name matches every light containing it ("bedroom"),
`bulb`/`strip` pick lights by kind, and `all` means every light.

Its actions dispatch to the functions in `lights_tool.py`. `set`
(`lights_set`) does on/off, brightness, colour, white temperature, preset moods
(night, cosy, relax, reading, focus, bright, movie, sunset, romantic) and an
off-timer kept on the light itself. `effect` (`lights_effect`) fades or jumps through
colours on lights that take custom scenes (`scene_data_v2`, e.g. the Calex
A60 bulb); a light without them, like the Calex RGBIC strip, can only resume
the effect last picked in its app. `play`/`save`/`delete` (`lights_animation`) keep a library of the
app's animations in `workspace/state/light_animations.json`: pick one in the
Calex app, ask the agent to save it under a name, and it can play it again
later by name. The strip's RGBIC animations live in a data point the standard
instruction set hides (`dreamlight_scene_mode`), so they're read and written
through Tuya's thing-model shadow API. The IoT Core service is a free trial on
platform.tuya.com: when it lapses, the tools report "IoT Core service
subscription has expired" until it is extended.

Setup: create a cloud project at [platform.tuya.com](https://platform.tuya.com)
(Smart Home, your data centre), link your Smart Life/Calex app account under
Devices → Link App Account, and put the project's Access ID and Secret in
`.env` as `TUYA_API_KEY` and `TUYA_API_SECRET`, with `TUYA_REGION` (`eu`,
`eu-w`, `us`, `us-e`, `in`, `sg` or `cn`). Check it with
`uv run python -c "from amadeus_amth.agent import load_dotenv; from amadeus_amth.tools.lights_tool import lights_list; print(lights_list())"`.
Without credentials the tools say the lights aren't set up.

## Configuration

All optional except `BASE_MODEL`:

| Variable | What it controls |
| --- | --- |
| `BASE_MODEL` | the Ollama chat model |
| `AMADEUS_TOKEN` | the access token for the API and the sign-in page; unset, the API is open |
| `AMADEUS_ALLOWED_ORIGINS` | comma-separated origins allowed to call the API cross-site (CORS); empty, only the server's own pages |
| `OLLAMA_HOST` | where Ollama is, for chat and embeddings alike (default `http://localhost:11434`) |
| `TERMINAL_MODEL` | the terminal chat mode's model (default `beam:cloud`) |
| `RESEARCH_MODEL` | Research mode's model (default `BASE_MODEL`) |
| `DEEPTHINK_MODEL` | DeepThink's model (default `BASE_MODEL`) |
| `SYSTEM_PROMPT` | the agent's base system prompt |
| `AMADEUS_SHOW_ROOTS` | extra folders the viewer may show files from, besides the workspace (comma-separated) |
| `AMADEUS_EXTENSIONS` | machine-local add-ons to load: Python files, folders of them, or package folders (see below) |
| `HOUSEKEEPING_PROMPT` | what each heartbeat beat sends the agent |
| `HEARTBEAT_MINUTES` | the starting heartbeat interval (default 60) |
| `AMADEUS_TIMEZONE` | the user's timezone, e.g. `Europe/London` (default: the server's) |
| `MORNING_BRIEF_TIME` | `HH:MM` for the morning brief (default `07:30`) |
| `WEEKLY_DIGEST_TIME` | `HH:MM` on Sundays for the weekly digest (default `18:00`) |
| `QUIET_HOURS` | e.g. `23-7`; only urgent messages get through. Blank turns it off |
| `CONSOLIDATE_AFTER_IDLE_MINUTES` | quiet time before memory consolidation (default 20) |
| `BEAT_TRIAGE` | `0` runs every beat in full instead of pre-checking it (default on) |
| `MEMORY_REVIEW` | `0` turns off the weekly dry-run review of long-term memory (default on) |
| `BEAT_CALENDAR` | `0` leaves today's and tomorrow's calendar out of beats and the pre-check (default on when gog is installed; fetched at most every 30 minutes, 10 s timeout) |
| `STR_MEMORY_CHARS` | the conversation's size budget in characters (default 60000) |
| `AMADEUS_MEMORY_DIR` | relocates the long-term memory store |
| `AMADEUS_CONFIRM_RISKY` | `0` lets risky terminal commands run without approval (default on) |
| `TOPIC_URL` | the ntfy topic URL for phone pushes |
| `SEARXNG_URL` | the SearXNG instance web_search uses |
| `GOG_BIN`, `GOG_ACCOUNT` | the gog CLI for the calendar |
| `TUYA_API_KEY`, `TUYA_API_SECRET`, `TUYA_REGION` | the Tuya cloud project for the lights (region default `eu`) |
| `AMADEUS_WORKSPACE` | relocates the directory the file tools are allowed to touch |
| `AMADEUS_TERMINAL_ACCESS` | terminal access level — see below |
| `MAX_ITERATIONS` | default tool rounds per message (default 20) |

## Terminal access

The agent can run shell commands on the host — one-shot with `run_command`, or
in a persistent bash session that keeps its working directory and environment
between calls: `terminal_run` (opens the session on first use; `exit` closes
it), `terminal_read` (new output, or with `screen` what it shows now) and
`terminal_send_keys` (typing, or a named key such as `C-c` or `Escape`). An
unknown session name lists the open ones.

With tmux installed, each session is a tmux session on Amadeus's own tmux
server (`-L amadeus`, separate from yours). `terminal_read` and
`terminal_send_keys` also work on your own tmux sessions, so the agent can
watch and talk to a Claude Code session you started; `terminal_run` never
runs commands in them.

Full-screen programs (Claude Code, editors) are read as a screen rather than
from the output log, and `terminal_read` with a long `wait` returns once the
screen stops changing, which is how the agent waits for Claude Code to finish
a turn. Multi-line messages go in as one bracketed paste, and `key` takes a
few named keys at once (`Escape Escape` clears Claude Code's input). The
`claude-code` skill (seeded into `workspace/skills`) is the agent's playbook:
starting it, talking to it, answering its menus, interrupting it, and
liaising with it over time with a repeating `schedule`. It keeps running when the server
restarts, so the agent can leave a long job going and check on it later, from
a chat or a heartbeat. You can watch it or take over with
`tmux -L amadeus attach -t <name>`. The dashboard's Terminals card lists the
open sessions with their attach commands. Without tmux, sessions are bash
processes on a pty that end with the server. At most four are open at once.

How much it may do is set by `ACCESS_LEVEL` in
`src/amadeus_amth/tools/terminal_linux.py`, or by `AMADEUS_TERMINAL_ACCESS` in
`.env`:

| Level | What it allows |
| --- | --- |
| `RESTRICTED` | An allowlist of read-only commands, run without a shell, inside the workspace only. No pipes, redirection or chaining. |
| `MEDIUM` | A full shell anywhere on the filesystem, minus anything that administers the box: sudo, package installs, service/user/firewall/mount changes, containers, writes into system directories. |
| `UNRESTRICTED` (the code's default) | Everything except a short list of irreversible commands — wiping `/`, formatting a disk, powering off — which are refused at every level. What `MEDIUM` refuses needs approval instead (below). |

At `MEDIUM` and `UNRESTRICTED`, commands that are often right but costly when
wrong need the user's approval first: recursive deletes, force-pushes,
`git reset --hard` / `git clean`, force-deleting a branch, killing processes
by name or with `-9`, `find -delete`, recursive `chmod`/`chown`, `dd`,
`truncate`. In a chat the command is refused with an Approve / Deny card
under the reply; approving allows that exact command once, for 15 minutes,
and tells the agent to run it again. On a heartbeat nobody can approve, so
it is simply refused. `AMADEUS_CONFIRM_RISKY=0` turns this off.

The levels are pattern checks on a command line: a guard rail against a
careless model, not a sandbox and not a security boundary. Anything determined
to get around them can (a variable, base64, a script file, an interpreter). The
real boundary has to come from the OS — run Amadeus as an unprivileged user
with no sudo rights, in a container, with nothing mounted it has no business
reaching.
