"""Every tool module's contract: a failure comes back to the model as an
"Error: ..." string, worded for that module, and anything a module doesn't
expect still raises (run_tool reports it)."""

import subprocess
import urllib.error

import pytest
import requests

from amadeus_amth.tools import (
    calendar_tool, heartbeat_tool, lights_tool, memory_tool, message_tool, ntfy_tool,
    show_tool, terminal_linux, tmux, web_tool, workspace_tool,
)


def _probe(exc):
    def probe():
        raise exc
    return probe


_URL_ERROR = urllib.error.URLError("dns")

HANDLED = [
    (calendar_tool, calendar_tool.CalendarError("bad date"), "Error: bad date"),
    (calendar_tool, FileNotFoundError(),
     f"Error: gog is not installed (looked for {calendar_tool.GOG}); set GOG_BIN in .env."),
    (calendar_tool, subprocess.TimeoutExpired("gog", 1),
     f"Error: gog took longer than {calendar_tool._TIMEOUT}s and was stopped."),
    (heartbeat_tool, ValueError("say when"), "Error: say when"),
    (heartbeat_tool, KeyError("x"), "Error: probe failed: 'x'"),
    (lights_tool, lights_tool.LightsError("no lights"), "Error: no lights"),
    (lights_tool, requests.ConnectionError("down"), "Error: probe could not reach the Tuya cloud: down"),
    (memory_tool, RuntimeError("boom"), "Error: probe failed: boom"),
    (message_tool, RuntimeError("boom"), "Error: probe failed: boom"),
    (show_tool, RuntimeError("boom"), "Error: probe failed: boom"),
    (ntfy_tool, ntfy_tool.NtfyError("no topic"), "Error: no topic"),
    (ntfy_tool, urllib.error.HTTPError("https://ntfy.sh/x", 503, "busy", None, None),
     "Error: probe failed: ntfy.sh returned HTTP 503."),
    (ntfy_tool, _URL_ERROR, f"Error: probe failed: {_URL_ERROR}"),
    (ntfy_tool, ConnectionResetError("reset"), "Error: probe failed: reset"),
    (terminal_linux, terminal_linux.TerminalError("refused"), "Error: refused"),
    (terminal_linux, tmux.TmuxError("no session"), "Error: no session"),
    (terminal_linux, PermissionError("denied"), "Error: probe failed: denied"),
    (web_tool, web_tool.WebError("blocked"), "Error: blocked"),
    (web_tool, requests.Timeout("slow"), f"Error: probe failed after {web_tool.RETRIES} attempts: slow"),
    (workspace_tool, workspace_tool.WorkspaceError("outside"), "Error: outside"),
    (workspace_tool, UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"),
     "Error: probe failed: not UTF-8 text (binary file?)."),
    (workspace_tool, OSError("disk"), "Error: probe failed: disk"),
]

UNHANDLED = [
    (calendar_tool, RuntimeError), (lights_tool, ValueError), (ntfy_tool, ValueError),
    (terminal_linux, ValueError), (web_tool, ValueError), (workspace_tool, ValueError),
]


@pytest.mark.parametrize(("module", "exc", "expected"), HANDLED,
                         ids=[f"{m.__name__.rsplit('.', 1)[1]}-{type(e).__name__}" for m, e, _ in HANDLED])
def test_handled_errors_become_strings(module, exc, expected):
    assert module._tool(_probe(exc))() == expected


@pytest.mark.parametrize(("module", "exc_type"), UNHANDLED,
                         ids=[f"{m.__name__.rsplit('.', 1)[1]}-{t.__name__}" for m, t in UNHANDLED])
def test_unexpected_errors_still_raise(module, exc_type):
    with pytest.raises(exc_type):
        module._tool(_probe(exc_type("unexpected")))()


def test_the_wrapper_keeps_the_function_name_and_result():
    def read_thing(x):
        """Docs."""
        return x * 2
    wrapped = workspace_tool._tool(read_thing)
    assert wrapped(21) == 42
    assert (wrapped.__name__, wrapped.__doc__) == ("read_thing", "Docs.")
