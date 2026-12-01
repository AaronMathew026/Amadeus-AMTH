"""show_files: put files or links in front of the user, in a popup viewer.

The model finds what to show with its usual tools (list_files, grep), then
calls show_files with the paths. viewer.py registers them; the agent loop
spots SHOW_MARK in the result and tells the web client, which opens the
viewer: one tab per file, rendered by type (images, GIFs, video, audio, PDF,
markdown, LaTeX, text and code).
"""

import functools
import re

from .. import viewer

# "<SHOW_MARK> [<id>]" in a tool result means "open the viewer on this show".
SHOW_MARK = "SHOWING_IN_VIEWER"
SHOW_ID = re.compile(rf"{SHOW_MARK} \[([0-9a-f]+)\]")


def _tool(fn):
    """Same contract as the other tool modules: always a string back."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as e:
            return f"Error: {fn.__name__} failed: {e}"

    return wrapper


@_tool
def show_files(paths, title: str = "") -> str:
    if isinstance(paths, str):
        paths = [p for p in re.split(r"[\n,]", paths) if p.strip()]
    print(f"[show] show_files: {paths!r}")
    if not paths:
        return "Error: give at least one path or URL to show."
    entry, errors = viewer.show(list(paths), title or "")
    problems = "".join(f"\n- {e}" for e in errors)
    if entry is None:
        return f"Error: nothing could be shown:{problems}"
    names = ", ".join(i["name"] for i in entry["items"])
    shown = f"Opened a viewer for the user with {len(entry['items'])} tab(s): {names}. {SHOW_MARK} [{entry['id']}]"
    if problems:
        shown += f"\nSkipped:{problems}"
    return shown


SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "show_files",
            "description": (
                "Show the user files or links in a popup viewer on their screen, one tab "
                "per item. Use it whenever they ask to see, show, open or pull up "
                "something (\"show me my week 7 DB notes\"): find the files first with "
                "list_files or grep, then pass their paths. Displays images (PNG, JPG, "
                "GIF, SVG…), video (MP4, WebM), audio (MP3, WAV…), PDF, Markdown "
                "(with maths), LaTeX, and text or code. A folder shows the files in it, "
                "notes and documents first, then images, video and audio; list the paths "
                "one by one instead to choose the order or leave files out. "
                "Paths are relative to your workspace; image, video or PDF URLs work too. "
                "Don't paste the file's contents into your reply as well: a sentence "
                "about what you opened is enough."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "paths": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Workspace paths, folders or http(s) URLs, in the order the tabs should appear.",
                    },
                    "title": {
                        "type": "string",
                        "description": "Optional heading for the viewer, e.g. 'Week 7 · Databases'.",
                    },
                },
                "required": ["paths"],
            },
        },
    }
]

FUNCTIONS = {"show_files": show_files}
