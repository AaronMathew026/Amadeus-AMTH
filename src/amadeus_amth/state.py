"""The small JSON files under workspace/state: read with a fallback, written
atomically.

Scheduled tasks, the heartbeat's pace and routine runs, the viewer's shows,
the approval mode, quick links and light animations each live in one JSON
file. Each module used to read and write its own with write_text, which
truncates the file before writing it: a crash or a full disk in between left
half a file, the next read fell back to empty, and the next save made that
permanent (every scheduled task gone). save_json writes a temporary file
beside the real one and renames it over it, so a reader sees the old file or
the new one, never part of one.

Locking stays with the callers: each module already holds its own lock around
read-modify-write.
"""

import contextlib
import json
import os
import shutil
import tempfile
from pathlib import Path


def load_json(path: Path, default):
    """The file's contents, or `default` when it is missing, unreadable, or
    holds something other than `default`'s type (a list where a dict belongs).

    A file that exists but isn't valid JSON (a hand edit gone wrong) is copied
    to <name>.broken before the fallback is returned: the caller's next save
    replaces it, and the copy is what is left to recover from."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return default
    try:
        data = json.loads(text)
    except ValueError:  # JSONDecodeError, and bad UTF-8, are ValueErrors
        print(f"[state] {path.name} is not valid JSON; kept a copy as {path.name}.broken and started fresh.")
        with contextlib.suppress(OSError):
            shutil.copyfile(path, path.with_name(path.name + ".broken"))
        return default
    return data if isinstance(data, type(default)) else default


def save_json(path: Path, data, *, indent: int = 2, sort_keys: bool = False):
    """Replace the file with `data` as JSON, all at once: written to a
    temporary file in the same directory, flushed to disk, then renamed over
    the old one. If anything fails the old file is left as it was."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=indent, sort_keys=sort_keys)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
