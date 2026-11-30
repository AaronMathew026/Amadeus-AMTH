"""Quick links: the user's own shortcuts in the web chat's sidebar.

Added, edited, reordered and removed from the sidebar itself, and saved to
workspace/state/quick_links.json, so they survive a restart and show up the
same in every browser that opens the chat. Only http(s) links are kept: a
`javascript:` URL in the sidebar would run in the chat's own page.
"""

import json
import re
import threading

from fastapi import APIRouter
from pydantic import BaseModel, Field, field_validator

from .tools.workspace_tool import WORKSPACE_ROOT

STATE_PATH = WORKSPACE_ROOT / "state" / "quick_links.json"
MAX_LINKS = 30
# A URL scheme ("https:", "javascript:"), not a host and port ("localhost:8080").
_SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:(?!\d)", re.I)

_lock = threading.Lock()


class QuickLink(BaseModel):
    label: str = Field(min_length=1, max_length=40)
    url: str = Field(min_length=1, max_length=2000)

    @field_validator("label")
    @classmethod
    def _label(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("a link needs a name")
        return value

    @field_validator("url")
    @classmethod
    def _url(cls, value: str) -> str:
        value = value.strip()
        if not _SCHEME.match(value):
            # "github.com" or "localhost:8080" typed without a scheme means
            # the website; "javascript:..." has one, and is refused below.
            value = f"https://{value}"
        if not value.lower().startswith(("http://", "https://")) or len(value) < 10:
            raise ValueError("only http:// and https:// links can be saved")
        return value


class QuickLinksRequest(BaseModel):
    links: list[QuickLink] = Field(max_length=MAX_LINKS)


def load() -> list[dict]:
    try:
        raw = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    links = []
    for item in raw if isinstance(raw, list) else []:
        try:
            links.append(QuickLink.model_validate(item).model_dump())
        except ValueError:
            continue  # a hand-edited entry that no longer validates
    return links[:MAX_LINKS]


def save(links: list[QuickLink]) -> list[dict]:
    data = [link.model_dump() for link in links]
    with _lock:
        STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = STATE_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(STATE_PATH)
    return data


router = APIRouter()


@router.get("/quick-links")
def get_quick_links():
    return {"links": load()}


@router.put("/quick-links")
def put_quick_links(request: QuickLinksRequest):
    """The whole list, in order: every add, edit, move and delete sends it."""
    return {"links": save(request.links)}
