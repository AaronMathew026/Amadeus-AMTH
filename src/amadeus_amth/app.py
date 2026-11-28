import asyncio
import contextlib
import hashlib
import json
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import emotion, gen_voice, outreach, skills, uploads
from .agent import (
    MAX_ITERATIONS_LIMIT,
    MIN_ITERATIONS,
    Amadeus,
    DEFAULT_HOUSEKEEPING_PROMPT,
)
from .chat_log import HOUSEKEEPING_MARK, INTERIM_MARK, append_log, read_log, today_log
from .heartbeat import ROUTINES
from .memory import core_memory
from .models import (
    ChatModeRequest,
    ChatRequest,
    HeartbeatAnswerRequest,
    HeartbeatRequest,
    HousekeepingPromptRequest,
    MaxIterationsRequest,
)
from .tools import calendar_tool, terminal_linux, web_tool
from .tools.workspace_tool import WORKSPACE_ROOT

WEB_DIR = Path(__file__).parent / "web"
VOICE_PATH = WORKSPACE_ROOT.parent / "voice" / "output.mp3"

# How often an idle /events stream sends a comment line. It keeps proxies
# from closing a quiet connection, and lets the server notice a client that
# vanished without saying goodbye.
KEEPALIVE_SECONDS = 25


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
    # The heartbeat loop: beats, routines and sleep-time consolidation
    # (heartbeat.py).
    task = asyncio.create_task(app.state.agent.heartbeat.run(app.state.agent))
    yield  # Signal that the application has started

    #### Shutdown Tasks ###
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


app = FastAPI(lifespan=lifespan)
app.include_router(uploads.router)
app.include_router(emotion.router)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

async def run_chat(request: ChatRequest, on_event=None) -> dict:
    """One exchange, for /chat and /chat/stream alike: log it, answer it, and
    point at the reply's voice."""
    attached = "".join(f"\n📎 {name}" for name in request.files)
    append_log("User", request.message + attached)
    # Extracting an attachment's text (a PDF especially) is blocking work.
    message = await asyncio.to_thread(uploads.attach, request.message, request.files)

    def relay(event):
        # Interim messages go in the log as they happen, so the chat shows
        # them in place after a reload too.
        if event["type"] == "note":
            append_log("Amadeus", f"{INTERIM_MARK} {event['text']}")
        if on_event is not None:
            on_event(event)

    reply = await app.state.agent.chat(message, speak=request.speak, on_event=relay)
    append_log("Amadeus", reply)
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
    return {"response": reply, "audio": audio}


@app.post("/chat")
async def chat(request: ChatRequest):
    return await run_chat(request)


# Exchanges running for /chat/stream. Each runs as its own task rather than
# inside the response, so a browser dropping the connection mid-reply (a phone
# locking, a tab closing) does not cancel it: the reply is still committed and
# logged, and turns up from /history on the next load. Held here because the
# event loop keeps only weak references to tasks.
_streaming = set()


@app.post("/chat/stream")
async def chat_stream(request: ChatRequest, http_request: Request):
    """/chat as it happens, as Server-Sent Events: one `data: {json}` event
    per change.

    {"type": "delta", "text"}       more of the reply being written
    {"type": "replace", "text"}     the reply so far, rewritten from scratch
    {"type": "note", "text"}        that turn's text, which was not the reply:
                                    an interim message, kept in the chat
    {"type": "tools", "names"}      that turn ended in tool calls, now running
    {"type": "status", "text"}      what a pipeline mode (DeepThink) is doing
    {"type": "done", "response", "audio"}   the finished reply, as /chat returns it
    {"type": "error", "message"}    the exchange failed

    Sent as SSE to a client that asks for it (Accept: text/event-stream);
    otherwise as NDJSON, one event per line, which is what web clients from
    before the switch to SSE still expect.
    """
    events = asyncio.Queue()

    async def run():
        try:
            result = await run_chat(request, on_event=events.put_nowait)
        except Exception as e:
            print(f"[chat] Streamed exchange failed: {e!r}")
            events.put_nowait({"type": "error", "message": f"server error: {e!r}"})
        else:
            events.put_nowait({"type": "done", **result})

    task = asyncio.create_task(run())
    _streaming.add(task)
    task.add_done_callback(_streaming.discard)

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
            if event["type"] in ("done", "error"):
                return

    if legacy:
        return StreamingResponse(
            stream(),
            media_type="application/x-ndjson",
            headers={**SSE_HEADERS, "Clear-Site-Data": '"cache"'},
        )
    return StreamingResponse(stream(), media_type="text/event-stream", headers=SSE_HEADERS)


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


def settings_payload() -> dict:
    """The whole settings state, so every write can hand the UI a fresh copy."""
    agent = app.state.agent
    return {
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
    hand counts as today's run."""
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


@app.get("/dashboard/data")
def dashboard_data():
    """Everything the dashboard page shows, in one request."""
    agent = app.state.agent
    turns = read_log(include_housekeeping=True)
    return {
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
        },
        "skills": skills.list_skills(),
        "terminals": terminal_linux.list_sessions(),
        "connections": {
            "web search (SearXNG)": bool(web_tool.SEARXNG_URL),
            "calendar (gog)": Path(calendar_tool.GOG).is_file(),
            "phone push (ntfy)": bool(os.getenv("TOPIC_URL")),
            "web clients listening": outreach.listening(),
        },
    }

@app.get("/history")
def history():
    """Today's conversation only, as structured turns for the web UI,
    interim messages included."""
    return {"turns": read_log(include_interim=True)}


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
