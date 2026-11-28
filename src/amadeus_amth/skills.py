"""Skills: playbooks the agent reads before a particular kind of task.

A skill is a folder holding a SKILL.md: a front-matter block with a name and
a one-line description, then the playbook itself (how to write notes, how to
coach, what goes in the morning brief…).

They live in workspace/skills, so the agent and the user can edit them and
add new ones. The playbooks in seed_skills/ ship with the code and are copied
in at startup only where the file is missing: an edited skill is never
overwritten, and a deleted one comes back with the defaults.

Only the index, name and description, goes into the system prompt; the agent
reads a full playbook with read_file when a task calls for it. That keeps the
prompt short however many skills pile up.
"""

import shutil
from pathlib import Path

from .tools.workspace_tool import WORKSPACE_ROOT

SEED_DIR = Path(__file__).parent / "seed_skills"
SKILLS_DIR = WORKSPACE_ROOT / "skills"

INDEX_INTRO = (
    "Skills: playbooks in your workspace. Before a task one of these covers, "
    "read its SKILL.md with read_file and follow it. When you find a better way "
    "to do something, improve the playbook, or write a new "
    "skills/<name>/SKILL.md with the same front matter."
)


def seed():
    """Copy in any shipped skill the workspace doesn't have yet."""
    for source in SEED_DIR.glob("*/SKILL.md"):
        target = SKILLS_DIR / source.parent.name / "SKILL.md"
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)


def _front_matter(text: str) -> dict:
    """The `key: value` lines between the opening pair of '---' lines."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    meta = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, _, value = line.partition(":")
        meta[key.strip()] = value.strip()
    return meta


def list_skills() -> list[dict]:
    """Every skill in the workspace as {"name", "description", "path"}."""
    skills = []
    for path in sorted(SKILLS_DIR.glob("*/SKILL.md")):
        try:
            meta = _front_matter(path.read_text(encoding="utf-8"))
        except OSError:
            continue
        skills.append({
            "name": meta.get("name") or path.parent.name,
            "description": meta.get("description", ""),
            "path": path.relative_to(WORKSPACE_ROOT).as_posix(),
        })
    return skills


def prompt_section() -> str:
    lines = [f"- {s['name']} ({s['path']}): {s['description']}" for s in list_skills()]
    return INDEX_INTRO + "\n" + ("\n".join(lines) or "(none yet)")
