import asyncio
import contextlib
import hashlib
import hmac
import json
import os
import re
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import (
    approvals, emotion, extensions, feedback, followups, gen_voice, outreach, quick_links, skills,
    uploads,
)
from .agent import (
    MAX_ITERATIONS_LIMIT,
    MIN_ITERATIONS,
    Amadeus,
    DEFAULT_HOUSEKEEPING_PROMPT,
)
from .chat_log import (
    HOUSEKEEPING_MARK,
    INTERIM_MARK,
    append_log,
    drop_last_reply,
    list_days,
    read_log,
    search as search_log,
    today_log,
)
from .heartbeat import ROUTINES
from .memory import core_memory
from .models import (
    ApprovalDecision,
    ApprovalModeRequest,
    ChatModeRequest,
    ChatRequest,
    CoreMemoryRequest,
    FeedbackRequest,
    HeartbeatAnswerRequest,
    HeartbeatRequest,
    HousekeepingPromptRequest,
    MaxIterationsRequest,
    MemoryTextRequest,
)
from .persona import persona_name, read_persona
from .tools import calendar_tool, terminal_linux, web_tool
from .tools.workspace_tool import WORKSPACE_ROOT

WEB_DIR = Path(__file__).parent / "web"
VOICE_PATH = WORKSPACE_ROOT.parent / "voice" / "output.mp3"

# How often an idle /events stream sends a comment line. It keeps proxies
# from closing a quiet connection, and lets the server notice a client that
# vanished without saying goodbye.
KEEPALIVE_SECONDS = 25

# ---- who may talk to this server ----
#
# The agent can run shell commands, so an open API is an open shell. Two
# layers keep it closed:
#
#   * AMADEUS_TOKEN: a shared secret. Set, every route but /health and /login
#     needs it, as `Authorization: Bearer <token>` (scripts) or the cookie
#     /login sets (the browser, the PWA, EventSource and <audio> included).
#   * Cross-site requests are refused outright, token or not: a POST whose
#     Origin is neither this server nor listed in AMADEUS_ALLOWED_ORIGINS
#     never reaches a route. That alone stops any other web page open in the
#     user's browser from driving the agent through it. CORS is only enabled
#     for the listed origins (the old allow_origins=["*"] is gone).
TOKEN = (os.getenv("AMADEUS_TOKEN") or "").strip()
ALLOWED_ORIGINS = [o.strip().rstrip("/") for o in (os.getenv("AMADEUS_ALLOWED_ORIGINS") or "").split(",") if o.strip()]
COOKIE = "amadeus_session"
# Reachable without the token: the liveness check, and the way in.
OPEN_PATHS = {"/health", "/login", "/icon.svg", "/manifest.json"}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

if not TOKEN:
    print("[app] AMADEUS_TOKEN is not set: anyone who can reach this port can use "
          "the agent (and its terminal). Set it in .env unless the port is private.")


def sse(event: dict) -> str:
    """One Server-Sent Event carrying `event` as JSON."""
    return f"data: {json.dumps(event)}\n\n"


# A proxy in front (nginx and friends) buffers responses by default, which
# would hold every event back until the stream ended.
SSE_HEADERS = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    ### Startup Tasks ###
    today_log()
    app.state.agent = Amadeus()
    # The heartbeat loop: beats, follow-ups, routines and sleep-time
    # consolidation (heartbeat.py).
    task = asyncio.create_task(app.state.agent.heartbeat.run(app.state.agent))
    # In the background: the server takes requests while it loads.
    warm = asyncio.create_task(asyncio.to_thread(app.state.agent.lt_mem.warm))
    yield  # Signal that the application has started

    #### Shutdown Tasks ###
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    with contextlib.suppress(Exception):
        await warm


app = FastAPI(lifespan=lifespan)
app.include_router(uploads.router)
app.include_router(emotion.router)
app.include_router(quick_links.router)
# Local add-ons (extensions.py) may bring their own routes.
for _router in extensions.routers():
    app.include_router(_router)

if ALLOWED_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=ALLOWED_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )


def _same_origin(origin: str, request: Request) -> bool:
    host = urlsplit(origin).netloc
    return host in {request.headers.get("host"), request.headers.get("x-forwarded-host")}


def _supplied_token(request: Request) -> str:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    return request.headers.get("x-amadeus-token") or request.cookies.get(COOKIE) or ""


@app.middleware("http")
async def guard(request: Request, call_next):
    if request.method not in SAFE_METHODS:
        origin = request.headers.get("origin")
        if origin and origin.rstrip("/") not in ALLOWED_ORIGINS and not _same_origin(origin, request):
            return JSONResponse({"detail": "Cross-site request refused."}, status_code=403)
    if TOKEN and request.url.path not in OPEN_PATHS:
        if not hmac.compare_digest(_supplied_token(request).encode(), TOKEN.encode()):
            if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
                return RedirectResponse("/login", status_code=303)
            return JSONResponse({"detail": "Sign in first."}, status_code=401)
    return await call_next(request)


LOGIN_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Sign in</title>
<style>body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#060409;color:#e8e2f7;
font:15px/1.5 ui-sans-serif,system-ui,sans-serif}}form{{display:grid;gap:12px;width:min(320px,90vw)}}
input,button{{font:inherit;padding:10px 12px;border:1px solid #3d2b66;background:#0d0916;color:inherit}}
button{{background:#a855f7;border-color:#a855f7;color:#fff;cursor:pointer}}p{{margin:0;color:#ff6b7a}}
h1{{margin:0;font:600 14px/1 ui-monospace,monospace;letter-spacing:.2em}}</style></head><body>
<form method="post" action="/login"><h1>{name}</h1>
<input type="password" name="token" placeholder="Access token" autofocus autocomplete="current-password">
<button>Sign in</button>{error}</form></body></html>"""


@app.get("/login", include_in_schema=False)
def login_page():
    if not TOKEN:
        return RedirectResponse("/", status_code=303)
    return HTMLResponse(LOGIN_PAGE.format(name=persona_name().upper(), error=""))


@app.post("/login", include_in_schema=False)
async def login(request: Request):
    supplied = (parse_qs((await request.body()).decode("utf-8", "replace")).get("token") or [""])[0].strip()
    if not TOKEN or not hmac.compare_digest(supplied.encode(), TOKEN.encode()):
        await asyncio.sleep(1)  # slows guessing down
        return HTMLResponse(
            LOGIN_PAGE.format(name=persona_name().upper(), error="<p>That isn't it.</p>"), status_code=401
        )
    response = RedirectResponse("/", status_code=303)
    # Lax rather than Strict so opening the app from a phone notification
    # link still carries the cookie; cross-site POSTs never do.
    response.set_cookie(
        COOKIE, TOKEN, max_age=365 * 24 * 3600, httponly=True, samesite="lax",
        secure=request.url.scheme == "https",
    )
    return response


# ---- chatting ----

# Exchanges running for /chat/stream, by id. Each runs as its own task rather
# than inside the response, so a browser dropping the connection mid-reply (a
# phone locking, a tab closing) does not cancel it: the reply is still
# committed and logged, and turns up from /history on the next load. The stop
# button cancels one by id. Held here because the event loop keeps only weak
# references to tasks.
_streaming: dict[str, asyncio.Task] = {}


async def run_chat(request: ChatRequest, on_event=None) -> dict:
    """One exchange, for /chat and /chat/stream alike: log it, answer it, and
    point at the reply's voice."""
    agent = app.state.agent
    log = not request.ephemeral
    if request.regenerate:
        # The old reply goes from both the conversation and the log; the
        # user's message is already in both.
        agent.str_mem.drop_last_exchange()
        if log:
            drop_last_reply()
    elif log:
        attached = "".join(f"\n📎 {name}" for name in request.files)
        append_log("User", request.message + attached)
    # Extracting an attachment's text (a PDF especially) is blocking work.
    message = await asyncio.to_thread(uploads.attach, request.message, request.files)
    images = uploads.images(request.files)

    extras = {}

    def relay(event):
        # Interim messages go in the log as they happen, so the chat shows
        # them in place after a reload too.
        if event["type"] == "note" and log:
            append_log("Amadeus", f"{INTERIM_MARK} {event['text']}")
        if event["type"] == "options":
            extras["options"] = event["options"]
        if on_event is not None:
            on_event(event)

    try:
        reply = await agent.chat(
            message, speak=request.speak, on_event=relay,
            commit=not request.ephemeral, interactive=True, images=images,
        )
    except asyncio.CancelledError:
        if log:
            append_log("Amadeus", f"{INTERIM_MARK} (stopped before finishing)")
        raise
    if log:
        append_log("Amadeus", reply, options=extras.get("options"))
    # Point at this reply's own clip, not output.mp3: when voice generation
    # fails or a path returns without speaking, output.mp3 still holds the
    # previous reply, and the UI would play that as if it were this one. The
    # clip is usually still being generated at this point — the text no
    # longer waits for its voice — and GET /voice/<id>.mp3 waits for it.
    audio = None
    if request.speak:
        clip_id = gen_voice.voice_id_for(reply)
        if gen_voice.has_clip(clip_id):
            audio = f"/voice/{clip_id}.mp3"
    return {"response": reply, "audio": audio, "options": extras.get("options") or []}


@app.post("/chat")
async def chat(request: ChatRequest):
    return await run_chat(request)


@app.post("/chat/stream")
async def chat_stream(request: ChatRequest, http_request: Request):
    """/chat as it happens, as Server-Sent Events: one `data: {json}` event
    per change.

    {"type": "start", "id"}         the exchange's id, for POST /chat/<id>/cancel
    {"type": "delta", "text"}       more of the reply being written
    {"type": "replace", "text"}     the reply so far, rewritten from scratch
    {"type": "note", "text"}        that turn's text, which was not the reply:
                                    an interim message, kept in the chat
    {"type": "tools", "names", "calls"}   that turn ended in tool calls, now
                                    running; calls = [{"id", "name", "args"}]
    {"type": "tool_result", "id", "name", "ok", "result"}   one call finished
    {"type": "approval", "id", "command", "reason"}   a command waits for an OK
    {"type": "options", "options"}  the reply asks the user to pick one
    {"type": "status", "text"}      what the agent is doing while no reply text
                                    exists yet ("thinking", a DeepThink stage)
    {"type": "done", "response", "audio", "options"}   the finished reply
    {"type": "stopped"}             the user stopped it
    {"type": "error", "message"}    the exchange failed

    Sent as SSE to a client that asks for it (Accept: text/event-stream);
    otherwise as NDJSON, one event per line, which is what web clients from
    before the switch to SSE still expect.
    """
    events = asyncio.Queue()
    exchange_id = secrets.token_hex(6)

    async def run():
        try:
            result = await run_chat(request, on_event=events.put_nowait)
        except asyncio.CancelledError:
            events.put_nowait({"type": "stopped"})
        except Exception as e:
            print(f"[chat] Streamed exchange failed: {e!r}")
            events.put_nowait({
                "type": "error",
                "message": "Something went wrong on my side. The details are in the server log.",
            })
        else:
            events.put_nowait({"type": "done", **result})

    events.put_nowait({"type": "start", "id": exchange_id})
    task = asyncio.create_task(run())
    _streaming[exchange_id] = task
    task.add_done_callback(lambda _: _streaming.pop(exchange_id, None))

    # The current app.js asks for text/event-stream. A request that doesn't
    # comes from an app.js the browser cached before this endpoint switched
    # from NDJSON to SSE: it would choke on "data:" lines, so it gets the
    # NDJSON it understands, plus a header telling the browser to drop its
    # cache so the next load fetches the current page.
    legacy = "text/event-stream" not in http_request.headers.get("accept", "")
    frame = (lambda event: json.dumps(event) + "\n") if legacy else sse

    async def stream():
        while True:
            event = await events.get()
            yield frame(event)
            if event["type"] in ("done", "error", "stopped"):
                return

    if legacy:
        return StreamingResponse(
            stream(),
            media_type="application/x-ndjson",
            headers={**SSE_HEADERS, "Clear-Site-Data": '"cache"'},
        )
    return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)


@app.post("/chat/{exchange_id}/cancel")
def cancel_chat(exchange_id: str):
    """The stop button. Tools already running in a worker thread finish in the
    background; nothing after them runs."""
    task = _streaming.get(exchange_id)
    if task is None or task.done():
        return {"cancelled": False}
    task.cancel()
    return {"cancelled": True}


@app.get("/events")
async def event_stream():
    """Everything the server says without being asked, as Server-Sent Events:

    {"type": "message", "text", "time"}   Amadeus reaching out (outreach.py)
    {"type": "settings"}                  a setting changed, e.g. the agent
                                          re-paced its heartbeat
    {"type": "heartbeat"}                 a beat finished

    While at least one client is connected, a proactive message is shown
    here instead of being pushed to the phone.
    """
    queue = outreach.subscribe()

    async def stream():
        try:
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), KEEPALIVE_SECONDS)
                except TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                yield sse(event)
        finally:
            # Runs when the client goes away and the response is cancelled.
            outreach.unsubscribe(queue)

    return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)


# ---- answers to things the agent asked ----

@app.post("/approvals/all")
def approve_all():
    """"Approve all" on a card: every open request, plus anything else risky
    for the next APPROVAL_TTL, without another card."""
    approved = approvals.approve_all()
    outreach.broadcast({"type": "settings"})
    return {"approved": approved, "until": approvals.allow_all_until()}


@app.post("/approvals/{request_id}")
def decide_approval(request_id: str, decision: ApprovalDecision):
    """Approve or deny a risky command (approvals.py). The UI then tells the
    agent in a chat message, and an approved command runs on its next try."""
    entry = approvals.decide(request_id, decision.approve)
    if entry is None:
        raise HTTPException(404, "That request has expired. Ask again if it's still needed.")
    return {"command": entry["command"], "approved": entry["approved"]}


@app.get("/approvals")
def list_approvals():
    return {"pending": approvals.pending()}


@app.post("/feedback")
def give_feedback(request: FeedbackRequest):
    feedback.record(request.rating, request.text, request.prompt, request.note)
    return {"ok": True}


# ---- voice ----

class ReplayRequest(BaseModel):
    text: str


@app.post("/voice/replay")
async def voice_replay(request: ReplayRequest):
    """Audio for a reply the user wants to hear again. Clips of the last few
    spoken replies are cached, so those cost nothing; anything else is
    generated once and then cached too."""
    text = request.text.strip()
    if not text:
        return {"error": "Nothing to speak."}
    # A reply whose voice is still on its way joins that generation instead
    # of paying for a second one.
    clip_id = gen_voice.speak(text)
    if await gen_voice.clip_path(clip_id) is None:
        return {"error": "Voice generation failed."}
    return {"audio": f"/voice/{clip_id}.mp3"}


@app.get("/voice/output.mp3")
def voice_output():
    if not VOICE_PATH.is_file():
        return {"error": "No generated voice is available."}
    return FileResponse(VOICE_PATH, media_type="audio/mpeg")


@app.get("/voice/{clip_id}.mp3")
async def voice_clip(clip_id: str):
    if not re.fullmatch(r"[0-9a-f]{16}", clip_id):
        return {"error": "No generated voice is available."}
    # A reply's clip is asked for the moment its text arrives, usually before
    # the clip is finished; the request waits for it rather than failing.
    path = await gen_voice.clip_path(clip_id)
    if path is None:
        return {"error": "No generated voice is available."}
    return FileResponse(path, media_type="audio/mpeg")


@app.get("/health")
def health():
    return {"message": "Amadeus is operational"}


# ---- settings ----

def settings_payload() -> dict:
    """The whole settings state, so every write can hand the UI a fresh copy."""
    agent = app.state.agent
    return {
        "persona": {"name": persona_name()},
        "max_iterations": agent.max_iterations,
        "min_iterations": MIN_ITERATIONS,
        "max_iterations_limit": MAX_ITERATIONS_LIMIT,
        "housekeeping_prompt": agent.housekeeping_prompt,
        "default_housekeeping_prompt": DEFAULT_HOUSEKEEPING_PROMPT,
        # Lets the panel show "Reset" as already-done without diffing strings.
        "housekeeping_prompt_is_default": (
            agent.housekeeping_prompt == DEFAULT_HOUSEKEEPING_PROMPT
        ),
        "chat_mode": agent.chat_mode,
        # What each mode runs, so the panel can name the models.
        "chat_modes": {
            name: {
                "label": mode.label,
                "model": mode.model,
                "tools": len(mode.schemas),
                "rounds": mode.rounds,
            }
            for name, mode in agent.modes.items()
        },
        "heartbeat": agent.heartbeat.snapshot(),
        "approvals": {"mode": approvals.mode(), "allow_all_until": approvals.allow_all_until()},
        # Sidebar links from local extensions (extensions.py).
        "links": extensions.links(),
    }


# Settings live in memory on the agent, so they last as long as the process and
# go back to the .env defaults on restart. The heartbeat's are the exception:
# they are saved (see heartbeat.py), since the agent changes them itself.
@app.get("/settings")
def get_settings():
    return settings_payload()


@app.post("/settings/max-iterations")
def set_max_iterations(request: MaxIterationsRequest):
    app.state.agent.change_iterations(request.max_iterations)
    return settings_payload()


@app.post("/settings/housekeeping-prompt")
def set_housekeeping_prompt(request: HousekeepingPromptRequest):
    app.state.agent.change_housekeeping_prompt(request.prompt)
    return settings_payload()


@app.post("/settings/housekeeping-prompt/reset")
def reset_housekeeping_prompt():
    app.state.agent.reset_housekeeping_prompt()
    return settings_payload()


@app.post("/settings/chat-mode")
def set_chat_mode(request: ChatModeRequest):
    app.state.agent.change_chat_mode(request.mode)
    return settings_payload()


@app.post("/settings/approvals")
def set_approvals(request: ApprovalModeRequest):
    if request.mode is not None:
        approvals.set_mode(request.mode)
    if request.stop_allow_all:
        approvals.stop_allow_all()
    return settings_payload()


@app.post("/settings/heartbeat")
def set_heartbeat(request: HeartbeatRequest):
    heartbeat = app.state.agent.heartbeat
    if request.agent_can_adjust is not None:
        heartbeat.set_agent_can_adjust(request.agent_can_adjust)
    if request.interval_minutes is not None and request.interval_minutes != heartbeat.interval:
        heartbeat.set_interval(request.interval_minutes)
    return settings_payload()


@app.post("/settings/heartbeat/request")
def answer_heartbeat_request(request: HeartbeatAnswerRequest):
    """Apply or dismiss the change the agent asked for."""
    app.state.agent.heartbeat.answer_request(request.apply)
    return settings_payload()


# Routines started by hand, held so the event loop's weak reference to the
# task isn't the only one.
_manual_runs = set()


@app.post("/heartbeat/run/{name}")
def run_now(name: str):
    """Run a beat or a routine now, from the dashboard. A routine run by
    hand counts as today's run; a beat run by hand always runs in full."""
    agent = app.state.agent
    if name == "beat":
        agent.heartbeat.wake_in(0, "run by hand from the dashboard")
        return {"started": name}
    routine = next((r for r in ROUTINES if r.name == name), None)
    if routine is None:
        raise HTTPException(404, f"no routine named '{name}'")
    task = asyncio.create_task(agent.heartbeat.run_routine(agent, routine))
    _manual_runs.add(task)
    task.add_done_callback(_manual_runs.discard)
    return {"started": name}


# ---- memory, for the dashboard ----

def _memory_dict(m) -> dict:
    return {"id": m.id, "text": m.text, "saved": m.saved, "updated": m.updated}


@app.get("/memory/long-term")
async def list_long_term():
    memories = await asyncio.to_thread(app.state.agent.lt_mem.list_all)
    return {"memories": [_memory_dict(m) for m in memories]}


@app.put("/memory/long-term/{memory_id}")
async def edit_long_term(memory_id: str, request: MemoryTextRequest):
    memory = await asyncio.to_thread(app.state.agent.lt_mem.update, memory_id, request.text)
    if memory is None:
        raise HTTPException(404, "No such memory, or it couldn't be re-embedded.")
    return _memory_dict(memory)


@app.delete("/memory/long-term/{memory_id}")
async def delete_long_term(memory_id: str):
    memory = await asyncio.to_thread(app.state.agent.lt_mem.delete, memory_id)
    if memory is None:
        raise HTTPException(404, "No such memory.")
    return {"deleted": memory.id}


@app.put("/memory/core")
def edit_core(request: CoreMemoryRequest):
    core_memory.write(request.text)
    return {"core": core_memory.read(), "core_limit": core_memory.CORE_MEMORY_LIMIT}


@app.delete("/followups/{item_id}")
def drop_followup(item_id: str):
    try:
        followups.resolve(item_id, outcome="dropped from the dashboard", status="dropped")
    except ValueError as e:
        raise HTTPException(404, str(e)) from None
    return {"dropped": item_id}


@app.get("/dashboard/data")
def dashboard_data():
    """Everything the dashboard page shows, in one request."""
    agent = app.state.agent
    turns = read_log(include_housekeeping=True)
    _, missing = read_persona()
    return {
        "persona": {"name": persona_name(), "missing": missing, "workspace": str(WORKSPACE_ROOT)},
        "heartbeat": agent.heartbeat.snapshot(),
        "chat_mode": agent.chat_mode,
        "today": {
            "user_messages": sum(t["role"] == "user" for t in turns),
            "replies": sum(t["role"] == "bot" and not t["proactive"] for t in turns),
            # Newest first, so the page doesn't have to reverse them.
            "reached_out": [t for t in reversed(turns) if t["proactive"]],
            "beats": [
                {"time": t["time"], "text": t["text"].removeprefix(HOUSEKEEPING_MARK).strip()}
                for t in reversed(turns)
                if t["text"].startswith(HOUSEKEEPING_MARK)
            ],
        },
        "memory": {
            "long_term_count": agent.lt_mem.count(),
            "core": core_memory.read(),
            "core_limit": core_memory.CORE_MEMORY_LIMIT,
            "short_term_chars": agent.str_mem.conversation_chars(),
            "short_term_limit": agent.str_mem.max_chars,
        },
        "followups": followups.all_items()[-30:],
        "approvals": approvals.pending(),
        "feedback": feedback.summary(),
        "skills": skills.list_skills(),
        "terminals": terminal_linux.list_sessions(),
        "connections": {
            "web search (SearXNG)": bool(web_tool.SEARXNG_URL),
            "calendar (gog)": Path(calendar_tool.GOG).is_file(),
            "phone push (ntfy)": bool(os.getenv("TOPIC_URL")),
            "lights (Tuya)": bool(os.getenv("TUYA_API_KEY") and os.getenv("TUYA_API_SECRET")),
            "access token": bool(TOKEN),
            "web clients listening": outreach.listening(),
            **extensions.connections(),
        },
    }


# ---- history ----

def _day_or_404(day: str | None) -> str | None:
    if day is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        raise HTTPException(400, "A day looks like 2026-11-29.")
    return day


@app.get("/history")
def history(day: str | None = None):
    """A day's conversation (today unless `day` is given), as structured turns
    for the web UI, interim messages included."""
    return {"day": day, "turns": read_log(include_interim=True, day=_day_or_404(day))}


@app.get("/history/days")
def history_days():
    return {"days": list_days()}


@app.get("/history/search")
def history_search(q: str = ""):
    return {"results": search_log(q) if len(q.strip()) >= 2 else []}


# ---- the web client ----

# A local script or stylesheet referenced from a page: src="app.js",
# href="vendor/katex/katex.min.css". Anything with a scheme, query or
# fragment is left alone.
ASSET_REF = re.compile(r'((?:src|href)=")([\w./-]+\.(?:js|css))(")')


def asset_version(name: str) -> str | None:
    """A short hash of a web file's contents, or None if it doesn't exist."""
    path = (WEB_DIR / name).resolve()
    if not path.is_file() or WEB_DIR.resolve() not in path.parents:
        return None
    return hashlib.sha1(path.read_bytes()).hexdigest()[:10]


def versioned_page(name: str) -> HTMLResponse:
    """A page with ?v=<content hash> on each script and stylesheet it loads.

    Changing a file changes its URL, so a browser can never pair a new page
    with an app.js or app.css it cached from an older release — the cause of
    a reply stream parsed in the wrong format and of styles that don't match
    the markup."""
    def stamp(m: re.Match) -> str:
        version = asset_version(m[2])
        return f"{m[1]}{m[2]}?v={version}{m[3]}" if version else m[0]

    html = (WEB_DIR / name).read_text(encoding="utf-8")
    return HTMLResponse(ASSET_REF.sub(stamp, html), headers={"Cache-Control": "no-cache"})


@app.get("/", include_in_schema=False)
@app.get("/index.html", include_in_schema=False)
def index_page():
    return versioned_page("index.html")


@app.get("/dashboard.html", include_in_schema=False)
def dashboard_page():
    return versioned_page("dashboard.html")


class RevalidatingStaticFiles(StaticFiles):
    """Static files the browser must revalidate on every load. Without this a
    browser (or the installed PWA) keeps serving a stale app.js from its
    heuristic cache after an update, which looks like the fix never landed."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


# Mounted last on purpose: a mount at "/" swallows every path that no route
# above it already claimed, so /chat and /health have to be declared first.
# html=True makes "/" serve web/index.html, which is the chat UI.
app.mount("/", RevalidatingStaticFiles(directory=WEB_DIR, html=True), name="web")
