"""The viewer: files and links the agent puts in front of the user.

show_files (tools/show_tool.py) hands this module a list of paths and URLs.
Each becomes an item with a kind the web client knows how to display, the
whole set is saved under a short random id, and the client opens a popup
with one tab per item.

The client never names a file on disk. It asks for "item 2 of show 3f9a…",
and only what the agent showed can be served, so the route can't be used to
read anything else. Paths are confined to the workspace, plus any folders
listed in AMADEUS_SHOW_ROOTS (.env; separated by commas or the OS path
separator). A markdown or LaTeX file may embed images by relative path; those
are served through the item they belong to, confined the same way.

Saved to workspace/state/shown.json (the last MAX_SHOWS sets), so a viewer
card in the chat still opens after a restart.
"""

import json
import mimetypes
import os
import secrets
import threading
from pathlib import Path
from urllib.parse import unquote, urlsplit

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from .clock import local_now
from .tools.workspace_tool import WORKSPACE_ROOT

STATE_PATH = WORKSPACE_ROOT / "state" / "shown.json"
MAX_SHOWS = 300
# Items in one popup, and files taken from a folder that is shown whole.
MAX_ITEMS = 20

EXTENSIONS = {
    "image": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".avif", ".bmp", ".svg", ".ico"},
    "video": {".mp4", ".webm", ".mov", ".m4v", ".ogv"},
    "audio": {".mp3", ".wav", ".ogg", ".oga", ".m4a", ".aac", ".flac", ".opus"},
    "pdf": {".pdf"},
    "markdown": {".md", ".markdown", ".mdown"},
    "latex": {".tex", ".latex"},
    "text": {
        ".txt", ".log", ".csv", ".tsv", ".json", ".jsonl", ".yaml", ".yml", ".toml",
        ".ini", ".cfg", ".xml", ".html", ".htm", ".css", ".js", ".ts", ".jsx", ".tsx",
        ".py", ".java", ".c", ".h", ".cpp", ".hpp", ".cs", ".go", ".rs", ".rb", ".php",
        ".sh", ".bat", ".ps1", ".sql", ".r", ".m", ".kt", ".swift", ".rst", ".ipynb",
    },
}
KIND_OF = {ext: kind for kind, exts in EXTENSIONS.items() for ext in exts}
# The tab order for a folder shown whole.
FOLDER_ORDER = ["markdown", "latex", "pdf", "text", "image", "video", "audio", "file"]
# Served as UTF-8 text whatever mimetypes thinks (.md is "text/markdown" at
# best, .tex sometimes "application/x-tex", .ts "video/mp2t").
TEXT_KINDS = {"markdown", "latex", "text"}

_lock = threading.Lock()

router = APIRouter()


class ViewerError(Exception):
    """A path or URL that can't be shown; reported to the model as text."""


def roots() -> list[Path]:
    extra = [
        Path(part.strip()).expanduser().resolve()
        for part in (os.getenv("AMADEUS_SHOW_ROOTS") or "").replace(",", os.pathsep).split(os.pathsep)
        if part.strip()
    ]
    return [WORKSPACE_ROOT, *extra]


def _allowed(path: Path) -> bool:
    return any(path.is_relative_to(root) for root in roots())


def kind_of(name: str) -> str:
    return KIND_OF.get(Path(name).suffix.lower(), "file")


def _resolve(raw: str) -> list[dict]:
    """One path or URL as items: a folder becomes the files in it."""
    raw = raw.strip().strip('"').strip("'")
    if not raw:
        raise ViewerError("an empty path.")
    if urlsplit(raw).scheme in ("http", "https"):
        name = unquote(Path(urlsplit(raw).path).name) or urlsplit(raw).netloc
        return [{"name": name, "kind": kind_of(urlsplit(raw).path), "url": raw}]

    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = WORKSPACE_ROOT / path
    path = path.resolve()
    if not _allowed(path):
        allowed = ", ".join(str(r) for r in roots())
        raise ViewerError(f"'{raw}' is outside the folders that can be shown ({allowed}).")
    if path.is_dir():
        # Notes before what they illustrate: a week's folder opens on its
        # notes, not on whichever file sorts first.
        files = sorted(
            (p for p in path.iterdir() if p.is_file() and not p.name.startswith(".")),
            key=lambda p: (FOLDER_ORDER.index(kind_of(p.name)), p.name.lower()),
        )
        if not files:
            raise ViewerError(f"'{raw}' is an empty folder.")
        return [_file_item(p) for p in files[:MAX_ITEMS]]
    if not path.is_file():
        raise ViewerError(f"'{raw}' does not exist.")
    return [_file_item(path)]


def _file_item(path: Path) -> dict:
    return {"name": path.name, "kind": kind_of(path.name), "path": str(path), "size": path.stat().st_size}


def _load() -> dict:
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _save(shows: dict):
    if len(shows) > MAX_SHOWS:
        for old in sorted(shows, key=lambda k: shows[k]["at"])[: len(shows) - MAX_SHOWS]:
            del shows[old]
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(shows, indent=1), encoding="utf-8")


def show(paths: list[str], title: str = "") -> tuple[dict | None, list[str]]:
    """Register what to show. Returns (the show, or None if nothing could be
    shown, and one error line per path that couldn't)."""
    items, errors = [], []
    for raw in paths:
        try:
            items += _resolve(str(raw))
        except ViewerError as e:
            errors.append(str(e))
        except OSError as e:
            errors.append(f"'{raw}': {e}")
    if not items:
        return None, errors
    if len(items) > MAX_ITEMS:
        errors.append(f"only the first {MAX_ITEMS} of {len(items)} files are shown.")
        items = items[:MAX_ITEMS]
    entry = {
        "id": secrets.token_hex(6),
        "title": title.strip() or (items[0]["name"] if len(items) == 1 else f"{len(items)} files"),
        "at": local_now().isoformat(timespec="seconds"),
        "items": items,
    }
    with _lock:
        shows = _load()
        shows[entry["id"]] = entry
        _save(shows)
    return entry, errors


def get(show_id: str) -> dict | None:
    with _lock:
        return _load().get(show_id)


def public(entry: dict) -> dict:
    """What the web client gets: no file system paths, a URL for every item."""
    return {
        "id": entry["id"],
        "title": entry["title"],
        "items": [
            {
                "name": item["name"],
                "kind": item["kind"],
                "src": item.get("url") or f"/show/{entry['id']}/{n}",
                "external": "url" in item,
                **({"size": item["size"]} if "size" in item else {}),
            }
            for n, item in enumerate(entry["items"])
        ],
    }


def _item(show_id: str, n: int) -> dict:
    entry = get(show_id)
    if entry is None or not 0 <= n < len(entry["items"]):
        raise HTTPException(404, "Nothing to show here.")
    return entry["items"][n]


def _file_response(path: Path, download: bool) -> FileResponse:
    if not path.is_file() or not _allowed(path):
        raise HTTPException(404, "That file is gone.")
    kind = kind_of(path.name)
    if kind in TEXT_KINDS:
        media_type = "text/plain; charset=utf-8"
    else:
        media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    return FileResponse(
        path,
        media_type=media_type,
        filename=path.name,
        content_disposition_type="attachment" if download else "inline",
        headers={"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff"},
    )


@router.get("/show/{show_id}")
def show_entry(show_id: str):
    entry = get(show_id)
    if entry is None:
        raise HTTPException(404, "Nothing to show here.")
    return public(entry)


@router.get("/show/{show_id}/{n}")
def show_item(show_id: str, n: int, download: bool = False):
    item = _item(show_id, n)
    if "path" not in item:
        raise HTTPException(404, "That item is a link, not a file.")
    return _file_response(Path(item["path"]), download)


@router.get("/show/{show_id}/{n}/asset")
def show_asset(show_id: str, n: int, path: str):
    """A file a shown document refers to by relative path (an image in a
    markdown note, a figure in a .tex file)."""
    item = _item(show_id, n)
    if "path" not in item:
        raise HTTPException(404, "That item is a link, not a file.")
    target = (Path(item["path"]).parent / unquote(path)).resolve()
    if kind_of(target.name) not in ("image", "video", "audio", "pdf"):
        raise HTTPException(404, "Only media can be embedded.")
    return _file_response(target, download=False)
