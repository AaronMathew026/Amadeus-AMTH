"""Test setup: every test runs against a throwaway workspace and memory store.

The package reads its configuration when it is imported (WORKSPACE_ROOT, the
quiet hours, the timezone), so the environment is set here, before any test
module imports it. load_dotenv() never overrides a variable that is already
set, so a developer's .env can't leak into the tests.
"""

import os
import sys
import tempfile
from pathlib import Path

_ROOT = Path(tempfile.mkdtemp(prefix="amadeus-tests-"))
os.environ["AMADEUS_WORKSPACE"] = str(_ROOT / "workspace")
os.environ["AMADEUS_MEMORY_DIR"] = str(_ROOT / "memory")
os.environ["AMADEUS_TIMEZONE"] = ""
os.environ["QUIET_HOURS"] = "23-7"
os.environ["AMADEUS_TOKEN"] = ""
os.environ["AMADEUS_ALLOWED_ORIGINS"] = ""
os.environ["AMADEUS_CONFIRM_RISKY"] = "1"
os.environ["BEAT_TRIAGE"] = "1"
os.environ["SYSTEM_PROMPT"] = ""
# gog is installed on the dev box: no test may reach the owner's real calendar.
# Tests that want the heartbeat's calendar line fake it and switch it on.
os.environ["GOG_BIN"] = str(_ROOT / "no-gog-here")
os.environ["BEAT_CALENDAR"] = "0"

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest  # noqa: E402

from amadeus_amth.tools.workspace_tool import WORKSPACE_ROOT  # noqa: E402


@pytest.fixture
def workspace():
    """The test workspace, emptied of anything a previous test left behind."""
    import shutil

    for child in WORKSPACE_ROOT.iterdir():
        if child.is_dir():
            shutil.rmtree(child)
        else:
            child.unlink()
    return WORKSPACE_ROOT
