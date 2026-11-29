"""The chat log, follow-ups, feedback and approvals: the agent's saved state."""

from datetime import timedelta

import pytest

from amadeus_amth import approvals, chat_log, feedback, followups
from amadeus_amth.clock import local_now
from amadeus_amth.tools import followup_tool


# ---- chat log ----

def test_log_round_trip_with_marks_and_options(workspace):
    chat_log.append_log("User", "pick one")
    chat_log.append_log("Amadeus", f"{chat_log.INTERIM_MARK} let me look")
    chat_log.append_log("Amadeus", "Which file?\nsecond line", options=["notes.md", "plan.md"])
    chat_log.append_log("Amadeus", f"{chat_log.PROACTIVE_MARK} heads up")

    turns = chat_log.read_log(include_interim=True)
    assert [t["role"] for t in turns] == ["user", "bot", "bot", "bot"]
    assert turns[1]["interim"]
    assert turns[2]["text"] == "Which file?\nsecond line"
    assert turns[2]["options"] == ["notes.md", "plan.md"]
    assert turns[3]["proactive"] and turns[3]["text"] == "heads up"
    assert len(chat_log.read_log()) == 3  # interim left out by default


def test_drop_last_reply_keeps_housekeeping_and_proactive(workspace):
    chat_log.append_log("User", "hello")
    chat_log.append_log("Amadeus", f"{chat_log.INTERIM_MARK} thinking")
    chat_log.append_log("Amadeus", f"{chat_log.HOUSEKEEPING_MARK} tidied")
    chat_log.append_log("Amadeus", "old reply\nwith two lines")
    assert chat_log.drop_last_reply()
    texts = [t["text"] for t in chat_log.read_log(include_housekeeping=True, include_interim=True)]
    assert texts == ["hello", f"{chat_log.HOUSEKEEPING_MARK} tidied"]
    assert not chat_log.drop_last_reply()  # nothing left to drop


def test_search_and_days(workspace):
    chat_log.append_log("User", "the Deadline is friday")
    hits = chat_log.search("deadline")
    assert hits and hits[0]["role"] == "user" and "Deadline" in hits[0]["snippet"]
    assert chat_log.list_days() == [local_now().date().isoformat()]
    with pytest.raises(ValueError):
        chat_log.log_path("../etc/passwd")


# ---- follow-ups ----

def test_followup_lifecycle(workspace):
    soon = (local_now() - timedelta(minutes=1)).strftime("%Y-%m-%d %H:%M")
    later = (local_now() + timedelta(days=2)).strftime("%Y-%m-%d %H:%M")
    reply = followup_tool.add_followup("Ask how the interview went", soon)
    assert "scheduled" in reply
    followups.add("Check the build", later)

    due = followups.due_now()
    assert [i["what"] for i in due] == ["Ask how the interview went"]
    assert "Ask how the interview went" in followups.prompt_section()

    followups.mark_surfaced([due[0]["id"]])
    assert followups.due_now() == []  # raised once, not every beat
    assert followups.next_due() is not None  # the later one

    assert "closed" in followup_tool.resolve_followup(due[0]["id"], outcome="went well")
    assert [i["what"] for i in followups.open_items()] == ["Check the build"]


def test_followup_reschedule_and_errors(workspace):
    item = followups.add("Call mum", "2026-12-02")
    assert item["due"].endswith("09:00")
    moved = followups.resolve(item["id"], reschedule_to="2026-12-03 18:00")
    assert moved["due"].startswith("2026-12-03T18:00") and moved["status"] == "open"
    assert followup_tool.add_followup("x", "next thursday").startswith("Error")
    assert followup_tool.resolve_followup("nope").startswith("Error")


def test_followups_wake_hook(workspace):
    pokes = []
    followups.on_change = lambda: pokes.append(1)
    try:
        followups.add("ping", "2026-12-02 10:00")
    finally:
        followups.on_change = None
    assert pokes


# ---- feedback ----

def test_feedback_since(workspace):
    feedback.record("down", "a long bulleted reply", "hi", "too long")
    feedback.record("up", "short reply", "thanks")
    new, total = feedback.since(0)
    assert total == 2 and [e["rating"] for e in new] == ["down", "up"]
    assert feedback.since(2) == ([], 2)
    assert "too long" in feedback.for_prompt(new)
    assert feedback.summary()["down"] == 1


# ---- approvals ----

def test_approval_is_single_use():
    request_id = approvals.request("rm -rf build", "deletes files recursively")
    assert approvals.request("rm -rf build", "again") == request_id  # no duplicate cards
    assert not approvals.consume("rm -rf build")  # not approved yet
    assert approvals.decide(request_id, True)["approved"]
    assert approvals.consume("rm -rf build")
    assert not approvals.consume("rm -rf build")  # used up
    assert approvals.decide(request_id, True) is None  # already answered


def test_denied_approval_allows_nothing():
    request_id = approvals.request("git push --force", "force-pushes")
    assert approvals.decide(request_id, False)["approved"] is False
    assert not approvals.consume("git push --force")
