"""tmux sessions for the terminal tools: the shell part, with no policy in it.

terminal_linux.py decides what may run; this module only drives tmux. When
tmux is installed, every terminal_* session is a tmux session, which buys
three things a bare pty owned by the server process cannot:

  * it outlives the server, so a long job (a dev server, a build, a
    download) keeps running through a restart and can be checked on later,
    from a chat or from a heartbeat;
  * the user can watch it, or take it over, with
    `tmux -L amadeus attach -t <name>`;
  * it is a normal interactive bash with the user's own ~/.bashrc, so what
    they see when they attach is an ordinary terminal.

All of Amadeus's sessions live on their own tmux server (the `-L amadeus`
socket), so the agent never runs commands in or kills the user's own tmux
sessions. It can look at them and type into them, though (user_sessions,
capture, send(user=True)): that is how it watches, and talks to, a Claude
Code session the user started in their own tmux.

How output is read. `pipe-pane` copies everything the pane prints into a log
file (workspace/state/tmux/<name>.log), and reads take what was appended
since the last read, so nothing is lost to the visible screen's size. How a
command is known to have finished: the session's bash runs a PROMPT_COMMAND
(tmux_bashrc.sh) that prints an OSC escape carrying `$?` before every prompt.
tmux swallows unknown OSC sequences, so the marker is invisible to someone
watching, but pipe-pane hands over the raw bytes, so it reaches the log.
"""

import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path

from .workspace_tool import WORKSPACE_ROOT

TMUX = shutil.which("tmux")
AVAILABLE = bool(TMUX)

# The tmux server Amadeus's sessions live on. Overridable so tests can use
# a server of their own instead of the live agent's.
SOCKET = os.getenv("AMADEUS_TMUX_SOCKET") or "amadeus"

LOG_DIR = WORKSPACE_ROOT / "state" / "tmux"
RC_FILE = Path(__file__).with_name("tmux_bashrc.sh")

# tmux reads "." and ":" in a name as window and pane separators.
NAME = re.compile(r"[A-Za-z0-9_-]{1,32}")

# Printed by tmux_bashrc.sh before every prompt: "the last command finished
# with this status".
MARK = re.compile(r"\x1b\]777;amth;(\d+)\x07")

# A pane whose foreground process is one of these is sitting at its prompt.
SHELLS = frozenset({"bash", "sh", "dash", "zsh", "fish"})

# Full-screen programs: they redraw rather than print, so they are read as a
# screen (capture) rather than from the output log, which holds only escapes.
TUIS = frozenset({
    "claude", "codex", "gemini", "aider", "vim", "nvim", "vi", "nano",
    "htop", "top", "btop", "less", "man", "tig", "lazygit",
})

# A screen that hasn't changed for this long has settled: a program like
# Claude Code animates while it works and sits still while it waits.
SETTLE_SECONDS = 2.0

# The log is cut back to empty once a command has finished and it has grown
# past this, so a session left running for weeks doesn't fill the disk.
LOG_LIMIT = 2_000_000

# Read position in each session's log. A session found after a restart
# starts from the end of its log: what it printed before is old news.
_offsets: dict[str, int] = {}


class TmuxError(Exception):
    """tmux refused or failed. Reported to the model as "Error: ..."."""


def attach_hint(name: str) -> str:
    return f"tmux -L {SOCKET} attach -t {name}"


def _env() -> dict:
    # Started from inside a tmux session (the user running the server in
    # one), $TMUX would make tmux treat these commands as nested.
    env = os.environ.copy()
    env.pop("TMUX", None)
    env.pop("TMUX_PANE", None)
    return env


def _tmux(*args: str, check: bool = True, user: bool = False, input: str | None = None) -> str:
    """Run tmux on Amadeus's server, or with `user` on the user's own
    (default) one."""
    try:
        result = subprocess.run(
            [TMUX, *(() if user else ("-L", SOCKET)), *args],
            capture_output=True, text=True, timeout=10, env=_env(), input=input,
        )
    except subprocess.TimeoutExpired:
        raise TmuxError(f"tmux {args[0]} did not answer within 10 s.") from None
    if check and result.returncode != 0:
        raise TmuxError(result.stderr.strip() or f"tmux {args[0]} failed.")
    return result.stdout


# "=name" matches that session exactly; a bare name would also match any
# session whose name starts with it. The trailing ":" makes it a pane target.
def _session(name: str) -> str:
    return f"={name}"


def _pane(name: str) -> str:
    return f"={name}:"


def _log(name: str) -> Path:
    return LOG_DIR / f"{name}.log"


def check_name(name: str) -> None:
    if not NAME.fullmatch(name or ""):
        raise TmuxError(
            f"'{name}' is not a usable session name: use 1-32 letters, digits, "
            f"'-' or '_'."
        )


# ---- the sessions ----

FIELDS = "\t".join((
    "#{session_name}", "#{pane_current_command}", "#{pane_current_path}",
    "#{session_attached}", "#{session_created}",
))


def sessions() -> list[dict]:
    """Every session on Amadeus's tmux server; empty if the server isn't
    running (it exits with its last session)."""
    out = _tmux("list-sessions", "-F", FIELDS, check=False)
    rows = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) != 5:
            continue
        name, command, path, attached, created = parts
        rows.append({
            "name": name,
            "running": None if command in SHELLS else command,
            "path": path,
            "attached": attached not in ("", "0"),
            "created": int(created) if created.isdigit() else None,
            "attach": attach_hint(name),
        })
    return rows


def exists(name: str) -> bool:
    return bool(NAME.fullmatch(name or "")) and subprocess.run(
        [TMUX, "-L", SOCKET, "has-session", "-t", _session(name)],
        capture_output=True, env=_env(),
    ).returncode == 0


def require(name: str) -> None:
    if not exists(name):
        known = ", ".join(s["name"] for s in sessions()) or "none"
        raise TmuxError(f"there is no session named '{name}'. Open: {known}.")


def foreground(name: str, user: bool = False) -> str | None:
    """What is running in the session, or None when it is at its prompt."""
    command = _tmux("display-message", "-p", "-t", _pane(name), "#{pane_current_command}", user=user).strip()
    return None if command in SHELLS else command


def is_tui(name: str, user: bool = False) -> bool:
    return foreground(name, user) in TUIS


def open_session(name: str, cwd: Path) -> None:
    """Start a detached session in `cwd`, logging its output, and wait for
    its first prompt."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log = _log(name)
    log.write_bytes(b"")
    _offsets[name] = 0
    _tmux(
        "new-session", "-d", "-s", name, "-c", str(cwd), "-x", "200", "-y", "50",
        "--", "bash", "--rcfile", str(RC_FILE), "-i",
    )
    # set-option's -t is a pane target, so it needs the "=name:" form.
    _tmux("set-option", "-t", _pane(name), "history-limit", "20000")
    _tmux("pipe-pane", "-o", "-t", _pane(name), f"cat >> {shlex.quote(str(log))}")
    # The first prompt's marker says the shell is ready. bash may have drawn
    # that prompt before pipe-pane was attached, in which case an empty line
    # brings up another one.
    if wait_for_mark(name, 3)[1] is None:
        send(name, "")
        wait_for_mark(name, 3)


def close_session(name: str) -> None:
    _tmux("kill-session", "-t", _session(name))
    _offsets.pop(name, None)
    _log(name).unlink(missing_ok=True)


# ---- typing ----

def send(name: str, text: str, enter: bool = True, user: bool = False) -> None:
    """Type `text` into the session, as keystrokes, and press Enter. Text of
    several lines goes in as one bracketed paste, so a program like Claude
    Code takes it as one message instead of submitting at the first line."""
    if "\n" in text:
        _tmux("load-buffer", "-b", "amth", "-", user=user, input=text)
        _tmux("paste-buffer", "-p", "-d", "-b", "amth", "-t", _pane(name), user=user)
    elif text:
        _tmux("send-keys", "-t", _pane(name), "-l", "--", text, user=user)
        if enter:
            # An Enter in the same burst as the text reads as part of a paste
            # to a TUI (Claude Code), which then leaves the text unsubmitted.
            time.sleep(0.3)
    if enter:
        _tmux("send-keys", "-t", _pane(name), "Enter", user=user)


def send_key(name: str, *keys: str, user: bool = False) -> None:
    """Press named keys (C-c, Escape, Up, Tab, ...) in one burst: Claude Code
    reads two Escapes only as "clear the input" when they come together."""
    _tmux("send-keys", "-t", _pane(name), *keys, user=user)


# ---- the user's own sessions, and screens ----

def user_sessions() -> list[str]:
    """The names of the user's own tmux sessions (the default server)."""
    out = _tmux("list-sessions", "-F", "#{session_name}", check=False, user=True)
    return [line for line in out.splitlines() if line]


def capture(name: str, lines: int = 120, user: bool = False) -> str:
    """What the pane shows now, with up to `lines` of scrollback: the way to
    read a full-screen program (Claude Code, an editor), whose raw output is
    redraw escapes rather than text."""
    out = _tmux("capture-pane", "-p", "-J", "-t", _pane(name), "-S", f"-{lines}", user=user)
    return "\n".join(line.rstrip() for line in out.rstrip().splitlines())


def settled_screen(name: str, wait: float, user: bool = False, lines: int = 120) -> tuple[str, bool]:
    """The screen once it has stopped changing for SETTLE_SECONDS, waiting
    up to `wait` seconds: (screen, settled). How to wait for Claude Code to
    finish its turn without knowing anything about its layout."""
    deadline = time.monotonic() + wait
    last, since = capture(name, lines, user), time.monotonic()
    while time.monotonic() - since < SETTLE_SECONDS:
        if time.monotonic() >= deadline:
            return last, False
        time.sleep(0.5)
        now = capture(name, lines, user)
        if now != last:
            last, since = now, time.monotonic()
    return last, True


# ---- reading ----

def _read(name: str, consume: bool) -> str:
    path = _log(name)
    try:
        size = path.stat().st_size
    except FileNotFoundError:
        return ""
    start = _offsets.get(name)
    if start is None:
        start = _offsets[name] = size  # found after a restart
    elif start > size:
        start = 0  # cut back since the last read
    with path.open("rb") as f:
        f.seek(start)
        data = f.read()
    if consume:
        _offsets[name] = start + len(data)
    return data.decode("utf-8", errors="replace")


def take(name: str) -> str:
    """Everything printed since the last read, markers and escapes included."""
    return _read(name, consume=True)


def peek(name: str) -> str:
    return _read(name, consume=False)


def skip(name: str) -> None:
    """Mark everything printed so far as read."""
    _read(name, consume=True)


def wait_for_mark(name: str, timeout: float) -> tuple[str, int | None]:
    """Wait up to `timeout` seconds for the next end-of-command marker.

    Returns (what was printed before it, its exit status) and marks the lot
    read, prompt included; or (what has been printed so far, None), left
    unread, if the command is still going."""
    deadline = time.monotonic() + timeout
    while True:
        pending = peek(name)
        match = MARK.search(pending)
        if match:
            skip(name)
            _trim(name)
            return pending[: match.start()], int(match.group(1))
        if time.monotonic() >= deadline:
            return pending, None
        time.sleep(0.05)


def _trim(name: str) -> None:
    """Empty a long log once it has all been read. Called only right after
    a command finished, when the session is quiet at its prompt."""
    path = _log(name)
    try:
        if path.stat().st_size > LOG_LIMIT and _offsets.get(name, 0) >= path.stat().st_size:
            path.write_bytes(b"")  # pipe-pane appends, so it carries on from 0
            _offsets[name] = 0
    except FileNotFoundError:
        pass
