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
  app.py                  FastAPI app: chat, settings, SSE event stream,
                          dashboard data, and the web client mount
  agent.py                Amadeus — the model turn/tool-call loop and the chat
                          modes; streams every turn, and re-reads the persona
                          files before every run
  heartbeat.py            the heartbeat loop: beats, routines (morning brief,
                          weekly digest) and sleep-time consolidation
  outreach.py             messages Amadeus sends first: chat log, live web
                          clients, phone push
  chat_log.py             the daily chat log the UI and heartbeat read
  deepthink.py            DeepThink: parallel drafts, a judge, a retry
  skills.py               the skills index; seeds workspace/skills
  seed_skills/            the playbooks shipped with the code (SKILL.md files)
  models.py               request schemas
  memory/str_memory.py    short-term rolling conversation memory
  memory/lt_memory.py     LongTermMemory — durable facts in a local ChromaDB
                          store, embedded with bge-m3 via Ollama
  memory/core_memory.py   the pinned note that is always in context
  memory/sleep_time.py    sleep-time memory consolidation
  memory/semantic_memory/ ChromaDB's persistence directory (generated at
                          runtime, not source)
  tools/workspace_tool.py file tools (incl. grep_files), confined to the
                          workspace root
  tools/terminal_linux.py shell tools: one-shot commands and persistent
                          sessions, gated by ACCESS_LEVEL
  tools/tmux.py           the sessions as tmux sessions, when tmux is
                          installed (tmux_bashrc.sh is their rcfile)
  tools/memory_tool.py    save_memory / retrieve_memory
  tools/message_tool.py   send_message — message the user first
  tools/heartbeat_tool.py set_heartbeat / wake_me_in — the agent paces itself
  tools/web_tool.py       web_search (SearXNG) and web_fetch
  tools/calendar_tool.py  calendar_events — read-only, via the gog CLI
  tools/ntfy_tool.py      send_ntfy — phone push notifications
  web/                    the web chat client (index.html, PWA manifest, icon)
                          and the dashboard (dashboard.html)
scripts/basic_chat.py     interactive REPL chat client against a running instance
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
fill in `BASE_MODEL` at minimum. Everything else is optional; see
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
* `POST /chat` — takes `{"message": "..."}` and returns `{"response": "..."}`
* `POST /chat/stream` — the same exchange as Server-Sent Events, sent as it
  happens: `delta`, `replace`, `tools` and `status` while the reply is
  written, then `done` with the finished reply. The web UI uses this one.
  Send `Accept: text/event-stream`; without it the events come as NDJSON
  (one JSON object per line), the format older cached copies of the UI read.
* `GET /events` — Server-Sent Events for everything the server says unasked:
  proactive messages, settings changes, finished beats

A reply never waits for its voice: the clip is generated in the background,
and `GET /voice/<id>.mp3` holds the request until it is ready.

Open `http://127.0.0.2:8000/` in a browser for the web UI. To chat from a
terminal instead:

```sh
uv run python scripts/basic_chat.py
```

— an interactive loop: type a message, get a reply, Ctrl-C to exit.

## Persona

`IDENTITY.md`, `SOUL.md` and `USER.md` in the workspace say who Amadeus is
and who it works for. They are checked when the agent starts (the console
logs which loaded) and re-read at the start of every run: each chat,
heartbeat beat, routine and memory consolidation. An edit lands without a
restart. While any of them is missing, the agent asks the user to fill it in.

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

## Heartbeat

While the server runs, `heartbeat.py` wakes the agent every
`HEARTBEAT_MINUTES` (default 60) with the housekeeping prompt and a line of
context: the time, how long the user has been quiet, and when it last
reached out. The agent decides for itself whether to tidy up, file
something in memory, or message the user.

The pace is adjustable:

* **Settings → Heartbeat** sets the interval.
* The agent paces itself with `set_heartbeat` (faster on a busy day, slower
  overnight) and books a one-off early beat with `wake_me_in` ("check the
  build in 20 minutes").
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

* **Short-term** (`memory/str_memory.py`) — a rolling window of the current
  conversation, condensed when it fills. Each user message is timestamped.
* **Core** (`memory/core_memory.py`) — `workspace/CORE_MEMORY.md`, a short
  note pinned into every system prompt: who the user is right now, what
  they're working towards, upcoming deadlines. The agent edits it with its
  file tools; consolidation rewrites it.
* **Long-term** (`memory/lt_memory.py`) — durable facts in ChromaDB,
  embedded with `bge-m3`. Relevant memories (with their dates) are injected
  ahead of every message, and the agent can save and search through
  `save_memory` / `retrieve_memory`. A new memory that says nearly the same
  as an existing one replaces it instead of piling up beside it, and weak
  matches are dropped from searches.
* **Sleep-time consolidation** (`memory/sleep_time.py`) — after Letta's
  "Sleep-time Compute": on a beat once the user has been quiet for
  `CONSOLIDATE_AFTER_IDLE_MINUTES` (default 20), one structured model call
  re-reads the conversation since the last pass, rewrites core memory, and
  files new durable facts in long-term memory.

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

## Dashboard

`/dashboard.html` (linked from the sidebar) shows the heartbeat and its last
beat, the routines and when they next run, today's activity, the messages
Amadeus started, the heartbeat log, memory (long-term count, last
consolidation, the core memory itself), the skills, and which optional
connections are configured. It polls rather than listening on `/events`, so
leaving it open doesn't stop messages reaching the phone.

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

## Configuration

All optional except `BASE_MODEL`:

| Variable | What it controls |
| --- | --- |
| `BASE_MODEL` | the Ollama chat model |
| `TERMINAL_MODEL` | the terminal chat mode's model (default `beam:cloud`) |
| `RESEARCH_MODEL` | Research mode's model (default `BASE_MODEL`) |
| `DEEPTHINK_MODEL` | DeepThink's model (default `BASE_MODEL`) |
| `SYSTEM_PROMPT` | the agent's base system prompt |
| `VOICE_ID` | the ElevenLabs voice replies are spoken in — required for voice |
| `TAGGING_PROMPT` | system prompt for the beam call that tags a reply for speech; unset, replies are spoken untagged |
| `HOUSEKEEPING_PROMPT` | what each heartbeat beat sends the agent |
| `HEARTBEAT_MINUTES` | the starting heartbeat interval (default 60) |
| `AMADEUS_TIMEZONE` | the user's timezone, e.g. `Europe/London` (default: the server's) |
| `MORNING_BRIEF_TIME` | `HH:MM` for the morning brief (default `07:30`) |
| `WEEKLY_DIGEST_TIME` | `HH:MM` on Sundays for the weekly digest (default `18:00`) |
| `QUIET_HOURS` | e.g. `23-7`; only urgent messages get through. Blank turns it off |
| `CONSOLIDATE_AFTER_IDLE_MINUTES` | quiet time before memory consolidation (default 20) |
| `TOPIC_URL` | the ntfy topic URL for phone pushes |
| `SEARXNG_URL` | the SearXNG instance web_search uses |
| `GOG_BIN`, `GOG_ACCOUNT` | the gog CLI for the calendar |
| `AMADEUS_WORKSPACE` | relocates the directory the file tools are allowed to touch |
| `AMADEUS_TERMINAL_ACCESS` | terminal access level — see below |
| `MAX_ITERATIONS` | default tool rounds per message (default 20) |

## Terminal access

The agent can run shell commands on the host — one-shot with `run_command`, or
in a persistent bash session on a pty (`terminal_open`, `terminal_run`,
`terminal_read`, `terminal_send_keys`, `terminal_interrupt`, `terminal_list`,
`terminal_close`) that keeps its working directory and environment between
calls.

With tmux installed, each session is a tmux session on Amadeus's own tmux
server (`-L amadeus`, separate from yours). It keeps running when the server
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
| `MEDIUM` (default) | A full shell anywhere on the filesystem, minus anything that administers the box: sudo, package installs, service/user/firewall/mount changes, containers, writes into system directories. |
| `UNRESTRICTED` | Everything except a short list of irreversible commands — wiping `/`, formatting a disk, powering off — which are refused at every level. |

The levels are pattern checks on a command line: a guard rail against a
careless model, not a sandbox and not a security boundary. Anything determined
to get around them can (a variable, base64, a script file, an interpreter). The
real boundary has to come from the OS — run Amadeus as an unprivileged user
with no sudo rights, in a container, with nothing mounted it has no business
reaching.
