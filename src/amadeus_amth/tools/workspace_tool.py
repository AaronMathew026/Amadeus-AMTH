"""Workspace tools — let the model read, write and organise files on disk."""

import functools
import os
import re
import shutil
from pathlib import Path

from dotenv import load_dotenv

# Anchored to this file, not the cwd, so the paths are the same no matter where
# the process was launched from — same approach as memory/semantic_memory.py.
PROJECT_ROOT = Path(__file__).resolve().parents[3]

# Loaded here rather than relying on the caller: engine/client.py imports this
# package before it calls load_dotenv(), so reading the variable at import time
# would otherwise always miss it. load_dotenv() is idempotent.
load_dotenv()

# The agent's own scratch space — notes, logs, anything it writes for itself.
# Override with AMADEUS_WORKSPACE in .env; defaults to <project>/workspace.
WORKSPACE_ROOT = Path(
    os.getenv("AMADEUS_WORKSPACE") or PROJECT_ROOT / "workspace"
).resolve()
WORKSPACE_ROOT.mkdir(parents=True, exist_ok=True)


class WorkspaceError(Exception):
    """Raised when a tool is asked for a path outside the workspace. Reported to
    the model as an ordinary "Error: ..." string, like every other refusal."""


def _tool(fn):
    """Turn the exceptions a filesystem call can raise into the error strings
    these tools already return, so a refused path, a permission problem or a
    binary file never unwinds into the tool-call loop."""

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except WorkspaceError as e:
            return f"Error: {e}"
        except UnicodeDecodeError:
            return f"Error: {fn.__name__} failed: not UTF-8 text (binary file?)."
        except OSError as e:
            return f"Error: {fn.__name__} failed: {e}"

    return wrapper


def _exists(p: Path) -> bool:
    """Path.exists() follows symlinks, so it reports False for a broken one. A
    broken link is still something the agent can see and delete."""
    return p.exists() or p.is_symlink()


def _safe_path(path: str, *, follow: bool = True) -> Path:
    """Make `path` absolute (relative paths hang off WORKSPACE_ROOT) and confine
    it to the workspace.

    Parent directories are resolved before the containment check, so neither a
    '..' nor a symlinked directory part-way along the path can walk out. The
    final component is left unresolved on purpose: delete and move need to see a
    symlink itself rather than whatever it points at.

    follow=False skips the check on a final symlink's target — only for callers
    that act on the link and never on the target.
    """
    p = Path(path)
    if not p.is_absolute():
        p = WORKSPACE_ROOT / p

    # '..' and '' as the final component have no name worth preserving, and
    # would slip through the check below because is_relative_to() is lexical:
    # '<root>/..' still looks like it sits under '<root>'. Resolve those fully.
    full = p.resolve() if p.name in ("", "..") else p.parent.resolve() / p.name

    if not full.is_relative_to(WORKSPACE_ROOT):
        raise WorkspaceError(f"'{path}' is outside the workspace ({WORKSPACE_ROOT}).")
    if follow and full.is_symlink():
        if not full.resolve().is_relative_to(WORKSPACE_ROOT):
            raise WorkspaceError(
                f"'{path}' is a symlink pointing outside the workspace."
            )
    return full



# A file read goes straight into the context window; a huge one would push the
# conversation out. Past this the agent is told how much is left.
MAX_READ_CHARS = 60_000
# How many entries list_files returns before asking for a narrower path.
MAX_LIST_ENTRIES = 400


@_tool
def read_file(path: str) -> str:
    """Read a file from the workspace and return its contents as a string."""
    print(f"[workspace] read_file: '{path}'")
    full = _safe_path(path)
    if not full.exists():
        return f"Error: '{path}' does not exist."
    if full.is_dir():
        return f"Error: '{path}' is a directory; use list_files to see inside it."
    text = full.read_text(encoding="utf-8")
    if len(text) > MAX_READ_CHARS:
        return (
            text[:MAX_READ_CHARS]
            + f"\n[file continues: {len(text) - MAX_READ_CHARS} more characters. "
            "Use grep_files to find the part you need.]"
        )
    return text


@_tool
def write_file(path: str, content: str) -> str:
    """Write content to a file in the workspace, creating directories as needed."""
    print(f"[workspace] write_file: '{path}' ({len(content)} chars)")
    full = _safe_path(path)
    full.parent.mkdir(parents=True, exist_ok=True)
    full.write_text(content, encoding="utf-8")
    return f"Successfully wrote {len(content)} characters to '{path}'."


@_tool
def list_files(path: str = ".", recursive: bool = False, pattern: str = "") -> str:
    """What is at `path`: a directory's entries (or, recursively, every file
    under it), optionally only names matching a glob. Also answers "does this
    exist?" — a missing path says so, and a file reports its size."""
    print(f"[workspace] list_files: '{path}' (recursive={recursive}, pattern={pattern!r})")
    root = _safe_path(path)
    if not _exists(root):
        return f"'{path}' does not exist."
    if not root.is_dir():
        return f"'{path}' is a file ({root.stat().st_size} bytes)."

    if recursive:
        found = sorted(p for p in root.rglob(pattern or "*") if p.is_file())
        entries = [p.relative_to(root).as_posix() for p in found]
    else:
        children = sorted(root.glob(pattern) if pattern else root.iterdir(),
                          key=lambda p: (not p.is_dir(), p.name.lower()))
        entries = []
        for p in children:
            # Tested first: a link to a directory is also is_dir().
            if p.is_symlink():
                entries.append(f"{p.name} -> (link)")
            elif p.is_dir():
                entries.append(f"{p.name}/")
            else:
                entries.append(p.name)
    if not entries:
        return f"Nothing in '{path}'{f' matches {pattern!r}' if pattern else ''}."
    if len(entries) > MAX_LIST_ENTRIES:
        cut = len(entries) - MAX_LIST_ENTRIES
        entries = entries[:MAX_LIST_ENTRIES] + [f"[… {cut} more: narrow the path or pattern]"]
    return "\n".join(entries)


@_tool
def edit_file(path: str, old_string: str, new_string: str, replace_all: bool = False) -> str:
    """Edit a file by replacing old_string with new_string."""
    print(f"[workspace] edit_file: '{path}'")
    full = _safe_path(path)
    if not full.exists():
        return f"Error: '{path}' does not exist."
    content = full.read_text(encoding="utf-8")
    count = content.count(old_string) if old_string else 0
    if count == 0:
        return f"Error: the text to replace was not found in '{path}'. Read the file and copy it exactly."
    if count > 1 and not replace_all:
        return (
            f"Error: that text appears {count} times in '{path}'. Include more of "
            "the surrounding lines so it is unique, or set replace_all to true."
        )
    full.write_text(content.replace(old_string, new_string), encoding="utf-8")
    return f"Replaced {count} occurrence{'s' if count > 1 else ''} in '{path}'."


@_tool
def delete_file(path: str) -> str:
    """Delete a file, directory or symlink. A symlink is removed itself — the
    tree it points at is left alone."""
    print(f"[workspace] delete_file: '{path}'")
    full = _safe_path(path, follow=False)
    if not _exists(full):
        return f"Error: '{path}' does not exist."
    # unlink() on a symlink removes the link whether it points at a file or a
    # directory; only a real directory should ever reach rmtree.
    if full.is_symlink() or full.is_file():
        full.unlink()
        return f"Deleted '{path}'."
    shutil.rmtree(full)
    return f"Deleted the directory '{path}' and everything in it."


@_tool
def move_file(source_path: str, destination_path: str) -> str:
    """Move or rename a file, directory or symlink."""
    print(f"[workspace] move_file: '{source_path}' -> '{destination_path}'")
    src = _safe_path(source_path, follow=False)
    dst = _safe_path(destination_path, follow=False)
    if not _exists(src):
        return f"Error: '{source_path}' does not exist."
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    return f"Moved '{source_path}' to '{destination_path}'."


# Enough to find things without one broad pattern flooding the context.
MAX_GREP_MATCHES = 100
# Files bigger than this are skipped: logs and dumps, not notes.
MAX_GREP_FILE_BYTES = 2 * 1024 * 1024


@_tool
def grep_files(pattern: str, path: str = ".", glob: str = "*", ignore_case: bool = True) -> str:
    """Search the contents of text files for a regular expression and return
    the matching lines as 'path:line: text'. Binary and very large files are
    skipped, as are symlinked directories."""
    print(f"[workspace] grep_files: {pattern!r} in '{path}' ({glob})")
    root = _safe_path(path)
    if not root.is_dir():
        return f"Error: '{path}' is not a valid directory."
    try:
        regex = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
    except re.error as e:
        return f"Error: '{pattern}' is not a valid regular expression: {e}"

    matches = []
    for file in sorted(root.rglob(glob)):
        if not file.is_file() or file.stat().st_size > MAX_GREP_FILE_BYTES:
            continue
        try:
            lines = file.read_text(encoding="utf-8").splitlines()
        except (UnicodeDecodeError, OSError):
            continue  # binary or unreadable: not what a text search is for
        for number, line in enumerate(lines, 1):
            if regex.search(line):
                matches.append(f"{file.relative_to(root).as_posix()}:{number}: {line.strip()[:300]}")
                if len(matches) == MAX_GREP_MATCHES:
                    return "\n".join(matches) + f"\n[stopped at {MAX_GREP_MATCHES} matches: narrow the pattern or path]"
    return "\n".join(matches) if matches else f"No lines matched '{pattern}'."


# ---- old names ----
# The toolset used to carry read_directory, file_exists, search_files and
# create_directory beside list_files. Eleven overlapping file tools made a
# mid-sized model hesitate between them, so they were folded into list_files
# (and write_file, which creates folders). They stay callable, unadvertised,
# because playbooks and old conversations still name them.

def _read_directory(path: str = ".") -> str:
    return list_files(path)


def _file_exists(path: str) -> str:
    return "True" if _exists(_safe_path(path, follow=False)) else "False"


def _search_files(query: str, path: str = ".") -> str:
    return list_files(path, recursive=True, pattern=query)


@_tool
def _create_directory(path: str) -> str:
    full = _safe_path(path)
    full.mkdir(parents=True, exist_ok=True)
    return f"Directory '{path}' is there."


_PATH = "Relative paths resolve from the workspace root; paths outside the workspace are refused."

SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Reads a text file and returns its content.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": f"Path to the file. {_PATH}"}
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Writes a whole file, replacing it if it exists and creating any missing folders.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": f"Path to the file. {_PATH}"},
                    "content": {"type": "string", "description": "The full text content to write."},
                },
                "required": ["path", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": (
                "Changes part of a file by replacing an exact piece of text. The "
                "text must appear once, unless replace_all is set."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": f"Path to the file. {_PATH}"},
                    "old_string": {
                        "type": "string",
                        "description": "The exact text to replace, whitespace included. Include enough to be unique.",
                    },
                    "new_string": {"type": "string", "description": "What to put in its place."},
                    "replace_all": {"type": "boolean", "description": "Replace every occurrence. Defaults to false."},
                },
                "required": ["path", "old_string", "new_string"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": (
                "Shows what's in a folder (folders end in '/'), or with recursive "
                "every file under it. Filter names with a glob pattern. Also the "
                "way to check whether a path exists."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": f"Folder (or file) to look at. {_PATH} Omit for the workspace root."},
                    "recursive": {"type": "boolean", "description": "List every file in every subfolder. Defaults to false."},
                    "pattern": {"type": "string", "description": "Only names matching this glob, e.g. '*.md' or '2026-11-*'."},
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "grep_files",
            "description": (
                "Searches inside files for a regular expression and returns the "
                "matching lines as 'path:line: text'. Use it to find notes, plans "
                "or code by what they say; list_files matches names only."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "A regular expression, e.g. 'deadline|due' or 'TODO.*urgent'."},
                    "path": {"type": "string", "description": f"Folder to search. {_PATH} Omit for the workspace root."},
                    "glob": {"type": "string", "description": "Only files whose names match this glob, e.g. '*.md'. Defaults to every file."},
                    "ignore_case": {"type": "boolean", "description": "Match regardless of case. Defaults to true."},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "move_file",
            "description": "Moves or renames a file or folder.",
            "parameters": {
                "type": "object",
                "properties": {
                    "source_path": {"type": "string", "description": f"What to move. {_PATH}"},
                    "destination_path": {"type": "string", "description": f"Where it goes. {_PATH}"},
                },
                "required": ["source_path", "destination_path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_file",
            "description": "Deletes a file, or a folder with everything in it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": f"What to delete. {_PATH}"}
                },
                "required": ["path"],
            },
        },
    },
]


FUNCTIONS = {
    "read_file": read_file,
    "write_file": write_file,
    "edit_file": edit_file,
    "list_files": list_files,
    "grep_files": grep_files,
    "move_file": move_file,
    "delete_file": delete_file,
    # unadvertised old names (see above)
    "read_directory": _read_directory,
    "file_exists": _tool(_file_exists),
    "search_files": _search_files,
    "create_directory": _create_directory,
}
