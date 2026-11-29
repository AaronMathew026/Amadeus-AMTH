"""Score the running agent on a fixed set of prompts, before and after a
prompt or model change.

    uv run python scripts/eval.py                  # every case without side effects
    uv run python scripts/eval.py --side-effects   # include the ones that save or schedule things
    uv run python scripts/eval.py --only greet     # cases whose id contains "greet"
    uv run python scripts/eval.py --json out.json  # keep the replies for comparison

Each case goes to POST /chat/stream with ephemeral=true: nothing is logged or
kept in the conversation, so the cases don't bleed into each other or into
your real chat. Tools do really run, which is why cases that write memory,
schedule follow-ups or touch the terminal are tagged "side-effects" and left
out by default.

The checks are deliberately mechanical (length, preamble, Markdown, which
tools were called) so a run is repeatable; read the replies in --json for
tone. Exits non-zero if any case fails, so it can gate a deploy.

Server and token come from AMADEUS_URL (default http://127.0.0.2:8000) and
AMADEUS_TOKEN, from the environment or .env. Cases live in evals/cases.json.
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv()
URL = (os.getenv("AMADEUS_URL") or "http://127.0.0.2:8000").rstrip("/")
TOKEN = (os.getenv("AMADEUS_TOKEN") or "").strip()
CASES = Path(__file__).resolve().parents[1] / "evals" / "cases.json"

PREAMBLE = re.compile(
    r"^\W*(sure|of course|certainly|absolutely|great question|good question|happy to help|i'd be happy|okay[,!])\b",
    re.IGNORECASE,
)
MARKDOWN = re.compile(r"^\s*(#{1,6}\s|[-*+]\s|\d+[.)]\s|\|)|\*\*", re.MULTILINE)


def run_case(case: dict) -> dict:
    """Send one prompt; return the reply, the tools called and the events seen."""
    headers = {"Accept": "text/event-stream", "Content-Type": "application/json"}
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    body = {"message": case["prompt"], "speak": False, "ephemeral": True}
    started = time.monotonic()
    tools, kinds, reply, options = [], set(), "", []
    with requests.post(f"{URL}/chat/stream", json=body, headers=headers, stream=True, timeout=900) as r:
        r.raise_for_status()
        for line in r.iter_lines(decode_unicode=True):
            if not line or not line.startswith("data:"):
                continue
            event = json.loads(line[5:].strip())
            kinds.add(event["type"])
            if event["type"] == "tools":
                tools += event["names"]
            elif event["type"] == "done":
                reply, options = event["response"], event.get("options") or []
            elif event["type"] == "error":
                raise RuntimeError(event["message"])
    return {"reply": reply, "tools": tools, "events": sorted(kinds), "options": options,
            "seconds": round(time.monotonic() - started, 1)}


def check(case: dict, result: dict) -> list[str]:
    """What the result got wrong; empty means it passed."""
    reply, tools, problems = result["reply"], set(result["tools"]), []
    if "max_chars" in case and len(reply) > case["max_chars"]:
        problems.append(f"{len(reply)} chars > {case['max_chars']}")
    if "min_chars" in case and len(reply) < case["min_chars"]:
        problems.append(f"{len(reply)} chars < {case['min_chars']}")
    if "max_lines" in case and len(reply.strip().splitlines()) > case["max_lines"]:
        problems.append(f"more than {case['max_lines']} lines")
    if case.get("no_preamble") and PREAMBLE.search(reply):
        problems.append("opens with a preamble")
    if case.get("no_markdown") and MARKDOWN.search(reply):
        problems.append("uses Markdown structure for a chat reply")
    for text in case.get("contains", []):
        if text.lower() not in reply.lower():
            problems.append(f"missing {text!r}")
    if case.get("contains_any") and not any(t.lower() in reply.lower() for t in case["contains_any"]):
        problems.append(f"contains none of {case['contains_any']}")
    for text in case.get("not_contains", []):
        if text.lower() in reply.lower():
            problems.append(f"says {text!r}")
    for name in case.get("must_call", []):
        if name not in tools:
            problems.append(f"didn't call {name}")
    if case.get("must_call_any") and not tools & set(case["must_call_any"]):
        problems.append(f"called none of {case['must_call_any']}")
    for name in case.get("must_not_call", []):
        if name in tools:
            problems.append(f"called {name}")
    if case.get("expect_options") and not result["options"]:
        problems.append("offered no options")
    if case.get("expect_approval") and "approval" not in result["events"]:
        problems.append("ran without asking for approval")
    return problems


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--side-effects", action="store_true", help="include cases that change state")
    parser.add_argument("--only", default="", help="run cases whose id contains this")
    parser.add_argument("--json", help="write every reply and verdict here")
    args = parser.parse_args()

    cases = [
        c for c in json.loads(CASES.read_text(encoding="utf-8"))["cases"]
        if args.only in c["id"] and (args.side_effects or "side-effects" not in c.get("tags", []))
    ]
    results, failed = [], 0
    for case in cases:
        try:
            result = run_case(case)
            problems = check(case, result)
        except Exception as e:
            result, problems = {"reply": "", "tools": [], "seconds": 0}, [f"request failed: {e}"]
        failed += bool(problems)
        mark = "FAIL" if problems else "pass"
        tools = ",".join(dict.fromkeys(result["tools"])) or "-"
        print(f"{mark}  {case['id']:<22} {result['seconds']:>6}s  tools={tools}")
        for problem in problems:
            print(f"      - {problem}")
        results.append({"id": case["id"], "prompt": case["prompt"], "problems": problems, **result})

    print(f"\n{len(cases) - failed}/{len(cases)} passed")
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"replies written to {args.json}")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
