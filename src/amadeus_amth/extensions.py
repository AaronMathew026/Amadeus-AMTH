"""Local extensions: machine-specific tools and integrations kept out of the repo.

`AMADEUS_EXTENSIONS` in .env lists Python files (or directories of them),
separated by commas or the OS path separator. A directory with an
__init__.py is loaded as one package, so it can split itself into modules
and import them relatively. Each is imported once at startup and may define
any of:

  SCHEMAS              tool schemas, added to the full agent's toolbox
  FUNCTIONS            {name: callable} for those schemas, or instead
  build_functions(agent) -> {name: callable}, for tools that need the agent
  prompt_section()     -> str, appended to the system prompt on every run
                       (keep it short and fast; it runs before each reply)
  router               a FastAPI APIRouter, mounted on the app
  links()              -> [{"label", "url", "icon"?}], shown in the web
                       client's sidebar ("icon" is SVG inner markup, 24x24)
  connections()        -> {name: bool}, merged into the dashboard's list
  setup(agent)         called once the agent exists
  on_reply(request, reply) -> dict, extra fields for a /chat response;
                       `request.model_extra` holds any fields the client
                       sent beyond the standard ones
  web_script()         -> str, JavaScript the web client runs after app.js
                       (served as /extensions.js; its hooks are the
                       `extensionHooks` lists at the top of app.js)

A tool returning text that contains "NEEDS_APPROVAL [<id>]" for an id from
approvals.request() gets the same Approve / Deny card as a terminal command.

An extension that fails to import, or a hook that raises, is logged and
skipped: a broken local add-on never takes the agent down.
"""

import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType

LOADED: list[ModuleType] = []


def _paths() -> list[Path]:
    raw = os.getenv("AMADEUS_EXTENSIONS") or ""
    out = []
    for part in raw.replace(",", os.pathsep).split(os.pathsep):
        part = part.strip()
        if not part:
            continue
        path = Path(part).expanduser()
        if (path / "__init__.py").is_file():
            out.append(path)
        elif path.is_dir():
            out += sorted(p for p in path.glob("*.py") if not p.name.startswith("_"))
        elif path.is_file():
            out.append(path)
        else:
            print(f"[extensions] {path} does not exist; skipped.")
    return out


def load() -> list[ModuleType]:
    """Import every configured extension (once)."""
    if LOADED:
        return LOADED
    for path in _paths():
        name = f"amadeus_ext_{path.stem}"
        try:
            if path.is_dir():
                spec = importlib.util.spec_from_file_location(
                    name, path / "__init__.py", submodule_search_locations=[str(path)])
            else:
                spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            spec.loader.exec_module(module)
        except Exception as e:
            print(f"[extensions] Could not load {path}: {e!r}")
            continue
        LOADED.append(module)
        print(f"[extensions] Loaded {path.name}: {len(getattr(module, 'SCHEMAS', []))} tools.")
    return LOADED


def _call(module: ModuleType, hook: str, *args, default=None):
    fn = getattr(module, hook, None)
    if fn is None:
        return default
    try:
        return fn(*args)
    except Exception as e:
        print(f"[extensions] {module.__name__}.{hook} failed: {e!r}")
        return default


def setup(agent):
    for module in load():
        _call(module, "setup", agent)


def schemas() -> list:
    return [s for module in load() for s in getattr(module, "SCHEMAS", [])]


def functions(agent) -> dict:
    out = {}
    for module in load():
        out.update(getattr(module, "FUNCTIONS", {}))
        out.update(_call(module, "build_functions", agent, default={}) or {})
    return out


def prompt_sections() -> list[str]:
    return [s for module in load() if (s := _call(module, "prompt_section", default=""))]


def routers() -> list:
    return [r for module in load() if (r := getattr(module, "router", None)) is not None]


def links() -> list[dict]:
    return [link for module in load() for link in (_call(module, "links", default=[]) or [])]


def connections() -> dict:
    out = {}
    for module in load():
        out.update(_call(module, "connections", default={}) or {})
    return out


def reply_extras(request, reply: str) -> dict:
    out = {}
    for module in load():
        out.update(_call(module, "on_reply", request, reply, default={}) or {})
    return out


def web_script() -> str:
    parts = [s for module in load() if (s := _call(module, "web_script", default=""))]
    return "\n;\n".join(parts)
